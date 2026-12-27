"""右交亏损股资格过滤与 `indicators()` 回退规则的用例。

功能：
    钉住 2026-12-09 W82 的两处改动，都是「不测就会静默跑偏」的口径：
    ① `right.scan_shape_pool` 的亏损股资格过滤（`np_ttm < 0` 或
       `np_kcf_ttm < 0` 剔除、任一字段空值也剔除），且必须在取 K 线**之前**执行；
    ② `HubDataPort.indicators()` 按「不晚于 as_of 的最近一份」回退，
       不许读到晚于 as_of 的份（那是偷看未来），也不许读 `_latest` 副本。

参数：无（pytest 收集）。

返回：无。

异常：断言失败即 AssertionError。

副作用：
    只在仓库内 `data/_w82_verify_*` 临时目录下造 CSV 与空库（本机系统临时区
    被沙箱 ACL 拒），用例结束即删；不碰 `data/` 下正式文件与只读区。

依据：
    `contracts/trader-contracts.md` §3.3 验收（二期）与契约漏斗；
    原脚本 `D:/AI文档/BOT/groups/股票投资组/右侧交易员/data/scan_core.py:144-161`；
    `contracts/csv-contracts.md` §3.2。
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import uuid
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from stockgroup import config
from stockgroup.data import csvio, port_impl
from stockgroup.data.contracts import INDICATORS_COLUMNS
from stockgroup.traders import right

# 仓库根：自建临时目录要落在仓库内（系统临时区被沙箱 ACL 拒）
_REPO_ROOT: Path = Path(__file__).resolve().parents[2]

# 财务指标表的契约列（33 列），**按只读区磁盘 `indicators_*.csv` 表头逐字抄写**，
# 不从 `contracts.INDICATORS_COLUMNS` 取值——理由同下面的 `_DERIVED_HEADER_ON_DISK`：
# 测试拿生产常量当期望值，生产常量自己写错测试也跟着错，等于没测。
# 本文件此前的写法正是 `INDICATORS_COLUMNS_REF = INDICATORS_COLUMNS`，测试工程师
# W86 用「把生产常量里测试不读的 `eps` 改成 `eps_typo`」实测 38 条全绿漏拦，
# 故改为独立字面量，并补 `test_indicators_columns_match_disk_header` 做异源对照。
_INDICATORS_HEADER_ON_DISK: tuple[str, ...] = (
    "code",
    "name",
    "report_date",
    "report_name",
    "eps",
    "eps_ly",
    "eps_ttm",
    "eps_kcf",
    "bps",
    "np_ytd",
    "np_ly",
    "np_ttm",
    "np_kcf_ytd",
    "np_kcf_ttm",
    "rev_ytd",
    "rev_ly",
    "rev_ttm",
    "rev_yoy",
    "np_yoy",
    "kcf_yoy",
    "roe_w",
    "roe_kcf",
    "net_margin",
    "gross_margin",
    "debt_ratio",
    "cfps",
    "close",
    "pb",
    "pe_ttm",
    "pe_status",
    "np_total",
    "cf_to_np",
    "cf_to_np_status",
)

INDICATORS_COLUMNS_REF: tuple[str, ...] = _INDICATORS_HEADER_ON_DISK

# `derived_latest.csv` 的 16 列磁盘列序，**按实际文件表头逐字抄写**，
# 不从 `port_impl.DERIVED_COLUMNS` 取值——若测试用生产常量当期望值，
# 生产常量自己写错了测试也会跟着错，等于没测（本文件的变异注入实证：
# 用同源常量时「deduct_q 与 np_parent_q 换位」这个错法 36 条全绿）。
_DERIVED_HEADER_ON_DISK: tuple[str, ...] = (
    "code",
    "name",
    "period",
    "rev_q",
    "cost_q",
    "np_parent_q",
    "deduct_q",
    "kcf_q",
    "gross_margin_q",
    "rev_ytd",
    "np_parent_ytd",
    "deduct_ytd",
    "kcf_ytd",
    "np_qoq",
    "deduct_qoq",
    "rev_qoq",
)

# 测试里构造派生行用磁盘列序；同时另有一条用例断言生产常量与它逐字相等
DERIVED_COLUMNS_REF: tuple[str, ...] = _DERIVED_HEADER_ON_DISK

# ===== 第一组：亏损股资格过滤（`right.scan_shape_pool`） =====

# 度量用的交易日：与 12-03 实跑同一天，便于与契约基准对照
AS_OF: date = date(2026, 12, 3)

# 每只票给 300 根 K 线：够 RIGHT_MIN_BARS（135）与 RIGHTLONG_MIN_BARS（130）
BARS_LEN: int = 300


def _make_bars(code: str, close_cents: int, low_cents: int) -> list[dict[str, Any]]:
    """造一段能让 `scan_shape_pool` 走完前置判定的日 K。

    功能：
        末根必须是 `as_of` 当天（否则按 `no_data` 计），且收盘相对区间最低价
        涨跌幅由调用方指定——用它把票推到 `pool_out` 或继续往形态判定走。
        中间价位全部取 `low_cents`，让 52 周窗口最低价就是它。

    参数：
        code: 股票代码（仅用于回填 trade_date 之外的字段，本函数不使用）。
        close_cents: 末根收盘价（分）。
        low_cents: 区间最低价（分）。

    返回：日 K 列表（升序，末根为 AS_OF）。

    异常：无。

    副作用：无。
    """
    bars: list[dict[str, Any]] = []
    for index in range(BARS_LEN):
        # 末根用真日期，前面的用递增假日期（判定只看末根的 trade_date）
        day = (
            AS_OF.strftime("%Y-%m-%d")
            if index == BARS_LEN - 1
            else f"2025-01-{(index % 28) + 1:02d}"
        )
        price = close_cents if index == BARS_LEN - 1 else low_cents
        bars.append(
            {
                "trade_date": day,
                "open_cents": price,
                "high_cents": price,
                "low_cents": price if index == BARS_LEN - 1 else low_cents,
                "close_cents": price,
                "vol": 1_000_000,
            }
        )
    return bars


class _FakePort:
    """假数据端口：只提供 pool / indicators / bars 三件，并记录 bars 的调用。

    功能：
        三个方法的返回值由构造参数决定；`bars_calls` 记录被问过哪些代码，
        用来断言「亏损股根本不进 K 线环节」（顺序即契约漏斗的先后）。

    参数：见 `__init__`。

    返回：无。

    异常：无。

    副作用：每调一次 `bars` 就往 `bars_calls` 追加一个代码。
    """

    def __init__(
        self,
        pool: list[dict[str, Any]],
        indicators: dict[str, dict[str, Any] | None],
        bars: dict[str, list[dict[str, Any]]] | None = None,
    ) -> None:
        """记下三件假数据。

        功能：初始化。
        参数：
            pool: 标的池行列表。
            indicators: `code -> 指标字典或 None`。
            bars: `code -> 日 K 列表`；不传时每个代码都返回空列表。
        返回：无。
        异常：无。
        副作用：无。
        """
        self._pool = pool
        self._indicators = indicators
        self._bars = bars or {}
        # 被问过 K 线的代码，顺序即调用顺序
        self.bars_calls: list[str] = []

    def pool(self, as_of: str) -> list[dict[str, Any]]:
        """返回预置的标的池。

        功能：满足协议。
        参数：as_of: 复盘日（本方法不使用）。
        返回：池行列表。
        异常：无。
        副作用：无。
        """
        return list(self._pool)

    def indicators(self, code: str, as_of: str) -> dict[str, Any] | None:
        """返回预置的财务指标。

        功能：满足协议。
        参数：
            code: 股票代码。
            as_of: 复盘日（本方法不使用）。
        返回：指标字典或 None。
        异常：无。
        副作用：无。
        """
        return self._indicators.get(code)

    def bars(self, code: str, as_of: str, count: int) -> list[dict[str, Any]]:
        """返回预置的日 K，并记下被问过的代码。

        功能：满足协议；同时充当「是否进到 K 线环节」的探针。
        参数：
            code: 股票代码。
            as_of: 复盘日（本方法不使用）。
            count: 需要的根数。
        返回：日 K 列表；未预置时返回空列表。
        异常：无。
        副作用：写 `bars_calls`。
        """
        self.bars_calls.append(code)
        rows = self._bars.get(code, [])
        return rows[-count:] if count > 0 else rows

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

    def snapshot(self, code: str, as_of: str) -> dict[str, Any] | None:
        """假实现：选股段不消费快照。"""
        del code, as_of
        return None

    def moneyflow(self, code: str, as_of: str) -> dict[str, Any] | None:
        """假实现：选股段不消费资金流。"""
        del code, as_of
        return None

    def valuation(self, code: str, as_of: str) -> dict[str, Any] | None:
        """假实现：选股段不消费估值。"""
        del code, as_of
        return None

    def hi_lo_52w(self, code: str, as_of: str) -> tuple[int, int] | None:
        """假实现：选股段不消费 52 周高低。"""
        del code, as_of
        return None

    def close_on(self, code: str, day: str) -> int | None:
        """假实现：选股段不消费历史收盘。"""
        del code, day
        return None


def _pool_row(
    code: str, name: str = "", st: int = 0, delist: str = "0"
) -> dict[str, Any]:
    """造一行标的池记录。

    功能：只填 `scan_shape_pool` 用到的四个字段。

    参数：
        code: 股票代码。
        name: 证券简称。
        st: ST 标记。
        delist: 退市整理标记。

    返回：池行字典。

    异常：无。

    副作用：无。
    """
    return {"code": code, "name": name or code, "st": st, "delist_phase": delist}


def _ind(np_ttm: Any, np_kcf_ttm: Any) -> dict[str, Any]:
    """造一份只含两列判据的财务指标字典。

    功能：让用例专注于亏损判据，不掺入其它列。

    参数：
        np_ttm: 归母净利润（TTM）原值。
        np_kcf_ttm: 扣非归母净利润（TTM）原值。

    返回：指标字典。

    异常：无。

    副作用：无。
    """
    return {"np_ttm": np_ttm, "np_kcf_ttm": np_kcf_ttm}


def test_np_ttm_negative_is_excluded() -> None:
    """净利润（TTM）为负的票必须被剔出形态池。

    功能：判据原文第一条 `np_ttm < 0` 不合格。
    参数：无。
    返回：无。
    异常：该票进了形态池即断言失败。
    副作用：无。
    """
    port = _FakePort([_pool_row("000001")], {"000001": _ind("-1.5", "0.8")})
    rows, stat = right.scan_shape_pool(AS_OF, port)
    assert port.bars_calls == [], "亏损股不许进入取 K 线环节"
    assert rows == []
    assert stat["loss_excluded"] == 1
    # 只有净利润为负，扣非为正
    assert stat["loss_np_neg"] == 1
    assert stat["loss_kcf_neg"] == 0


def test_np_kcf_negative_is_excluded() -> None:
    """扣非净利润（TTM）为负的票必须被剔出形态池。

    功能：判据原文第一条 `np_kcf_ttm < 0` 同样不合格。
    参数：无。
    返回：无。
    异常：该票进了形态池即断言失败。
    副作用：无。
    """
    port = _FakePort([_pool_row("000002")], {"000002": _ind("2.0", "-0.1")})
    rows, stat = right.scan_shape_pool(AS_OF, port)
    assert port.bars_calls == []
    assert rows == []
    assert stat["loss_excluded"] == 1
    assert stat["loss_kcf_neg"] == 1
    assert stat["loss_np_neg"] == 0


def test_both_negative_counts_once_in_loss_excluded() -> None:
    """两列都为负时 `loss_excluded` 只计 1 只，两个分类计数各计 1。

    功能：
        同一只票可同时命中两者，集合去重后只算 1 只——若按分类求和当总数，
        漏斗的逐级减法会算出负数。

    参数：无。
    返回：无。
    异常：`loss_excluded` 不等于 1 即断言失败。
    副作用：无。
    """
    port = _FakePort([_pool_row("000003")], {"000003": _ind("-2.0", "-3.0")})
    _, stat = right.scan_shape_pool(AS_OF, port)
    assert stat["loss_excluded"] == 1
    assert stat["loss_np_neg"] == 1
    assert stat["loss_kcf_neg"] == 1


@pytest.mark.parametrize(
    ("np_ttm", "np_kcf_ttm"),
    [
        ("", "1.0"),
        ("1.0", ""),
        ("-", "1.0"),
        ("nan", "1.0"),
        ("NaN", "1.0"),
        ("abc", "1.0"),
    ],
)
def test_missing_fin_field_is_excluded_not_passed(np_ttm: str, np_kcf_ttm: str) -> None:
    """任一字段为空或非法时按缺失剔除，**不默认放行**。

    功能：
        判据原文「任一字段为空 → 记为 missing 并剔除（不默认放行）」。
        这是最容易被写成 `if n is not None and n < 0` 而悄悄放行的地方。

    参数：
        np_ttm: 归母净利润原值。
        np_kcf_ttm: 扣非归母净利润原值。

    返回：无。

    异常：该票进了形态池即断言失败。

    副作用：无。
    """
    port = _FakePort([_pool_row("000004")], {"000004": _ind(np_ttm, np_kcf_ttm)})
    rows, stat = right.scan_shape_pool(AS_OF, port)
    assert port.bars_calls == []
    assert rows == []
    assert stat["np_missing"] == 1
    assert stat["loss_excluded"] == 0


def test_indicators_none_is_excluded_as_missing() -> None:
    """`indicators()` 返回 None 时按缺失剔除。

    功能：财务表整份取不到（或该股不在表内）不得视为「不亏损」。
    参数：无。
    返回：无。
    异常：该票进了形态池即断言失败。
    副作用：无。
    """
    port = _FakePort([_pool_row("000005")], {"000005": None})
    rows, stat = right.scan_shape_pool(AS_OF, port)
    assert rows == []
    assert stat["np_missing"] == 1


def test_zero_np_is_not_loss() -> None:
    """`np_ttm == 0` 不算亏损（判据是严格小于 0）。

    功能：
        原脚本写 `if n < 0`，0 不命中。若误写成 `<= 0`，全池会多剔掉
        一批盈亏恰好打平的票。

    参数：无。
    返回：无。
    异常：该票未进入 K 线环节即断言失败。
    副作用：无。
    """
    port = _FakePort(
        [_pool_row("000006")],
        {"000006": _ind("0", "0")},
        {"000006": _make_bars("000006", close_cents=1_000, low_cents=2_000)},
    )
    right.scan_shape_pool(AS_OF, port)
    assert port.bars_calls == ["000006"], "0 不算亏损，应进入 K 线环节"
    assert port._indicators["000006"] is not None


def test_qualified_stock_reaches_pool_out() -> None:
    """两列都为正的票进入 K 线环节，并按 52 周低点过滤计 `pool_out`。

    功能：
        验证过滤后的正常路径没被写坏：涨幅 100%（1000 相对 2000 反向不该出现，
        这里用收盘 4000 / 最低 2000 = +100%）超过 15% 应计 `pool_out`。

    参数：无。
    返回：无。
    异常：计数不符即断言失败。
    副作用：无。
    """
    port = _FakePort(
        [_pool_row("000007")],
        {"000007": _ind("1.0", "1.0")},
        {"000007": _make_bars("000007", close_cents=4_000, low_cents=2_000)},
    )
    rows, stat = right.scan_shape_pool(AS_OF, port)
    assert port.bars_calls == ["000007"]
    assert stat["pool_out"] == 1
    assert stat["qual"] == 1
    assert rows == []


def test_total_counts_after_st_and_delist() -> None:
    """`total` 是剔 ST / 退市**之后**的只数，与契约漏斗第 1 项口径一致。

    功能：
        契约写 `4,424 − 1,484 − 13 = 2,927`，4,424 是剔 ST/退市后的数。
        若把 ST 与退市算进 `total`，逐级减法就永远对不上。

    参数：无。
    返回：无。
    异常：`total` 不等于 2 即断言失败。
    副作用：无。
    """
    pool = [
        _pool_row("000010"),
        _pool_row("000011"),
        _pool_row("000012", st=1),
        _pool_row("000013", delist="1"),
    ]
    indicators: dict[str, dict[str, Any] | None] = {
        "000010": _ind("1.0", "1.0"),
        "000011": _ind("1.0", "1.0"),
        "000012": _ind("1.0", "1.0"),
        "000013": _ind("1.0", "1.0"),
    }
    bars = {
        "000010": _make_bars("000010", close_cents=4_000, low_cents=2_000),
        "000011": _make_bars("000011", close_cents=4_000, low_cents=2_000),
    }
    port = _FakePort(pool, indicators, bars)
    _, stat = right.scan_shape_pool(AS_OF, port)
    assert stat["st_excluded"] == 1
    assert stat["delist_excluded"] == 1
    assert stat["total"] == 2, "total 应为剔 ST/退市后的只数"
    # ST 与退市的票根本不该被问 K 线
    assert sorted(port.bars_calls) == ["000010", "000011"]


def test_funnel_subtraction_balances() -> None:
    """契约漏斗的逐级减法必须归零。

    功能：
        `total − loss_excluded − np_missing = qual`，且
        `qual − no_data − too_short − pool_out − no_shape − graded` 不出现负数，
        `graded = tier_a + tier_b + tier_c + tier_d`。

    参数：无。
    返回：无。
    异常：任一等式不成立即断言失败。
    副作用：无。
    """
    pool = [
        _pool_row("000020"),
        _pool_row("000021"),
        _pool_row("000022"),
        _pool_row("000023"),
    ]
    indicators: dict[str, dict[str, Any] | None] = {
        "000020": _ind("1.0", "1.0"),
        "000021": _ind("-1.0", "1.0"),
        "000022": _ind("1.0", "-1.0"),
        "000023": _ind("", "1.0"),
    }
    bars = {"000020": _make_bars("000020", close_cents=4_000, low_cents=2_000)}
    port = _FakePort(pool, indicators, bars)
    _, stat = right.scan_shape_pool(AS_OF, port)
    assert stat["total"] - stat["loss_excluded"] - stat["np_missing"] == stat["qual"]
    assert (
        stat["graded"]
        == stat["tier_a"] + stat["tier_b"] + stat["tier_c"] + stat["tier_d"]
    )
    assert stat["qual"] == 1


def test_stat_declares_contract_funnel_keys() -> None:
    """统计字典必须含契约漏斗与亏损过滤用到的全部键。

    功能：
        缺键会让对账脚本在取值时直接 KeyError，而「少报一个键」这种缺陷
        从数字上完全看不出来。

    参数：无。
    返回：无。
    异常：缺任一键即断言失败。
    副作用：无。
    """
    port = _FakePort([_pool_row("000030")], {"000030": _ind("1.0", "1.0")})
    _, stat = right.scan_shape_pool(AS_OF, port)
    required = {
        "total",
        "st_excluded",
        "delist_excluded",
        "loss_excluded",
        "np_missing",
        "loss_np_neg",
        "loss_kcf_neg",
        "qual",
        "no_data",
        "too_short",
        "pool_out",
        "no_shape",
        "no_break",
        "graded",
        "tier_a",
        "tier_b",
        "tier_c",
        "tier_d",
    }
    assert required <= set(stat), f"统计字典缺键：{sorted(required - set(stat))}"


# ===== 第二组：`_loss_flags` 与 `_fin_decimal` 的单点行为 =====


@pytest.mark.parametrize(
    ("indicators", "expected"),
    [
        (None, (True, False, False)),
        ({}, (True, False, False)),
        ({"np_ttm": "1.0"}, (True, False, False)),
        ({"np_ttm": "1.0", "np_kcf_ttm": "1.0"}, (False, False, False)),
        ({"np_ttm": "-1.0", "np_kcf_ttm": "1.0"}, (False, True, False)),
        ({"np_ttm": "1.0", "np_kcf_ttm": "-1.0"}, (False, False, True)),
        ({"np_ttm": "-1.0", "np_kcf_ttm": "-1.0"}, (False, True, True)),
        ({"np_ttm": "0", "np_kcf_ttm": "0"}, (False, False, False)),
    ],
)
def test_loss_flags_matrix(
    indicators: dict[str, Any] | None, expected: tuple[bool, bool, bool]
) -> None:
    """`_loss_flags` 在各组合下的三元组结果。

    功能：把判据的「缺失 / 净利为负 / 扣非为负」三种状态逐一钉死。
    参数：
        indicators: 财务指标字典或 None。
        expected: 期望的 (缺字段, 净利为负, 扣非为负)。
    返回：无。
    异常：结果不符即断言失败。
    副作用：无。
    """
    assert right._loss_flags(indicators) == expected


@pytest.mark.parametrize("raw", ["", "-", "nan", "NaN", "   ", "abc"])
def test_fin_decimal_rejects_empty_and_garbage(raw: str) -> None:
    """空值与非法文本一律转成 None，不静默补 0。

    功能：补 0 会让缺数据的票被判成「不亏损」而放行。
    参数：raw: 字段原值。
    返回：无。
    异常：结果不是 None 即断言失败。
    副作用：无。
    """
    assert right._fin_decimal(raw) is None


def test_fin_decimal_keeps_sign() -> None:
    """`_fin_decimal` 必须保留符号，且走 Decimal 不丢精度。

    功能：亏损判定只比正负，但符号一旦丢失判断就全反。
    参数：无。
    返回：无。
    异常：符号或数值不符即断言失败。
    副作用：无。
    """
    assert right._fin_decimal("-0.0000001") == Decimal("-0.0000001")
    tiny = right._fin_decimal("-0.0000001")
    assert tiny is not None and tiny < 0
    assert right._fin_decimal("1.5") == Decimal("1.5")


# ===== 第三组：`indicators()` 的日期份回退规则 =====

# 测试用交易日：该日只造 12-01 与 12-02 两份财务表
FALLBACK_AS_OF: str = "2026-12-03"


def _write_csv(path: Path, columns: tuple[str, ...], rows: list[list[str]]) -> None:
    """写一份带表头的最小 CSV（UTF-8 无 BOM）。

    功能：按给定列序写表头，再写数据行。
    参数：
        path: 目标路径。
        columns: 列名顺序。
        rows: 数据行，每行字段数与 columns 等长。
    返回：无。
    异常：无。
    副作用：写文件。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [",".join(columns)] + [",".join(row) for row in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _indicator_row(code: str, np_ttm: str, np_kcf_ttm: str) -> list[str]:
    """造一行财务指标，未用到的列填空串。

    功能：只填 code / name / np_ttm / np_kcf_ttm 四个字段。
    参数：
        code: 股票代码。
        np_ttm: 归母净利润（TTM）。
        np_kcf_ttm: 扣非净利润（TTM）。
    返回：与 INDICATORS_COLUMNS 等长的字段列表。
    异常：无。
    副作用：无。
    """
    values = {column: "" for column in INDICATORS_COLUMNS_REF}
    values["code"] = code
    values["name"] = code
    values["np_ttm"] = np_ttm
    values["np_kcf_ttm"] = np_kcf_ttm
    return [values[column] for column in INDICATORS_COLUMNS_REF]


def _derived_row(code: str, period: str, deduct_q: str, deduct_qoq: str) -> list[str]:
    """造一行财务派生表，未用到的列填空串。

    功能：只填 code / name / period / deduct_q / deduct_qoq。
    参数：
        code: 股票代码。
        period: 报告期，如 `2026Q3`。
        deduct_q: 单季扣非。
        deduct_qoq: 单季扣非环比。
    返回：与 DERIVED_COLUMNS_REF 等长的字段列表。
    异常：无。
    副作用：无。
    """
    values = {column: "" for column in DERIVED_COLUMNS_REF}
    values["code"] = code
    values["name"] = code
    values["period"] = period
    values["deduct_q"] = deduct_q
    values["deduct_qoq"] = deduct_qoq
    return [values[column] for column in DERIVED_COLUMNS_REF]


@pytest.fixture()
def hub_dir() -> Iterator[Path]:
    """造一个最小的 data_hub 目录骨架与一份空行情库。

    功能：
        只建 `HubDataPort.__init__` 校验必需的两个东西：`bar` 表的库文件、
        data_hub 根目录。各用例再往里写各自要测的 CSV。

        **不用 pytest 的 `tmp_path`**：本机沙箱 ACL 会把系统临时区拒掉
        （`PermissionError: [WinError 5]`，`test_close_reason.py:17`、
        `test_w55_verify.py:45` 都已记过同一个坑），故在仓库内自建临时目录。

    参数：无。

    返回：data_hub 根目录路径（用例结束后整个目录被删掉）。

    异常：无。

    副作用：写临时文件与临时库；退出时清理。
    """
    base = _REPO_ROOT / "data" / f"_w82_verify_{os.getpid()}_{uuid.uuid4().hex[:8]}"
    db_path = base / "probe.db"
    root = base / "data_hub"
    try:
        root.mkdir(parents=True)
        (root / port_impl.INDICATORS_SUBDIR).mkdir(parents=True)
        (root / port_impl.DERIVED_SUBDIR).mkdir(parents=True)
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("CREATE TABLE bar (kind TEXT, code TEXT, trade_date TEXT)")
            conn.commit()
        finally:
            conn.close()
        (base / "db_path.txt").write_text(str(db_path), encoding="utf-8")
        yield root
    finally:
        # 用例失败也要清干净，不留垃圾在 data/ 下
        if base.exists():
            shutil.rmtree(base, ignore_errors=True)


def _port(hub_dir: Path) -> port_impl.HubDataPort:
    """按夹具造的目录与库实例化端口。

    功能：把 `hub_dir` 与同目录下的探针库一起传给构造函数。
    参数：hub_dir: data_hub 根目录。
    返回：端口实例。
    异常：库或路径不对时由构造函数抛出。
    副作用：打开 SQLite 连接。
    """
    db_path = (hub_dir.parent / "db_path.txt").read_text(encoding="utf-8")
    return port_impl.HubDataPort(db_path=db_path, hub_dir=hub_dir)


def test_indicators_falls_back_to_earlier_dated_file(hub_dir: Path) -> None:
    """当日没有财务表时，回退到「不晚于 as_of 的最近一份」。

    功能：
        W82 的核心改动。12-03 没有 `indicators_20261203.csv`，此前直接返回
        None（右交亏损过滤会因此把全池剔光），现在应回退到 12-01 那份。

    参数：hub_dir: data_hub 根目录。
    返回：无。
    异常：返回 None 或 source_date 不是 20261201 即断言失败。
    副作用：无。
    """
    _write_csv(
        hub_dir / port_impl.INDICATORS_SUBDIR / "indicators_20261201.csv",
        INDICATORS_COLUMNS_REF,
        [_indicator_row("000001", "434.8", "434.79")],
    )
    port = _port(hub_dir)
    try:
        payload = port.indicators("000001", FALLBACK_AS_OF)
    finally:
        port.close()
    assert payload is not None, "12-03 应回退到 12-01 那份，不该返回 None"
    assert payload["source_date"] == "20261201"
    assert payload["np_ttm"] == "434.8"


def test_indicators_picks_latest_not_after_as_of(hub_dir: Path) -> None:
    """多份候选时取日期最大的那一份，但不是晚于 as_of 的。

    功能：1201 与 1202 都在 as_of 之前，应取 1202。
    参数：hub_dir: data_hub 根目录。
    返回：无。
    异常：source_date 不是 20261202 即断言失败。
    副作用：无。
    """
    for day, value in (("20261201", "1.0"), ("20261202", "2.0")):
        _write_csv(
            hub_dir / port_impl.INDICATORS_SUBDIR / f"indicators_{day}.csv",
            INDICATORS_COLUMNS_REF,
            [_indicator_row("000001", value, value)],
        )
    port = _port(hub_dir)
    try:
        payload = port.indicators("000001", FALLBACK_AS_OF)
    finally:
        port.close()
    assert payload is not None
    assert payload["source_date"] == "20261202"
    assert payload["np_ttm"] == "2.0"


def test_indicators_never_reads_future_file(hub_dir: Path) -> None:
    """晚于 as_of 的份绝不许读——那是偷看未来。

    功能：
        只放 12-04 与 12-07 两份（都晚于 12-03），应返回 None。
        若实现写成「取最近一份」而不加 `<= as_of` 的上界，这里就会读到未来数据。

    参数：hub_dir: data_hub 根目录。
    返回：无。
    异常：返回了任何字典即断言失败。
    副作用：无。
    """
    for day in ("20261204", "20261207"):
        _write_csv(
            hub_dir / port_impl.INDICATORS_SUBDIR / f"indicators_{day}.csv",
            INDICATORS_COLUMNS_REF,
            [_indicator_row("000001", "9.9", "9.9")],
        )
    port = _port(hub_dir)
    try:
        assert port.indicators("000001", FALLBACK_AS_OF) is None
    finally:
        port.close()


def test_indicators_ignores_latest_copy(hub_dir: Path) -> None:
    """`indicators_latest.csv` 不参与回退。

    功能：
        该文件随当日刷新，回放历史日期时读它等于读未来。目录里只有它、没有
        日期份时，应返回 None。

    参数：hub_dir: data_hub 根目录。
    返回：无。
    异常：返回了字典即断言失败。
    副作用：无。
    """
    _write_csv(
        hub_dir / port_impl.INDICATORS_SUBDIR / "indicators_latest.csv",
        INDICATORS_COLUMNS_REF,
        [_indicator_row("000001", "9.9", "9.9")],
    )
    port = _port(hub_dir)
    try:
        assert port.indicators("000001", FALLBACK_AS_OF) is None
    finally:
        port.close()


def test_indicators_merges_derived_columns(hub_dir: Path) -> None:
    """回退生效后仍要把 `derived` 的 period / deduct_q / deduct_qoq 并进来。

    功能：
        这段代码此前因为「当日无文件直接返回 None」从未被执行过，列序写错会抛
        `ContractError`。本用例让 `indicators()` 真的走到派生表合并，钉住列序。

    参数：hub_dir: data_hub 根目录。
    返回：无。
    异常：缺派生列即断言失败。
    副作用：无。
    """
    _write_csv(
        hub_dir / port_impl.INDICATORS_SUBDIR / "indicators_20261201.csv",
        INDICATORS_COLUMNS_REF,
        [_indicator_row("000001", "434.8", "434.79")],
    )
    _write_csv(
        hub_dir / port_impl.DERIVED_SUBDIR / port_impl.DERIVED_LATEST_FILE,
        DERIVED_COLUMNS_REF,
        [
            _derived_row("000001", "2026Q2", "1.0", "1.0"),
            _derived_row("000001", "2026Q3", "2.0", "2.0"),
        ],
    )
    port = _port(hub_dir)
    try:
        payload = port.indicators("000001", FALLBACK_AS_OF)
    finally:
        port.close()
    assert payload is not None
    assert payload["period"] == "2026Q3", "同期多行时应取最大报告期"
    assert payload["deduct_q"] == "2.0"
    assert payload["deduct_qoq"] == "2.0"


def test_indicators_none_for_unknown_code(hub_dir: Path) -> None:
    """命中份存在但表里没有该股时返回 None。

    功能：不得编造空字典——空字典会让上层误以为「有财务数据」。
    参数：hub_dir: data_hub 根目录。
    返回：无。
    异常：返回非 None 即断言失败。
    副作用：无。
    """
    _write_csv(
        hub_dir / port_impl.INDICATORS_SUBDIR / "indicators_20261201.csv",
        INDICATORS_COLUMNS_REF,
        [_indicator_row("000001", "1.0", "1.0")],
    )
    port = _port(hub_dir)
    try:
        assert port.indicators("600999", FALLBACK_AS_OF) is None
    finally:
        port.close()


# ===== 第四组：派生表列序常量与磁盘真身一致 =====


def test_derived_columns_match_disk_header() -> None:
    """`port_impl.DERIVED_COLUMNS` 必须与只读区磁盘上那份文件的实际表头逐字相等。

    功能：
        `csvio.validate_columns` 严格比列序。这个常量原先是从
        `("code","name") + DERIVED_MERGE_COLUMNS + (其余)` 拼出来的，拼出的顺序
        与磁盘不符会抛 `ContractError`；而因为 `indicators()` 在 12-03 直接返回
        None，这段代码此前从未执行，错误一直潜伏。

        本用例直接读真身文件表头做**异源对照**，而不是拿生产常量自己比自己。
        只读区不存在该文件时跳过（本地精简环境），不假装通过。

    参数：无。
    返回：无。
    异常：列序不符即断言失败并同时给出两份清单。
    副作用：读一个 CSV 的表头（只读）。
    """
    path = (
        config.DATA_HUB_DIR / port_impl.DERIVED_SUBDIR / port_impl.DERIVED_LATEST_FILE
    )
    if not path.is_file():
        pytest.skip(f"只读区没有 {path}，跳过异源对照")
    on_disk = csvio.read_header(path)
    assert port_impl.DERIVED_COLUMNS == on_disk, (
        f"DERIVED_COLUMNS 与磁盘列序不符；\n生产：{port_impl.DERIVED_COLUMNS}\n磁盘：{on_disk}"
    )


def test_derived_columns_include_merge_columns() -> None:
    """派生表列序必须包含要并进 `indicators()` 的三列。

    功能：`DERIVED_MERGE_COLUMNS`（period / deduct_q / deduct_qoq）是
        `csv-contracts.md:92` 强制要求能从 `indicators()` 读到的字段；
        列序常量里漏掉任何一列，合并时都会静默变成空值。

    参数：无。
    返回：无。
    异常：缺列即断言失败。
    副作用：无。
    """
    missing = set(port_impl.DERIVED_MERGE_COLUMNS) - set(port_impl.DERIVED_COLUMNS)
    assert not missing, f"DERIVED_COLUMNS 缺合并列：{sorted(missing)}"


def test_indicators_columns_match_disk_header() -> None:
    """`contracts.INDICATORS_COLUMNS` 必须与只读区磁盘 `indicators_*.csv` 表头逐字相等。

    功能：
        与 `test_derived_columns_match_disk_header` 同一类**异源对照**，但对象是
        指标表。测试工程师 W86 实测过：把生产常量里一条下游不读的列（`eps`）
        改成 `eps_typo`，用同源常量的 38 条用例仍全绿——生产契约写错一列，
        测试跟着一起错而毫无察觉。

        本用例直接读真身文件表头比对，不拿生产常量自己比自己。
        只读区不存在该文件时跳过（本地精简环境），不假装通过。

    参数：无。
    返回：无。
    异常：列序不符即断言失败并同时给出两份清单。
    副作用：读一个 CSV 的表头（只读）。
    """
    directory = config.DATA_HUB_DIR / port_impl.INDICATORS_SUBDIR
    candidates = sorted(directory.glob(port_impl.INDICATORS_PREFIX + "*.csv"))
    if not candidates:
        pytest.skip(f"只读区没有 {port_impl.INDICATORS_PREFIX}*.csv，跳过异源对照")
    on_disk = csvio.read_header(candidates[0])
    assert INDICATORS_COLUMNS == on_disk, (
        f"INDICATORS_COLUMNS 与磁盘列序不符（对照文件 {candidates[0].name}）；\n"
        f"生产：{INDICATORS_COLUMNS}\n磁盘：{on_disk}"
    )


def test_indicators_columns_ref_is_independent_literal() -> None:
    """测试用的期望列序必须与生产常量相等，但来源独立。

    功能：守住「异源对照」这条测试设计原则本身。若日后有人图省事把
        `INDICATORS_COLUMNS_REF` 改回 `= INDICATORS_COLUMNS`，本用例会失败——
        它比对的是两个独立来源（磁盘表头字面量 vs 生产常量），
        而不是让常量自己等于自己。

    参数：无。
    返回：无。
    异常：两者不等即断言失败。
    副作用：无。
    """
    assert tuple(INDICATORS_COLUMNS_REF) == tuple(INDICATORS_COLUMNS), (
        "测试期望列序与生产常量不一致：\n"
        f"测试（磁盘表头字面量）：{INDICATORS_COLUMNS_REF}\n生产：{INDICATORS_COLUMNS}"
    )
    # 字面量必须是真的字面量：与生产常量对象不共享同一个引用来源
    assert INDICATORS_COLUMNS_REF is not INDICATORS_COLUMNS, (
        "INDICATORS_COLUMNS_REF 又变回直接引用生产常量了——同源比较等于没测"
    )
