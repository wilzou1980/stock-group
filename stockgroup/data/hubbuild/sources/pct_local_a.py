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
副作用：发起大量 HTTPS 请求（每只一次）；只读上游 CSV；不写任何文件。

依据：`docs/架构/派生层生产设计_20261223.md` §3.1 行 8；BOT `build_pct_local.py`。
"""

from __future__ import annotations

import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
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

# 本数据集来源说明（写进 meta.source）
PCT_LOCAL_SOURCE: str = (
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

# 并发数（BOT 同款 6；再高会被东财限流）
WORKERS: int = 6

# 单只最多尝试次数与重试前等待（首轮 4606 只里 4 只瞬断，重试即可取到）
ATTEMPTS: int = 2
RETRY_DELAY_S: float = 0.4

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

    副作用：发起一次 HTTPS 请求。
    """
    payload = get_json(_series_url(code), _API_HEADERS)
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

    功能：`fetch_series` 遇网络错按 `ATTEMPTS` 次重试（每次隔
        `RETRY_DELAY_S`），仍失败才把 `OSError` 抛给调用方。

    参数：
        code: 6 位代码。

    返回：
        `rank_percent` 的字典。

    异常：
        `ValueError`: 东财无该只 PE_TTM 序列。
        `OSError`: `ATTEMPTS` 次网络尝试全失败。

    副作用：发起 1～`ATTEMPTS` 次 HTTPS 请求；重试间隔内 sleep。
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


def load_pct_local(
    src_root: Path,
    day: date,
) -> tuple[list[dict[str, str]], dict[str, object], list[dict[str, str]]]:
    """构建 pct_local 当日份（9 列）。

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
    results: dict[str, dict[str, str]] = {}
    failed: list[tuple[str, str]] = []
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(_fetch_one, code): code for code in codes}
        for future in as_completed(futures):
            code = futures[future]
            try:
                results[code] = future.result()
            except (OSError, ValueError, TypeError) as err:
                failed.append((code, f"{type(err).__name__}: {err}"[:120]))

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
    if len(failed) > _GAP_LIMIT:
        gaps.append(
            {
                "code": f"ALL({len(failed) - _GAP_LIMIT})",
                "field": "pe_pct_5y",
                "error": f"另有 {len(failed) - _GAP_LIMIT} 只取数失败未逐条列出",
            }
        )

    end_days = sorted({row["as_of_date"] for row in rows if row["as_of_date"]})
    checks: dict[str, object] = {
        "rows": len(rows),
        "fetched": len(results),
        "fetch_failed": len(failed),
        "pct_nonnull": sum(1 for row in rows if row["pe_pct_5y"] != ""),
        "reliable": sum(1 for row in rows if row["pe_reliable"] == "1"),
        "n_below_min": sum(
            1 for row in rows if row["pe_n"].isdigit() and int(row["pe_n"]) < MIN_POINTS
        ),
        "min_points": MIN_POINTS,
        "workers": WORKERS,
        "as_of_date_mode": "序列最后交易日（数据驱动；BOT 原写死 2026-11-23）",
        "as_of_date_last": end_days[-1] if end_days else "",
        "as_of_date_first": end_days[0] if end_days else "",
    }
    return rows, checks, gaps
