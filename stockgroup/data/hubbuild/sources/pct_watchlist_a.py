"""`pct_watchlist` 数据集：名单内个股 PE/PB/PS 近 5 年分位（Wind 序号本地算）。

功能：
    - 名单只读：读 `<输出根>/名单请求/pct_watchlist_<YYYYMMDD>.txt`（`watchlist_a`），
      行序 = 名单出现顺序；文件缺失/空 → 0 行落盘并登记 1 条缺口，不编名单、不报错；
    - 取数：Wind `get_stock_fundamentals`，逐批问「市盈率、市净率、市销率近5年分位数
      及股息率TTM」，取回序号/最大序号与 PE/PB/PS/dv_ratio；
    - 分位本地算 `(seq-1)/(max-1)*100`，`quantize(0.0001)` 统一四位小数并保留尾零
      （`seq==1` → `0.0000` 是有效值）；`max<=1` 或 `seq` 空 → 空串；
    - 额度耗尽：分位留空（不补 0、不回退旧表），`stop_reason=wind_quota_exhausted`，
      登记 1 条聚缺口，不进非零退出码；非额度类取数异常 → `GateFailure`（退 2）。

    依据：`csv-contracts.md` §3.6.1 与 §3.6.4；`docs/需求/需求_20261231_pct_watchlist与审计意见.md`
    的 A-03~A-05。

参数：无（模块只定义函数与数据类）。
返回：无。
异常：`GateFailure`（非额度类取数异常）、`OSError`（名单请求文件读失败）。
副作用：发起 HTTPS 请求（Wind MCP）；读 Wind 凭据文件（只读）；读名单请求文件（只读）；
    不写任何文件。
"""

from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any

from stockgroup import config
from stockgroup.data import contracts
from stockgroup.data.hubbuild.sources import watchlist_a
from stockgroup.data.hubbuild.sources.numtext import (
    decimal_text,
    int_text,
    to_decimal,
)
from stockgroup.errors import GateFailure

if TYPE_CHECKING:
    from datetime import date
    from pathlib import Path

# 本模块产出的列契约（15 列）
PCT_WATCHLIST_OUT_COLUMNS: tuple[str, ...] = contracts.PCT_WATCHLIST_COLUMNS

# 本数据集来源说明（写进 meta.source）
PCT_WATCHLIST_SOURCE: str = (
    "Wind get_stock_fundamentals（PE/PB/PS 近5年序号与最大序号，本地算 (seq-1)/(max-1)*100）"
    "+ 名单请求文件只读"
)

# 本数据集口径注记（写进 meta.note）
PCT_WATCHLIST_NOTE: str = (
    "名单序=名单请求文件出现顺序；分位四位小数保留尾零（seq==1 写 0.0000 有效）；"
    "max<=1 或 seq 空→空串；dv_ratio 为百分数，null 记 dv_blank 非抓取失败；"
    "Wind 额度耗尽不补 0、不回退旧表"
)

# 本行 src 列文案模板（按目标日填 YYYY-MM-DD）
PCT_SRC_TEMPLATE: str = (
    "Wind get_stock_fundamentals（{day} 截面）：PE/PB/PS 近5年序号与最大序号，"
    "本地算 (seq-1)/(max-1)*100"
)

# 本行 window 列固定文案
PCT_WINDOW_LABEL: str = "近5年"

# Wind 问句的单批只数（BOT 既有实测：8 只/批）
WIND_PCT_BATCH: int = 8

# 指标列名 → 指标键（按出现顺序匹配）
_KIND_BY_NAME: tuple[tuple[str, str], ...] = (
    ("市盈率", "pe"),
    ("市净率", "pb"),
    ("市销率", "ps"),
)

# 判为「额度耗尽」的响应特征词（Wind 额度耗尽回中文提示而非 JSON）
_QUOTA_MARKERS: tuple[str, ...] = ("额度", "quota", "exhaust", "套餐", "用完")

# 分位保留的小数位与量化单位
PCT_QUANTUM: Decimal = Decimal("0.0001")

# 逐只缺口的字段串
_MISSING_FIELDS: str = "pe_pct_5y/pb_pct_5y/ps_pct_5y"

# 整列缺口的字段串
_ALL_FIELDS: str = "pe_pct_5y/pb_pct_5y/ps_pct_5y/dv_ratio"

# 分位四列（per_col_filled 的键序）
PCT_FILLED_COLUMNS: tuple[str, ...] = (
    "pe_pct_5y",
    "pb_pct_5y",
    "ps_pct_5y",
    "dv_ratio",
)


class _WindPctFetch:
    """一次 Wind 名单取数的结果与状态。

    功能：把「取到什么、停在哪」一次性带回上层，供组装行与登记缺口。
    参数：见各字段注释。
    返回：无。
    异常：无。
    副作用：无。
    """

    def __init__(
        self,
        records: dict[str, dict[str, Any]],
        stop_reason: str | None,
        wind_available: bool,
        detail: str,
    ) -> None:
        """保存取数结果与状态。

        功能：构造取数结果容器。
        参数：
            records: 6 位代码 → 该只 Wind 原始字段。
            stop_reason: 停止原因（None 表示全部尝试完成）。
            wind_available: Wind 是否可用。
            detail: 失败说明（用于缺口文案）。
        返回：无。
        异常：无。
        副作用：无。
        """
        self.records = records  # 代码 → 原始字段
        self.stop_reason = stop_reason  # 停止原因
        self.wind_available = wind_available  # Wind 是否可用
        self.detail = detail  # 失败说明


def _is_quota_error(text: str) -> bool:
    """判断响应文本是否属于 Wind 额度耗尽。

    功能：Wind 额度耗尽时回中文提示（可能包裹在 MCP error 或非 JSON 正文里），
        按特征词识别，命中即按额度耗尽处理。
    参数：
        text: 响应文本或异常消息。
    返回：
        命中任一特征词为 True。
    异常：无。
    副作用：无。
    """
    lowered = text.lower()
    return any(marker in lowered for marker in _QUOTA_MARKERS)


def _parse_payload(text: str) -> dict[str, Any]:
    """解析 Wind 工具返回文本为字典，非 JSON 时带正文前 80 字。

    功能：`json.loads` 失败时把正文前 80 字拼进 `ValueError`，
        缺口里才看得到 Wind 的真实提示。
    参数：
        text: 工具返回文本。
    返回：
        解析后的字典。
    异常：
        `ValueError`: 正文不是 JSON。
        `TypeError`: JSON 顶层不是对象。
    副作用：无。
    """
    try:
        payload = json.loads(text)
    except ValueError as err:
        raise ValueError(f"非 JSON 响应：{text[:80]}") from err
    if not isinstance(payload, dict):
        raise TypeError(f"非 JSON 响应：{text[:80]}")
    return payload


def _classify_column(name: str) -> tuple[str, str] | None:
    """把 Wind 回传列名归类成「指标键 + 角色」。

    功能：去空格后判断：含「股息率」→ (`dv`, `val`)；含市盈率/市净率/市销率定指标键；
        含「最大序号」→ `max`、含「序号」→ `seq`、含「分位数」→ `pct`、否则 `val`。
    参数：
        name: Wind 列名。
    返回：
        `(指标键, 角色)`；无关列为 None。
    异常：无。
    副作用：无。
    """
    text = name.replace(" ", "")
    if "股息率" in text:
        return ("dv", "val")
    kind = ""
    for mark, code in _KIND_BY_NAME:
        if mark in text:
            kind = code
            break
    if not kind:
        return None
    if "最大序号" in text:
        return (kind, "max")
    if "序号" in text:
        return (kind, "seq")
    if "分位数" in text:
        return (kind, "pct")
    return (kind, "val")


def _store_value(record: dict[str, Any], kind: str, role: str, value: object) -> None:
    """把一列 Wind 值写入该股记录（只写首个非 None 值）。

    功能：同一列在多个数据块里重复出现时保留首个非 None 值；`dv` 只认 `val` 角色。
    参数：
        record: 该股的原始字段字典。
        kind: 指标键（pe/pb/ps/dv）。
        role: 角色（val/seq/max/pct）。
        value: Wind 原值。
    返回：无。
    异常：无。
    副作用：就地修改 `record`。
    """
    if kind == "dv":
        if role == "val" and record.get("dv") is None:
            record["dv"] = value
        return
    key = kind if role == "val" else f"{kind}_{role}"
    if record.get(key) is None:
        record[key] = value


def _absorb(
    payload: dict[str, Any],
    records: dict[str, dict[str, Any]],
    only: str | None = None,
) -> set[str]:
    """把一批 Wind 回传的数据块吸收进 `records`。

    功能：逐块取列名与行，按 `code=str(row[0]).split('.')` 归一代码；`name` 取行内
        第 2 列；`only` 给定时只收该只（单只重试用）。
    参数：
        payload: 解析后的 Wind 返回字典。
        records: 代码 → 原始字段（就地写入）。
        only: 只收这一只代码；None 表示全收。
    返回：
        本批命中的代码集合。
    异常：无。
    副作用：就地修改 `records`。
    """
    got: set[str] = set()
    data = payload.get("data") or {}
    blocks = data.get("data") if isinstance(data, dict) else None
    for block in list(blocks or []):
        if not isinstance(block, dict):
            continue
        names = [
            str(item.get("name") or "")
            for item in list(block.get("columns") or [])
            if isinstance(item, dict)
        ]
        for row in list(block.get("rows") or []):
            if not isinstance(row, list) or not row:
                continue
            code = str(row[0]).split(".")[0]
            if only is not None and code != only:
                continue
            record = records.setdefault(code, {"code": code})
            for column_name, value in zip(names, row, strict=False):
                classified = _classify_column(column_name)
                if classified is None:
                    continue
                _store_value(record, classified[0], classified[1], value)
            if record.get("name") is None and len(row) > 1:
                record["name"] = row[1]
            got.add(code)
    return got


def _pct_question(codes: list[str], day: date) -> str:
    """拼一只批次的 Wind 基本面问句（BOT 既有措辞）。

    功能：代码补 `.SH`/`.SZ` 后缀后逗号拼接，附目标日与四项字段。
    参数：
        codes: 6 位代码列表。
        day: 目标交易日。
    返回：
        问句文本。
    异常：无。
    副作用：无。
    """
    from stockgroup.data import wind as wind_mod

    joined = ",".join(wind_mod._wind_code(code) for code in codes)
    return f"查询{joined} 于{day.isoformat()}的市盈率、市净率、市销率近5年分位数及股息率TTM"


def fetch_wind_pct(codes: list[str], day: date) -> _WindPctFetch:
    """向 Wind 逐批取名单内个股的序号/最大序号与股息率。

    功能：凭据/握手不可用 → `wind_unavailable`；单批异常或坏响应里命中额度特征词
        → `wind_quota_exhausted` 并立即停止；其余取数异常（非额度类）抛
        `GateFailure`（退 2）。已取到的批次保留，缺失由上层留空并登记缺口。

    参数：
        codes: 名单内 6 位代码（按名单序）。
        day: 目标交易日。

    返回：
        `_WindPctFetch`。

    异常：
        `GateFailure`: 非额度类的取数失败。

    副作用：发起 HTTPS 请求；读取 Wind 凭据文件（只读）。
    """
    from stockgroup.data import wind as wind_mod

    try:
        url, token = wind_mod._load_credentials()
        client = wind_mod._McpClient(url, token)
    except (RuntimeError, OSError) as err:
        detail = f"Wind 凭据/握手不可用（{type(err).__name__}）：{str(err)[:120]}"
        return _WindPctFetch({}, "wind_unavailable", False, detail)
    records: dict[str, dict[str, Any]] = {}
    for start in range(0, len(codes), WIND_PCT_BATCH):
        chunk = codes[start : start + WIND_PCT_BATCH]
        batch_no = start // WIND_PCT_BATCH + 1
        try:
            text = client.call_tool(
                "get_stock_fundamentals", {"question": _pct_question(chunk, day)}
            )
            payload = _parse_payload(text)
        except (RuntimeError, TypeError, ValueError, OSError) as err:
            message = str(err)
            if _is_quota_error(message):
                return _WindPctFetch(
                    records, "wind_quota_exhausted", False, message[:160]
                )
            raise GateFailure(
                f"Wind 名单分位取数失败（第 {batch_no} 批，{type(err).__name__}）：{message[:160]}"
            ) from err
        error = payload.get("error")
        if error:
            message = json.dumps(error, ensure_ascii=False)[:160]
            if _is_quota_error(message):
                return _WindPctFetch(records, "wind_quota_exhausted", False, message)
            raise GateFailure(f"Wind 名单分位取数失败（第 {batch_no} 批）：{message}")
        _absorb(payload, records)
    return _WindPctFetch(records, None, True, "")


def _pct_text(seq: object, max_seq: object) -> str:
    """按唯一口径算分位文本（四位小数、保留尾零）。

    功能：`(seq-1)/(max-1)*100`，`quantize(0.0001, ROUND_HALF_UP)` 后按定点格式
        输出；`seq` 空或 `max<=1` 返回空串；`seq==1` 得 `0.0000`（有效值）。
    参数：
        seq: Wind 回传的序号（可为 None/空串）。
        max_seq: Wind 回传的最大序号（即窗口天数）。
    返回：
        四位小数文本或空串。
    异常：无。
    副作用：无。
    """
    seq_value = to_decimal(seq)
    max_value = to_decimal(max_seq)
    if seq_value is None or max_value is None or max_value <= 1:
        return ""
    value = (seq_value - 1) * Decimal(100) / (max_value - 1)
    return format(value.quantize(PCT_QUANTUM, rounding=ROUND_HALF_UP), "f")


def _row_for(code: str, record: dict[str, Any] | None, day: date) -> dict[str, str]:
    """组装一只名单内个股的 15 列行。

    功能：取不到记录或分位条件不满足时相应列留空；`as_of`=`src` 目标日，
        `window` 固定「近5年」，PE/PB/PS 为倍（4 位去尾零），窗口天数取最大序号。
    参数：
        code: 6 位代码。
        record: 该只 Wind 原始字段；None 表示完全没取到。
        day: 目标交易日。
    返回：
        列名 → 文本的行字典。
    异常：无。
    副作用：无。
    """
    data: dict[str, Any] = record or {}
    return {
        "code": code,
        "name": str(data.get("name") or ""),
        "pe_pct_5y": _pct_text(data.get("pe_seq"), data.get("pe_max")),
        "pb_pct_5y": _pct_text(data.get("pb_seq"), data.get("pb_max")),
        "ps_pct_5y": _pct_text(data.get("ps_seq"), data.get("ps_max")),
        "dv_ratio": decimal_text(data.get("dv"), places=4),
        "as_of": day.isoformat(),
        "src": PCT_SRC_TEMPLATE.format(day=day.isoformat()),
        "window": PCT_WINDOW_LABEL,
        "pe_ttm": decimal_text(data.get("pe"), places=4),
        "pb": decimal_text(data.get("pb"), places=4),
        "ps_ttm": decimal_text(data.get("ps"), places=4),
        "pe_window_days": int_text(data.get("pe_max")),
        "pb_window_days": int_text(data.get("pb_max")),
        "ps_window_days": int_text(data.get("ps_max")),
    }


def _window_text(rows: list[dict[str, str]]) -> str:
    """拼 checks.window 的窗口长度说明。

    功能：收集三列窗口天数（去空、整数化、升序去重）后按契约措辞写出种数与清单。
    参数：
        rows: 已组装的行。
    返回：
        `近5年；每只窗口天数见 *_window_days（即 Wind 回传的最大序号），本次共 k 种窗口长度：[...]`。
    异常：无。
    副作用：无。
    """
    lengths: set[int] = set()
    for row in rows:
        for column in ("pe_window_days", "pb_window_days", "ps_window_days"):
            value = to_decimal(row.get(column))
            if value is not None:
                lengths.add(int(value))
    ordered = sorted(lengths)
    listing = "[" + ", ".join(str(item) for item in ordered) + "]"
    return (
        "近5年；每只窗口天数见 *_window_days（即 Wind 回传的最大序号），"
        f"本次共 {len(ordered)} 种窗口长度：{listing}"
    )


def _build_checks(
    request: watchlist_a.WatchlistRequest,
    rows: list[dict[str, str]],
    stop_reason: str | None,
    wind_available: bool,
) -> dict[str, object]:
    """组装 pct_watchlist 的 checks（必填字段齐全，断言 filled+missing==requested）。

    功能：按行现数 filled/missing/per_col_filled/dv_blank/window；写死逐字口径串
        `unit_normalized`、`unit_note`、`cross_day_note`；一并带出名单解析计数。
    参数：
        request: 名单解析结果。
        rows: 已组装的行（行序=名单序）。
        stop_reason: `None` / `wind_quota_exhausted` / `wind_unavailable` / `no_request_file`。
        wind_available: Wind 是否可用。
    返回：
        checks 字典。
    异常：无。
    副作用：无。
    """
    requested = len(rows)
    pct_columns = ("pe_pct_5y", "pb_pct_5y", "ps_pct_5y")
    missing_codes = [
        row["code"]
        for row in rows
        if all(not str(row.get(column) or "").strip() for column in pct_columns)
    ]
    filled = requested - len(missing_codes)
    dv_blank_codes = [
        row["code"] for row in rows if not str(row.get("dv_ratio") or "").strip()
    ]
    per_col = {
        column: sum(1 for row in rows if str(row.get(column) or "").strip())
        for column in PCT_FILLED_COLUMNS
    }
    return {
        "requested": requested,
        "filled": filled,
        "missing": len(missing_codes),
        "missing_codes": missing_codes,
        "per_col_filled": per_col,
        "stop_reason": stop_reason,
        "unit_normalized": (
            "分位由 Wind 回传序号/最大序号本地算 (seq-1)/(max-1)*100，不用回传分位数值"
        ),
        "window": _window_text(rows),
        "unit_note": "pe_ttm/pb/ps_ttm 为倍；dv_ratio 为百分数；*_pct_5y 为百分数（0~100）",
        "dv_blank": {
            "count": len(dv_blank_codes),
            "codes": dv_blank_codes,
            "reason": "Wind 该股股息率TTM 返回 null（不分红或无 TTM 分红），非抓取失败",
        },
        "cross_day_comparable": False,
        "cross_day_note": (
            "Wind 分位逐日随序号与最大序号平移，不可跨日混比；"
            "与 pct_local_*（东财本地名次法）口径不同，亦不可混比"
        ),
        "list_request_file": request.file_rel,
        "request_readonly": True,
        "wind_available": wind_available,
        "row_order": "request",
        "invalid_lines": request.invalid_lines,
        "duplicates": request.duplicates,
        "truncated": request.truncated,
    }


def _append_request_gaps(
    request: watchlist_a.WatchlistRequest,
    gaps: list[dict[str, str]],
    day: date,
) -> None:
    """按名单解析结果登记「截断」与「无名单」两类缺口。

    功能：去重后超过硬上限 → 1 条 `REQUEST_CAP`（含「超硬上限 40，按文件序保留前 40」）；
        文件缺失或 0 合法行 → 1 条 `REQ_FILE`（缺失时措辞照契约逐字）。
    参数：
        request: 名单解析结果。
        gaps: 缺口列表（就地追加）。
        day: 目标交易日。
    返回：无。
    异常：无。
    副作用：就地修改 `gaps`。
    """
    cap = config.PCT_WATCHLIST_CAP
    if request.truncated:
        gaps.append(
            {
                "code": f"ALL({request.raw})",
                "field": "REQUEST_CAP",
                "error": f"名单去重后 {request.raw} 只超硬上限 {cap}，按文件序保留前 {cap} 只",
            }
        )
    if request.codes:
        return
    if not request.exists:
        relative = f"{watchlist_a.REQUEST_REL_PREFIX}/{request.file_name}"
        gaps.append(
            {
                "code": "ALL(0)",
                "field": "REQ_FILE",
                "error": f"无名单请求：{relative} 不存在，按空集落盘（Q-4）",
            }
        )
        return
    relative = request.file_rel or request.file_name
    gaps.append(
        {
            "code": "ALL(0)",
            "field": "REQ_FILE",
            "error": f"名单请求文件 {relative} 存在但 0 合法行，按空集落盘（Q-4）",
        }
    )


def _append_missing_gaps(
    rows: list[dict[str, str]],
    gaps: list[dict[str, str]],
    stop_reason: str | None,
) -> None:
    """给分位全空的个股逐只登记缺口（整源失败时不重复点名）。

    功能：`stop_reason` 为 None 时，三项分位全空的每只补 1 条中文原因缺口；
        整源失败已有 1 条聚缺口，不再逐只重复。
    参数：
        rows: 已组装的行。
        gaps: 缺口列表（就地追加）。
        stop_reason: 本份停止原因。
    返回：无。
    异常：无。
    副作用：就地修改 `gaps`。
    """
    if stop_reason is not None:
        return
    for row in rows:
        pct_columns = ("pe_pct_5y", "pb_pct_5y", "ps_pct_5y")
        if any(str(row.get(column) or "").strip() for column in pct_columns):
            continue
        gaps.append(
            {
                "code": row["code"],
                "field": _MISSING_FIELDS,
                "error": "Wind get_stock_fundamentals 未返回该股序号/最大序号，未取到；不猜不补",
            }
        )


def load_pct_watchlist(
    out_root: Path,
    day: date,
) -> tuple[list[dict[str, str]], dict[str, object], list[dict[str, str]]]:
    """构建 pct_watchlist 当日份（15 列）。

    功能：读名单请求（只读）→ 名单有代码才调 Wind → 逐只本地算分位组装行 →
        组装 checks → 登记缺口（无名单 / 截断 / 整源失败 / 逐只缺）。

    参数：
        out_root: build-hub 输出根（名单请求固定在其下 `名单请求/`）。
        day: 目标交易日。

    返回：
        `(rows, checks, gaps)`。

    异常：
        `GateFailure`: Wind 非额度类取数失败（退出码 2）。
        `OSError`: 名单请求文件读失败。

    副作用：发起 HTTPS 请求（名单非空时）；读 Wind 凭据文件；不动 `out_root` 的名单文件。
    """
    request = watchlist_a.read_request(out_root, day)
    gaps: list[dict[str, str]] = []
    _append_request_gaps(request, gaps, day)
    if not request.codes:
        stop_reason = "no_request_file" if not request.exists else None
        checks = _build_checks(request, [], stop_reason, False)
        return [], checks, gaps
    fetched = fetch_wind_pct(list(request.codes), day)
    if fetched.stop_reason is not None:
        gaps.append(
            {
                "code": f"ALL({len(request.codes)})",
                "field": _ALL_FIELDS,
                "error": (
                    f"Wind 名单分位取数停止（stop_reason={fetched.stop_reason}）："
                    f"{fetched.detail}；分位留空，不补 0、不回退旧表"
                ),
            }
        )
    rows = [_row_for(code, fetched.records.get(code), day) for code in request.codes]
    _append_missing_gaps(rows, gaps, fetched.stop_reason)
    checks = _build_checks(request, rows, fetched.stop_reason, fetched.wind_available)
    return rows, checks, gaps
