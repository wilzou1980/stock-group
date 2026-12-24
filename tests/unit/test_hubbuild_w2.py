"""W2 派生层五源模块单元测试（纯本地替身，不联网、不写真实数据目录）。

功能：
    逐条钉住 `docs/架构/派生层生产设计_20261223.md` §3.1/§4/§6 W2 行：
    ① `snapshot_a` 的 16 列集合与腾讯文本解析、Wind 五价优先+逐字段退腾讯、
       停牌判定与缺口登记；
    ② `etf_a` 的 18 列、5 只名单、解析与 pct_chg/as_of；
    ③ `valuation_a` 的 pe_ttm/pb/ps_ttm 派生、负 PE 留空、分位四列留空与缺口；
    ④ `pct_local_a` 的名次法 `(rank-1)/n*100`、窗口过滤、PE≤0 留空、
       `pe_reliable` 门槛与缺口；
    ⑤ `moneyflow_a` 的 Wind 六列占位 0 留空、状态位与东财窗口列不可达登记。

为什么不用 pytest 的 `tmp_path`：本机 basetemp 落在系统临时区，被沙箱 ACL 拒绝
    （`PermissionError: [WinError 5]`），故同 `test_hubbuild_w1.py` 自建
    `data/tmp/test_hubbuild_w2/<uuid12>/` 并在用例结束后删除；不写真实
    `data/hub`、`data/outputs`、`data/collect`、`D:\\AI文档\\BOT`。

依据：`stockgroup/data/hubbuild/sources/{snapshot_a,etf_a,valuation_a,pct_local_a,moneyflow_a}.py`；
      `stockgroup/data/contracts.py`。
副作用：仅在本仓库 `data/tmp/` 下建、删一次性夹具目录；monkeypatch 只作用于进程内。
"""

from __future__ import annotations

import csv
import shutil
import uuid
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from stockgroup.data import contracts
from stockgroup.data.hubbuild.sources import (
    etf_a,
    moneyflow_a,
    pct_local_a,
    snapshot_a,
    valuation_a,
)

REPO_ROOT: Path = Path(__file__).resolve().parents[2]
CASE_ROOT: Path = REPO_ROOT / "data" / "tmp" / "test_hubbuild_w2"
DAY: date = date(2026, 12, 22)
COMPACT: str = DAY.strftime("%Y%m%d")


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


def _tx_line(fields: dict[str, str]) -> str:
    """按腾讯下标拼一行 50 段以上的行情文本。"""
    slots = [""] * 55
    for key, index in etf_a._TX_INDEX.items():
        slots[index] = fields.get(key, "")
    return "~".join(slots)


def test_snapshot_column_set_matches_contract() -> None:
    """snapshot 输出列集合与列序必须逐字等于 contracts.SNAPSHOT_COLUMNS（16 列）。"""
    assert snapshot_a.SNAPSHOT_OUT_COLUMNS == contracts.SNAPSHOT_COLUMNS
    assert len(snapshot_a.SNAPSHOT_OUT_COLUMNS) == 16
    assert set(snapshot_a.WIND_FIRST_COLS) <= set(contracts.SNAPSHOT_COLUMNS)
    assert len(snapshot_a.WIND_FIRST_COLS) == 5


def test_snapshot_parse_and_wind_first_merge(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """腾讯解析 + Wind 五价首发、缺值逐字段退腾讯；停牌与缺口按实登记。"""
    src = case_dir / "collect"
    src.mkdir(parents=True, exist_ok=True)
    if True:
        _write_csv(
            src / "universe.csv",
            contracts.UNIVERSE_COLUMNS,
            [
                ("000001", "平安银行", "SZ", "主板", "0"),
                ("000002", "万  科Ａ", "SZ", "主板", "0"),
            ],
        )
        _write_csv(
            src / "quotes_latest.csv",
            contracts.QUOTES_LATEST_COLUMNS,
            [
                ("000001", "平安银行", "11.90", "11.80", "11.85", "12.00", "11.70", "100", "2.54"),
                ("000002", "万  科Ａ", "8.99", "8.90", "8.95", "9.10", "8.80", "0", "3.37"),
            ],
        )
        tx_text = "\n".join(
            [
                _tx_line(
                    {
                        "code": "000001",
                        "name": "平安银行",
                        "last": "11.90",
                        "prev_close": "11.80",
                        "open": "11.85",
                        "high": "12.00",
                        "low": "11.70",
                        "vol": "100",
                        "amount": "120000.5",
                        "turnover_rate": "1.23",
                        "vol_ratio": "1.10",
                        "amplitude": "2.54",
                        "float_mv": "1000.0",
                        "total_mv": "2000.0",
                        "pb": "0.55",
                    }
                ),
                _tx_line(
                    {
                        "code": "000002",
                        "name": "万  科Ａ",
                        "last": "0",
                        "prev_close": "8.90",
                        "open": "8.95",
                        "high": "9.10",
                        "low": "8.80",
                        "vol": "0",
                        "amount": "0",
                        "turnover_rate": "0",
                        "vol_ratio": "0",
                        "amplitude": "0",
                        "float_mv": "500.0",
                        "total_mv": "900.0",
                        "pb": "0.40",
                    }
                ),
            ]
        )
        parsed: dict[str, dict[str, str]] = {}
        snapshot_a._parse_tx_lines(tx_text, parsed)
        assert set(parsed) == {"000001", "000002"}
        assert parsed["000001"]["vol"] == "10000"  # 手 × 100 得股

        monkeypatch.setattr(snapshot_a, "fetch_tencent_full", lambda codes: parsed)
        wind = {
            "000001": {
                "last": "12.01",
                "prev_close": "11.81",
                "open": "11.86",
                "high": "12.02",
                "low": "11.71",
            },
            "000002": {"last": "8.99"},  # 仅一只 index 有值，其余退腾讯
        }
        monkeypatch.setattr(snapshot_a, "fetch_snapshot_wind", lambda codes: wind)
        rows, checks, gaps = snapshot_a.load_snapshot(src, DAY)

        assert [row["code"] for row in rows] == ["000001", "000002"]
        assert all(tuple(row.keys()) == contracts.SNAPSHOT_COLUMNS for row in rows)
        assert rows[0]["last"] == "12.01"  # Wind 首发
        assert rows[0]["vol"] == "10000"  # 腾讯保留列
        assert rows[1]["last"] == "8.99"  # Wind
        assert rows[1]["open"] == "8.95"  # 逐字段退腾讯
        assert rows[1]["is_suspended"] == "1"  # last=0 或 vol=0
        assert rows[0]["is_suspended"] == "0"
        assert checks["wind_got"] == 1
        assert checks["tencent_fallback"] == 1
        assert gaps == []


def test_etf_load_emits_18_columns_and_five_codes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """snapshot_etf 必须输出 contracts.SNAPSHOT_ETF_COLUMNS（18 列）与 5 只名单。"""
    assert len(etf_a.ETF_CODES) == 5
    assert etf_a.SNAPSHOT_ETF_OUT_COLUMNS == contracts.SNAPSHOT_ETF_COLUMNS
    assert len(etf_a.SNAPSHOT_ETF_OUT_COLUMNS) == 18

    text_lines = []
    for index, code in enumerate(etf_a.ETF_CODES, start=1):
        text_lines.append(
            _tx_line(
                {
                    "code": code,
                    "name": f"ETF{index}",
                    "last": "2.00",
                    "prev_close": "1.00",
                    "open": "1.10",
                    "high": "2.10",
                    "low": "0.90",
                    "vol": "10",
                    "amount": "20.0",
                    "turnover_rate": "1.0",
                    "vol_ratio": "1.0",
                    "amplitude": "120.00",
                    "float_mv": "10.0",
                    "total_mv": "20.0",
                    "pb": "0",
                }
            )
        )
    monkeypatch.setattr(etf_a, "http_get", lambda *args, **kwargs: "\n".join(text_lines))
    rows, checks, gaps = etf_a.load_snapshot_etf(DAY)

    assert len(rows) == 5
    assert [row["code"] for row in rows] == list(etf_a.ETF_CODES)
    assert all(tuple(row.keys()) == contracts.SNAPSHOT_ETF_COLUMNS for row in rows)
    assert rows[0]["vol"] == "1000"
    assert rows[0]["pct_chg"] == "100.00"
    assert rows[0]["as_of"] == DAY.isoformat()
    assert checks["cols"] == 18
    assert checks["missing"] == 0
    assert gaps == []


def test_etf_gap_registered_when_code_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """腾讯缺某只 ETF 时不补行，登记缺口。"""
    only_one = _tx_line({"code": etf_a.ETF_CODES[0], "name": "ETF1", "last": "1", "prev_close": "1", "vol": "1"})
    monkeypatch.setattr(etf_a, "http_get", lambda *args, **kwargs: only_one)
    rows, checks, gaps = etf_a.load_snapshot_etf(DAY)
    assert len(rows) == 1
    assert checks["missing"] == 4
    assert len(gaps) == 4
    assert {gap["code"] for gap in gaps} == set(etf_a.ETF_CODES[1:])


def test_valuation_pe_pb_ps_and_gaps(case_dir: Path) -> None:
    """pe_ttm 来自财务指标、pb 取快照、ps_ttm=总市值/营收TTM，负 PE 留空。"""
    src = case_dir / "collect"
    hub = case_dir / "hub"
    _write_csv(
        src / "universe.csv",
        contracts.UNIVERSE_COLUMNS,
        [
            ("000001", "平安银行", "SZ", "主板", "0"),
            ("000002", "万  科Ａ", "SZ", "主板", "0"),
            ("600519", "贵州茅台", "SH", "主板", "0"),
        ],
    )
    _write_csv(
        src / "quotes_latest.csv",
        contracts.QUOTES_LATEST_COLUMNS,
        [
            ("000001", "平安银行", "11", "11", "11", "11", "11", "100", "0"),
            ("000002", "万  科Ａ", "8", "8", "8", "8", "8", "100", "0"),
            ("600519", "贵州茅台", "1600", "1600", "1600", "1600", "1600", "100", "0"),
        ],
    )
    indicator_header = contracts.INDICATORS_COLUMNS
    indicator_row = [""] * len(indicator_header)
    ind = dict(zip(indicator_header, indicator_row))
    ind.update({"code": "000001", "name": "平安银行", "eps_ttm": "2.50", "rev_ttm": "100.00", "pe_ttm": "4.8000"})
    ind2 = dict(zip(indicator_header, indicator_row))
    ind2.update({"code": "000002", "name": "万  科Ａ", "eps_ttm": "-1.00", "rev_ttm": "50.00", "pe_ttm": "-9.0000"})
    ind3 = dict(zip(indicator_header, indicator_row))
    ind3.update({"code": "600519", "name": "贵州茅台", "eps_ttm": "50.00", "rev_ttm": "0", "pe_ttm": "30.0000"})
    _write_csv(
        hub / "财务" / "indicators" / f"indicators_{COMPACT}.csv",
        indicator_header,
        [tuple(row[c] for c in indicator_header) for row in (ind, ind2, ind3)],
    )
    snap_header = contracts.SNAPSHOT_COLUMNS
    snap_rows = {}
    for code, pb, mv in (("000001", "0.5500", "100.0000"), ("000002", "0.4000", "50.0000"), ("600519", "8.0000", "2000.0000")):
        row = dict.fromkeys(snap_header, "")
        row.update({"code": code, "name": code, "pb": pb, "total_mv": mv})
        snap_rows[code] = tuple(row[c] for c in snap_header)
    _write_csv(hub / "收盘快照" / f"snapshot_{COMPACT}.csv", snap_header, list(snap_rows.values()))

    rows, checks, gaps = valuation_a.load_valuation(src, DAY, hub)

    assert len(rows) == 3
    assert all(tuple(row.keys()) == contracts.VALUATION_COLUMNS for row in rows)
    by_code = {row["code"]: row for row in rows}
    assert by_code["000001"]["pe_ttm"] == "4.8"  # 直接取财务指标 pe_ttm
    assert by_code["000001"]["pb"] == "0.55"  # 只取快照
    assert by_code["000001"]["ps_ttm"] == "1"  # 100 / 100
    assert by_code["000002"]["ps_ttm"] == "1"  # 50 / 50
    assert by_code["600519"]["ps_ttm"] == ""  # 营收 ≤ 0 留空，不写 0
    assert checks["ps_ttm_nonnull"] == 2
    assert checks["pct_coverage"] == 0
    assert any(gap["field"] == "pe_pct/pb_pct/ps_pct/dv_ratio" for gap in gaps)


def test_valuation_ps_ttm_uses_half_up() -> None:
    """ps_ttm 必须按 Decimal ROUND_HALF_UP，不得用内置 round()（银行家舍入）。"""
    assert valuation_a._ps_ttm({"total_mv": "10"}, {"rev_ttm": "16"}) == "0.625"
    # 0.00005 量级进位：2.0001 / 0.4 = 5.00025 -> 5.0003（HALF_UP）
    assert valuation_a._ps_ttm({"total_mv": "2.0001"}, {"rev_ttm": "0.4"}) == "5.0003"  # 5.00025 -> 5.0003
    assert valuation_a._ps_ttm({"total_mv": "10"}, {"rev_ttm": "-1"}) == ""
    assert valuation_a._ps_ttm({"total_mv": ""}, {"rev_ttm": "10"}) == ""


def test_pct_local_rank_percent_and_negative_pe() -> None:
    """名次法 (rank-1)/n*100、窗口裁剪、PE≤0 分位留空与 pe_reliable 门槛。"""
    series = [("2022-01-01", "5"), ("2022-01-02", "10"), ("2022-01-03", "20"), ("2022-01-04", "30")]
    out = pct_local_a.rank_percent(series)
    assert out["pe_ttm"] == "30"
    assert out["pe_n"] == "4"
    assert out["pe_pct_5y"] == "75"  # rank=4, (4-1)/4*100
    assert out["pe_reliable"] == "0"  # 4 < MIN_POINTS
    assert out["as_of_date"] == "2022-01-04"

    neg = pct_local_a.rank_percent([("2022-01-01", "10"), ("2022-01-02", "-0.4109")])
    assert neg["pe_pct_5y"] == ""
    assert neg["pe_n"] == "1"
    assert "PE<=0" in neg["note"]

    assert pct_local_a.window_start(date(2024, 2, 29)) == date(2019, 2, 28)
    assert pct_local_a.MIN_POINTS == 1000


def test_moneyflow_wind_placeholder_zero_blank() -> None:
    """Wind 六列占位 0 与空行必须留空，不得当真实 0 落盘。"""
    blank = {col: "" for col in moneyflow_a.WIND_COLUMNS}
    assert moneyflow_a.wind_six(None) == (blank, "blank")
    assert moneyflow_a.wind_six(["平安银行", "", "", "", "", "", ""]) == (blank, "blank")
    placeholder = ["平安银行", "0", "0", "0", "0", "0", "0"]
    assert moneyflow_a.wind_six(placeholder) == (blank, "placeholder_zero")
    real = ["平安银行", "503580500", "0.212346", "10", "2311237200", "0.982765", "35"]
    cols, kind = moneyflow_a.wind_six(real)
    assert kind == "ok"
    assert cols["wind_main_net_20d"] == "50358.05"  # 元 → 万元，2 位
    assert cols["wind_main_net_20d_pct"] == "0.212346"
    assert cols["wind_days_20d"] == "10"
    assert cols["wind_main_net_60d"] == "231123.72"
    assert cols["wind_days_60d"] == "35"
    assert set(cols) == set(moneyflow_a.WIND_COLUMNS)


def test_moneyflow_status_of() -> None:
    """status_of 区分空、停牌真实 0 与未停牌未核验 0。"""
    assert moneyflow_a.status_of("", "0") == "missing"
    assert moneyflow_a.status_of("0", "1") == "real"
    assert moneyflow_a.status_of("0", "0") == "zero_unverified"
    assert moneyflow_a.status_of("-12102.07", "0") == "real"
