"""`audit` 数据集：名单内个股年报口径审计意见（沿用历史 + Wind 补取）。

功能：
    - 名单只读：同一份 `<输出根>/名单请求/pct_watchlist_<YYYYMMDD>.txt`（`watchlist_a`），
      行序 = 名单出现顺序，与 `pct_watchlist` 同序；
    - 取数顺序：① 沿用本仓库既有 `data/hub/事件/audit_<YYYYMMDD>.csv` 已覆盖的 code
      （`audit_type` 非空才算覆盖，不重取；同日及更晚份与 `audit_latest.csv` 不参与）；
      ② 未覆盖的走 Wind `get_stock_fundamentals` 补取「2025年审计意见类别与审计机构名称」；
      ③ 仍缺 → 该行 4 列留空（只留 code）并登记 1 条缺口；
    - `report_date` 固定年报口径 `2025-12-31`；
    - 额度耗尽不补值、不回退，`stop_reason=wind_quota_exhausted`；非额度类取数异常抛
      `GateFailure`（退 2）。

    依据：`csv-contracts.md` §3.6.2~§3.6.4；`docs/需求/需求_20261231_pct_watchlist与审计意见.md`
    A-06。

参数：无（模块只定义函数与数据类）。
返回：无。
异常：`GateFailure`（非额度类取数异常）。
副作用：发起 HTTPS 请求（仅未覆盖个股）；读 Wind 凭据文件（只读）；读既有 audit CSV
    与名单请求文件（只读）；不写任何文件。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from stockgroup import config
from stockgroup.data import contracts, csvio
from stockgroup.data.hubbuild.sources import watchlist_a
from stockgroup.errors import ContractError, GateFailure

if TYPE_CHECKING:
    from datetime import date

# 本模块产出的列契约（5 列）
AUDIT_OUT_COLUMNS: tuple[str, ...] = contracts.AUDIT_COLUMNS

# 本数据集来源说明（写进 meta.source）
AUDIT_SOURCE: str = (
    "年报口径（report_date=2025-12-31）；既有 audit_*.csv 沿用 + 未覆盖个股 Wind "
    "get_stock_fundamentals 补取；名单请求文件只读"
)

# 本数据集口径注记（写进 meta.note）
AUDIT_NOTE: str = (
    "审计意见年报口径固定 report_date=2025-12-31；行序=名单请求文件出现顺序；"
    "已覆盖 code 沿用不重取；仍缺留空并登记 gaps"
)

# 年报口径的固定报告日期
AUDIT_REPORT_DATE: str = "2025-12-31"

# checks.report_date 的逐字口径串
AUDIT_REPORT_DATE_NOTE: str = "2025-12-31（年报口径，非当日数据）"

# 事件子目录（名单请求与历史 audit CSV 都在派生层输出根下）
AUDIT_SUBDIR: str = "事件"

# 历史 audit CSV 文件名模式（只认 8 位日的当日份，排除 audit_latest.csv）
_HISTORY_PATTERN = re.compile(r"^audit_(\d{8})\.csv$")

# universe 当日份所在子目录（名称表的兜底来源之一）
_UNIVERSE_NAME_SUBDIR: str = "标的池"

# universe 当日份文件名模式（只认 8 位日的当日份，排除 universe_latest.csv）
_UNIVERSE_NAME_PATTERN = re.compile(r"^universe_(\d{8})\.csv$")

# Wind 补取的单批只数（BOT 既有实测：6 只/批）
WIND_AUDIT_BATCH: int = 6

# 判为「额度耗尽」的响应特征词
_QUOTA_MARKERS: tuple[str, ...] = ("额度", "quota", "exhaust", "套餐", "用完")

# Wind 审计问句模板（必须显式问年份，问「最新年报」会返回空）
AUDIT_QUESTION: str = "查询 {codes} 2025年审计意见类别与审计机构名称"

# filled/empty 与逐只缺口判空只看的三列（name 只是名称，取不到按 code 兜底，不参与判空）
AUDIT_CHECK_COLUMNS: tuple[str, ...] = ("audit_type", "audit_firm", "report_date")

# 逐只仍缺缺口的字段串
_MISSING_FIELDS: str = "audit_type/audit_firm"

# 整源额度耗尽缺口的字段串
_ALL_FIELDS: str = "audit_type/audit_firm/report_date"


class _WindAuditFetch:
    """一次 Wind 审计补取的结果与状态。

    功能：把「补取到哪几只、停在哪」带回上层，供组装行与登记缺口。
    参数：见各字段注释。
    返回：无。
    异常：无。
    副作用：无。
    """

    def __init__(
        self,
        records: dict[str, tuple[str, str]],
        stop_reason: str | None,
        wind_available: bool,
        detail: str,
    ) -> None:
        """保存补取结果与状态。

        功能：构造补取结果容器。
        参数：
            records: 6 位代码 → (审计意见类别, 审计机构)。
            stop_reason: 停止原因（None 表示全部尝试完成）。
            wind_available: Wind 是否可用。
            detail: 失败说明。
        返回：无。
        异常：无。
        副作用：无。
        """
        self.records = records  # 代码 → (审计意见类别, 审计机构)
        self.stop_reason = stop_reason  # 停止原因
        self.wind_available = wind_available  # Wind 是否可用
        self.detail = detail  # 失败说明


def _is_quota_error(text: str) -> bool:
    """判断响应文本是否属于 Wind 额度耗尽。

    功能：Wind 额度耗尽时回中文提示，按特征词识别。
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
    """解析 Wind 工具返回文本为字典（非 JSON 时带正文前 80 字）。

    功能：`json.loads` 失败时把正文前 80 字拼进 `ValueError`。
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


def _audit_question(codes: list[str]) -> str:
    """拼一个批次的 Wind 审计问句。

    功能：代码补 `.SH`/`.SZ` 后缀后逗号拼接，问 2025 年审计意见类别与审计机构。
    参数：
        codes: 6 位代码列表。
    返回：
        问句文本。
    异常：无。
    副作用：无。
    """
    from stockgroup.data import wind as wind_mod

    joined = ",".join(wind_mod._wind_code(code) for code in codes)
    return AUDIT_QUESTION.format(codes=joined)


def _absorb_audit(payload: dict[str, Any], records: dict[str, tuple[str, str]]) -> None:
    """把一批 Wind 审计回传吸收进 `records`（只收审计意见非空的只）。

    功能：逐块按列名找含「审计意见」与「审计机构」的列，逐行归一代码；
        `审计意见` 为空则该只不记（由上层按仍缺处理）。
    参数：
        payload: 解析后的 Wind 返回字典。
        records: 代码 → (审计意见类别, 审计机构)（就地写入）。
    返回：无。
    异常：无。
    副作用：就地修改 `records`。
    """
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
        type_index = next(
            (index for index, name in enumerate(names) if "审计意见" in name), None
        )
        firm_index = next(
            (index for index, name in enumerate(names) if "审计机构" in name), None
        )
        if type_index is None:
            continue
        for row in list(block.get("rows") or []):
            if not isinstance(row, list) or len(row) <= type_index:
                continue
            code = str(row[0]).split(".")[0]
            audit_type = str(row[type_index] or "").strip()
            if not audit_type:
                continue
            firm = ""
            if firm_index is not None and len(row) > firm_index:
                firm = str(row[firm_index] or "").strip()
            records[code] = (audit_type, firm)


def fetch_wind_audit(codes: list[str]) -> _WindAuditFetch:
    """向 Wind 逐批补取未覆盖个股的审计意见。

    功能：凭据/握手不可用 → `wind_unavailable`；单批异常或坏响应里命中额度特征词
        → `wind_quota_exhausted` 并立即停止；其余取数异常抛 `GateFailure`（退 2）。

    参数：
        codes: 未覆盖的 6 位代码。

    返回：
        `_WindAuditFetch`。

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
        return _WindAuditFetch({}, "wind_unavailable", False, detail)
    records: dict[str, tuple[str, str]] = {}
    for start in range(0, len(codes), WIND_AUDIT_BATCH):
        chunk = codes[start : start + WIND_AUDIT_BATCH]
        batch_no = start // WIND_AUDIT_BATCH + 1
        try:
            text = client.call_tool(
                "get_stock_fundamentals", {"question": _audit_question(chunk)}
            )
            payload = _parse_payload(text)
        except (RuntimeError, TypeError, ValueError, OSError) as err:
            message = str(err)
            if _is_quota_error(message):
                return _WindAuditFetch(
                    records, "wind_quota_exhausted", False, message[:160]
                )
            raise GateFailure(
                f"Wind 审计补取失败（第 {batch_no} 批，{type(err).__name__}）：{message[:160]}"
            ) from err
        error = payload.get("error")
        if error:
            message = json.dumps(error, ensure_ascii=False)[:160]
            if _is_quota_error(message):
                return _WindAuditFetch(records, "wind_quota_exhausted", False, message)
            raise GateFailure(f"Wind 审计补取失败（第 {batch_no} 批）：{message}")
        _absorb_audit(payload, records)
    return _WindAuditFetch(records, None, True, "")


def _load_history(
    out_root: Path, day: date
) -> tuple[dict[str, dict[str, str]], dict[str, str]]:
    """读既有 audit 当日份，建「已覆盖 code → 历史行」与「code → 名称」两张表。

    功能：日期早于目标日的 `audit_<YYYYMMDD>.csv` 按日期倒序读，`audit_type` 非空
        且尚未收录的 code 才收（新的份优先）；名称表取所有历史行的非空 name（含
        未覆盖行）供补取后兜底。
    参数：
        out_root: build-hub 输出根。
        day: 目标交易日。
    返回：
        `(covered, names)`。
    异常：无（缺文件/坏文件跳过）。
    副作用：只读既有 CSV。
    """
    event_dir = out_root / AUDIT_SUBDIR
    covered: dict[str, dict[str, str]] = {}
    names: dict[str, str] = {}
    candidates: list[tuple[str, Path]] = []
    if event_dir.is_dir():
        for entry in event_dir.iterdir():
            matched = _HISTORY_PATTERN.match(entry.name)
            if matched is None or not entry.is_file():
                continue
            if matched.group(1) >= day.strftime("%Y%m%d"):
                continue
            candidates.append((matched.group(1), entry))
    candidates.sort(key=lambda item: item[0], reverse=True)
    for _date_text, path in candidates:
        try:
            rows = csvio.read_csv(path, list(AUDIT_OUT_COLUMNS))
        except (OSError, ContractError):
            continue
        for row in rows:
            code = (row.get("code") or "").strip()
            if not code:
                continue
            if not names.get(code) and (row.get("name") or "").strip():
                names[code] = (row.get("name") or "").strip()
            audit_type = (row.get("audit_type") or "").strip()
            if audit_type and code not in covered:
                covered[code] = row
    return covered, names


def _load_universe_names(out_root: Path, day: date) -> dict[str, str]:
    """读当日及以前最近的 universe 当日份，建「code → 名称」兜底表。

    功能：audit 行的 `name` 为空时，除历史 audit 行外还可由 universe 名称表按
        code 补齐（需求 2027-01-02 §1 第二条）。日期不晚于目标日的
        `标的池/universe_<YYYYMMDD>.csv` 按日期倒序读，新的份优先，只收非空
        name，已收录的 code 不再被更早份覆盖。
    参数：
        out_root: build-hub 输出根。
        day: 目标交易日。
    返回：
        code → 名称的字典；无 universe 份或坏文件时为空字典。
    异常：无（缺文件/坏文件跳过）。
    副作用：只读既有 universe CSV。
    """
    pool_dir = out_root / _UNIVERSE_NAME_SUBDIR
    names: dict[str, str] = {}
    candidates: list[tuple[str, Path]] = []
    if pool_dir.is_dir():
        for entry in pool_dir.iterdir():
            matched = _UNIVERSE_NAME_PATTERN.match(entry.name)
            if matched is None or not entry.is_file():
                continue
            if matched.group(1) > day.strftime("%Y%m%d"):
                continue
            candidates.append((matched.group(1), entry))
    candidates.sort(key=lambda item: item[0], reverse=True)
    for _date_text, path in candidates:
        try:
            rows = csvio.read_csv(path, list(contracts.UNIVERSE_DAILY_COLUMNS))
        except (OSError, ContractError):
            continue
        for row in rows:
            code = (row.get("code") or "").strip()
            if code and not names.get(code) and (row.get("name") or "").strip():
                names[code] = (row.get("name") or "").strip()
    return names


def _audit_name(
    code: str, history: dict[str, str] | None, names: dict[str, str]
) -> str:
    """取一只个股的名称，取不到按 code 兜底。

    功能：历史行名称优先 → 名称表 → 仍为空用 `code`（event_audit.name 非空约束）。
    参数：
        code: 6 位代码。
        history: 历史行；None 表示未覆盖。
        names: 名称兜底表（含历史行名称）。
    返回：
        非空的名称文本。
    异常：无。
    副作用：无。
    """
    raw_name = (history.get("name") or "").strip() if history is not None else ""
    return raw_name or names.get(code, "").strip() or code


def _audit_row(
    code: str,
    history: dict[str, str] | None,
    wind: tuple[str, str] | None,
    names: dict[str, str],
) -> dict[str, str]:
    """组装一只名单内个股的审计 5 列行。

    功能：历史行优先（沿用不重取）；无历史则用 Wind 补取值；两者都无 → 审计三列留空
        只留 code；`report_date` 沿用历史值、缺失补年报口径固定日期；`name` 依次取
        历史行、名称表，仍取不到按 `code` 兜底（event_audit.name 非空约束，不阻断入库）。
    参数：
        code: 6 位代码。
        history: 历史行；None 表示未覆盖。
        wind: Wind 补取的 (审计意见类别, 审计机构)；None 表示未取到。
        names: 名称兜底表（含历史行名称）。
    返回：
        列名 → 文本的行字典。
    异常：无。
    副作用：无。
    """
    name = _audit_name(code, history, names)
    if history is not None:
        return {
            "code": code,
            "name": name,
            "audit_type": (history.get("audit_type") or "").strip(),
            "audit_firm": (history.get("audit_firm") or "").strip(),
            "report_date": (history.get("report_date") or AUDIT_REPORT_DATE).strip(),
        }
    if wind is not None:
        return {
            "code": code,
            "name": name,
            "audit_type": wind[0],
            "audit_firm": wind[1],
            "report_date": AUDIT_REPORT_DATE,
        }
    return {
        "code": code,
        "name": name,
        "audit_type": "",
        "audit_firm": "",
        "report_date": "",
    }


def _build_audit_checks(
    request: watchlist_a.WatchlistRequest,
    rows: list[dict[str, str]],
    history_count: int,
    wind_count: int,
    stop_reason: str | None,
    wind_available: bool,
) -> dict[str, object]:
    """组装 audit 的 checks（必填字段齐全，断言 filled+empty==list_rows）。

    功能：按行现数 filled/empty/empty_codes；带出名单解析计数与逐字 report_date。
    参数：
        request: 名单解析结果。
        rows: 已组装的行（行序=名单序）。
        history_count: 历史沿用只数。
        wind_count: Wind 补取只数。
        stop_reason: 停止原因。
        wind_available: Wind 是否可用。
    返回：
        checks 字典。
    异常：无。
    副作用：无。
    """
    list_rows = len(rows)
    empty_codes = [
        row["code"]
        for row in rows
        if not all(str(row.get(column) or "").strip() for column in AUDIT_CHECK_COLUMNS)
    ]
    filled = list_rows - len(empty_codes)
    return {
        "list_rows": list_rows,
        "list_source": request.file_name,
        "history": history_count,
        "wind": wind_count,
        "filled": filled,
        "empty": len(empty_codes),
        "empty_codes": empty_codes,
        "report_date": AUDIT_REPORT_DATE_NOTE,
        "requested": list_rows,
        "missing": len(empty_codes),
        "stop_reason": stop_reason,
        "row_order": "request",
        "request_readonly": True,
        "wind_available": wind_available,
        "list_request_file": request.file_rel,
        "invalid_lines": request.invalid_lines,
        "duplicates": request.duplicates,
        "truncated": request.truncated,
    }


def _append_audit_request_gaps(
    request: watchlist_a.WatchlistRequest,
    gaps: list[dict[str, str]],
) -> None:
    """按名单解析结果登记 audit 的「截断」与「无名单」缺口。

    功能：去重后超硬上限 → 1 条 `REQUEST_CAP`；文件缺失或 0 合法行 → 1 条 `REQ_FILE`。
    参数：
        request: 名单解析结果。
        gaps: 缺口列表（就地追加）。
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


def load_audit(
    out_root: Path,
    day: date,
) -> tuple[list[dict[str, str]], dict[str, object], list[dict[str, str]]]:
    """构建 audit 当日份（5 列）。

    功能：读名单请求（只读）→ 读历史 audit 建覆盖表 → 未覆盖的走 Wind 补取 →
        按名单序组装行 → 组装 checks → 登记缺口（无名单 / 截断 / 整源失败 / 逐只缺）。

    参数：
        out_root: build-hub 输出根（名单请求与历史份都在其下）。
        day: 目标交易日。

    返回：
        `(rows, checks, gaps)`。

    异常：
        `GateFailure`: Wind 非额度类补取失败（退出码 2）。

    副作用：发起 HTTPS 请求（存在未覆盖个股时）；读 Wind 凭据文件；读既有 audit CSV
        与名单请求文件（只读）；不写文件。
    """
    request = watchlist_a.read_request(out_root, day)
    gaps: list[dict[str, str]] = []
    _append_audit_request_gaps(request, gaps)
    if not request.codes:
        stop_reason = "no_request_file" if not request.exists else None
        checks = _build_audit_checks(request, [], 0, 0, stop_reason, False)
        return [], checks, gaps
    covered, names = _load_history(out_root, day)
    for code, name in _load_universe_names(out_root, day).items():
        if not names.get(code):
            names[code] = name
    uncovered = [code for code in request.codes if code not in covered]
    fetched = _WindAuditFetch({}, None, True, "")
    if uncovered:
        fetched = fetch_wind_audit(uncovered)
    if fetched.stop_reason is not None:
        gaps.append(
            {
                "code": f"ALL({len(request.codes)})",
                "field": _ALL_FIELDS,
                "error": (
                    f"Wind 审计补取停止（stop_reason={fetched.stop_reason}）："
                    f"{fetched.detail}；未取到的行留空，不猜不补"
                ),
            }
        )
    rows: list[dict[str, str]] = []
    history_count = 0
    wind_count = 0
    for code in request.codes:
        history_row = covered.get(code)
        wind_value = fetched.records.get(code)
        if history_row is not None:
            history_count += 1
        elif wind_value is not None:
            wind_count += 1
        rows.append(_audit_row(code, history_row, wind_value, names))
    _append_audit_missing_gaps(rows, gaps, fetched.stop_reason)
    checks = _build_audit_checks(
        request,
        rows,
        history_count,
        wind_count,
        fetched.stop_reason,
        fetched.wind_available,
    )
    return rows, checks, gaps


def _append_audit_missing_gaps(
    rows: list[dict[str, str]],
    gaps: list[dict[str, str]],
    stop_reason: str | None,
) -> None:
    """给审计意见仍缺的个股逐只登记缺口（整源失败时不重复点名）。

    功能：审计三列（`audit_type`/`audit_firm`/`report_date`）不全非空的行各补 1 条
        缺口（`name` 按 code 兜底，不参与判空）；`stop_reason` 非 None 时已有 1 条聚
        缺口，不再逐只重复。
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
        covered = all(
            str(row.get(column) or "").strip() for column in AUDIT_CHECK_COLUMNS
        )
        if covered:
            continue
        gaps.append(
            {
                "code": row["code"],
                "field": _MISSING_FIELDS,
                "error": "Wind 与历史表均无该股审计意见，未取到；不猜不补",
            }
        )
