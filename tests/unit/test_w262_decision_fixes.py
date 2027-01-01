"""W262 决策层三处修复的用例：右长 PE 过滤与 bday 量比、左长排序、估值 A/B 两源。

功能：
    钉住 2026-12-17 W262 对 W259 序 6 三个决策层缺陷的修复口径：
    ① 右长 `scan_candidates` 按 FR-069 剔除 PE 缺失或 ≤ 0 的票（来源
       `indicators().pe_ttm`），并按 FR-075/FR-077 用倒推的突破首日 `bday`
       算量比，`bday` 找不到即剔除；
    ② 左长候选排序改为「①估值分位升序 → 当日成交额降序」；
    ③ `HubDataPort.valuation()` 按「A 源优先、B 源兜底」取值并返回 `pct_src`。

参数：无（pytest 收集）。

返回：无。

异常：断言失败即 AssertionError。

副作用：
    数据构造类用例只在仓库内 `data/_w262_verify_*` 临时目录下建空库与 CSV，
    用例结束即删（本机系统临时区被沙箱 ACL 拒，不能用 `tmp_path`）；
    真数据回放用例只读 `data/stockgroup.db` 与只读区 data_hub。

依据：
    `specs/001-stockgroup-pipeline/spec.md` FR-069~FR-080；
    左侧长期持有 12-11 旧脚本 `ls_scan_20261211.py:134-152`；
    `data/tmp/w262/probe_out.txt`（2026-12-11 真实库实测）。
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import uuid
from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from stockgroup import config
from stockgroup.data import port_impl
from stockgroup.data.contracts import (
    MONEYFLOW_COLUMNS,
    PCT_LOCAL_COLUMNS,
    PCT_WATCHLIST_COLUMNS,
)
from stockgroup.traders.leftlong import LeftLongTrader, _snapshot_amount
from stockgroup.traders.rightlong import RightLongTrader, _pe_positive, _volume_ratio

# 仓库根：临时目录与真实库路径的解析基准
_REPO_ROOT: Path = Path(__file__).resolve().parents[2]

# 真实行情库与只读区 data_hub：两者缺一即跳过真数据回放用例
_REAL_DB: Path = _REPO_ROOT / "data" / "stockgroup.db"
_REAL_HUB: Path = config.DATA_HUB_DIR

# 复盘日：12-11 是周五，与 12-11 复盘/旧脚本同一天
_AS_OF_TEXT: str = "2026-12-11"
_AS_OF: date = date(2026, 12, 11)


# ===== 第一组：`_volume_ratio`（倒推 bday + 前 5 根均量） =====


def _flat_bars(count: int, high: int = 1000, vol: int = 100) -> list[dict[str, Any]]:
    """造 count 根定幅日 K。

    功能：每根 high/close/open 同为 high，low 低 10 分，量 vol；本组只读 high 与 vol。
    参数：
        count: 根数。
        high: 最高价（分）。
        vol: 成交量（手）。
    返回：日 K 列表（升序）。
    异常：无。
    副作用：无。
    """
    return [
        {
            "high_cents": high,
            "close_cents": high,
            "open_cents": high,
            "low_cents": high - 10,
            "vol": vol,
        }
        for _ in range(count)
    ]


def test_volume_ratio_uses_backward_scanned_bday() -> None:
    """量比用倒推得到的突破首日 (下标 27) 的成交量，不是末根。

    功能：last 三根 high=1100 ≥ brk=1050、下标 26 high=900 < brk，
        bday 应为 27；下标 27 量 600、前 5 根均量 100 → 量比 6.0000。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：无。
    """
    bars = _flat_bars(30)
    for index in (27, 28, 29):
        bars[index]["high_cents"] = 1100
    bars[27]["vol"] = 600
    assert _volume_ratio(bars, 1050) == Decimal("6.0000")


def test_volume_ratio_stops_at_floor_index() -> None:
    """倒推在 floor_index = max(len−60, 20) 处停下（条件为 i > floor 的严格大于）。

    功能：len=30 时 floor=20，下标 21..29 全站上 brk → bday 取 21；
        下标 21 量 500、前 5 根（16..20）均量 100 → 5.0000。若循环误写成
        >= floor 或 < floor 会把 bday 取成 20 或更早，量比将不是 5.0000。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：无。
    """
    bars = _flat_bars(30)
    for index in range(21, 30):
        bars[index]["high_cents"] = 1100
    bars[21]["vol"] = 500
    assert _volume_ratio(bars, 1050) == Decimal("5.0000")


def test_volume_ratio_returns_none_when_last_bar_below_brk() -> None:
    """末根 high 未达 brk 时 bday 找不到，返回 None 由调用方剔除（FR-075）。

    功能：30 根全 high=1000，brk=1050 → 返回 None。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：无。
    """
    assert _volume_ratio(_flat_bars(30), 1050) is None


def test_volume_ratio_returns_none_when_too_few_bars() -> None:
    """根数不足以形成 bday 时返回 None。

    功能：len=20 时 floor_index=20、i=19 不满足 i>floor，返回 None。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：无。
    """
    assert _volume_ratio(_flat_bars(20, high=1100), 1050) is None


def test_volume_ratio_zero_when_base_volume_zero() -> None:
    """前 5 根均量为 0 时返回 0（对齐旧脚本 `if avg5 else 0`）。

    功能：bday=29，前 5 根量全 0，bday 量 500 → 返回 Decimal(0)。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：无。
    """
    bars = _flat_bars(30, vol=0)
    bars[29]["high_cents"] = 1100
    bars[29]["vol"] = 500
    assert _volume_ratio(bars, 1050) == Decimal(0)


def test_volume_ratio_rounds_half_up_to_four_places() -> None:
    """量比按 ROUND_HALF_UP 量化到 4 位小数。

    功能：bday=29 量 200、前 5 根合计 300（均 60）→ 3.3333（舍入后）。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：无。
    """
    bars = _flat_bars(30, vol=60)
    bars[29]["high_cents"] = 1100
    bars[29]["vol"] = 200
    assert _volume_ratio(bars, 1050) == Decimal("3.3333")


# ===== 第二组：`_pe_positive`（FR-069 的 PE 缺失或 ≤ 0 剔除） =====


@pytest.mark.parametrize("raw", ["10", "10.5", "0.0001", " 27.08 "])
def test_pe_positive_accepts_positive_numbers(raw: str) -> None:
    """正数 PE 保留。

    功能：字符串形式的正 PE 判 True。
    参数：
        raw: `pe_ttm` 原值。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：无。
    """
    assert _pe_positive({"pe_ttm": raw}) is True


@pytest.mark.parametrize(
    "raw",
    ["", "0", "0.0", "-1.5", "abc", "NaN", "Infinity", "-Infinity", None],
)
def test_pe_positive_rejects_missing_or_non_positive(raw: Any) -> None:
    """缺失、非数字、非有限、非正数一律剔除。

    功能：空串 / 0 / 负数 / 非数字 / NaN / ±Infinity / None 判 False；
        NaN 与 Infinity 若不先判 is_finite()，Decimal 比较会抛 InvalidOperation
        或把 Infinity 误放行。
    参数：
        raw: `pe_ttm` 原值。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：无。
    """
    assert _pe_positive({"pe_ttm": raw}) is False


def test_pe_positive_rejects_none_indicators() -> None:
    """`indicators()` 返回 None（缺该股指标）时剔除。

    功能：None 与空字典都判 False。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：无。
    """
    assert _pe_positive(None) is False
    assert _pe_positive({}) is False


# ===== 第三组：`_snapshot_amount`（左长排序第二键） =====


def test_snapshot_amount_reads_positive_amount() -> None:
    """快照成交额原样读成 Decimal。

    功能：`{"amount": "123.45"}` → Decimal("123.45")。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：无。
    """
    assert _snapshot_amount({"amount": "123.45"}) == Decimal("123.45")


@pytest.mark.parametrize(
    "snapshot",
    [
        None,
        {},
        {"amount": None},
        {"amount": ""},
        {"amount": "  "},
        {"amount": "abc"},
        {"amount": "-5"},
        {"amount": "NaN"},
        {"amount": "Infinity"},
    ],
)
def test_snapshot_amount_falls_back_to_zero(snapshot: Any) -> None:
    """无快照、缺字段、不可解析、负数或非有限值一律按 0。

    功能：缺数据的票排在正成交额票之后，而不是让排序抛异常。
    参数：
        snapshot: 快照字典或 None。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：无。
    """
    assert _snapshot_amount(snapshot) == Decimal(0)


# ===== 第四组：左长候选排序（分位升序 → 成交额降序） =====


def _leftlong_bars() -> list[dict[str, Any]]:
    """构造能通过左长五门的 60 根日 K（与 `test_delist_phase_guard` 同口径）。

    功能：峰值在第 21 根（下标 20，收盘 1000 分），其后下行到 550 分、
        当日收到 600 分（回撤 −40%）；峰值前量能 500 手、末 30 根缩到 100 手，
        两套缩量比都远大于 0.40；当日收盘与最低价双双突破前 10 个交易日低点；
        日期每根跨 3 个自然日，保证距最高收盘日 ≥ 90 个自然日。
    参数：无。
    返回：日 K 列表（升序，末根为当日）。
    异常：无。
    副作用：无。
    """
    start = date(2026, 6, 1)
    bars: list[dict[str, Any]] = []
    bar: dict[str, Any]
    for index in range(60):
        day = (start + timedelta(days=index * 3)).isoformat()
        if index == 20:
            bar = {
                "open_cents": 1000,
                "high_cents": 1005,
                "low_cents": 995,
                "close_cents": 1000,
            }
            vol = 500
        elif index < 30:
            bar = {
                "open_cents": 900,
                "high_cents": 905,
                "low_cents": 895,
                "close_cents": 900,
            }
            vol = 500
        elif index < 59:
            bar = {
                "open_cents": 550,
                "high_cents": 555,
                "low_cents": 540,
                "close_cents": 550,
            }
            vol = 100
        else:
            bar = {
                "open_cents": 595,
                "high_cents": 605,
                "low_cents": 595,
                "close_cents": 600,
            }
            vol = 100
        bar["trade_date"] = day
        bar["vol"] = vol
        bars.append(bar)
    return bars


class _LeftPort:
    """只给左长排序用例用的假数据端口。

    功能：实现 DataPort 八个方法；池固定五只、日 K 共用同一构造样本；
        valuation / snapshot 按代码返回用例指定内容。
    参数：
        rows: 池行。
        valuations: 代码 → 估值字典。
        snapshots: 代码 → 快照字典；不在表内的返回 None。
    返回：无。
    异常：无。
    副作用：无。
    """

    def __init__(
        self,
        rows: list[dict[str, Any]],
        valuations: dict[str, dict[str, Any]],
        snapshots: dict[str, dict[str, Any]],
    ) -> None:
        """保存构造好的输入。"""
        self._rows = rows
        self._valuations = valuations
        self._snapshots = snapshots

    def pool(self, as_of: str) -> list[dict[str, Any]]:
        """返回构造池。"""
        return self._rows

    def bars(self, code: str, as_of: str, count: int) -> list[dict[str, Any]]:
        """返回共用日 K。"""
        return _leftlong_bars()

    def valuation(self, code: str, as_of: str) -> dict[str, Any] | None:
        """按代码返回估值。"""
        return self._valuations.get(code)

    def snapshot(self, code: str, as_of: str) -> dict[str, Any] | None:
        """按代码返回快照。"""
        return self._snapshots.get(code)

    def indicators(self, code: str, as_of: str) -> dict[str, Any] | None:
        """左长选股不消费指标。"""
        return None

    def moneyflow(self, code: str, as_of: str) -> dict[str, Any] | None:
        """左长选股不消费资金流。"""
        return None

    def hi_lo_52w(self, code: str, as_of: str) -> tuple[int, int] | None:
        """左长选股不消费 52 周高低。"""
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
        """左长选股不消费历史收盘。"""
        return None


def _pool_row(code: str) -> dict[str, Any]:
    """造一行正常可交易的池行。

    功能：st=0、delist_phase='0'、代码不落剔除前缀。
    参数：
        code: 6 位股票代码。
    返回：池行字典。
    异常：无。
    副作用：无。
    """
    return {
        "code": code,
        "name": f"样本{code}",
        "market": "沪市",
        "board": "沪主板",
        "st": 0,
        "delist_phase": "0",
    }


def test_leftlong_sorts_by_pct_asc_then_amount_desc() -> None:
    """左长候选按「①分位升序 → 成交额降序」排；缺快照按 0 排在正成交额之后。

    功能：六只票的构造：
        · 000001：分位 0.30、成交额 100000；
        · 000002：分位 0.30、成交额 200000（与 000001 同分位，成交额更高应在前）；
        · 000003：分位 0.10、成交额 1000（分位最低，应排第一）；
        · 000004：分位 0.30、无快照（成交额按 0）；
        · 000005：分位 0.30、成交额 "-5"（非法，按 0）；
        · 000006：PB 分位 0.20（三套取最小 0.20，排第二）。
        期望顺序：000003、000006、000002、000001、000004、000005
        （后两只同键，保持池内原序）。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：无。
    """
    rows = [
        _pool_row(code)
        for code in ("000001", "000002", "000003", "000004", "000005", "000006")
    ]
    valuations = {
        "000001": {"pe_pct_5y": "0.30"},
        "000002": {"pe_pct_5y": "0.30"},
        "000003": {"pe_pct_5y": "0.10"},
        "000004": {"pe_pct_5y": "0.30"},
        "000005": {"pe_pct_5y": "0.30"},
        "000006": {"pb_pct_5y": "0.20"},
    }
    snapshots = {
        "000001": {"amount": "100000"},
        "000002": {"amount": "200000"},
        "000003": {"amount": "1000"},
        "000005": {"amount": "-5"},
    }
    port = _LeftPort(rows, valuations, snapshots)
    codes = [item.code for item in LeftLongTrader().scan_candidates(_AS_OF, port)]
    assert codes == ["000003", "000006", "000002", "000001", "000004", "000005"]


# ===== 第五组：`HubDataPort.valuation()` 的 A 源优先 / B 源兜底 =====


@pytest.fixture()
def hub_dir() -> Iterator[Path]:
    """造一个只含 `估值/` 目录的最小 data_hub 与空行情库。

    功能：不用 pytest 的 `tmp_path`（本机系统临时区被沙箱 ACL 拒），
        在仓库内 `data/_w262_verify_*` 自建并在用例结束后删除。
        2026-12-31 裁定 #3 起 `valuation()` 先判当日是否 Wind 缺失期（当日份
        moneyflow 六列全空或缺失即视为缺失期），故这里同时造一份「Wind 有值日」
        的当日资金流，否则所有估值用例都会因缺失期直接返回 None。
    参数：无。
    返回：data_hub 根目录路径。
    异常：无。
    副作用：建临时目录/空库，退出时清理。
    """
    base = _REPO_ROOT / "data" / f"_w262_verify_{os.getpid()}_{uuid.uuid4().hex[:8]}"
    db_path = base / "probe.db"
    root = base / "data_hub"
    try:
        (root / port_impl.VALUATION_SUBDIR).mkdir(parents=True)
        (root / port_impl.MONEYFLOW_SUBDIR).mkdir(parents=True)
        _write_csv(
            root / port_impl.MONEYFLOW_SUBDIR / "moneyflow_20261211.csv",
            MONEYFLOW_COLUMNS,
            [
                {
                    "code": "600999",
                    "name": "测试股",
                    "flow_last_date": "2026-12-11",
                    "wind_main_net_20d": "400.00",
                }
            ],
        )
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("CREATE TABLE bar (kind TEXT, code TEXT, trade_date TEXT)")
            conn.commit()
        finally:
            conn.close()
        yield root
    finally:
        if base.exists():
            shutil.rmtree(base, ignore_errors=True)


def _write_csv(
    path: Path, columns: tuple[str, ...], rows: list[dict[str, str]]
) -> None:
    """写一份带表头的 CSV（UTF-8 无 BOM，LF）。

    功能：按给定列序写表头与数据行，未给字段填空串。
    参数：
        path: 目标路径。
        columns: 列名顺序。
        rows: 数据行（键为列名）。
    返回：无。
    异常：无。
    副作用：写文件。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [",".join(columns)] + [
        ",".join(row.get(column, "") for column in columns) for row in rows
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _port(hub_dir: Path) -> port_impl.HubDataPort:
    """按夹具目录与同目录下探针库实例化端口。

    功能：探针库路径固定在 `hub_dir.parent / "probe.db"`。
    参数：
        hub_dir: data_hub 根目录。
    返回：HubDataPort 实例。
    异常：无。
    副作用：打开 SQLite 连接。
    """
    return port_impl.HubDataPort(db_path=hub_dir.parent / "probe.db", hub_dir=hub_dir)


def _local_row(code: str, reliable: str, pe_pct: str) -> dict[str, str]:
    """造一行 pct_local（A 源）估值记录。"""
    return {
        "code": code,
        "name": code,
        "pe_ttm": "10",
        "pe_pct_5y": pe_pct,
        "pe_n": "100",
        "pe_reliable": reliable,
        "as_of_date": "2026-12-11",
        "src": "local",
        "note": "",
    }


def _watchlist_row(code: str, pe_pct: str, pb_pct: str, ps_pct: str) -> dict[str, str]:
    """造一行 pct_watchlist（B 源）估值记录。"""
    return {
        "code": code,
        "name": code,
        "pe_pct_5y": pe_pct,
        "pb_pct_5y": pb_pct,
        "ps_pct_5y": ps_pct,
        "dv_ratio": "",
        "as_of": "2026-12-11",
        "src": "wind",
        "window": "5y",
        "pe_ttm": "10",
        "pb": "1",
        "ps_ttm": "1",
        "pe_window_days": "",
        "pb_window_days": "",
        "ps_window_days": "",
    }


def test_valuation_prefers_a_when_reliable(hub_dir: Path) -> None:
    """A 源 pe_reliable=1 且 PE 分位有值 → 采信 A，不读 B。

    功能：两源都有同一只票，A 可信 → `pct_src='A'`、`source_date='20261211'`、
        PB/PS 仍为空串（本地名次法算不出）。
    参数：
        hub_dir: data_hub 根目录。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：写临时 CSV。
    """
    _write_csv(
        hub_dir / port_impl.VALUATION_SUBDIR / "pct_local_20261211.csv",
        PCT_LOCAL_COLUMNS,
        [_local_row("600999", "1", "0.2475")],
    )
    _write_csv(
        hub_dir / port_impl.VALUATION_SUBDIR / "pct_watchlist_20261211.csv",
        PCT_WATCHLIST_COLUMNS,
        [_watchlist_row("600999", "3.0", "4.0", "5.0")],
    )
    port = _port(hub_dir)
    try:
        payload = port.valuation("600999", _AS_OF_TEXT)
    finally:
        port.close()
    assert payload is not None
    assert payload["pct_src"] == "A"
    assert payload["source_date"] == "20261211"
    assert payload["pe_pct_5y"] == "0.2475"
    assert payload["pb_pct_5y"] == ""
    assert payload["ps_pct_5y"] == ""


def test_valuation_falls_back_to_b_when_a_unreliable(hub_dir: Path) -> None:
    """A 源 pe_reliable=0 → 置空 PE 分位后回退 B 源，返回 B 的三套分位。

    功能：601069 的情形；B 源给出 pe=2.1298 / pb=55.6565 / ps=5.45，
        `pct_src='B'`。
    参数：
        hub_dir: data_hub 根目录。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：写临时 CSV。
    """
    _write_csv(
        hub_dir / port_impl.VALUATION_SUBDIR / "pct_local_20261211.csv",
        PCT_LOCAL_COLUMNS,
        [_local_row("601069", "0", "2.1298")],
    )
    _write_csv(
        hub_dir / port_impl.VALUATION_SUBDIR / "pct_watchlist_20261211.csv",
        PCT_WATCHLIST_COLUMNS,
        [_watchlist_row("601069", "2.1298", "55.6565", "5.45")],
    )
    port = _port(hub_dir)
    try:
        payload = port.valuation("601069", _AS_OF_TEXT)
    finally:
        port.close()
    assert payload is not None
    assert payload["pct_src"] == "B"
    assert payload["pe_pct_5y"] == "2.1298"
    assert payload["pb_pct_5y"] == "55.6565"
    assert payload["ps_pct_5y"] == "5.45"


def test_valuation_keeps_a_row_when_b_also_misses(hub_dir: Path) -> None:
    """A 源有行但 PE 不可用、B 源没有该股 → 保留 A 行，分位空、pct_src 空。

    功能：返回非 None（A 源行还在），pe_pct_5y 为空串，source_date 为 A 源日期。
    参数：
        hub_dir: data_hub 根目录。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：写临时 CSV。
    """
    _write_csv(
        hub_dir / port_impl.VALUATION_SUBDIR / "pct_local_20261211.csv",
        PCT_LOCAL_COLUMNS,
        [_local_row("600519", "0", "88.0")],
    )
    _write_csv(
        hub_dir / port_impl.VALUATION_SUBDIR / "pct_watchlist_20261211.csv",
        PCT_WATCHLIST_COLUMNS,
        [_watchlist_row("000001", "3.0", "4.0", "5.0")],
    )
    port = _port(hub_dir)
    try:
        payload = port.valuation("600519", _AS_OF_TEXT)
    finally:
        port.close()
    assert payload is not None
    assert payload["pct_src"] == ""
    assert payload["pe_pct_5y"] == ""
    assert payload["source_date"] == "20261211"


def test_valuation_b_fallback_never_reads_future_file(hub_dir: Path) -> None:
    """B 源兜底同样只取不晚于 as_of 的最近一份，不读未来文件。

    功能：只有 12-14 的 B 源瓶 → 12-11 返回 None。
    参数：
        hub_dir: data_hub 根目录。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：写临时 CSV。
    """
    _write_csv(
        hub_dir / port_impl.VALUATION_SUBDIR / "pct_watchlist_20261214.csv",
        PCT_WATCHLIST_COLUMNS,
        [_watchlist_row("601069", "2.1298", "55.6565", "5.45")],
    )
    port = _port(hub_dir)
    try:
        assert port.valuation("601069", _AS_OF_TEXT) is None
    finally:
        port.close()


def test_valuation_returns_none_when_no_sources(hub_dir: Path) -> None:
    """两源都没有该股 → 返回 None。

    功能：A、B 源都没有 600000 → None。
    参数：
        hub_dir: data_hub 根目录。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：写临时 CSV。
    """
    _write_csv(
        hub_dir / port_impl.VALUATION_SUBDIR / "pct_local_20261211.csv",
        PCT_LOCAL_COLUMNS,
        [_local_row("600999", "1", "0.2475")],
    )
    port = _port(hub_dir)
    try:
        assert port.valuation("600000", _AS_OF_TEXT) is None
    finally:
        port.close()


# ===== 第六组：2026-12-11 真实数据回放（库与 data_hub 缺一即跳过） =====

_REAL_READY: bool = _REAL_DB.is_file() and _REAL_HUB.is_dir()


@pytest.fixture(scope="module")
def real_scans() -> tuple[list[str], list[str]]:
    """用真实库与 data_hub 跑 12-11 两个长期持有交易员的选股。

    功能：只读真实库（一个 HubDataPort 实例跑完即关），缓存结果供本模块复用。
    参数：无。
    返回：(右长候选代码列表, 左长候选代码列表)。
    异常：无。
    副作用：只读行情库与只读区 CSV。
    """
    if not _REAL_READY:
        pytest.skip("真实行情库 data/stockgroup.db 或 data_hub 缺失")
    port = port_impl.HubDataPort(config.DB_PATH, config.DATA_HUB_DIR)
    try:
        right_codes = [c.code for c in RightLongTrader().scan_candidates(_AS_OF, port)]
        left_codes = [c.code for c in LeftLongTrader().scan_candidates(_AS_OF, port)]
    finally:
        port.close()
    return right_codes, left_codes


def test_real_1211_rightlong_five_gates_leave_nothing(
    real_scans: tuple[list[str], list[str]],
) -> None:
    """右长 12-11 真实库经 W269 五关后候选 0 只（进入名单 30 只全被剔除）。

    功能：
        W269 之前本用例断言「候选 30 只、首 5 顺序、两处 PE 剔除」，那是**五关之前**
        的中间产物。契约 `rightlong-fivegates-contracts.md` §1.4 已写死：12-11 进入
        名单 30 只，卡点分布 ② 21 / ③ 17 / ④ 12 / ⑤ 27（① 0），**通过 0**。
        故本用例改为钉住最终行为：扫描结果为空列表。30 只的逐只卡点由契约 §1.4 的
        表格与只读探针 `data/tmp/w269/probe_five_gates.py` 负责，不在用例里重复实现
        五关算法（否则等于用实现验证实现）。
        PE 两处剔除（000521/001201）属 30 只名单之前的更早一道门，改由契约 §9 的
        验证记录与 `data/tmp/w262/probe_out.txt` 佐证。
    参数：
        real_scans: (右长代码列表, 左长代码列表)。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：无。
    """
    right_codes, _ = real_scans
    assert right_codes == [], (
        f"12-11 右长五关应全部剔除（契约 §1.4 通过 0），实际候选={right_codes}"
    )


def test_real_1211_leftlong_matches_review(
    real_scans: tuple[list[str], list[str]],
) -> None:
    """左长 12-11 真实库候选 214 只，含 B 源补入的 601069，首 5 与复盘一致。

    功能：对照 12-11 复盘 md 与 `data/tmp/w262/probe_out.txt`：
        候选数 214，含 601069，首 5 为 600999/300627/000612/002709/603588。
    参数：
        real_scans: (右长代码列表, 左长代码列表)。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：无。
    """
    _, left_codes = real_scans
    assert len(left_codes) == 214
    assert "601069" in left_codes
    assert left_codes[:5] == ["600999", "300627", "000612", "002709", "603588"]


@pytest.mark.skipif(
    not (_REAL_DB.is_file() and _REAL_HUB.is_dir()),
    reason="真实行情库 data/stockgroup.db 或 data_hub 缺失",
)
def test_real_1211_valuation_marks_b_source() -> None:
    """真实数据下 601069 的估值由 B 源给出，pct_src 标 B。

    功能：确认回放里 601069 确实靠 B 源兜底进①门，而不是 A 源可信。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：只读。
    """
    port = port_impl.HubDataPort(config.DB_PATH, config.DATA_HUB_DIR)
    try:
        payload = port.valuation("601069", _AS_OF_TEXT)
    finally:
        port.close()
    assert payload is not None
    assert payload["pct_src"] == "B"
    assert payload["source_date"] == "20261211"
    assert payload["pe_pct_5y"] == "2.1298"
