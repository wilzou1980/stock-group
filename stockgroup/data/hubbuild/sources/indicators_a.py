"""`indicators` 数据集：全池财务指标（最新一期 + 去年同期 + TTM 派生）。

功能：
    复刻 BOT `build_financial_1204.py` 与 12-22 增补口径：
    - 报表期与 TTM 复用 `fin_a`（东财 F10 财务分析 `RPT_F10_FINANCE_MAINFINADATA`
      批量取数，TTM = 本期累计 + 上年年报 − 上年同期累计）；
    - `np_total` / `cf_to_np` 取东财全市场 `RPT_DMSK_FN_INCOME`（利润总额、
      所得税）与 `RPT_DMSK_FN_CASHFLOW`（经营活动现金流净额），按池内最新报告期
      众数那一个季度取数：`np_total = (TOTAL_PROFIT − INCOME_TAX) / 1e8`（亿元，
      固定 2 位），`cf_to_np = NETCASH_OPERATE / np_total`（原值相除，固定 4 位）；
    - `pe_ttm = close / eps_ttm`（`eps_ttm <= 0` 留空，2 位）、`pb = close / bps`
      （`bps <= 0` 留空，4 位）；
    - `pe_status`：`np_ttm` 有值且 < 0 → 亏损；否则 `pe_ttm` 有值 → 正常；
      其余 → 缺数据（与 BOT 12-22 实测 3,144/1,443/19 完全一致）；
    - `cf_to_np_status`：缺利润表 / 净利润为负 / 缺现金流 / 正常；
    - `close` 取 `--src` 的 `quotes_latest.csv`（BOT 取当日收盘快照，12-22 实测
      `000001` 两源同为 11.92）；
    单位：营收/净利 亿元，EPS/BPS/cfps 元，比率 %，PB/PE 倍；按 BOT 保留小数位。

参数：无（模块只定义常量与函数）。
返回：无。
异常：`ContractError`（上游列契约不符）、`DataMissingError`（universe 缺失）。
    单只取数失败折成 gap，不造值。
副作用：发起 HTTPS 请求；只读 `--src` 的 CSV；不写任何文件。

依据：`docs/架构/派生层生产设计_20261223.md` §3.1 行 10、§3.2 ④；BOT
      `build_financial_1204.py`、`finalize_indicators_1222.py`。
"""

from __future__ import annotations

import collections
import urllib.parse
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING

from stockgroup.data import contracts, csvio
from stockgroup.data.hubbuild.sources import fin_a, universe_a
from stockgroup.data.hubbuild.sources.net_a import get_json
from stockgroup.data.hubbuild.sources.numtext import decimal_text, to_decimal

if TYPE_CHECKING:
    from datetime import date
    from pathlib import Path

# 本模块产出的列契约（33 列）
INDICATORS_OUT_COLUMNS: tuple[str, ...] = contracts.INDICATORS_COLUMNS

# 本数据集来源说明（写进 meta.source）
INDICATORS_SOURCE: str = (
    "东财 F10 财务分析 MainFinadata（fin_a 批量取数）+ RPT_DMSK_FN_INCOME/"
    "RPT_DMSK_FN_CASHFLOW（利润总额/所得税/经营现金流）+ 行情层 quotes_latest（close）"
)

# 本数据集口径注记（写进 meta.note）
INDICATORS_NOTE: str = (
    "营收/净利 亿元（保留 2 位，np_total 固定 2 位）；EPS/BPS/cfps 元；"
    "pe_ttm=close/eps_ttm（eps_ttm<=0 留空，负 PE 不写）；cf_to_np=经营现金流/净利润；"
    "pe_status 与 cf_to_np_status 按 BOT 12-22 定义"
)

# 东财 datacenter 批量报表接口
_API_URL: str = "https://datacenter-web.eastmoney.com/api/data/v1/get"

# datacenter 接口必须带 Referer
_HEADERS: dict[str, str] = {"Referer": "https://data.eastmoney.com/"}

# 利润表报表字段（利润总额、所得税）
_INCOME_FIELDS: str = (
    "SECURITY_CODE,REPORT_DATE,TOTAL_PROFIT,INCOME_TAX,REPORT_TYPE_CODE"
)

# 现金流量表报表字段（经营活动现金流净额）
_CASHFLOW_FIELDS: str = "SECURITY_CODE,REPORT_DATE,NETCASH_OPERATE,REPORT_TYPE_CODE"

# 单页行数（全市场约 5,592 行，一页取全）
_PAGE_SIZE: int = 5000

# 翻页上限（防接口异常时死循环）
_MAX_PAGES: int = 50

# 亿元换算
_YI: Decimal = fin_a.YI

# np_total / cf_to_np 的固定小数位（BOT '%.2f' / '%.4f'）
_NP_TOTAL_DECIMALS: int = 2
_CF_TO_NP_DECIMALS: int = 4


def _report_url(report: str, fields: str, period: str, page: int) -> str:
    """拼东财全市场报表的请求地址（按报告期过滤）。

    参数：
        report: 报表名（`RPT_DMSK_FN_INCOME` 等）。
        fields: 逗号分隔的字段串。
        period: 报告期 `YYYY-MM-DD`。
        page: 页码（1 起）。

    返回：
        完整 URL。

    异常：无。

    副作用：无。
    """
    params = {
        "reportName": report,
        "columns": fields,
        "filter": f"(REPORT_DATE='{period}')",
        "pageNumber": str(page),
        "pageSize": str(_PAGE_SIZE),
        "source": "WEB",
        "client": "WEB",
    }
    return _API_URL + "?" + urllib.parse.urlencode(params, safe="(),'=")


def _fetch_report(report: str, fields: str, period: str) -> list[dict[str, str]]:
    """取一张全市场报表某报告期的全部行（按 count 判末页）。

    参数：
        report: 报表名。
        fields: 逗号分隔的字段串。
        period: 报告期 `YYYY-MM-DD`。

    返回：
        行字典列表（值均为字符串）。

    异常：
        `OSError`: 网络全失败。
        `ValueError`: 返回体非法或 `success` 不为真。

    副作用：发起 HTTPS 请求。
    """
    rows: list[dict[str, str]] = []
    total = 0
    for page in range(1, _MAX_PAGES + 1):
        payload = get_json(
            _report_url(report, fields, period, page), _HEADERS, timeout=60, retries=2
        )
        if payload.get("success") is not True:
            raise ValueError(
                f"东财 {report} 返回失败：{str(payload.get('message'))[:80]}"
            )
        result = payload.get("result") or {}
        data = result.get("data") or []
        if not isinstance(data, list):
            break
        for item in data:
            if isinstance(item, dict):
                rows.append(
                    {
                        str(key): ("" if value is None else str(value))
                        for key, value in item.items()
                    }
                )
        total = int(result.get("count") or 0)
        if not data or len(rows) >= total:
            break
    return rows


def _first_by_code(rows: list[dict[str, str]]) -> dict[str, dict[str, str]]:
    """把报表行按代码索引（同一代码多条时取第一条）。

    参数：
        rows: 报表行列表。

    返回：
        `{code: 行字典}`。

    异常：无。

    副作用：无。
    """
    index: dict[str, dict[str, str]] = {}
    for row in rows:
        code = row.get("SECURITY_CODE") or ""
        if code and code not in index:
            index[code] = row
    return index


def _latest_period(series_map: dict[str, list[dict[str, str]]]) -> str:
    """取池内出现最多的最新报告期（众数），作为全市场报表的取数期。

    功能：BOT 12-22 实测 4,604 只为 2026-09-30，另有 1 只 2025-09-30、1 只
        2026-06-30，故取众数而不是最大值，避免个别退市整理股把整表带到旧期。

    参数：
        series_map: `{code: [报表期行]}`（按报告期降序）。

    返回：
        报告期文本 `YYYY-MM-DD`；无数据时为空串。

    异常：无。

    副作用：无。
    """
    counter: collections.Counter[str] = collections.Counter()
    for series in series_map.values():
        if series:
            stamp = (series[0].get(fin_a.DATE_FIELD) or "")[:10]
            if stamp:
                counter[stamp] += 1
    if not counter:
        return ""
    return counter.most_common(1)[0][0]


def _period_row(
    series: list[dict[str, str]],
    year: int,
    mmdd: str,
) -> dict[str, str] | None:
    """在报表期序列里找指定年份与月日的行（取上年同期用）。

    参数：
        series: 报表期行列表。
        year: 年份。
        mmdd: 月日文本，如 `09-30`。

    返回：
        命中的行字典；找不到返回 None。

    异常：无。

    副作用：无。
    """
    for row in series:
        stamp = row.get(fin_a.DATE_FIELD, "")
        if stamp[:4] == str(year) and stamp[5:10] == mmdd:
            return row
    return None


def _yi_text(value: Decimal | None, places: int = 2) -> str:
    """把「元」金额折成「亿元」文本（去尾随零）。

    参数：
        value: 金额（元）或 None。
        places: 小数位。

    返回：
        亿元文本；None 为空串。

    异常：无。

    副作用：无。
    """
    if value is None:
        return ""
    return decimal_text(value / _YI, places)


def _ttm_values(series: list[dict[str, str]]) -> dict[str, Decimal | None]:
    """算四个 TTM 字段的 Decimal 值（EPS、归母净利、扣非净利、营收）。

    参数：
        series: 按报告期降序的报表期行。

    返回：
        `{"eps":…, "np":…, "kcf":…, "rev":…}`，取不到为 None。

    异常：无。

    副作用：无。
    """
    return {
        "eps": fin_a.ttm_value(series, "EPSJB"),
        "np": fin_a.ttm_value(series, "PARENTNETPROFIT"),
        "kcf": fin_a.ttm_value(series, "KCFJCXSYJLR"),
        "rev": fin_a.ttm_value(series, "TOTALOPERATEREVE"),
    }


def _ratio_text(
    numerator: Decimal | None, denominator: Decimal | None, places: int
) -> str:
    """算两个 Decimal 的比值文本（分母缺失或 ≤0 返回空串）。

    参数：
        numerator: 分子。
        denominator: 分母。
        places: 小数位。

    返回：
        比值文本；不可算为空串。

    异常：无。

    副作用：无。
    """
    if numerator is None or denominator is None or denominator <= 0:
        return ""
    return decimal_text(numerator / denominator, places)


def _fixed_text(value: Decimal, places: int) -> str:
    """按固定小数位输出（保留尾随零，对应 BOT 的 `'%.2f'` / `'%.4f'`）。

    参数：
        value: 待格式化数值。
        places: 小数位。

    返回：
        固定小数位的文本（负数带负号）。

    异常：无。

    副作用：无。
    """
    quantum = Decimal(1).scaleb(-places)
    return format(value.quantize(quantum, rounding=ROUND_HALF_UP), "f")


def _is_negative(text: str) -> bool:
    """判一段数值文本是否为负（空值与非数值算「不是负」）。

    参数：
        text: 落盘文本。

    返回：
        为负返回 True。

    异常：无。

    副作用：无。
    """
    value = to_decimal(text)
    return value is not None and value < 0


def _pe_status(pe_text: str, np_ttm_text: str) -> str:
    """按 BOT 12-22 定义归类 pe_status。

    功能：`np_ttm` 有值且 < 0 → `亏损`；否则 `pe_ttm` 有值 → `正常`；其余
        （新上市/停牌/退市整理/eps_ttm 非正）→ `缺数据`。

    参数：
        pe_text: `pe_ttm` 落盘文本。
        np_ttm_text: `np_ttm` 落盘文本（亿元）。

    返回：
        `正常` / `亏损` / `缺数据`。

    异常：无。

    副作用：无。
    """
    np_ttm = to_decimal(np_ttm_text)
    if np_ttm is not None and np_ttm < 0:
        return "亏损"
    if pe_text:
        return "正常"
    return "缺数据"


def _cf_columns(
    income_row: dict[str, str] | None,
    cash_row: dict[str, str] | None,
) -> tuple[str, str, str]:
    """算 np_total / cf_to_np / cf_to_np_status 三列文本。

    功能：BOT 12-22 口径：
        - 利润表缺失或 `TOTAL_PROFIT` 为空 → 三列分别空、空、`缺利润表`；
        - `np_total = (TOTAL_PROFIT − INCOME_TAX) / 1e8`，固定 2 位（净利润为负
          也照写，不置空）；
        - 净利润 ≤ 0 → `cf_to_np` 空、状态 `净利润为负`；
        - 现金流缺失 → `cf_to_np` 空、状态 `缺现金流`；
        - 否则 `cf_to_np = NETCASH_OPERATE / np_total`，固定 4 位、状态 `正常`。

    参数：
        income_row: 利润表该代码的行；缺失为 None。
        cash_row: 现金流量表该代码的行；缺失为 None。

    返回：
        `(np_total, cf_to_np, cf_to_np_status)` 三个文本。

    异常：无。

    副作用：无。
    """
    if income_row is None:
        return "", "", "缺利润表"
    total_profit = to_decimal(income_row.get("TOTAL_PROFIT"))
    if total_profit is None:
        return "", "", "缺利润表"
    income_tax = to_decimal(income_row.get("INCOME_TAX"))
    net = total_profit - (income_tax if income_tax is not None else Decimal(0))
    np_total = _fixed_text(net / _YI, _NP_TOTAL_DECIMALS)
    if net <= 0:
        return np_total, "", "净利润为负"
    cash = to_decimal(cash_row.get("NETCASH_OPERATE")) if cash_row is not None else None
    if cash is None:
        return np_total, "", "缺现金流"
    return np_total, _fixed_text(cash / net, _CF_TO_NP_DECIMALS), "正常"


def _build_row(
    code: str,
    name: str,
    series: list[dict[str, str]],
    close: str,
    cf_columns: tuple[str, str, str],
) -> dict[str, str]:
    """由一只的报表期序列派生 indicators 全部 33 列。

    参数：
        code: 6 位代码。
        name: 名称（优先 F10 简称，回退 universe 名）。
        series: 按报告期降序的报表期行。
        close: 收盘价文本（quotes_latest 的 last）。
        cf_columns: `(np_total, cf_to_np, cf_to_np_status)`。

    返回：
        列序同 `INDICATORS_OUT_COLUMNS` 的行字典。

    异常：无。

    副作用：无。
    """
    latest = series[0]
    stamp = latest.get(fin_a.DATE_FIELD, "")
    year = int(stamp[:4]) if stamp[:4].isdigit() else 0
    last_year = _period_row(series, year - 1, stamp[5:10]) if year else None
    ttm = _ttm_values(series)
    close_dec = to_decimal(close)
    bps = to_decimal(latest.get("BPS"))
    pe_ttm = _ratio_text(close_dec, ttm["eps"], 2)
    np_ttm_text = _yi_text(ttm["np"], 2)
    row: dict[str, str] = {
        "code": code,
        "name": name,
        "report_date": stamp[:10],
        "report_name": latest.get("REPORT_DATE_NAME", ""),
        "eps": decimal_text(latest.get("EPSJB"), 4),
        "eps_ly": decimal_text(last_year.get("EPSJB") if last_year else None, 4),
        "eps_ttm": decimal_text(ttm["eps"], 4),
        "eps_kcf": decimal_text(latest.get("EPSKCJB"), 4),
        "bps": decimal_text(latest.get("BPS"), 4),
        "np_ytd": _yi_text(to_decimal(latest.get("PARENTNETPROFIT"))),
        "np_ly": _yi_text(
            to_decimal(last_year.get("PARENTNETPROFIT")) if last_year else None
        ),
        "np_ttm": np_ttm_text,
        "np_kcf_ytd": _yi_text(to_decimal(latest.get("KCFJCXSYJLR"))),
        "np_kcf_ttm": _yi_text(ttm["kcf"]),
        "rev_ytd": _yi_text(to_decimal(latest.get("TOTALOPERATEREVE"))),
        "rev_ly": _yi_text(
            to_decimal(last_year.get("TOTALOPERATEREVE")) if last_year else None
        ),
        "rev_ttm": _yi_text(ttm["rev"]),
        "rev_yoy": decimal_text(latest.get("TOTALOPERATEREVETZ"), 2),
        "np_yoy": decimal_text(latest.get("PARENTNETPROFITTZ"), 2),
        "kcf_yoy": decimal_text(latest.get("KCFJCXSYJLRTZ"), 2),
        "roe_w": decimal_text(latest.get("ROEJQ"), 2),
        "roe_kcf": decimal_text(latest.get("ROEKCJQ"), 2),
        "net_margin": decimal_text(latest.get("XSJLL"), 2),
        "gross_margin": decimal_text(latest.get("XSMLL"), 2),
        "debt_ratio": decimal_text(latest.get("ZCFZL"), 2),
        "cfps": decimal_text(latest.get("MGJYXJJE"), 4),
        "close": decimal_text(close_dec, 4),
        "pb": _ratio_text(close_dec, bps, 4),
        "pe_ttm": pe_ttm,
        "pe_status": _pe_status(pe_ttm, np_ttm_text),
        "np_total": cf_columns[0],
        "cf_to_np": cf_columns[1],
        "cf_to_np_status": cf_columns[2],
    }
    return row


def _build_checks(
    pool: int,
    returned: int,
    gaps: list[dict[str, str]],
    rows: list[dict[str, str]],
    period: str,
    period_mix: dict[str, int],
    cf_status: collections.Counter[str],
) -> dict[str, object]:
    """组装 indicators 的源侧校验计数（写进 meta.checks）。

    参数：
        pool: universe 只数。
        returned: 实际产出行数。
        gaps: 缺口记录。
        rows: 产出数据行。
        period: 取数报告期。
        period_mix: 各报告期出现次数。
        cf_status: `cf_to_np_status` 分布。

    返回：
        checks 字典。

    异常：无。

    副作用：无。
    """
    status_counter: collections.Counter[str] = collections.Counter(
        row["pe_status"] for row in rows
    )
    neg_np_ytd = sum(1 for row in rows if _is_negative(row["np_ytd"]))
    neg_np_ttm = sum(1 for row in rows if _is_negative(row["np_ttm"]))
    neg_kcf_ttm = sum(1 for row in rows if _is_negative(row["np_kcf_ttm"]))
    return {
        "pool": pool,
        "returned": returned,
        "gaps": len(gaps),
        "period": period,
        "period_mix": period_mix,
        "neg_np_ytd": neg_np_ytd,
        "neg_np_ttm": neg_np_ttm,
        "neg_kcf_ttm": neg_kcf_ttm,
        "pe_ttm_empty": sum(1 for row in rows if not row["pe_ttm"]),
        "pe_status": dict(status_counter),
        "pe_status_def": "亏损=np_ttm<0；正常=pe_ttm有值；缺数据=其余",
        "pe_ttm_calc": "close / EPS_TTM（EPS_TTM<=0 留空，负 PE 不写）",
        "cf_to_np": {
            "filled": cf_status.get("正常", 0),
            "neg_np": cf_status.get("净利润为负", 0),
            "missing": cf_status.get("缺利润表", 0),
            "no_cash": cf_status.get("缺现金流", 0),
            "formula": "NETCASH_OPERATE / (TOTAL_PROFIT - INCOME_TAX)",
            "period": period,
            "source": "东财 RPT_DMSK_FN_*",
        },
        "units": "营收/净利 亿元；EPS/BPS/cfps 元；ROE/毛利/净利/负债率 %；PB/PE 倍",
        "close_source": "行情层 quotes_latest.csv 的 last（BOT 取当日快照，12-22 实测同值）",
    }


def _load_close(src_root: Path) -> dict[str, str]:
    """读行情层 `quotes_latest.csv` 的 last 列（代码 → 收盘价文本）。

    参数：
        src_root: 行情层输入根。

    返回：
        `{code: last}`。

    异常：
        `DataMissingError`: 文件缺失（由 `csvio.read_csv` 抛出）。

    副作用：只读一份 CSV。
    """
    path = src_root / "quotes_latest.csv"
    rows = csvio.read_csv(path, contracts.QUOTES_LATEST_COLUMNS)
    return {row["code"]: row.get("last", "") for row in rows}


def _cf_maps(
    period: str,
) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]], list[dict[str, str]]]:
    """取利润表与现金流量表某报告期的行，按代码索引。

    功能：两张表各自失败时折成一条 `ALL` 缺口并返回空字典（对应列的
        status 会落到 `缺利润表` / `缺现金流`），不阻断整表产出。

    参数：
        period: 报告期 `YYYY-MM-DD`；空串表示没有可用报告期。

    返回：
        `(income_map, cash_map, gaps)`。

    异常：无（单表失败折成缺口）。

    副作用：发起 HTTPS 请求。
    """
    if not period:
        return (
            {},
            {},
            [
                {
                    "code": "ALL",
                    "field": "np_total/cf_to_np",
                    "error": "F10 报表期序列为空，无法确定报告期；两列留空",
                }
            ],
        )
    gaps: list[dict[str, str]] = []
    income: dict[str, dict[str, str]] = {}
    cash: dict[str, dict[str, str]] = {}
    for report, fields, target, label in (
        ("RPT_DMSK_FN_INCOME", _INCOME_FIELDS, income, "利润表"),
        ("RPT_DMSK_FN_CASHFLOW", _CASHFLOW_FIELDS, cash, "现金流量表"),
    ):
        try:
            rows = _fetch_report(report, fields, period)
        except (OSError, ValueError) as err:
            gaps.append(
                {
                    "code": "ALL",
                    "field": "np_total/cf_to_np",
                    "error": (
                        f"东财 {report}（{period}）取数失败：{type(err).__name__}: {err}"[
                            :240
                        ]
                    ),
                }
            )
            continue
        target.update(_first_by_code(rows))
        if not target:
            gaps.append(
                {
                    "code": "ALL",
                    "field": "np_total/cf_to_np",
                    "error": f"东财 {report}（{period}）返回 0 行（{label}）",
                }
            )
    return income, cash, gaps


def load_indicators(
    src_dir: Path,
    day: date,
) -> tuple[list[dict[str, str]], dict[str, object], list[dict[str, str]]]:
    """取全池财务指标并派生当日份。

    功能：读 universe（行集与行序）、quotes_latest（close），批量取 F10 报表期
        序列，按众数报告期取全市场利润表/现金流量表，逐只派生 33 列。

    参数：
        src_dir: 行情层输入根。
        day: 目标交易日（决定 F10 报表期上限）。

    返回：
        `(rows, checks, gaps)`。

    异常：
        `DataMissingError`: universe.csv / quotes_latest.csv 缺失。
        `ContractError`: 上游列契约不符。

    副作用：发起 HTTPS 请求；只读上游 CSV。
    """
    universe_rows, _universe_checks, _universe_gaps = universe_a.load_universe(src_dir)
    codes = [row["code"] for row in universe_rows]
    close_map = _load_close(src_dir)
    series_map, gaps = fin_a.fetch_f10_series(codes, day)
    period = _latest_period(series_map)
    income_map, cash_map, cf_gaps = _cf_maps(period)
    gaps.extend(cf_gaps)
    rows: list[dict[str, str]] = []
    cf_status: collections.Counter[str] = collections.Counter()
    for item in universe_rows:
        code = item["code"]
        series = series_map.get(code)
        if not series:
            gaps.append(
                {"code": code, "field": "indicators", "error": "东财 F10 无报表期序列"}
            )
            continue
        cf_columns = _cf_columns(income_map.get(code), cash_map.get(code))
        cf_status[cf_columns[2]] += 1
        # 简称优先取 F10（已 trim，与 BOT 当日份同源）；universe 名带「万  科Ａ」
        # 这类全角双空格，只在 F10 缺名时回退。
        name = series[0].get("SECURITY_NAME_ABBR") or item["name"] or code
        rows.append(_build_row(code, name, series, close_map.get(code, ""), cf_columns))
    period_mix: collections.Counter[str] = collections.Counter(
        row["report_date"] for row in rows
    )
    checks = _build_checks(
        len(codes), len(rows), gaps, rows, period, dict(period_mix), cf_status
    )
    return rows, checks, gaps
