"""W3 派生层四源模块单元测试（纯本地替身，不联网、不写真实数据目录）。

功能：
    逐条钉住 `docs/架构/派生层生产设计_20261223.md` §3.1 行 9-12、§3.2 ③④⑤、
    §4.4 与 §6 W3 行：
    ① `f10_a` 6 列契约、概念白名单过滤与同代码同标签去重、两接口
       `len(rows) >= count` 末页判定（不是拿 pageSize 断页）；
    ② `indicators_a` 33 列契约、`eps_ttm<=0 → pe_ttm 置空`、
       `np_total = TOTAL_PROFIT − INCOME_TAX`、`cf_to_np = NETCASH_OPERATE / np_total`
       及报表末页判定；
    ③ `events_a` 的 lhb 10 列、block 11 列、稀疏空表与末页判定。

为什么不用 pytest 的 `tmp_path`：本机 basetemp 落在系统临时区，被沙箱 ACL 拒绝
    （`PermissionError: [WinError 5]`），故自建 `data/tmp/test_hubbuild_w3/<uuid12>/`
    并在用例结束后删除；不写真实 `data/hub`、`data/outputs`、`data/collect`。

依据：`stockgroup/data/hubbuild/sources/{f10_a,indicators_a,events_a,f10_concepts}.py`；
      `stockgroup/data/contracts.py`。
副作用：仅在本仓库 `data/tmp/` 下建、删一次性夹具目录；monkeypatch 只作用于进程内。
"""

from __future__ import annotations

import csv
import json
import shutil
import uuid
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from stockgroup.data import contracts
from stockgroup.data.hubbuild.sources import events_a, f10_a, f10_concepts, indicators_a

REPO_ROOT: Path = Path(__file__).resolve().parents[2]
CASE_ROOT: Path = REPO_ROOT / "data" / "tmp" / "test_hubbuild_w3"
DAY: date = date(2026, 12, 22)


@pytest.fixture()
def case_dir() -> Iterator[Path]:
    """一次用例独占的临时目录，结束即删；不触碰真实数据目录。"""
    directory = CASE_ROOT / uuid.uuid4().hex[:12]
    directory.mkdir(parents=True, exist_ok=True)
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _write_csv(
    path: Path,
    header: tuple[str, ...] | list[str],
    rows: list[tuple[str, ...]],
) -> None:
    """按 LF + UTF-8 写测试夹具 CSV。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(list(header))
        for row in rows:
            writer.writerow(list(row))


def _payload(
    data: list[dict[str, Any]], count: int | None = None, success: bool = True
) -> dict[str, Any]:
    """构造东财 datacenter 风格的返回体。"""
    return {
        "success": success,
        "message": "ok" if success else "err",
        "result": {"data": data, "count": count if count is not None else len(data)},
    }


def _write_universe(src: Path, codes: tuple[str, ...] = ("000001", "000002")) -> None:
    """写最小 universe / quotes_latest 夹具。"""
    _write_csv(
        src / "universe.csv",
        contracts.UNIVERSE_COLUMNS,
        [(code, f"名{code}", "SZ", "深主板", "0") for code in codes],
    )
    _write_csv(
        src / "quotes_latest.csv",
        contracts.QUOTES_LATEST_COLUMNS,
        [
            (
                code,
                f"名{code}",
                "10.00",
                "10.00",
                "10.00",
                "10.00",
                "10.00",
                "100",
                "1.00",
            )
            for code in codes
        ],
    )


def test_w3_column_contracts_match_contracts() -> None:
    """四类输出列集合与列序逐字等于 contracts 的对应常量。"""
    assert f10_a.F10_OUT_COLUMNS == contracts.F10_COLUMNS
    assert len(f10_a.F10_OUT_COLUMNS) == 6
    assert indicators_a.INDICATORS_OUT_COLUMNS == contracts.INDICATORS_COLUMNS
    assert len(indicators_a.INDICATORS_OUT_COLUMNS) == 33
    assert events_a.LHB_OUT_COLUMNS == contracts.LHB_COLUMNS
    assert len(events_a.LHB_OUT_COLUMNS) == 10
    assert events_a.BLOCK_OUT_COLUMNS == contracts.BLOCK_COLUMNS
    assert len(events_a.BLOCK_OUT_COLUMNS) == 11


def test_f10_concept_whitelist_and_dedup() -> None:
    """f10 概念段过滤行业/板块与白名单外标签，同代码同标签只留一个且按 rank 升序。"""
    label = min(f10_concepts.CONCEPT_WHITELIST)
    other = "非白名单概念XYZ"
    theme_rows = [
        {
            "SECURITY_CODE": "000001",
            "BOARD_TYPE": "行业",
            "BOARD_NAME": label,
            "BOARD_RANK": "1",
        },
        {
            "SECURITY_CODE": "000001",
            "BOARD_TYPE": "板块",
            "BOARD_NAME": label,
            "BOARD_RANK": "2",
        },
        {
            "SECURITY_CODE": "000001",
            "BOARD_TYPE": "概念",
            "BOARD_NAME": other,
            "BOARD_RANK": "3",
        },
        {
            "SECURITY_CODE": "000001",
            "BOARD_TYPE": "概念",
            "BOARD_NAME": label,
            "BOARD_RANK": "5",
        },
        {
            "SECURITY_CODE": "000001",
            "BOARD_TYPE": "概念",
            "BOARD_NAME": label,
            "BOARD_RANK": "5",
        },
    ]
    assert f10_a._concept_map(theme_rows) == {"000001": [label]}
    assert f10_a._industry("电子-半导体-芯片") == "半导体"
    assert f10_a._industry("电子") == "电子"


def test_f10_report_last_page_uses_count_not_page_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """f10 两接口按 len(rows) >= count 判末页：单页不足 pageSize 也继续翻页。"""
    calls: list[int] = []

    def fake_get_json(
        url: str, headers: Any, timeout: int, retries: int
    ) -> dict[str, Any]:
        page = int(url.split("pageNumber=")[1].split("&")[0])
        calls.append(page)
        if page == 1:
            return _payload([{"SECURITY_CODE": "000001"}], count=2)
        return _payload([{"SECURITY_CODE": "000002"}], count=2)

    monkeypatch.setattr(f10_a, "get_json", fake_get_json)
    rows = f10_a._fetch_report(
        "RPT_F10_BASIC_ORGINFO", "SECURITY_CODE", ("SECURITY_CODE", "1")
    )
    assert calls == [1, 2]
    assert len(rows) == 2
    assert {row["SECURITY_CODE"] for row in rows} == {"000001", "000002"}


def test_f10_load_rows_match_six_columns(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """f10 按 universe 行序合成 6 列；缺概念代码概念段为空，不造值。"""
    src = case_dir / "collect"
    _write_universe(src)
    org = [
        {
            "SECURITY_CODE": "000001",
            "BOARD_NAME_LEVEL": "电子-半导体-芯片",
            "PROVINCE": "广东",
            "LISTING_DATE": "1991-04-03 00:00:00",
        },
        {
            "SECURITY_CODE": "000002",
            "BOARD_NAME_LEVEL": "房地产-房地产开发",
            "PROVINCE": "广东",
            "LISTING_DATE": "1991-01-29 00:00:00",
        },
    ]
    label = min(f10_concepts.CONCEPT_WHITELIST)
    theme = [
        {
            "SECURITY_CODE": "000001",
            "BOARD_TYPE": "概念",
            "BOARD_NAME": label,
            "BOARD_RANK": "1",
        }
    ]
    monkeypatch.setattr(
        f10_a,
        "_fetch_report",
        lambda report, fields, sort: org if "ORGINFO" in report else theme,
    )
    rows, checks, gaps = f10_a.load_f10(src, DAY, out_dir=None)
    assert gaps == []
    assert len(rows) == 2
    assert all(tuple(row.keys()) == contracts.F10_COLUMNS for row in rows)
    assert rows[0]["industry"] == "半导体"
    assert rows[0]["boards"] == "深主板|广东|" + label
    assert rows[1]["boards"] == "深主板|广东|"
    assert rows[0]["listing_date"] == "1991-04-03"
    assert checks["industry_missing"] == 0
    assert checks["concept_whitelist_labels"] == len(f10_concepts.CONCEPT_WHITELIST)


def test_indicators_report_last_page_uses_count_not_page_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """indicators 报表按 len(rows) >= count 判末页，单页少于 pageSize 时继续翻页。"""
    calls: list[int] = []

    def fake_get_json(
        url: str, headers: Any, timeout: int, retries: int
    ) -> dict[str, Any]:
        page = int(url.split("pageNumber=")[1].split("&")[0])
        calls.append(page)
        if page == 1:
            return _payload([{"SECURITY_CODE": "000001"}], count=2)
        return _payload([{"SECURITY_CODE": "000002"}], count=2)

    monkeypatch.setattr(indicators_a, "get_json", fake_get_json)
    rows = indicators_a._fetch_report(
        "RPT_DMSK_FN_MAINFINADATA", "SECURITY_CODE", "2026-09-30"
    )
    assert calls == [1, 2]
    assert len(rows) == 2


def test_indicators_eps_nonpositive_leaves_pe_blank(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """eps_ttm<=0 时 pe_ttm 必须置空，pe_status 归亏损/缺数据，不出现 1e17 除零产物。"""
    series = [
        {
            indicators_a.fin_a.DATE_FIELD: "2026-09-30 00:00:00",
            "REPORT_DATE_NAME": "2026年三季报",
            "EPSJB": "0.0000",
            "BPS": "3.5000",
            "PARENTNETPROFIT": "-2000000",
            "KCFJCXSYJLR": "-1000000",
            "TOTALOPERATEREVE": "100000000",
        }
    ]
    monkeypatch.setattr(
        indicators_a,
        "_ttm_values",
        lambda _series: {
            "eps": Decimal(0),
            "np": Decimal(-2000000),
            "kcf": Decimal(-1000000),
            "rev": Decimal(100000000),
        },
    )
    row = indicators_a._build_row(
        "000001", "亏损股", series, "10.00", ("", "", "净利润为负")
    )
    assert tuple(row.keys()) == contracts.INDICATORS_COLUMNS
    assert row["eps_ttm"] == "0"
    assert row["pe_ttm"] == ""
    assert row["pe_status"] == "亏损"
    assert row["pb"] == "2.8571"
    assert indicators_a._ratio_text(Decimal(10), Decimal(0), 2) == ""
    assert indicators_a._ratio_text(Decimal(10), Decimal(-1), 2) == ""


def test_indicators_np_total_and_cf_to_np_formula() -> None:
    """np_total=(利润总额−所得税)/1e8（亿元，2位），cf_to_np=NETCASH_OPERATE÷np_total原值。"""
    income = {"TOTAL_PROFIT": "200000000", "INCOME_TAX": "50000000"}
    cash = {"NETCASH_OPERATE": "300000000"}
    np_total, cf_to_np, status = indicators_a._cf_columns(income, cash)
    assert np_total == "1.50"
    assert Decimal(cf_to_np) == Decimal("2.0000")
    assert status == "正常"
    # 利润总额 2 亿、所得税 0.5 亿 → 净利润 1.5 亿；现金流 3 亿 ÷ 1.5 亿 = 2
    assert indicators_a._cf_columns(None, cash) == ("", "", "缺利润表")
    assert indicators_a._cf_columns({"TOTAL_PROFIT": "-100"}, cash) == (
        "-0.00",
        "",
        "净利润为负",
    )
    assert indicators_a._cf_columns(income, None) == ("1.50", "", "缺现金流")


def test_events_last_page_uses_count_not_page_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """lhb/block 两接口按 len(rows) >= count 判末页，span 跨页时不停在 pageSize。"""
    calls: list[int] = []

    def fake_get_text(url: str, headers: Any, timeout: int, retries: int) -> str:
        page = int(url.split("pageNumber=")[1].split("&")[0])
        calls.append(page)
        return json.dumps(_payload([{"SECURITY_CODE": f"00000{page}"}], count=2))

    monkeypatch.setattr(events_a, "get_text", fake_get_text)
    rows = events_a._fetch_report("RPT_DATA_BLOCKTRADE", DAY)
    assert calls == [1, 2]
    assert len(rows) == 2


def test_lhb_and_block_sparse_empty_table(monkeypatch: pytest.MonkeyPatch) -> None:
    """lhb/block 当日无记录产出 0 行列契约正确的空表，不报错、不造值。"""
    monkeypatch.setattr(events_a, "_fetch_report", lambda report, trade_date: [])
    lhb_rows, lhb_checks, lhb_gaps = events_a.load_lhb(DAY)
    block_rows, block_checks, block_gaps = events_a.load_block(DAY)
    assert lhb_rows == [] and lhb_gaps == []
    assert block_rows == [] and block_gaps == []
    assert lhb_checks["unique_codes"] == 0
    assert Decimal(str(lhb_checks["net_sum_wan"])) == Decimal(0)
    assert block_checks["unique_codes"] == 0
    assert Decimal(str(block_checks["amt_sum_wan"])) == Decimal(0)
    assert events_a.LHB_OUT_COLUMNS == contracts.LHB_COLUMNS
    assert events_a.BLOCK_OUT_COLUMNS == contracts.BLOCK_COLUMNS


def test_events_rows_map_to_ten_and_eleven_columns() -> None:
    """龙虎榜金额折万元、净额缺值由买减卖补；大宗交易 vol 取整且透传买卖方。"""
    lhb = events_a._lhb_rows(
        [
            {
                "SECURITY_CODE": "000001",
                "SECURITY_NAME_ABBR": "平安银行",
                "TRADE_DATE": "2026-12-22 00:00:00",
                "EXPLANATION": "涨幅偏离",
                "BILLBOARD_BUY_AMT": "200000",
                "BILLBOARD_SELL_AMT": "50000",
                "BILLBOARD_DEAL_AMT": "250000",
                "CHANGE_RATE": "9.98",
                "TURNOVERRATE": "1.23",
            }
        ]
    )
    assert len(lhb) == 1
    assert tuple(lhb[0].keys()) == contracts.LHB_COLUMNS
    assert lhb[0]["buy_amt"] == "20"
    assert lhb[0]["sell_amt"] == "5"
    assert lhb[0]["net_amt"] == "15"
    assert lhb[0]["deal_amt"] == "25"
    block = events_a._block_rows(
        [
            {
                "SECURITY_CODE": "000002",
                "SECURITY_NAME_ABBR": "万科A",
                "TRADE_DATE": "2026-12-22 00:00:00",
                "DEAL_PRICE": "8.50",
                "DEAL_VOLUME": "10000",
                "DEAL_AMT": "85000",
                "PREMIUM_RATIO": "-0.0090",
                "BUYER_NAME": "买方营业部",
                "SELLER_NAME": "卖方营业部",
                "CLOSE_PRICE": "8.58",
                "CHANGE_RATE": "0.50",
            }
        ]
    )
    assert len(block) == 1
    assert tuple(block[0].keys()) == contracts.BLOCK_COLUMNS
    assert block[0]["vol"] == "10000"
    assert block[0]["amount"] == "8.5"
    assert block[0]["seller"] == "卖方营业部"
