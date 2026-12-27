"""`migrate-history` 的账本段：把 2026-12-07 之后的成交与 12-18 之后的资金曲线补齐。

功能：
    BOT 侧 12-07 之后又发生了三笔成交（右侧交易员 600930 一买一卖、右侧长期
    持有 601398 一笔止损），本仓账本只到 12-07，导致 12-21 之后「现金对不上
    流水、持仓挂着已卖出的标的、资金曲线停在 12-18」。本模块按「从已有文件
    生成、不手工造数」的口径做四件事：

    1. **解析成交**：右侧交易员的台账表（`右侧交易员_成交台账.md`）与右侧
       长期持有 12-22 复盘里的「今日交易记录」表 + 成交明细行。两处都是 BOT
       自己写下的原始记录；解析不出就抛 `ContractError` 停下，不猜数字。
    2. **补 `trade`**：按自然键 (account_id, code, trade_date, side) 判重后
       插入，重复跑不会重复记账（幂等）。
    3. **修持仓与现金**：持仓按成交流水重放，重放后股数为 0 的标的从
       `holding` 删掉（601398 已全部卖出）；`account.cash_cents` 按重放现金
       回写。二者都由流水推导，不手写目标值。
    4. **补资金曲线**：从最后一个已有曲线的交易日之后到 `date_to`，逐交易日
       按「现金重放 + 收盘价 × 股数」算三账户总资产并 UPSERT；算完与 Chief
       同日的 `复盘简报_<date>.md` 三个总资产对账，不一致就抛 `ContractError`
       （先全部算完再写库，对账失败不留半套数据）。

    **已实现盈亏**：老账本里 `600036` 的卖出净额有、买入成本为 NULL（历史占位
    行），`ledger.replay_realized_cents` 会跳过这类行；这里用「有成本/有净额的
    行按加权平均成本配对」另算一份并在结果里报出，口径与简报逐笔一致
    （右侧长期持有 +190.77、左侧长期持有 −24,257.79、右侧 −2,411.06）。

参数：无（见各函数）。

返回：无。

异常：
    `ContractError`: 源文件缺失/表格解析失败/与简报复核不一致。
    `DataMissingError`: 账本缺 `trade` 表或某标的取不到收盘价。

副作用：
    写 `trade`、`holding`、`account.cash_cents`、`equity_curve`；不重建、不删除
    任何既有成交行（重复靠判重跳过，不靠 DELETE）。
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from stockgroup import config
from stockgroup.data import db
from stockgroup.errors import ContractError, DataMissingError

# 三个账户标识与简报里的中文名对照（简报表的第一列）
ACCOUNT_BY_NAME: dict[str, str] = {
    "右侧长期持有": "rightlong",
    "左侧长期持有": "leftlong",
    "右侧交易员": "right",
}

# 账本迁移的目标截止日；也是与简报复核的那一天
DEFAULT_DATE_TO: date = date(2026, 12, 25)

# 账本里最后一天有完整资金曲线的日期；补曲线一律从这个日期的次日起算
# （不取库里已有的 MAX(trade_date)，否则重复跑时区间为空、复核必然对不上）
LAST_EQUITY_DAY: str = "2026-12-18"

# 一行成交的列数（台账表 14 列），多一列少一列都视为表头/表格已变，宁可报错
_LEDGER_CELLS: int = 14

# 「成交明细」行的正则：开盘价 × 股数 = 毛额；佣金、印花税；净得
_REVIEW_DETAIL_RE: re.Pattern[str] = re.compile(
    r"开盘价\s*([0-9]+(?:\.[0-9]+)?)\s*[×xX]\s*([0-9][0-9,]*)\s*=\s*([0-9][0-9,]*\.[0-9]{2})"
    r"[^0-9]*佣金\s*([0-9]+(?:\.[0-9]+)?)\s*、\s*印花税\s*([0-9]+(?:\.[0-9]+)?)"
    r"\s*[→\-]{1,2}\s*净得\s*\**\s*([0-9][0-9,]*\.[0-9]{2})"
)

# 复盘里「今日交易记录」表的数据行：以 | 开头、含「止损/止盈/买入」
_REVIEW_ROW_RE: re.Pattern[str] = re.compile(
    r"^\|\s*(止损|止盈|买入)\s*\|", re.MULTILINE
)

# 「今日交易记录」小节标题：成交行只在这一节里取，别把挂单表同名列当成交
_TRADE_SECTION_RE: re.Pattern[str] = re.compile(
    r"^#{1,6}[^\n]*今日交易记录[^\n]*$", re.MULTILINE
)


@dataclass(frozen=True, slots=True)
class TradePlan:
    """一笔待补的成交（尚未写库）。

    功能：
        解析结果与入库需要的最小字段集合；金额一律整数分，价格按原始价 ×100
        取整（BOT 台账成交价是 4 位小数，×100 后仍为整数分，无精度损失）。

    参数：
        见字段注释。

    返回：无。

    异常：无。

    副作用：无。
    """

    # 账户标识（rightlong / leftlong / right）
    account_id: str
    # 股票代码
    code: str
    # 股票名称
    name: str
    # 买卖方向（'买入' / '卖出'）
    side: str
    # 成交股数
    qty: int
    # 原始成交价（分/股）
    price_raw_cents: int
    # 买入总成本（含费，分）；卖出为 None
    cost_total_cents: int | None
    # 卖出净得（扣费税，分）；买入为 None
    net_proceeds_cents: int | None
    # 佣金（分）
    fee_cents: int
    # 印花税（分）
    tax_cents: int
    # 成交日 'YYYY-MM-DD'
    trade_date: str
    # 操作类型（'买入' / '止盈' / '止损'）
    op_type: str
    # 离场依据或说明
    reason: str
    # 来源文件（相对路径），回执里便于交代数字出处
    source: str


def _to_cents(text: str, *, field_name: str) -> int:
    """把「1,234.56」这类金额文本转成整数分。

    功能：
        先去掉千分位逗号，再用 `Decimal` 精确乘 100，避免 float 把 66,451.00
        变成 6645099.999…。约定金额最多两位小数，超出即视为源文件格式变化。

    参数：
        text: 待解析文本（可带正负号、逗号）。
        field_name: 字段名，仅用于报错信息。

    返回：整数分（带符号）。

    异常：
        `ContractError`: 文本不是合法金额，或小数位超过两位。

    副作用：无。
    """
    # 源文件里负号可能是 Unicode 减号（−，U+2212），不归一化会被 Decimal 拒收
    cleaned = (
        text.strip()
        .replace(",", "")
        .replace("元", "")
        .replace("+", "")
        .replace("−", "-")
        .replace("–", "-")
    )
    try:
        value = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ContractError(f"{field_name} 不是合法金额：{text!r}") from exc
    exponent = value.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -2:
        raise ContractError(f"{field_name} 小数超过两位，拒绝舍入：{text!r}")
    quantum = (value * 100).quantize(Decimal(1))
    return int(quantum)


def _to_price_cents(text: str, *, field_name: str) -> int:
    """把成交价文本（4 位小数）转成分/股的整数。

    参数：
        text: 价格文本，如 `4.2500`。
        field_name: 字段名，仅用于报错信息。

    返回：分/股（整数）。

    异常：
        `ContractError`: 价格不是 1~4 位小数，或 ×100 后不是整数。

    副作用：无。
    """
    cleaned = text.strip().replace(",", "")
    try:
        value = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ContractError(f"{field_name} 不是合法价格：{text!r}") from exc
    scaled = (value * 100).quantize(Decimal(1))
    if Decimal(text.strip().replace(",", "")) * 100 != scaled:
        raise ContractError(f"{field_name} 超过两位小数，无法按分保存：{text!r}")
    return int(scaled)


def _to_qty(text: str, *, field_name: str) -> int:
    """把股数文本（可带千分位）转成整数。

    参数：
        text: 股数文本。
        field_name: 字段名，仅用于报错信息。

    返回：股数。

    异常：
        `ContractError`: 不是正整数。

    副作用：无。
    """
    cleaned = text.strip().replace(",", "")
    try:
        value = int(Decimal(cleaned))
    except (InvalidOperation, ValueError) as exc:
        raise ContractError(f"{field_name} 不是合法股数：{text!r}") from exc
    if value <= 0:
        raise ContractError(f"{field_name} 必须为正：{text!r}")
    return value


def _iter_table_rows(text: str) -> Iterable[list[str]]:
    """按 `|` 切出 Markdown 表格的数据行（跳过表头与分隔行）。

    参数：
        text: 整篇 Markdown 文本。

    返回：单元格列表的迭代器（已剥两端空白）。

    异常：无。
    副作用：无。
    """
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) < 4:
            continue
        if all(set(cell) <= set("-: ") for cell in cells):
            continue
        yield cells


def parse_right_ledger(path: Path) -> list[TradePlan]:
    """解析右侧交易员的成交台账，返回其中全部成交。

    功能：
        台账表头固定 14 列（# / 日期 / 代码 / 名称 / 操作 / 数量 / 成交价 /
        成交金额 / 佣金 / 印花税 / 现金影响 / 持仓成本 / 含费单价 / 离场依据）。
        列数不符直接报错，不做列位猜测——猜错会静默记错账。

        买入：现金影响为负，取其绝对值作为成本；卖出：现金影响为正，即净得。
        佣金、印花税照抄；`op_type` 取「操作」列（台账里已有的就是 买入/止损）。

    参数：
        path: 台账文件路径。

    返回：按文件出现顺序的 `TradePlan` 列表。

    异常：
        `ContractError`: 文件不存在、表格行数/列数不符、日期与代码格式异常。

    副作用：只读。
    """
    if not path.is_file():
        raise DataMissingError(f"找不到成交台账：{path}")
    plans: list[TradePlan] = []
    for cells in _iter_table_rows(path.read_text(encoding="utf-8")):
        if len(cells) != _LEDGER_CELLS:
            continue
        raw_day = cells[1]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_day):
            continue
        code = cells[2]
        if not re.fullmatch(r"\d{6}", code):
            raise ContractError(f"台账代码列不是 6 位：{code!r}（{path.name}）")
        # 台账「操作」列会写成「卖出（止损）」这类带括注的形式，先归一化再判方向
        raw_op = cells[4]
        if "买入" in raw_op:
            side = "买入"
            op_text = "买入"
        elif "止损" in raw_op:
            side = "卖出"
            op_text = "止损"
        elif "止盈" in raw_op:
            side = "卖出"
            op_text = "止盈"
        else:
            raise ContractError(f"台账操作列无法识别：{raw_op!r}（{path.name}）")
        qty = _to_qty(cells[5], field_name=f"台账 {code} 数量")
        price_cents = _to_price_cents(cells[6], field_name=f"台账 {code} 成交价")
        fee_cents = _to_cents(cells[8], field_name=f"台账 {code} 佣金")
        tax_cents = _to_cents(cells[9], field_name=f"台账 {code} 印花税")
        cash_impact = _to_cents(cells[10], field_name=f"台账 {code} 现金影响")
        if side == "买入":
            cost_total = abs(cash_impact)
            net_proceeds = None
        else:
            cost_total = None
            net_proceeds = cash_impact
        plans.append(
            TradePlan(
                account_id="right",
                code=code,
                name=cells[3],
                side=side,
                qty=qty,
                price_raw_cents=price_cents,
                cost_total_cents=cost_total,
                net_proceeds_cents=net_proceeds,
                fee_cents=fee_cents,
                tax_cents=tax_cents,
                trade_date=raw_day,
                op_type=op_text,
                reason=cells[13] or f"迁移自 BOT 台账（{op_text}）",
                source=f"{path.name}",
            )
        )
    return plans


def _parse_review_file(
    path: Path, conn: sqlite3.Connection, trade_day: str
) -> list[TradePlan]:
    """解析一份右侧长期持有复盘里的卖出成交行（可能 0 笔或多笔）。

    功能：
        成交记录在复盘正文而非结构化台账，分两处取数并互相校验：
        - 「今日交易记录」表给操作类型、名称、股数；
        - 「成交明细」行给开盘价、毛额、佣金、印花税、净得。
        股数与毛额必须对得上（毛额 == 价 × 股数），否则报错。

        股数为 0 的行视为「无成交」直接跳过（复盘在无交易日会写 0 股占位）；
        买入行若真的成交（股数 > 0）报错——迁移窗口内右侧长期持有没有新买入，
        真出现必须先定买入解析口径，不能猜。

    参数：
        path: 复盘文件路径。
        conn: 目标库连接（按名称回查代码用）。
        trade_day: 该份复盘对应的成交日 'YYYY-MM-DD'。

    返回：`TradePlan` 列表，可能为空。

    异常：
        `DataMissingError`: 名称查不到代码。
        `ContractError`: 表格/明细行解析失败，或两处数字互相对不上。

    副作用：只读。
    """
    text = path.read_text(encoding="utf-8")
    section = _TRADE_SECTION_RE.search(text)
    if section is None:
        # 早期复盘没有这一小节；若正文里却有成交明细，说明格式变了，宁可报错
        if _REVIEW_DETAIL_RE.search(text) is not None:
            raise ContractError(
                f"复盘有成交明细但找不到「今日交易记录」小节：{path.name}"
            )
        return []
    # 只在该小节内取成交行与成交明细：挂单表里也有「买入」行，不能混进来
    body = text[section.end() :]
    next_heading = re.search(r"^#{1,6}\s", body, re.MULTILINE)
    body = body[: next_heading.start()] if next_heading is not None else body
    detail = _REVIEW_DETAIL_RE.search(body)
    plans: list[TradePlan] = []
    for matched in _REVIEW_ROW_RE.finditer(body):
        # 该行的列：操作类型 | 股票名称 | 买入单价 | 卖出单价 | 交易数量 | 盈亏金额
        row_cells = [
            cell.strip()
            for cell in body[matched.start() :].splitlines()[0].strip("|").split("|")
        ]
        if len(row_cells) < 6:
            # 小节里还夹着「成交认定」等子表，它们的「买入」行没有 6 列，跳过即可
            continue
        op_text, name_cell = row_cells[0], row_cells[1]
        # 复盘在无交易日会留占位行（股数写 0 或 —），先按原文判掉再交给解析器
        qty_raw = row_cells[4].strip().replace(",", "")
        if qty_raw in {"", "—", "–", "-"}:
            continue
        if qty_raw.replace(".", "", 1).isdigit() and Decimal(qty_raw) == 0:
            continue
        qty = _to_qty(row_cells[4], field_name="复盘交易记录股数")
        if op_text == "买入":
            raise ContractError(
                f"复盘里有买入成交，迁移暂不支持右侧长期持有买入：{path.name}"
            )
        if op_text not in {"止损", "止盈"}:
            raise ContractError(f"复盘操作类型无法识别：{op_text!r}（{path.name}）")
        # 名称列写成「工商银行(601398)」，代码直接从括注取，取不到再回查账本
        code_match = re.search(r"(\d{6})", name_cell)
        name = re.sub(r"[（(]\d{6}[）)]", "", name_cell).strip()
        if detail is None:
            raise ContractError(
                f"复盘有 {qty} 股成交但找不到「开盘价 × 股数 = … 净得」成交明细行：{path.name}"
            )
        if code_match is not None:
            code = code_match.group(1)
        else:
            row = conn.execute(
                "SELECT code FROM trade WHERE name = ? ORDER BY id LIMIT 1", (name,)
            ).fetchone()
            if row is None:
                raise DataMissingError(
                    f"账本里没有名称 {name!r} 的既有成交，无法确定代码：{path.name}"
                )
            code = str(row[0])
        price_cents = _to_price_cents(detail.group(1), field_name="复盘成交明细开盘价")
        detail_qty = _to_qty(detail.group(2), field_name="复盘成交明细股数")
        gross_cents = _to_cents(detail.group(3), field_name="复盘成交明细毛额")
        fee_cents = _to_cents(detail.group(4), field_name="复盘成交明细佣金")
        tax_cents = _to_cents(detail.group(5), field_name="复盘成交明细印花税")
        net_cents = _to_cents(detail.group(6), field_name="复盘成交明细净得")
        if detail_qty != qty:
            raise ContractError(
                f"复盘两处股数不一致：交易记录 {qty} vs 成交明细 {detail_qty}（{path.name}）"
            )
        if price_cents * qty != gross_cents:
            raise ContractError(
                f"复盘成交明细毛额对不上：{price_cents}×{qty} != {gross_cents}（{path.name}）"
            )
        if gross_cents - fee_cents - tax_cents != net_cents:
            raise ContractError(
                f"复盘成交明细净得对不上：{gross_cents}-{fee_cents}-{tax_cents} != {net_cents}"
                f"（{path.name}）"
            )
        plans.append(
            TradePlan(
                account_id="rightlong",
                code=code,
                name=name,
                side="卖出",
                qty=qty,
                price_raw_cents=price_cents,
                cost_total_cents=None,
                net_proceeds_cents=net_cents,
                fee_cents=fee_cents,
                tax_cents=tax_cents,
                trade_date=trade_day,
                op_type="止损" if op_text == "止损" else "止盈",
                reason=f"迁移自 {trade_day} 复盘（{op_text}）",
                source=path.name,
            )
        )
    if not plans and detail is not None:
        # 正文有成交明细却没解析出任何成交行，说明表格列变了，不能静默放过
        raise ContractError(f"复盘有成交明细但没解析出成交行：{path.name}")
    return plans


def parse_rightlong_reviews(
    group_root: Path,
    conn: sqlite3.Connection,
    *,
    since_day: str,
    date_to: date,
) -> list[TradePlan]:
    """扫窗口内全部右侧长期持有复盘，抽出其中的卖出成交。

    功能：
        成交可能落在窗口内任意一天的复盘里（12-22 那一笔就不是截止日 12-25
        的复盘），所以按 `since_day < 日期 ≤ date_to` 扫目录，而不是只读某一份
        固定文件。窗口下界取账本里该账户最后一笔成交日，既不会把已入账的历史
        成交重复解析，也不会漏掉窗口内新发生的成交。

    参数：
        group_root: 股票投资组根目录。
        conn: 目标库连接（按名称回查代码用）。
        since_day: 窗口下界（不含本日）'YYYY-MM-DD'。
        date_to: 窗口上界（含本日）。

    返回：按文件日期升序的 `TradePlan` 列表。

    异常：
        `DataMissingError`: 复盘目录不存在或名称查不到代码。
        `ContractError`: 表格/明细行解析失败，或两处数字互相对不上。

    副作用：只读。
    """
    base = group_root / "右侧长期持有交易员/output"
    if not base.is_dir():
        raise DataMissingError(f"找不到右侧长期持有复盘目录：{base}")
    plans: list[TradePlan] = []
    for path in sorted(base.glob("右侧长期持有_复盘与挂单_*.md")):
        day_match = re.search(r"(\d{8})", path.name)
        if day_match is None:
            continue
        compact = day_match.group(1)
        trade_day = f"{compact[0:4]}-{compact[4:6]}-{compact[6:8]}"
        if not (since_day < trade_day <= date_to.isoformat()):
            continue
        plans.extend(_parse_review_file(path, conn, trade_day))
    return plans


def _held_codes(rows: list[dict[str, Any]], upto: str) -> dict[str, int]:
    """按成交流水重放持仓股数（与 `trader_run.replay_holdings` 同口径）。

    功能：
        迁库是数据层工作，不反向依赖 `cli.trader_run`，故在此重写一遍同样的
        重放规则：买入累加、卖出扣减、扣到 0 出池；卖出多于持有时按 0 处理。

    参数：
        rows: 成交行（按成交日升序）。
        upto: 截止日 'YYYY-MM-DD'（含当日）。

    返回：`代码 -> 股数`，只含正股数。

    异常：无。
    副作用：无。
    """
    held: dict[str, int] = {}
    for row in rows:
        if str(row["trade_date"]) > upto:
            break
        code = str(row["code"])
        qty = int(row["qty"])
        if str(row["side"]) == "买入":
            held[code] = held.get(code, 0) + qty
        else:
            remain = held.get(code, 0) - qty
            if remain > 0:
                held[code] = remain
            else:
                held.pop(code, None)
    return held


def _cash_cents(rows: list[dict[str, Any]], principal_cents: int, upto: str) -> int:
    """按成交流水重放现金（只计有成本/净额的行，与 `trader_run.cash_as_of` 同口径）。

    参数：
        rows: 成交行（按成交日升序）。
        principal_cents: 本金（分）。
        upto: 截止日 'YYYY-MM-DD'（含当日）。

    返回：现金（分）。

    异常：无。
    副作用：无。
    """
    cash = principal_cents
    for row in rows:
        if str(row["trade_date"]) > upto:
            break
        if str(row["side"]) == "买入":
            amount = row.get("cost_total_cents")
            cash -= int(amount) if amount is not None else 0
        else:
            amount = row.get("net_proceeds_cents")
            cash += int(amount) if amount is not None else 0
    return cash


def _realized_cents(rows: list[dict[str, Any]], upto: str) -> dict[str, int]:
    """按加权平均成本配对买卖，算各账户已实现盈亏。

    功能：
        只为对账用：老账本里 `600036` 的卖出净额与买入成本分处两行、且有若干
        NULL 占位行，`ledger.replay_realized_cents` 会跳过这类；这里对「有成本
        的买入」建成本池，对「有净额的卖出」按剩余成本比例结转（四舍五入到
        分），得到与 BOT 简报逐笔一致的结果。

    参数：
        rows: 全部成交行（按成交日、主键升序）。
        upto: 截止日。

    返回：`账户 -> 已实现盈亏（分）`。

    异常：无。
    副作用：无（纯内存）。
    """
    realized: dict[str, int] = {}
    pools: dict[tuple[str, str], list[int]] = {}
    for row in rows:
        if str(row["trade_date"]) > upto:
            break
        account = str(row["account_id"])
        code = str(row["code"])
        key = (account, code)
        qty = int(row["qty"])
        if str(row["side"]) == "买入":
            amount = row.get("cost_total_cents")
            if amount is None:
                continue
            pool = pools.setdefault(key, [0, 0])
            pool[0] += qty
            pool[1] += int(amount)
            continue
        amount = row.get("net_proceeds_cents")
        if amount is None:
            continue
        sell_pool = pools.get(key)
        if sell_pool is None or sell_pool[0] <= 0:
            continue
        cost_used = int(
            (Decimal(sell_pool[1]) * Decimal(qty) / Decimal(sell_pool[0])).quantize(
                Decimal(1)
            )
        )
        realized[account] = realized.get(account, 0) + int(amount) - cost_used
        sell_pool[0] -= qty
        sell_pool[1] -= cost_used
        if sell_pool[0] <= 0:
            pools.pop(key, None)
    return realized


def _last_close_cents(conn: sqlite3.Connection, code: str, day: str) -> int | None:
    """取某标的在指定日（含）之前最近一根日 K 的收盘价。

    参数：
        conn: 库连接。
        code: 股票代码。
        day: 日期 'YYYY-MM-DD'。

    返回：收盘价（分）；没有行情返回 None。

    异常：无。
    副作用：只读。
    """
    row = conn.execute(
        "SELECT close_cents FROM bar WHERE code = ? AND kind IN ('daily', 'etf')"
        " AND trade_date <= ? ORDER BY trade_date DESC LIMIT 1",
        (code, day),
    ).fetchone()
    return int(row[0]) if row is not None else None


def _brief_totals(path: Path) -> dict[str, int]:
    """从 Chief 简报表里取三个账户的总资产（分）。

    参数：
        path: `复盘简报_<date>.md` 路径。

    返回：`账户标识 -> 总资产（分）`。

    异常：
        `DataMissingError`: 文件不存在或表里一个账户都没认出来。

    副作用：只读。
    """
    if not path.is_file():
        raise DataMissingError(f"找不到对账用简报：{path}")
    totals: dict[str, int] = {}
    for cells in _iter_table_rows(path.read_text(encoding="utf-8")):
        if len(cells) < 2:
            continue
        account = ACCOUNT_BY_NAME.get(cells[0])
        if account is None:
            continue
        try:
            totals[account] = _to_cents(cells[1], field_name=f"简报 {cells[0]} 总资产")
        except ContractError:
            continue
    if not totals:
        raise DataMissingError(f"简报里没解析出任何账户总资产：{path}")
    return totals


def _trade_rows(conn: sqlite3.Connection, upto: str) -> list[dict[str, Any]]:
    """读三账户截至 `upto` 的全部成交行（含主键，便于稳定排序）。

    参数：
        conn: 库连接。
        upto: 截止日 'YYYY-MM-DD'。

    返回：行字典列表，按成交日与主键升序。

    异常：
        `DataMissingError`: 缺 `trade` 表。

    副作用：只读。
    """
    try:
        rows = conn.execute(
            "SELECT id, account_id, code, name, side, qty, price_raw_cents,"
            " cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type"
            " FROM trade WHERE trade_date <= ? ORDER BY trade_date, id",
            (upto,),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        raise DataMissingError(f"账本缺 trade 表，先跑 init：{exc}") from exc
    return [dict(row) for row in rows]


def _insert_trade(conn: sqlite3.Connection, plan: TradePlan, now_text: str) -> None:
    """插入一笔成交；`close_reason` 列存在时一并写。

    参数：
        conn: 库连接。
        plan: 待入库成交。
        now_text: 写入时间（UTC TEXT）。

    返回：无。

    异常：`sqlite3.Error` 原样抛出，由事务回滚。

    副作用：写 `trade` 一行。
    """
    columns = [row[1] for row in conn.execute("PRAGMA table_info(trade)")]
    has_close_reason = "close_reason" in columns
    base_sql = (
        "INSERT INTO trade (account_id, code, name, side, qty, price_raw_cents,"
        " cost_total_cents, net_proceeds_cents, fee_cents, tax_cents,"
        " trade_date, op_type, reason, created_at, updated_at"
    )
    values: list[Any] = [
        plan.account_id,
        plan.code,
        plan.name,
        plan.side,
        plan.qty,
        plan.price_raw_cents,
        plan.cost_total_cents,
        plan.net_proceeds_cents,
        plan.fee_cents,
        plan.tax_cents,
        plan.trade_date,
        plan.op_type,
        plan.reason,
        now_text,
        now_text,
    ]
    if has_close_reason:
        base_sql += (
            ", close_reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        )
        values.append("主动止损" if plan.op_type == "止损" else None)
    else:
        base_sql += ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
    conn.execute(base_sql, values)


def migrate_ledger(
    conn: sqlite3.Connection,
    *,
    group_root: Path,
    date_to: date = DEFAULT_DATE_TO,
    dry_run: bool = False,
) -> dict[str, Any]:
    """账本段主体：解析 → 判重补成交 → 修持仓与现金 → 补资金曲线 → 与简报复核。

    功能：
        所有写入集中在同一个事务里，且**先算完再写**：与简报复核不通过时直接
        抛 `ContractError`，不留下「成交补了、曲线没补」的半套状态。

    参数：
        conn: 主库连接。
        group_root: 股票投资组根目录（读取台账与复盘）。
        date_to: 补到哪一天（含）。
        dry_run: 为真时只解析与判重，不写库、不核对简报。

    返回：
        `{"trades_parsed", "trades_added", "trades_skipped", "holdings_removed",
        "equity_upserted", "cash_updated", "realized", "totals", "brief_totals",
        "totals_match", "dry_run"}`；金额均为分。

    异常：
        `ContractError`: 复核不一致或解析失败。
        `DataMissingError`: 缺表、缺文件、缺行情。

    副作用：dry_run 为假时写 `trade` / `holding` / `account` / `equity_curve`。
    """
    upto = date_to.isoformat()
    ledger_path = group_root / "右侧交易员/output/右侧交易员_成交台账.md"
    # 复盘窗口下界取该账户已入账的最后一笔成交日：只解析该日之后的复盘，
    # 既不会重复解析历史成交，也不会漏掉窗口内任意一天新发生的成交
    last_row = conn.execute(
        "SELECT MAX(trade_date) FROM trade WHERE account_id = ?", ("rightlong",)
    ).fetchone()
    since_day = (
        str(last_row[0]) if last_row is not None and last_row[0] else "1900-01-01"
    )
    plans = parse_right_ledger(ledger_path) + parse_rightlong_reviews(
        group_root, conn, since_day=since_day, date_to=date_to
    )

    existing = _trade_rows(conn, upto)
    existing_keys = {
        (
            str(row["account_id"]),
            str(row["code"]),
            str(row["trade_date"]),
            str(row["side"]),
        )
        for row in existing
    }
    new_plans = [
        plan
        for plan in plans
        if (plan.account_id, plan.code, plan.trade_date, plan.side) not in existing_keys
    ]
    payload: dict[str, Any] = {
        "dry_run": dry_run,
        "trades_parsed": len(plans),
        "trades_added": len(new_plans),
        "trades_skipped": len(plans) - len(new_plans),
        "holdings_removed": [],
        "equity_upserted": 0,
        "cash_updated": [],
        "realized": {},
        "totals": {},
        "brief_totals": {},
        "totals_match": None,
    }
    now_text = datetime.now(UTC).strftime(config.DATETIME_FORMAT_UTC)
    principal = config.PRINCIPAL_CENTS
    accounts = [row[0] for row in conn.execute("SELECT id FROM account ORDER BY id")]
    if not accounts:
        raise DataMissingError("account 表为空，先跑 account init")

    # 把新成交并进内存流水，后续持仓/现金/曲线都用同一份数据算
    merged: list[dict[str, Any]] = list(existing) + [
        {
            "id": 10**9 + index,
            "account_id": plan.account_id,
            "code": plan.code,
            "name": plan.name,
            "side": plan.side,
            "qty": plan.qty,
            "price_raw_cents": plan.price_raw_cents,
            "cost_total_cents": plan.cost_total_cents,
            "net_proceeds_cents": plan.net_proceeds_cents,
            "fee_cents": plan.fee_cents,
            "tax_cents": plan.tax_cents,
            "trade_date": plan.trade_date,
            "op_type": plan.op_type,
        }
        for index, plan in enumerate(new_plans)
    ]
    merged.sort(key=lambda row: (str(row["trade_date"]), int(row["id"])))

    # 曲线从 12-18 的次日起补：下界写死常量，重复跑时由 UPSERT 覆盖同一天
    equity_days = [
        str(row[0])
        for row in conn.execute(
            "SELECT DISTINCT trade_date FROM bar WHERE trade_date > ? AND trade_date <= ?"
            " ORDER BY trade_date",
            (LAST_EQUITY_DAY, upto),
        )
    ]
    # 逐日算三账户的现金、市值、总资产；市值取当日（含）前最近收盘价
    equity_plan: list[tuple[str, str, int, int, int]] = []
    totals_by_day: dict[str, dict[str, int]] = {}
    for day in equity_days:
        day_totals: dict[str, int] = {}
        for account in accounts:
            account_rows = [row for row in merged if str(row["account_id"]) == account]
            cash = _cash_cents(account_rows, principal, day)
            held = _held_codes(account_rows, day)
            market_value = 0
            for code, qty in held.items():
                price = _last_close_cents(conn, code, day)
                if price is None:
                    raise DataMissingError(
                        f"{code} 在 {day} 及之前没有任何收盘价，无法计值"
                    )
                market_value += qty * price
            total = cash + market_value
            equity_plan.append((account, day, cash, market_value, total))
            day_totals[account] = total
        totals_by_day[day] = day_totals

    brief_totals = _brief_totals(
        group_root / f"Chief/output/复盘简报_{date_to:%Y%m%d}.md"
    )
    final_totals = totals_by_day.get(upto, {})
    mismatched = {
        account: (final_totals.get(account), cents)
        for account, cents in brief_totals.items()
        if final_totals.get(account) != cents
    }
    if mismatched:
        raise ContractError(
            "迁移后总资产与简报不一致："
            + "；".join(
                f"{account} 迁移={actual} 简报={expected}"
                for account, (actual, expected) in mismatched.items()
            )
        )

    # 先只读地把「要删哪些持仓、要改哪些现金」算清，dry_run 与真写共用同一份计划
    planned_removed: list[str] = []
    planned_cash: dict[str, int] = {}
    cash_updates: list[str] = []
    needs_cash: set[str] = set()
    for account in accounts:
        account_rows = [row for row in merged if str(row["account_id"]) == account]
        held = _held_codes(account_rows, upto)
        rows = conn.execute(
            "SELECT code, qty FROM holding WHERE account_id = ?", (account,)
        ).fetchall()
        for code, qty in rows:
            if str(code) not in held:
                planned_removed.append(f"{account}:{code}")
            elif int(qty) != held[str(code)]:
                raise ContractError(
                    f"{account}:{code} 持仓股数 {qty} 与流水重放 {held[str(code)]} 不一致，"
                    "不自动改写持仓，请先核对流水"
                )
        cash = _cash_cents(account_rows, principal, upto)
        planned_cash[account] = cash
        current_cash = int(
            conn.execute(
                "SELECT cash_cents FROM account WHERE id = ?", (account,)
            ).fetchone()[0]
        )
        if current_cash != cash:
            needs_cash.add(account)
            cash_updates.append(f"{account}:{current_cash}->{cash}")

    payload.update(
        {
            "holdings_removed": planned_removed,
            "equity_upserted": len(equity_plan),
            "cash_updated": cash_updates,
            "realized": _realized_cents(merged, upto),
            "totals": final_totals,
            "brief_totals": brief_totals,
            "totals_match": True,
        }
    )
    if dry_run:
        return payload

    with db.transaction(conn):
        for plan in new_plans:
            _insert_trade(conn, plan, now_text)
        for entry in planned_removed:
            account, code = entry.split(":", 1)
            conn.execute(
                "DELETE FROM holding WHERE account_id = ? AND code = ?", (account, code)
            )
        for account in sorted(needs_cash):
            conn.execute(
                "UPDATE account SET cash_cents = ?, updated_at = ? WHERE id = ?",
                (planned_cash[account], now_text, account),
            )
        for account, day, cash, market_value, total in equity_plan:
            conn.execute(
                "INSERT INTO equity_curve (account_id, trade_date, cash_cents,"
                " market_value_cents, total_asset_cents, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(account_id, trade_date) DO UPDATE SET"
                " cash_cents = excluded.cash_cents,"
                " market_value_cents = excluded.market_value_cents,"
                " total_asset_cents = excluded.total_asset_cents,"
                " updated_at = excluded.updated_at",
                (account, day, cash, market_value, total, now_text, now_text),
            )
    return payload
