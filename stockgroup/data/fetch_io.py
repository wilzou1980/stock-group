"""行情层落盘：统计载体、数值格式化与 CSV/meta 写出。

功能：
    把采集结果写成 `trade_data` 同形的文件：`universe.csv`、`quotes_latest.csv`、
    `daily/<code>.csv`、`etf/<code>.csv`、`index/<code>.csv`、`meta.json`。

    落盘口径（每条都对着现有文件核过，改一处就会与 `ingest` 的列契约打架）：

    1. **K 线表头 `date,open,high,low,close,vol`**：开高低收顺序，与
       `trade_data/daily/*.csv` 逐字一致；价格四位小数、成交量整数。
    2. **LF 换行、UTF-8 无 BOM**：现有 K 线文件都不带 BOM；`csvio` 用
       `utf-8-sig` 读，带不带都能读，但不带才与现有文件同形。
    3. **快照九列顺序固定**：`code,name,last,prev_close,open,high,low,vol,amplitude`。
    4. **缺口只也输出**：价格写 0、`vol` 写 0。不输出会让下游行数对不上，
       拿旧值顶替则更糟——那会把昨天的价格当成今天的。
    5. **金额/价格一律走 `Decimal`**：`PRICE_DECIMALS = "0.0001"` 决定四位小数，
       不走内置 `round()`（银行家舍入会把 0.12345 舍成 0.1234）。

参数：
    见各函数。

返回：
    见各函数。

异常：
    OSError: 目标目录不存在或无写权限。

副作用：
    创建/覆盖传入路径下的文件。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

# 落盘时价格保留几位小数。原脚本用四位，与 trade_data 现有文件逐字一致
PRICE_DECIMALS: str = "0.0001"

# 快照的九列，顺序即 quotes_latest.csv 的表头
QUOTE_COLUMNS: tuple[str, ...] = (
    "code",
    "name",
    "last",
    "prev_close",
    "open",
    "high",
    "low",
    "vol",
    "amplitude",
)

# universe.csv 的列，顺序即表头
UNIVERSE_COLUMNS: tuple[str, ...] = ("code", "name", "market", "board", "st")

# K 线 CSV 的表头字符串。与 csvio.KLINE_COLUMNS 同源，此处单独写一份是为了
# 落盘侧不依赖读取模块（读取模块的常量在必要时可独立演进）
KLINE_HEADER: str = "date,open,high,low,close,vol"


@dataclass(slots=True)
class UniverseRow:
    """universe 的一行：一只标的的静态标识。

    功能：承载代码/名称/市场/板块/是否 ST 五列，供落盘与快照命名使用。
    """

    # 6 位证券代码
    code: str
    # 证券简称（已去掉空格）
    name: str
    # 市场：sh / sz / bj
    market: str
    # 板块中文名：沪主板 / 深主板 / 创业板 / 科创板 / 北交所 / 其他
    board: str
    # 是否 ST：1 是，0 否
    st: int


@dataclass(slots=True)
class CollectStat:
    """一次采集的汇总统计。

    功能：
        承载落盘只数、失败只数、快照口径分布与耗时。字段名与 `meta.json` 的
        口径保持一致，避免两套叫法（采集员按同一套键复核）。
    """

    # 实际落盘的个股只数
    stocks: int = 0
    # 实际落盘的 ETF 只数
    etf: int = 0
    # 实际落盘的指数只数
    index: int = 0
    # 抓取失败的只数（个股 + ETF + 指数），如实上报不做掩盖
    fail: int = 0
    # 落盘文件总数
    files: int = 0
    # 快照走 Wind 五列成功的只数
    wind_got: int = 0
    # 快照退腾讯的只数
    tencent_fallback: int = 0
    # 停牌只数（腾讯 vol=0）
    suspended: list[str] = field(default_factory=list)
    # 快照完全取不到的代码，如实登记缺口
    gaps: list[str] = field(default_factory=list)
    # Wind 取数耗时（秒）
    wind_elapsed: float = 0.0
    # 快照整体耗时（秒）：腾讯全池快照 + Wind 取数两段之和，与旧脚本同口径
    snapshot_elapsed: float = 0.0
    # Wind 单批彻底失败的明细：[(批次序号, 异常摘要), ...]，全成功时为空
    batch_fail: list[tuple[int, str]] = field(default_factory=list)
    # 快照段警告（如整体耗时超过 480 s），无异常时为空串
    warn: str = ""
    # 全池最早交易日
    first_day: str = ""
    # 全池最新交易日
    last_day: str = ""


def format_price(text: str) -> str:
    """把价格字符串规整成落盘用的四位小数字符串。

    功能：
        只做格式化，不做舍入决策：`Decimal` 原值按四位小数输出。转不了的值
        原样返回，由下游（`store` 的坏行计数）判据，不在这里静默补 0。

    参数：
        text: 价格原值字符串。

    返回：
        四位小数字符串；解析失败时原样返回。

    异常：无。

    副作用：无。
    """
    try:
        value = Decimal(str(text).strip())
    except (InvalidOperation, ValueError):
        return str(text)
    if not value.is_finite():
        return str(text)
    return f"{value.quantize(Decimal(PRICE_DECIMALS))}"


def format_vol(text: str) -> str:
    """把成交量字符串规整成整数字符串。

    功能：
        腾讯的 vol 可能带小数：个股是「手」且几乎恒为整数（`1533255.00`），
        指数却是「股」并带两位小数（`509475898.22`）。原脚本用 `%.0f` 统一
        取整，现有 `trade_data/index/*.csv` 里也都是整数字符串，这里必须同口径，
        否则抓出来的指数 CSV 会因为「成交量含小数」被 `store` 判成坏行
        （小样实测 399001 的 411 根全部因此被判坏行并挡在库外）。

        所以按 `ROUND_HALF_UP` 取整，而不是原样保留：保留小数会让整批指数
        灌不进库，而取整的差异只有不足一手/一股，对下游任何判据都无影响。

    参数：
        text: 成交量原值。

    返回：
        整数字符串；无法解析时原样返回，交给 `store` 判坏行。

    异常：无。

    副作用：无。
    """
    try:
        value = Decimal(str(text).strip())
    except (InvalidOperation, ValueError):
        return str(text)
    if not value.is_finite() or value < 0:
        return str(text)
    return f"{int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))}"


def write_kline_csv(path: Path, bars: list[dict[str, str]]) -> None:
    """把一只证券的日K写成 CSV。

    功能：
        表头固定 `date,open,high,low,close,vol`，价格四位小数、成交量整数，
        LF 换行、UTF-8 无 BOM——与现有 `trade_data/daily/*.csv` 完全同形，
        `ingest` 能直接读。

    参数：
        path: 目标文件路径（父目录须已存在）。
        bars: `fetch.fetch_kline` 的返回。

    返回：无。

    异常：
        OSError: 目录不存在或无写权限。

    副作用：
        创建/覆盖该文件。
    """
    lines: list[str] = [KLINE_HEADER]
    for bar in bars:
        lines.append(
            f"{bar['day']},{format_price(bar['open'])},{format_price(bar['high'])},"
            f"{format_price(bar['low'])},{format_price(bar['close'])},"
            f"{format_vol(bar['vol'])}"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def write_universe_csv(path: Path, universe: list[UniverseRow]) -> None:
    """把 universe 清单写成 CSV。

    功能：表头 `code,name,market,board,st`，与现有目录同形。

    参数：
        path: 目标文件路径。
        universe: 清单。

    返回：无。

    异常：OSError（目录不存在或无权限）。

    副作用：创建/覆盖该文件。
    """
    lines: list[str] = [",".join(UNIVERSE_COLUMNS)]
    for row in universe:
        lines.append(f"{row.code},{row.name},{row.market},{row.board},{row.st}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def write_quotes_csv(
    path: Path,
    codes: list[str],
    snapshot: dict[str, dict[str, str]],
) -> int:
    """把快照写成 `quotes_latest.csv`。

    功能：
        九列固定顺序，按传入的 `codes` 顺序输出。缺口只也输出（价格与 vol
        写 0）——下游按 `last=0` 判缺口、按 `vol=0` 判停牌，缺行会让行数对不上。

    参数：
        path: 目标文件路径。
        codes: 输出顺序。
        snapshot: `fetch.merge_snapshot` 的返回。

    返回：
        实际写出的行数。

    异常：OSError（目录不存在或无权限）。

    副作用：创建/覆盖该文件。
    """
    lines: list[str] = [",".join(QUOTE_COLUMNS)]
    written = 0
    for code in codes:
        record = snapshot.get(code)
        if not record:
            continue
        lines.append(
            f"{code},{record.get('name', '')},{format_price(record.get('last', '0'))},"
            f"{format_price(record.get('prev_close', '0'))},"
            f"{format_price(record.get('open', '0'))},"
            f"{format_price(record.get('high', '0'))},"
            f"{format_price(record.get('low', '0'))},"
            f"{format_vol(record.get('vol', '0'))},"
            f"{format_price(record.get('amplitude', '0'))}"
        )
        written += 1
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return written


def write_meta_json(
    out_dir: Path,
    stat: CollectStat,
    workers: int,
    collide: dict[str, str],
) -> None:
    """写 `meta.json`，登记本次采集的口径与数字。

    功能：
        字段沿用 `trade_data/meta.json` 的口径（`generated_at` / `stocks` /
        `etf` / `index` / `fail` / `first_day` / `last_day` / `snapshot` /
        `price_adjust` / `collide_fixed`），采集员能按同一套键复核，不必去猜。

        `as_of` 取全池最新交易日，而不是命令行给的日期：命令行讨的是「跑到哪天」，
        服务器可能还没出当天数据，这时落盘的实际截面是前一交易日，`as_of` 必须
        如实反映落盘内容（否则下游 `check` 会按错误的日子对账）。

    参数：
        out_dir: 落盘根目录。
        stat: 本次统计。
        workers: 实际使用的并发数。
        collide: 同码四只的前缀映射（原样登记，便于事后追溯是否加过前缀）。

    返回：无。

    异常：OSError（目录不可写）。

    副作用：创建/覆盖 `meta.json`。
    """
    payload = {
        "as_of": stat.last_day,
        "generated_at": _utc_like_now(),
        "source": "daily=腾讯前复权(qfq)；snapshot=Wind首发+腾讯兜底",
        "scope": "沪深主板+创业板，排除科创板(688/689)与北交所(920/8/4)",
        "stocks": stat.stocks,
        "etf": stat.etf,
        "index": stat.index,
        "fail": stat.fail,
        "files": stat.files,
        "first_day": stat.first_day,
        "last_day": stat.last_day,
        "vol_unit": "手（腾讯原始值；vol 不切 Wind）",
        "workers": workers,
        "snapshot": {
            "wind_got": stat.wind_got,
            "tencent_fallback": stat.tencent_fallback,
            "suspended_codes": stat.suspended,
            "gaps": stat.gaps,
            "wind_elapsed": stat.wind_elapsed,
            "snapshot_elapsed": stat.snapshot_elapsed,
            "batch_fail": [list(item) for item in stat.batch_fail],
            "warn": stat.warn,
        },
        "price_adjust": "前复权 qfq；复权基准为取数当日，除权后须重新生成",
        "collide_fixed": collide,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=1)
    (out_dir / "meta.json").write_text(text + os.linesep, encoding="utf-8")


def _utc_like_now() -> str:
    """取当前本地时间并格式化成 `YYYY-MM-DD HH:MM:SS`。

    功能：
        `meta.json` 的 `generated_at` 与原脚本同形（本地时间字符串，中国人
        看日志不用心算时区）。时间列进库的一律 UTC TEXT，这一处是例外且只
        用于展示元数据。

    参数：无。

    返回：
        形如 `2026-12-04 18:29:31` 的字符串。

    异常：无。

    副作用：无。
    """
    import time as _time

    return _time.strftime("%Y-%m-%d %H:%M:%S")
