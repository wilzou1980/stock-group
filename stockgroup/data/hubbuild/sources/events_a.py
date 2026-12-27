"""`lhb` / `block` 数据集：龙虎榜与大宗交易当日份（东财 datacenter，按交易日）。

功能：
    复刻 BOT `build_events_1201.py` 的两张表口径（不过滤板块、不排除北交所/ETF，
    源端当日有谁记谁）：
    - 龙虎榜 `RPT_DAILYBILLBOARD_DETAILSNEW`：10 列；金额 `/1e4` 折万元保留 2 位，
      买卖额与成交额缺值按 0 写，净额缺值时用「买入 − 卖出」补；排序
      `-(净额), code`；
    - 大宗交易 `RPT_DATA_BLOCKTRADE`：11 列；成交额 `/1e4` 折万元 2 位，
      `vol` 取整数形态，价格/折溢价/涨跌幅原样透传；排序 `-(成交额), code`；
    - 两张表都按 `columns=ALL`、`pageSize=3000` 取，`len(结果) >= count` 判末页；
      数值一律按源端文本经 `Decimal` 处理（`json.loads(..., parse_float=str)`），
      全程不出现 float；
    - 当日无记录（非交易日/空表）产出 0 行，不报错。

参数：无（模块只定义常量与函数）。
返回：无。
异常：`ValueError`（返回体非法或 `success` 不为真）、`OSError`（网络全失败）。
副作用：发起 HTTPS 请求；不写任何文件。

依据：`docs/架构/派生层生产设计_20261223.md` §3.1 行 11-12、§3.2 ⑤；BOT
      `数据整理员/data/build_events_1201.py`。
"""

from __future__ import annotations

import json
import urllib.parse
from decimal import Decimal
from typing import TYPE_CHECKING

from stockgroup.data import contracts
from stockgroup.data.hubbuild.sources.net_a import get_text
from stockgroup.data.hubbuild.sources.numtext import decimal_text, int_text, to_decimal

if TYPE_CHECKING:
    from datetime import date

# 本模块产出的列契约
LHB_OUT_COLUMNS: tuple[str, ...] = contracts.LHB_COLUMNS
BLOCK_OUT_COLUMNS: tuple[str, ...] = contracts.BLOCK_COLUMNS

# 龙虎榜来源说明（写进 meta.source）
LHB_SOURCE: str = "东财 datacenter-web RPT_DAILYBILLBOARD_DETAILSNEW（按交易日）"

# 大宗交易来源说明（写进 meta.source）
BLOCK_SOURCE: str = "东财 datacenter-web RPT_DATA_BLOCKTRADE（按交易日）"

# 两张表的口径注记
EVENTS_NOTE: str = (
    "金额单位万元（源端元 /1e4，保留 2 位）；vol=股；change_pct 为 %；"
    "premium_pct 为源端比值（-0.0090 即 -0.90%）；数值列原样透传、不乘不除；"
    "不过滤板块，当日有记录即入表"
)

# 东财 datacenter 批量报表接口
_API_URL: str = "https://datacenter-web.eastmoney.com/api/data/v1/get"

# datacenter 接口必须带 Referer
_HEADERS: dict[str, str] = {"Referer": "https://data.eastmoney.com/"}

# 单页行数（与 BOT 一致；断页看 count，不看 pageSize）
_PAGE_SIZE: int = 3000

# 翻页上限（防接口异常时死循环）
_MAX_PAGES: int = 100

# 万元换算
_WAN: Decimal = Decimal(10000)

# 金额类列的小数位
_AMOUNT_PLACES: int = 2


def _report_url(report: str, trade_date: date, page: int) -> str:
    """拼东财按交易日取数的报表地址。

    参数：
        report: 报表名。
        trade_date: 交易日。
        page: 页码（1 起）。

    返回：
        完整 URL。

    异常：无。

    副作用：无。
    """
    params = {
        "reportName": report,
        "columns": "ALL",
        "filter": f"(TRADE_DATE='{trade_date.isoformat()}')",
        "pageNumber": str(page),
        "pageSize": str(_PAGE_SIZE),
        "source": "WEB",
        "client": "WEB",
        "sortColumns": "TRADE_DATE",
        "sortTypes": "-1",
    }
    return _API_URL + "?" + urllib.parse.urlencode(params, safe="(),'=")


def _fetch_report(report: str, trade_date: date) -> list[dict[str, str]]:
    """取某报表某交易日的全部行（按 count 判末页）。

    功能：用 `get_text` 拿原文，再用 `parse_float=str` / `parse_int=str` 解析，
        保证金额与比率保持源端十进制文本，不被 float 污染。

    参数：
        report: 报表名。
        trade_date: 交易日。

    返回：
        行字典列表（值均为字符串）。

    异常：
        `OSError`: 网络全失败。
        `ValueError`: 返回体不是合法 JSON。

    副作用：发起 HTTPS 请求。
    """
    rows: list[dict[str, str]] = []
    total = 0
    for page in range(1, _MAX_PAGES + 1):
        text = get_text(
            _report_url(report, trade_date, page), _HEADERS, timeout=30, retries=3
        )
        try:
            payload = json.loads(text, parse_float=str, parse_int=str)
        except ValueError as err:
            raise ValueError(f"东财 {report} 返回体不是 JSON：{text[:80]!r}") from err
        if not isinstance(payload, dict):
            break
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


def _wan_text(value: object) -> str:
    """把「元」金额折成「万元」文本（去尾随零）。

    参数：
        value: 源端金额文本/数值；空值视为 0（与 BOT `or 0` 一致）。

    返回：
        万元文本；无法解析时为 `0`。

    异常：无。

    副作用：无。
    """
    amount = to_decimal(value)
    if amount is None:
        amount = Decimal(0)
    return decimal_text(amount / _WAN, _AMOUNT_PLACES)


def _raw_text(value: object) -> str:
    """原样透传一列源端文本（None 写空串）。

    参数：
        value: 源端值。

    返回：
        文本。

    异常：无。

    副作用：无。
    """
    return "" if value is None else str(value)


def _amount_key(text: str) -> Decimal:
    """把金额文本转成可排序的 Decimal（空值按 0）。

    参数：
        text: 金额文本。

    返回：
        `Decimal`。

    异常：无。

    副作用：无。
    """
    value = to_decimal(text)
    return value if value is not None else Decimal(0)


def _lhb_rows(raw: list[dict[str, str]]) -> list[dict[str, str]]:
    """把龙虎榜原行映射成 10 列并排序。

    功能：净额优先取 `BILLBOARD_NET_AMT`（缺则 `BILLBOARD_NET_AM`），两者都缺才
        用「买入 − 卖出」；行按 `-(净额), code` 排序（净额相同再按 code、上榜原因，
        保证两次运行顺序稳定）。

    参数：
        raw: 龙虎榜原行。

    返回：
        10 列行字典列表。

    异常：无。

    副作用：无。
    """
    rows: list[dict[str, str]] = []
    for item in raw:
        code = item.get("SECURITY_CODE") or ""
        if not code:
            continue
        buy = to_decimal(item.get("BILLBOARD_BUY_AMT"))
        sell = to_decimal(item.get("BILLBOARD_SELL_AMT"))
        buy = buy if buy is not None else Decimal(0)
        sell = sell if sell is not None else Decimal(0)
        net = to_decimal(item.get("BILLBOARD_NET_AMT"))
        if net is None:
            net = to_decimal(item.get("BILLBOARD_NET_AM"))
        if net is None:
            net = buy - sell
        rows.append(
            {
                "code": code,
                "name": _raw_text(item.get("SECURITY_NAME_ABBR")),
                "date": _raw_text(item.get("TRADE_DATE"))[:10],
                "reason": _raw_text(item.get("EXPLANATION")),
                "buy_amt": _wan_text(buy),
                "sell_amt": _wan_text(sell),
                "net_amt": _wan_text(net),
                "deal_amt": _wan_text(item.get("BILLBOARD_DEAL_AMT")),
                "change_pct": _raw_text(item.get("CHANGE_RATE")),
                "turnover_rate": _raw_text(item.get("TURNOVERRATE")),
            }
        )
    rows.sort(
        key=lambda row: (-_amount_key(row["net_amt"]), row["code"], row["reason"])
    )
    return rows


def _block_rows(raw: list[dict[str, str]]) -> list[dict[str, str]]:
    """把大宗交易原行映射成 11 列并排序。

    功能：成交额折万元；`vol` 取整数形态；价格/折溢价/涨跌幅/买卖营业部原样
        透传；行按 `-(成交额), code` 排序（同额再按买卖方，保证顺序稳定）。

    参数：
        raw: 大宗交易原行。

    返回：
        11 列行字典列表。

    异常：无。

    副作用：无。
    """
    rows: list[dict[str, str]] = []
    for item in raw:
        code = item.get("SECURITY_CODE") or ""
        if not code:
            continue
        rows.append(
            {
                "code": code,
                "name": _raw_text(item.get("SECURITY_NAME_ABBR")),
                "date": _raw_text(item.get("TRADE_DATE"))[:10],
                "price": _raw_text(item.get("DEAL_PRICE")),
                "vol": int_text(item.get("DEAL_VOLUME")),
                "amount": _wan_text(item.get("DEAL_AMT")),
                "premium_pct": _raw_text(item.get("PREMIUM_RATIO")),
                "buyer": _raw_text(item.get("BUYER_NAME")),
                "seller": _raw_text(item.get("SELLER_NAME")),
                "close": _raw_text(item.get("CLOSE_PRICE")),
                "change_pct": _raw_text(item.get("CHANGE_RATE")),
            }
        )
    rows.sort(
        key=lambda row: (
            -_amount_key(row["amount"]),
            row["code"],
            row["buyer"],
            row["seller"],
        )
    )
    return rows


def load_lhb(
    trade_date: date,
) -> tuple[list[dict[str, str]], dict[str, object], list[dict[str, str]]]:
    """取当日龙虎榜并映射成当日份。

    参数：
        trade_date: 交易日。

    返回：
        `(rows, checks, gaps)`；`checks` 含 `unique_codes` 与 `net_sum_wan`。

    异常：
        `OSError`: 网络全失败。
        `ValueError`: 返回体非法。

    副作用：发起 HTTPS 请求。
    """
    rows = _lhb_rows(_fetch_report("RPT_DAILYBILLBOARD_DETAILSNEW", trade_date))
    net_sum = sum((_amount_key(row["net_amt"]) for row in rows), Decimal(0))
    checks: dict[str, object] = {
        "unique_codes": len({row["code"] for row in rows}),
        "net_sum_wan": decimal_text(net_sum, _AMOUNT_PLACES),
        "unit": "buy_amt/sell_amt/net_amt/deal_amt 万元；change_pct/turnover_rate %",
    }
    return rows, checks, []


def load_block(
    trade_date: date,
) -> tuple[list[dict[str, str]], dict[str, object], list[dict[str, str]]]:
    """取当日大宗交易并映射成当日份。

    参数：
        trade_date: 交易日。

    返回：
        `(rows, checks, gaps)`；`checks` 含 `unique_codes` 与 `amt_sum_wan`。

    异常：
        `OSError`: 网络全失败。
        `ValueError`: 返回体非法。

    副作用：发起 HTTPS 请求。
    """
    rows = _block_rows(_fetch_report("RPT_DATA_BLOCKTRADE", trade_date))
    amt_sum = sum((_amount_key(row["amount"]) for row in rows), Decimal(0))
    checks: dict[str, object] = {
        "unique_codes": len({row["code"] for row in rows}),
        "amt_sum_wan": decimal_text(amt_sum, _AMOUNT_PLACES),
        "unit": "amount 万元；price/close 元；vol 股；premium_pct 为比值；change_pct 为 %",
    }
    return rows, checks, []
