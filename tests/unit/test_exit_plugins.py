"""W233：三插件离场判定（右交移动止盈、左长 8.4）与部分卖出接线用例。

功能：
    钉住三件事：
    ① 右交移动止盈（`traders/right.py::should_exit`，契约 §2.8② 与 Q-32）：
       activate 看收盘 ≥ 含费成本价 × 1.03、peak_high 取持仓期盘中最高价、
       trigger 看当日收盘 ≤ peak_high × 0.97；三态（未激活/激活未回撤/触发）、
       边界（恰等 1.03、恰等 0.97）、峰值不取收盘、建仓日前 K 线不计入峰值。
    ② 左长 8.4（`traders/leftlong.py::should_exit`，ADR_20261210_左长84离场落点.md §三）：
       11 个月不触发、12 个月浮亏减半、12 个月浮盈不触发、15 个月清仓、
       两档同命中取清仓、自然月差边界（`_held_months`）。
    ③ 部分卖出接线：`ExitDecision.qty` 默认 0、`orders_payload` 输出 `qty` 键、
       `settle_sells` 经 `_plan_one` 把 qty 传给 `trader.sell()` 后按契约 §3.2
       扣减 holding 的股数/成本额/成本价（ROUND_HALF_UP）。

参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：settle 用例在 `data/tmp/test_exit_plugins/<uuid12>/` 建临时库，用例结束即删；
        不碰真实 `data/stockgroup.db`、不写 `data/outputs/` 或 `data/collect/`。
"""

from __future__ import annotations

import shutil
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from stockgroup import config
from stockgroup.account.models import OP_TYPE_STOP_LOSS, OP_TYPE_TAKE_PROFIT, Holding
from stockgroup.account.settle import settle_sells
from stockgroup.cli.trader_run import load_account, load_holdings
from stockgroup.cli.trader_view import orders_payload
from stockgroup.data import db
from stockgroup.traders.leftlong import LeftLongTrader, _held_months
from stockgroup.traders.right import RightTrader
from stockgroup.traders.types import SELL_ALL, ExitDecision

# 临时用例根目录：放仓库 data/tmp 下（已 gitignore），避开系统临时区 ACL 限制
CASE_ROOT: Path = (
    Path(__file__).resolve().parents[2] / "data" / "tmp" / "test_exit_plugins"
)

# 种子 SQL：与 test_settle_sells.py 同一份样本（跨文件共用夹具数据）
SEED_FILE: Path = Path(__file__).resolve().parents[1] / "fixtures" / "seed_20261204.sql"

# 落库用例的交易日与固定时间戳
AS_OF: str = "2026-12-04"
AS_OF_DATE: date = date(2026, 12, 4)
NOW_UTC: str = "2026-12-15 00:00:00"

# 右交持仓代码与设定日
RIGHT_CODE: str = "600036"
RIGHT_AS_OF: date = date(2026, 12, 2)

# 左长持仓代码与设定日
LEFT_CODE: str = "600362"


class _ExitData:
    """离场判定用例的假数据端口：只实现 `bars()`。

    功能：
        按 `DataPort.bars` 语义返回该代码截至 as_of 的最近 count 根日 K（升序），
        **count <= 0 返回空列表**（贴 `data/port_impl.py:395` 的真实行为，
        避免实现误用 count <= 0 还能碰巧通过）。
        其余七个协议方法一律返回 None（本文件离场判定不消费）。

    参数：见 `__init__`。
    返回：无。
    异常：无。
    副作用：无。
    """

    def __init__(self, bars_by_code: dict[str, list[dict[str, Any]]]) -> None:
        """保存构造好的日 K 序列。

        功能：记录用例给的数据。
        参数：
            bars_by_code: 代码到日 K 列表的映射（每根含 trade_date/high_cents/close_cents）。
        返回：无。
        异常：无。
        副作用：无。
        """
        self._bars = bars_by_code

    def bars(self, code: str, as_of: str, count: int) -> list[dict[str, Any]]:
        """返回该代码截至 as_of 的最近 count 根日 K。

        功能：按 trade_date 过滤后再取尾部 count 根，count <= 0 返回空列表。
        参数：
            code: 股票代码。
            as_of: 截止日 `'YYYY-MM-DD'`。
            count: 需要的根数。
        返回：日 K 列表（升序）。
        异常：无。
        副作用：无。
        """
        if count <= 0:
            return []
        rows = [b for b in self._bars.get(code, []) if str(b["trade_date"]) <= as_of]
        return rows[-count:]

    def snapshot(self, code: str, as_of: str) -> dict[str, Any] | None:
        """不提供快照。"""
        return None

    def pool(self, as_of: str) -> list[dict[str, Any]]:
        """空池（离场判定不读池）。"""
        return []

    def indicators(self, code: str, as_of: str) -> dict[str, Any] | None:
        """不提供财务指标。"""
        return None

    def moneyflow(self, code: str, as_of: str) -> dict[str, Any] | None:
        """不提供资金流。"""
        return None

    def valuation(self, code: str, as_of: str) -> dict[str, Any] | None:
        """不提供估值。"""
        return None

    def hi_lo_52w(self, code: str, as_of: str) -> tuple[int, int] | None:
        """不提供 52 周高低。"""
        return None

    def industry(self, code: str, as_of: str) -> str | None:
        """假实现：不提供行业归属。

        功能：满足 `DataPort` 协议（同板块判据按「无行业」处理）。
        参数：
            code: 股票代码。
            as_of: 复盘日。
        返回：
            None。
        异常：无。
        副作用：无。
        """
        del code, as_of
        return None

    def close_on(self, code: str, day: str) -> int | None:
        """按日取收盘价（本文件未使用）。"""
        return None


def _bar(
    trade_date: str, high_cents: int, close_cents: int, low_cents: int = 1
) -> dict[str, Any]:
    """造一根最小日 K（只填离场判定消费的字段）。

    功能：统一字段名，trade_date 参与建仓日过滤。
    参数：
        trade_date: 交易日 `'YYYY-MM-DD'`。
        high_cents: 盘中最高价（分）。
        close_cents: 收盘价（分）。
        low_cents: 最低价（分）。
    返回：日 K 字典。
    异常：无。
    副作用：无。
    """
    return {
        "trade_date": trade_date,
        "open_cents": close_cents,
        "high_cents": high_cents,
        "low_cents": low_cents,
        "close_cents": close_cents,
        "vol": 1000,
    }


def _right_holding(cost_px_cents: int = 1000, buy_date: str = "2026-11-20") -> Holding:
    """构造一笔右交持仓（含费成本价默认 10.00 元）。

    功能：给 `RightTrader.should_exit` 提供最小字段集合。
    参数：
        cost_px_cents: 含费成本价（分/股）。
        buy_date: 建仓日。
    返回：Holding 实例。
    异常：无。
    副作用：无。
    """
    return Holding(
        account_id="right",
        code=RIGHT_CODE,
        name="招商银行",
        qty=1000,
        cost_total_cents=cost_px_cents * 1000,
        cost_px_cents=cost_px_cents,
        stop_price_cents=0,
        buy_date=buy_date,
    )


def _left_holding(
    qty: int = 1000,
    cost_px_cents: int = 1000,
    buy_date: str = "2025-12-01",
) -> Holding:
    """构造一笔左长持仓（默认满 12 个月且价格可调）。

    功能：给 `LeftLongTrader.should_exit` 提供最小字段集合。
    参数：
        qty: 持有股数。
        cost_px_cents: 含费成本价（分/股）。
        buy_date: 建仓日。
    返回：Holding 实例。
    异常：无。
    副作用：无。
    """
    return Holding(
        account_id="leftlong",
        code=LEFT_CODE,
        name="江西铜业",
        qty=qty,
        cost_total_cents=cost_px_cents * qty,
        cost_px_cents=cost_px_cents,
        stop_price_cents=0,
        buy_date=buy_date,
    )


# ---------------------------------------------------------------- 右交移动止盈


def test_right_not_activated_does_not_exit() -> None:
    """未达 +3% 激活门槛不触发：盘中最高仅 10.20 后回落也不离场（契约样本第二行）。

    功能：activate 看收盘 ≥ 10.00 × 1.03 = 10.30；最高只到 10.20、收盘 9.80
          即便满足「回撤」也不得触发，因为 activate 未成立。
    参数：无。
    返回：无（断言）。
    异常：触发时断言失败。
    副作用：无。
    """
    data = _ExitData(
        {RIGHT_CODE: [_bar("2026-11-20", 1020, 1010), _bar("2026-12-02", 1020, 980)]}
    )
    decision = RightTrader().should_exit(_right_holding(), RIGHT_AS_OF, data)
    assert decision is None, (
        f"收盘最高 10.10 未达激活门槛 10.30，不得触发移动止盈，实得 {decision!r}"
    )


def test_right_activated_but_not_retracted_does_not_exit() -> None:
    """已激活但收盘未回撤 3% 不触发（契约样本第一行前半）。

    功能：成本 10.00、盘中最高 10.80（峰值），当日收盘 10.50：
          `10.50 > 10.80 × 0.97 = 10.476`，未回撤 3%，应返回 None。
    参数：无。
    返回：无（断言）。
    异常：触发时断言失败。
    副作用：无。
    """
    data = _ExitData(
        {RIGHT_CODE: [_bar("2026-11-20", 1080, 1050), _bar("2026-12-02", 1060, 1050)]}
    )
    decision = RightTrader().should_exit(_right_holding(), RIGHT_AS_OF, data)
    assert decision is None, (
        f"10.50 元高于 10.80 × 0.97 = 10.476，未回撤 3%，不得触发，实得 {decision!r}"
    )


def test_right_triggered_returns_take_profit_decision() -> None:
    """已激活且收盘回撤 ≥ 3% 触发，次日开盘卖全部（契约样本第一行）。

    功能：成本 10.00、盘中最高 10.80、某日收 10.30 → `10.30 ≤ 10.476` → 触发。
          返回字段逐项断言：source / op_type=止盈 / price=None / deferred=True /
          exec_date=as_of / close_reason=None / qty=SELL_ALL。
    参数：无。
    返回：无（断言）。
    异常：任一项不符即断言失败。
    副作用：无。
    """
    data = _ExitData(
        {RIGHT_CODE: [_bar("2026-11-20", 1080, 1030), _bar("2026-12-02", 1050, 1030)]}
    )
    decision = RightTrader().should_exit(_right_holding(), RIGHT_AS_OF, data)
    assert decision is not None, "10.80 × 0.97 = 10.476 > 10.30，必须触发移动止盈"
    assert decision.code == RIGHT_CODE
    assert decision.source == "插件-移动止盈", f"source 实得 {decision.source!r}"
    assert decision.op_type == OP_TYPE_TAKE_PROFIT, (
        "移动止盈属止盈类，op_type 必须记止盈"
    )
    assert decision.price_cents is None, "次日开盘价执行，price_cents 必须为 None"
    assert decision.deferred is True, "次日开盘卖，deferred 必须为 True"
    assert decision.exec_date == "2026-12-02"
    assert decision.close_reason is None, "Q-36：止盈类 close_reason 留 None"
    assert decision.qty == SELL_ALL, "移动止盈卖全部，qty 沿用 SELL_ALL=0"


def test_right_peak_uses_intraday_high_not_close() -> None:
    """峰值取盘中最高价（Q-32 拍板），不是收盘价。

    功能：成本 10.00；首日收盘 10.30（恰达激活门槛）但盘中最高 10.35；
          第三日盘中最高 11.00、收盘 10.50；当日收 10.66。
          - 按盘中最高峰值 11.00：`11.00 × 0.97 = 10.67 ≥ 10.66` → 触发；
          - 若误用收盘峰值 10.50：`10.50 × 0.97 = 10.185 < 10.66` → 不触发。
    参数：无。
    返回：无（断言）。
    异常：未触发（说明误用收盘峰值）时断言失败。
    副作用：无。
    """
    data = _ExitData(
        {
            RIGHT_CODE: [
                _bar("2026-11-20", 1035, 1030),
                _bar("2026-11-21", 1100, 1050),
                _bar("2026-12-02", 1068, 1066),
            ]
        }
    )
    decision = RightTrader().should_exit(_right_holding(), RIGHT_AS_OF, data)
    assert decision is not None, (
        "峰值应取盘中最高 11.00（10.67 ≥ 10.66 触发）；未触发说明错用了收盘峰值 10.50"
    )
    assert decision.op_type == OP_TYPE_TAKE_PROFIT


def test_right_activation_boundary_exactly_one_point_zero_three() -> None:
    """激活门槛边界：收盘恰等 buy_cost_px × 1.03 算激活（≥），差 1 分不算。

    功能：成本 10.00（1000 分）。
          · 某日收盘 10.30（1030 分）恰等 10.30 → 激活成立；
          · 某日收盘 10.29（1029 分）低于门槛 → 不激活，即使随后收盘大跌也不触发。
    参数：无。
    返回：无（断言）。
    异常：判决与边界不符时断言失败。
    副作用：无。
    """
    holding = _right_holding()
    # 恰等 1.03 激活，但当日回撤条件不成立（收盘未 ≤ 0.97 峰值）→ None 无法区分激活与否；
    # 用后续一根跌到 9.00 的 K 线证明「激活已成立且触发」
    exact_data = _ExitData(
        {
            RIGHT_CODE: [
                _bar("2026-11-20", 1030, 1030),
                _bar("2026-12-02", 1030, 1030),
            ]
        }
    )
    trigger_data = _ExitData(
        {
            RIGHT_CODE: [
                _bar("2026-11-20", 1030, 1030),
                _bar("2026-12-02", 1040, 900),
            ]
        }
    )
    assert RightTrader().should_exit(holding, RIGHT_AS_OF, exact_data) is None
    triggered = RightTrader().should_exit(holding, RIGHT_AS_OF, trigger_data)
    assert triggered is not None, (
        "收盘恰等 10.30（1000×1.03）应算激活；随后收盘 9.00 已回撤 ≥3%，必须触发"
    )
    below_data = _ExitData(
        {
            RIGHT_CODE: [
                _bar("2026-11-20", 1029, 1029),
                _bar("2026-12-02", 1040, 900),
            ]
        }
    )
    assert RightTrader().should_exit(holding, RIGHT_AS_OF, below_data) is None, (
        "收盘最高 10.29 < 10.30，激活不成立，后续再怎么跌也属结构止损、不属移动止盈"
    )


def test_right_retrace_boundary_exactly_zero_point_nine_seven() -> None:
    """回撤门槛边界：当日收盘恰等 peak_high × 0.97 算触发（≤），高 1 分不触发。

    功能：成本 10.00；激活日盘中最高 11.00（1100 分）。
          `1100 × 0.97 = 1067`：
          · 当日收盘 10.67（106700 == 106700）→ 触发；
          · 当日收盘 10.68（106800 > 106700）→ 不触发。
    参数：无。
    返回：无（断言）。
    异常：判决与边界不符时断言失败。
    副作用：无。
    """
    holding = _right_holding()
    at_line = _ExitData(
        {
            RIGHT_CODE: [
                _bar("2026-12-02", 1100, 1067),
            ]
        }
    )
    above_line = _ExitData(
        {
            RIGHT_CODE: [
                _bar("2026-12-02", 1100, 1068),
            ]
        }
    )
    hit = RightTrader().should_exit(holding, RIGHT_AS_OF, at_line)
    assert hit is not None, "收盘恰等 11.00 × 0.97 = 10.67 必须触发（≤ 含等号）"
    miss = RightTrader().should_exit(holding, RIGHT_AS_OF, above_line)
    assert miss is None, "收盘 10.68 高于 10.67，回撤不足 3%，不得触发"


def test_right_ignores_bars_before_buy_date() -> None:
    """建仓日之前的 K 线不计入峰值，也不计入激活判定。

    功能：建仓日 2026-11-20；之前有一根 high=20.00 的 K 线（trade_date 更早），
          持仓期最高 11.00、当日收盘 10.66 → 按持仓期峰值 11.00 触发。
          若错把建仓前 K 线算入峰值（20.00 × 0.97 = 19.40），永远不会触发。
    参数：无。
    返回：无（断言）。
    异常：未触发时断言失败。
    副作用：无。
    """
    data = _ExitData(
        {
            RIGHT_CODE: [
                _bar("2026-10-10", 2000, 1500),
                _bar("2026-11-20", 1100, 1050),
                _bar("2026-12-02", 1068, 1066),
            ]
        }
    )
    decision = RightTrader().should_exit(
        _right_holding(buy_date="2026-11-20"), RIGHT_AS_OF, data
    )
    assert decision is not None, (
        "建仓前 high=20.00 的 K 线不得计入持仓期峰值；按持仓期 11.00 峰值 10.66 应触发"
    )


def test_right_returns_none_without_bars() -> None:
    """取不到持仓期日 K 时不触发、不抛异常。

    功能：空数据端口返回 None；保证插件在个股数据缺失时静默跳过。
    参数：无。
    返回：无（断言）。
    异常：抛异常即断言失败。
    副作用：无。
    """
    assert (
        RightTrader().should_exit(_right_holding(), RIGHT_AS_OF, _ExitData({})) is None
    )


# ---------------------------------------------------------------- 左长 8.4


def test_left_months_eleven_no_exit() -> None:
    """左长 11 个月浮亏不触发（未满 12 个月门槛）。

    功能：建仓 2025-12-01，复盘 2026-11-01（11 个月），当日收盘 9.00 < 10.00 → None。
    参数：无。
    返回：无（断言）。
    异常：触发时断言失败。
    副作用：无。
    """
    data = _ExitData({LEFT_CODE: [_bar("2026-11-01", 950, 900)]})
    decision = LeftLongTrader().should_exit(
        _left_holding(buy_date="2025-12-01"), date(2026, 11, 1), data
    )
    assert decision is None, (
        f"满 11 个月未到 12 个月门槛，不得触发 8.4，实得 {decision!r}"
    )


def test_left_twelve_months_losing_halves_position() -> None:
    """满 12 个月且浮亏 → 卖出 qty // 2，reason `8.4减半`。

    功能：建仓 2025-12-01，复盘 2026-12-01（12 个月），qty=1000、成本 10.00、
          当日收盘 9.50 → 触发；qty=500、reason='8.4减半'、op_type=止损、
          price=None、deferred=True、close_reason=None、source='插件-8.4'。
    参数：无。
    返回：无（断言）。
    异常：任一项不符即断言失败。
    副作用：无。
    """
    data = _ExitData({LEFT_CODE: [_bar("2026-12-01", 960, 950)]})
    decision = LeftLongTrader().should_exit(
        _left_holding(qty=1000, cost_px_cents=1000, buy_date="2025-12-01"),
        date(2026, 12, 1),
        data,
    )
    assert decision is not None, "满 12 个月且收盘 9.50 < 成本 10.00，必须触发 8.4 减半"
    assert decision.qty == 500, f"qty 应减半为 500，实得 {decision.qty}"
    assert decision.reason == "8.4减半", (
        f"reason 必须是 '8.4减半'，实得 {decision.reason!r}"
    )
    assert decision.op_type == OP_TYPE_STOP_LOSS, "8.4 属被动止损类，op_type 取止损"
    assert decision.price_cents is None and decision.deferred is True, "次日开盘执行"
    assert decision.close_reason is None, "5 项枚举不含时间止损，close_reason 留 None"
    assert decision.source == "插件-8.4", f"source 实得 {decision.source!r}"


def test_left_twelve_months_odd_qty_floors_half() -> None:
    """减半股数向下取整（`qty // 2`）：1500 → 750、1001 → 500。

    功能：`sell()` 不检查整手（`traders/base.py::sell` 无 LOT_SIZE 校验），
          本方法按 ADR 逐字用 `qty // 2`，不额外取整百。
    参数：无。
    返回：无（断言）。
    异常：股数不符时断言失败。
    副作用：无。
    """
    data = _ExitData({LEFT_CODE: [_bar("2026-12-01", 960, 950)]})
    trader = LeftLongTrader()
    d1 = trader.should_exit(_left_holding(qty=1500), date(2026, 12, 1), data)
    d2 = trader.should_exit(_left_holding(qty=1001), date(2026, 12, 1), data)
    assert d1 is not None and d1.qty == 750, f"1500 // 2 应为 750，实得 {d1!r}"
    assert d2 is not None and d2.qty == 500, f"1001 // 2 应向下取整为 500，实得 {d2!r}"


def test_left_twelve_months_profit_no_exit() -> None:
    """满 12 个月但当日浮盈（收盘 ≥ 成本价）不触发。

    功能：成本 10.00，收盘 10.00（持平不算浮亏）、10.01（浮盈）均返回 None；
          确认「浮亏」是严格小于。
    参数：无。
    返回：无（断言）。
    异常：触发时断言失败。
    副作用：无。
    """
    trader = LeftLongTrader()
    holding = _left_holding(cost_px_cents=1000, buy_date="2025-12-01")
    flat = _ExitData({LEFT_CODE: [_bar("2026-12-01", 1000, 1000)]})
    gain = _ExitData({LEFT_CODE: [_bar("2026-12-01", 1010, 1001)]})
    assert trader.should_exit(holding, date(2026, 12, 1), flat) is None, (
        "收盘 10.00 恰等成本价，浮亏=收盘<成本不成立，不得触发"
    )
    assert trader.should_exit(holding, date(2026, 12, 1), gain) is None, (
        "收盘 10.01 高于成本 10.00，浮盈状态不触发 8.4"
    )


def test_left_fifteen_months_losing_clears_position() -> None:
    """满 15 个月且浮亏 → 全部清仓，reason `8.4清仓`、qty=SELL_ALL。

    功能：建仓 2025-09-01，复盘 2026-12-01（15 个月），收盘 9.50 < 10.00；
          该日同时满足「≥12 个月」与「≥15 个月」两档 → 取清仓（后者优先），
          只返回一条判定、qty=SELL_ALL(0)、reason='8.4清仓'。
    参数：无。
    返回：无（断言）。
    异常：任一项不符即断言失败。
    副作用：无。
    """
    data = _ExitData({LEFT_CODE: [_bar("2026-12-01", 960, 950)]})
    decision = LeftLongTrader().should_exit(
        _left_holding(qty=1000, cost_px_cents=1000, buy_date="2025-09-01"),
        date(2026, 12, 1),
        data,
    )
    assert decision is not None, "满 15 个月且浮亏必须触发 8.4 清仓"
    assert decision.qty == SELL_ALL, f"清仓 qty 应为 SELL_ALL=0，实得 {decision.qty}"
    assert decision.reason == "8.4清仓", (
        f"reason 必须是 '8.4清仓'，实得 {decision.reason!r}"
    )
    assert decision.op_type == OP_TYPE_STOP_LOSS


def test_left_returns_none_without_bars() -> None:
    """取不到当日日 K 时不触发、不抛异常。

    功能：满 15 个月但数据端口空 → None。
    参数：无。
    返回：无（断言）。
    异常：抛异常即断言失败。
    副作用：无。
    """
    decision = LeftLongTrader().should_exit(
        _left_holding(buy_date="2025-09-01"), date(2026, 12, 1), _ExitData({})
    )
    assert decision is None


@pytest.mark.parametrize(
    ("buy_date", "as_of", "expected"),
    [
        (date(2026, 1, 31), date(2026, 2, 28), 0),  # 2-28 < 31：未走满一个月
        (date(2026, 1, 31), date(2026, 3, 1), 1),  # 3-1 ≥ 对位日期，满 1 个月
        (date(2026, 1, 15), date(2026, 2, 15), 1),  # 同日对位满 1 个月
        (date(2026, 1, 15), date(2026, 2, 14), 0),  # 差一天未满
        (date(2026, 1, 15), date(2026, 1, 15), 0),  # 同日 = 0
        (date(2025, 12, 1), date(2026, 12, 1), 12),  # 满 12 个月
        (date(2025, 12, 1), date(2026, 11, 30), 11),  # 差一天未满 12 个月
        (date(2025, 9, 1), date(2026, 12, 1), 15),  # 满 15 个月
        (date(2026, 3, 1), date(2026, 1, 1), -2),  # as_of 早于建仓日为负
    ],
)
def test_left_held_months_calendar_difference(
    buy_date: date, as_of: date, expected: int
) -> None:
    """自然月差 `_held_months` 的日历边界逐项钉死。

    功能：口径 = 日历整月数，`as_of.day < buy_day` 时减 1（未走满该月）。
    参数：
        buy_date: 建仓日。
        as_of: 复盘日。
        expected: 期望月差。
    返回：无（断言）。
    异常：月差不符即断言失败。
    副作用：无。
    """
    assert _held_months(buy_date, as_of) == expected, (
        f"{buy_date} → {as_of} 自然月差应为 {expected}，实得 {_held_months(buy_date, as_of)}"
    )


# ---------------------------------------------------------------- 部分卖出接线


def test_exit_decision_qty_default_is_sell_all() -> None:
    """`ExitDecision.qty` 带默认值 SELL_ALL，不破坏既有构造点。

    功能：既有 7 参构造（不传 qty）时 qty == SELL_ALL == 0。
    参数：无。
    返回：无（断言）。
    异常：默认值不对时断言失败。
    副作用：无。
    """
    decision = ExitDecision(
        code="600036",
        source="乙-5%线",
        op_type=OP_TYPE_STOP_LOSS,
        price_cents=4090,
        exec_date="2026-12-04",
        deferred=False,
        reason="用例",
    )
    assert decision.qty == SELL_ALL == 0


def test_orders_payload_includes_qty_and_keeps_nine_keys() -> None:
    """`orders_payload` 新增 `qty` 键且既有 9 键一个不少。

    功能：全卖判定输出 qty=0，部分卖出判定输出正数；原有 9 键原样保留。
    参数：无。
    返回：无（断言）。
    异常：键集合或取值不符时断言失败。
    副作用：无。
    """
    only = ExitDecision(
        code=LEFT_CODE,
        source="插件-8.4",
        op_type=OP_TYPE_STOP_LOSS,
        price_cents=None,
        exec_date="2026-12-01",
        deferred=True,
        reason="8.4减半",
        qty=500,
    )
    full = ExitDecision(
        code="600036",
        source="乙-5%线",
        op_type=OP_TYPE_STOP_LOSS,
        price_cents=4090,
        exec_date="2026-12-04",
        deferred=False,
        reason="用例",
    )
    rows = orders_payload([only, full])
    expected_keys = {
        "code",
        "side",
        "source",
        "op_type",
        "price_cents",
        "exec_date",
        "deferred",
        "reason",
        "close_reason",
        "qty",
    }
    assert set(rows[0].keys()) == expected_keys, f"键集合实得 {sorted(rows[0].keys())}"
    assert rows[0]["qty"] == 500, f"部分卖出应输出 qty=500，实得 {rows[0]['qty']}"
    assert rows[1]["qty"] == 0, f"全卖应输出 qty=0，实得 {rows[1]['qty']}"


@pytest.fixture()
def case_dir() -> Iterator[Path]:
    """给出一次用例独占的临时目录，用例结束整目录删除。

    功能：在 `data/tmp/test_exit_plugins/` 下建一次性 uuid 目录，
          与并发 pytest 进程互不干扰。
    参数：无。
    返回：已创建的空目录路径。
    异常：目录创建失败即抛出。
    副作用：创建并最终删除该目录。
    """
    directory = CASE_ROOT / uuid.uuid4().hex[:12]
    directory.mkdir(parents=True, exist_ok=True)
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _build_seed(db_path: Path) -> None:
    """建库、跑生产迁移、灌入 2026-12-04 种子。

    功能：复用生产 db.connect / db.apply_migrations，测试不重写 DDL。
    参数：
        db_path: 目标库路径（父目录须已存在）。
    返回：无。
    异常：迁移或种子失败即抛出。
    副作用：创建库文件与 -wal/-shm 旁文件。
    """
    conn = db.connect(str(db_path))
    try:
        db.apply_migrations(conn, config.MIGRATIONS_DIR)
        conn.executescript(SEED_FILE.read_text(encoding="utf-8"))
        conn.commit()
    finally:
        conn.close()


def test_settle_sells_partial_qty_goes_through_plan_one(case_dir: Path) -> None:
    """部分卖出经 `_plan_one` → `sell(qty=...)` 落库，holding 按契约 §3.2 扣减。

    功能：
        种子 rightlong 600036 持仓 1500 股、cost_px_cents=4306；
        用 `orders_payload` 产出的挂单条目（qty=500）落库：
          · trade 行 qty=500，净得 = 4090×500 − 手续费 − 印花税；
          · holding 剩余 qty=1000、cost_total 扣 ROUND_HALF_UP(4306×500)；
          · 剩余成本价 = ROUND_HALF_UP(剩余成本总额 / 1000)；
          · 部分卖出不得删 ratchet/stopcount 行（只在清仓时删）。
    参数：case_dir: 临时目录。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建临时库并写库。
    """
    db_path = case_dir / "partial_through_cli.db"
    _build_seed(db_path)
    conn = db.connect(str(db_path))
    try:
        conn.execute(
            "UPDATE holding SET qty = 1500, cost_total_cents = 6459500,"
            " cost_px_cents = 4306 WHERE code = ? AND account_id = ?",
            ("600036", "rightlong"),
        )
        conn.commit()
        before_ratchet = conn.execute(
            "SELECT count(*) FROM ratchet WHERE account_id = ?", ("rightlong",)
        ).fetchone()[0]
        before_stopcount = conn.execute(
            "SELECT count(*) FROM stopcount WHERE account_id = ?", ("rightlong",)
        ).fetchone()[0]

        decision = ExitDecision(
            code="600036",
            source="插件-8.4",
            op_type=OP_TYPE_STOP_LOSS,
            price_cents=4090,
            exec_date=AS_OF,
            deferred=False,
            reason="8.4减半",
            close_reason="主动止损",
            qty=500,
        )
        orders = orders_payload([decision])

        # 复刻 trader_run 的 --commit 分支：读账户与持仓、取策略实例再落库
        account = load_account(conn, "rightlong")
        holdings = load_holdings(conn, account.account_id, AS_OF)
        trader = RightTrader()
        trader.conn = conn
        results = settle_sells(
            conn, account, holdings, orders, trader, AS_OF_DATE, AS_OF, NOW_UTC
        )

        trade_row = conn.execute(
            "SELECT qty, price_raw_cents, net_proceeds_cents, fee_cents, tax_cents,"
            " op_type, reason FROM trade WHERE account_id = ? AND code = ?"
            " AND trade_date = ? AND side = ? ORDER BY id DESC LIMIT 1",
            ("rightlong", "600036", AS_OF, "卖出"),
        ).fetchone()
        after = conn.execute(
            "SELECT qty, cost_total_cents, cost_px_cents FROM holding"
            " WHERE code = ? AND account_id = ?",
            ("600036", "rightlong"),
        ).fetchone()
        after_ratchet = conn.execute(
            "SELECT count(*) FROM ratchet WHERE account_id = ?", ("rightlong",)
        ).fetchone()[0]
        after_stopcount = conn.execute(
            "SELECT count(*) FROM stopcount WHERE account_id = ?", ("rightlong",)
        ).fetchone()[0]
    finally:
        conn.close()

    assert trade_row is not None, "部分卖出必须写出一行 trade"
    assert trade_row[0] == 500, f"trade.qty 应为 500，实得 {trade_row[0]}"
    assert trade_row[1] == 4090
    assert trade_row[2] == trade_row[1] * trade_row[0] - trade_row[3] - trade_row[4], (
        "净得恒等式：price × qty − fee − tax == net_proceeds"
    )
    assert trade_row[5] == OP_TYPE_STOP_LOSS
    assert trade_row[6] == "8.4减半"
    assert after is not None, "部分卖出后持仓行必须仍在（不得走删除分支）"
    assert after[0] == 1000, f"剩余股数应为 1500 − 500 = 1000，实得 {after[0]}"
    assert after[1] == 6459500 - 4306 * 500, f"剩余成本总额实得 {after[1]}"
    assert after[2] == 4307, "ROUND_HALF_UP(4306.5) = 4307（内置 round 会得 4306）"
    assert after_ratchet == before_ratchet, "部分卖出不得删 ratchet 行"
    assert after_stopcount == before_stopcount, "部分卖出不得删 stopcount 行"
    assert any(
        item["action"] == "update" and item["table"] == "holding" for item in results
    ), f"回执里应有 holding/update，实得 {results}"


def test_settle_sells_qty_missing_defaults_to_sell_all(case_dir: Path) -> None:
    """挂单条目缺 `qty` 键（旧 9 键格式）时按全卖处理，行为与改动前一致。

    功能：用不带 qty 键的 `_sell_decision` 同构字典落库，seed 中 600036 持仓 1500 股，
          应整笔清仓（holding 行删除、trade.qty=1500）。
    参数：case_dir: 临时目录。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建临时库并写库。
    """
    db_path = case_dir / "legacy_order_no_qty.db"
    _build_seed(db_path)
    conn = db.connect(str(db_path))
    try:
        conn.execute(
            "UPDATE bar SET low_cents = 4000 WHERE code = ? AND trade_date = ?",
            ("600036", AS_OF),
        )
        conn.commit()
        order = {
            "code": "600036",
            "side": "卖出",
            "source": "乙-5%线",
            "op_type": OP_TYPE_STOP_LOSS,
            "price_cents": 4090,
            "exec_date": AS_OF,
            "deferred": False,
            "reason": "用例构造",
            "close_reason": "主动止损",
        }
        account = load_account(conn, "rightlong")
        holdings = load_holdings(conn, account.account_id, AS_OF)
        trader = RightTrader()
        trader.conn = conn
        settle_sells(
            conn, account, holdings, [order], trader, AS_OF_DATE, AS_OF, NOW_UTC
        )
        trade_qty = conn.execute(
            "SELECT qty FROM trade WHERE account_id = ? AND code = ? AND trade_date = ?"
            " AND side = ? ORDER BY id DESC LIMIT 1",
            ("rightlong", "600036", AS_OF, "卖出"),
        ).fetchone()[0]
        holding_row = conn.execute(
            "SELECT qty FROM holding WHERE code = ? AND account_id = ?",
            ("600036", "rightlong"),
        ).fetchone()
    finally:
        conn.close()
    assert trade_qty == 1500, f"缺 qty 键应按全卖处理（1500 股），实得 {trade_qty}"
    assert holding_row is None, "全卖后 holding 行应被删除"


def test_right_should_exit_reads_positive_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """右交取历史 K 线必须传正数 count（DataPort.bars 的 count<=0 返回空列表）。

    功能：用记录入参的桩端口调用 `should_exit`，断言 count > 0；
          避免把「取全部」误写成 count=0 而拿到空列表静默不触发。
    参数：monkeypatch: pytest 夹具。
    返回：无（断言）。
    异常：count <= 0 或未调用即断言失败。
    副作用：无。
    """
    seen: list[int] = []

    class _SpyData(_ExitData):
        def bars(self, code: str, as_of: str, count: int) -> list[dict[str, Any]]:
            seen.append(count)
            return super().bars(code, as_of, count)

    data = _SpyData({RIGHT_CODE: [_bar("2026-11-20", 1080, 1030)]})
    RightTrader().should_exit(_right_holding(), RIGHT_AS_OF, data)
    assert seen and seen[0] > 0, f"应向 bars 传正数 count，实际调用入参 {seen}"
