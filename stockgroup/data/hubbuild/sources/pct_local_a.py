"""`pct_local` 数据集：全池 PE 五年分位（东财估值序列 + 本地名次法）。

功能：
    复刻 BOT `build_pct_local.py`（Chief 2026-11-23 裁定口径）：
    - 源：东财 `datacenter-web` 的 `RPT_VALUEANALYSIS_DET`，逐只取 PE_TTM 全序列
      （`pageSize=3000` 一次取全，`sortColumns=TRADE_DATE` 倒序）；
    - 窗口：序列最后交易日回推 5 个自然年（2-29 退 2-28）；
    - 公式：名次法 `pct=(rank-1)/n*100`，rank 为当日值在窗口内正 PE 点里的升序
      名次（1-based），n 为窗口内 PE>0 的点数；
    - 采信：`n>=1000` 且当日 PE>0 → `pe_reliable=1`，否则 0（不放行）；
    - 当日 PE≤0（亏损）→ 分位留空、note 记「当日 PE<=0（亏损），分位不适用」。
    与 BOT 的唯一有意差异：`as_of_date` 取序列最后交易日（数据驱动），BOT 当时
    写死 `2026-11-23`；写死会让任何一天都报同一日期，属缺陷，不复刻。

参数：无（模块只定义函数）。
返回：无。
异常：`DataMissingError`（`universe.csv` 缺失）、`ContractError`（列契约不符）。
副作用：发起大量 HTTPS 请求（每只 ≤3 次、24 并发）；连续失败达
    `PCT_CONSECUTIVE_FAIL_LIMIT` 即熔断停手；只读上游 CSV；不写任何文件。

依据：`docs/架构/派生层生产设计_20261223.md` §3.1 行 8；BOT `build_pct_local.py`。
"""

from __future__ import annotations

import time
import urllib.parse
from collections import Counter, deque
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date as date_cls
from typing import TYPE_CHECKING

from stockgroup.data import contracts
from stockgroup.data.hubbuild.sources import universe_a
from stockgroup.data.hubbuild.sources.net_a import get_json
from stockgroup.data.hubbuild.sources.numtext import decimal_text, to_decimal

if TYPE_CHECKING:
    from datetime import date
    from pathlib import Path

# 本模块产出的列契约（9 列）
PCT_LOCAL_OUT_COLUMNS: tuple[str, ...] = contracts.PCT_LOCAL_COLUMNS

# 本数据集来源说明（写进 meta.source）；按取数路径分两句，由 `PCT_LOCAL_SOURCE`
# 按当前 `PCT_LOCAL_MODE` 取用（见文件末尾的模块级 `__getattr__`）
# history：批量取全市场落本地库再算分位（默认路径）
_SOURCE_HISTORY: str = (
    "东财 RPT_VALUEANALYSIS_DET 按交易日批量取全市场 PE_TTM，落本地 PE 历史库后"
    "按名次法算 5 年分位（pct=(rank-1)/n*100）"
)

# live：逐只取 5 年全序列（原实现路径）
_SOURCE_LIVE: str = (
    "东财 RPT_VALUEANALYSIS_DET 逐只 PE_TTM 全序列，本地按名次法算 5 年分位"
    "（pct=(rank-1)/n*100）"
)

# 本数据集口径注记（写进 meta.note）
PCT_LOCAL_NOTE: str = (
    "窗口为序列最后交易日回推 5 个自然年；n=窗口内 PE>0 点数；"
    "n>=1000 且当日 PE>0 才采信；亏损股分位留空"
)

# 东财估值序列接口
_API_URL: str = "https://datacenter-web.eastmoney.com/api/data/v1/get"

# 该接口必须带 Referer，否则返回 HTML（2026-12-24 实测）
_API_HEADERS: dict[str, str] = {"Referer": "https://data.eastmoney.com/"}

# 单只全序列一次取全（5 年约 1,250 行，3000 足够）
_PAGE_SIZE: int = 3000

# 分位窗口年数
_WINDOW_YEARS: int = 5

# 采信下限点数（Chief 2026-11-23 裁定）
MIN_POINTS: int = 1000

# 生产路径开关：`history` 走本地 PE 历史库（当日 1～2 个批量请求入库 + 逐只索引
# 查询），`live` 是改造前的逐只实现（保留作对拍与故障回退）。
# **不做自动回退**：源侧异常不应悄悄把 2 个请求变成 4606 个请求。
PCT_LOCAL_MODE: str = "history"


def _source_text(mode: str) -> str:
    """按取数路径返回 `meta.source` 文案。

    参数：
        mode: `"history"` 或 `"live"`。

    返回：
        对应路径的来源说明；`history` 说明批量落库，`live` 说明逐只全序列。

    异常：
        ValueError: `mode` 既非 history 也非 live。

    副作用：无。
    """
    if mode == "history":
        return _SOURCE_HISTORY
    if mode == "live":
        return _SOURCE_LIVE
    raise ValueError(f"未知 PCT_LOCAL_MODE：{mode!r}，只能取 history 或 live")


def __getattr__(name: str) -> str:
    """模块级兜底属性：让 `PCT_LOCAL_SOURCE` 随 `PCT_LOCAL_MODE` 动态取值。

    参数：
        name: 被访问的模块属性名。

    返回：
        `PCT_LOCAL_SOURCE` 时返回当前模式对应的来源文案。

    异常：
        AttributeError: 非 `PCT_LOCAL_SOURCE` 的未知属性。

    副作用：无。
    """
    if name == "PCT_LOCAL_SOURCE":
        return _source_text(PCT_LOCAL_MODE)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# 并发数：BOT 用 6，本仓要在单日 25 分钟流水线里跑完 4606 只，实测 24 并发才够
# （6 并发 929.9 s，纯时延、无失败可省）。2026-12-26 对同一批 600 只实测吞吐：
# 4/8/12/16/24/32/48/64 并发 = 8.05/8.18/8.83/8.69/9.19/9.16/9.35/9.47 只/秒
# —— 源侧在 24 并发已饱和（约 9.4 只/秒），再抬高只增加单请求时延，不取。
WORKERS: int = 24

# 单只请求预算：内层不重试（每次只做一次尝试），外层最多 3 次，
# 单次超时 8 s —— 3 次 × 8 s = 单只最坏 24 s，单只请求数严格 ≤3。
PCT_TIMEOUT_S: int = 8
ATTEMPTS: int = 3
RETRY_DELAY_S: float = 0.4

# 连续失败熔断阈值：24 并发 × 3 次重试 = 72 只/满波，阈值必须大于 72，
# 取 100 才不会被一次满波限流误判成「源挂了」。
PCT_CONSECUTIVE_FAIL_LIMIT: int = 100

# 分位与 PE 的落盘小数位
PCT_DECIMALS: int = 4

# 单只缺口在 gaps 文件里的上限，超出只留一条汇总
_GAP_LIMIT: int = 200

# 已知偏差名单（BOT 与 Wind 比对留痕；n<1000 已按规则不放行）
KNOWN_DEV: dict[str, str] = {
    "601083": "已知偏差 -5.35pp（n=718<1000，按规则不采信）",
}


def _series_url(code: str) -> str:
    """拼单只估值序列的请求地址。

    参数：
        code: 6 位代码。

    返回：
        完整 URL（`filter` 里的括号不转义，与 BOT 一致）。

    异常：无。

    副作用：无。
    """
    params = {
        "reportName": "RPT_VALUEANALYSIS_DET",
        "columns": "ALL",
        "quoteColumns": "",
        "filter": f'(SECURITY_CODE="{code}")',
        "pageNumber": "1",
        "pageSize": str(_PAGE_SIZE),
        "sortTypes": "-1",
        "sortColumns": "TRADE_DATE",
        "source": "WEB",
        "client": "WEB",
    }
    return _API_URL + "?" + urllib.parse.urlencode(params, safe="()")


def fetch_series(code: str) -> list[tuple[str, str]]:
    """取单只 PE_TTM 全序列，按日期升序。

    功能：解析 `result.data`，只保留「日期可截 10 位且 PE_TTM 可解析」的行。

    参数：
        code: 6 位代码。

    返回：
        `[(YYYY-MM-DD, PE文本)]`，升序；无有效行时为空列表。

    异常：
        `OSError`: 网络全失败。
        `ValueError`: 返回体不是合法 JSON。

    副作用：发起一次 HTTPS 请求（内层不重试，重试由 `_fetch_one` 的外层做）。
    """
    payload = get_json(
        _series_url(code), _API_HEADERS, timeout=PCT_TIMEOUT_S, retries=1
    )
    if not payload.get("success"):
        raise ValueError(f"{code}: success=false msg={payload.get('message')!r}")
    data = (payload.get("result") or {}).get("data") or []
    series: list[tuple[str, str]] = []
    for item in data:
        day_text = str(item.get("TRADE_DATE") or "")[:10]
        value = to_decimal(item.get("PE_TTM"))
        if len(day_text) == 10 and value is not None:
            series.append((day_text, decimal_text(value, PCT_DECIMALS)))
    series.sort(key=lambda pair: pair[0])
    return series


def window_start(end: date) -> date:
    """回推 5 个自然年；2-29 退到 2-28。

    参数：
        end: 窗口末日。

    返回：
        窗口起始日。

    异常：无。

    副作用：无。
    """
    try:
        return end.replace(year=end.year - _WINDOW_YEARS)
    except ValueError:
        return end.replace(year=end.year - _WINDOW_YEARS, day=28)


def rank_percent(series: list[tuple[str, str]]) -> dict[str, str]:
    """按名次法算当日 PE 的五年分位，返回待落盘的四个字段。

    功能：窗口内取 PE>0 的点数 n 与当日值 cur；`rank=sum(v<cur)+1`，
        `pct=(rank-1)/n*100`（4 位小数）；当日 PE≤0 分位留空并给 note。

    参数：
        series: 升序的 `[(日期, PE文本)]`，非空。

    返回：
        `{"pe_ttm":…, "pe_pct_5y":…, "pe_n":…, "pe_reliable":…, "as_of_date":…,
        "note":…}`。

    异常：无（数值异常折算成留空）。

    副作用：无。
    """
    end_day = date_cls.fromisoformat(series[-1][0])
    start = window_start(end_day)
    current = to_decimal(series[-1][1])
    window = [
        value
        for day_text, text in series
        if date_cls.fromisoformat(day_text) >= start
        for value in (to_decimal(text),)
        if value is not None and value > 0
    ]
    out: dict[str, str] = {
        "pe_ttm": series[-1][1],
        "pe_n": str(len(window)),
        "as_of_date": end_day.isoformat(),
        "pe_pct_5y": "",
        "pe_reliable": "0",
        "note": "",
    }
    if current is None or current <= 0:
        out["note"] = "当日 PE<=0（亏损），分位不适用"
        return out
    if not window:
        out["note"] = "窗口内无正 PE"
        return out
    rank = sum(1 for value in window if value < current) + 1
    percent = (rank - 1) / len(window) * 100
    out["pe_pct_5y"] = decimal_text(percent, PCT_DECIMALS)
    out["pe_reliable"] = "1" if len(window) >= MIN_POINTS else "0"
    return out


def _fetch_one(code: str) -> dict[str, str]:
    """取单只并算出分位字段；无有效序列时抛 `ValueError`。

    功能：`fetch_series` 本身不重试；本函数按 `ATTEMPTS`（3 次）重试，每次隔
        `RETRY_DELAY_S`，仍失败才把 `OSError` 抛给调用方。

    参数：
        code: 6 位代码。

    返回：
        `rank_percent` 的字典。

    异常：
        `ValueError`: 东财无该只 PE_TTM 序列。
        `OSError`: `ATTEMPTS` 次网络尝试全失败。

    副作用：发起 1～`ATTEMPTS` 次 HTTPS 请求（每只 ≤3 次）；重试间隔内 sleep。
    """
    last: Exception | None = None
    for attempt in range(ATTEMPTS):
        try:
            series = fetch_series(code)
        except OSError as err:
            last = err
            if attempt + 1 < ATTEMPTS:
                time.sleep(RETRY_DELAY_S)
            continue
        if not series:
            raise ValueError("东财无 PE_TTM 序列")
        return rank_percent(series)
    raise OSError(f"连续 {ATTEMPTS} 次取数失败: {last}")


def _fetch_all(
    codes: list[str],
) -> tuple[dict[str, dict[str, str]], list[tuple[str, str]], int, int]:
    """并发取全部代码；连续失败达阈值即熔断，不再提交剩余代码。

    功能：维持 `WORKERS × 2` 只在途（滚窗而非整波屏障——整波屏障会被每波最慢
        一只拖住，实测 4606 只多花 200 s 以上），按**提交序**逐只判定成败；
        连续失败计数达到 `PCT_CONSECUTIVE_FAIL_LIMIT` 时停止提交，返回已请求
        边界与触发熔断那只的 1 起序号（与 moneyflow 的 `fetch_many` 同口径）。

    参数：
        codes: 全部待取代码（保持 universe 行序）。

    返回：
        `(results, failures, cut, trip_at)`：
        - results: 成功只的 `{code: rank_percent 字段}`；
        - failures: 已请求且失败的 `[(code, 异常摘要)]`（在途收不回的只不计）；
        - cut: 已提交到的 1 起序号边界（未熔断 = len(codes)）；
        - trip_at: 触发熔断那只的 1 起序号（未熔断 = 0）。

    异常：无（单只异常都折算进 failures）。

    副作用：发起 `len(codes)` 量级的 HTTPS 请求。
    """
    results: dict[str, dict[str, str]] = {}
    failures: list[tuple[str, str]] = []
    consecutive = 0
    cut = len(codes)
    trip_at = 0
    window = WORKERS * 2
    submitted = 0
    pending: deque[tuple[int, Future[dict[str, str]]]] = deque()
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        while submitted < len(codes) and len(pending) < window:
            pending.append((submitted, pool.submit(_fetch_one, codes[submitted])))
            submitted += 1
        while pending:
            index, future = pending.popleft()
            code = codes[index]
            try:
                results[code] = future.result()
                consecutive = 0
            except (OSError, ValueError, TypeError) as err:
                failures.append((code, f"{type(err).__name__}: {err}"[:120]))
                consecutive += 1
            if consecutive >= PCT_CONSECUTIVE_FAIL_LIMIT:
                trip_at = index + 1
                cut = submitted
                # 已提交的在途只照样收结果：它们真的发过请求，失败要计入证据，
                # 不然 fail_ratio 的分母会小于 cut，口径自相矛盾。
                for rest_index, rest_future in pending:
                    rest_code = codes[rest_index]
                    try:
                        results[rest_code] = rest_future.result()
                    except (OSError, ValueError, TypeError) as err:
                        failures.append(
                            (rest_code, f"{type(err).__name__}: {err}"[:120])
                        )
                pending.clear()
                break
            if submitted < len(codes):
                pending.append((submitted, pool.submit(_fetch_one, codes[submitted])))
                submitted += 1
    return results, failures, cut, trip_at


def _failure_summary(
    failures: list[tuple[str, str]],
    attempted: int,
    cut: int,
    trip_at: int,
    total: int,
) -> str:
    """拼「全池失败」聚合缺口文案（失败率 + 异常分布 top3 + 首例原文 + 熔断补充）。

    参数：
        failures: `[(code, 异常摘要)]`，第一项即首例。
        attempted: 已判定只数（成功 + 失败），作失败率分母。
        cut: 已提交边界（1 起）。
        trip_at: 触发熔断那只的 1 起序号（0 表示未熔断）。
        total: 全池只数。

    返回：
        一段中文说明，分号分隔；`failures` 为空时返回空串。

    异常：无。

    副作用：无。
    """
    failed = len(failures)
    if failed == 0:
        return ""
    rate = failed / attempted if attempted else 0.0
    counts = Counter(message.split(":", 1)[0] for _, message in failures)
    distribution = "、".join(f"{name}×{count}" for name, count in counts.most_common(3))
    parts = [
        f"东财估值序列取数失败 {failed}/{attempted} 只（失败率 {rate:.1%}）",
        f"异常分布 {distribution}",
        f"首例原文：{failures[0][1]}",
    ]
    if trip_at:
        parts.append(
            f"连续失败达 {PCT_CONSECUTIVE_FAIL_LIMIT} 只，第 {trip_at} 只起熔断，"
            f"剩余 {total - cut} 只未请求"
        )
    return "；".join(parts)


def load_pct_local(
    src_root: Path,
    day: date,
) -> tuple[list[dict[str, str]], dict[str, object], list[dict[str, str]]]:
    """构建 pct_local 当日份（9 列）。

    功能：按 `PCT_LOCAL_MODE` 分派——`history`（默认）走本地 PE 历史库（当日批量
        入库 + 逐只索引查询）；`live` 走逐只请求东财估值序列（改造前实现）。

    参数：
        src_root: 行情层输入根。
        day: 目标交易日。

    返回：
        `(rows, checks, gaps)`。

    异常：
        `ValueError`: `PCT_LOCAL_MODE` 不是 `history` / `live`。
        `DataMissingError`: universe.csv 缺失，或 history 模式下本地 PE 库不存在。
        `ContractError`: 上游列契约不符。

    副作用：history 发起当日批量请求（一般 2 次）并写本地 PE 库；live 发起
        `len(codes)` 次量级的 HTTPS 请求。
    """
    if PCT_LOCAL_MODE == "history":
        return _load_history(src_root, day)
    if PCT_LOCAL_MODE == "live":
        return _load_live(src_root, day)
    raise ValueError(f"未知 PCT_LOCAL_MODE={PCT_LOCAL_MODE!r}（只允许 history / live）")


def _load_live(
    src_root: Path,
    day: date,
) -> tuple[list[dict[str, str]], dict[str, object], list[dict[str, str]]]:
    """live 路径：逐只请求东财估值序列并现算分位（改造前实现）。

    功能：按 universe 行序逐只取序列算分位；取数失败的只留空并登记缺口；
        行内 `src` 写「东财本地名次法(n=…)」。

    参数：
        src_root: 行情层输入根。
        day: 目标交易日（仅用于缺口与 checks，不参与算法）。

    返回：
        `(rows, checks, gaps)`。

    异常：
        `DataMissingError`: universe.csv 缺失。
        `ContractError`: 上游列契约不符。

    副作用：发起 `len(codes)` 次量级的 HTTPS 请求；不写文件。
    """
    uni_rows, _u_checks, _u_gaps = universe_a.load_universe(src_root)
    codes = [row["code"] for row in uni_rows]
    names = {row["code"]: row["name"] for row in uni_rows}
    total = len(codes)
    results, failed, cut, trip_at = _fetch_all(codes)

    rows: list[dict[str, str]] = []
    gaps: list[dict[str, str]] = []
    for code in codes:
        got = results.get(code)
        if got is None:
            rows.append(
                {
                    "code": code,
                    "name": names.get(code, ""),
                    "pe_ttm": "",
                    "pe_pct_5y": "",
                    "pe_n": "0",
                    "pe_reliable": "0",
                    "as_of_date": "",
                    "src": "取数失败",
                    "note": "见 gaps",
                }
            )
            continue
        note = KNOWN_DEV.get(code, got["note"])
        rows.append(
            {
                "code": code,
                "name": names.get(code, ""),
                "pe_ttm": got["pe_ttm"],
                "pe_pct_5y": got["pe_pct_5y"],
                "pe_n": got["pe_n"],
                "pe_reliable": got["pe_reliable"],
                "as_of_date": got["as_of_date"],
                "src": f"东财本地名次法(n={got['pe_n']})",
                "note": note,
            }
        )

    for code, error in failed[:_GAP_LIMIT]:
        gaps.append({"code": code, "field": "pe_pct_5y", "error": error})
    if failed:
        # 一条聚合缺口：给用户看的证据要能看出规模、类型分布与首例原文
        gaps.append(
            {
                "code": f"ALL({total})",
                "field": "pe_pct_5y",
                "error": _failure_summary(
                    failed, len(results) + len(failed), cut, trip_at, total
                ),
            }
        )

    end_days = sorted({row["as_of_date"] for row in rows if row["as_of_date"]})
    attempted = len(results) + len(failed)
    checks: dict[str, object] = {
        "rows": len(rows),
        "fetched": len(results),
        "fetch_failed": len(failed),
        "fail_ratio": f"{(len(failed) / attempted if attempted else 0.0):.3f}",
        "consecutive_cut": cut if trip_at else 0,
        "pct_nonnull": sum(1 for row in rows if row["pe_pct_5y"] != ""),
        "reliable": sum(1 for row in rows if row["pe_reliable"] == "1"),
        "n_below_min": sum(
            1 for row in rows if row["pe_n"].isdigit() and int(row["pe_n"]) < MIN_POINTS
        ),
        "min_points": MIN_POINTS,
        "mode": "live",
        "workers": WORKERS,
        "as_of_date_mode": "序列最后交易日（数据驱动；BOT 原写死 2026-11-23）",
        "as_of_date_last": end_days[-1] if end_days else "",
        "as_of_date_first": end_days[0] if end_days else "",
    }
    return rows, checks, gaps


def _blank_row(code: str, name: str, src: str) -> dict[str, str]:
    """造一行全空的分位结果（缺口行）。

    参数：
        code: 6 位代码。
        name: 名称。
        src: `src` 列文案（说明为什么空）。

    返回：
        9 列行字典，数值列全空、`pe_n=0`、`pe_reliable=0`。

    异常：无。

    副作用：无。
    """
    return {
        "code": code,
        "name": name,
        "pe_ttm": "",
        "pe_pct_5y": "",
        "pe_n": "0",
        "pe_reliable": "0",
        "as_of_date": "",
        "src": src,
        "note": "见 gaps",
    }


def _load_history(
    src_root: Path,
    day: date,
) -> tuple[list[dict[str, str]], dict[str, object], list[dict[str, str]]]:
    """history 路径：当日全市场批量入库 + 逐只从本地库取序列算分位。

    功能：
        0. 离线优先：先逐只按主键查当日 PE 是否已在库；库内已有该日任意一只的行，
           即认定「当日批量已入库」，**不发 HTTPS、不写本地库**（checks 的
           `offline` 为 True），直接进入第 2 步；库内当日一行都没有（未回填过的
           交易日）才走第 1 步的在线路径（口径与行为不变）；
        1. 取当日全市场 PE_TTM（`filter=(TRADE_DATE='<day>')`，一般 2 个请求）并
           `INSERT OR REPLACE` 入本地库；
        2. 按 universe 行序逐只从库取序列，交给现成的 `rank_percent` 算分位
           （窗口、名次法、`MIN_POINTS`、`KNOWN_DEV`、`src` 文案与 live 路径一字不差）；
        3. 缺口分两类点名：库里整只无序列 →「本地库无该只序列（回填缺失）」；
           当日批量缺该只行 →「当日批量缺该只行…」。

    参数：
        src_root: 行情层输入根。
        day: 目标交易日。

    返回：
        `(rows, checks, gaps)`。

    异常：
        `DataMissingError`: universe.csv 缺失，或本地 PE 库不存在（不回退到 live）。
        `ContractError`: 上游列契约不符。
        `OSError`: 当日批量请求全失败，或接口返回 0 行（拒绝用空批次入库）。

    副作用：写本地 PE 库（仅 `data/pe/`）；发起 2 次量级的 HTTPS 请求。
    """
    from stockgroup.data.hubbuild import pe_history
    from stockgroup.errors import DataMissingError

    db_path = pe_history.PE_DB_PATH
    if not db_path.is_file():
        raise DataMissingError(
            f"本地 PE 库不存在：{db_path}；先跑 "
            "`python -m stockgroup.data.hubbuild.pe_history --backfill`",
        )
    uni_rows, _u_checks, _u_gaps = universe_a.load_universe(src_root)
    codes = [row["code"] for row in uni_rows]
    names = {row["code"]: row["name"] for row in uni_rows}
    total = len(codes)
    day_text = day.isoformat()
    pe_history.reset_request_count()
    conn = pe_history.connect(db_path)
    try:
        # 离线优先：逐只按主键查当日 PE 是否已在库（整表扫要 250 s 量级，逐只只要 0.1 s 量级）。
        # 只要库内已有该日任意一只的行，就认定「当日批量已入库」：既不调 fetch_day 也不调
        # upsert_day —— 零 HTTPS、零写库；当日缺行的那几只按「当日批量缺该只行」点名，
        # 闸门只看 `code in batch_codes`，故离线与在线两条路径的分位口径一字不差。
        # 库内当日一行都没有（未回填过的交易日）才走在线批量取数。
        offline = False
        batch: list[tuple[str, str]] = []
        present = {
            code for code in codes if pe_history.has_day_row(conn, code, day_text)
        }
        if present:
            offline = True
            batch_codes = present
        else:
            batch = pe_history.fetch_day(day)
            if not batch:
                raise OSError(f"{day_text} 批量接口返回 0 行，拒绝用空批次覆盖本地库")
            pe_history.upsert_day(conn, day_text, batch)
            batch_codes = {code for code, _text in batch}

        rows: list[dict[str, str]] = []
        gaps: list[dict[str, str]] = []
        missing_db: list[str] = []
        missing_day: list[str] = []
        fetched = 0
        for code in codes:
            name = names.get(code, "")
            # 按当日截断：历史日回放不得把之后的 PE 点算进「当日」分位
            series = pe_history.series_window(conn, code, until=day_text)
            if not series:
                missing_db.append(code)
                rows.append(_blank_row(code, name, "本地库缺序列"))
                continue
            if code not in batch_codes:
                missing_day.append(code)
            got = rank_percent(series)
            fetched += 1
            rows.append(
                {
                    "code": code,
                    "name": name,
                    "pe_ttm": got["pe_ttm"],
                    "pe_pct_5y": got["pe_pct_5y"],
                    "pe_n": got["pe_n"],
                    "pe_reliable": got["pe_reliable"],
                    "as_of_date": got["as_of_date"],
                    "src": f"东财本地名次法(n={got['pe_n']})",
                    "note": KNOWN_DEV.get(code, got["note"]),
                }
            )

        for code in missing_db[:_GAP_LIMIT]:
            gaps.append(
                {
                    "code": code,
                    "field": "pe_pct_5y",
                    "error": "本地库无该只序列（回填缺失）",
                }
            )
        for code in missing_day[:_GAP_LIMIT]:
            gaps.append(
                {
                    "code": code,
                    "field": "pe_pct_5y",
                    "error": (
                        f"当日批量缺该只行（{day_text} 无 PE_TTM 行，停牌/退市？），"
                        "该只按库内最后交易日计算"
                    ),
                }
            )
        if missing_db or missing_day:
            named = (
                "已逐只点名"
                if max(len(missing_db), len(missing_day)) <= _GAP_LIMIT
                else f"已逐只点名前 {_GAP_LIMIT} 只"
            )
            gaps.append(
                {
                    "code": f"ALL({total})",
                    "field": "pe_pct_5y",
                    "error": (
                        f"本地库缺序列 {len(missing_db)} 只、当日批量缺行 "
                        f"{len(missing_day)} 只（{named}）"
                    ),
                }
            )

        end_days = sorted({row["as_of_date"] for row in rows if row["as_of_date"]})
        checks: dict[str, object] = {
            "rows": len(rows),
            "fetched": fetched,
            "fetch_failed": len(missing_db),
            "fail_ratio": f"{(len(missing_db) / total if total else 0.0):.3f}",
            "consecutive_cut": 0,
            "pct_nonnull": sum(1 for row in rows if row["pe_pct_5y"] != ""),
            "reliable": sum(1 for row in rows if row["pe_reliable"] == "1"),
            "n_below_min": sum(
                1
                for row in rows
                if row["pe_n"].isdigit() and int(row["pe_n"]) < MIN_POINTS
            ),
            "min_points": MIN_POINTS,
            "mode": "history",
            "offline": offline,
            "requests": pe_history.request_count(),
            # 离线时库内当日行数就是当日批量行数（没再发请求，len(batch) 恒 0）
            "batch_rows": len(present) if offline else len(batch),
            "batch_codes": len(batch_codes),
            "missing_db": len(missing_db),
            "missing_day": len(missing_day),
            "db": str(db_path),
            "db_bytes": db_path.stat().st_size,
            "as_of_date_mode": "序列最后交易日（数据驱动；BOT 原写死 2026-11-23）",
            "as_of_date_last": end_days[-1] if end_days else "",
            "as_of_date_first": end_days[0] if end_days else "",
        }
        return rows, checks, gaps
    finally:
        conn.close()
