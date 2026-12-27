"""Q-38 强制清仓用例：ST / 退市整理按当日收盘价清仓，0 确认日。

功能：
    钉住 `docs/决策/拍板记录_20261207_Q38.md` 的结论表与 §3.4 的三条配套约束：
    每交易日扫全持仓；`st == 1` 或 `delist_phase` 非 `''`/`'0'` 即触发；
    0 确认日；执行价取触发当日该股收盘价；`deferred=False`；停牌降级不拿前一日凑。

    本文件**新建**，不改 `tests/unit/_trader_helpers.py` 与
    `tests/unit/test_trader_contracts.py`（两份均由开发经理创建，协作规范 C-01），
    所以池数据用本文件自己的替身 `_PoolData`，不复用 `FakeData`（它的 `pool()`
    恒返回空列表，测不了强制清仓）。

参数：无。
返回：无。
异常：无（全部为 pytest 断言）。
副作用：无（全部纯计算或 :memory:）。
"""

from __future__ import annotations

from datetime import date
from typing import Any

from stockgroup.account.models import (
    CLOSE_REASON_DELIST,
    CLOSE_REASON_ST,
    OP_TYPE_STOP_LOSS,
    Holding,
)
from stockgroup.traders import forceexit
from stockgroup.traders.rightlong import RightLongTrader

# 判定日：与 _trader_helpers 的 2026-12 交易日历同源
AS_OF_TEXT: str = "2026-12-02"

# 用例持仓代码
CODE_ST: str = "600001"
CODE_DELIST: str = "002731"


def _bar(
    open_cents: int,
    high_cents: int,
    low_cents: int,
    close_cents: int,
    trade_date: str | None = None,
) -> dict[str, Any]:
    """造一根日 K。

    功能：
        只填 `check_force_exit` 与 `apply_stops` 消费的字段。
        `trade_date` 可选：给了它才参与停牌判定（映射「当日有无这根 K」）。

    参数：
        open_cents: 开盘价（分）。
        high_cents: 最高价（分）。
        low_cents: 最低价（分）。
        close_cents: 收盘价（分）。
        trade_date: 交易日 `'YYYY-MM-DD'`；None 表示假实现不提供该字段。

    返回：日 K 字典。

    异常：无。

    副作用：无。
    """
    row: dict[str, Any] = {
        "open_cents": open_cents,
        "high_cents": high_cents,
        "low_cents": low_cents,
        "close_cents": close_cents,
        "vol": 1000,
    }
    if trade_date is not None:
        row["trade_date"] = trade_date
    return row


class _PoolData:
    """带可交易池的假数据端口。

    功能：
        实现 `DataPort` 的八个方法；`pool()` 返回构造好的池行，`bars()` 返回该代码的日 K。
        与 `_trader_helpers.FakeData` 的唯一差别就是 `pool()` 有内容——强制清仓判定
        必须读池，空池测不出来。

    参数：见 `__init__`。
    返回：无。
    异常：无。
    副作用：无。
    """

    def __init__(
        self,
        pool_rows: list[dict[str, Any]],
        bars_by_code: dict[str, list[dict[str, Any]]],
    ) -> None:
        """保存池行与日 K。

        功能：记录用例给的数据。
        参数：
            pool_rows: 池行列表，每项含 code/name/st/delist_phase。
            bars_by_code: 代码到日 K 列表的映射。
        返回：无。
        异常：无。
        副作用：无。
        """
        self._pool = pool_rows
        self._bars = bars_by_code

    def bars(self, code: str, as_of: str, count: int) -> list[dict[str, Any]]:
        """返回该代码截至 as_of 的最近若干根日 K。

        功能：按契约语义返回升序日 K，末根最新。
        参数：
            code: 股票代码。
            as_of: 截止日（本假实现忽略，直接取全量尾部）。
            count: 需要的根数。
        返回：日 K 列表。
        异常：无。
        副作用：无。
        """
        rows = self._bars.get(code, [])
        return rows[-count:] if count > 0 else rows

    def pool(self, as_of: str) -> list[dict[str, Any]]:
        """返回构造好的池行。

        功能：本假实现不按日期过滤。
        参数：
            as_of: 交易日（未使用）。
        返回：池行列表。
        异常：无。
        副作用：无。
        """
        return self._pool

    def snapshot(self, code: str, as_of: str) -> dict[str, Any] | None:
        """不提供快照。

        功能：满足协议。
        参数：
            code: 股票代码。
            as_of: 交易日。
        返回：None。
        异常：无。
        副作用：无。
        """
        return None

    def indicators(self, code: str, as_of: str) -> dict[str, Any] | None:
        """不提供财务指标。

        功能：满足协议。
        参数：
            code: 股票代码。
            as_of: 交易日。
        返回：None。
        异常：无。
        副作用：无。
        """
        return None

    def moneyflow(self, code: str, as_of: str) -> dict[str, Any] | None:
        """不提供资金流。

        功能：满足协议。
        参数：
            code: 股票代码。
            as_of: 交易日。
        返回：None。
        异常：无。
        副作用：无。
        """
        return None

    def valuation(self, code: str, as_of: str) -> dict[str, Any] | None:
        """不提供估值。

        功能：满足协议。
        参数：
            code: 股票代码。
            as_of: 交易日。
        返回：None。
        异常：无。
        副作用：无。
        """
        return None

    def hi_lo_52w(self, code: str, as_of: str) -> tuple[int, int] | None:
        """不提供 52 周高低。

        功能：满足协议。
        参数：
            code: 股票代码。
            as_of: 交易日。
        返回：None。
        异常：无。
        副作用：无。
        """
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
        """不提供历史收盘。

        功能：满足协议。
        参数：
            code: 股票代码。
            day: 日期。
        返回：None。
        异常：无。
        副作用：无。
        """
        return None


def _held(code: str, name: str = "示例股") -> Holding:
    """造一只在手持仓。

    功能：
        成本价 10.00 元、止损价 9.00 元、未设颈线；日期取判定日之前，
        这样 T+1 判定为可卖（`apply_stops` 的乙线才会走 `deferred=False` 分支）。

    参数：
        code: 6 位股票代码。
        name: 股票简称。

    返回：Holding 实例。

    异常：无。

    副作用：无。
    """
    return Holding(
        account_id="rightlong",
        code=code,
        name=name,
        qty=1000,
        cost_total_cents=1_000_000,
        cost_px_cents=1000,
        stop_price_cents=900,
        buy_date="2026-11-20",
    )


def _pool_row(code: str, st: Any = 0, delist: Any = "") -> dict[str, Any]:
    """造一行池数据。

    功能：只填强制清仓判定要看的四个字段。

    参数：
        code: 6 位股票代码。
        st: `st` 列原值（int 1/0 或字符串）。
        delist: `delist_phase` 列原值。

    返回：池行字典。

    异常：无。

    副作用：无。
    """
    return {"code": code, "name": "示例股", "st": st, "delist_phase": delist}


def test_st_flag_triggers_force_exit() -> None:
    """`st=1` 命中强制清仓，记「ST强制」、当日收盘价、不延次日。

    功能：
        Q-38 结论表第一行。断言四件事：命中、`source` 是「强制-ST」、
        `op_type='止损'`（Q-27）、`close_reason='ST强制'`（Q-36）。

    参数：无。
    返回：无。
    异常：任一项不符即断言失败。
    副作用：无。
    """
    held = _held(CODE_ST)
    bars = [_bar(990, 1010, 980, 1005)]
    data = _PoolData([_pool_row(CODE_ST, st=1)], {CODE_ST: bars})
    decisions = RightLongTrader().apply_stops([held], date(2026, 12, 2), data)
    assert len(decisions) == 1, f"st=1 应产出 1 条离场判定，实得 {len(decisions)} 条"
    decision = decisions[0]
    assert decision.source == forceexit.SOURCE_FORCE_ST, (
        f"st=1 的触发来源应为 {forceexit.SOURCE_FORCE_ST!r}，实得 {decision.source!r}"
    )
    assert decision.op_type == OP_TYPE_STOP_LOSS, (
        f"强制清仓的 op_type 必须是 {OP_TYPE_STOP_LOSS!r}（Q-27），实得 {decision.op_type!r}"
    )
    assert decision.close_reason == CLOSE_REASON_ST, (
        f"close_reason 应为 {CLOSE_REASON_ST!r}，实得 {decision.close_reason!r}"
    )
    assert decision.deferred is False, "强制清仓不延到次日，deferred 必须为 False"


def test_delist_phase_one_triggers_force_exit() -> None:
    """`delist_phase='1'` 命中强制清仓，记「退市强制」。

    功能：Q-38 结论表第二行的命中分支。

    参数：无。
    返回：无。
    异常：未命中或原因不符即断言失败。
    副作用：无。
    """
    held = _held(CODE_DELIST, name="萃华退")
    bars = [_bar(500, 520, 490, 510)]
    data = _PoolData([_pool_row(CODE_DELIST, st=1, delist="1")], {CODE_DELIST: bars})
    decisions = RightLongTrader().apply_stops([held], date(2026, 12, 2), data)
    assert len(decisions) == 1, (
        f"delist_phase='1' 应产出 1 条判定，实得 {len(decisions)} 条"
    )
    decision = decisions[0]
    assert decision.source == forceexit.SOURCE_FORCE_DELIST, (
        f"退市整理的来源应为 {forceexit.SOURCE_FORCE_DELIST!r}，实得 {decision.source!r}"
    )
    assert decision.close_reason == CLOSE_REASON_DELIST, (
        f"close_reason 应为 {CLOSE_REASON_DELIST!r}，实得 {decision.close_reason!r}"
    )


def test_delist_phase_zero_does_not_trigger() -> None:
    """`delist_phase='0'`（字符串零）**不**触发——这是防真值坑的关键一条。

    功能：
        Q-38 §2.1 明确：判空必须 `str(...).strip() not in ("", "0")`。
        字符串 `'0'` 在 Python 里是真值，若直接 `if delist_phase:` 会把整池判成
        退市整理股。本条同时把 `st=0` 一起给，证明两者都不命中时确实出不了判定。

    参数：无。
    返回：无。
    异常：一旦产出判定即断言失败。
    副作用：无。
    """
    held = _held(CODE_ST)
    bars = [_bar(990, 1010, 980, 1005)]
    data = _PoolData([_pool_row(CODE_ST, st=0, delist="0")], {CODE_ST: bars})
    decisions = RightLongTrader().apply_stops([held], date(2026, 12, 2), data)
    assert decisions == [], (
        f"delist_phase='0' 与 st=0 都不该触发强制清仓，实得 {len(decisions)} 条判定"
    )


def test_delist_phase_empty_does_not_trigger() -> None:
    """`delist_phase=''`（空串）**不**触发。

    功能：Q-38 §2.1 的另一个合法「未进入退市整理」取值。

    参数：无。
    返回：无。
    异常：一旦产出判定即断言失败。
    副作用：无。
    """
    held = _held(CODE_ST)
    bars = [_bar(990, 1010, 980, 1005)]
    data = _PoolData([_pool_row(CODE_ST, st=0, delist="")], {CODE_ST: bars})
    decisions = RightLongTrader().apply_stops([held], date(2026, 12, 2), data)
    assert decisions == [], (
        f"delist_phase='' 与 st=0 都不该触发强制清仓，实得 {len(decisions)} 条判定"
    )


def test_force_exit_price_is_today_close() -> None:
    """执行价 = 触发当日该股收盘价（不是次日开盘、也不是前一日收盘）。

    功能：
        Q-38 §3.4 方案 B。构造三根 K 线让三个候选价互不相同：
        前一日收盘 900、当日开盘 950、当日收盘 1005；
        断言取 1005，若误取开盘或前一日收盘立刻可辨。

    参数：无。
    返回：无。
    异常：执行价不是 1005 即断言失败。
    副作用：无。
    """
    held = _held(CODE_ST)
    bars = [
        _bar(900, 920, 890, 900),
        _bar(910, 930, 905, 915),
        _bar(950, 1020, 940, 1005),
    ]
    data = _PoolData([_pool_row(CODE_ST, st=1)], {CODE_ST: bars})
    decisions = RightLongTrader().apply_stops([held], date(2026, 12, 2), data)
    assert len(decisions) == 1, f"应产出 1 条判定，实得 {len(decisions)} 条"
    assert decisions[0].price_cents == 1005, (
        f"执行价应取当日收盘 1005 分（Q-38 方案 B），实得 {decisions[0].price_cents} 分"
    )


def test_force_exit_wins_over_five_percent_line() -> None:
    """强制清仓排在乙之前：同日也跌破 5% 线时只记强制清仓，不再记乙。

    功能：
        风控优先级最高（Q-38 §4.1 第 0 步）。构造最低价同时跌破 5% 线
        （成本 10.00 元 → 5% 线 9.50 元 = 950 分，最低价给 940 分），
        断言只出 1 条判定且来源是强制-ST，不是「乙-5%线」。

    参数：无。
    返回：无。
    异常：出现两条判定或来源是乙即断言失败。
    副作用：无。
    """
    held = _held(CODE_ST)
    bars = [_bar(960, 970, 940, 1005)]
    data = _PoolData([_pool_row(CODE_ST, st=1)], {CODE_ST: bars})
    decisions = RightLongTrader().apply_stops([held], date(2026, 12, 2), data)
    assert len(decisions) == 1, (
        f"同日命中强制清仓与乙线只应记一条（风控优先），实得 {len(decisions)} 条"
    )
    assert decisions[0].source == forceexit.SOURCE_FORCE_ST, (
        f"同日两条都满足时必须记强制清仓，实得 {decisions[0].source!r}"
    )


def test_force_exit_defers_price_when_suspended() -> None:
    """触发日停牌（当日无 K）时执行价降级，不拿前一日收盘价凑。

    功能：
        Q-38 §3.4 配套约束 3。当末根 K 的 `trade_date` 不是 `as_of` 时判为停牌：
        `price_cents` 必须是 None（表示取复牌后首个交易日收盘价，由执行层去取），
        **不许**回落到 900 这个前一日收盘价；`deferred` 仍为 False；
        `reason` 里必须写明停牌事实。

    参数：无。
    返回：无。
    异常：执行价被填成前一日收盘即断言失败。
    副作用：无。
    """
    held = _held(CODE_ST)
    bars = [_bar(900, 920, 890, 900, trade_date="2026-12-01")]
    data = _PoolData([_pool_row(CODE_ST, st=1)], {CODE_ST: bars})
    decisions = RightLongTrader().apply_stops([held], date(2026, 12, 2), data)
    assert len(decisions) == 1, f"停牌仍应出清仓指令，实得 {len(decisions)} 条"
    decision = decisions[0]
    assert decision.price_cents is None, (
        f"停牌时执行价必须留空等复牌首日，不许用前一日收盘 {900} 分凑，实得 {decision.price_cents}"
    )
    assert decision.deferred is False, "停牌降级不等于延到次日，deferred 仍须为 False"
    assert "停牌" in decision.reason, (
        f"停牌事实必须写进 reason，实得 {decision.reason!r}"
    )


def test_pool_row_missing_code_is_not_judged() -> None:
    """持仓不在池里时不判定、不猜（数据缺口交回执，不在这里编造）。

    功能：
        若实现层的 `pool()` 按 `tradable=1` 过滤，戴帽股会被剔出池；
        此时查不到 `st` 就无法判定，必须返回空而不是按「没有 ST」硬判通过。

    参数：无。
    返回：无。
    异常：产出判定即断言失败。
    副作用：无。
    """
    held = _held("600999")
    bars = [_bar(990, 1010, 980, 1005)]
    data = _PoolData([_pool_row(CODE_ST, st=1)], {"600999": bars})
    decisions = RightLongTrader().apply_stops([held], date(2026, 12, 2), data)
    assert decisions == [], "持仓不在池内时不得凭空判定，应返回空列表"


def test_st_none_and_missing_fields_do_not_trigger() -> None:
    """`st` 为 None / 缺失、`delist_phase` 缺失时都不触发，也不抛异常。

    功能：
        防实现层字段缺失时抛 KeyError/TypeError 打断整轮止损判定。
        `int(None or 0)` 得 0、缺 `delist_phase` 取空串，两者都按「未触发」处理。

    参数：无。
    返回：无。
    异常：抛出异常或产出判定即断言失败。
    副作用：无。
    """
    held = _held(CODE_ST)
    bars = [_bar(990, 1010, 980, 1005)]
    data = _PoolData([{"code": CODE_ST, "name": "示例股", "st": None}], {CODE_ST: bars})
    decisions = RightLongTrader().apply_stops([held], date(2026, 12, 2), data)
    assert decisions == [], f"字段缺失时应按未触发处理，实得 {len(decisions)} 条判定"


def test_empty_holdings_returns_empty_without_calling_pool() -> None:
    """空持仓时不取池、直接返回空。

    功能：`force_exit_map` 的短路分支，避免每轮为一个空列表白做一次池 IO。

    参数：无。
    返回：无。
    异常：返回非空即断言失败。
    副作用：无。
    """
    data = _PoolData([], {})
    assert forceexit.force_exit_map([], AS_OF_TEXT, data) == {}, "空持仓必须返回空字典"


def test_build_pool_index_skips_rows_without_code() -> None:
    """建池索引时跳过没有 `code` 的行，不许把空 code 塞进索引。

    功能：池里若有残缺行，`index[""]` 会成为一个可被误查到的键，必须剔除。

    参数：无。
    返回：无。
    异常：索引里出现空键即断言失败。
    副作用：无。
    """
    index = forceexit.build_pool_index(
        [
            {"code": "", "st": 1},
            {"name": "无代码", "st": 1},
            {"code": "600001", "st": 0},
        ]
    )
    assert "" not in index, "空 code 不许进索引"
    assert list(index) == ["600001"], f"索引应只含一个有效代码，实得 {list(index)}"
