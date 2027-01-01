"""`snapshot_etf` 数据集的取数与计算：5 只 ETF 的腾讯全 16 列 + 涨跌幅 + 日期。

功能：
    按 BOT `build_snapshot_etf.py`（12-22 口径）复刻 ETF 快照：
    - 名单固定 5 只：`512480/515880/159915/510300/588000`（此顺序即文件行序）；
    - 腾讯 `qt.gtimg.cn` 全 16 列（与 snapshot 同字段口径，价格不复权）；
    - 追加 `pct_chg = (last/prev_close - 1) * 100`（两位小数）与 `as_of=YYYY-MM-DD`；
    - `pb` 等其余列照腾讯原值；`is_suspended` 按 last/vol 空或 0 判。

参数：无（模块只定义函数）。
返回：无。
异常：`ContractError`（列契约不符）。
副作用：发起 HTTPS 请求；不写任何文件。

依据：`docs/架构/派生层生产设计_20261223.md` §3.1 行 5；
      BOT `数据整理员/data/build_snapshot_etf.py`（2026-12-22 版）。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import TYPE_CHECKING

from stockgroup.data import contracts
from stockgroup.data.fetch_quote import http_get

if TYPE_CHECKING:
    from datetime import date

# 本模块产出的列契约（新形态 20 列 = 旧 18 列 + 末尾 outer_vol、inner_vol）
# 逐日写盘列集由 `contracts.snapshot_etf_columns_for(day)` 按目标日裁决
SNAPSHOT_ETF_OUT_COLUMNS: tuple[str, ...] = contracts.SNAPSHOT_ETF_COLUMNS_EXTENDED

# 本数据集来源说明（写进 meta.source；2027-01-04 之前用这一份）
SNAPSHOT_ETF_SOURCE: str = "腾讯 qt.gtimg.cn（与 snapshot_* 同源；价格不复权）"

# 新形态（2027-01-04 起）来源说明（写进 meta.source）
SNAPSHOT_ETF_SOURCE_EXTENDED: str = (
    SNAPSHOT_ETF_SOURCE
    + "；outer_vol/inner_vol 恒取腾讯 qt.gtimg f7/f8（手×100 转股），2027-01-04 起生效"
)

# 本数据集口径注记（写进 meta.note；2027-01-04 之前用这一份）
SNAPSHOT_ETF_NOTE: str = (
    "5 只 ETF 按名单序（512480/515880/159915/510300/588000）；"
    "18 列 = snapshot 16 列 + pct_chg + as_of；vol 手×100；pct_chg 两位小数"
)

# 新形态（2027-01-04 起，20 列）口径注记（写进 meta.note）
SNAPSHOT_ETF_NOTE_EXTENDED: str = (
    "5 只 ETF 按名单序（512480/515880/159915/510300/588000）；"
    "20 列 = 旧 18 列 + 末尾 outer_vol、inner_vol（2027-01-04 起生效）；"
    "vol 手×100；pct_chg 两位小数；"
    "outer_vol/inner_vol 取腾讯 qt.gtimg 同一次请求 f7=外盘/f8=内盘（手×100 转股），"
    "0 为真值保留、取不到（空或非数值）写空串、停牌行两列为空"
)

# 由腾讯字段逐列填写的值列（显式列清单，不再用切片）
# 为什么必须显式：旧写法 contracts.SNAPSHOT_COLUMNS[2:-1] 会把 is_suspended 卷进取数循环
ETF_VALUE_COLS: tuple[str, ...] = (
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

# 外盘/内盘两列在腾讯响应里的字段来源说明（写进 meta.checks.outer_inner_source）
OUTER_INNER_SOURCE: str = (
    "腾讯 qt 同一次请求 fl[7]=外盘 / fl[8]=内盘（手×100），2027-01-04 起生效"
)

# ETF 名单（顺序即落盘行序，BOT 12-22 实测）
ETF_CODES: tuple[str, ...] = ("512480", "515880", "159915", "510300", "588000")

# 腾讯行情字段下标（与 snapshot_a._TX_INDEX 同口径）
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

# 腾讯行情地址前缀
_TX_BASE: str = "http://qt.gtimg.cn/q="

# 涨跌幅小数位
_PCT_DECIMALS: str = "0.01"


def _tx_prefix(code: str) -> str:
    """把 6 位 ETF 代码转成腾讯带前缀代码。

    功能：`5`/`6` 开头 → `sh`，其余 → `sz`（与 fetch_quote 的 etf 前缀同款）。

    参数：
        code: 6 位代码。

    返回：
        带 `sh`/`sz` 前缀的代码。

    异常：无。

    副作用：无。
    """
    return ("sh" if code[0] in "65" else "sz") + code


def _fnum(raw: str) -> str:
    """把腾讯原始文本转成规范十进制文本；转不了返回空串。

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


def _parse_tx_etf(text: str) -> dict[str, dict[str, str]]:
    """解析腾讯 ETF 行情文本。

    参数：
        text: 腾讯行情原始响应文本。

    返回：
        `{code: 字段文本字典}`。

    异常：无（缺字段的行跳过）。

    副作用：无。
    """
    quotes: dict[str, dict[str, str]] = {}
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
            if key in ("vol", "outer_vol", "inner_vol"):
                # 手→股：成交量与外盘/内盘同口径，×100 转股
                lot_text = _fnum(raw)
                record[key] = str(Decimal(lot_text) * Decimal(100)) if lot_text else ""
            else:
                record[key] = raw.strip()
        quotes[code] = record
    return quotes


def _pct_change(last: str, prev_close: str) -> str:
    """计算涨跌幅（%），两位小数；缺值返回空串。

    参数：
        last: 最新价文本。
        prev_close: 前收盘价文本。

    返回：
        两位小数的涨跌幅字符串或空串。

    异常：无（数值不可转或昨收为 0 返回空串）。

    副作用：无。
    """
    try:
        last_value = Decimal(str(last).strip())
        prev_value = Decimal(str(prev_close).strip())
    except (InvalidOperation, ValueError):
        return ""
    if prev_value == 0:
        return ""
    pct = (last_value / prev_value - Decimal(1)) * Decimal(100)
    return str(pct.quantize(Decimal(_PCT_DECIMALS), rounding=ROUND_HALF_UP))


def _is_suspended(last: str, vol: str) -> str:
    """按 last/vol 判停牌标记。

    参数：
        last: 最新价文本。
        vol: 成交量文本（手×100）。

    返回：
        `"1"` 停牌，`"0"` 正常。

    异常：无。

    副作用：无。
    """
    if last in ("", None) or vol in ("", None):
        return "1"
    try:
        return "1" if (Decimal(str(last)) == 0 or Decimal(str(vol)) == 0) else "0"
    except (InvalidOperation, ValueError):
        return "1"


def _fill_outer_inner(
    record: dict[str, str],
    local: dict[str, str],
    code: str,
    gaps: list[dict[str, str]],
) -> None:
    """给新形态 ETF 行填 outer_vol / inner_vol 两列（停牌行强制空串）。

    功能：取同一次腾讯请求已解析好的 f7（外盘）/ f8（内盘），解析时已 ×100
        转股。0 是真值保留为 `"0"`；停牌行（`is_suspended=1`）两列一律空串；
        非停牌缺值（空串/非数值）也写空串并逐列登记 gap（不判失败）。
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


def load_snapshot_etf(
    day: date,
) -> tuple[list[dict[str, str]], dict[str, object], list[dict[str, str]]]:
    """构建 snapshot_etf 当日份（5 只 ETF，按名单序）。

    功能：一次请求腾讯取 5 只 ETF 全字段；逐只产出 18 列（2027-01-04 前）或
        20 列（2027-01-04 起，末尾多 outer_vol/inner_vol 两列）行字典；缺少的
        代码不补行，只在 checks.missing 与 gaps 里登记。

    参数：
        day: 目标交易日（写进 as_of 列）。

    返回：
        `(rows, checks, gaps)`。

    异常：无（HTTP 失败时返回空 rows + gaps 登记）。

    副作用：发起一次 HTTPS 请求。
    """
    # 按目标日裁决是否写新形态（2027-01-04 起才追加外盘/内盘两列）
    extended = contracts.outer_inner_effective(day)
    url = _TX_BASE + ",".join(_tx_prefix(code) for code in ETF_CODES)
    try:
        text = http_get(url, encoding="gb18030")
        quotes = _parse_tx_etf(text)
    except OSError as exc:
        quotes = {}
        missing_reason = f"腾讯行情请求失败：{type(exc).__name__}"
    else:
        missing_reason = "腾讯行情未返回该 ETF"

    rows: list[dict[str, str]] = []
    gaps: list[dict[str, str]] = []
    missing: list[str] = []
    as_of_text = day.isoformat()
    for code in ETF_CODES:
        local = quotes.get(code)
        if local is None:
            missing.append(code)
            gaps.append(
                {"code": code, "field": "snapshot_etf", "error": missing_reason}
            )
            continue
        record: dict[str, str] = {
            "code": code,
            "name": local.get("name", ""),
        }
        for column in ETF_VALUE_COLS:
            record[column] = _fnum(local.get(column, ""))
        record["is_suspended"] = _is_suspended(
            record.get("last", ""), record.get("vol", "")
        )
        record["pct_chg"] = _pct_change(
            record.get("last", ""), record.get("prev_close", "")
        )
        record["as_of"] = as_of_text
        if extended:
            # 新形态（2027-01-04 起）：末尾追加外盘/内盘两列（停牌行强制空串）
            _fill_outer_inner(record, local, code, gaps)
        rows.append(record)

    checks: dict[str, object] = {
        "requested": len(ETF_CODES),
        "returned": len(rows),
        "missing": len(missing),
        "live": True,
        # 当日份实际列数：按目标日裁决（2027-01-04 前 18 列，之后 20 列）
        "cols": len(contracts.snapshot_etf_columns_for(day)),
        "row_order": list(ETF_CODES),
    }
    return rows, checks, gaps
