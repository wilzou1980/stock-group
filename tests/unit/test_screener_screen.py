"""筛选模块（关卡 5 `screen`）的判据、分档与黄金值回归。

功能：
    把 `screen-contracts.md` §五（分档四条）、§8.2（S-1~S-13 可验收项）、
    §九（落地产物列）变成可执行断言。分两层：
        ① 纯函数层——`grade()` 的四种档位与 `m1_known` 闸门、`StockJudgement`
           的派生属性、`detail_columns()` 的列序、`self_check()` 的四类不成立项、
           `to_payload()` 的键集。**不依赖任何外部数据**，任何机器都能跑。
        ② 沙箱回归层——用 `tests/unit/_hub_sandbox.py` 造一份最小派生层与行情库，
           在两天上逐票比对期望档位、再由图推聚合计数。**不再读仓库的 `data/hub`
           或只读镜像**：那里只有 `build-hub` 真跑过的几天，`screen 2026-12-03`
           这类历史日永远没有当日份；`hub` 开关切到 program 后，旧黄金值会随
           「本机建过哪几天」红绿漂移，而契约 §8.1 的全池黄金值本来就要求该日
           派生层已真实产出，不是任何机器都能复现的。

参数：无（pytest 收集）。
返回：无。
异常：断言失败即 AssertionError。
副作用：沙箱层在 `data/tmp/hub_sandbox/` 下自建自删；不写 `data/outputs/`。

最容易被简化实现搞错的两点，本文件各有专门用例：
    ① A 档看 `(P1 or P2)` 而**不是** `pAny`——用 `pAny` 会把 `P1/P2/P3 = F/F/T`
       且 `m_pass == 3` 的票错升为 A（契约 §五 S-Q-04 用户已裁定）。
    ② `m1_known` 是 `m1 is not None`，**不是** `m1_mode != 'none'`——实测有
       `m1_mode='lite'` 却 `m1 is None` 的票，按 mode 判会放它们进 A/B/C。
"""

from __future__ import annotations

import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from stockgroup import config
from stockgroup.screener.tier import (
    detail_columns,
    grade,
    rows_to_csv_lines,
    screen,
    self_check,
    to_payload,
)
from stockgroup.screener.types import (
    M1_FULL,
    M1_LITE,
    M1_NONE,
    ScreenResult,
    StockJudgement,
    TierCount,
)
from tests.unit import _hub_sandbox

# 仓库根：子进程跑 CLI 时的 cwd，也是 `python -m stockgroup` 能 import 到的前提
PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]


def _judgement(**overrides: object) -> StockJudgement:
    """造一只十判据全过的票，供单测按需覆盖个别字段。

    功能：
        默认值取「A 档成立」的那一组，用例只改自己关心的字段，
        避免每个用例都重复写十几个字段。

    参数：
        overrides: 要覆盖的字段名与值（关键字形式）。

    返回：
        `StockJudgement` 实例。

    异常：
        TypeError: `overrides` 里给了不存在的字段名。

    副作用：无（纯构造）。
    """
    payload: dict[str, object] = {
        "code": "600000",
        "name": "测试股",
        "board": "沪主板",
        "close_cents": 1000,
        "f1": True,
        "f2": True,
        "f3": True,
        "f4": True,
        "m1": True,
        "m2": True,
        "m3": True,
        "p1": True,
        "p2": True,
        "p3": True,
        "m1_mode": M1_FULL,
        "m1_east": True,
        "tier_main": "A",
        "tier_east": "A",
        "is_limit_up": False,
        "is_limit_down": False,
    }
    payload.update(overrides)
    return StockJudgement(**payload)  # type: ignore[arg-type]


def _result(*rows: StockJudgement, pool: int) -> ScreenResult:
    """按给定明细行装配一个 `ScreenResult`，四档计数由 rows 反查得出。

    功能：
        让 `self_check()` 的用例能精确控制「计数与反查是否一致」——
        要造不成立项时故意让计数与 rows 不符。

    参数：
        rows: 逐只明细；空时四档计数全 0。
        pool: 可交易池只数。

    返回：
        `ScreenResult` 实例。

    异常：无。
    副作用：无（纯构造）。
    """
    return ScreenResult(
        as_of="2026-12-04",
        pool=pool,
        main=TierCount(
            tier_a=sum(1 for r in rows if r.tier_main == "A"),
            tier_b=sum(1 for r in rows if r.tier_main == "B"),
            tier_c=sum(1 for r in rows if r.tier_main == "C"),
            tier_d=sum(1 for r in rows if r.tier_main == "D"),
        ),
        east=TierCount(
            tier_a=sum(1 for r in rows if r.tier_east == "A"),
            tier_b=sum(1 for r in rows if r.tier_east == "B"),
            tier_c=sum(1 for r in rows if r.tier_east == "C"),
            tier_d=sum(1 for r in rows if r.tier_east == "D"),
        ),
        m1_mode_full=sum(1 for r in rows if r.m1_mode == M1_FULL),
        m1_mode_lite=sum(1 for r in rows if r.m1_mode == M1_LITE),
        m1_mode_none=sum(1 for r in rows if r.m1_mode == M1_NONE),
        m1_mode_none_suspended=0,
        m1_mode_none_no_source=sum(1 for r in rows if r.m1_mode == M1_NONE),
        board_other=sum(1 for r in rows if r.board == "其他"),
        rows=list(rows),
    )


# ---------------------------------------------------------------- 分档（契约 §五）


def test_grade_a_requires_p1_or_p2_not_pany() -> None:
    """A 档必须 `(P1 or P2)`，P3 单独成立不算——S-Q-04 用户已裁定。"""
    # P1/P2 皆假、P3 真：pAny 为真但 pShort 为假 → 只能到 B，不许升 A
    assert grade(f_all=True, m_pass=3, p_short=False, p_any=True, m1_known=True) == "B"
    # P1 真即够
    assert grade(f_all=True, m_pass=3, p_short=True, p_any=True, m1_known=True) == "A"


def test_grade_b_and_c_differ_only_by_p_any() -> None:
    """B 与 C 的唯一差别是 `pAny`：M 过 2 项、P 有任一项为 B，无则为 C。"""
    assert grade(f_all=True, m_pass=2, p_short=False, p_any=True, m1_known=True) == "B"
    assert grade(f_all=True, m_pass=2, p_short=False, p_any=False, m1_known=True) == "C"


def test_grade_m1_unknown_falls_to_d_even_with_everything_else_true() -> None:
    """`m1_known` 为假必落 D——这条是 S-5b 的结构性保证，不许靠计数补救。"""
    assert grade(f_all=True, m_pass=3, p_short=True, p_any=True, m1_known=False) == "D"


def test_grade_f_all_false_always_d() -> None:
    """F 不全过一律 D，即使 M 全过、P 全真。"""
    assert grade(f_all=False, m_pass=3, p_short=True, p_any=True, m1_known=True) == "D"


def test_m1_known_is_m1_is_not_none_not_m1_mode() -> None:
    """`m1_known` 看判据本身，不看 `m1_mode`——`lite` 票也可能 M1 为 None。"""
    # 模拟 12-07~12-11 的真实缺陷：m1_mode 记 lite，但 M1 一个可用源都没有
    lite_but_null = _judgement(m1=None, m1_mode=M1_LITE)
    assert lite_but_null.m1_known is False
    # 若按 m1_mode 判，这只票会被当成可判而错放行
    assert lite_but_null.m1_mode != M1_NONE
    # 主口径分档也必须是 D
    assert lite_but_null.f_all is True and lite_but_null.m_pass == 2


def test_m_pass_ignores_none_m1_and_counts_only_true() -> None:
    """`m_pass` 把 `m1 is None` 按 0 计（fail-closed），M2/M3 照常计入。"""
    assert _judgement(m1=None, m2=True, m3=True).m_pass == 2
    assert _judgement(m1=False, m2=True, m3=True).m_pass == 2
    assert _judgement(m1=True, m2=True, m3=True).m_pass == 3


def test_m_pass_east_uses_east_source_only() -> None:
    """对照口径的 `m_pass_east` 只认 `m1_east`，与主口径的 `m1` 无关。"""
    probe = _judgement(m1=True, m1_east=None, m2=True, m3=True)
    assert probe.m_pass == 3
    assert probe.m_pass_east == 2
    assert probe.m1_east_known is False


# ---------------------------------------------------------------- 明细列（契约 §九）


def test_detail_columns_match_design_22_plus_m1_known() -> None:
    """明细列序固定且覆盖十判据 + 两套 tier + 涨跌停两列 + missing。"""
    columns = detail_columns()
    # 设计 §9.2 定 22 列，实现补 m1_known 后 23 列——多出的那一列必须在，不许删
    assert len(columns) == 23
    assert columns == (
        "code",
        "name",
        "board",
        "close_cents",
        "m1_mode",
        "m1_known",
        "f1",
        "f2",
        "f3",
        "f4",
        "m1",
        "m2",
        "m3",
        "p1",
        "p2",
        "p3",
        "m_pass",
        "p_any",
        "tier_main",
        "tier_east",
        "is_limit_up",
        "is_limit_down",
        "missing",
    )


def test_rows_to_csv_lines_writes_empty_for_unknown_m1() -> None:
    """三态 M1 的「不可判」写空串，不写 0——写 0 会把「无数据」烧进明细。"""
    probe = _result(
        _judgement(m1=None, m1_mode=M1_NONE, tier_main="D", tier_east="D"), pool=1
    )
    line = rows_to_csv_lines(probe)[0]
    index = {name: pos for pos, name in enumerate(detail_columns())}
    assert line[index["m1"]] == ""
    assert line[index["m1_known"]] == "0"
    assert line[index["tier_main"]] == "D"


def test_rows_to_csv_lines_keeps_missing_semicolon_joined() -> None:
    """`missing` 多列用分号连接，空则空串。"""
    probe = _result(
        _judgement(missing=("cf_to_np", "deduct_q"), tier_main="D", tier_east="D"),
        pool=1,
    )
    line = rows_to_csv_lines(probe)[0]
    index = detail_columns().index("missing")
    assert line[index] == "cf_to_np;deduct_q"


# ---------------------------------------------------------------- 自检（契约 §8.2）


def test_self_check_passes_on_consistent_result() -> None:
    """结构自洽的结果必须零不成立项。"""
    probe = _result(_judgement(), pool=1)
    ok, problems = self_check(probe)
    assert ok is True
    assert problems == []


def test_self_check_catches_four_tier_sum_mismatch() -> None:
    """S-1：四档合计与 pool 不等必须被抓出来。"""
    probe = _result(_judgement(), pool=2)
    ok, problems = self_check(probe)
    assert ok is False
    assert any("S-1" in p for p in problems)


def test_self_check_catches_rows_length_mismatch() -> None:
    """S-2：`len(rows) != pool` 必须被抓出来。"""
    probe = _result(_judgement(), pool=3)
    ok, problems = self_check(probe)
    assert ok is False
    assert any("S-2" in p for p in problems)


def test_self_check_catches_unknown_m1_in_tier_a() -> None:
    """S-5b：M1 不可判却出现在 A 档，必须被抓出来。"""
    bad = _judgement(m1=None, m1_mode=M1_LITE, tier_main="A")
    probe = _result(bad, pool=1)
    ok, problems = self_check(probe)
    assert ok is False
    assert any("S-5b" in p for p in problems)


def test_self_check_catches_a_tier_without_p1_p2() -> None:
    """S-5：A 档票若 P1/P2 皆假（只 P3 真），必须被抓出来。"""
    bad = _judgement(p1=False, p2=False, p3=True, tier_main="A")
    probe = _result(bad, pool=1)
    ok, problems = self_check(probe)
    assert ok is False
    assert any("S-5" in p for p in problems)


def test_self_check_catches_none_split_mismatch() -> None:
    """S-11：none 的两成因（suspended + no_source）合计与 none 不等必须被抓出来。"""
    probe = _result(
        _judgement(m1=None, m1_mode=M1_NONE, tier_main="D", tier_east="D"), pool=1
    )
    # 故意把成因挪走一只，制造不成立
    probe.m1_mode_none_no_source = 0
    ok, problems = self_check(probe)
    assert ok is False
    assert any("S-11" in p for p in problems)


# ---------------------------------------------------------------- 输出结构（契约 §九）


def test_to_payload_has_all_contract_keys() -> None:
    """`screen_<d>.json` 的键集必须覆盖契约命令 7 与 §九 要求的全部字段。"""
    payload = to_payload(_result(_judgement(), pool=1))
    assert set(payload) == {
        "as_of",
        "pool",
        "main",
        "east",
        "m1_mode",
        "board_other",
        "detail_csv",
    }
    assert set(payload["main"]) == {"A", "B", "C", "D", "sum"}
    assert set(payload["m1_mode"]) == {
        "full",
        "lite",
        "none",
        "none_suspended",
        "none_no_source",
    }
    # `detail_csv` 由 cmd_screen 填，screen() 侧必须是 null 而不是空串
    assert payload["detail_csv"] is None


# ---------------------------------------------------------------- 命令行退出码（附录 B）


def _run_cli(arguments: list[str]) -> subprocess.CompletedProcess[str]:
    """以子进程跑 `python -m stockgroup <argv>`，回传完整结果。

    功能：
        沿用 `tests/integration/test_cli_contracts.py` 的 `_run` 口径：cwd 固定为
        仓库根、`PYTHONPATH=vendor`、`PYTHONIOENCODING=utf-8`。用子进程而不是直接
        调 `main()`，是为了同时守住「进程退出码」这条契约（真退出码只有子进程有）。

    参数：
        arguments: 子命令与参数列表（不含 `-m stockgroup`）。

    返回：
        `CompletedProcess`，含 `returncode` / `stdout` / `stderr`。

    异常：无（子进程失败也返回结果对象）。

    副作用：启动一个子进程；只读。
    """
    return subprocess.run(
        [sys.executable, "-m", "stockgroup", *arguments],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={
            **__import__("os").environ,
            "PYTHONPATH": "vendor",
            "PYTHONIOENCODING": "utf-8",
        },
        timeout=900,
        check=False,
    )


@pytest.mark.skipif(
    not config.DB_PATH.is_file(), reason="行情库缺失，无法验证库不存在分支"
)
def test_screen_missing_db_exits_3() -> None:
    """库文件不存在属于「数据没到」，退 3 而不是 1 或 2（附录 B）。"""
    missing = PROJECT_ROOT / "data" / "tmp" / "w161" / "no_such.db"
    if missing.exists():
        pytest.skip("临时库路径已存在，避免误删他人文件")
    result = _run_cli(["screen", "2026-12-04", "--db", str(missing)])
    assert result.returncode == 3, f"stdout={result.stdout!r} stderr={result.stderr!r}"


def test_screen_unknown_day_exits_3() -> None:
    """当日派生层无池文件属于「数据没到」，退 3，不许把 0 只票当筛选成功退 0。"""
    result = _run_cli(["screen", "2026-12-20"])
    assert result.returncode == 3, f"stdout={result.stdout!r} stderr={result.stderr!r}"
    # 不许输出五行「全 0 但自洽」的分档
    assert "[screen] main" not in result.stdout


# ------------------------------------------------------- 沙箱回归（逐票期望表）


def _run_sandbox_screen(day: str) -> tuple[ScreenResult, dict[str, int]]:
    """在沙箱里跑一天筛选，返回结果与该天的聚合期望。

    功能：
        每次新建独立沙箱（uuid 目录），跑完即删。`port` 只读沙箱自身，
        不受 `switches.json` 的 `hub` 开关与本机 `data/hub` 影响。

    参数：
        day: 截止日 `'YYYY-MM-DD'`，只允许沙箱造过的 `DAY_A` / `DAY_B`。

    返回：
        `(筛选结果, 聚合期望)`。

    异常：
        `GateFailure`: 可交易池与逐票明细只数不一致（正常不会发生）。

    副作用：`data/tmp/hub_sandbox/<uuid12>/` 下建夹具，退出即删。
    """
    with _hub_sandbox.build_sandbox() as box:
        port = box.port()
        try:
            result = screen(date.fromisoformat(day), port)
        finally:
            port.close()
    return result, _hub_sandbox.expected_summary(day)


def _assert_rows_match_expectation(day: str, result: ScreenResult) -> None:
    """逐票比对档位、M1 取源模式与涨跌停标记。"""
    expected = _hub_sandbox.EXPECTED[day]
    by_code = {row.code: row for row in result.rows}
    assert set(by_code) == set(expected), "沙箱可交易池的票集必须与期望表一致"
    for code, want in expected.items():
        got = by_code[code]
        assert (got.tier_main, got.tier_east) == (want.tier_main, want.tier_east), (
            f"{code} 档位 {got.tier_main}/{got.tier_east}，"
            f"期望 {want.tier_main}/{want.tier_east}"
        )
        assert got.m1_mode == want.mode, (
            f"{code} m1_mode={got.m1_mode}，期望 {want.mode}"
        )
        assert got.is_limit_up is (want.limit == "up"), f"{code} 涨停标记不符"
        assert got.is_limit_down is (want.limit == "down"), f"{code} 跌停标记不符"


def _assert_summary_matches(
    day: str, result: ScreenResult, summary: dict[str, int]
) -> None:
    """比对聚合计数：两套四档、m1_mode 三支与两条成因、涨跌停数。"""
    assert result.pool == summary["pool"]
    assert (
        result.main.tier_a,
        result.main.tier_b,
        result.main.tier_c,
        result.main.tier_d,
    ) == (
        summary["main_a"],
        summary["main_b"],
        summary["main_c"],
        summary["main_d"],
    )
    assert (
        result.east.tier_a,
        result.east.tier_b,
        result.east.tier_c,
        result.east.tier_d,
    ) == (
        summary["east_a"],
        summary["east_b"],
        summary["east_c"],
        summary["east_d"],
    )
    assert (result.m1_mode_full, result.m1_mode_lite, result.m1_mode_none) == (
        summary["mode_full"],
        summary["mode_lite"],
        summary["mode_none"],
    )
    assert result.m1_mode_none_suspended == summary["none_suspended"]
    assert result.m1_mode_none_no_source == summary["none_no_source"]
    assert sum(1 for row in result.rows if row.is_limit_up) == summary["limit_up"]
    assert sum(1 for row in result.rows if row.is_limit_down) == summary["limit_down"]


def test_screen_sandbox_day_a_matches_expectation() -> None:
    """12-03：逐票档位、m1_mode 三支与涨停各 1 均对沙箱期望表成立。"""
    result, summary = _run_sandbox_screen(_hub_sandbox.DAY_A)
    _assert_rows_match_expectation(_hub_sandbox.DAY_A, result)
    _assert_summary_matches(_hub_sandbox.DAY_A, result, summary)
    ok, problems = self_check(result)
    assert ok is True, problems


def test_screen_sandbox_day_b_matches_expectation() -> None:
    """12-04：同一套池与日 K 只换资金流，档位必须按「当日份」变化。

    判别锚点：`000001` 去掉 Wind 后由 full 变 none/no_source（主口径落 D，
    对照口径仍 A——lite 口径 2026-12-31 已取消），`000002` 当日无资金流行则由
    B 落 D（none/no_source）。若实现改读「最近一份」而不是当日份，这两条会同时红。
    """
    result, summary = _run_sandbox_screen(_hub_sandbox.DAY_B)
    _assert_rows_match_expectation(_hub_sandbox.DAY_B, result)
    _assert_summary_matches(_hub_sandbox.DAY_B, result, summary)
    ok, problems = self_check(result)
    assert ok is True, problems
    by_code = {row.code: row for row in result.rows}
    assert by_code["000001"].m1_mode == M1_NONE
    assert by_code["000002"].tier_main == "D"
    assert by_code["000002"].m1_mode == M1_NONE


def test_screen_pool_is_tradable_filtered_not_len_pool() -> None:
    """S-13：`pool` 是 `tradable==1` 过滤后的数，`len(pool())` 更大且两者必须不等。

    沙箱池造 12 只，其中 1 只 ST、1 只退市整理，可交易池应为 10 只。
    """
    with _hub_sandbox.build_sandbox() as box:
        port = box.port()
        try:
            pool_raw = len(port.pool(_hub_sandbox.DAY_B))
            result = screen(date.fromisoformat(_hub_sandbox.DAY_B), port)
        finally:
            port.close()
    assert pool_raw == 12
    assert result.pool == 10
    assert pool_raw != result.pool


def test_screen_unknown_m1_never_in_active_tiers() -> None:
    """S-5b/S-6：两天全池里 `m1 is None` 与 `m1_mode == none` 的票全部落 D。"""
    for day in (_hub_sandbox.DAY_A, _hub_sandbox.DAY_B):
        result, _ = _run_sandbox_screen(day)
        # 先证明不是空跑：派生层真取到 10 只可交易票，否则下面的断言会假绿
        assert result.pool == 10, f"{day} 可交易池 {result.pool} 只，沙箱夹具没造齐"
        for judgement in result.rows:
            if judgement.m1 is None:
                assert judgement.tier_main == "D", (
                    f"{judgement.code} 落 {judgement.tier_main}"
                )
            if judgement.m1_east is None:
                assert judgement.tier_east == "D", (
                    f"{judgement.code} 落 {judgement.tier_east}"
                )
            if judgement.m1_mode == M1_NONE:
                assert judgement.tier_main == "D", (
                    f"{judgement.code} 落 {judgement.tier_main}"
                )


def test_screen_limit_counts_match_snapshot_four_prices() -> None:
    """S-12：涨跌停只用 `snapshot()` 的四价判，且涨跌停幅度按板块取。

    沙箱两只：`600001`（沪主板，昨收 10.00 → 涨停价 11.00，last == high == 11.00）
    与 `300002`（创业板，昨收 10.00 → 跌停价 8.00，last == low == 8.00）。
    两天都必须各自只命中这两只：若实现改用 `bars` 的收盘价或把所有板块都按
    10% 算，`300002` 会掉出跌停（8.00 距 10.00 是 −20%）。
    """
    for day in (_hub_sandbox.DAY_A, _hub_sandbox.DAY_B):
        result, _ = _run_sandbox_screen(day)
        up_codes = sorted(row.code for row in result.rows if row.is_limit_up)
        down_codes = sorted(row.code for row in result.rows if row.is_limit_down)
        assert up_codes == ["600001"], f"{day} 涨停只数 {up_codes}"
        assert down_codes == ["300002"], f"{day} 跌停只数 {down_codes}"
