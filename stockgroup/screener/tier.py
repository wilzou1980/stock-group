"""筛选层编排：遍历可交易池、调三组判据、分两套档、返回 `ScreenResult`。

功能：
    本模块是 `screener` 的唯一入口。它只做四件事——取池、调判据、分档、装配结果，
    判据算式本身在 `fundamental.py` 与 `money_tech.py`，数据结构在 `types.py`。
    **不 print、不打开文件、不 import csv / sqlite3**：stdout 五行、CSV/JSON 落盘
    与退出码全部归 `cli/commands.py` 的 `cmd_screen`（契约 §一 与设计文档 §一）。

参数：无（本模块只定义函数）。
返回：无。
异常：`GateFailure`：`len(rows) != pool` 时抛（程序 bug，不是数据问题）。
副作用：无（只读 `DataPort`，不写任何文件）。

依据：`screen-contracts.md` §一（定位）、§三（可交易池）、§五（分档）、§八（验收）；
      `docs/架构/筛选模块设计_20261210.md` §5.1、§10.1。
"""

from __future__ import annotations

from datetime import date
from typing import Any

from stockgroup import config
from stockgroup.errors import GateFailure
from stockgroup.screener.fundamental import judge_fundamental
from stockgroup.screener.money_tech import (
    HI52_WINDOW_BARS,
    judge_limit,
    judge_money,
    judge_tech,
)
from stockgroup.screener.types import (
    KNOWN_BOARDS,
    M1_FULL,
    M1_LITE,
    M1_NONE,
    TIER_A,
    TIER_B,
    TIER_C,
    TIER_D,
    TIERS,
    ScreenResult,
    StockJudgement,
    TierCount,
)
from stockgroup.traders.ports import DataPort


def _tradable_rows(data: DataPort, as_of_text: str) -> list[dict[str, Any]]:
    """取当日可交易池。

    功能：
        `DataPort.pool()` 返回的是**全池**（含 ST 与退市整理），必须自己按
        `tradable == 1` 过滤。实测（2026-12-03/04）：`len(pool())` 恒 4,606，
        过滤后 4,424 / 4,423 才等于 `golden.tradable_pool`。

        `tradable` 在返回行里是 **`int`** 1/0，不是字符串；键缺失时**故意抛
        `KeyError`** 让上游发现，不许 `get("tradable", 0)` 静默当 0——那会把整池
        判成空池，`sum == pool == 0` 全绿通过。

    参数：
        data: 数据端口。
        as_of_text: 截止日 `'YYYY-MM-DD'`。

    返回：
        可交易池行列表。

    异常：
        KeyError: 行里没有 `tradable` 键时抛出（上游数据契约被破坏）。

    副作用：无（只读）。
    """
    return [row for row in data.pool(as_of_text) if int(row["tradable"]) == 1]


def grade(
    *, f_all: bool, m_pass: int, p_short: bool, p_any: bool, m1_known: bool
) -> str:
    """按契约 §五 四条 + 补-1 给一只票分档。

    功能：
        顺序即语义：A → B → C → 其余 D，先命中先走，一只票只落一档。
        四个独立 `return`，不写嵌套 `if/elif`（契约 §五 明令）。

        `m1_known = (M1 判据 is not None)`，为 False 时整只直接 D——不是「M1 判
        False、其余照算」，而是连 C 都进不去。`m_pass` 在 M1 为 None 时只数 M2/M3
        两项，仍可达 2，所以必须在算式之外单独设这道闸门。

        **不得用 `m1_mode != 'none'` 代替**：12-07~12-11 的 lite 票 M1 全为 None
        （366/295/426/6/455 只），mode 判法会把它们错升 B/C（12-11 一天差 7 只）。

        **A 档只用 `p_short`（P1 or P2），禁 `p_any`**：`300908 中炬食品` 这类
        `m_pass==3` 但 `P1/P2/P3 = F/F/T` 的票黄金档是 B，用 `p_any` 会错升 A。

    参数：
        f_all: F1~F4 是否全过。
        m_pass: 本口径 M1~M3 过几项（0~3）。
        p_short: P1 或 P2。
        p_any: P1 或 P2 或 P3。
        m1_known: 本口径 M1 是否有可判值。

    返回：
        `'A'` / `'B'` / `'C'` / `'D'` 之一。

    异常：无。
    副作用：无（纯函数）。
    """
    # 闸门：M1 不可判一律 D，四档全不进
    if not m1_known:
        return TIER_D
    # A：F 全过 + M 全过 3 项 + (P1 or P2)
    if f_all and m_pass == 3 and p_short:
        return TIER_A
    # B：F 全过 + M 过 2 项以上 + P 任一项
    if f_all and m_pass >= 2 and p_any:
        return TIER_B
    # C：F 全过 + M 过 2 项以上（不看 P）
    if f_all and m_pass >= 2:
        return TIER_C
    return TIER_D


def screen(as_of: date, data: DataPort) -> ScreenResult:
    """跑一次完整筛选，返回两套口径的档位与逐只明细。

    功能：
        遍历当日可交易池，逐只调三组判据（F / M / P + 涨跌停），按两套 M1 分别
        分档，累加四档计数与 `m1_mode` 三支计数，装配 `ScreenResult`。

        每只票只取四次数：`snapshot` / `indicators` / `moneyflow` / `bars(250)`。
        `bars(250)` 一次同时供 P1、P2、P3（52 周高点用它的 `max(high_cents)`，
        与 `hi_lo_52w()` 实测完全等价），省掉第四路往返。

    参数：
        as_of: 截止日（`date`）。
        data: 数据端口（`HubDataPort` 满足该协议）。

    返回：
        `ScreenResult`，`rows` 长度等于 `pool`。

    异常：
        `GateFailure`: `len(rows) != pool` 时抛出——这是程序 bug，不是数据问题。

    副作用：无（只读端口，不写文件、不打印）。
    """
    # 唯一一处 strftime：DataPort 各方法都收 'YYYY-MM-DD' 字符串
    as_of_text = as_of.strftime(config.DATE_FORMAT_DASHED)

    pool_rows = _tradable_rows(data, as_of_text)

    # 四档计数：按 TIERS 顺序建数组，下标即档位
    main_counts: dict[str, int] = {tier: 0 for tier in TIERS}
    east_counts: dict[str, int] = {tier: 0 for tier in TIERS}
    # m1_mode 三支计数与 none 两成因计数
    mode_counts: dict[str, int] = {M1_FULL: 0, M1_LITE: 0, M1_NONE: 0}
    none_cause_counts: dict[str, int] = {"suspended": 0, "no_source": 0}
    board_other = 0
    rows: list[StockJudgement] = []

    for row in pool_rows:
        code = str(row["code"])
        board = str(row["board"])
        name = str(row["name"])

        snap = data.snapshot(code, as_of_text)
        ind = data.indicators(code, as_of_text)
        flow = data.moneyflow(code, as_of_text)
        bars = data.bars(code, as_of_text, HI52_WINDOW_BARS)

        # 当日收盘价（分）：与涨跌停四价同源，都取同一次 snapshot() 调用（S-12）
        # 当日无快照（停牌或未落库）时 snap 为 None，收盘价记 None 而不是 0
        raw_close = snap.get("last_cents") if snap is not None else None
        close_cents = int(raw_close) if raw_close is not None else None

        (f1, f2, f3, f4), miss_f = judge_fundamental(ind)
        (m1, m2, m3), mode, m1_east, none_cause, miss_m = judge_money(snap, flow)
        (p1, p2, p3), miss_p = judge_tech(bars)
        is_up, is_down, miss_l = judge_limit(snap, board)

        # missing 是四个判据组缺失列的并集，保序去重
        missing = tuple(dict.fromkeys(miss_f + miss_m + miss_p + miss_l))

        judgement = StockJudgement(
            code=code,
            name=name,
            board=board,
            close_cents=close_cents,
            f1=f1,
            f2=f2,
            f3=f3,
            f4=f4,
            m1=m1,
            m2=m2,
            m3=m3,
            p1=p1,
            p2=p2,
            p3=p3,
            m1_mode=mode,
            m1_east=m1_east,
            tier_main="",
            tier_east="",
            is_limit_up=is_up,
            is_limit_down=is_down,
            missing=missing,
        )
        # 两套口径共用同一个 grade()，只换 m_pass 与 m1_known 两个入参
        judgement.tier_main = grade(
            f_all=judgement.f_all,
            m_pass=judgement.m_pass,
            p_short=judgement.p_short,
            p_any=judgement.p_any,
            m1_known=judgement.m1_known,
        )
        judgement.tier_east = grade(
            f_all=judgement.f_all,
            m_pass=judgement.m_pass_east,
            p_short=judgement.p_short,
            p_any=judgement.p_any,
            m1_known=judgement.m1_east_known,
        )

        main_counts[judgement.tier_main] += 1
        east_counts[judgement.tier_east] += 1
        mode_counts[mode] += 1
        if mode == M1_NONE and none_cause:
            none_cause_counts[none_cause] += 1
        if board not in KNOWN_BOARDS:
            board_other += 1

        rows.append(judgement)

    pool = len(pool_rows)

    # 契约 §二 的硬约束：rows 长度必须等于 pool，不相等即程序 bug
    if len(rows) != pool:
        raise GateFailure(f"rows 只数 {len(rows)} != 可交易池 {pool}")

    return ScreenResult(
        as_of=as_of_text,
        pool=pool,
        main=TierCount(
            tier_a=main_counts[TIER_A],
            tier_b=main_counts[TIER_B],
            tier_c=main_counts[TIER_C],
            tier_d=main_counts[TIER_D],
        ),
        east=TierCount(
            tier_a=east_counts[TIER_A],
            tier_b=east_counts[TIER_B],
            tier_c=east_counts[TIER_C],
            tier_d=east_counts[TIER_D],
        ),
        m1_mode_full=mode_counts[M1_FULL],
        m1_mode_lite=mode_counts[M1_LITE],
        m1_mode_none=mode_counts[M1_NONE],
        m1_mode_none_suspended=none_cause_counts["suspended"],
        m1_mode_none_no_source=none_cause_counts["no_source"],
        board_other=board_other,
        rows=rows,
    )


def self_check(result: ScreenResult) -> tuple[bool, list[str]]:
    """按契约 §8.2 的 S-1~S-7 逐条自检，返回是否全过与不成立项。

    功能：
        把「四档闭合、rows 反查一致、M1 闸门有效、两套 pool 相等」这些验收条件
        变成可执行的断言集合，供 `cmd_screen` 决定打印 `OK` 还是 `MISMATCH`。
        本函数是纯函数，不打印、不抛异常——结论交给调用方决定怎么用。

        S-6 与 S-5b 的判据都是 `m1_known`（即 `m1 is not None`），**不是**
        `m1_mode != 'none'`：12-07~12-11 有 `m1_mode='lite'` 却 `m1 is None` 的票
        （366/295/426/6/455 只），按 mode 判会漏检。

    参数：
        result: `screen()` 的返回值。

    返回：
        `(是否全过, 不成立项说明列表)`；全过时列表为空。

    异常：无。
    副作用：无（纯函数）。
    """
    problems: list[str] = []

    # S-1：两套口径四档合计都等于 pool
    if result.main.total != result.pool:
        problems.append(f"S-1 main 四档合计 {result.main.total} != pool {result.pool}")
    if result.east.total != result.pool:
        problems.append(f"S-1 east 四档合计 {result.east.total} != pool {result.pool}")

    # S-2：rows 长度等于 pool
    if len(result.rows) != result.pool:
        problems.append(f"S-2 rows 只数 {len(result.rows)} != pool {result.pool}")

    # S-3：m1_mode 三段合计等于 pool
    if result.m1_mode_total != result.pool:
        problems.append(
            f"S-3 m1_mode 三支合计 {result.m1_mode_total} != pool {result.pool}"
        )

    # S-4：四档计数与 rows 反查逐项相等
    for tier, expected in (
        (TIER_A, result.main.tier_a),
        (TIER_B, result.main.tier_b),
        (TIER_C, result.main.tier_c),
        (TIER_D, result.main.tier_d),
    ):
        actual = sum(1 for r in result.rows if r.tier_main == tier)
        if actual != expected:
            problems.append(f"S-4 main {tier} 反查 {actual} != 计数 {expected}")
    for tier, expected in (
        (TIER_A, result.east.tier_a),
        (TIER_B, result.east.tier_b),
        (TIER_C, result.east.tier_c),
        (TIER_D, result.east.tier_d),
    ):
        actual = sum(1 for r in result.rows if r.tier_east == tier)
        if actual != expected:
            problems.append(f"S-4 east {tier} 反查 {actual} != 计数 {expected}")

    # S-5：A 档全部 m_pass==3 且 P1/P2 至少一项；B 档全部 m_pass>=2 且 P 任一项
    for judgement in result.rows:
        if judgement.tier_main == TIER_A:
            if judgement.m_pass != 3:
                problems.append(f"S-5 {judgement.code} 落 A 但 m_pass={judgement.m_pass}")
            if not judgement.p_short:
                problems.append(f"S-5 {judgement.code} 落 A 但 P1/P2 皆不成立")
        elif judgement.tier_main == TIER_B:
            if judgement.m_pass < 2:
                problems.append(f"S-5 {judgement.code} 落 B 但 m_pass={judgement.m_pass}")
            if not judgement.p_any:
                problems.append(f"S-5 {judgement.code} 落 B 但 P 三项皆不成立")
        elif judgement.tier_main == TIER_C and judgement.m_pass < 2:
            problems.append(f"S-5 {judgement.code} 落 C 但 m_pass={judgement.m_pass}")

    # S-5b / S-6：M1 不可判的票必落 D（两套口径各查一次）
    for judgement in result.rows:
        if not judgement.m1_known and judgement.tier_main != TIER_D:
            problems.append(
                f"S-5b {judgement.code} M1 不可判却落 {judgement.tier_main}"
                f"（m1_mode={judgement.m1_mode}）"
            )
        if not judgement.m1_east_known and judgement.tier_east != TIER_D:
            problems.append(
                f"S-6 {judgement.code} east M1 不可判却落 {judgement.tier_east}"
            )

    # S-7：两套口径的 pool 相等（结构上只有一个 pool，仍显式检查作文档）
    if result.main.total != result.east.total:
        problems.append(
            f"S-7 main 合计 {result.main.total} != east 合计 {result.east.total}"
        )

    # S-11：none 的两成因合计等于 none（契约 §8.2 原文：suspended + no_source == none）
    if result.m1_mode_none_split_total != result.m1_mode_none:
        problems.append(
            f"S-11 none 成因合计 {result.m1_mode_none_split_total}"
            f" != none {result.m1_mode_none}"
        )

    return (not problems, problems)


def to_payload(result: ScreenResult) -> dict[str, Any]:
    """把筛选结果转成 `screen_<d>.json` 的完整内容。

    功能：
        stdout 五行、`--json` 输出、落盘 JSON 三者**同源于本函数**，保证 S-9
        「JSON 与 stdout 数值一致」不是靠人工对齐而是结构上只有一份来源。
        `detail_csv` 由 `cmd_screen` 填（`screen()` 不碰路径），故此处留 `None`。

    参数：
        result: `screen()` 的返回值。

    返回：
        可直接 `json.dumps` 的字典。

    异常：无。
    副作用：无（纯函数）。
    """
    return {
        "as_of": result.as_of,
        "pool": result.pool,
        "main": result.main.as_dict(),
        "east": result.east.as_dict(),
        "m1_mode": {
            "full": result.m1_mode_full,
            "lite": result.m1_mode_lite,
            "none": result.m1_mode_none,
            "none_suspended": result.m1_mode_none_suspended,
            "none_no_source": result.m1_mode_none_no_source,
        },
        "board_other": result.board_other,
        "detail_csv": None,
    }


def detail_columns() -> tuple[str, ...]:
    """明细 CSV 的列顺序（22 列）。

    功能：
        契约 §九 只说「含各判据列 + 两套 tier + 涨跌停两列」，没有列清单；
        设计文档 §9.2 定了 22 列，全部由 `StockJudgement` 字段直接映射，
        不含任何需要二次取数的列。**不写 `f_all`**（可由四项重算，冗余列会带来
        同一事实两个字段不一致的风险），**不写 `m1_east`**（east 逐只判据不对外交付）。

    参数：无。
    返回：22 个列名，顺序即 CSV 列序。
    异常：无。
    副作用：无。
    """
    return (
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


def _bool_text(value: bool) -> str:
    """把布尔判据写成明细 CSV 用的 `1`/`0`。

    功能：与 BOT 侧 `全量明细` 的 F1~P3 列同格式，便于人工逐列对照。
    参数：value: 判据布尔值。
    返回：`'1'` 或 `'0'`。
    异常：无。
    副作用：无（纯函数）。
    """
    return "1" if value else "0"


def _tri_text(value: bool | None) -> str:
    """把三态判据写成明细 CSV 用的 `1`/`0`/空串。

    功能：
        空串表示**不可判**。写 `0` 冒充不可判是错的——BOT 现有 CSV 正是这样做的
        （12-07 `M1` 空串 367 行、12-09 空串 428 行），照抄会把「无数据」永久烧进
        明细。故同时输出 `m1_known` 一列，让下游无需从 `m1` 反推。

    参数：value: 三态判据值。
    返回：`'1'` / `'0'` / `''`。
    异常：无。
    副作用：无（纯函数）。
    """
    if value is None:
        return ""
    return "1" if value else "0"


def rows_to_csv_lines(result: ScreenResult) -> list[list[str]]:
    """把逐只明细转成 CSV 行（不含表头）。

    功能：
        一次算出所有行，供 `cmd_screen` 写「全量明细」与 `--detail-csv` 两份副本，
        避免同内容算两遍。`close_cents` 直接取 `StockJudgement.close_cents`——该值
        在 `screen()` 里与涨跌停四价同源于一次 `snapshot()` 调用（S-12），此处只做
        字符串化，不重新取数。

    参数：
        result: `screen()` 的返回值。

    返回：
        每行一个字符串列表，列序见 `detail_columns()`。

    异常：无。
    副作用：无（纯函数）。
    """
    lines: list[list[str]] = []
    for judgement in result.rows:
        lines.append(
            [
                judgement.code,
                judgement.name,
                judgement.board,
                "" if judgement.close_cents is None else str(judgement.close_cents),
                judgement.m1_mode,
                _bool_text(judgement.m1_known),
                _bool_text(judgement.f1),
                _bool_text(judgement.f2),
                _bool_text(judgement.f3),
                _bool_text(judgement.f4),
                _tri_text(judgement.m1),
                _bool_text(judgement.m2),
                _bool_text(judgement.m3),
                _bool_text(judgement.p1),
                _bool_text(judgement.p2),
                _bool_text(judgement.p3),
                str(judgement.m_pass),
                _bool_text(judgement.p_any),
                judgement.tier_main,
                judgement.tier_east,
                _bool_text(judgement.is_limit_up),
                _bool_text(judgement.is_limit_down),
                ";".join(judgement.missing),
            ]
        )
    return lines


# 本模块对外导出的名字
__all__ = [
    "detail_columns",
    "grade",
    "rows_to_csv_lines",
    "screen",
    "self_check",
    "to_payload",
]
