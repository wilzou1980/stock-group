"""东财 F10 财务分析取数与 TTM 派生（派生层共用）。

功能：
    给 `valuation_a`（缺 `indicators` 文件时的现场兜底）与 W3 `indicators_a`
    提供同一份东财 F10 财务分析数据的取数入口，口径逐条复刻 BOT
    `build_financial_1204.py`（12-22 口径）：

    - 报表接口：`RPT_F10_FINANCE_MAINFINADATA`，按 `SECUCODE in (...)` 批量
      取池内代码，`REPORT_DATE` 限定在目标日往前 `TTM_YEARS_BACK` 年以内；
    - TTM：`本期累计 + 上年年报 − 上年同期累计`；年报期（`12-31`）与 BOT
      同口径返回空，任一项为空也返回空；
    - `eps_ttm` 4 位、`rev_ttm`（亿元）2 位、`pe_ttm = close / eps_ttm`
      （`eps_ttm <= 0` 留空、2 位），全程 `Decimal` + `ROUND_HALF_UP`。

    公共入口（W3 `indicators_a` 直接复用，不重复造轮子）：
    - `fetch_f10_series(codes, day)`：批量取原始报表期序列（按日期降序）；
    - `ttm_value(series, key)`：按 BOT 口径算单个字段的 TTM；
    - `fetch_valuation_metrics(codes, snapshot_map, day)`：valuation 所需的
      `pe_ttm/eps_ttm/rev_ttm/report_date` 派生结果。

参数：无（模块只定义常量与函数）。
返回：无。
异常：见各函数。
副作用：发起 HTTPS 请求；只读本地输入；不写任何文件。

依据：`docs/架构/派生层生产设计_20261223.md` §3.1 行 7；BOT
      `build_financial_1204.py`。
"""

from __future__ import annotations

import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from decimal import Decimal

from stockgroup.data.hubbuild.sources.net_a import get_json
from stockgroup.data.hubbuild.sources.numtext import decimal_text, to_decimal

# 东财 F10 财务分析接口（批量用 SECUCODE in 条件，按报告期降序）
F10_URL: str = (
    "https://datacenter.eastmoney.com/securities/api/data/v1/get"
    "?reportName=RPT_F10_FINANCE_MAINFINADATA&columns=%s&filter=%s"
    "&pageNumber=%d&pageSize=500&sortTypes=-1&sortColumns=REPORT_DATE"
)

# datacenter 接口必须带 Referer（与 BOT build_financial_1204.py 一致）
F10_HEADERS: dict[str, str] = {"Referer": "https://emweb.securities.eastmoney.com/"}

# 取数字段（与 BOT COLS 完全相同；EPS/BPS/营收/净利/同比/ROE/毛利率/负债率等）
F10_COLUMNS: str = (
    "SECURITY_CODE,SECURITY_NAME_ABBR,REPORT_DATE,REPORT_DATE_NAME,EPSJB,EPSKCJB,"
    "BPS,TOTALOPERATEREVE,PARENTNETPROFIT,KCFJCXSYJLR,TOTALOPERATEREVETZ,"
    "PARENTNETPROFITTZ,KCFJCXSYJLRTZ,ROEJQ,ROEKCJQ,XSJLL,XSMLL,ZCFZL,"
    "MGJYXJJE,TOTAL_SHARE"
)

# 单批代码数：40 只 × 最多约 12 期 ≈ 480 行，不超过 pageSize=500
F10_BATCH: int = 40

# 每批最多翻页数（防死循环；正常 1 页，极端多期时兜底）
F10_MAX_PAGES: int = 6

# 批量并发数（与 BOT 8 一致）
F10_WORKERS: int = 8

# 单次 HTTP 重试轮数（在 net_a 通用重试之上限一轮即可）
F10_RETRIES: int = 2

# 单请求超时秒数
F10_TIMEOUT: int = 20

# TTM 需要往前取的年数：最新期 + 上年同期 + 上年年报，2 个自然年足够
TTM_YEARS_BACK: int = 2

# 亿元换算（营收/净利单位为元，落盘单位为亿元）
YI: Decimal = Decimal(100000000)

# 每股收益字段（东财基本每股收益）
EPS_FIELD: str = "EPSJB"

# 营业总收入字段（东财累计值，元）
REV_FIELD: str = "TOTALOPERATEREVE"

# F10 报表期日期字段
DATE_FIELD: str = "REPORT_DATE"


def _code_suffix(code: str) -> str:
    """按代码首位拼东财 SECUCODE 后缀：6→SH、0/3→SZ、其余 BJ。

    参数：
        code: 6 位代码。

    返回：
        `SH`/`SZ`/`BJ`。

    异常：无。

    副作用：无。
    """
    if code.startswith("6"):
        return "SH"
    if code[0] in "03":
        return "SZ"
    return "BJ"


def _batch_filter(codes: list[str], day: date) -> str:
    """拼东财 F10 的 filter 条件串（SECUCODE 列表 + 报告期上下限）。

    功能：下限取 `day.year - TTM_YEARS_BACK` 年 1 月 1 日（保证上年年报与
        上年同期都在内），上限取目标日（历史回测不拿目标日之后的报表期）。

    参数：
        codes: 本批 6 位代码。
        day: 目标交易日。

    返回：
        未编码的 filter 字符串。

    异常：无。

    副作用：无。
    """
    start = date(day.year - TTM_YEARS_BACK, 1, 1).isoformat()
    secucodes = ",".join(f'"{code}.{_code_suffix(code)}"' for code in codes)
    return (
        f"(SECUCODE in ({secucodes}))"
        f"(REPORT_DATE>='{start}')(REPORT_DATE<='{day.isoformat()}')"
    )


def _normalise_row(raw: dict[str, object]) -> dict[str, str]:
    """把东财返回的一行 JSON 统一成 `字段→文本`（None 写空串）。

    参数：
        raw: 接口返回的原始行字典。

    返回：
        值全为字符串的行字典。

    异常：无。

    副作用：无。
    """
    return {
        str(key): ("" if value is None else str(value)) for key, value in raw.items()
    }


def _fetch_batch(codes: list[str], day: date) -> list[dict[str, str]]:
    """取一批代码的 F10 财务分析报表期行（按页翻完）。

    功能：按 `F10_URL` 请求并校验 `success=true`；`result` 为空视作该批代码
        没有报表数据，返回空列表；`pages` 大于 1 时继续翻页（最多
        `F10_MAX_PAGES` 页）。

    参数：
        codes: 本批 6 位代码。
        day: 目标交易日。

    返回：
        报表期行列表；接口正常但没有数据时为空列表。

    异常：
        `OSError`: 网络全失败。
        `ValueError`: 返回体非法或 `success` 不为真。

    副作用：发起 HTTPS 请求。
    """
    quoted = urllib.parse.quote(_batch_filter(codes, day))
    rows: list[dict[str, str]] = []
    pages = 1
    for page in range(1, F10_MAX_PAGES + 1):
        payload = get_json(
            F10_URL % (F10_COLUMNS, quoted, page),
            F10_HEADERS,
            timeout=F10_TIMEOUT,
            retries=F10_RETRIES,
        )
        if payload.get("success") is not True:
            raise ValueError(f"东财 F10 返回失败：{str(payload.get('message'))[:80]}")
        result = payload.get("result") or {}
        if not isinstance(result, dict):
            break
        data = result.get("data") or []
        for item in data:
            if isinstance(item, dict):
                rows.append(_normalise_row(item))
        pages = int(result.get("pages") or 1)
        if page >= pages:
            break
    return rows


def _fetch_later_batches(
    groups: list[list[str]],
    day: date,
) -> tuple[dict[int, list[dict[str, str]]], dict[int, str]]:
    """并发取首批之后的各批 F10 行，返回成功行与失败原因。

    参数：
        groups: 分批后的代码组（下标 0 为首批，已单独取过）。
        day: 目标交易日。

    返回：
        `(batch_rows, failures)`：下标→行列表、下标→错误文本。

    异常：无（单批异常折成失败记录）。

    副作用：发起多次 HTTPS 请求。
    """
    batch_rows: dict[int, list[dict[str, str]]] = {}
    failures: dict[int, str] = {}
    with ThreadPoolExecutor(max_workers=F10_WORKERS) as pool:
        futures = {
            pool.submit(_fetch_batch, group, day): index
            for index, group in enumerate(groups)
            if index > 0
        }
        for future in as_completed(futures):
            index = futures[future]
            try:
                batch_rows[index] = future.result()
            except (OSError, ValueError, TypeError, KeyError) as err:
                failures[index] = f"{type(err).__name__}: {err}"[:120]
    return batch_rows, failures


def _merge_batches(
    groups: list[list[str]],
    batch_rows: dict[int, list[dict[str, str]]],
    failures: dict[int, str],
    series: dict[str, list[dict[str, str]]],
    gaps: list[dict[str, str]],
) -> None:
    """把各批返回行并入代码→行列表，失败批登记 BATCH 缺口。

    参数：
        groups: 分批后的代码组。
        batch_rows: 下标→成功行列表。
        failures: 下标→失败原因。
        series: 输出的代码→行列表（原地追加）。
        gaps: 缺口记录（原地追加）。

    返回：无。

    异常：无。

    副作用：修改 series 与 gaps。
    """
    for index, group in enumerate(groups):
        if index in failures:
            gaps.append(
                {
                    "code": f"BATCH({len(group)})",
                    "field": "pe_ttm/ps_ttm/eps_ttm/rev_ttm",
                    "error": f"东财 F10 批量取数失败（{group[0]} 等 {len(group)} 只）：{failures[index]}",
                }
            )
            continue
        for item in batch_rows.get(index, []):
            code = item.get("SECURITY_CODE", "")
            if code:
                series.setdefault(code, []).append(item)


def fetch_f10_series(
    codes: list[str],
    day: date,
) -> tuple[dict[str, list[dict[str, str]]], list[dict[str, str]]]:
    """批量取 F10 报表期原始行，返回代码→行列表（日期降序）与缺口记录。

    功能：先把池内代码按 `F10_BATCH` 分批；首批先串行探样，失败即判整源不可
        达并登记一条 `ALL(N)` 缺口（不再对余下批次发请求）；首批成功则其余
        批次并发取数，单批失败登记 `BATCH(k)` 缺口并继续；接口正常但某只
        无任何报表期的，逐只登记缺口。

    参数：
        codes: universe 代码序（保持顺序）。
        day: 目标交易日。

    返回：
        `(series_map, gaps)`：series_map 为 `{code: [报表期行]}`，每只的行已按
        `REPORT_DATE` 降序；gaps 为 `{code, field, error}` 列表。

    异常：无（单批异常折成缺口记录）。

    副作用：发起多次 HTTPS 请求。
    """
    groups = [codes[i : i + F10_BATCH] for i in range(0, len(codes), F10_BATCH)]
    series: dict[str, list[dict[str, str]]] = {}
    gaps: list[dict[str, str]] = []
    if not groups:
        return series, gaps
    try:
        first_rows = _fetch_batch(groups[0], day)
    except (OSError, ValueError, TypeError, KeyError) as err:
        gaps.append(
            {
                "code": f"ALL({len(codes)})",
                "field": "pe_ttm/ps_ttm/eps_ttm/rev_ttm",
                "error": (
                    f"东财 F10 财务分析整源不可达（探样 {len(groups[0])} 只全失败："
                    f"{type(err).__name__}: {err}）"[:240]
                ),
            }
        )
        return series, gaps
    batch_rows, failures = _fetch_later_batches(groups, day)
    batch_rows[0] = first_rows
    _merge_batches(groups, batch_rows, failures, series, gaps)
    for code in codes:
        if code not in series:
            gaps.append(
                {
                    "code": code,
                    "field": "pe_ttm/ps_ttm/eps_ttm/rev_ttm",
                    "error": "东财 F10 财务分析无该只报表数据",
                }
            )
    for items in series.values():
        items.sort(key=lambda row: row.get(DATE_FIELD, ""), reverse=True)
    return series, gaps


def _period_row(
    series: list[dict[str, str]],
    year: int,
    mmdd: str,
) -> dict[str, str] | None:
    """在报表期序列里找指定年份与月日的行。

    参数：
        series: 报表期行列表。
        year: 年份（公历）。
        mmdd: 月日文本，如 `09-30`、`12-31`。

    返回：
        命中的行字典；找不到返回 None。

    异常：无。

    副作用：无。
    """
    for row in series:
        stamp = row.get(DATE_FIELD, "")
        if stamp[:4] == str(year) and stamp[5:10] == mmdd:
            return row
    return None


def ttm_value(series: list[dict[str, str]], key: str) -> Decimal | None:
    """按 BOT 口径算单个字段的 TTM（本期累计 + 上年年报 − 上年同期累计）。

    功能：取序列首行为最新期；年报期（`12-31`）与 BOT 同口径返回 None；
        缺上年同期或上年年报、或任一值不可解析时返回 None。

    参数：
        series: 按 `REPORT_DATE` 降序的报表期行。
        key: 东财字段名（如 `EPSJB`、`TOTALOPERATEREVE`）。

    返回：
        TTM 的 Decimal 或 None。

    异常：无。

    副作用：无。
    """
    if not series:
        return None
    latest = series[0]
    stamp = latest.get(DATE_FIELD, "")
    if len(stamp) < 10:
        return None
    mmdd = stamp[5:10]
    if mmdd == "12-31":
        return None
    year = int(stamp[:4])
    last_year = _period_row(series, year - 1, mmdd)
    prev_fy = _period_row(series, year - 1, "12-31")
    if last_year is None or prev_fy is None:
        return None
    head = to_decimal(latest.get(key))
    base = to_decimal(prev_fy.get(key))
    tail = to_decimal(last_year.get(key))
    if head is None or base is None or tail is None:
        return None
    return head + base - tail


def _derive_metrics(
    series: list[dict[str, str]],
    snapshot_row: dict[str, str],
) -> dict[str, str]:
    """由一只的报表期序列派生 valuation 所需指标文本。

    功能：`eps_ttm` 4 位、`rev_ttm` 由元折亿元 2 位、`pe_ttm = close / eps_ttm`
        2 位（`close` 取快照 `last`，`eps_ttm <= 0` 或空则 `pe_ttm` 留空）。

    参数：
        series: 按日期降序的报表期行（非空）。
        snapshot_row: 当日收盘快照行（取 `last`）。

    返回：
        `{report_date, eps_ttm, rev_ttm, pe_ttm}` 文本字典。

    异常：无。

    副作用：无。
    """
    eps = ttm_value(series, EPS_FIELD)
    revenue = ttm_value(series, REV_FIELD)
    close = to_decimal(snapshot_row.get("last"))
    pe_text = ""
    if close is not None and eps is not None and eps > 0:
        pe_text = decimal_text(close / eps, 2)
    return {
        "report_date": series[0].get(DATE_FIELD, "")[:10],
        "eps_ttm": decimal_text(eps, 4),
        "rev_ttm": decimal_text(revenue / YI, 2) if revenue is not None else "",
        "pe_ttm": pe_text,
    }


def fetch_valuation_metrics(
    codes: list[str],
    snapshot_map: dict[str, dict[str, str]],
    day: date,
) -> tuple[dict[str, dict[str, str]], list[dict[str, str]]]:
    """取全池 F10 报表并派生 pe_ttm/eps_ttm/rev_ttm，返回指标行映射与缺口。

    功能：调 `fetch_f10_series` 取原始报表期，逐只按 BOT 口径派生四项文本；
        值缺失的只留空不写 0；取数缺口原样带出。

    参数：
        codes: universe 代码序。
        snapshot_map: 当日收盘快照（代码→行，取 `last` 作 close）。
        day: 目标交易日。

    返回：
        `(metrics, gaps)`：metrics 为 `{code: {report_date, eps_ttm, rev_ttm, pe_ttm}}`。

    异常：无（取数失败折成 gaps）。

    副作用：发起多次 HTTPS 请求。
    """
    series_map, gaps = fetch_f10_series(codes, day)
    metrics: dict[str, dict[str, str]] = {}
    for code, series in series_map.items():
        if not series:
            continue
        metrics[code] = _derive_metrics(series, snapshot_map.get(code) or {})
    return metrics, gaps
