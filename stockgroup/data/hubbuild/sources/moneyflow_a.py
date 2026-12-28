"""`moneyflow` 数据集：腾讯当日/5 日 + 东财 20/60 日 + Wind 六列交叉校验。

功能：
    复刻 BOT `build_moneyflow_async.py`（12-22 口径，2026-11-28 定的同源规则）：
    - `main_net / main_net_5d / d1_tx / d5_tx` **一律腾讯**排行（`zljlr`、
      `zllr_d5 - zllc_d5`，单位万元）；腾讯没这只（长期停牌不在排行榜）就留空，
      绝不用东财值顶上；
    - `main_net_20d / main_net_60d / days_20d / days_60d` **一律东财**
      `fflow/kline`，逐日主力净额（元）累加后 ÷1e4 成万元；窗口不足按可得根数
      累加；`days_XXd` = 窗口内净额为正的天数；
    - `main_net_20d_pct / main_net_60d_pct` = 净额 / 同窗口成交额 ×100（百分数），
      分母取同花顺日线第 7 列（元）；分母取不到只让 pct 留空，不连累净额列；
    - `wind_*` 六列：Wind `近20/60日主力净流入额`（元 → 万元，2 位）、`占比`
      （原值，不乘 100）、`天数`；四值为 0 且天数为 0 的整行视为占位 0 → 六列留空；
    - `flow_last_date`：东财有该只时用其最后一根日线日期，否则退行情索引
      `last_day`，再退目标日；走缓存回放时优先取缓存行原值；
    - 状态位：空 → `missing`；0 且当日停牌 → `real`；0 且未停牌 →
      `zero_unverified`；其余 `real`。

    源不可达时**不伪造**：东财 fflow 整源不可达（实测远端直接断连）时，
    20/60 日六列改为**缓存回放降级**——按文件名日期严格早于目标日从新到旧找第一份
    「六列至少一列非空」的 `moneyflow_<YYYYMMDD>.csv`。候选目录：本仓输出根
    `资金流/`；只有 `hub=legacy`（生效根就是 BOT 只读镜像）时才再含
    `data_hub/资金流/`，`hub=program` 下一律只看本仓。命中后逐只原样取六列
    （不补 0、不换算），在 checks 写明回放来源日期与文件，并在 gaps 写明原因与
    来源日期；目标日当天的 `moneyflow_<目标日>.csv`（同日重跑写出的文件）不进
    候选，否则会把前一日旧值洗成当日值；
    缓存目录里也没有可用文件时六列才留空。同花顺日线仍被挡（403）时 pct 留空。
    整源先探 20 只，全失败即跳过剩余代码，避免 4,600 次无效请求。
    部分失败不再静默：源可用但逐只失败率高于 `EM_PARTIAL_FAIL_LIMIT`（0.34，
    依据见该常量注释）时同样判源降级、整日改走缓存回放；失败率未超限时保留
    实时值，但**必须**在 gaps 登记一条（失败只数、失败率、受影响六列、
    未启用回放、异常分布），供对账看出六列为何不是全池。

    逐只取数节奏与 BOT 对齐：并发 32、单只最多 3 次尝试（每次超时 8s、退避
    0.4s）；连续失败达到 `EM_CONSECUTIVE_FAIL_LIMIT`（100 只，见常量注释）即
    熔断，剩余代码不再请求。Wind 六列失败与东财逐只失败写进缺口时都带「异常
    分布 + 首例原文」；非 JSON 响应（如额度耗尽）把正文前 80 字一并带出。

参数：无（模块只定义函数）。
返回：无。
异常：`DataMissingError`（`universe.csv` 缺失）、`ContractError`（列契约不符）。
副作用：发起大量 HTTPS 请求；读 Wind 凭据文件（只读）；不写任何文件。

依据：`docs/架构/派生层生产设计_20261223.md` §3.1 行 9、§3.4；BOT
      `build_moneyflow_async.py` + `_tmp/wind_flow_1204.py` + `_tmp/apply_wind_flow_1204.py`。
"""

from __future__ import annotations

import json
import time
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any

from stockgroup import config
from stockgroup.data import contracts, csvio
from stockgroup.data.hubbuild.sources import universe_a
from stockgroup.data.hubbuild.sources.net_a import get_json, get_text
from stockgroup.data.hubbuild.sources.numtext import decimal_text, int_text, to_decimal
from stockgroup.errors import ContractError

if TYPE_CHECKING:
    from pathlib import Path

# 本模块产出的列契约（21 列）
MONEYFLOW_OUT_COLUMNS: tuple[str, ...] = contracts.MONEYFLOW_COLUMNS

# 本数据集来源说明（写进 meta.source）
MONEYFLOW_SOURCE: str = (
    "main_net/main_net_5d/d1_tx/d5_tx=腾讯排行；20/60 日净额与天数=东财 fflow/kline "
    "逐日累加（东财整源不可达时改回放本仓输出根的 moneyflow 缓存，"
    "hub=legacy 时才含 BOT 只读镜像，"
    "来源日期见 checks.fallback_source_date 与 gaps）；pct 分母=同花顺日线成交额；"
    "wind_ 六列=Wind MCP"
)

# 本数据集口径注记（写进 meta.note）
MONEYFLOW_NOTE: str = (
    "单位万元；main_net 四列同源腾讯、东财不渗入；窗口不足按可得根数累加；"
    "pct 为百分数（净额/成交额*100）；0 值按停牌与否区分 real/zero_unverified；"
    "缓存回放只在东财不可达时启用且原样取六列，不补 0、不改写为当日值；"
    "program 下候选只含本仓输出根，legacy 时才含 BOT 只读镜像"
)

# 腾讯排行榜：200 只/页，翻到空页或到 total 为止
TX_RANK_URL: str = (
    "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList"
    "?board_code=aStock&sort_type=price&direct=down&offset=%d&count=200"
)

# 腾讯排行榜必须带 Referer
TX_HEADERS: dict[str, str] = {"Referer": "https://gu.qq.com/"}

# 东财 fflow：kline 版（daykline 路径已被东财按路径拦截），lmt 硬上限 120 根
EM_FFLOW_URL: str = (
    "https://push2his.eastmoney.com/api/qt/stock/fflow/kline/get?lmt=120&klt=101"
    "&secid=%s&fields1=f1,f2,f3,f7"
    "&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65"
)

# 东财接口必须带 Referer
EM_HEADERS: dict[str, str] = {"Referer": "https://quote.eastmoney.com/"}

# 同花顺日线存档：一次返回全部历史，第 7 列是成交额（元）
THS_URL: str = "https://d.10jqka.com.cn/v6/line/hs_%s/01/last.js"

# 同花顺必须带 Referer，且正文是 gb18030
THS_HEADERS: dict[str, str] = {"Referer": "https://stockpage.10jqka.com.cn/"}

# Wind 六列取数口径（顺序即返回列序，末列由接口自动追加 Wind 代码）
WIND_IDX: str = (
    "中文简称,近20日主力净流入额,近20日主力净流入占比,近20日主力净流入天数,"
    "近60日主力净流入额,近60日主力净流入占比,近60日主力净流入天数"
)

# Wind 六列在 CSV 里的列名（与 WIND_IDX 去掉「中文简称」后一一对应）
WIND_COLUMNS: tuple[str, ...] = (
    "wind_main_net_20d",
    "wind_main_net_20d_pct",
    "wind_days_20d",
    "wind_main_net_60d",
    "wind_main_net_60d_pct",
    "wind_days_60d",
)

# Wind 单批只数（BOT 同款 50）
WIND_BATCH: int = 50

# Wind 单批尝试次数
WIND_ATTEMPTS: int = 2

# 东财/同花顺逐只取数的并发数（与 BOT 同为 32）
FETCH_WORKERS: int = 32

# 逐只取数的尝试次数与单次超时（秒）：东财直连偶发断连，单只最多试 3 次
FETCH_ATTEMPTS: int = 3
FETCH_TIMEOUT_S: int = 8

# 逐只重试的退避间隔（秒），与 pct_local_a.RETRY_DELAY_S 同值
RETRY_DELAY_S: float = 0.4

# 东财逐只取数「连续失败」的熔断阈值：连续失败到这么多只就停止提交剩余代码
# 依据：32 并发 × 3 次重试 = 96 只/满波次，阈值必须大于一个满波次全灭（96），
# 否则一次满波次限流就会被误判成「源已死」而提前熔断；取 100 即「超过一个满波次
# 全灭」才停手。与失败率判据的关系：熔断优先——先停手不再发请求，再按已取比例
# 决定是否整日回放；两者都只决定「20/60 日六列怎么填」，都不伪造任何值。
EM_CONSECUTIVE_FAIL_LIMIT: int = 100

# 整源探测的样本数：全失败即判定该源不可达，跳过剩余代码
PROBE_SAMPLE: int = 20

# 东财逐只取数「部分失败率」的上限：超过即判源降级、整日改走缓存回放
# 依据 2026-12-23 实测：legacy 回放最好的一天填到 3042/4606（66.0%），即已知
# 最好成绩的缺失率约 34%；实时路失败率一旦高于这个数，说明已比最好的回放还差。
# 同时探样 20/20 已证明源可达，全池这种规模的失败只能是限流/反爬，不是个别票
# 无数据——此时保留那点实时值只会让 20/60 日六列大面积留空，故按整源降级处理。
# 阈值用 Decimal 而非 float：本模块金额与比率一律不走浮点比较。
EM_PARTIAL_FAIL_LIMIT: Decimal = Decimal("0.34")

# 万元换算（东财/同花顺给元，Wind 也给元）
WAN: Decimal = Decimal(10000)

# 净额 2 位、pct 4 位（BOT 同）
NET_DECIMALS: int = 2
PCT_DECIMALS: int = 4

# 窗口长度与对应列名
WINDOWS: tuple[tuple[int, str], ...] = ((20, "main_net_20d"), (60, "main_net_60d"))

# 收盘快照与行情索引的子目录/前缀
SNAPSHOT_SUBDIR: str = "收盘快照"
SNAPSHOT_PREFIX: str = "snapshot"
INDEX_SUBDIR: str = "行情索引"
INDEX_PREFIX: str = "price_index"

# moneyflow 在本仓输出根与 BOT 只读镜像下的子目录与文件名前缀（回放缓存定位用）
MONEYFLOW_SUBDIR: str = "资金流"
MONEYFLOW_PREFIX: str = "moneyflow"

# 东财 20/60 日六列：缓存回放只认这六列，原样文本不补 0
REPLAY_SIX_COLUMNS: tuple[str, ...] = (
    "main_net_20d",
    "main_net_20d_pct",
    "days_20d",
    "main_net_60d",
    "main_net_60d_pct",
    "days_60d",
)


def _secid(code: str) -> str:
    """拼东财 secid：沪市（6/9 开头）为 `1.`，其余为 `0.`。

    参数：
        code: 6 位代码。

    返回：
        `1.600519` 形态的字符串。

    异常：无。

    副作用：无。
    """
    return ("1." if code[0] in "69" else "0.") + code


def fetch_tx_rank() -> dict[str, dict[str, str]]:
    """翻页取腾讯排行榜全池，返回代码→原始条目。

    功能：`offset` 步进 200，直到空页或到达 `total`；条目 `code` 形如
        `sh600519`，取末 6 位为键。最多翻 60 页（12,000 只）防死循环。

    参数：无。

    返回：
        `{code: 条目的键值字典}`；接口不可用时为空字典。

    异常：无（异常折算成空字典，由调用方登记缺口）。

    副作用：发起若干次 HTTPS 请求。
    """
    got: dict[str, dict[str, str]] = {}
    offset = 0
    total = 0
    for _page in range(60):
        try:
            payload = get_json(TX_RANK_URL % offset, TX_HEADERS, timeout=20)
        except (OSError, ValueError, TypeError):
            break
        data = payload.get("data") or {}
        if not total:
            total = int(data.get("total") or 0)
        items = data.get("rank_list") or []
        for item in items:
            code = str(item.get("code") or "")[-6:]
            if code:
                got[code] = item
        offset += 200
        if not items or (total and offset >= total):
            break
    return got


def fetch_em_flow(code: str) -> list[tuple[str, Decimal]] | None:
    """取单只东财逐日主力净额（元），升序。

    功能：单次请求显式带 `FETCH_TIMEOUT_S` 超时、不启用 `get_json` 自带重试；
        网络异常（`OSError`）按 `FETCH_ATTEMPTS` 次重试、每次隔 `RETRY_DELAY_S`，
        仍失败才把最后一次异常抛给调用方。正文不是 JSON（`ValueError`）属于
        「这只票没有数据」而不是网络抖动，原样抛出、不重试。

    参数：
        code: 6 位代码。

    返回：
        `[(YYYY-MM-DD, 净额元 Decimal)]`；无数据返回 None。

    异常：
        `OSError`: `FETCH_ATTEMPTS` 次网络尝试全失败。
        `ValueError`: 返回体非法或数值不可解析。

    副作用：发起 1～`FETCH_ATTEMPTS` 次 HTTPS 请求；重试间隔内 sleep。
    """
    payload: dict[str, Any] | None = None
    last_error: OSError | None = None
    for attempt in range(FETCH_ATTEMPTS):
        try:
            payload = get_json(
                EM_FFLOW_URL % _secid(code),
                EM_HEADERS,
                timeout=FETCH_TIMEOUT_S,
                retries=1,
            )
            break
        except OSError as err:
            last_error = err
            if attempt + 1 < FETCH_ATTEMPTS:
                time.sleep(RETRY_DELAY_S)
    if payload is None:
        raise OSError(f"连续 {FETCH_ATTEMPTS} 次取数失败: {last_error}")
    data = payload.get("data") or {}
    lines = data.get("klines") or []
    flow: list[tuple[str, Decimal]] = []
    for line in lines:
        parts = str(line).split(",")
        if len(parts) < 2:
            continue
        value = to_decimal(parts[1])
        if value is not None:
            flow.append((parts[0], value))
    return flow or None


def fetch_ths_amount(code: str) -> dict[str, Decimal]:
    """取单只同花顺日线成交额（元），键为日期。

    功能：正文是 JSONP（`quotebridge_v6_line_hs_000001_01_last(...)`），
        取首个 `(` 与末个 `)` 之间的 JSON；`data` 以 `;` 分记录、`,` 分字段，
        第 7 列（下标 6）是成交额。

    参数：
        code: 6 位代码。

    返回：
        `{YYYY-MM-DD: 成交额元}`；无有效记录返回空字典。

    异常：
        `OSError`: 网络全失败。
        `ValueError`: 不是 JSONP 或内层不是合法 JSON。
        `TypeError`: 内层不是对象。

    副作用：发起一次 HTTPS 请求。
    """
    raw = get_text(THS_URL % code, THS_HEADERS, "gb18030", timeout=20)
    start = raw.index("(") + 1
    end = raw.rindex(")")
    payload = json.loads(raw[start:end])
    if not isinstance(payload, dict):
        raise TypeError("JSONP 内层不是对象")
    amounts: dict[str, Decimal] = {}
    for record in str(payload.get("data") or "").split(";"):
        parts = record.split(",")
        if len(parts) < 7:
            continue
        stamp = parts[0].strip()
        if len(stamp) != 8 or not stamp.isdigit():
            continue
        value = to_decimal(parts[6])
        if value is not None:
            amounts[f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:]}"] = value
    return amounts


def probe_source(
    codes: list[str],
    fetch_one: object,
    label: str,
) -> tuple[bool, int, str]:
    """串行探样，判断某个逐只数据源本轮是否可用。

    功能：只取前 `PROBE_SAMPLE` 只；成功一只即判可用并停止探测。全部失败判不可
        用，由调用方整源跳过并登记缺口（避免 4,600 次必然失败的请求）；同时把
        首例异常原文带回，供缺口里写清「断在哪、报的什么」。

    参数：
        codes: 全池代码。
        fetch_one: 单只取数函数 `(code) -> 任意值`，无数据时抛异常。
        label: 源名称（仅用于返回，不写日志）。

    返回：
        `(可用?, 探测只数, 首例异常原文)`；可用或没抓到异常时第三项为空串。

    异常：无（单只异常全部吞掉计入失败）。

    副作用：发起至多 `PROBE_SAMPLE` 次 HTTPS 请求。
    """
    del label
    sample = codes[:PROBE_SAMPLE]
    first_error = ""
    for code in sample:
        try:
            fetch_one(code)  # type: ignore[operator]
        except (OSError, ValueError, TypeError, KeyError) as err:
            if not first_error:
                first_error = f"{type(err).__name__}: {err}"[:120]
            continue
        return True, len(sample), ""
    return False, len(sample), first_error


def fetch_many(
    codes: list[str],
    fetch_one: object,
    *,
    breaker: bool = False,
) -> tuple[dict[str, object], list[tuple[str, str]], int, int]:
    """并发取逐只数据，返回成功结果与失败明细。

    功能：`breaker=True` 时按 `FETCH_WORKERS` 只一波分批提交，逐只核对提交顺序
        统计「连续失败」只数；连续失败达 `EM_CONSECUTIVE_FAIL_LIMIT` 立即停止，
        不再提交后续代码（`cut` 之后一只都不请求）。`breaker=False` 时一次提交
        全池（同花顺成交额用，不需要熔断）。

    参数：
        codes: 待取代码。
        fetch_one: 单只取数函数 `(code) -> 结果`。
        breaker: 是否启用连续失败熔断（只给东财逐日净额用）。

    返回：
        `(results, failures, cut, trip_at)`；failures 元素为
        `(code, "ExcType: msg"[:120])`；`cut` 为已请求到的位置（`codes[:cut]`
        发出过请求，未熔断时等于 `len(codes)`）；`trip_at` 为触发熔断那只的
        1 起序号（未熔断为 0）——并发下一波已提交的请求收不回来，故
        `cut ≥ trip_at`。

    异常：无（单只异常计入 failures）。

    副作用：发起 `cut` 次 HTTPS 请求。
    """
    results: dict[str, object] = {}
    failures: list[tuple[str, str]] = []
    if not breaker:
        with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
            futures: dict[Future[Any], str] = {
                pool.submit(fetch_one, code): code  # type: ignore[arg-type]
                for code in codes
            }
            for future in as_completed(futures):
                code = futures[future]
                try:
                    results[code] = future.result()
                except (OSError, ValueError, TypeError, KeyError) as err:
                    failures.append((code, f"{type(err).__name__}: {err}"[:120]))
        return results, failures, len(codes), 0
    # 熔断口径：按提交顺序逐只判定，连续失败达到阈值就停手，剩余代码零请求
    consecutive = 0
    cut = len(codes)
    trip_at = 0
    index = 0
    while index < len(codes):
        chunk = codes[index : index + FETCH_WORKERS]
        before = len(failures)
        with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
            futures = {
                pool.submit(fetch_one, code): code  # type: ignore[arg-type]
                for code in chunk
            }
            for future in as_completed(futures):
                code = futures[future]
                try:
                    results[code] = future.result()
                except (OSError, ValueError, TypeError, KeyError) as err:
                    failures.append((code, f"{type(err).__name__}: {err}"[:120]))
        failed_in_chunk = {code for code, _text in failures[before:]}
        tripped = False
        for offset, code in enumerate(chunk):
            consecutive = consecutive + 1 if code in failed_in_chunk else 0
            if consecutive >= EM_CONSECUTIVE_FAIL_LIMIT:
                trip_at = index + offset + 1
                cut = index + len(chunk)
                tripped = True
                break
        if tripped:
            break
        index += len(chunk)
    return results, failures, cut, trip_at


def window_columns(
    flow: list[tuple[str, Decimal]],
    amounts: dict[str, Decimal],
) -> dict[str, str]:
    """按 20/60 根窗口累加净额、算 pct 与为正天数。

    功能：`net=Σ净额/1e4`（先量化 2 位），`pct=net/Σ成交额×100`（4 位，分母>0
        才算），`days=窗口内净额为正的天数`。窗口不足时按可得根数累加。

    参数：
        flow: 升序的逐日 `(日期, 净额元)`。
        amounts: `{日期: 成交额元}`，可为空。

    返回：
        以 20/60 日为键的字段字典；无数据时为空字典。

    异常：无。

    副作用：无。
    """
    out: dict[str, str] = {}
    for length, key in WINDOWS:
        window = flow[-length:]
        if not window:
            continue
        total = sum((value for _day, value in window), Decimal(0)) / WAN
        net = total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        out[key] = decimal_text(net, NET_DECIMALS)
        denominator = (
            sum((amounts.get(day, Decimal(0)) for day, _value in window), Decimal(0))
            / WAN
        )
        if denominator > 0:
            percent = (net / denominator * 100).quantize(
                Decimal("0.0001"), rounding=ROUND_HALF_UP
            )
            out[f"{key}_pct"] = decimal_text(percent, PCT_DECIMALS)
        out[f"days_{length}d"] = str(sum(1 for _day, value in window if value > 0))
    return out


def _parse_wind_text(text: str) -> dict[str, Any]:
    """解析 Wind 工具返回的文本，非 JSON 时把正文前 80 字带进异常。

    功能：Wind 额度耗尽时返回的是中文提示而不是 JSON，`json.loads` 原来只抛出
        `Expecting value: line 1 column 1`，正文丢了；这里把正文前 80 字拼进
        `ValueError`，缺口里才能看到「本月套餐工具调用额度已用完」这句真话。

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


def _wind_failure_text(
    total_batches: int,
    failed_batches: int,
    errors: list[tuple[str, str]],
    bodies: list[str],
) -> str:
    """把逐批失败聚合成一条缺口文案（异常分布 + 首例原文 + 正文前 80 字）。

    功能：93 个批次全失败时不能写 93 条缺口；按异常类型计数（只列前 3 类），
        每类只留首例原文，其余只计数，保证文案在 char 上限内仍然可诊断。

    参数：
        total_batches: 本日批次数。
        failed_batches: 失败批次数。
        errors: 每次尝试的 `(异常类型名, 原文[:120])`，按发生顺序。
        bodies: 非 JSON 响应正文（`非 JSON 响应：` 之后的部分），可空。

    返回：
        一条缺口文案。

    异常：无。

    副作用：无。
    """
    distribution = Counter(name for name, _msg in errors)
    dist_text = "、".join(
        f"{name}×{count}" for name, count in distribution.most_common(3)
    )
    first_type, first_msg = errors[0] if errors else ("未知异常", "")
    scope = (
        "整源全失败"
        if failed_batches >= total_batches
        else f"{failed_batches}/{total_batches} 批失败"
    )
    message = (
        f"Wind 六列：{total_batches} 批中 {failed_batches} 批失败（{scope}），"
        f"异常分布 {dist_text}；首例原文：{first_type}: {first_msg}"
    )
    if bodies:
        message += f"；响应正文前 80 字：{bodies[0]}"
    return message


def fetch_wind_flow(codes: list[str]) -> tuple[dict[str, list[str]], list[str]]:
    """Wind 六列：50 只/批，单批两次机会。

    功能：失败的批次不再逐批写一条，而是把本日全部失败按异常类型聚合**一条**
        文案（类型计数 + 首例原文 + 非 JSON 正文前 80 字），交给缺口落盘；
        额度耗尽这类「整源全失败」也能一眼看出是什么异常、原文长什么样。

    参数：
        codes: 6 位代码。

    返回：
        `({wind代码: [中文简称, e20, p20, d20, e60, p60, d60]}, 失败说明)`；
        失败说明至多一条聚合文案（凭据不可用时为凭据说明）。

    异常：无（凭据不可用或整批失败折算成说明）。

    副作用：发起若干次 HTTPS 请求；读取 Wind 凭据文件（只读）。
    """
    from stockgroup.data import wind as wind_mod

    try:
        url, token = wind_mod._load_credentials()
        client = wind_mod._McpClient(url, token)
    except (RuntimeError, OSError):
        return {}, ["credentials/handshake 失败，Wind 六列整列留空"]
    got: dict[str, list[str]] = {}
    wind_codes = [wind_mod._wind_code(code) for code in codes]
    total_batches = (len(wind_codes) + WIND_BATCH - 1) // WIND_BATCH
    failed_batches = 0
    errors: list[tuple[str, str]] = []
    bodies: list[str] = []
    for start in range(0, len(wind_codes), WIND_BATCH):
        chunk = wind_codes[start : start + WIND_BATCH]
        rows: list[list[object]] | None = None
        for _attempt in range(WIND_ATTEMPTS):
            try:
                text = client.call_tool(
                    "get_stock_price_indicators",
                    {"windcode": ",".join(chunk), "indexes": WIND_IDX},
                )
                payload = _parse_wind_text(text)
                if payload.get("error"):
                    errors.append(
                        (
                            "MCPError",
                            json.dumps(payload["error"], ensure_ascii=False)[:120],
                        )
                    )
                    continue
                rows = list((payload.get("data") or {}).get("rows") or [])
                break
            except (RuntimeError, TypeError, ValueError, OSError) as err:
                errors.append((type(err).__name__, str(err)[:120]))
                if isinstance(err, ValueError) and "非 JSON 响应：" in str(err):
                    bodies.append(str(err).split("非 JSON 响应：", 1)[1])
                continue
        if not rows:
            failed_batches += 1
            continue
        for row in rows:
            if not row:
                continue
            got[str(row[-1])] = ["" if v is None else str(v) for v in row[:7]]
    failures = (
        [_wind_failure_text(total_batches, failed_batches, errors, bodies)]
        if failed_batches
        else []
    )
    return got, failures


def wind_six(values: list[str] | None) -> tuple[dict[str, str], str]:
    """把 Wind 七元组转成六个落盘文本，并区分「空」与「占位 0」。

    功能：净额元 → 万元（2 位）、占比用原值、天数取整；四值全空判空行；净额与
        天数全为 0 判占位 0（Wind 对无数据代码回 0，不能当成真实 0 落盘）。

    参数：
        values: `[中文简称, e20, p20, d20, e60, p60, d60]` 或 None。

    返回：
        `(六列文本字典, 标记)`，标记为 `ok` / `blank` / `placeholder_zero`。

    异常：无。

    副作用：无。
    """
    blank = {name: "" for name in WIND_COLUMNS}
    if not values:
        return blank, "blank"
    net20, pct20, day20 = values[1], values[2], values[3]
    net60, pct60, day60 = values[4], values[5], values[6]
    numbers = [to_decimal(v) for v in (net20, pct20, day20, net60, pct60, day60)]
    if all(value is None for value in numbers):
        return blank, "blank"
    zero = Decimal(0)
    if (
        (numbers[0] or zero) == zero
        and (numbers[3] or zero) == zero
        and (numbers[2] or zero) == zero
        and (numbers[5] or zero) == zero
    ):
        return blank, "placeholder_zero"
    net20_value = to_decimal(net20)
    net60_value = to_decimal(net60)
    return (
        {
            "wind_main_net_20d": decimal_text(net20_value / WAN, NET_DECIMALS)
            if net20_value is not None
            else "",
            "wind_main_net_20d_pct": decimal_text(pct20, 6),
            "wind_days_20d": int_text(day20),
            "wind_main_net_60d": decimal_text(net60_value / WAN, NET_DECIMALS)
            if net60_value is not None
            else "",
            "wind_main_net_60d_pct": decimal_text(pct60, 6),
            "wind_days_60d": int_text(day60),
        },
        "ok",
    )


def status_of(value: str, suspended: str) -> str:
    """按值空否与停牌标记给状态位。

    功能：空 → `missing`；`0` 且停牌 → `real`；`0` 且未停牌 → `zero_unverified`；
        其余 → `real`。注意 0 是有效值，不能用真假判空。

    参数：
        value: 落盘文本（可能为空串）。
        suspended: 快照 `is_suspended`，`"1"` 表示停牌。

    返回：
        `MONEYFLOW_STATUS_VALUES` 之一。

    异常：无。

    副作用：无。
    """
    number = to_decimal(value)
    if number is None:
        return "missing"
    if number == 0:
        return "real" if suspended == "1" else "zero_unverified"
    return "real"


def _load_suspension(hub_root: Path | None, day: date) -> dict[str, str]:
    """读当日收盘快照的停牌标记，返回代码→is_suspended。

    参数：
        hub_root: 派生层输出根（可能为 None）。
        day: 目标交易日。

    返回：
        `{code: "0"/"1"}`；快照不存在时为空字典（状态位退化为无停牌信息）。

    异常：无（列契约不符也只当缺失，不阻断资金流）。

    副作用：只读一次 CSV。
    """
    if hub_root is None:
        return {}
    path = (
        hub_root / SNAPSHOT_SUBDIR / f"{SNAPSHOT_PREFIX}_{day.strftime('%Y%m%d')}.csv"
    )
    if not path.is_file():
        return {}
    try:
        rows = csvio.read_csv(path, contracts.SNAPSHOT_COLUMNS)
    except Exception:  # noqa: BLE001 - 快照损坏不该拖垮资金流
        return {}
    return {row["code"]: row.get("is_suspended", "") for row in rows}


def _load_last_days(hub_root: Path | None, day: date) -> dict[str, str]:
    """读行情索引的 last_day，返回代码→最后交易日。

    参数：
        hub_root: 派生层输出根（可能为 None）。
        day: 目标交易日。

    返回：
        `{code: YYYY-MM-DD}`；索引不存在时为空字典。

    异常：无。

    副作用：只读一次 CSV。
    """
    if hub_root is None:
        return {}
    path = hub_root / INDEX_SUBDIR / f"{INDEX_PREFIX}_{day.strftime('%Y%m%d')}.csv"
    if not path.is_file():
        return {}
    rows = csvio.read_csv(path, contracts.PRICE_INDEX_COLUMNS)
    return {row["code"]: (row.get("last_day") or "").strip() for row in rows}


def _tencent_pair(rank_row: dict[str, str]) -> tuple[str, str]:
    """从腾讯排行条目取当日与 5 日主力净额文本。

    参数：
        rank_row: 排行榜条目。

    返回：
        `(main_net文本, main_net_5d文本)`；缺字段为空串。

    异常：无。

    副作用：无。
    """
    today = decimal_text(to_decimal(rank_row.get("zljlr")), NET_DECIMALS)
    inflow = to_decimal(rank_row.get("zllr_d5"))
    outflow = to_decimal(rank_row.get("zllc_d5"))
    five = ""
    if inflow is not None and outflow is not None:
        five = decimal_text(inflow - outflow, NET_DECIMALS)
    return today, five


@dataclass
class _FlowSources:
    """窗口列各源取数结果（`load_moneyflow` 与拆分后各步之间的中间态）。

    功能：把腾讯排行、东财逐日净额、同花顺成交额、缓存回放四路结果与
        可用性标记收在一处，避免超长元组。
    参数：见各字段注释。
    返回：无。
    异常：无。
    副作用：无。
    """

    rank: dict[str, dict[str, str]]  # 腾讯排行榜：代码→条目
    flows: dict[str, list[tuple[str, Decimal]]]  # 东财逐日净额（元，升序）：代码→序列
    amounts: dict[str, dict[str, Decimal]]  # 同花顺成交额（元）：代码→日期→成交额
    replay: (
        dict[str, dict[str, str]] | None
    )  # 缓存回放行：代码→缓存整行（未回放为 None）
    replay_date: str  # 回放缓存文件名里的日期（YYYYMMDD，未回放为空串）
    replay_file: Path | None  # 回放缓存文件路径（未回放为 None）
    em_ok: bool  # 东财 fflow 是否可用
    em_probed: int  # 东财探样只数
    em_probe_error: str  # 东财探样首例异常原文（可用时为空串）
    em_failures: list[tuple[str, str]]  # 东财全量取数逐只失败明细
    em_cut: int  # 东财已请求到的位置（`codes[:em_cut]` 发过请求；未熔断=全池）
    em_trip_at: int  # 触发熔断那只的 1 起序号（未熔断为 0）
    ths_ok: bool  # 同花顺成交额是否可用


def _replay_dirs(hub_root: Path | None) -> list[Path]:
    """回放缓存的候选目录：本仓输出根优先，生效根是只读镜像时才补二级候选。

    功能：
        `hub_root` 给了就排第一（本仓输出根）。是否需要再挂只读镜像，一律按
        `hub` 开关的**唯一裁决点** `config.hub_root()` 判断（A-07 规定该裁决
        只留在 `config.py`，别处不得再取一次开关值）：只有当前生效根就是
        `config.DATA_HUB_DIR`（BOT 的 `data_hub`，即 `hub=legacy`）时，才把
        `config.DATA_HUB_DIR/MONEYFLOW_SUBDIR` 追加为次候选。
        `hub=program` 下生效根是自产 `data/hub`，一律只看本仓——`hub_root`
        为 None 就直接返回空列表，调用方按「无回放缓存」降级、六列留空，
        不静默改回抓网顺序。

    参数：
        hub_root: 派生层输出根（可能为 None）。

    返回：
        去重后的目录列表（按优先级）；`hub=program` 且 `hub_root` 为 None 时为空。

    异常：无。

    副作用：读一次 `switches.json`（经 `config.hub_root()`）。
    """
    dirs: list[Path] = []
    if hub_root is not None:
        dirs.append(hub_root / MONEYFLOW_SUBDIR)
    if config.hub_root() != config.DATA_HUB_DIR:
        return dirs
    bot_dir = config.DATA_HUB_DIR / MONEYFLOW_SUBDIR
    if all(bot_dir.resolve() != d.resolve() for d in dirs):
        dirs.append(bot_dir)
    return dirs


def _replay_candidates(hub_root: Path | None, day: date) -> list[Path]:
    """列出文件名日期严格早于目标日的缓存文件，按日期从新到旧、同日按目录优先。

    功能：只认 `moneyflow_<YYYYMMDD>.csv` 形态；`_latest` 等不带日期的文件
        不参与（说不清属于哪一天）；目标日当天的文件也不参与（同日重跑不能
        回放自己刚写出的文件，否则来源日期被标成当日）。

    参数：
        hub_root: 派生层输出根（可能为 None）。
        day: 目标交易日（不得读取当天及晚于它的缓存）。

    返回：
        候选缓存路径列表（可能为空）。

    异常：无。

    副作用：只做目录扫描。
    """
    ceiling = day.strftime("%Y%m%d")
    found: list[tuple[str, int, Path]] = []
    for priority, base in enumerate(_replay_dirs(hub_root)):
        if not base.is_dir():
            continue
        for path in base.glob(f"{MONEYFLOW_PREFIX}_????????.csv"):
            stamp = path.stem[-8:]
            if len(stamp) == 8 and stamp.isdigit() and stamp < ceiling:
                found.append((stamp, priority, path))
    found.sort(key=lambda item: (item[0], -item[1]), reverse=True)
    return [item[2] for item in found]


def _read_replay_file(path: Path) -> dict[str, dict[str, str]] | None:
    """读一份缓存文件；六列齐全且至少一行有值才算可用。

    功能：空表、缺六列、六列全空（此前失败的产物）的都返回 None，继续看
        更旧的一份；有值则返回代码→缓存整行（原样文本，不补 0）。

    参数：
        path: 缓存 CSV 路径。

    返回：
        `{code: 行}` 或 None。

    异常：无（坏文件当不可用）。

    副作用：只读一次 CSV。
    """
    try:
        rows = csvio.read_csv(path)
    except (ContractError, OSError):
        return None
    if not rows or not set(REPLAY_SIX_COLUMNS) <= set(rows[0].keys()):
        return None
    usable = any(
        any((row.get(col) or "").strip() for col in REPLAY_SIX_COLUMNS) for row in rows
    )
    if not usable:
        return None
    return {row["code"]: row for row in rows if row.get("code")}


def _find_replay_cache(
    hub_root: Path | None,
    day: date,
) -> tuple[dict[str, dict[str, str]], str, Path] | None:
    """从新到旧找第一份日期严格早于目标日的可用 20/60 日缓存，返回行映射、来源日期与文件。

    参数：
        hub_root: 派生层输出根（可能为 None）。
        day: 目标交易日。

    返回：
        `(rows_by_code, YYYYMMDD, path)`；没有可用缓存返回 None。

    异常：无。

    副作用：只读若干 CSV。
    """
    for path in _replay_candidates(hub_root, day):
        rows = _read_replay_file(path)
        if rows is not None:
            return rows, path.stem[-8:], path
    return None


def _replay_columns(row: dict[str, str] | None) -> dict[str, str]:
    """从缓存行取六列原样文本（空值保持空串）。

    参数：
        row: 缓存整行；None 表示该只不在缓存里。

    返回：
        `{列名: 文本}`（恒含六列）。

    异常：无。

    副作用：无。
    """
    source = row or {}
    return {col: (source.get(col) or "").strip() for col in REPLAY_SIX_COLUMNS}


def _collect_em(
    codes: list[str],
) -> tuple[
    dict[str, list[tuple[str, Decimal]]],
    bool,
    int,
    list[tuple[str, str]],
    str,
    int,
    int,
]:
    """探样并全量取东财 fflow 逐日净额，返回成功序列与探测信息。

    功能：先串行探前 `PROBE_SAMPLE` 只；可用才并发取全池，并去掉空序列
        （无数据）的代码。全量取数带连续失败熔断：连续失败达
        `EM_CONSECUTIVE_FAIL_LIMIT` 就停止提交剩余代码，已取到的实时值保留。

    参数：
        codes: universe 代码序。

    返回：
        `(flows, em_ok, em_probed, em_failures, em_probe_error, em_cut, em_trip_at)`。

    异常：无（单只失败计入 em_failures）。

    副作用：发起 HTTPS 请求。
    """
    em_ok, em_probed, em_probe_error = probe_source(codes, fetch_em_flow, "em")
    if not em_ok:
        return {}, False, em_probed, [], em_probe_error, len(codes), 0
    raw, em_failures, em_cut, em_trip_at = fetch_many(
        codes, fetch_em_flow, breaker=True
    )
    flows: dict[str, list[tuple[str, Decimal]]] = {
        code: value  # type: ignore[misc]
        for code, value in raw.items()
        if value
    }
    return flows, True, em_probed, em_failures, "", em_cut, em_trip_at


def _collect_ths(
    flows: dict[str, list[tuple[str, Decimal]]],
    gaps: list[dict[str, str]],
) -> tuple[dict[str, dict[str, Decimal]], bool]:
    """探样并全量取同花顺成交额，失败时登记缺口，返回金额映射与可用标记。

    参数：
        flows: 东财逐日净额（只对有净额的代码取成交额）。
        gaps: 缺口记录（原地追加）。

    返回：
        `(amounts, ths_ok)`。

    异常：无（单只失败计入缺口）。

    副作用：发起 HTTPS 请求；修改 gaps。
    """
    ths_ok, ths_probed, ths_probe_error = probe_source(
        list(flows), fetch_ths_amount, "ths"
    )
    if not ths_ok:
        detail = f"；首例原文：{ths_probe_error}" if ths_probe_error else ""
        gaps.append(
            {
                "code": f"ALL({len(flows)})",
                "field": "main_net_20d_pct/main_net_60d_pct",
                "error": (
                    f"同花顺日线 403（探样 {ths_probed} 只全失败{detail}），"
                    "pct 分母取不到，两列留空"
                ),
            }
        )
        return {}, False
    raw_amounts, ths_failures, _ths_cut, _ths_trip = fetch_many(
        list(flows), fetch_ths_amount
    )
    amounts: dict[str, dict[str, Decimal]] = {
        code: value  # type: ignore[misc]
        for code, value in raw_amounts.items()
        if value
    }
    if ths_failures:
        gaps.append(
            {
                "code": f"ALL({len(ths_failures)})",
                "field": "main_net_20d_pct/main_net_60d_pct",
                "error": f"同花顺成交额取不到 {len(ths_failures)} 只，pct 留空（净额列不受影响）",
            }
        )
    return amounts, True


def _collect_replay(
    codes: list[str],
    hub_root: Path | None,
    day: date,
    gaps: list[dict[str, str]],
    cause: str,
) -> tuple[dict[str, dict[str, str]] | None, str, Path | None]:
    """东财不可达或整源降级时改走缓存回放，并登记缺口说明来源日期。

    功能：找「文件名日期严格早于目标日」的第一份可用缓存；找到则返回缓存行
        映射、来源日期与路径，并写一条缺口（含六列列名、原因、来源日期、
        非实时说明）；找不到返回 `(None, "", None)`，缺口写「六列留空」。

    参数：
        codes: universe 代码序（用于缺口里的总数）。
        hub_root: 派生层输出根（可能为 None）。
        day: 目标交易日。
        gaps: 缺口记录（原地追加）。
        cause: 改走回放的原因（整源不可达 / 部分失败率超限判降级），原样写进缺口。

    返回：
        `(replay_rows, date_stamp, path)`；未回放时后两项为空。

    异常：无。

    副作用：读若干缓存 CSV；修改 gaps。
    """
    found = _find_replay_cache(hub_root, day)
    field = "/".join(REPLAY_SIX_COLUMNS)
    if found is None:
        gaps.append(
            {
                "code": f"ALL({len(codes)})",
                "field": field,
                "error": (
                    f"{cause}，20/60 日六列留空；缓存目录也没有可用回放文件，"
                    "未启用回放；不拿其他源顶"
                ),
            }
        )
        return None, "", None
    replay, stamp, path = found
    dated = f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:]}"
    filled = sum(1 for code in codes if any(_replay_columns(replay.get(code)).values()))
    gaps.append(
        {
            "code": f"ALL({len(codes)})",
            "field": field,
            "error": (
                f"{cause}，"
                f"改回放 {dated} 的 moneyflow 缓存（{path}，六列至少一列非空 {filled} 只），"
                f"非实时值、来源日期 {dated}"
            ),
        }
    )
    return replay, stamp, path


def _assemble_row(
    code: str,
    name: str,
    sources: _FlowSources,
    wind_raw: dict[str, list[str]],
    suspension: dict[str, str],
    last_days: dict[str, str],
    day: date,
) -> tuple[dict[str, str], str]:
    """拼一只的 moneyflow 行，并返回 Wind 六列标记。

    功能：腾讯定 1/5 日四列；20/60 日六列实时分支用 `window_columns`，回放
        分支用缓存原样文本（不补 0）且 `flow_last_date` 优先取缓存行原值；
        Wind 六列走 `wind_six`；状态位按停牌标记计算。

    参数：
        code: 6 位代码。
        name: 证券简称。
        sources: 各源取数结果。
        wind_raw: Wind 原始行（Wind 代码→七元组）。
        suspension: 代码→is_suspended。
        last_days: 代码→行情索引 last_day。
        day: 目标交易日。

    返回：
        `(row, wind_mark)`；wind_mark 为 `ok`/`blank`/`placeholder_zero`。

    异常：无。

    副作用：无。
    """
    rank_row = sources.rank.get(code) or {}
    today, five = _tencent_pair(rank_row)
    flow = sources.flows.get(code) or []
    if sources.replay is not None:
        fields = _replay_columns(sources.replay.get(code))
    else:
        fields = window_columns(flow, sources.amounts.get(code) or {})
    wind_values, mark = wind_six(
        wind_raw.get(code + (".SH" if code[0] in "56" else ".SZ"))
    )
    if sources.replay is not None:
        cache_row = sources.replay.get(code) or {}
        flow_last = (
            cache_row.get("flow_last_date") or last_days.get(code) or day.isoformat()
        )
    else:
        flow_last = flow[-1][0] if flow else (last_days.get(code) or day.isoformat())
    row: dict[str, str] = {col: "" for col in MONEYFLOW_OUT_COLUMNS}
    row.update(
        {
            "code": code,
            "name": name,
            "flow_last_date": flow_last,
            "main_net": today,
            "main_net_5d": five,
            "d1_tx": today,
            "d5_tx": five,
        }
    )
    row.update(fields)
    row.update(wind_values)
    suspended = suspension.get(code, "")
    row["main_net_status"] = status_of(row["main_net"], suspended)
    row["main_net_5d_status"] = status_of(row["main_net_5d"], suspended)
    return row, mark


def _append_wind_gaps(
    codes: list[str],
    wind_failures: list[str],
    placeholder_zero: int,
    gaps: list[dict[str, str]],
) -> None:
    """登记 Wind 六列的部分失败与占位 0 缺口。

    参数：
        codes: universe 代码序。
        wind_failures: Wind 失败批说明。
        placeholder_zero: 占位 0 只数。
        gaps: 缺口记录（原地追加）。

    返回：无。

    异常：无。

    副作用：修改 gaps。
    """
    if wind_failures:
        gaps.append(
            {
                "code": f"ALL({len(codes)})",
                # 受影响的是全部六列，列名必须写全——gaps 是给用户看的证据
                "field": "/".join(WIND_COLUMNS),
                # 文案已在 fetch_wind_flow 里聚合好（含异常分布与首例原文），这里不再加前缀
                "error": "；".join(wind_failures[:3]),
            }
        )
    if placeholder_zero:
        gaps.append(
            {
                "code": f"{placeholder_zero}",
                "field": "/".join(WIND_COLUMNS),
                "error": "Wind 四值全 0 且天数为 0，判占位 0，六列留空（不当真实 0）",
            }
        )


def _build_checks(
    rows: list[dict[str, str]],
    sources: _FlowSources,
    wind_blank: int,
    placeholder_zero: int,
    suspension: dict[str, str],
) -> dict[str, object]:
    """汇总 moneyflow 的 checks 统计与来源标记。

    功能：在既有统计键上增加回放标记三项：`fallback_used`（是否走了缓存
        回放）、`fallback_source_date`（回放缓存日期 YYYYMMDD，未回放为空串）、
        `fallback_file`（回放缓存路径，未回放为空串），并补 60 日列非空统计；
        另加 `em_fail_ratio`（东财逐只失败率，三位小数字符串，对账直接可读，
        不必拿 em_failed/rows 自己除）。

    参数：
        rows: 已构建的行。
        sources: 各源取数结果。
        wind_blank: Wind 六列空行只数。
        placeholder_zero: Wind 占位 0 只数。
        suspension: 代码→停牌标记（只取只数）。

    返回：
        checks 字典。

    异常：无。

    副作用：无。
    """
    replay_used = sources.replay is not None
    # 失败率分母用「已判定只数」：熔断后未请求的代码既没成功也没失败，不能计入
    em_total = len(sources.flows) + len(sources.em_failures)
    return {
        "rows": len(rows),
        "tx_rank_got": len(sources.rank),
        "em_available": sources.em_ok,
        "em_probed": sources.em_probed,
        "em_fetched": len(sources.flows),
        "em_failed": len(sources.em_failures),
        "em_fail_ratio": f"{_fail_ratio(len(sources.em_failures), em_total):.3f}",
        "ths_available": sources.ths_ok,
        "ths_amount_got": len(sources.amounts),
        "fallback_used": replay_used,
        "fallback_source_date": sources.replay_date if replay_used else "",
        "fallback_file": str(sources.replay_file) if sources.replay_file else "",
        "main_net_nonnull": sum(1 for row in rows if row["main_net"] != ""),
        "main_net_20d_nonnull": sum(1 for row in rows if row["main_net_20d"] != ""),
        "main_net_20d_pct_nonnull": sum(
            1 for row in rows if row["main_net_20d_pct"] != ""
        ),
        "main_net_60d_nonnull": sum(1 for row in rows if row["main_net_60d"] != ""),
        "main_net_60d_pct_nonnull": sum(
            1 for row in rows if row["main_net_60d_pct"] != ""
        ),
        "wind_nonnull": sum(1 for row in rows if row["wind_main_net_20d"] != ""),
        "wind_blank": wind_blank,
        "wind_placeholder_zero": placeholder_zero,
        "suspended_known": len(suspension),
        "flow_last_date_source": (
            "缓存回放行原值 → 行情索引 last_day → 目标日"
            if replay_used
            else "东财日线末根 → 行情索引 last_day → 目标日"
        ),
        "status_rule": "空=missing；0 且停牌=real；0 且未停牌=zero_unverified；其余 real",
        "unit": "万元（pct 为百分数）",
    }


def _fail_ratio(failed: int, total: int) -> Decimal:
    """算逐只失败率（Decimal，`total` 为 0 时返回 0，不抛除零）。

    参数：
        failed: 失败只数。
        total: 全池只数。

    返回：失败率，0~1 之间。

    异常：无。

    副作用：无。
    """
    if total <= 0:
        return Decimal(0)
    return Decimal(failed) / Decimal(total)


def _failure_distribution(failures: list[tuple[str, str]]) -> str:
    """把逐只失败明细聚合成「异常分布 + 首例原文」一句（口径同 Wind 缺口）。

    功能：`failures` 元素是 `(code, "ExcType: msg")`；按冒号前的异常类型计数，
        只列前 3 类、每类只留首例原文，其余只计数，保证长文案不爆 char 上限。

    参数：
        failures: 逐只失败明细。

    返回：
        `异常分布 ValueError×2、OSError×1；首例原文：ValueError: 非 JSON 响应：…`；
        明细为空时返回空串。

    异常：无。

    副作用：无。
    """
    if not failures:
        return ""
    distribution = Counter(text.split(":", 1)[0] for _code, text in failures)
    dist_text = "、".join(
        f"{name}×{count}" for name, count in distribution.most_common(3)
    )
    return f"异常分布 {dist_text}；首例原文：{failures[0][1]}"


def _partial_fail_gap(
    total: int,
    failed: int,
    rate: Decimal,
    failures: list[tuple[str, str]],
) -> dict[str, str]:
    """组一条「部分失败但未达回放阈值」的缺口记录。

    功能：把失败只数、失败率、受影响的六列与「未启用回放」写全，供当日
        `gaps_<d>.json` 原样落盘——现规则只在整列全空时登记，部分失败曾因此
        完全静默（2026-12-23 有 4332 只六列留空却无一条缺口）。异常分布与
        首例原文一并带出：只报只数看不出是限流、断连还是正文变了。

    参数：
        total: 全池只数。
        failed: 失败只数。
        rate: 失败率（Decimal）。
        failures: 逐只失败明细 `(code, "ExcType: msg")`。

    返回：`{code, field, error}` 形式的缺口记录。

    异常：无。

    副作用：无。
    """
    detail = _failure_distribution(failures)
    tail = f"；{detail}" if detail else ""
    return {
        "code": f"ALL({total})",
        "field": "/".join(REPLAY_SIX_COLUMNS),
        "error": (
            f"东财 fflow 部分失败 {failed}/{total} 只（失败率 {rate:.1%} ≤ 上限 "
            f"{EM_PARTIAL_FAIL_LIMIT:.0%}）：这几只 20/60 日六列留空、未启用回放，"
            f"其余 {total - failed} 只走实时{tail}"
        ),
    }


def _collect_sources(
    codes: list[str],
    gaps: list[dict[str, str]],
    hub_root: Path | None,
    day: date,
    rank: dict[str, dict[str, str]],
) -> _FlowSources:
    """取腾讯排行以外的各路窗口源并组装成 `_FlowSources`。

    功能：四条分支，判据先熔断、后失败率：
        ① 整源不可达（探样全失败）→ 改走缓存回放，登记来源日期与文件；
        ② 连续失败熔断（剩余代码未请求）→ **优先**按熔断处理，再按已取结果决定
           是否回放：有缓存则整日回放且文案前置熔断原因，无缓存则保留实时值 +
           熔断缺口；`fallback_used` 如实反映是否用了缓存；
        ③ 源可用但部分失败率高于 `EM_PARTIAL_FAIL_LIMIT` → 判源降级，同样整日
           改走回放（保持「一天一路源」，不把实时的少数只与缓存混拼），
           实时抓到的只数仍原样留在 `em_fetched` 里备查；
        ④ 正常 → 取同花顺成交额算 pct 分母；有零星失败时**必须**登记一条缺口
           （失败只数、失败率、受影响六列、未启用回放、异常分布），不许静默留空。

    参数：
        codes: universe 代码序。
        gaps: 缺口记录（原地追加）。
        hub_root: 派生层输出根（可能为 None）。
        day: 目标交易日。
        rank: 腾讯排行榜结果。

    返回：
        `_FlowSources`。

    异常：无（单源失败折成缺口）。

    副作用：发起 HTTPS 请求；读缓存 CSV；修改 gaps。
    """
    (
        flows,
        em_ok,
        em_probed,
        em_failures,
        em_probe_error,
        em_cut,
        em_trip_at,
    ) = _collect_em(codes)
    total = len(codes)
    failed = len(em_failures)
    # 失败率分母用「已判定只数」（成功序列 + 失败），熔断后未请求的不计入，
    # 否则熔断会把比例稀释成「看起来还好」
    rate = _fail_ratio(failed, len(flows) + failed)
    tripped = em_ok and em_cut < total
    not_requested = total - em_cut
    degraded = em_ok and not tripped and failed > 0 and rate > EM_PARTIAL_FAIL_LIMIT
    detail = _failure_distribution(em_failures)
    amounts: dict[str, dict[str, Decimal]] = {}
    ths_ok = False
    replay: dict[str, dict[str, str]] | None = None
    replay_date = ""
    replay_file: Path | None = None
    if not em_ok:
        probe_detail = f"；首例原文：{em_probe_error}" if em_probe_error else ""
        cause = f"东财 fflow 整源不可达（探样 {em_probed} 只全失败{probe_detail}）"
        replay, replay_date, replay_file = _collect_replay(
            codes, hub_root, day, gaps, cause
        )
    elif tripped:
        cause = (
            f"东财 fflow 连续失败达 {EM_CONSECUTIVE_FAIL_LIMIT} 只，"
            f"第 {em_trip_at} 只起熔断，剩余 {not_requested} 只未请求"
            f"（已取 {len(flows)} 只）"
        )
        if detail:
            cause = f"{cause}；{detail}"
        replay, replay_date, replay_file = _collect_replay(
            codes, hub_root, day, gaps, cause
        )
    elif degraded:
        cause = (
            f"东财 fflow 部分失败 {failed}/{total} 只（失败率 {rate:.1%} > 上限 "
            f"{EM_PARTIAL_FAIL_LIMIT:.0%}），判源降级"
        )
        if detail:
            cause = f"{cause}；{detail}"
        replay, replay_date, replay_file = _collect_replay(
            codes, hub_root, day, gaps, cause
        )
    else:
        amounts, ths_ok = _collect_ths(flows, gaps)
        if failed:
            gaps.append(_partial_fail_gap(total, failed, rate, em_failures))
    return _FlowSources(
        rank=rank,
        flows=flows,
        amounts=amounts,
        replay=replay,
        replay_date=replay_date,
        replay_file=replay_file,
        em_ok=em_ok,
        em_probed=em_probed,
        em_probe_error=em_probe_error,
        em_failures=em_failures,
        em_cut=em_cut,
        em_trip_at=em_trip_at,
        ths_ok=ths_ok,
    )


def _assemble_rows(
    codes: list[str],
    names: dict[str, str],
    sources: _FlowSources,
    wind_raw: dict[str, list[str]],
    suspension: dict[str, str],
    last_days: dict[str, str],
    day: date,
) -> tuple[list[dict[str, str]], int, int]:
    """按 universe 原序逐只拼行并统计 Wind 六列空/占位 0。

    参数：
        codes: universe 代码序。
        names: 代码→名称。
        sources: 各源取数结果。
        wind_raw: Wind 原始行。
        suspension: 代码→停牌标记。
        last_days: 代码→行情索引 last_day。
        day: 目标交易日。

    返回：
        `(rows, wind_blank, placeholder_zero)`。

    异常：无。

    副作用：无。
    """
    rows: list[dict[str, str]] = []
    placeholder_zero = 0
    wind_blank = 0
    for code in codes:
        row, mark = _assemble_row(
            code,
            names.get(code, ""),
            sources,
            wind_raw,
            suspension,
            last_days,
            day,
        )
        placeholder_zero += 1 if mark == "placeholder_zero" else 0
        wind_blank += 1 if mark == "blank" else 0
        rows.append(row)
    return rows, wind_blank, placeholder_zero


def load_moneyflow(
    src_root: Path,
    day: date,
    hub_root: Path | None = None,
) -> tuple[list[dict[str, str]], dict[str, object], list[dict[str, str]]]:
    """构建 moneyflow 当日份（21 列）。

    功能：腾讯定 1/5 日四列，东财定 20/60 日六列，Wind 出六列校验；腾讯与东财
        都先探样再全量取；东财整源不可达时改走缓存回放降级（`_collect_replay`，
        checks 写明来源日期与文件），缓存也没有才整源留空；状态位结合当日停牌。

    参数：
        src_root: 行情层输入根。
        day: 目标交易日。
        hub_root: 派生层输出根（读快照停牌与行情索引 last_day）。

    返回：
        `(rows, checks, gaps)`。

    异常：
        `DataMissingError`: universe.csv 缺失。
        `ContractError`: 上游列契约不符。

    副作用：发起大量 HTTPS 请求；读 Wind 凭据文件；读（不写）缓存目录；不写文件。
    """
    uni_rows, _u_checks, _u_gaps = universe_a.load_universe(src_root)
    codes = [row["code"] for row in uni_rows]
    names = {row["code"]: row["name"] for row in uni_rows}
    gaps: list[dict[str, str]] = []
    rank = fetch_tx_rank()
    if not rank:
        gaps.append(
            {
                "code": f"ALL({len(codes)})",
                "field": "main_net/main_net_5d/d1_tx/d5_tx",
                "error": "腾讯排行榜不可用，1 日与 5 日四列整列为空（不用东财顶）",
            }
        )
    sources = _collect_sources(codes, gaps, hub_root, day, rank)
    wind_raw, wind_failures = fetch_wind_flow(codes)
    suspension = _load_suspension(hub_root, day)
    last_days = _load_last_days(hub_root, day)
    rows, wind_blank, placeholder_zero = _assemble_rows(
        codes, names, sources, wind_raw, suspension, last_days, day
    )
    _append_wind_gaps(codes, wind_failures, placeholder_zero, gaps)
    checks = _build_checks(rows, sources, wind_blank, placeholder_zero, suspension)
    return rows, checks, gaps
