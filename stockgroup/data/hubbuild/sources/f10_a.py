"""`f10` 数据集：东财 datacenter 两张 F10 报表合成基础资料当日份。

功能：
    复刻 BOT `build_f10_1201_dc2.py`（12-22 口径）：
    - 源：东财 datacenter-web `RPT_F10_BASIC_ORGINFO`（行业/省份/上市日）与
      `RPT_F10_CORETHEME_BOARDTYPE`（概念标签），`pageSize=3000`，按
      `len(结果) >= count` 判末页（不得拿 `pageSize` 断页）；两张表都显式指定
      稳定排序（`SECURITY_CODE` / `SECURITY_CODE,BOARD_RANK`）——不排序时源端翻页
      顺序不稳定，实测会重复 4,841 行、漏掉 4,576 行（000008 的「交运设备」整行丢失），
      且 `len(结果) != count` 即报错，不落残缺数据；
    - 行集：`--src` 的 universe 清单，行序与 universe 一致（按代码升序）；
    - `industry` = `BOARD_NAME_LEVEL` 按 `-` 切分后的中间段（无中间段取首段）；
    - `province` = `PROVINCE`，`listing_date` = `LISTING_DATE` 前 10 位；
    - `boards` = `市场板块|省份|概念1,概念2,…`：概念段只收 `BOARD_TYPE` 非
      「行业/板块」且命中 432 标签白名单（`f10_concepts`）的标签，按
      `BOARD_RANK` 升序拼接，同代码同标签的重复行只保留一个；
    - `name` 取 `quotes_latest` 的当日简称（BOT 取当日快照名，12-22 实测两源
      4,606/4,606 逐字相同），universe 冻结名只作回退并登记 `name_fallback`；
    - `province_changed` 与输出目录上一份 `f10_latest.csv` 比对（同日重跑为空）。
    取数失败或代码不在报表里的逐只记 gaps，不造值、不补 0。

参数：无（模块只定义常量与函数）。
返回：无。
异常：`ContractError`（上游列契约不符）、`DataMissingError`（universe 缺失）；
    其余取数异常由 `get_json` 或本模块转成 gap 记录。
副作用：发起 HTTPS 请求；只读 `--src` 与输出目录上一份 f10；不写任何文件。

依据：`docs/架构/派生层生产设计_20261223.md` §3.1 行 9、§3.2 ③；BOT
      `数据整理员/data/build_f10_1201_dc2.py`。
"""

from __future__ import annotations

import collections
import urllib.parse
from decimal import Decimal
from typing import TYPE_CHECKING

from stockgroup.data import contracts, csvio
from stockgroup.data.hubbuild.sources import f10_concepts, universe_a
from stockgroup.data.hubbuild.sources.net_a import get_json
from stockgroup.data.hubbuild.sources.numtext import to_decimal

if TYPE_CHECKING:
    from datetime import date
    from pathlib import Path

# 本模块产出的列契约（6 列）
F10_OUT_COLUMNS: tuple[str, ...] = contracts.F10_COLUMNS

# 本数据集来源说明（写进 meta.source）
F10_SOURCE: str = (
    "东财 datacenter-web: RPT_F10_BASIC_ORGINFO + RPT_F10_CORETHEME_BOARDTYPE"
)

# 本数据集口径注记（写进 meta.note）
F10_NOTE: str = (
    "industry=BOARD_NAME_LEVEL 中间段；boards=市场板块|省份|概念（BOARD_TYPE 非行业/板块 "
    "且命中 432 标签白名单，按 BOARD_RANK 升序）；name 取 quotes_latest 当日简称；"
    "概念段跨日不可比（源标签时效）"
)

# 东财 datacenter 批量报表接口
_API_URL: str = "https://datacenter-web.eastmoney.com/api/data/v1/get"

# datacenter 接口必须带 Referer，否则可能返回 HTML
_HEADERS: dict[str, str] = {"Referer": "https://data.eastmoney.com/"}

# 组织机构报表字段（行业/省份/上市日）
_ORG_FIELDS: str = "SECURITY_CODE,SECURITY_NAME_ABBR,BOARD_NAME_LEVEL,PROVINCE,LISTING_DATE,SECURITY_TYPE"

# 概念标签报表字段
_THEME_FIELDS: str = "SECURITY_CODE,BOARD_NAME,BOARD_TYPE,BOARD_RANK,IS_PRECISE"

# 单页行数（与 BOT 一致；断页看 count，不看 pageSize）
_PAGE_SIZE: int = 3000

# 翻页上限（防接口异常时死循环；两张表实测 9 页与 38 页）
_MAX_PAGES: int = 200

# 概念白名单（432 个标签，按 BOT f10_20261117 第三段冻结）
_WHITELIST: frozenset[str] = frozenset(f10_concepts.CONCEPT_WHITELIST)

# 视为「行业/板块」而不进概念段的 BOARD_TYPE 取值
_INDUSTRY_TYPES: frozenset[str] = frozenset({"行业", "板块"})

# industry_top 只报前 N 个行业
_INDUSTRY_TOP: int = 15

# 组织机构报表的稳定排序（代码升序；不排序时源端翻页会重复/漏行）
_ORG_SORT: tuple[str, str] = ("SECURITY_CODE", "1")

# 概念标签报表的稳定排序（代码 + 板块名次升序）
_THEME_SORT: tuple[str, str] = ("SECURITY_CODE,BOARD_RANK", "1,1")


def _report_url(report: str, fields: str, page: int, sort: tuple[str, str]) -> str:
    """拼东财 datacenter 报表的分页请求地址。

    功能：`reportName/columns/pageSize/pageNumber` 固定，`filter` 留空（两张 F10
        表都是全市场拉取后再按池过滤），排序取 `sort` 指定的列与方向。

    参数：
        report: 报表名（`RPT_F10_BASIC_ORGINFO` 等）。
        fields: 逗号分隔的字段串。
        page: 页码（1 起）。
        sort: `(sortColumns, sortTypes)` 二元组。

    返回：
        完整 URL。

    异常：无。

    副作用：无。
    """
    params = {
        "reportName": report,
        "columns": fields,
        "pageSize": str(_PAGE_SIZE),
        "pageNumber": str(page),
        "source": "WEB",
        "client": "WEB",
        "sortColumns": sort[0],
        "sortTypes": sort[1],
    }
    return _API_URL + "?" + urllib.parse.urlencode(params, safe="(),'=")


def _fetch_report(
    report: str, fields: str, sort: tuple[str, str]
) -> list[dict[str, str]]:
    """取一张 F10 报表的全量行（按 `len(结果) >= count` 判末页）。

    功能：逐页累加 `result.data`，把值统一成文本（None 写空串）；每页取回后
        与 `result.count` 比较，取满或该页为空即停（不拿 `pageSize` 断页，避免
        源端分页大小变化导致漏行）。取完后若行数与 `count` 不等，说明翻页期间
        源端数据变动（会重复或漏行），直接报错而不落残缺数据。

    参数：
        report: 报表名。
        fields: 逗号分隔的字段串。
        sort: `(sortColumns, sortTypes)` 二元组。

    返回：
        行字典列表（值均为字符串）。

    异常：
        `OSError`: 网络全失败（`get_json` 抛出）。
        `ValueError`: 返回体不是合法 JSON、`success` 不为真，或行数与 `count` 不等。

    副作用：发起多次 HTTPS 请求。
    """
    rows: list[dict[str, str]] = []
    total = 0
    for page in range(1, _MAX_PAGES + 1):
        payload = get_json(
            _report_url(report, fields, page, sort), _HEADERS, timeout=60, retries=2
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
    if total and len(rows) != total:
        raise ValueError(
            f"东财 {report} 翻页结果与 count 不一致（rows={len(rows)} count={total}）："
            "取数期间源端数据变动，请重跑，不落残缺数据"
        )
    return rows


def _industry(level: str) -> str:
    """从 `BOARD_NAME_LEVEL` 取行业（中间段）。

    功能：BOT 口径按 `-` 切分取第二段；只有一段时取该段；空串返回空串。

    参数：
        level: 东财 `BOARD_NAME_LEVEL` 原值。

    返回：
        行业名文本；取不到为空串。

    异常：无。

    副作用：无。
    """
    parts = (level or "").split("-")
    if len(parts) >= 2:
        return parts[1]
    return parts[0] if parts and parts[0] else ""


def _concept_map(theme_rows: list[dict[str, str]]) -> dict[str, list[str]]:
    """按代码归集命中的概念标签（白名单 + 非行业板块 + 按 BOARD_RANK 升序）。

    功能：遍历概念报表行，跳过 `BOARD_TYPE` 为「行业」「板块」的标签，跳过不在
        432 标签白名单里的标签；同一只的概念按 (BOARD_RANK, 标签名) 升序排序；
        源端同代码同标签出现多行时只保留一个（实测有重复行）。

    参数：
        theme_rows: `RPT_F10_CORETHEME_BOARDTYPE` 的行字典列表。

    返回：
        `{code: [概念标签]}`；没有命中标签的代码不在字典里。

    异常：无。

    副作用：无。
    """
    grouped: dict[str, list[tuple[Decimal, str]]] = collections.defaultdict(list)
    for item in theme_rows:
        if str(item.get("BOARD_TYPE")) in _INDUSTRY_TYPES:
            continue
        name = item.get("BOARD_NAME") or ""
        code = item.get("SECURITY_CODE") or ""
        if not name or not code or name not in _WHITELIST:
            continue
        rank = to_decimal(item.get("BOARD_RANK"))
        grouped[code].append((rank if rank is not None else Decimal(0), name))
    result: dict[str, list[str]] = {}
    for code, pairs in grouped.items():
        names = [name for _rank, name in sorted(pairs)]
        result[code] = list(dict.fromkeys(names))
    return result


def _previous_rows(out_dir: Path | None) -> dict[str, dict[str, str]]:
    """读输出目录上一份 `f10_latest.csv`（同口径），用于跨日省份比对。

    功能：文件不存在、列契约不符或读失败时返回空字典（比对退化为空列表，不
        阻断本次构建）。

    参数：
        out_dir: 派生层输出根；None 表示没有输出目录。

    返回：
        `{code: 行字典}`。

    异常：无（读取失败一律折成空字典）。

    副作用：只读一份 CSV。
    """
    if out_dir is None:
        return {}
    path = out_dir / "基础资料" / "f10_latest.csv"
    if not path.is_file():
        return {}
    try:
        rows = csvio.read_csv(path, F10_OUT_COLUMNS)
    except (OSError, ValueError):
        return {}
    return {row["code"]: row for row in rows}


def _province_changed(
    rows: list[dict[str, str]],
    previous: dict[str, dict[str, str]],
) -> list[list[str]]:
    """找出与上一份 f10 相比省份变化的代码。

    功能：两侧省份都非空且不等时记 `[code, name, 旧省份, 新省份]`；省份为空
        （报表缺该字段）不算变更。

    参数：
        rows: 本次产出的行（含 code/name/province）。
        previous: 上一份 f10 的 `{code: 行字典}`。

    返回：
        变更清单，按代码升序。

    异常：无。

    副作用：无。
    """
    changed: list[list[str]] = []
    for row in rows:
        old = previous.get(row["code"])
        if old is None:
            continue
        old_province = old.get("province", "")
        if row["province"] and old_province and row["province"] != old_province:
            changed.append([row["code"], row["name"], old_province, row["province"]])
    changed.sort(key=lambda item: item[0])
    return changed


def _build_rows(
    universe_rows: list[dict[str, str]],
    org_by_code: dict[str, dict[str, str]],
    concepts: dict[str, list[str]],
) -> tuple[list[dict[str, str]], list[str], list[str], list[str], list[dict[str, str]]]:
    """按 universe 行序合成 f10 行，并收集缺字段代码与取数缺口。

    功能：逐只取行业/上市日/省份/概念，拼 `boards` 三段；行业、上市日、省份
        缺失分别记入三个缺失清单；报表里没有该代码记一条 gap（不造行外值）。

    参数：
        universe_rows: universe 行字典列表（含 code/name/board）。
        org_by_code: `{code: ORGINFO 行}`。
        concepts: `{code: [概念标签]}`。

    返回：
        `(rows, miss_industry, miss_listing, miss_province, gaps)`。

    异常：无。

    副作用：无。
    """
    rows: list[dict[str, str]] = []
    miss_industry: list[str] = []
    miss_listing: list[str] = []
    miss_province: list[str] = []
    gaps: list[dict[str, str]] = []
    for item in universe_rows:
        code = item["code"]
        org = org_by_code.get(code)
        if org is None:
            gaps.append(
                {
                    "code": code,
                    "field": "f10",
                    "error": "东财 RPT_F10_BASIC_ORGINFO 无该代码",
                }
            )
        org = org or {}
        industry = _industry(org.get("BOARD_NAME_LEVEL", ""))
        listing = (org.get("LISTING_DATE") or "")[:10]
        province = org.get("PROVINCE") or ""
        if not industry:
            miss_industry.append(code)
        if not listing:
            miss_listing.append(code)
        if not province:
            miss_province.append(code)
        board = item.get("board") or ""
        names = concepts.get(code) or []
        rows.append(
            {
                "code": code,
                "name": item["name"],
                "industry": industry,
                "boards": "|".join([board, province, ",".join(names)]),
                "listing_date": listing,
                "province": province,
            }
        )
    return rows, miss_industry, miss_listing, miss_province, gaps


def _build_checks(
    rows: list[dict[str, str]],
    miss_industry: list[str],
    miss_listing: list[str],
    miss_province: list[str],
    province_changed: list[list[str]],
) -> dict[str, object]:
    """组装 f10 的源侧校验计数（写进 meta.checks）。

    功能：按设计 §3.2③ 报能取到的项：三项缺失计数、省份变更、行业前 15、
        boards 拼接口径、白名单标签数、无概念代码数。

    参数：
        rows: 本次产出的行。
        miss_industry: 行业缺失代码。
        miss_listing: 上市日缺失代码。
        miss_province: 省份缺失代码。
        province_changed: 省份变更清单。

    返回：
        checks 字典。

    异常：无。

    副作用：无。
    """
    industries = collections.Counter(row["industry"] for row in rows if row["industry"])
    without_concept = 0
    for row in rows:
        segments = row["boards"].split("|")
        if len(segments) < 3 or not segments[2]:
            without_concept += 1
    return {
        "industry_missing": len(miss_industry),
        "industry_missing_codes": miss_industry,
        "listing_date_missing": len(miss_listing),
        "province_missing": len(miss_province),
        "province_changed": province_changed,
        "industry_top": [
            [name, count] for name, count in industries.most_common(_INDUSTRY_TOP)
        ],
        "boards_source": "universe.board|PROVINCE|CORETHEME(非行业板块 AND 白名单,BOARD_RANK asc)",
        "concept_whitelist_labels": len(_WHITELIST),
        "codes_without_concept": without_concept,
        "name_source": "quotes_latest 当日简称（BOT 取当日快照名，12-22 实测同名）",
    }


def load_f10(
    src_dir: Path,
    day: date,
    out_dir: Path | None = None,
) -> tuple[list[dict[str, str]], dict[str, object], list[dict[str, str]]]:
    """取东财两张 F10 报表并合成当日份。

    功能：先读 universe（行集与行序、板块、当日简称），再拉两张全市场报表，
        按池过滤合成行；`province_changed` 与输出目录上一份 `f10_latest.csv`
        比对。

    参数：
        src_dir: 行情层输入根（含 universe.csv / quotes_latest.csv）。
        day: 目标交易日（只用于 gap/meta，F10 报表取最新快照）。
        out_dir: 派生层输出根；用于跨日省份比对，None 时不做比对。

    返回：
        `(rows, checks, gaps)`。

    异常：
        `DataMissingError`: universe.csv 缺失。
        `ContractError`: 上游列契约不符。
        `ValueError`: F10 报表返回失败。

    副作用：发起 HTTPS 请求；只读上游 CSV。
    """
    universe_rows, _universe_checks, _universe_gaps = universe_a.load_universe(src_dir)
    try:
        org_rows = _fetch_report("RPT_F10_BASIC_ORGINFO", _ORG_FIELDS, _ORG_SORT)
        theme_rows = _fetch_report(
            "RPT_F10_CORETHEME_BOARDTYPE", _THEME_FIELDS, _THEME_SORT
        )
    except (OSError, ValueError) as err:
        raise ValueError(f"东财 F10 报表取数失败：{type(err).__name__}: {err}") from err
    org_by_code = {
        row["SECURITY_CODE"]: row for row in org_rows if row.get("SECURITY_CODE")
    }
    concepts = _concept_map(theme_rows)
    rows, miss_industry, miss_listing, miss_province, gaps = _build_rows(
        universe_rows, org_by_code, concepts
    )
    changed = _province_changed(rows, _previous_rows(out_dir))
    checks = _build_checks(rows, miss_industry, miss_listing, miss_province, changed)
    return rows, checks, gaps
