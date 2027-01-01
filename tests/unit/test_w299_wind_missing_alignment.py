"""W299：Wind 缺失期口径对齐（2026-12-31 裁定）的新增覆盖用例。

功能：
    钉住需求 `docs/需求/需求_20261231_Wind缺失期口径对齐.md` 内几条单测判据：
    ① A-01 `m1_mode` 无 lite：Wind 空 → none、Wind 有值（20 日有值）→ full；
    ② A-02 分档两口径：Wind 缺失期 M1 不可判可入 B/C（不得 A），Wind 有值日
       M1 不可判整只落 D（闸门仍在）；
    ③ A-03 左长 ① 不可判：`count_gates_2345_passed` 只数 ②③④⑤、跳过 ST/退市，
       `_leftlong_gate_note` 仅缺失期且仅 leftlong 输出那一行；
    ④ A-04 右长 MA60 颈线：600941 口径 10325 分（60 根均值 10325.2 取整）、
       不足 60 根返回 0、不棘轮（跌了就跟跌）；
    ⑤ A-05 旧表不顶：Wind 缺失期即使 pct_local 当日份与 pct_watchlist 旧份都在，
       `valuation()` 返回 None，`wind_flow_missing` 为 True；
    ⑥ A-06 gaps：1/5 日缺失逐只登记、20/60 日整列留空登记 `ALL(n)`，
       文案不再出现「改回放」旧的回放缓存说法。

参数：无（pytest 收集）。
返回：无。
异常：断言失败即 AssertionError。
副作用：只用内存桩与 `data/tmp/test_w299/<uuid12>` 一次性目录，不碰真实
        `data/hub`、`data/collect`、`data/stockgroup.db`。
"""

from __future__ import annotations

import shutil
import sqlite3
import uuid
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from stockgroup.cli.trader_run import _leftlong_gate_note
from stockgroup.data import contracts, port_impl
from stockgroup.data.hubbuild.sources import moneyflow_a
from stockgroup.screener import money_tech, tier
from stockgroup.screener.types import M1_FULL, M1_LITE, M1_NONE
from stockgroup.traders.leftlong import count_gates_2345_passed
from stockgroup.traders.rightlong import ma60_neckline_cents

REPO_ROOT: Path = Path(__file__).resolve().parents[2]
CASE_ROOT: Path = REPO_ROOT / "data" / "tmp" / "test_w299"
DAY: date = date(2026, 12, 30)
DAY_TEXT: str = "2026-12-30"


@pytest.fixture()
def case_dir() -> Iterator[Path]:
    """一次用例独占的临时目录，结束即删；不触碰真实数据目录。"""
    directory = CASE_ROOT / uuid.uuid4().hex[:12]
    directory.mkdir(parents=True, exist_ok=True)
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _write_csv(
    path: Path, columns: tuple[str, ...], rows: list[dict[str, str]]
) -> None:
    """写一份带表头的 CSV（UTF-8 无 BOM，LF）；未给字段填空串。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [",".join(columns)] + [
        ",".join(row.get(column, "") for column in columns) for row in rows
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


# ===== 一组：A-01 / A-02 分档与 m1_mode =====


def test_m1_mode_has_no_lite_branch() -> None:
    """A-01：`resolve_m1_mode` 只有 full / none 两支，Wind 空即 none + no_source。"""
    snap = {"is_suspended": "0"}
    # Wind 20 日有值 → full
    mode, cause = money_tech.resolve_m1_mode(snap, {"wind_main_net_20d": "400.00"})
    assert (mode, cause) == (M1_FULL, "")
    # Wind 20 日空 → none，成因 no_source（不再有 lite）
    mode, cause = money_tech.resolve_m1_mode(snap, {"wind_main_net_20d": ""})
    assert (mode, cause) == (M1_NONE, money_tech.NONE_CAUSE_NO_SOURCE)
    assert mode != M1_LITE
    # 停牌 → none + suspended
    mode, cause = money_tech.resolve_m1_mode(
        {"is_suspended": "1"}, {"wind_main_net_20d": "400.00"}
    )
    assert (mode, cause) == (M1_NONE, money_tech.NONE_CAUSE_SUSPENDED)


def test_grade_wind_missing_lets_b_and_c_through_but_not_a() -> None:
    """A-02 前半：缺失期 M1 不可判（m_pass 只数 M2/M3=2）可入 B/C，绝不入 A。"""
    # p_any 真 → B；p_any 假 → C
    assert (
        tier.grade(
            f_all=True,
            m_pass=2,
            p_short=True,
            p_any=True,
            m1_known=False,
            wind_missing=True,
        )
        == "B"
    )
    assert (
        tier.grade(
            f_all=True,
            m_pass=2,
            p_short=False,
            p_any=False,
            m1_known=False,
            wind_missing=True,
        )
        == "C"
    )
    # 缺失期 M1 不可判时 m_pass 只数 M2/M3（至多 2），A 档恒不成立
    flow = {"main_net": "100.00", "main_net_5d": "200.00", "wind_main_net_20d": ""}
    snap = {"vol_ratio": "1.20", "turnover_rate": "3.00", "is_suspended": "0"}
    (m1, m2, m3), mode, _m1_east, _cause, _missing = money_tech.judge_money(snap, flow)
    assert m1 is None and mode == M1_NONE
    assert (m2, m3) == (True, True)
    m_pass = sum(1 for item in (m1, m2, m3) if item is True)
    assert m_pass == 2
    assert (
        tier.grade(
            f_all=True,
            m_pass=m_pass,
            p_short=True,
            p_any=True,
            m1_known=m1 is not None,
            wind_missing=True,
        )
        == "B"
    )


def test_grade_wind_present_m1_unknown_still_drops_to_d() -> None:
    """A-02 后半：Wind 有值日（默认口径 A）M1 不可判整只 D，闸门不得被删。"""
    assert (
        tier.grade(f_all=True, m_pass=3, p_short=True, p_any=True, m1_known=False)
        == "D"
    )
    assert (
        tier.grade(f_all=True, m_pass=2, p_short=True, p_any=True, m1_known=False)
        == "D"
    )
    assert (
        tier.grade(
            f_all=True,
            m_pass=3,
            p_short=True,
            p_any=True,
            m1_known=False,
            wind_missing=False,
        )
        == "D"
    )


# ===== 二组：A-04 右长 MA60 颈线 =====


def _bars_of_closes(closes: list[int], end: date = DAY) -> list[dict[str, Any]]:
    """造一段收盘价即给定数列的日 K（升序，末根日期 end）。"""
    start = end - timedelta(days=len(closes) - 1)
    return [
        {
            "trade_date": (start + timedelta(days=index)).isoformat(),
            "open_cents": close,
            "high_cents": close,
            "low_cents": close,
            "close_cents": close,
            "vol": 1000,
        }
        for index, close in enumerate(closes)
    ]


def test_ma60_neckline_600941_is_10325_cents() -> None:
    """A-04：60 根均值 10325.2 分取整 → 10325 分（修复前错乘 100 得 1032520）。

    功能：异源字面量构造 600941 的 60 根合计 619512 分（59 根 10325 + 1 根 10337），
        619512 / 60 = 10325.2，四舍五入即 10325 分；再补一组全是 10325 的底数，
        保证结论不依赖单根极值。
    """
    bars = _bars_of_closes([10325] * 59 + [10337])
    assert sum(int(b["close_cents"]) for b in bars[-60:]) == 619512
    assert ma60_neckline_cents(bars) == 10325
    # 全是 10325 的 60 根 → 10325，不被舍入或再乘 100 干扰
    assert ma60_neckline_cents(_bars_of_closes([10325] * 60)) == 10325


def test_ma60_neckline_needs_sixty_bars_and_tracks_not_ratchets() -> None:
    """不足 60 根返回 0（不设线）；跌了就跟跌，不取历史更大值（不棘轮）。"""
    assert ma60_neckline_cents(_bars_of_closes([1000] * 59)) == 0
    assert ma60_neckline_cents([]) == 0
    # 均值向上 → 颈线抬高
    high_mean = ma60_neckline_cents(_bars_of_closes([1000] * 59 + [2000]))
    assert high_mean == 1016
    # 之后整体走低：60 根均值下降，颈线必须跟着下降（不棘轮）
    low_mean = ma60_neckline_cents(_bars_of_closes([900] * 51 + [1000] * 9))
    assert low_mean < high_mean


# ===== 三组：A-03 左长 ① 不可判 =====


def _pass_bars() -> list[dict[str, Any]]:
    """造一份「②③④⑤ 全过」的日 K（60 根，峰 1000、末根 650、缩量 70%）。

    功能：照 `tests/unit/test_add_position.py::make_bars` 的契约反推口径构造，
        每根日期 +3 天，峰在第 25–35 根（距末根 ≥ 72 个自然日），
        峰前 20 日均量 1000/1200、当前 20 日均量仅 200/400 → 两比值均 ≥ 0.40；
        末根收盘 650、最低 640 双高于前 10 日双低（600）。
    """
    bars: list[dict[str, Any]] = []
    base_day = date(2026, 1, 1)
    for index in range(60):
        if index < 25:
            close, vol = 800, 1000
        elif index < 36:
            close, vol = 1000, 1200
        elif index < 50:
            close, vol = 700, 400
        else:
            close, vol = 600, 200
        if index == 59:
            close = 650
        day = base_day + timedelta(days=3 * index)
        bars.append(
            {
                "trade_date": day.isoformat(),
                "open_cents": close,
                "high_cents": close,
                "low_cents": 640 if index == 59 else close,
                "close_cents": close,
                "vol": vol,
            }
        )
    return bars


class _GatePort(port_impl.HubDataPort):
    """只给左长「②③④⑤ 计数」与门注用的假数据端口。

    功能：继承 `HubDataPort`（`_leftlong_gate_note` 的 port 形参即该类），
        覆写九方法 + `wind_flow_missing`，不连库、不读文件；池里三只票，
        分别返回通过/不通过日 K 与 ST/退市标记，用来验证计数口径与跳过规则。
    """

    def __init__(self, *, wind_missing: bool) -> None:
        """保存当日是否 Wind 缺失期（不调父类构造，避免建库路径）。"""
        self._wind_missing = wind_missing

    def wind_flow_missing(self, as_of: str) -> bool:
        """按构造值回答当日是否 Wind 缺失期。"""
        return self._wind_missing

    def pool(self, as_of: str) -> list[dict[str, Any]]:
        """返回三只：通过票、ST 票（应跳）、退市整理票（应跳）。"""
        return [
            {
                "code": "600001",
                "name": "通过股",
                "board": "沪主板",
                "st": "0",
                "delist_phase": "0",
            },
            {
                "code": "600002",
                "name": "ST 股",
                "board": "沪主板",
                "st": "1",
                "delist_phase": "0",
            },
            {
                "code": "600003",
                "name": "退市整理",
                "board": "沪主板",
                "st": "0",
                "delist_phase": "1",
            },
        ]

    def bars(self, code: str, as_of: str, count: int) -> list[dict[str, Any]]:
        """通过票给能过 ②③④⑤ 的日 K，其余给不足 40 根的短 K。"""
        if code == "600001":
            return _pass_bars()[-count:]
        return _pass_bars()[:10]

    def snapshot(self, code: str, as_of: str) -> dict[str, Any] | None:
        """本组不消费快照。"""
        return None

    def indicators(self, code: str, as_of: str) -> dict[str, Any] | None:
        """本组不消费指标。"""
        return None

    def moneyflow(self, code: str, as_of: str) -> dict[str, Any] | None:
        """本组不消费资金流。"""
        return None

    def valuation(self, code: str, as_of: str) -> dict[str, Any] | None:
        """本组不消费估值。"""
        return None

    def hi_lo_52w(self, code: str, as_of: str) -> tuple[int, int] | None:
        """本组不消费 52 周高低。"""
        return None

    def close_on(self, code: str, day: str) -> int | None:
        """本组不消费历史收盘。"""
        return None

    def industry(self, code: str, as_of: str) -> str | None:
        """本组不消费行业归属。"""
        return None


def test_count_gates_2345_skips_st_and_delist() -> None:
    """A-03：N 只数 ②③④⑤ 全过且跳过 ST/退市整理；三只里只有 600001 计入。"""
    port = _GatePort(wind_missing=True)
    assert count_gates_2345_passed(DAY, port) == 1


def test_leftlong_gate_note_only_in_wind_missing_and_only_leftlong() -> None:
    """A-03：仅 Wind 缺失期 + leftlong 输出「② ③ ④ ⑤ 全过 N 只、① 不可判」。"""
    missing_port = _GatePort(wind_missing=True)
    note = _leftlong_gate_note("leftlong", missing_port, DAY, DAY_TEXT)
    assert note == "② ③ ④ ⑤ 全过 1 只、① 不可判"
    # 非 leftlong 账户不出这一行
    assert _leftlong_gate_note("rightlong", missing_port, DAY, DAY_TEXT) == ""
    # Wind 有值日不出这一行
    present_port = _GatePort(wind_missing=False)
    assert _leftlong_gate_note("leftlong", present_port, DAY, DAY_TEXT) == ""


# ===== 四组：A-05 Wind 缺失期估值两源都不读 =====


def _write_hub(
    hub_dir: Path, *, wind_value: str, with_local: bool, with_watch: bool
) -> None:
    """造一份最小 data_hub：当日资金流（Wind 列值可控）+ 可选两份估值表。

    功能：`wind_value` 为空串表示 Wind 缺失期；非空表示 Wind 有值日。
        `with_local` 写当日 `pct_local_20261230.csv`（PE 可信），`with_watch`
        写**旧日期** `pct_watchlist_20261229.csv`（模拟旧表兜底场景）。
    """
    money_dir = hub_dir / port_impl.MONEYFLOW_SUBDIR
    money_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(
        money_dir / "moneyflow_20261230.csv",
        contracts.MONEYFLOW_COLUMNS,
        [
            {
                "code": "600999",
                "name": "测试股",
                "flow_last_date": DAY_TEXT,
                "wind_main_net_20d": wind_value,
            }
        ],
    )
    val_dir = hub_dir / port_impl.VALUATION_SUBDIR
    if with_local:
        val_dir.mkdir(parents=True, exist_ok=True)
        _write_csv(
            val_dir / "pct_local_20261230.csv",
            contracts.PCT_LOCAL_COLUMNS,
            [
                {
                    "code": "600999",
                    "name": "测试股",
                    "pe_ttm": "10",
                    "pe_pct_5y": "0.2475",
                    "pe_n": "100",
                    "pe_reliable": "1",
                    "as_of_date": DAY_TEXT,
                    "src": "local",
                    "note": "",
                }
            ],
        )
    if with_watch:
        val_dir.mkdir(parents=True, exist_ok=True)
        _write_csv(
            val_dir / "pct_watchlist_20261229.csv",
            contracts.PCT_WATCHLIST_COLUMNS,
            [
                {
                    "code": "600999",
                    "name": "测试股",
                    "pe_pct_5y": "2.1298",
                    "pb_pct_5y": "4.0",
                    "ps_pct_5y": "5.0",
                    "as_of": "2026-12-29",
                    "src": "wind",
                }
            ],
        )


def _hub_port(case_dir: Path) -> port_impl.HubDataPort:
    """按 case_dir 建一个带空行情库的 HubDataPort（不碰真实库）。"""
    db_path = case_dir / "probe.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE bar (kind TEXT, code TEXT, trade_date TEXT)")
        conn.commit()
    finally:
        conn.close()
    return port_impl.HubDataPort(db_path=db_path, hub_dir=case_dir / "hub")


def test_wind_missing_valuation_returns_none_even_with_both_tables(
    case_dir: Path,
) -> None:
    """A-05：Wind 缺失期，pct_local 当日份与 pct_watchlist 旧份都在 → 仍不可判。

    功能：`wind_flow_missing` 为 True，`valuation()` 直接返回 None（不读两源），
        故 `pct_src` 与分位都取不到，左长 ① 判不过。
    """
    hub_dir = case_dir / "hub"
    _write_hub(hub_dir, wind_value="", with_local=True, with_watch=True)
    port = _hub_port(case_dir)
    try:
        assert port.wind_flow_missing(DAY_TEXT) is True
        assert port.valuation("600999", DAY_TEXT) is None
    finally:
        port.close()


def test_wind_present_valuation_reads_local_first(case_dir: Path) -> None:
    """对照组：Wind 有值日 A 源优先（`pct_src='A'`），证明缺失期判断确由 Wind 列驱动。"""
    hub_dir = case_dir / "hub"
    _write_hub(hub_dir, wind_value="400.00", with_local=True, with_watch=True)
    port = _hub_port(case_dir)
    try:
        assert port.wind_flow_missing(DAY_TEXT) is False
        payload = port.valuation("600999", DAY_TEXT)
        assert payload is not None
        assert payload["pct_src"] == "A"
        assert payload["pe_pct_5y"] == "0.2475"
    finally:
        port.close()


# ===== 五组：A-06 gaps =====


def _moneyflow_src(case_dir: Path) -> tuple[Path, Path]:
    """写 universe / quotes_latest 两件套，返回 (src_root, hub_root)。"""
    src = case_dir / "collect"
    hub = case_dir / "hub"
    _write_csv(
        src / "universe.csv",
        contracts.UNIVERSE_COLUMNS,
        [
            {
                "code": "002717",
                "name": "岭南股份",
                "market": "SZ",
                "board": "主板",
                "st": "0",
            },
            {
                "code": "002731",
                "name": "萃华珠宝",
                "market": "SZ",
                "board": "主板",
                "st": "0",
            },
            {
                "code": "301139",
                "name": "元道通信",
                "market": "SZ",
                "board": "创业板",
                "st": "0",
            },
        ],
    )
    _write_csv(
        src / "quotes_latest.csv",
        contracts.QUOTES_LATEST_COLUMNS,
        [
            {
                "code": "002717",
                "name": "岭南股份",
                "open": "1",
                "high": "1",
                "low": "1",
                "last": "1",
                "prev_close": "1",
                "vol": "100",
                "is_suspended": "0",
            },
            {
                "code": "002731",
                "name": "萃华珠宝",
                "open": "1",
                "high": "1",
                "low": "1",
                "last": "1",
                "prev_close": "1",
                "vol": "100",
                "is_suspended": "0",
            },
            {
                "code": "301139",
                "name": "元道通信",
                "open": "1",
                "high": "1",
                "low": "1",
                "last": "1",
                "prev_close": "1",
                "vol": "100",
                "is_suspended": "0",
            },
        ],
    )
    return src, hub


def test_gaps_record_missing_rank_codes_and_no_replay_wording(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A-06：排行榜可用但缺三只 → 逐只登记 1/5 日缺口；无「改回放」旧文案。

    功能：替身腾讯排行榜只返回一只（缺 002717/002731/301139），Wind 六列全空；
        断言 gaps 里三只的 `main_net/main_net_5d` 缺失条在，不再出现含「回放」
        且指向 2026-12-29 缓存的那种旧条目（现行只有 20/60 日 `ALL(3)` 一条）。
    """
    src, hub = _moneyflow_src(case_dir)
    monkeypatch.setattr(
        moneyflow_a,
        "fetch_tx_rank",
        lambda: {"600519": {"main_net": "1", "main_net_5d": "2"}},
    )
    monkeypatch.setattr(moneyflow_a, "fetch_wind_flow", lambda codes: ({}, []))

    rows, checks, gaps = moneyflow_a.load_moneyflow(src, DAY, hub)

    missing_codes = {
        item["code"] for item in gaps if item["field"] == "main_net/main_net_5d"
    }
    assert {"002717", "002731", "301139"} <= missing_codes
    for code in ("002717", "002731", "301139"):
        row = next(r for r in rows if r["code"] == code)
        assert row["main_net"] == "" and row["main_net_5d"] == ""
    # 20/60 日六列整列留空登记一条 ALL(全池只数)
    window_gaps = [item for item in gaps if item["code"] == "ALL(3)"]
    assert len(window_gaps) == 1
    assert "20/60" in window_gaps[0]["error"]
    # 不再出现「改回放」旧条目
    assert all("改回放" not in item["error"] for item in gaps)
    assert all("2026-12-29" not in item["error"] for item in gaps)
    # 东财/同花顺/缓存降级三项已退役，键恒为 False/0
    assert checks["em_available"] is False
    assert checks["ths_available"] is False
    assert checks["fallback_used"] is False
    assert checks["fallback_source_date"] == ""
    assert checks["main_net_20d_nonnull"] == 0
