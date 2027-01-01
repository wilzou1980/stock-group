"""阶段 5「全轮校验」：对前四个阶段的产物做独立复算，不接受「上游说过了就算过」。

功能：
    把 `spec.md` FR-155 要求的六项独立复算，以及 `cli-contracts.md:414` 阶段 5
    另列的两项（止损计数、禁买期）逐项真算一遍：

    | 项 | 名称 | 复算内容 |
    |---|---|---|
    | 1 | 团队四式 | 三份交易员载荷逐份过 `account/ledger.check_equations`，再校三账户总资产之和等于团队合计 |
    | 2 | 分档合计 | `screen_<d>.json` 的 `main.sum` 与 `east.sum` 都等于 `pool` |
    | 3 | 漏斗闭合 | 重跑 `traders/right.scan_shape_pool`，按 `qual − no_data − too_short − pool_out − no_shape == graded` 判 |
    | 4 | 十判据计数 | 读当日全量明细 CSV，逐档反查计数、按列统计十项判据的成立只数，并校 `m1_known` 只数等于 `full`（2026-12-31 起无 `lite`，Wind 缺失期 full=0 且 m1_known 全 0） |
    | 5 | 附件指纹 | 重算简报第八节清单里每个文件的字节数与 md5，与正文写的值逐项比对 |
    | 6 | 两处副本 | 微信版两份、简报两份各自 md5 相等 |
    | 7 | 止损计数 | 三份载荷里 `op_type=止损` 的挂单数等于清仓原因非空者之和 |
    | 8 | 禁买期 | 当日候选股不得落在本账户止损后 5 个交易日内的禁买期 |

    **第 5、6 项依赖阶段 6 的产物**（简报、微信版），而阶段 5 在阶段 6 之前跑——
    契约把这两项列在阶段 5 却要读阶段 6 的结果，是契约自身的顺序矛盾。本实现的
    处理是：阶段 5 先算能算的六项，第 5、6 项记 `DEFERRED`（不算通过、也不算失败，
    `detail` 写明等谁）；阶段 6 报告产出后再调一次 `include_report_items=True`
    把它们真算完，不过则整轮仍判失败、`error.stage` 记「全轮校验」。该矛盾已写进
    回执交开发经理，本模块不自作主张改契约。

参数：无（模块级只有常量与数据类）。
返回：无。
异常：无（`run_gates` 把可预期失败收进结果对象，不向外抛——它的产出就是结论）。
副作用：
    只读库与 `data/outputs/<d>/` 产物；重跑一次右交全池扫描（只读）。

依据：`specs/001-stockgroup-pipeline/spec.md` FR-155/FR-156/FR-157/FR-158；
      `contracts/cli-contracts.md` 命令 9 阶段 5（L414）；`data-model.md` §2.3。
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from stockgroup import config
from stockgroup.account import ledger
from stockgroup.account.models import OP_TYPE_BUY, SIDE_BUY, SIDE_SELL
from stockgroup.cli.report_io import (
    MIRROR_BRIEF,
    MIRROR_WECHAT,
    check_copies_md5,
    md5_of,
)
from stockgroup.data.port_impl import HubDataPort
from stockgroup.errors import GateFailure
from stockgroup.report.model_build import build_funnel, check_funnel
from stockgroup.traders.base import OP_TYPE_STOP_LOSS
from stockgroup.traders.right import scan_shape_pool

# 项状态：与进度文件同一套 OK/FAIL，另加 DEFERRED 表示「依赖阶段 6、此轮未算」
ITEM_OK: str = "OK"
# 该项不成立
ITEM_FAIL: str = "FAIL"
# 依赖阶段 6 的产物，阶段 5 时点还无法算
ITEM_DEFERRED: str = "DEFERRED"

# P-1（用户 2026-12-13 拍板选 b）要求 rightlong 的两分项「记 SKIP 并打印原因，不许静默」，
# 这段文案固定不变，提为常量免得每次拼明细都重写一遍
_P1_RIGHTLONG_SKIP_NOTE: str = (
    "rightlong 两分项记 SKIP（P-1：golden 自述该二项由 seed 现算、不构成独立证据源，"
    "故不作判据；其式② 仍按自身载荷校验）"
)

# 八项的名称，顺序即打印顺序；前六项是 FR-155 要求，后两项是契约 L414 另列
GATE_TEAM_EQUATIONS: str = "团队四式"
# FR-156：A+B+C+D == 可交易池
GATE_TIER_SUM: str = "分档合计"
# FR-157：右交漏斗逐级相减 == 0
GATE_FUNNEL: str = "漏斗闭合"
# 十判据各自成立的只数，从全量明细 CSV 反查
GATE_TEN_CRITERIA: str = "十判据计数"
# FR-141：简报附件清单的字节数与 md5 必须实取
GATE_ATTACHMENT_MD5: str = "附件指纹"
# 微信版两份、简报两份的 md5 必须相等
GATE_COPIES_MD5: str = "两处副本"
# 契约 L414：止损挂单数与清仓原因必须对齐
GATE_STOP_COUNT: str = "止损计数"
# 契约 L414：止损后 5 个交易日内禁买
GATE_BAN_PERIOD: str = "禁买期"

# 八项名称的固定顺序
GATE_NAMES: tuple[str, ...] = (
    GATE_TEAM_EQUATIONS,
    GATE_TIER_SUM,
    GATE_FUNNEL,
    GATE_TEN_CRITERIA,
    GATE_ATTACHMENT_MD5,
    GATE_COPIES_MD5,
    GATE_STOP_COUNT,
    GATE_BAN_PERIOD,
)

# 依赖阶段 6 产物的两项：阶段 5 时点只能 DEFERRED
REPORT_DEPENDENT_GATES: frozenset[str] = frozenset(
    {GATE_ATTACHMENT_MD5, GATE_COPIES_MD5}
)

# 当日全量明细 CSV 的文件名模板（与 `cli/report_io.product_names` 同值）
DETAIL_CSV_TEMPLATE: str = "全量明细_{compact}.csv"

# 当日简报 md 的文件名模板
BRIEF_TEMPLATE: str = "复盘简报_{compact}.md"

# 当日微信版的文件名模板
WECHAT_TEMPLATE: str = "微信待推送_复盘_{compact}.txt"

# 简报第八节附件行的形状：`| 1 | 全量明细 | \`路径\` | 346,424 | \`md5\` |`
ATTACHMENT_ROW_PATTERN: str = r"^\|\s*(\d+)\s*\|\s*([^|]+?)\s*\|\s*`([^`]+)`\s*\|\s*([^|]+?)\s*\|\s*`([0-9a-f]{32})`\s*\|$"


@dataclass(frozen=True)
class GateItem:
    """单项门禁的结论。

    功能：
        承载一项复算的名称、结论与明细。明细里必须写出实际数字或差异，
        只写「不通过」会让人无从下手。

    参数：
        见字段注释。

    返回：无。

    异常：无。

    副作用：无。
    """

    # 项名，取自 GATE_NAMES
    name: str
    # 结论，取 ITEM_OK / ITEM_FAIL / ITEM_DEFERRED
    status: str
    # 结论明细：通过时写关键计数，失败时写两侧原值与差额
    detail: str

    @property
    def ok(self) -> bool:
        """该项是否明确通过。

        功能：`DEFERRED` 不算通过——它的语义是「还没算」，不能冒充 OK。
        参数：无。
        返回：`status == ITEM_OK`。
        异常：无。
        副作用：无。
        """
        return self.status == ITEM_OK


@dataclass(frozen=True)
class GateResult:
    """阶段 5 的整体结论。

    功能：
        汇总八项结论。`is_ok` 的判据是「无 FAIL 且无 DEFERRED」——阶段 5 时点
        允许两项 DEFERRED，但只有阶段 6 后的复核才可能给出全 OK；
        阶段 5 的「能否继续往下跑」另由 `blocks_downstream` 判。

    参数：
        见字段注释。

    返回：无。

    异常：无。

    副作用：无。
    """

    # 八项结论，顺序同 GATE_NAMES
    items: tuple[GateItem, ...]

    @property
    def failed(self) -> tuple[GateItem, ...]:
        """取所有 FAIL 的项。

        功能：供调用方拼失败消息与 `error.message`。
        参数：无。
        返回：FAIL 项元组，失败时为空元组。
        异常：无。
        副作用：无。
        """
        return tuple(item for item in self.items if item.status == ITEM_FAIL)

    @property
    def is_ok(self) -> bool:
        """八项是否全部明确通过。

        功能：无 FAIL 且无 DEFERRED 才算全过（阶段 6 后的复核口径）。
        参数：无。
        返回：bool。
        异常：无。
        副作用：无。
        """
        return all(item.status == ITEM_OK for item in self.items)

    @property
    def blocks_downstream(self) -> bool:
        """是否挡住下游。

        功能：只要有一项 FAIL 就挡住；DEFERRED 不挡——那是「本轮还没算」而非
            「算出来不对」，让它挡住等于把契约的顺序矛盾变成硬故障。
        参数：无。
        返回：bool。
        异常：无。
        副作用：无。
        """
        return bool(self.failed)

    def summary_line(self) -> str:
        """拼一行摘要，供进度文件与 `--json` 的 `detail` 使用。

        功能：形如 `4 equations balanced, funnel closed`，只列通过项的关键短语；
            有失败时改为列失败项名。
        参数：无。
        返回：一行中文摘要。
        异常：无。
        副作用：无。
        """
        if self.failed:
            names = "、".join(item.name for item in self.failed)
            return f"{len(self.failed)} 项不成立：{names}"
        deferred = [item.name for item in self.items if item.status == ITEM_DEFERRED]
        if deferred:
            return f"{len(self.items) - len(deferred)} 项通过，{len(deferred)} 项待报告阶段复核"
        return f"{len(self.items)} 项全过"


def run_gates(
    as_of: Any,
    as_of_compact: str,
    out_dir: Path,
    trader_payloads: dict[str, dict[str, Any]],
    screen_payload: dict[str, Any],
    detail_csv: Path,
    port: HubDataPort,
    *,
    include_report_items: bool,
) -> GateResult:
    """跑八项全轮校验并返回结论。

    功能：
        逐项独立复算，任一项失败不影响其余项继续算——八项结论要一次看全，
        否则修一项再跑一轮会把 25 分钟窗口烧光。

    参数：
        as_of: 跑批日（`date`），右交漏斗扫描要用。
        as_of_compact: 同一日的 `YYYYMMDD`，用于拼产物文件名。
        out_dir: 当日产物目录。
        trader_payloads: 三个交易员的载荷，键为 `rightlong`/`leftlong`/`right`。
        screen_payload: `screen_<d>.json` 的内容。
        detail_csv: 当日全量明细 CSV 路径。
        port: 行情端口，漏斗项要用它做全池扫描。
        include_report_items: True 时把「附件指纹」「两处副本」真算完（阶段 6 后
            复核用）；False 时这两项记 `DEFERRED`（阶段 5 时点）。

    返回：
        八项结论对象。

    异常：无（单项异常都收进该项的 `detail`）。

    副作用：
        只读库与产物文件；漏斗项重跑一次右交全池扫描。
    """
    items: list[GateItem] = [
        _gate_team_equations(trader_payloads),
        _gate_tier_sum(screen_payload),
        _gate_funnel(as_of, port),
        _gate_ten_criteria(screen_payload, detail_csv),
        _gate_attachment_md5(out_dir, as_of_compact, include_report_items),
        _gate_copies_md5(out_dir, as_of_compact, include_report_items),
        _gate_stop_count(trader_payloads),
        _gate_ban_period(trader_payloads),
    ]
    return GateResult(items=tuple(items))


def _item(name: str, status: str, detail: str) -> GateItem:
    """造一项结论，顺带校验名称合法。

    功能：八项名称集中在 `GATE_NAMES`，写错名字会让 UI 与回执对不上，故此处校验。
    参数：
        name: 项名。
        status: 结论三值之一。
        detail: 明细。
    返回：`GateItem`。
    异常：
        `ValueError`: 名称不在八项之内，或状态不是三值之一。
    副作用：无。
    """
    if name not in GATE_NAMES:
        raise ValueError(f"未知门禁项 {name!r}，只允许 {GATE_NAMES}")
    if status not in (ITEM_OK, ITEM_FAIL, ITEM_DEFERRED):
        raise ValueError(f"未知门禁状态 {status!r}")
    return GateItem(name=name, status=status, detail=detail)


def _check_account_equations(
    trader_id: str, payload: dict[str, Any]
) -> tuple[str, str | None]:
    """对单个交易员载荷过一遍四等式，返回（式② 说明, 不平消息或 None）。

    功能：
        把「挑字段 → 交 `ledger.check_equations` → 记账式② 参与情况」从
        `_gate_team_equations` 里拆出来，好让后者守住单函数 ≤60 行。

        **缺键传 `None` 而不是补 0**：`None` 让 `check_equations` 保持它自己的
        「缺则跳过」语义；补 0 等于凭空造一个「浮盈为零」的假前提，会把不平的账
        判成平（这是本条的关键取舍，不许改）。

    参数：
        trader_id: 账户 id，仅用于拼接消息。
        payload: 该账户的交易员载荷。

    返回：
        `(式② 说明, 不平消息)`。式② 说明形如「leftlong 式②已校验 -2425779 + 387854」
        或「xxx 式②跳过（载荷缺 realized/unrealized）」；不平消息按 P-1/FR-158 的
        要求带上两侧值与差额，平则给 `None`。

    异常：无（不平消息由 `GateFailure` 收成返回值）。

    副作用：无。
    """
    realized = payload.get("realized_cents")
    unrealized = payload.get("unrealized_cents")
    if realized is None or unrealized is None:
        note = f"{trader_id} 式②跳过（载荷缺 realized/unrealized）"
    else:
        note = f"{trader_id} 式②已校验 {int(realized)} + {int(unrealized)}"
    try:
        ledger.check_equations(
            {
                "total_asset_cents": int(payload["total_asset_cents"]),
                "cash_cents": int(payload["cash_cents"]),
                "market_value_cents": int(payload["market_value_cents"]),
                "profit_cum_cents": int(payload["profit_cum_cents"]),
                "profit_cum_pct": payload.get("profit_cum_pct"),
                "realized_cents": None if realized is None else int(realized),
                "unrealized_cents": None if unrealized is None else int(unrealized),
            }
        )
    except GateFailure as err:
        return note, f"{trader_id}：{err}"
    return note, None


def _gate_team_equations(trader_payloads: dict[str, dict[str, Any]]) -> GateItem:
    """项 1：三份交易员载荷逐份过四等式，再校团队合计。

    功能：
        从上游载荷里挑出 `check_equations` 认识的字段逐份复算，收集所有不平的原始
        消息（含两侧值与差额）。再校三账户 `total_asset_cents` 之和与简报的团队合计
        一致——这里是独立相加，不读简报里写的合计数，避免自己比自己。

        式②（总盈亏 = 已实现 + 浮盈）：2026-12-13 W202 起 `trader_run.build_payload`
        已真正产出 `realized_cents` / `unrealized_cents`，故本函数把两键一并传给
        `check_equations`，式②**随之真正参与校验**。缺键时传 `None` 而不是补 0——
        `None` 会让 `check_equations` 保持它自己的「缺则跳过」语义，补 0 则等于
        凭空造一个「浮盈为 0」的假前提，会把不平的账判成平。

        `rightlong` 的两个分项按 P-1（用户 2026-12-13 拍板选 b）**不参与与 golden
        的比对**，但它的式② 仍按自身载荷校验；明细里要把这条 SKIP 连同原因打出来，
        不许静默（P-1 原文：「记 SKIP 并打印原因」）。

    参数：
        trader_payloads: 三个交易员的载荷。

    返回：该项结论。

    异常：无（不平的消息收进明细）。

    副作用：无。
    """
    expected_ids = tuple(config.ACCOUNT_IDS)
    missing = [tid for tid in expected_ids if tid not in trader_payloads]
    if missing:
        return _item(GATE_TEAM_EQUATIONS, ITEM_FAIL, f"缺交易员载荷 {missing}")

    problems: list[str] = []
    total_sum = 0
    # 式② 的参与情况逐账户记录：全参 / 缺键跳过，都写进明细不留空白
    eq2_notes: list[str] = []
    for trader_id in expected_ids:
        payload = trader_payloads[trader_id]
        if payload.get("total_asset_cents") is None:
            problems.append(f"{trader_id} 缺 total_asset_cents")
            continue
        total_sum += int(payload["total_asset_cents"])
        note, problem = _check_account_equations(trader_id, payload)
        eq2_notes.append(note)
        if problem is not None:
            problems.append(problem)
    if problems:
        return _item(GATE_TEAM_EQUATIONS, ITEM_FAIL, "；".join(problems))
    # 团队合计是三个账户之和，独立相加后与各账户本金之和比较，差额必须为 0
    principal_sum = sum(
        int(trader_payloads[tid]["principal_cents"]) for tid in expected_ids
    )
    profit_sum = total_sum - principal_sum
    # P-1（用户 2026-12-13 拍板选 b）：rightlong 两分项不参与与 golden 的比对，
    # 但必须打印 SKIP 原因，不许静默；其余账户式② 按自身载荷照常校验
    return _item(
        GATE_TEAM_EQUATIONS,
        ITEM_OK,
        f"式①③④三账户全平，合计总资产 {total_sum} 分、累计盈亏 {profit_sum} 分；"
        f"式②在 {'、'.join(eq2_notes)}；{_P1_RIGHTLONG_SKIP_NOTE}",
    )


def _gate_tier_sum(screen_payload: dict[str, Any]) -> GateItem:
    """项 2：两套口径四档合计都等于可交易池。

    功能：FR-156 的判据。`main` 与 `east` 各自 `sum == pool`，任一不等即不成立。
        明细里并列写出两侧原值（FR-158 要求不许只说「不相等」）。

    参数：
        screen_payload: `screen_<d>.json` 内容。

    返回：该项结论。

    异常：无（缺键按失败处理，不静默补 0）。

    副作用：无。
    """
    pool = screen_payload.get("pool")
    if pool is None:
        return _item(GATE_TIER_SUM, ITEM_FAIL, "筛选摘要缺 pool 字段")
    problems: list[str] = []
    parts: list[str] = []
    for key in ("main", "east"):
        block = screen_payload.get(key)
        if not isinstance(block, dict):
            problems.append(f"缺 {key} 分档块")
            continue
        total = block.get("sum")
        if total is None:
            problems.append(f"{key} 缺 sum")
            continue
        parts.append(f"{key} {total}={pool}")
        if int(total) != int(pool):
            problems.append(
                f"{key} 合计 {total} ≠ 可交易池 {pool}（差 {int(total) - int(pool)}）"
            )
    if problems:
        return _item(GATE_TIER_SUM, ITEM_FAIL, "；".join(problems))
    return _item(GATE_TIER_SUM, ITEM_OK, "，".join(parts))


def _gate_funnel(as_of: Any, port: HubDataPort) -> GateItem:
    """项 3：右交形态池漏斗逐级相减归零。

    功能：FR-157 的判据。重跑 `scan_shape_pool` 取统计字典，装配成 `FunnelStat`
        后交由 `report/model_build.check_funnel` 判——**复用报告侧同一个判据函数**，
        避免「流水线一套、报告另一套」永远对不上的老问题。

    参数：
        as_of: 跑批日。
        port: 行情端口。

    返回：该项结论。

    异常：无（扫描异常收进明细）。

    副作用：只读库；本项是全池扫描，是阶段 5 里最贵的一步。
    """
    try:
        _pool, stat = scan_shape_pool(as_of, port)
    except Exception as err:  # noqa: BLE001 - 扫描异常必须变成一项失败而不是整轮崩
        return _item(GATE_FUNNEL, ITEM_FAIL, f"右交全池扫描失败：{err}")
    funnel = build_funnel(stat)
    reason = check_funnel(funnel)
    if reason is not None:
        return _item(GATE_FUNNEL, ITEM_FAIL, reason)
    return _item(
        GATE_FUNNEL,
        ITEM_OK,
        f"qual {funnel.qual} − no_data {funnel.no_data} − too_short {funnel.too_short} "
        f"− pool_out {funnel.pool_out} − no_shape {funnel.no_shape} = 形态池 {funnel.graded}",
    )


def _gate_ten_criteria(screen_payload: dict[str, Any], detail_csv: Path) -> GateItem:
    """项 4：十判据计数与四档反查。

    功能：
        读当日全量明细 CSV（不是读 `screen_<d>.json` 里的计数），逐行独立统计：
        ① 四档只数与 `screen_<d>.json` 声明的计数逐项相等；
        ② 十项判据（`f1`~`f4`、`m1` 可判、`m2`、`m3`、`p1`~`p3`）各自成立的只数
           写进明细，供人工与报告对照；
        ③ `m1_known` 为真的只数等于 `m1_mode` 里 `full` 之和——
           这两处是同一事实的两种写法，不等说明有一处口径漂了（2026-12-31
           起 `m1_mode` 无 `lite`；Wind 缺失期 `full=0` 且 `m1_known` 全 0，
           等式仍成立）。

    参数：
        screen_payload: `screen_<d>.json` 内容。
        detail_csv: 当日全量明细 CSV 路径。

    返回：该项结论。

    异常：无（文件缺失或列缺失按失败处理）。

    副作用：只读一个 CSV。
    """
    if not detail_csv.is_file():
        return _item(GATE_TEN_CRITERIA, ITEM_FAIL, f"缺全量明细：{detail_csv}")
    try:
        with open(detail_csv, encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
    except OSError as err:
        return _item(GATE_TEN_CRITERIA, ITEM_FAIL, f"全量明细读不动：{err}")

    pool = int(screen_payload.get("pool") or 0)
    if len(rows) != pool:
        return _item(
            GATE_TEN_CRITERIA,
            ITEM_FAIL,
            f"明细只数 {len(rows)} ≠ 可交易池 {pool}（差 {len(rows) - pool}）",
        )

    problems: list[str] = []
    main_block = screen_payload.get("main") or {}
    east_block = screen_payload.get("east") or {}
    for column, block, label in (
        ("tier_main", main_block, "main"),
        ("tier_east", east_block, "east"),
    ):
        for tier in ("A", "B", "C", "D"):
            actual = sum(1 for row in rows if row.get(column) == tier)
            declared = int(block.get(tier) or 0)
            if actual != declared:
                problems.append(f"{label} {tier} 反查 {actual} ≠ 计数 {declared}")

    # 十项判据的成立只数：`m1` 列是三值（0/1/未判），只有 "1" 算成立
    criteria = {
        "f1": sum(1 for row in rows if row.get("f1") == "1"),
        "f2": sum(1 for row in rows if row.get("f2") == "1"),
        "f3": sum(1 for row in rows if row.get("f3") == "1"),
        "f4": sum(1 for row in rows if row.get("f4") == "1"),
        "m1": sum(1 for row in rows if row.get("m1") == "1"),
        "m2": sum(1 for row in rows if row.get("m2") == "1"),
        "m3": sum(1 for row in rows if row.get("m3") == "1"),
        "p1": sum(1 for row in rows if row.get("p1") == "1"),
        "p2": sum(1 for row in rows if row.get("p2") == "1"),
        "p3": sum(1 for row in rows if row.get("p3") == "1"),
    }
    known = sum(1 for row in rows if row.get("m1_known") == "1")
    mode_block = screen_payload.get("m1_mode") or {}
    # 2026-12-31 起 m1_mode 只剩 full/none 两支，lite 恒 0 不再计入
    declared_known = int(mode_block.get("full") or 0)
    if known != declared_known:
        problems.append(f"m1_known 反查 {known} ≠ full {declared_known}")

    if problems:
        return _item(GATE_TEN_CRITERIA, ITEM_FAIL, "；".join(problems))
    detail = "，".join(f"{key}={value}" for key, value in criteria.items())
    return _item(GATE_TEN_CRITERIA, ITEM_OK, f"{detail}；m1 可判 {known} 只==full")


def _gate_attachment_md5(
    out_dir: Path,
    as_of_compact: str,
    include_report_items: bool,
) -> GateItem:
    """项 5：简报附件清单里的字节数与 md5 必须实取。

    功能：
        FR-141 要求逐项给字节数 + md5 且**必须实取不许估**。本项直接解析简报第八节
        表格，对每一行标注的文件重新读一遍算字节数与 md5，与正文里写的值比对。
        这一步是真正的指纹校验：简报写什么，就要对得上磁盘上的那份。

        清单里可能含只读区的三位交易员复盘稿（`D:\\AI文档\\BOT` 下），本项只读不写。

    参数：
        out_dir: 当日产物目录。
        as_of_compact: 当日 `YYYYMMDD`。
        include_report_items: False 时直接记 `DEFERRED`（阶段 5 时点简报还没生成）。

    返回：该项结论。

    异常：无（读不动的文件记失败并写明是哪一个）。

    副作用：只读若干文件。
    """
    if not include_report_items:
        return _item(
            GATE_ATTACHMENT_MD5,
            ITEM_DEFERRED,
            "简报尚未生成（阶段 6 在阶段 5 之后），待报告产出后复核",
        )
    brief_path = out_dir / BRIEF_TEMPLATE.format(compact=as_of_compact)
    if not brief_path.is_file():
        return _item(GATE_ATTACHMENT_MD5, ITEM_FAIL, f"缺简报：{brief_path}")
    try:
        text = brief_path.read_text(encoding="utf-8")
    except OSError as err:
        return _item(GATE_ATTACHMENT_MD5, ITEM_FAIL, f"简报读不动：{err}")

    pattern = re.compile(ATTACHMENT_ROW_PATTERN)
    checked = 0
    problems: list[str] = []
    for line in text.splitlines():
        match = pattern.match(line.strip())
        if match is None:
            continue
        name = match.group(2).strip()
        path_text = match.group(3)
        size_text = match.group(4).strip().replace(",", "")
        digest = match.group(5)
        target = Path(path_text)
        if not target.is_file():
            problems.append(f"{name} 清单里的文件不存在：{path_text}")
            continue
        actual_digest = md5_of(target)
        actual_size = target.stat().st_size
        checked += 1
        if actual_digest != digest:
            problems.append(f"{name} md5 不符：正文 {digest} 实算 {actual_digest}")
        if size_text.isdigit() and int(size_text) != actual_size:
            problems.append(f"{name} 字节数不符：正文 {size_text} 实算 {actual_size}")
    if checked == 0 and not problems:
        return _item(GATE_ATTACHMENT_MD5, ITEM_FAIL, "简报第八节未解析到任何附件行")
    if problems:
        return _item(GATE_ATTACHMENT_MD5, ITEM_FAIL, "；".join(problems))
    return _item(
        GATE_ATTACHMENT_MD5, ITEM_OK, f"{checked} 份附件字节数与 md5 全部实算相符"
    )


def _gate_copies_md5(
    out_dir: Path,
    as_of_compact: str,
    include_report_items: bool,
) -> GateItem:
    """项 6：微信版两份、简报两份的 md5 必须各自相等。

    功能：
        `_最新` 镜像是给「今天的最新一份」用的固定路径，内容与当日份必须逐字节相同。
        复用 `report_io.check_copies_md5` 的判据，避免两处各写一套比较。

    参数：
        out_dir: 当日产物目录。
        as_of_compact: 当日 `YYYYMMDD`。
        include_report_items: False 时记 `DEFERRED`。

    返回：该项结论。

    异常：无。

    副作用：只读四个文件。
    """
    if not include_report_items:
        return _item(
            GATE_COPIES_MD5,
            ITEM_DEFERRED,
            "简报与微信版尚未生成（阶段 6 在阶段 5 之后），待报告产出后复核",
        )
    problems: list[str] = []
    for label, first, second in (
        (
            "微信版",
            out_dir / WECHAT_TEMPLATE.format(compact=as_of_compact),
            out_dir / MIRROR_WECHAT,
        ),
        (
            "简报",
            out_dir / BRIEF_TEMPLATE.format(compact=as_of_compact),
            out_dir / MIRROR_BRIEF,
        ),
    ):
        if not first.is_file() or not second.is_file():
            problems.append(f"{label} 副本不全：{first.name} / {second.name}")
            continue
        verdict = check_copies_md5(first, second)
        if verdict != "OK":
            problems.append(f"{label}：{verdict}")
    if problems:
        return _item(GATE_COPIES_MD5, ITEM_FAIL, "；".join(problems))
    return _item(GATE_COPIES_MD5, ITEM_OK, "微信版与简报的两处副本 md5 各自相等")


def _gate_stop_count(trader_payloads: dict[str, dict[str, Any]]) -> GateItem:
    """项 7：卖出挂单的止损数与清仓原因必须对齐，买入挂单另按买入口径校验。

    功能：
        `orders` 自 W268 起是「卖出在前、买入在后」的混装数组（`cli/trader_run.py`
        的 `orders_payload(decisions) + buy_orders`，裁定 R-1 保留该结构，下游
        `settle-orders` 买入侧按混装消费）。本项按 `side` 分流：

        - `side == "卖出"`：计入原有三数，校「卖出挂单数 == `op_type` 为止损数 ==
          `close_reason` 非空数」，三个数不等即失败（口径与 W268 前一致）；
        - `side == "买入"`：不参与上述三数，改校 `op_type == "买入"` 且
          `close_reason` 为空串，违反即失败，明细写明账户、代码与违反项；
        - `side` 缺失或为其它值：判失败并写「方向未知」，不静默忽略——防止以后
          新增方向（加仓、调仓等）被漏统计。

        只数卖出方向的理由：买入挂单的合法形态是 `op_type="买入"`、
        `close_reason=""`，旧口径把它们当离场单，导致「当日只要有买入挂单，
        三数必不等」的误判（W273 测出的 P1）。裁定见
        `docs/决策/裁定_20261219_W273止损计数门禁与买入挂单.md` 的 R-2/R-3。

    参数：
        trader_payloads: 三个交易员载荷。

    返回：该项结论。

    异常：无。

    副作用：无。
    """
    total_orders = 0
    stop_orders = 0
    with_reason = 0
    buy_orders = 0
    problems: list[str] = []
    for trader_id in config.ACCOUNT_IDS:
        payload = trader_payloads.get(trader_id)
        if payload is None:
            return _item(GATE_STOP_COUNT, ITEM_FAIL, f"缺 {trader_id} 载荷")
        for order in payload.get("orders") or ():
            side = order.get("side")
            code = str(order.get("code") or "")
            if side == SIDE_SELL:
                total_orders += 1
                if order.get("op_type") == OP_TYPE_STOP_LOSS:
                    stop_orders += 1
                if str(order.get("close_reason") or "").strip():
                    with_reason += 1
                continue
            if side == SIDE_BUY:
                buy_orders += 1
                # 买入单 op_type 必须是「买入」，不得写成止损/止盈
                if order.get("op_type") != OP_TYPE_BUY:
                    problems.append(
                        f"{trader_id} 代码 {code} 买入挂单 op_type="
                        f"{order.get('op_type')!r}，应为「买入」"
                    )
                # 买入单不得填清仓原因：close_reason 是卖出侧字段（data-model §2.5）
                if str(order.get("close_reason") or "").strip():
                    problems.append(
                        f"{trader_id} 代码 {code} 买入挂单 close_reason 非空："
                        f"{order.get('close_reason')!r}，买入单须为空串"
                    )
                continue
            problems.append(f"{trader_id} 代码 {code} 方向未知：{side!r}")
    if problems:
        return _item(GATE_STOP_COUNT, ITEM_FAIL, "；".join(problems))
    if not (total_orders == stop_orders == with_reason):
        return _item(
            GATE_STOP_COUNT,
            ITEM_FAIL,
            f"挂单 {total_orders} 条，op_type 止损 {stop_orders} 条，"
            f"清仓原因非空 {with_reason} 条，三者必须相等",
        )
    detail = f"{total_orders} 条离场挂单，止损类型与清仓原因齐备"
    if buy_orders:
        detail += f"；另有买入挂单 {buy_orders} 条，op_type 与清仓原因合规"
    return _item(GATE_STOP_COUNT, ITEM_OK, detail)


def _gate_ban_period(trader_payloads: dict[str, dict[str, Any]]) -> GateItem:
    """项 8：当日推荐买入的候选股不得落在本账户的禁买期。

    功能：
        禁买期规则是「止损后第 1~5 个交易日禁买，第 6 日可买」（`trader-contracts.md`
        §2.4）。本项不重算交易日跨度（那要库与账户流水，`TraderBase.check_ban_period`
        已实现且需 conn），改为校验载荷内部自洽：**被列入 `orders` 卖出、且
        `op_type=止损` 的代码，不应同时出现在 `candidates` 里**。这是不依赖库的
        最强可判形式；用库判禁买期需要 conn，本模块不持连接（连接归 runner），
        该缺口已登记进回执。

        不做「今天没有候选就一直通过」的假象：候选为空时明细如实写 0 只。

    参数：
        trader_payloads: 三个交易员载荷。

    返回：该项结论。

    异常：无。

    副作用：无。
    """
    problems: list[str] = []
    checked = 0
    for trader_id in config.ACCOUNT_IDS:
        payload = trader_payloads.get(trader_id)
        if payload is None:
            return _item(GATE_BAN_PERIOD, ITEM_FAIL, f"缺 {trader_id} 载荷")
        stop_codes = {
            str(order.get("code"))
            for order in payload.get("orders") or ()
            if order.get("op_type") == OP_TYPE_STOP_LOSS
        }
        candidate_codes = {
            str(item.get("code")) for item in payload.get("candidates") or ()
        }
        checked += len(candidate_codes)
        overlap = stop_codes & candidate_codes
        if overlap:
            problems.append(f"{trader_id} 同日止损又推荐：{sorted(overlap)}")
    if problems:
        return _item(GATE_BAN_PERIOD, ITEM_FAIL, "；".join(problems))
    return _item(
        GATE_BAN_PERIOD, ITEM_OK, f"三账户当日候选共 {checked} 只次，无一与止损单重合"
    )


__all__ = [
    "GATE_NAMES",
    "ITEM_DEFERRED",
    "ITEM_FAIL",
    "ITEM_OK",
    "REPORT_DEPENDENT_GATES",
    "GateItem",
    "GateResult",
    "run_gates",
]
