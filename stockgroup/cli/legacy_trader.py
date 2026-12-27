"""`trader=legacy` 正向适配器：旧 Bot 三份 md → 程序 trader payload。

功能：
    按 N-1 定稿解析旧 Bot 的 `右侧长期持有 / 左侧长期持有 / 右侧交易员` 三份复盘
    md，输出与程序 `build_payload` 同形的 18 键载荷并追加 `legacy_artifact: true`。
    本模块只做文本解析与校验，不实例化任何策略类、不调用 `scan_candidates`。

参数：无（由 `build_legacy_payload(account, as_of_text, path)` 调用）。
返回：`build_legacy_payload` 返回可 JSON 序列化的字典。
异常：
    `GateFailure`: 标题日期不符、章节/表头缺失、标量未命中、金额非整数分、
        真实成交行、样本未覆盖的格式、一致性校验不过（退 2）。
副作用：只读 md 文件，不写任何文件。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, NoReturn

from stockgroup.account.models import Account
from stockgroup.errors import GateFailure

# 价格/金额换算：1 元 = 100 分；价格允许四舍五入到整数分，金额必须恰为整数分
_CENT_STEP: Decimal = Decimal(1)
# 三份 md 的交易日标题必须含该格式日期
_DATE_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}")
# 数字字面量：允许正负号、整数或小数
_NUMBER_PATTERN = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
# 收盘价/金额正则里用的数值片段
_NUM = r"[+-]?[\d,]+\.\d{2}"
# 标量提取正则（N-1 定稿 §3.3 R-1~R-10）
_R_CASH = rf"可用资金\s*({_NUM})\s*元"
_R_CASH_RIGHT = rf"现金\s*({_NUM})"
_R_MV = r"持仓金额\s*([\d,]+\.\d{2})"
_R_MV_RIGHT = r"持仓市值\s*([\d,]+\.\d{2})"
_R_TOTAL = r"总资产\s*([\d,]+\.\d{2})"
_R_PROFIT_CUM = r"总盈亏\s*([+-]?[\d,]+\.\d{2})\s*元?\s*（\s*([+-]?[\d.]+)%"
_R_DAY = r"当日盈亏\s*([+-]?[\d,]+\.\d{2})\s*元"
_R_DAY_PCT = r"当日盈亏[^（\n]*（\s*([+-]?[\d.]+)%"
_R_REALIZED = r"(?:累计)?已实现\s*([+-]?[\d,]+\.\d{2})"
_R_UNREALIZED = r"(?:持仓浮盈|浮盈亏)\s*([+-]?[\d,]+\.\d{2})"
# 标题中完整日期与 MM-DD 日期
_FULL_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_MM_DD = re.compile(r"(?<!\d)(\d{1,2})-(\d{1,2})(?!\d)")
# markdown 表格分隔行：仅含 | : - 与空白且至少一个 -
_SEPARATOR_CHARS = frozenset("|-: ")


@dataclass(slots=True)
class _Table:
    """一张 markdown 表格：表头、数据行与数据行在原文件中的行号。"""

    # 表头列名（已去 `**`、`−` 归一）
    header: list[str]
    # 数据行（每行与表头等长）
    rows: list[list[str]]
    # 每行数据在原文件中的 1-based 行号（报错定位用）
    line_numbers: list[int]


def _fail(message: str) -> NoReturn:
    """抛出带 `trader=legacy` 前缀的门禁失败。"""
    raise GateFailure(f"trader=legacy：{message}")


def _clean(text: str) -> str:
    """删除 markdown 粗体标记并把 Unicode 减号归一为 ASCII 减号。"""
    return text.replace("**", "").replace("\u2212", "-")


def _extract(pattern: str, sources: list[str], what: str, group: int = 1) -> str:
    """按顺序在多个总结文本里搜索正则，取首个命中；未命中即门禁失败。"""
    for source in sources:
        match = re.search(pattern, source)
        if match is not None:
            return match.group(group)
    _fail(f"标量字段未命中：{what}")
    raise AssertionError("unreachable")


def _try_match(pattern: str, sources: list[str]) -> re.Match[str] | None:
    """按顺序搜索正则，返回首个匹配对象；全部未命中返回 None。"""
    for source in sources:
        match = re.search(pattern, source)
        if match is not None:
            return match
    return None


def _money_to_cents(raw: str, what: str) -> int:
    """把金额文本（可带千分位、正负号）转成整数分；多于两位小数即门禁失败。"""
    text = raw.replace(",", "").strip()
    try:
        value = Decimal(text)
    except (InvalidOperation, ValueError):
        _fail(f"{what} 无法解析为金额：{raw!r}")
    if not value.is_finite():
        _fail(f"{what} 不是有限数：{raw!r}")
    cents = value * Decimal(100)
    if cents != cents.to_integral_value():
        _fail(f"{what} 不是整数分：{raw!r}")
    return int(cents)


def _price_to_cents(raw: str, what: str) -> int:
    """把价格文本转成整数分（×100 后 ROUND_HALF_UP）。"""
    text = raw.replace(",", "").strip()
    if not _NUMBER_PATTERN.fullmatch(text):
        _fail(f"{what} 无法解析为价格：{raw!r}")
    value = Decimal(text)
    if not value.is_finite():
        _fail(f"{what} 不是有限数：{raw!r}")
    cents = (value * Decimal(100)).quantize(_CENT_STEP, rounding=ROUND_HALF_UP)
    return int(cents)


def _percent(raw: str, what: str) -> float:
    """把百分数字面值转成 float（不重算、不缩放）。"""
    text = raw.strip()
    if not _NUMBER_PATTERN.fullmatch(text):
        _fail(f"{what} 不是百分数：{raw!r}")
    return float(text)


def _positive_int(raw: str, what: str) -> int:
    """把数量文本（可带千分位）转成正整数；非整数或非正即门禁失败。"""
    text = raw.replace(",", "").strip()
    if not re.fullmatch(r"\+?\d+", text):
        _fail(f"{what} 不是正整数：{raw!r}")
    value = int(text)
    if value <= 0:
        _fail(f"{what} 必须大于 0：{raw!r}")
    return value


def _normalize_lines(text: str) -> list[str]:
    """统一换行并拆成行列表。"""
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _heading(line: str) -> tuple[int, str] | None:
    """识别 markdown 标题行，返回 (级别, 标题文本)；不是标题返回 None。"""
    match = re.match(r"^(#{1,6})\s+(.+?)\s*$", line)
    if match is None:
        return None
    return len(match.group(1)), match.group(2)


def _find_section(lines: list[str], needle: str) -> tuple[str, list[str]]:
    """按标题子串查找章节，返回 (标题, 章节正文行列表)；缺失即门禁失败。"""
    for index, line in enumerate(lines):
        parsed = _heading(line)
        if parsed is None:
            continue
        level, title = parsed
        if needle not in title:
            continue
        body: list[str] = []
        for following in lines[index + 1 :]:
            next_heading = _heading(following)
            if next_heading is not None and next_heading[0] <= level:
                break
            body.append(following)
        return title, body
    _fail(f"缺少章节：{needle}")
    raise AssertionError("unreachable")


def _is_separator(line: str) -> bool:
    """判断 markdown 表格的分隔行（仅含 | : - 空白且含至少一个 -）。"""
    stripped = line.strip()
    return "|" in stripped and "-" in stripped and set(stripped) <= _SEPARATOR_CHARS


def _split_row(line: str) -> list[str]:
    """拆分 markdown 表格行，去首尾竖线并清洗每一格。"""
    inner = line.strip().removeprefix("|").removesuffix("|")
    return [_clean(cell).strip() for cell in inner.split("|")]


def _parse_tables(lines: list[str], start_line: int = 1) -> list[_Table]:
    """解析一段范围内的全部 markdown 表格。"""
    tables: list[_Table] = []
    index = 0
    while index < len(lines) - 1:
        line = lines[index]
        if not line.strip().startswith("|") or not _is_separator(lines[index + 1]):
            index += 1
            continue
        header = [_clean(cell).strip() for cell in _split_row(line)]
        rows: list[list[str]] = []
        line_numbers: list[int] = []
        cursor = index + 2
        while cursor < len(lines) and lines[cursor].strip().startswith("|"):
            if _is_separator(lines[cursor]):
                cursor += 1
                continue
            cells = _split_row(lines[cursor])
            if len(cells) != len(header):
                _fail(
                    f"第 {start_line + cursor} 行表格列数 {len(cells)} "
                    f"与表头 {len(header)} 不一致"
                )
            rows.append(cells)
            line_numbers.append(start_line + cursor)
            cursor += 1
        tables.append(_Table(header=header, rows=rows, line_numbers=line_numbers))
        index = cursor
    return tables


def _find_table(lines: list[str], required: list[str], what: str) -> _Table:
    """在章节正文中找首张包含全部必需列名的表格；缺失即门禁失败。"""
    seen: list[str] = []
    for table in _parse_tables(lines, start_line=_body_start(lines)):
        if all(name in table.header for name in required):
            return table
        seen.extend(
            name for name in required if name not in table.header and name not in seen
        )
    missing = [name for name in required if name not in seen] or seen
    _fail(
        f"{what}表头缺少必需列：{', '.join(missing) if missing else ', '.join(required)}"
    )
    raise AssertionError("unreachable")


def _body_start(lines: list[str]) -> int:
    """返回章节正文首行的估计行号（仅用于报错，检索不到时回退 1）。"""
    # 表格解析不依赖真实文件行号也能工作；此处仅提供从 1 开始的近似定位
    return 1


def _col(table: _Table, name: str) -> int:
    """取表格中某列表头对应的下标；不存在即门禁失败。"""
    if name not in table.header:
        _fail(f"表头缺少列 {name}")
    return table.header.index(name)


def _first_number_cents(raw: str, what: str) -> int:
    """取单元格内第一个数值并转成整数分（止损价单元格用）。"""
    match = re.search(r"[+-]?\d+(?:\.\d+)?", _clean(raw))
    if match is None:
        _fail(f"{what} 内没有数值：{raw!r}")
    return _price_to_cents(match.group(0), what)


def _parse_holdings_conditional(body: list[str], kind: str) -> list[dict[str, Any]]:
    """解析右长/左长的持仓表（`名称(代码)` 格式，`类型=持有`）。"""
    required = [
        "类型",
        "股票名称",
        "买入单价（含税含手续费）",
        "数量",
        "持仓金额",
        "止损或止盈价格",
    ]
    table = _find_table(body, required, "持仓")
    idx_type = _col(table, "类型")
    idx_stock = _col(table, "股票名称")
    idx_cost = _col(table, "买入单价（含税含手续费）")
    idx_qty = _col(table, "数量")
    idx_mv = _col(table, "持仓金额")
    idx_stop = _col(table, "止损或止盈价格")
    holdings: list[dict[str, Any]] = []
    for row, line_no in zip(table.rows, table.line_numbers):
        # 合计行与占位行跳过（左长表含合计行）
        if any(cell.startswith("合计") for cell in row):
            continue
        if row[idx_type] in {"—", "-", ""}:
            continue
        if row[idx_type] != "持有":
            _fail(f"第 {line_no} 行持仓类型不是「持有」：{row[idx_type]!r}（{kind}）")
        stock = row[idx_stock]
        stock_match = re.fullmatch(r"(.+?)[（(](\d{6})[)）]", stock)
        if stock_match is None:
            _fail(f"第 {line_no} 行股票名称无法拆出 6 位代码：{stock!r}（{kind}）")
        name = stock_match.group(1).strip()
        code = stock_match.group(2)
        qty = _positive_int(row[idx_qty], f"第 {line_no} 行数量")
        cost_px = _price_to_cents(row[idx_cost], f"第 {line_no} 行买入单价")
        market_value = _money_to_cents(row[idx_mv], f"第 {line_no} 行持仓金额")
        # last_cents = 持仓金额 ÷ 数量，ROUND_HALF_UP 到整数分
        last_cents = int(
            (Decimal(market_value) / Decimal(qty)).quantize(
                _CENT_STEP, rounding=ROUND_HALF_UP
            )
        )
        stop_price = _first_number_cents(row[idx_stop], f"第 {line_no} 行止损价")
        holdings.append(
            {
                "code": code,
                "name": name,
                "qty": qty,
                "cost_px_cents": cost_px,
                "stop_price_cents": stop_price,
                "buy_date": None,
                "last_cents": last_cents,
                "market_value_cents": market_value,
            }
        )
    return holdings


def _parse_holdings_right(body: list[str]) -> list[dict[str, Any]]:
    """解析右交持仓表；占位行（空仓）返回空列表，真实行只认 `类型=持有`。"""
    required = [
        "序号",
        "代码",
        "名称",
        "类型",
        "买入日期",
        "买入价（含费）",
        "数量",
        "收盘价",
        "市值",
    ]
    table = _find_table(body, required, "持仓")
    stop_indices = [
        index
        for index, name in enumerate(table.header)
        if "止损价" in name and "5%" in name
    ]
    if not stop_indices:
        _fail("持仓表头缺少「止损价（5% 线）」列")
        raise AssertionError("unreachable")
    idx_no = _col(table, "序号")
    idx_code = _col(table, "代码")
    idx_name = _col(table, "名称")
    idx_type = _col(table, "类型")
    idx_buy_date = _col(table, "买入日期")
    idx_cost = _col(table, "买入价（含费）")
    idx_qty = _col(table, "数量")
    idx_last = _col(table, "收盘价")
    idx_mv = _col(table, "市值")
    idx_stop = stop_indices[0]
    holdings: list[dict[str, Any]] = []
    for row, line_no in zip(table.rows, table.line_numbers):
        # 空仓占位行：序号或代码为 —，跳过而不是当真实持仓校验
        if row[idx_no] in {"—", "-", ""} or row[idx_code] in {"—", "-", ""}:
            continue
        if row[idx_type] != "持有":
            _fail(f"第 {line_no} 行持仓类型不是「持有」：{row[idx_type]!r}（right）")
        code = row[idx_code]
        if not re.fullmatch(r"\d{6}", code):
            _fail(f"第 {line_no} 行代码不是 6 位数字：{code!r}")
        name = row[idx_name]
        if not name:
            _fail(f"第 {line_no} 行持仓名称为空")
        buy_date = row[idx_buy_date]
        if not _DATE_PATTERN.fullmatch(buy_date):
            _fail(f"第 {line_no} 行买入日期不是 YYYY-MM-DD：{buy_date!r}")
        qty = _positive_int(row[idx_qty], f"第 {line_no} 行数量")
        cost_px = _price_to_cents(row[idx_cost], f"第 {line_no} 行买入价")
        last_cents = _price_to_cents(row[idx_last], f"第 {line_no} 行收盘价")
        market_value = _money_to_cents(row[idx_mv], f"第 {line_no} 行市值")
        stop_price = _first_number_cents(row[idx_stop], f"第 {line_no} 行止损价")
        holdings.append(
            {
                "code": code,
                "name": name,
                "qty": qty,
                "cost_px_cents": cost_px,
                "stop_price_cents": stop_price,
                "buy_date": buy_date,
                "last_cents": last_cents,
                "market_value_cents": market_value,
            }
        )
    return holdings


def _check_trades(body: list[str], kind: str) -> None:
    """校验交易记录表：占位/合计行忽略；任何真实成交行一律退 2（U-1）。"""
    if kind == "right":
        required = ["序号", "代码", "操作", "是否成交"]
        table = _find_table(body, required, "今日交易记录")
        idx_op = _col(table, "操作")
        idx_filled = _col(table, "是否成交")
    else:
        required = ["操作类型", "股票名称", "交易数量", "盈亏金额"]
        table = _find_table(body, required, "今日交易记录")
        idx_op = _col(table, "操作类型")
        idx_filled = -1
    if table.rows:
        # 先确认有表可解析；真正判断逐行进行
        pass
    for row, line_no in zip(table.rows, table.line_numbers):
        row_text = " ".join(row)
        if "今日无交易" in row_text or "本日无交易" in row_text:
            continue
        if any(cell.startswith("合计") for cell in row):
            continue
        if row[idx_op] in {"—", "-", ""}:
            continue
        if kind == "right" and row[idx_filled] != "是":
            continue
        _fail(
            "legacy md 含成交明细，字段不可完整映射"
            f"（交易员 {kind}，行号 {line_no}，缺少 op_type/reason/close_reason 等枚举字段）"
        )


def _parse_exec_date(title: str, as_of_text: str) -> str:
    """从计划章节标题解析下一交易日；必须晚于 as_of（D-6）。"""
    as_of = date.fromisoformat(as_of_text)
    full = _FULL_DATE.search(title)
    if full is not None:
        try:
            target = date(int(full.group(1)), int(full.group(2)), int(full.group(3)))
        except ValueError:
            _fail(f"次日交易计划标题日期非法：{title!r}")
            raise AssertionError("unreachable")
    else:
        short = _MM_DD.search(title)
        if short is None:
            _fail(f"次日交易计划标题缺少日期：{title!r}")
            raise AssertionError("unreachable")
        year = as_of.year
        month = int(short.group(1))
        day = int(short.group(2))
        if month < as_of.month:
            year += 1
        try:
            target = date(year, month, day)
        except ValueError:
            _fail(f"次日交易计划标题日期非法：{title!r}")
            raise AssertionError("unreachable")
    if target <= as_of:
        _fail(f"次日交易计划日期 {target.isoformat()} 不晚于 as_of {as_of_text}")
    return target.isoformat()


def _parse_orders(
    title: str, body: list[str], kind: str, as_of_text: str
) -> list[dict[str, Any]]:
    """解析次日交易计划表为程序 orders 数组（含 legacy 的 name 扩展键）。"""
    exec_date = _parse_exec_date(title, as_of_text)
    if kind == "right":
        required = [
            "操作",
            "代码",
            "名称",
            "挂单方式",
            "参考价",
            "数量（股）",
            "触发依据",
        ]
        table = _find_table(body, required, "次日交易计划")
        idx_dir = _col(table, "操作")
        idx_qty = _col(table, "数量（股）")
        idx_price = _col(table, "参考价")
        idx_reason = _col(table, "触发依据")
        idx_source = _col(table, "挂单方式")
        idx_trigger = _col(table, "触发依据")
    else:
        required = ["方向", "代码", "名称", "挂单价", "数量", "触发条件", "依据"]
        table = _find_table(body, required, "次日交易计划")
        idx_dir = _col(table, "方向")
        idx_qty = _col(table, "数量")
        idx_price = _col(table, "挂单价")
        idx_reason = _col(table, "触发条件")
        idx_source = _col(table, "依据")
        idx_trigger = idx_reason
    idx_code = _col(table, "代码")
    idx_name = _col(table, "名称")

    orders: list[dict[str, Any]] = []
    for row, line_no in zip(table.rows, table.line_numbers):
        code_raw = row[idx_code]
        name = row[idx_name]
        direction = row[idx_dir]
        # 占位行：代码为 — 或名称含无挂单/无买入挂单，跳过
        if code_raw in {"—", "-", ""} or "无挂单" in name or "无买入挂单" in name:
            continue
        if direction not in {"买入", "卖出"}:
            _fail(f"第 {line_no} 行计划方向非法：{direction!r}")
        if not re.fullmatch(r"\d{6}", code_raw):
            _fail(f"第 {line_no} 行计划代码不是 6 位数字：{code_raw!r}")
        qty = _positive_int(row[idx_qty], f"第 {line_no} 行计划数量")
        # 去掉尾部括号说明（如「4.24（12-11 收盘）」），— 表示无价格
        price_text = re.sub(r"\s*（[^（）]*）\s*$", "", row[idx_price]).strip()
        if price_text in {"—", "-", ""}:
            price_cents: int | None = None
        else:
            price_cents = _price_to_cents(price_text, f"第 {line_no} 行计划价格")
        if direction == "买入":
            op_type = "买入"
        else:
            # 卖出行：止盈关键词且不含任何止损关键词 → 止盈，否则必须命中止损
            full_text = " ".join(row)
            stop_words = ("止损", "吊灯", "颈线", "5%线")
            if "止盈" in full_text and not any(
                word in full_text for word in stop_words
            ):
                op_type = "止盈"
            elif "止损" in full_text:
                op_type = "止损"
            else:
                _fail(f"第 {line_no} 行卖出计划无法判定 op_type")
        if kind == "right":
            reason = row[idx_reason]
            source = row[idx_source] if direction == "买入" else row[idx_trigger]
        else:
            reason = row[idx_reason]
            source = row[idx_source]
        orders.append(
            {
                "code": code_raw,
                "name": name,
                "side": direction,
                "source": source,
                "op_type": op_type,
                "price_cents": price_cents,
                "exec_date": exec_date,
                "deferred": False,
                "reason": reason,
                "close_reason": "",
                "qty": qty,
            }
        )
    return orders


def _parse_candidates_rightlong(
    title: str, body: list[str]
) -> tuple[list[dict[str, Any]], int]:
    """右长候选：只校验「进入 N → 通过 0」，通过>0 按 U-2 退 2。"""
    text = _clean(title + "\n" + "\n".join(body))
    match = re.search(r"进入\s*(\d+)\s*→\s*通过\s*(\d+)", text)
    if match is None:
        _fail("右长候选章节缺少「进入 N → 通过 N」计数")
    passed = int(match.group(2))
    if passed != 0:
        _fail(f"右长通过名单 N={passed}>0，样本未覆盖通过名单格式（U-2）")
    return [], 0


def _parse_candidates_leftlong(
    lines: list[str], title: str, body: list[str]
) -> tuple[list[dict[str, Any]], int]:
    """左长候选：标题计数=214、表列前 16 行、备选三只取采用止损。"""
    total_match = re.search(r"共\s*(\d+)\s*只", title)
    shown_match = re.search(r"仅列前\s*(\d+)", title)
    if total_match is None or shown_match is None:
        _fail("左长候选池标题缺少「共 N 只」或「仅列前 N」")
        raise AssertionError("unreachable")
    total = int(total_match.group(1))
    shown = int(shown_match.group(1))
    # 正文里的「五门全过…N 只」若提到计数，必须与标题一致（两处不等退 2）
    whole_clean = _clean("\n".join(lines))
    body_counts = [
        int(value) for value in re.findall(r"五门全过\s*共?\s*(\d+)\s*只", whole_clean)
    ]
    if any(value != total for value in body_counts):
        _fail(f"左长候选池计数与正文不一致：标题共 {total} 只，正文 {body_counts}")

    required = ["代码", "名称", "① 分位", "②", "③", "④A / ④B", "⑤", "处置"]
    table = _find_table(body, required, "左长候选池")
    idx_code = _col(table, "代码")
    idx_name = _col(table, "名称")
    idx_p1 = _col(table, "① 分位")
    idx_p2 = _col(table, "②")
    idx_p3 = _col(table, "③")
    idx_p4 = _col(table, "④A / ④B")
    idx_p5 = _col(table, "⑤")
    idx_action = _col(table, "处置")
    if len(table.rows) != shown:
        _fail(f"左长候选池数据行数 {len(table.rows)} 不等于标题「仅列前 {shown}」")

    # 备选三只的建仓参数表：候选代码命中时取「采用止损」×100，否则 null
    structure_map: dict[str, int] = {}
    backup_table: _Table | None = None
    for candidate_table in _parse_tables(lines):
        if (
            "代码" in candidate_table.header
            and "采用止损（取较近者）" in candidate_table.header
        ):
            backup_table = candidate_table
            break
    if backup_table is None:
        _fail("缺少备选三只的建仓参数表（采用止损列）")
        raise AssertionError("unreachable")
    b_code = _col(backup_table, "代码")
    b_stop = _col(backup_table, "采用止损（取较近者）")
    for row, line_no in zip(backup_table.rows, backup_table.line_numbers):
        code = row[b_code]
        if not re.fullmatch(r"\d{6}", code):
            _fail(f"第 {line_no} 行备选股代码不是 6 位数字：{code!r}")
        structure_map[code] = _price_to_cents(row[b_stop], f"第 {line_no} 行采用止损")

    candidates: list[dict[str, Any]] = []
    for row, line_no in zip(table.rows, table.line_numbers):
        code = row[idx_code]
        if not re.fullmatch(r"\d{6}", code):
            _fail(f"第 {line_no} 行候选代码不是 6 位数字：{code!r}")
        name = row[idx_name]
        if not name:
            _fail(f"第 {line_no} 行候选名称为空")
        reason = (
            f"①分位 {row[idx_p1]}；② {row[idx_p2]}；③ {row[idx_p3]}；"
            f"④A/④B {row[idx_p4]}；⑤ {row[idx_p5]}；处置：{row[idx_action]}"
        )
        candidates.append(
            {
                "code": code,
                "name": name,
                "tier": "",
                "reason": reason,
                "structure_cents": structure_map.get(code),
            }
        )
    return candidates, total


def _parse_candidates_right(
    title: str, body: list[str]
) -> tuple[list[dict[str, Any]], int]:
    """右交候选：解析今日 A 级粗体行（`代码 名称`｜…）与标题计数，须相等。"""
    title_clean = _clean(title)
    count_match = re.search(r"今日\s*A\s*级（\s*(\d+)\s*只", title_clean)
    if count_match is None:
        _fail("「今日 A 级」标题缺少只数")
        raise AssertionError("unreachable")
    declared = int(count_match.group(1))
    candidates: list[dict[str, Any]] = []
    for line in body:
        cleaned = _clean(line).strip()
        match = re.match(r"^(\d{6})\s+(.+?)｜(.*)$", cleaned)
        if match is None:
            continue
        code, name, reason = (
            match.group(1),
            match.group(2).strip(),
            match.group(3).strip(),
        )
        neckline = re.search(r"颈线\s*([+-]?\d+(?:\.\d+)?)", reason)
        if neckline is None:
            _fail(f"右交 A 级行缺少颈线数值：{code}")
            raise AssertionError("unreachable")
        candidates.append(
            {
                "code": code,
                "name": name,
                "tier": "A",
                "reason": reason,
                "structure_cents": _price_to_cents(
                    neckline.group(1), f"A 级行颈线 {code}"
                ),
            }
        )
    if len(candidates) != declared:
        _fail(f"右交 A 级标题只数 {declared} 与粗体行数 {len(candidates)} 不一致")
    return candidates, declared


def _parse_scalars(
    kind: str, sources: list[str], holdings: list[dict[str, Any]]
) -> dict[str, int | float]:
    """从总结区提取九个标量字段并校验金额为整数分。"""
    if kind == "right":
        cash_raw = _extract(_R_CASH_RIGHT, sources, "现金（R-4）")
        mv_raw = _extract(_R_MV_RIGHT, sources, "持仓市值（R-3）")
    else:
        cash_raw = _extract(_R_CASH, sources, "可用资金（R-1）")
        mv_raw = _extract(_R_MV, sources, "持仓金额（R-2）")
    cash_cents = _money_to_cents(cash_raw, "可用资金")
    market_value_cents = _money_to_cents(mv_raw, "持仓金额/持仓市值")
    total_raw = _extract(_R_TOTAL, sources, "总资产（R-5）")
    total_asset_cents = _money_to_cents(total_raw, "总资产")
    cum_match = _try_match(_R_PROFIT_CUM, sources)
    if cum_match is None:
        _fail("标量字段未命中：总盈亏（R-6）")
        raise AssertionError("unreachable")
    profit_cum_cents = _money_to_cents(cum_match.group(1), "总盈亏")
    profit_cum_pct = _percent(cum_match.group(2), "总盈亏百分比")
    day_raw = _extract(_R_DAY, sources, "当日盈亏（R-7）")
    profit_day_cents = _money_to_cents(day_raw, "当日盈亏")
    day_pct_match = _try_match(_R_DAY_PCT, sources)
    if day_pct_match is not None:
        profit_day_pct = _percent(day_pct_match.group(1), "当日盈亏百分比")
    elif kind == "right":
        # U-5 / D-2：右交 md 未写当日盈亏% 时，仅 0 盈亏可推导为 0.0
        if profit_day_cents != 0:
            _fail("右交当日盈亏非 0 但 md 未写当日盈亏百分比（U-5）")
        profit_day_pct = 0.0
    else:
        _fail("标量字段未命中：当日盈亏百分比（R-8）")
        raise AssertionError("unreachable")

    realized_match = _try_match(_R_REALIZED, sources)
    unrealized_match = _try_match(_R_UNREALIZED, sources)
    if realized_match is not None and unrealized_match is not None:
        realized_cents = _money_to_cents(realized_match.group(1), "已实现")
        unrealized_cents = _money_to_cents(unrealized_match.group(1), "持仓浮盈")
    elif kind == "right" and realized_match is None and unrealized_match is None:
        # D-3：右交仅在「开立以来 0 笔成交」且空仓时可推导已实现/浮盈均为 0
        joined = "\n".join(sources)
        if re.search(r"开立以来\s*0\s*笔成交", joined) and not holdings:
            realized_cents = 0
            unrealized_cents = 0
        else:
            _fail("右交已实现/浮盈未单列，且不满足 0 笔成交且空仓（D-3）")
            raise AssertionError("unreachable")
    else:
        _fail("标量字段未命中：已实现/持仓浮盈（R-9/R-10）")
        raise AssertionError("unreachable")

    return {
        "cash_cents": cash_cents,
        "market_value_cents": market_value_cents,
        "total_asset_cents": total_asset_cents,
        "profit_cum_cents": profit_cum_cents,
        "profit_cum_pct": profit_cum_pct,
        "profit_day_cents": profit_day_cents,
        "profit_day_pct": profit_day_pct,
        "realized_cents": realized_cents,
        "unrealized_cents": unrealized_cents,
    }


def _check_balances(
    scalars: dict[str, int | float],
    holdings: list[dict[str, Any]],
    orders: list[dict[str, Any]],
) -> None:
    """一致性校验（F-3）：三个等式 + orders 必填键齐全；任一不过退 2。"""
    cash = int(scalars["cash_cents"])
    market = int(scalars["market_value_cents"])
    total = int(scalars["total_asset_cents"])
    if cash + market != total:
        _fail(f"一致性校验失败：cash {cash} + market_value {market} != total {total}")
    if int(scalars["realized_cents"]) + int(scalars["unrealized_cents"]) != int(
        scalars["profit_cum_cents"]
    ):
        _fail("一致性校验失败：realized + unrealized != profit_cum")
    holdings_mv = sum(int(item["market_value_cents"]) for item in holdings)
    if holdings_mv != market:
        _fail(
            f"一致性校验失败：Σholdings.market_value {holdings_mv} != market_value {market}"
        )
    required_order_keys = {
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
    for index, order in enumerate(orders):
        if not required_order_keys.issubset(order.keys()):
            _fail(f"一致性校验失败：第 {index} 条 order 缺少必填键")


def build_legacy_payload(
    account: Account, as_of_text: str, path: Path
) -> dict[str, Any]:
    """读取一份旧 Bot md 并组装程序 trader payload（带 legacy_artifact 标记）。

    参数：
        account: 库里的账户行（提供 trader_id / trader / principal_cents）。
        as_of_text: 跑批日 `'YYYY-MM-DD'`。
        path: 旧 Bot md 文件路径（调用方已确认存在）。

    返回：与程序 `build_payload` 同形的字典 + `legacy_artifact: True`。

    异常：
        `GateFailure`: 任何解析/字段/一致性/样本未覆盖问题。

    副作用：只读 md，不写文件、不写库。
    """
    kind = str(account.account_id)
    if kind not in {"rightlong", "leftlong", "right"}:
        _fail(f"未知交易员标识：{kind!r}")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        _fail(f"读取旧 Bot 产物失败：{path}：{err}")
        raise AssertionError("unreachable")
    lines = _normalize_lines(text)

    # 第一行标题必须含与 as_of 相同的日期（防拿错日文件）
    first_line = next((line for line in lines if line.strip()), "")
    if not first_line.startswith("# "):
        _fail("md 第一行不是一级标题")
    if as_of_text not in first_line or _DATE_PATTERN.search(first_line) is None:
        _fail(f"md 标题日期与 as_of {as_of_text} 不一致：{first_line!r}")
    if _DATE_PATTERN.search(first_line).group(0) != as_of_text:  # type: ignore[union-attr]
        _fail(f"md 标题日期与 as_of {as_of_text} 不一致：{first_line!r}")

    # 总结来源：右长/左长取对应总结章节；右交先取文首引用块，再回退第一段
    if kind == "rightlong":
        _, summary_body = _find_section(lines, "当日总结")
        sources = [_clean("\n".join(summary_body))]
    elif kind == "leftlong":
        _, summary_body = _find_section(lines, "一、总结")
        sources = [_clean("\n".join(summary_body))]
    else:
        quote_lines: list[str] = []
        for line in lines:
            parsed_heading = _heading(line)
            if parsed_heading is not None and parsed_heading[0] >= 2:
                break
            # 右交标量优先取文首 `>` 引用块（一级标题不算引用内容）
            if line.lstrip().startswith(">"):
                quote_lines.append(line)
        _, summary_body = _find_section(lines, "第一段：总结")
        sources = [_clean("\n".join(quote_lines)), _clean("\n".join(summary_body))]

    # 持仓、交易、次日计划、候选四个章节都必须存在
    _, holdings_body = _find_section(lines, "持仓股票")
    if kind == "right":
        holdings = _parse_holdings_right(holdings_body)
    else:
        holdings = _parse_holdings_conditional(holdings_body, kind)
    _, trades_body = _find_section(lines, "今日交易记录")
    _check_trades(trades_body, kind)
    trades: list[dict[str, Any]] = []
    plan_title, plan_body = _find_section(lines, "次日交易计划")
    orders = _parse_orders(plan_title, plan_body, kind, as_of_text)

    if kind == "rightlong":
        c_title, c_body = _find_section(lines, "候选清单与卡点")
        candidates, candidate_count = _parse_candidates_rightlong(c_title, c_body)
    elif kind == "leftlong":
        c_title, c_body = _find_section(lines, "候选池")
        candidates, candidate_count = _parse_candidates_leftlong(lines, c_title, c_body)
    else:
        c_title, c_body = _find_section(lines, "今日 A 级")
        candidates, candidate_count = _parse_candidates_right(c_title, c_body)

    scalars = _parse_scalars(kind, sources, holdings)
    _check_balances(scalars, holdings, orders)

    return {
        "trader_id": str(account.account_id),
        "trader": account.trader,
        "as_of": as_of_text,
        "total_asset_cents": int(scalars["total_asset_cents"]),
        "principal_cents": account.principal_cents,
        "profit_cum_cents": int(scalars["profit_cum_cents"]),
        "profit_cum_pct": float(scalars["profit_cum_pct"]),
        "profit_day_cents": int(scalars["profit_day_cents"]),
        "profit_day_pct": float(scalars["profit_day_pct"]),
        "cash_cents": int(scalars["cash_cents"]),
        "market_value_cents": int(scalars["market_value_cents"]),
        "realized_cents": int(scalars["realized_cents"]),
        "unrealized_cents": int(scalars["unrealized_cents"]),
        "holdings": holdings,
        "trades": trades,
        "orders": orders,
        "candidates": candidates,
        "candidate_count": candidate_count,
        "legacy_artifact": True,
    }
