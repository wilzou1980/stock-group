"""`snapshot` 数据集的取数与计算：腾讯 qt 全 16 列 + Wind 五列首发。

功能：
    按 BOT `build_baseline.py`（12-22 口径）复刻当日收盘快照：
    - 当日归档优先（2026-12-25 起）：`<src>/quotes_latest.csv` 存在时，八列
      （name + last/prev_close/open/high/low/vol/amplitude）优先取该归档——它是
      collect 在当日落盘的行情档，与 kline 同源；归档缺列/缺代码才回源实时；
    - 腾讯 `qt.gtimg.cn` 一次取全 16 列（name/last/prev_close/open/high/low/
      vol(手×100)/amount/float_mv/total_mv/pb/turnover_rate/vol_ratio/amplitude）；
    - Wind 首发白名单五列纯价格（last/prev_close/open/high/low），Wind 某只某列
      为空 → 逐列退回腾讯该列，并登记 `tencent_fallback_detail`；
    - 其余列（含 amount/turnover_rate/vol_ratio/amplitude/float_mv/total_mv/pb）
      恒取腾讯原值；归档只供 name/last/prev_close/open/high/low/vol/amplitude 八列，
      回源时 Wind 五列价格仍首发、腾讯兜底（整行除价格列外同源）；
    - 停牌判定：`last` 空/0 或 `vol` 空/0 → `is_suspended="1"`；
    - 行序按 `code` 升序（与 BOT 同日份一致）。

参数：无（模块只定义函数）。
返回：无。
异常：`ContractError`（列契约不符）、`DataMissingError`（源 CSV 缺失）。
副作用：发起 HTTPS 请求；读取 Wind 凭据文件（只读）；不写任何文件。

依据：`docs/架构/派生层生产设计_20261223.md` §3.1 行 4、§3.2、§4；
      BOT `数据整理员/data/build_baseline.py`（2026-12-22 版）。
"""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

from stockgroup.data import contracts, csvio
from stockgroup.data.net import http_get

if TYPE_CHECKING:
    from datetime import date
    from pathlib import Path

# 本模块产出的列契约（新形态 18 列 = 旧 16 列 + outer_vol、inner_vol）
# 逐日写盘列集由 `contracts.snapshot_columns_for(day)` 按目标日裁决
SNAPSHOT_OUT_COLUMNS: tuple[str, ...] = contracts.SNAPSHOT_COLUMNS_EXTENDED

# 本数据集来源说明（写进 meta.source）
SNAPSHOT_SOURCE: str = (
    "当日归档行情优先（<src>/quotes_latest.csv 八列，缺则回源）；"
    "回源时 Wind MCP 首发（白名单 5 列纯价格 last/prev_close/open/high/low）；"
    "腾讯 qt.gtimg.cn 兜底并保留 vol/amount/total_mv/amplitude/turnover_rate/"
    "vol_ratio/float_mv/pb/name 原值，整行除五列价格外同源（2026-12-04 起）"
)

# 本数据集口径注记（写进 meta.note；2027-01-04 之前用这一份）
SNAPSHOT_NOTE: str = (
    "16 列；Wind 五列价格首发、缺列逐字段退腾讯；其余列恒腾讯原值；"
    "vol 为腾讯原始手数×100（股）；amount 万元；市值亿元；"
    "停牌判 last/vol 空或 0"
)

# 新形态（2027-01-04 起，18 列）口径注记（写进 meta.note）
SNAPSHOT_NOTE_EXTENDED: str = (
    "18 列 = 旧 16 列 + 末尾 outer_vol、inner_vol（2027-01-04 起生效）；"
    "Wind 五列价格首发、缺列逐字段退腾讯；其余列恒腾讯原值；"
    "vol 为腾讯原始手数×100（股）；amount 万元；市值亿元；"
    "停牌判 last/vol 空或 0；"
    "outer_vol/inner_vol 取腾讯 qt.gtimg 同一次请求 f7=外盘/f8=内盘（手×100 转股），"
    "0 为真值保留、取不到（空或非数值）写空串、停牌行两列为空"
)

# 新形态（2027-01-04 起）来源说明（写进 meta.source）
SNAPSHOT_SOURCE_EXTENDED: str = (
    SNAPSHOT_SOURCE
    + "；outer_vol/inner_vol 恒取腾讯 qt.gtimg f7/f8（手×100 转股），2027-01-04 起生效"
)

# 由腾讯合并循环逐列填写的值列（显式列清单，不再用切片）
# 为什么必须显式：旧写法 [2:-1] 会在末尾新增两列后把 is_suspended 卷进取数循环
SNAPSHOT_VALUE_COLS: tuple[str, ...] = (
    "last",
    "prev_close",
    "open",
    "high",
    "low",
    "vol",
    "amount",
    "turnover_rate",
    "vol_ratio",
    "amplitude",
    "float_mv",
    "total_mv",
    "pb",
)

# 腾讯字段里需要手→股（×100）的列：成交量、外盘、内盘
LOT_TO_SHARE_COLS: tuple[str, ...] = ("vol", "outer_vol", "inner_vol")

# 外盘/内盘两列在腾讯响应里的字段来源说明（写进 meta.checks.outer_inner_source）
OUTER_INNER_SOURCE: str = (
    "腾讯 qt 同一次请求 fl[7]=外盘 / fl[8]=内盘（手×100），2027-01-04 起生效"
)

# 腾讯快照字段下标（逐字取自 BOT build_baseline.py，少一个都会读到别的列）
_TX_INDEX: dict[str, int] = {
    "name": 1,
    "code": 2,
    "last": 3,
    "prev_close": 4,
    "open": 5,
    "vol": 6,
    "outer_vol": 7,
    "inner_vol": 8,
    "high": 33,
    "low": 34,
    "amount": 37,
    "turnover_rate": 38,
    "amplitude": 43,
    "float_mv": 44,
    "total_mv": 45,
    "pb": 46,
    "vol_ratio": 49,
}

# Wind 首发白名单五列（与 wind.fetch_wind_quotes 的 WIND_COLS 同源）
WIND_FIRST_COLS: tuple[str, ...] = ("last", "prev_close", "open", "high", "low")

# 当日归档优先列：归档八列 = name + 本元组七列（name 在 _load_archive_quotes 里
# 与价格列同批取，故不列进本元组）；其余六列（amount/float_mv/total_mv/pb/
# turnover_rate/vol_ratio）归档本来就没有，恒取腾讯
ARCHIVE_FIRST_COLS: tuple[str, ...] = (
    "last",
    "prev_close",
    "open",
    "high",
    "low",
    "vol",
    "amplitude",
)

# 归档价与实时价差阈值（百分点）：超过即记冲突明细，供核查「归档是否当日档」
ARCHIVE_CONFLICT_PCT: Decimal = Decimal("0.5")

# 腾讯保留列（除五列价格外的其余列恒取腾讯；旧形态 16 列时写进 meta.checks）
TENCENT_KEEP_COLS: tuple[str, ...] = (
    "code",
    "name",
    "vol",
    "amount",
    "total_mv",
    "amplitude",
    "turnover_rate",
    "vol_ratio",
    "float_mv",
    "pb",
)

# 新形态（2027-01-04 起）的腾讯保留列：加外盘/内盘两列（恒腾讯，不来自归档与 Wind）
TENCENT_KEEP_COLS_EXTENDED: tuple[str, ...] = TENCENT_KEEP_COLS + (
    "outer_vol",
    "inner_vol",
)

# 腾讯批量行情地址前缀（明文 HTTP 80 端口，与 fetch_quote 同源）
_TX_BASE: str = "http://qt.gtimg.cn/q="

# 单批只数（与 BOT 一致：60 只）
_TX_BATCH: int = 60

# Wind 单批只数（与 wind.WIND_BATCH 一致：150 只）
_WIND_BATCH: int = 150

# Wind 五列请求字段串与中文→内部列名映射
_WIND_IDX: str = "最新成交价,前收盘价,今日开盘价,今日最高价,今日最低价"
_WIND_IDX_NAMES: tuple[str, ...] = (
    "最新成交价",
    "前收盘价",
    "今日开盘价",
    "今日最高价",
    "今日最低价",
)
_WIND_NAME_MAP: dict[str, str] = {
    "最新成交价": "last",
    "前收盘价": "prev_close",
    "今日开盘价": "open",
    "今日最高价": "high",
    "今日最低价": "low",
}


def _fnum(raw: str) -> str:
    """把腾讯原始文本转成规范十进制文本；转不了返回空串。

    功能：等价 BOT `fnum()`：能解析则返回十进制文本，失败（空串、`--` 等）返回
        空串。空值不补 0，避免「缺口」与「真零」混淆。与 BOT 的差异只有写法：
        BOT 用 `str(float(x))`（如 `1519200.0`），这里用 `Decimal` 的定点格式
        （如 `1519200`），**不出现科学计数法**（`normalize()` 会把 330 变成
        `3.3E+2`，实测踩过），数值相等且下游 `float()` 解析一致。

    参数：
        raw: 原始字段文本。

    返回：
        十进制文本或空串。

    异常：无（`InvalidOperation`/`ValueError` 已捕获）。

    副作用：无。
    """
    text = str(raw).strip()
    if text == "":
        return ""
    try:
        value = Decimal(text)
    except (InvalidOperation, ValueError):
        return ""
    if not value.is_finite():
        return ""
    plain = format(value.normalize(), "f")
    return "0" if plain in {"-0", "-0.0"} else plain


def _tx_prefix(code: str) -> str:
    """把 6 位代码转成腾讯带前缀代码。

    功能：与 `fetch.tx_prefix` 一致：`6`/`5` 开头 → `sh`，其余 → `sz`；
        北交所代码已在 universe 剔除，不会走到这里。

    参数：
        code: 6 位证券代码。

    返回：
        带 `sh`/`sz` 前缀的代码。

    异常：无。

    副作用：无。
    """
    return ("sh" if code[0] in "65" else "sz") + code


def _parse_tx_lines(text: str, quotes: dict[str, dict[str, str]]) -> None:
    """解析腾讯行情文本并填进 quotes 字典。

    功能：逐行按 `~` 切分，字段不足 50 的跳过；`code` 取第 3 段，
        其余字段按 `_TX_INDEX` 下标取值；`vol` 为手×100（股）。

    参数：
        text: 腾讯行情原始响应文本。
        quotes: 输出字典（就地修改）。

    返回：无。

    异常：无（下标越界时跳过该行）。

    副作用：无。
    """
    for line in text.strip().split("\n"):
        if "~" not in line:
            continue
        fields = line.split("~")
        if len(fields) < 50:
            continue
        code = fields[_TX_INDEX["code"]]
        record: dict[str, str] = {"code": code}
        for key, index in _TX_INDEX.items():
            if key == "code":
                continue
            raw = fields[index] if index < len(fields) else ""
            if key in LOT_TO_SHARE_COLS:
                raw_text = _fnum(raw)
                record[key] = str(Decimal(raw_text) * Decimal(100)) if raw_text else ""
            else:
                record[key] = raw.strip()
        quotes[code] = record


def fetch_tencent_full(codes: list[str]) -> dict[str, dict[str, str]]:
    """批量取腾讯行情全 16 列原文。

    功能：按 60 只/批请求 `qt.gtimg.cn`，解析 `~` 分隔字段，产出
        `{code: {name,last,prev_close,open,high,low,vol,amount,turnover_rate,
        vol_ratio,amplitude,float_mv,total_mv,pb}}`。`vol` 统一乘 100（股）。
        单批失败跳过（该批代码由调用方登记缺口，与 BOT 同口径）。

    参数：
        codes: 6 位代码列表。

    返回：
        `{code: 字段文本字典}`；取不到的代码不在字典中。

    异常：无（HTTP 失败吞掉，由调用方登记缺口）。

    副作用：发起若干次 HTTPS 请求。
    """
    quotes: dict[str, dict[str, str]] = {}
    for offset in range(0, len(codes), _TX_BATCH):
        chunk = codes[offset : offset + _TX_BATCH]
        url = _TX_BASE + ",".join(_tx_prefix(code) for code in chunk)
        try:
            text = http_get(url, encoding="gb18030")
        except OSError:
            continue
        _parse_tx_lines(text, quotes)
    return quotes


def _wind_fetch_rows(
    client: object,
    parts: list[list[str]],
) -> list[list[object]] | None:
    """调 Wind 取一批白名单五列，返回 rows；任一分组失败返回 None。

    功能：BOT 的降批重试逻辑由调用方在外层按 (150,100,50) 控制；
        本函数只负责一轮请求并把各分组 rows 拼起来。

    参数：
        client: 已握手的 Wind MCP 客户端（`wind._McpClient`）。
        parts: 本次轮次按批大小切好的 Wind 代码分组。

    返回：
        rows 列表；请求出错返回 None。

    异常：无（异常折算成 None）。

    副作用：发起若干次 HTTPS 请求。
    """
    acc: list[list[object]] = []
    for part in parts:
        try:
            text = client.call_tool(  # type: ignore[attr-defined]
                "get_stock_price_indicators",
                {"windcode": ",".join(part), "indexes": _WIND_IDX},
            )
            payload = json.loads(text)
            if payload.get("error"):
                return None
            data = payload.get("data") or {}
            acc.extend(list(data.get("rows") or []))
        except (RuntimeError, ValueError, OSError):
            return None
    return acc


def fetch_snapshot_wind(codes: list[str]) -> dict[str, dict[str, str]]:
    """Wind 首发：150 只/批取白名单 5 列价格原值。

    功能：与 BOT `fetch_snapshot_wind` 同口径：150 只/批，整批失败降 100/50
        重试；返回 code→五列字典。整码未返回的代码不进结果，由调用方逐列退
        腾讯。

    参数：
        codes: 6 位代码列表。

    返回：
        `{code: {last,prev_close,open,high,low}}`。

    异常：无（整个 Wind 不可用时返回空字典，由调用方逐列退腾讯）。

    副作用：发起若干次 HTTPS 请求；读取 Wind 凭据文件（只读）。
    """
    from stockgroup.data import wind as wind_mod

    try:
        url, token = wind_mod._load_credentials()
        client = wind_mod._McpClient(url, token)
    except (RuntimeError, OSError):
        return {}
    out: dict[str, dict[str, str]] = {}
    for i in range(0, len(codes), _WIND_BATCH):
        sub = [wind_mod._wind_code(code) for code in codes[i : i + _WIND_BATCH]]
        rows: list[list[object]] | None = None
        for batch_size in (_WIND_BATCH, 100, 50):
            parts = [sub[k : k + batch_size] for k in range(0, len(sub), batch_size)]
            rows = _wind_fetch_rows(client, parts)
            if rows is not None:
                break
        if rows is None:
            continue
        for row in rows:
            wind_code = str(row[-1]) if row else ""
            code = wind_code.split(".")[0]
            values: dict[str, str] = {}
            for name, value in zip(_WIND_IDX_NAMES, row[:-1]):
                values[_WIND_NAME_MAP[name]] = (
                    "" if value is None else str(value).strip()
                )
            out[code] = values
    return out


def _wind_value(raw: str) -> str:
    """Wind 单元格值规范化：空返回空串，数值返回十进制文本。

    参数：
        raw: Wind 单元格原值文本。

    返回：
        规范化文本或空串。

    异常：无。

    副作用：无。
    """
    if raw is None or str(raw).strip() == "":
        return ""
    return _fnum(str(raw))


def _fill_outer_inner(
    record: dict[str, str],
    local: dict[str, str],
    code: str,
    gaps: list[dict[str, str]],
) -> None:
    """给新形态行填 outer_vol / inner_vol 两列（停牌行强制空串）。

    功能：取同一次腾讯请求已解析好的 f7（外盘）/ f8（内盘），解析时已
        ×100 转股。0 是真值保留为 `"0"`；停牌行（`is_suspended=1`）两列
        一律空串；非停牌缺值（空串/非数值）也写空串并逐列登记 gap（不判失败）。
        调用方须保证 `record` 已写好 `is_suspended`。

    参数：
        record: 正在构建的行字典（就地修改）。
        local: 该代码的腾讯字段字典（可为空字典）。
        code: 证券代码。
        gaps: 缺口列表（就地追加）。

    返回：无。

    异常：无。

    副作用：修改 `record` 与 `gaps`。
    """
    if record.get("is_suspended") == "1":
        record["outer_vol"] = ""
        record["inner_vol"] = ""
        return
    for column in contracts.SNAPSHOT_OUTER_INNER_COLUMNS:
        value = _fnum(local.get(column, ""))
        record[column] = value
        if value == "":
            gaps.append(
                {
                    "code": code,
                    "field": column,
                    "error": "腾讯 qt 外盘/内盘字段缺失（空或非数值），留空未填 0",
                }
            )


def _is_suspended(last: str, vol: str) -> str:
    """按 last/vol 判停牌标记。

    功能：`last` 空或 0，或 `vol` 空或 0 → `"1"`，否则 `"0"`。

    参数：
        last: 最新价文本。
        vol: 成交量文本（手×100）。

    返回：
        `"1"` 或 `"0"`。

    异常：无。

    副作用：无。
    """
    if last in ("", None) or vol in ("", None):
        return "1"
    try:
        return "1" if (Decimal(str(last)) == 0 or Decimal(str(vol)) == 0) else "0"
    except (InvalidOperation, ValueError):
        return "1"


def _pct_diff_exceeds(left: str, right: str, limit: Decimal) -> bool:
    """判两个价格文本的相对差是否超过阈值（百分点）。

    功能：`|left-right| / right * 100 > limit`；任一侧解析失败或 right 为 0
        视为「不可比」，返回 False（不把解析失败误报成冲突）。

    参数：
        left: 待比价格文本（归档侧）。
        right: 基准价格文本（实时侧）。
        limit: 阈值，百分点（如 `Decimal("0.5")`）。

    返回：
        是否超阈值。

    异常：无（`InvalidOperation`/`ValueError` 已捕获）。

    副作用：无。
    """
    try:
        left_value = Decimal(str(left))
        right_value = Decimal(str(right))
    except (InvalidOperation, ValueError):
        return False
    if right_value == 0 or not left_value.is_finite() or not right_value.is_finite():
        return False
    return abs(left_value - right_value) / abs(right_value) * 100 > limit


def _load_archive_quotes(src_root: Path) -> dict[str, dict[str, str]]:
    """读 `<src>/quotes_latest.csv` 当日归档行情（八列）；文件不存在返回空表。

    功能：归档是 collect 在当日落盘的行情档（与 kline 同源），历史日回放用它
        才能与 `price_index` 对齐；文件缺失视为「无归档」，调用方回源实时。
        数值列统一过 `_fnum`，`name` 保持原文本。

    参数：
        src_root: 行情层输入根目录。

    返回：
        `{code: 八列行字典}`；文件不存在时为空字典。

    异常：
        `ContractError`: 文件在但表头与归档八列契约不符（不静默跳过，口径失真更难查）。

    副作用：只读 `<src>/quotes_latest.csv`。
    """
    path = src_root / "quotes_latest.csv"
    if not path.is_file():
        return {}
    rows = csvio.read_csv(path, contracts.QUOTES_LATEST_COLUMNS)
    archive: dict[str, dict[str, str]] = {}
    for row in rows:
        code = row.get("code", "").strip()
        if not code:
            continue
        record = {"name": row.get("name", "")}
        for column in contracts.QUOTES_LATEST_COLUMNS:
            if column in ("code", "name"):
                continue
            text = _fnum(row.get(column, ""))
            # 归档 vol 单位是手，契约要股：与腾讯解析同一换算（×100）
            if column == "vol" and text:
                record[column] = str(Decimal(text) * Decimal(100))
            else:
                record[column] = text
        archive[code] = record
    return archive


def load_snapshot(
    src_root: Path,
    day: date,
) -> tuple[list[dict[str, str]], dict[str, object], list[dict[str, str]]]:
    """从 `--src` 的 universe 取代码并构建 snapshot 当日份。

    功能：读 `<src>/universe.csv` 拿代码集合；腾讯全 16 列 + Wind 五列首发；
        `<src>/quotes_latest.csv` 存在时八列优先取当日归档；逐列合并（归档与
        Wind 都缺才退腾讯）、判停牌、记归档冲突明细、写缺口与 checks。

    参数：
        src_root: 行情层输入根目录。
        day: 目标交易日。

    返回：
        `(rows, checks, gaps)`：rows 按 code 升序的行字典列表；2027-01-04 起为
        18 列（旧 16 列 + 末尾 outer_vol/inner_vol），此前为 16 列（旧形态）。

    异常：
        `DataMissingError`: `universe.csv` 缺失。
        `ContractError`: 列契约不符。

    副作用：只读 `universe.csv`；发起 HTTPS 请求。
    """
    from stockgroup.errors import DataMissingError

    # 按目标日裁决是否写新形态（2027-01-04 起才追加外盘/内盘两列）
    extended = contracts.outer_inner_effective(day)
    universe_path = src_root / "universe.csv"
    if not universe_path.is_file():
        raise DataMissingError(f"--src 缺少 universe.csv：{universe_path}")
    universe_rows = csvio.read_csv(universe_path, contracts.UNIVERSE_COLUMNS)
    codes = sorted(row["code"] for row in universe_rows)
    names = {row["code"]: row["name"] for row in universe_rows}

    archive = _load_archive_quotes(src_root)

    tencent = fetch_tencent_full(codes)
    wind_quotes = fetch_snapshot_wind(codes)

    rows: list[dict[str, str]] = []
    gaps: list[dict[str, str]] = []
    wind_got = 0  # 五列价格整只都由 Wind 供上的只数（归档未覆盖时才可能计入）
    archive_used = 0  # 末价由当日归档供上的只数
    archive_missing: list[str] = []  # 归档里没有的代码
    archive_conflicts: list[dict[str, str]] = []  # 归档价与实时价差超阈值的代码
    tencent_fallback: list[dict[str, object]] = []
    missing: list[str] = []
    for code in codes:
        local = tencent.get(code) or {}
        remote = wind_quotes.get(code) or {}
        archived = archive.get(code) or {}
        record: dict[str, str] = {
            "code": code,
            "name": archived.get("name") or local.get("name") or names.get(code, ""),
        }
        fallback_cols: list[str] = []
        # 显式列清单（旧写法 [2:-1] 切片会把 is_suspended 卷进取数循环）
        for column in SNAPSHOT_VALUE_COLS:
            value = (
                _fnum(archived.get(column, "")) if column in ARCHIVE_FIRST_COLS else ""
            )
            if value == "" and column in WIND_FIRST_COLS:
                value = _wind_value(remote.get(column, ""))
            if value == "":
                value = _fnum(local.get(column, ""))
                if column in WIND_FIRST_COLS or column in ARCHIVE_FIRST_COLS:
                    fallback_cols.append(column)
            record[column] = value
        archive_last = _fnum(archived.get("last", ""))
        if archive_last:
            archive_used += 1
            live_last = _wind_value(remote.get("last", "")) or _fnum(
                local.get("last", "")
            )
            if live_last and _pct_diff_exceeds(
                archive_last, live_last, ARCHIVE_CONFLICT_PCT
            ):
                archive_conflicts.append(
                    {
                        "code": code,
                        "archive_last": archive_last,
                        "live_last": live_last,
                    }
                )
        else:
            archive_missing.append(code)
            wind_complete = all(
                _wind_value(remote.get(column, "")) for column in WIND_FIRST_COLS
            )
            if wind_complete and not fallback_cols:
                wind_got += 1
        if fallback_cols:
            tencent_fallback.append({"code": code, "cols": fallback_cols})
        record["is_suspended"] = _is_suspended(
            record.get("last", ""), record.get("vol", "")
        )
        if extended:
            # 新形态（2027-01-04 起）：末尾追加外盘/内盘两列（停牌行强制空串）
            _fill_outer_inner(record, local, code, gaps)
        if not local and not remote:
            missing.append(code)
            gaps.append(
                {
                    "code": code,
                    "field": "snapshot_all",
                    "error": "腾讯与 Wind 均未返回该代码的快照",
                }
            )
        rows.append(record)

    suspended = sum(1 for row in rows if row["is_suspended"] == "1")
    checks: dict[str, object] = {
        "wind_first_cols": list(WIND_FIRST_COLS),
        "tencent_keep_cols": list(
            TENCENT_KEEP_COLS_EXTENDED if extended else TENCENT_KEEP_COLS
        ),
        "archive_file": "quotes_latest.csv" if archive else "",
        "archive_rows": len(archive),
        "archive_used": archive_used,
        "archive_missing": len(archive_missing),
        "archive_conflict": len(archive_conflicts),
        "archive_conflict_detail": archive_conflicts[:100],
        "archive_conflict_pct": str(ARCHIVE_CONFLICT_PCT),
        "wind_got": wind_got,
        "tencent_fallback": len(tencent_fallback),
        "tencent_fallback_detail": tencent_fallback[:100],
        "fallback_reason": "当日归档与 Wind 均缺该列，或整码未返回，逐字段退腾讯",
        "requested": len(codes),
        "returned": len(rows),
        "missing": len(missing),
        "suspended": suspended,
    }
    if extended:
        # 新形态（2027-01-04 起）三项外盘/内盘校验键；旧形态不写，保历史 meta 逐字不变
        checks["outer_inner_cols"] = list(contracts.SNAPSHOT_OUTER_INNER_COLUMNS)
        checks["outer_inner_source"] = OUTER_INNER_SOURCE
        checks["outer_inner_empty"] = sum(
            1
            for row in rows
            if row.get("outer_vol", "") == "" or row.get("inner_vol", "") == ""
        )
    return rows, checks, gaps
