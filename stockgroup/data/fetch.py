"""行情层抓数：腾讯前复权日K + Wind 首发快照 + 统一落盘。

功能：
    把「数据收集员每天做的事」搬进本程序：抓全池日K、抓当日快照、按
    `trade_data/` 的目录与表头落盘，供 `stockgroup collect` 子命令串起来。
    抓数口径逐条照搬 `D:\\AI文档\\BOT\\tools\\build_trade_data.py`（只读引用，
    不复制其文件、不改其内容），改动前先读原脚本注释。

    口径要点（每条都是踩过的坑）：

    1. **同码四只必须显式前缀**：`000001` / `000905` / `000852` / `000688`
       个股与指数同码。腾讯接口按前缀解析，裸码会被当成指数，静默返回指数价。
       `index/000852.csv` 曾长期存的是石化机械而不是中证1000。
    2. **前复权、640 根**：腾讯 `qfq`，`days=640` 是接口上限。
    3. **ETF 五只、指数六只固定**：指数不含 `000688`（科创50），因为复盘与
       筛选范围不含科创板。
    4. **q fq 字段顺序是「开收高低」**：`[date, open, close, high, low, vol]`，
       不是常见的开高低收。按错顺序读会把最高价与收盘价对调。
    5. **快照 Wind 首发、腾讯兜底**：五列走 Wind，`name`/`vol`/`amplitude`
       恒走腾讯；五列任一为空整只退腾讯（合成逻辑在 `fetch_quote.py`）。
    6. **判停牌只认腾讯 vol=0**：Wind 停牌日常返回 null，拿 null 判停牌会让
       停牌只数凭空暴涨。
    7. **并发默认 16、范围 2~32**：原脚本实测值，超 32 会被腾讯限流。

    单一文件上限 600 行，因此拆成四块：本文件管日K 与编排、`fetch_io.py`
    管落盘与统计载体、`fetch_quote.py` 管快照合成、`net.py` 管带重试的 GET。

参数：
    见各函数；对外主入口是 `collect_all()`。

返回：
    `collect_all()` 返回 `CollectStat`，含各类只数、失败数、快照口径统计与首末交易日。

异常：
    `DataMissingError`: universe 源与 K 线源都不可用（调用方应退 3）。
    OSError: 落盘目录不可写。
    网络异常不向上抛：单只失败计入 `fail` 并如实上报。

副作用：
    创建落盘目录；写 `universe.csv`、`daily/*.csv`、`etf/*.csv`、`index/*.csv`、
    `quotes_latest.csv`、`meta.json`；读本仓 `data/collect/universe.csv` 或
    `stockgroup/data/universe_seed.csv`（不再读只读区）。

依据：`build_trade_data.py` 全文；`docs/需求/需求_20261206_行情层采集接口.md`
      第 13~26 行、第 42~60 行。
"""

from __future__ import annotations

import csv
import json
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from stockgroup import config
from stockgroup.data.fetch_io import (
    KLINE_HEADER,
    PRICE_DECIMALS,
    QUOTE_COLUMNS,
    UNIVERSE_COLUMNS,
    CollectStat,
    UniverseRow,
    format_price,
    format_vol,
    write_kline_csv,
    write_meta_json,
    write_quotes_csv,
    write_universe_csv,
)
from stockgroup.data.fetch_quote import is_zero, merge_snapshot
from stockgroup.data.net import http_get
from stockgroup.errors import DataMissingError

# 对外导出的名字。快照合成的两个函数定义在 `fetch_quote.py`，此处转出，
# 让调用方只需 `from stockgroup.data import fetch`
__all__ = [
    "COLLIDE",
    "ETF_CODES",
    "INDEX_CODES",
    "INDEX_TX",
    "KLINE_DAYS",
    "KLINE_HEADER",
    "PRICE_DECIMALS",
    "QUOTE_COLUMNS",
    "SKIP_PREFIX",
    "UNIVERSE_COLUMNS",
    "WORKERS_DEFAULT",
    "CollectStat",
    "UniverseRow",
    "board_of",
    "clamp_workers",
    "collect_all",
    "etf_tx_prefix",
    "fetch_bars",
    "fetch_kline",
    "format_price",
    "format_vol",
    "index_tx_prefix",
    "is_zero",
    "load_universe",
    "market_of",
    "merge_snapshot",
    "tx_prefix",
    "write_kline_csv",
    "write_quotes_csv",
    "write_universe_csv",
]

# 腾讯日K的两个端点。2026-10-28 实测旧路径 fqkline/get 全面 501，新路径正常；
# 两个域名都通，按顺序兜底，不要只留一个
KLINE_URLS: tuple[str, ...] = (
    "https://web.ifzq.gtimg.cn/appstock/app/newfqkline/get?param=%s,day,,,%d,qfq",
    "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param=%s,day,,,%d,qfq",
)

# 单只取多少根。640 是腾讯接口硬上限，也是原脚本的取值
KLINE_DAYS: int = 640

# 同码四只的个股前缀。必须与 wind/腾讯的指数映射成对维护：
# 少写一个，该个股的日K与快照会被静默换成指数值
COLLIDE: dict[str, str] = {
    "000001": "sz000001",
    "000905": "sz000905",
    "000852": "sz000852",
    "000688": "sz000688",
}

# ETF 五只固定清单
ETF_CODES: tuple[str, ...] = ("512480", "515880", "159915", "510300", "588000")

# 指数六只固定清单。不含 000688（科创50）：复盘与筛选范围不含科创板
INDEX_CODES: tuple[str, ...] = (
    "000001",
    "399001",
    "399006",
    "000300",
    "000905",
    "000852",
)

# 指数代码 → 腾讯前缀。与上面的 COLLIDE 是同一次同码重叠的两侧，改动必须成对：
# 000001/000300/000905/000852 是上交所指数走 sh，399001/399006 是深交所指数走 sz。
# 少写一个的后果见 000852：走个股推导会变成 sz000852（石化机械），
# index/000852.csv 曾长期存的是个股而不是中证1000
INDEX_TX: dict[str, str] = {
    "000001": "sh000001",
    "000300": "sh000300",
    "000905": "sh000905",
    "000852": "sh000852",
    "399001": "sz399001",
    "399006": "sz399006",
}

# universe 里要剔除的代码前缀：科创板(688/689)、北交所(920/8/4)
SKIP_PREFIX: tuple[str, ...] = ("688", "689", "920", "8", "4")

# universe 种子文件：随仓库跟踪，首日或新克隆时的兜底源；每日自采产出的
# `config.COLLECT_OUT_DIR/universe.csv` 存在时优先。两份都是 5 列 CSV
UNIVERSE_SEED: Path = Path(__file__).resolve().parent / "universe_seed.csv"

# 并发默认值与允许范围，取自原脚本（超 32 会被腾讯限流）
WORKERS_DEFAULT: int = 16
WORKERS_MIN: int = 2
WORKERS_MAX: int = 32

# 落盘时的三个子目录名，也是 `bar.kind` 的三个取值
_KLINE_SUBDIRS: tuple[str, ...] = ("daily", "etf", "index")


def market_of(code: str) -> str:
    """按代码判市场。

    功能：北交所 `920`/`8`/`4` 开头 → `bj`；`5`/`6` 开头 → `sh`；其余 → `sz`。

    参数：
        code: 6 位证券代码。

    返回：
        `sh` / `sz` / `bj` 三者之一。

    异常：无。

    副作用：无。
    """
    if code[:3] == "920" or code[0] in "48":
        return "bj"
    return "sh" if code[0] in "56" else "sz"


def board_of(code: str) -> str:
    """按代码判板块中文名。

    功能：
        逐字复刻原脚本的判定顺序：先科创、再北交所、再创业板、再沪主板、
        再深主板，其余归「其他」。顺序不能换——`60` 与 `00` 的前缀有重叠，
        先判深主板会把沪市股票吞进去。

    参数：
        code: 6 位证券代码。

    返回：
        板块中文名。

    异常：无。

    副作用：无。
    """
    if code[:3] in ("688", "689"):
        return "科创板"
    if code[:3] == "920" or code[0] in "48":
        return "北交所"
    if code[:3] in ("300", "301"):
        return "创业板"
    if code[:2] == "60":
        return "沪主板"
    if code[:2] == "00":
        return "深主板"
    return "其他"


def tx_prefix(code: str) -> str:
    """把 6 位代码转成腾讯的带前缀代码，同码四只按 COLLIDE 优先。

    功能：
        个股与指数同码时，`COLLIDE` 里登记的前缀优先——不这么做腾讯会把
        个股解析成指数并静默返回指数价（`000001` 会返回上证指数 3618.69）。

    参数：
        code: 6 位证券代码。

    返回：
        `sh`/`sz`/`bj` 前缀 + 6 位代码。

    异常：无。

    副作用：无。
    """
    if code in COLLIDE:
        return COLLIDE[code]
    return market_of(code) + code


def index_tx_prefix(code: str) -> str:
    """把 6 位指数代码转成腾讯的带前缀代码，按 `INDEX_TX` 查表。

    功能：
        指数的前缀不能从首位数字推：`000001`/`000300`/`000905`/`000852` 是上交所
        指数要走 `sh`，而同样以 `000` 开头的深市指数（`399001`/`399006`）要走 `sz`。
        更要紧的是 `000001`/`000905`/`000852` 与个股同码，绝不能落到 `tx_prefix`
        上——那会走 `COLLIDE` 返回 `sz` 前缀，抓回来的是个股。
        真实事故：`index/000852.csv` 曾长期存的是石化机械而不是中证1000，
        就是因为 `000852` 走了个股的推导路径。

    参数：
        code: 6 位指数代码。

    返回：
        `sh`/`sz` 前缀 + 6 位代码。

    异常：
        KeyError: 代码不在 `INDEX_TX` 里（清单外指数不猜前缀，宁可报错）。

    副作用：无。
    """
    return INDEX_TX[code]


def etf_tx_prefix(code: str) -> str:
    """把 6 位 ETF 代码转成腾讯的带前缀代码。

    功能：
        ETF 不含同码问题，直接按首位判交易所：`5` 开头在上交所，`1` 开头在深交所。
        与 `market_of` 的区别只在于不查 `COLLIDE`——`COLLIDE` 是给个股用的。

    参数：
        code: 6 位 ETF 代码。

    返回：
        `sh`/`sz` 前缀 + 6 位代码。

    异常：无。

    副作用：无。
    """
    return "sh" + code if code[0] == "5" else "sz" + code


def universe_candidates() -> tuple[Path, ...]:
    """按优先级给出 universe 候选源。

    功能：
        依次返回当日自采产物 `config.COLLECT_OUT_DIR / "universe.csv"` 与仓库
        内种子 `stockgroup/data/universe_seed.csv`，第一个存在的被读取。候选
        在调用时现取 `config.COLLECT_OUT_DIR`，不在模块加载时固化，便于测试
        把采集目录改到临时路径；两份源都不依赖只读区。

    参数：无。

    返回：
        二元组：`(自采 universe.csv, 种子 universe_seed.csv)`。

    异常：无。

    副作用：无。
    """
    return (config.COLLECT_OUT_DIR / "universe.csv", UNIVERSE_SEED)


def load_universe() -> list[UniverseRow]:
    """读 universe 清单，剔除科创/北交所并去重排序。

    功能：
        按 `universe_candidates()` 顺序找源文件，第一个存在的就用。两份源都是
        5 列 CSV（`code,name,market,board,st`），逐行不直接信任 CSV 里的
        market/board/st 列，按代码与名称重算：剔除 `SKIP_PREFIX` 开头、名称去
        空格、按 `code` 判市场与板块、名称含 `ST` 记 `st=1`，最后按代码升序
        去重——已清洗过的 CSV 再跑一遍是幂等的，重复行会让同一只票被抓两次并
        重复计入失败统计。

    参数：无。

    返回：
        `UniverseRow` 列表，按代码升序。

    异常：
        `DataMissingError`: 所有候选源都不存在。

    副作用：
        读取一个 CSV 文件（只读）。
    """
    candidates = universe_candidates()
    source: Path | None = None
    for path in candidates:
        if path.is_file():
            source = path
            break
    if source is None:
        raise DataMissingError(
            f"universe 源不存在：{' / '.join(str(path) for path in candidates)}"
        )
    rows: dict[str, UniverseRow] = {}
    with open(source, encoding="utf-8", newline="") as handle:
        for item in csv.DictReader(handle):
            code = str(item.get("code") or "").strip()
            if not code or code.startswith(SKIP_PREFIX):
                continue
            raw_name = str(item.get("name") or "")
            rows.setdefault(
                code,
                UniverseRow(
                    code=code,
                    name=raw_name.replace(" ", ""),
                    market=market_of(code),
                    board=board_of(code),
                    st=1 if "ST" in raw_name else 0,
                ),
            )
    return [rows[code] for code in sorted(rows)]


def fetch_kline(prefix_code: str, days: int = KLINE_DAYS) -> list[dict[str, str]]:
    """取一只证券的前复权日K，返回原始字符串字段的列表。

    功能：
        按 `KLINE_URLS` 顺序尝试两个域名（两个都通，按序兜底）。解析时只认
        `qfqday`，退而求其次 `day`；每根字段顺序是 `[日期, 开, 收, 高, 低, 量]`
        ——**开收高低**，不是开高低收。字段不足 6 个或开盘价为空的行跳过。

        数值一律保留原始字符串，不在这一层转数字：换算成分与格式化都放在
        写盘那一步做，避免 float 在中间环节污染价格。

    参数：
        prefix_code: 带交易所前缀的代码，如 `sz000001`（调用方已按 COLLIDE 处理）。
        days: 取多少根，缺省 640（接口上限）。

    返回：
        列表，每项是 `{'day','open','close','high','low','vol'}` 的字符串字典。

    异常：
        OSError: 两个域名都失败时抛出。

    副作用：
        发起 HTTPS 请求。
    """
    payload: dict[str, Any] | None = None
    last_error: BaseException | None = None
    for template in KLINE_URLS:
        try:
            text = http_get(template % (prefix_code, days))
            payload = json.loads(text)
            if payload.get("data"):
                break
            last_error = ValueError("kline: data 为空")
        except (OSError, ValueError) as err:
            last_error = err
            payload = None
    if payload is None:
        raise (
            last_error
            if last_error is not None
            else OSError(f"kline failed for {prefix_code}")
        )
    node = (payload.get("data") or {}).get(prefix_code) or {}
    bars = node.get("qfqday") or node.get("day") or []
    out: list[dict[str, str]] = []
    for bar in bars:
        if len(bar) < 6 or not bar[1]:
            continue
        out.append(
            {
                "day": str(bar[0]),
                "open": str(bar[1]),
                "close": str(bar[2]),
                "high": str(bar[3]),
                "low": str(bar[4]),
                "vol": str(bar[5]),
            }
        )
    return out


def fetch_bars(
    codes: list[str],
    workers: int,
    prefix_of: Callable[[str], str] = tx_prefix,
    on_progress: Callable[[int, int], None] | None = None,
) -> tuple[dict[str, list[dict[str, str]]], list[str]]:
    """并发抓一批证券的日K。

    功能：
        线程池并发，逐只调 `fetch_kline`。单只失败不中断整批，只把代码记进
        失败列表——一只票的偶发断连不该让全池重跑。

        前缀必须由调用方指定：个股、ETF、指数三类各有各的映射规则，
        用同一个默认推导会把同码四只的指数抓成个股（`index/000852.csv`
        曾经就是这样把一个石化机械存成了中证1000）。

    参数：
        codes: 6 位代码列表。
        workers: 并发数，调用方已裁剪到 `WORKERS_MIN`~`WORKERS_MAX`。
        prefix_of: 代码 → 腾讯带前缀代码的函数，默认个股口径 `tx_prefix`。
        on_progress: 可选进度回调 `(已完成只数, 应抓只数)`；每完成一只回调一次，
            失败也只计入已完成（它也算走完了这一只）。缺省 `None` 时行为与
            旧实现完全一致（W300）。

    返回：
        (成功的代码 → 日K 列表, 失败代码列表)。

    异常：无（逐只异常被折算成失败；回调自身的异常不吞，原样上抛）。

    副作用：
        发起多个 HTTPS 请求；提供回调时按其副作用执行。
    """

    def _one(code: str) -> tuple[str, list[dict[str, str]] | None]:
        """抓一只，异常折算成 None。"""
        try:
            return code, fetch_kline(prefix_of(code))
        except (OSError, ValueError, KeyError):
            return code, None

    results: dict[str, list[dict[str, str]]] = {}
    failed: list[str] = []
    total = len(codes)
    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_one, code) for code in codes]
        for future in as_completed(futures):
            code, bars = future.result()
            if bars:
                results[code] = bars
            else:
                failed.append(code)
            done += 1
            if on_progress is not None:
                on_progress(done, total)
    return results, sorted(failed)


def clamp_workers(value: int) -> int:
    """把并发数裁到允许区间。

    功能：
        原脚本用 `max(2, min(32, workers))`。超上限会被腾讯限流，低于 2 则并发
        失去意义。裁剪而不是报错，是为了与既有脚本行为一致。

    参数：
        value: 用户给的并发数。

    返回：
        裁剪后的并发数。

    异常：无。

    副作用：无。
    """
    return max(WORKERS_MIN, min(WORKERS_MAX, value))


def _write_group(
    out_dir: Path,
    kind: str,
    codes: tuple[str, ...] | list[str],
    bars_map: dict[str, list[dict[str, str]]],
    stat: CollectStat,
    first_days: list[str],
    last_days: list[str],
) -> None:
    """把一个类别（daily/etf/index）的日K逐只落盘，并累计统计。

    功能：
        三个类别的落盘逻辑完全一致，只有目录名与「计入哪个计数」不同。写成
        一个函数是为了让三类不会因为各抄一遍而出现「ETF 忘了累加 files」这类
        不一致。

    参数：
        out_dir: 落盘根目录。
        kind: `daily` / `etf` / `index`。
        codes: 该类别的代码顺序。
        bars_map: 成功的日K。
        stat: 就地累加只数与文件数。
        first_days: 就地追加每只的首个交易日。
        last_days: 就地追加每只的末个交易日。

    返回：无。

    异常：
        OSError: 目标目录不可写。

    副作用：
        创建/覆盖 `out_dir/<kind>/<code>.csv`；修改传入的突变对象。
    """
    for code in codes:
        bars = bars_map.get(code)
        if not bars:
            continue
        write_kline_csv(out_dir / kind / f"{code}.csv", bars)
        if kind == "daily":
            stat.stocks += 1
        elif kind == "etf":
            stat.etf += 1
        else:
            stat.index += 1
        stat.files += 1
        first_days.append(bars[0]["day"])
        last_days.append(bars[-1]["day"])


def collect_all(
    out_dir: Path,
    workers: int = WORKERS_DEFAULT,
    on_progress: Callable[[int, int], None] | None = None,
) -> CollectStat:
    """抓全池并落盘：日K + ETF + 指数 + 快照 + universe + meta。

    功能：
        一次跑完原脚本的三段取数与落盘（不写库——写库由 `cmd_collect` 调
        `store.ingest_all` / `store.ingest_since`；落盘与入库分两步，是为了让
        「只验不算」能对着 CSV 复核，而不是只能信数据库）。

        顺序照原脚本：建三个子目录 → 读 universe 并落 `universe.csv` →
        并发抓个股 → 抓 ETF → 抓指数 → 合成快照并落 `quotes_latest.csv` →
        写 `meta.json`。个股失败的只数计入 `fail` 并如实上报。

        ETF 与指数不参与 `stocks` 计数，单独计 `etf` / `index`——混在一起会让
        「全池 4,606 只」这个核对数字失效。

    参数：
        out_dir: 落盘根目录，内部会建 `daily/`、`etf/`、`index/`。
        workers: 并发数，内部会裁剪到 2~32。
        on_progress: 可选进度回调 `(已完成只数, 应抓只数)`；应抓只数 =
            个股 + ETF + 指数三类之和，每完成一只回调一次、跨三类累计，
            失败也只计入已完成（W300）。缺省 `None` 时行为与旧实现完全一致。

    返回：
        `CollectStat`，含只数、失败数、快照口径统计与首末交易日。

    异常：
        `DataMissingError`: universe 源不存在。
        OSError: 落盘目录不可写。

    副作用：
        创建目录与文件；发起大量 HTTPS 请求；读取 Wind 凭据（只读）。
        提供回调时按其副作用执行。
    """
    effective_workers = clamp_workers(workers)
    # 采集段计时起点：从建目录到写 meta，覆盖抓数+落盘，**不含灌库**。
    # 这是 meta.json 的 elapsed_sec 口径，与旧脚本 build_trade_data.py 的
    # `time.time() - t0` 同范围（旧脚本也不灌库），P-03 逐项对账才能对上。
    # 端到端（含灌库）的耗时由 cmd_collect 另算给 --json，两者不是同一个数。
    started = time.monotonic()
    for kind in _KLINE_SUBDIRS:
        (out_dir / kind).mkdir(parents=True, exist_ok=True)

    universe = load_universe()
    write_universe_csv(out_dir / "universe.csv", universe)
    codes = [row.code for row in universe]

    stat = CollectStat()
    first_days: list[str] = []
    last_days: list[str] = []

    # 三类合计的应抓只数：个股 + ETF + 指数（W300）
    total_to_fetch = len(codes) + len(ETF_CODES) + len(INDEX_CODES)

    def _relay(offset: int) -> Callable[[int, int], None] | None:
        """把单组组内计数折算成全三类累计后转给调用方回调（W300）。

        参数：
            offset: 本组之前各组已完成只数之和。
        返回：调用方回调为空时返回 None（保持旧行为）；否则返回转接回调。
        """
        if on_progress is None:
            return None

        def _relayed(done: int, group_total: int) -> None:
            """单组完成一只时回调一次全三类累计计数。"""
            if on_progress is not None:
                on_progress(offset + done, total_to_fetch)

        return _relayed

    bars_map, failed = fetch_bars(codes, effective_workers, on_progress=_relay(0))
    stat.fail = len(failed)
    _write_group(out_dir, "daily", codes, bars_map, stat, first_days, last_days)

    etf_bars, etf_failed = fetch_bars(
        list(ETF_CODES),
        effective_workers,
        etf_tx_prefix,
        on_progress=_relay(len(codes)),
    )
    stat.fail += len(etf_failed)
    _write_group(out_dir, "etf", ETF_CODES, etf_bars, stat, first_days, last_days)

    index_bars, index_failed = fetch_bars(
        list(INDEX_CODES),
        effective_workers,
        index_tx_prefix,
        on_progress=_relay(len(codes) + len(ETF_CODES)),
    )
    stat.fail += len(index_failed)
    _write_group(out_dir, "index", INDEX_CODES, index_bars, stat, first_days, last_days)

    snapshot, snapshot_stat = merge_snapshot(universe, tx_prefix)
    write_quotes_csv(out_dir / "quotes_latest.csv", codes, snapshot)

    stat.wind_got = snapshot_stat.wind_got
    stat.tencent_fallback = snapshot_stat.tencent_fallback
    stat.suspended = snapshot_stat.suspended
    stat.gaps = snapshot_stat.gaps
    stat.wind_elapsed = snapshot_stat.wind_elapsed
    stat.snapshot_elapsed = snapshot_stat.snapshot_elapsed
    # 快照段的两项异常登记原样带给 meta：单批失败明细与慢速警告
    stat.batch_fail = snapshot_stat.batch_fail
    stat.warn = snapshot_stat.warn
    stat.first_day = min(first_days) if first_days else ""
    stat.last_day = max(last_days) if last_days else ""

    write_meta_json(
        out_dir,
        stat,
        effective_workers,
        COLLIDE,
        elapsed_sec=time.monotonic() - started,
        codes=codes,
        snapshot=snapshot,
    )
    return stat
