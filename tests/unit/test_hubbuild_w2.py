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
import sys
import uuid
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest


def _tap(bucket: list[Any], item: Any, value: Any) -> Any:
    """先往 `bucket` 记一笔，再把 `value` 原样返回。

    功能：替代 `(bucket.append(x), value)[1]` 的写法——类型检查禁止
        把 `list.append` 当表达式取返回值，而求值顺序必须保持不变。
    参数：
        bucket: 记录用的列表。
        item: 要记录的元素。
        value: 原样返回的值。
    返回：`value`。
    异常：无。
    副作用：向 `bucket` 追加一个元素。
    """
    bucket.append(item)
    return value


from stockgroup.data import contracts
from stockgroup.data import wind as wind_mod
from stockgroup.data.hubbuild import pe_history
from stockgroup.data.hubbuild.sources import (
    etf_a,
    fin_a,
    moneyflow_a,
    pct_local_a,
    snapshot_a,
    valuation_a,
)
from stockgroup.errors import DataMissingError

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
    """腾讯解析 + 当日归档八列优先、缺归档时 Wind 五价首发与逐字段退腾讯；停牌按实登记。"""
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
                (
                    "000001",
                    "平安银行",
                    "11.90",
                    "11.80",
                    "11.85",
                    "12.00",
                    "11.70",
                    "100",
                    "2.54",
                ),
                (
                    "000002",
                    "万  科Ａ",
                    "8.99",
                    "8.90",
                    "8.95",
                    "9.10",
                    "8.80",
                    "0",
                    "3.37",
                ),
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
        assert Decimal(rows[0]["last"]) == Decimal(
            "11.90"
        )  # W4-b 当日归档优先（归档 11.90，Wind 12.01）
        assert rows[0]["vol"] == "10000"  # 归档 vol=100 手 × 100 得股
        assert rows[1]["last"] == "8.99"  # 归档
        assert rows[1]["open"] == "8.95"  # 归档
        assert rows[1]["is_suspended"] == "1"  # last=0 或 vol=0
        assert rows[0]["is_suspended"] == "0"
        assert checks["archive_used"] == 2
        assert checks["archive_missing"] == 0
        assert checks["tencent_fallback"] == 0
        assert gaps == []


def test_snapshot_wind_first_when_no_archive(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """无 quotes_latest.csv 时仍 Wind 五价首发、缺值逐字段退腾讯（W4-b 回源分支）。"""
    src = case_dir / "collect"
    src.mkdir(parents=True, exist_ok=True)
    _write_csv(
        src / "universe.csv",
        contracts.UNIVERSE_COLUMNS,
        [
            ("000001", "平安银行", "SZ", "主板", "0"),
            ("000002", "万  科Ａ", "SZ", "主板", "0"),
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
    monkeypatch.setattr(snapshot_a, "fetch_tencent_full", lambda codes: parsed)
    wind = {
        "000001": {
            "last": "12.01",
            "prev_close": "11.81",
            "open": "11.86",
            "high": "12.02",
            "low": "11.71",
        },
        "000002": {"last": "8.99"},
    }
    monkeypatch.setattr(snapshot_a, "fetch_snapshot_wind", lambda codes: wind)
    rows, checks, gaps = snapshot_a.load_snapshot(src, DAY)

    assert [row["code"] for row in rows] == ["000001", "000002"]
    assert all(tuple(row.keys()) == contracts.SNAPSHOT_COLUMNS for row in rows)
    assert rows[0]["last"] == "12.01"  # 无归档 → Wind 首发
    assert rows[0]["vol"] == "10000"  # 腾讯保留列
    assert rows[1]["last"] == "8.99"  # Wind
    assert rows[1]["open"] == "8.95"  # 逐字段退腾讯
    assert rows[1]["is_suspended"] == "1"
    assert rows[0]["is_suspended"] == "0"
    assert checks["archive_used"] == 0
    assert checks["archive_missing"] == 2
    assert checks["wind_got"] == 0  # 000002 仅 last 由 Wind 供给，非五列齐全
    assert checks["tencent_fallback"] == 2  # 000002 的 open/high/low 退腾讯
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
    monkeypatch.setattr(
        etf_a, "http_get", lambda *args, **kwargs: "\n".join(text_lines)
    )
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
    only_one = _tx_line(
        {
            "code": etf_a.ETF_CODES[0],
            "name": "ETF1",
            "last": "1",
            "prev_close": "1",
            "vol": "1",
        }
    )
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
    ind.update(
        {
            "code": "000001",
            "name": "平安银行",
            "eps_ttm": "2.50",
            "rev_ttm": "100.00",
            "pe_ttm": "4.8000",
        }
    )
    ind2 = dict(zip(indicator_header, indicator_row))
    ind2.update(
        {
            "code": "000002",
            "name": "万  科Ａ",
            "eps_ttm": "-1.00",
            "rev_ttm": "50.00",
            "pe_ttm": "-9.0000",
        }
    )
    ind3 = dict(zip(indicator_header, indicator_row))
    ind3.update(
        {
            "code": "600519",
            "name": "贵州茅台",
            "eps_ttm": "50.00",
            "rev_ttm": "0",
            "pe_ttm": "30.0000",
        }
    )
    _write_csv(
        hub / "财务" / "indicators" / f"indicators_{COMPACT}.csv",
        indicator_header,
        [tuple(row[c] for c in indicator_header) for row in (ind, ind2, ind3)],
    )
    snap_header = contracts.SNAPSHOT_COLUMNS
    snap_rows = {}
    for code, pb, mv in (
        ("000001", "0.5500", "100.0000"),
        ("000002", "0.4000", "50.0000"),
        ("600519", "8.0000", "2000.0000"),
    ):
        row = dict.fromkeys(snap_header, "")
        row.update({"code": code, "name": code, "pb": pb, "total_mv": mv})
        snap_rows[code] = tuple(row[c] for c in snap_header)
    _write_csv(
        hub / "收盘快照" / f"snapshot_{COMPACT}.csv",
        snap_header,
        list(snap_rows.values()),
    )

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
    assert (
        valuation_a._ps_ttm({"total_mv": "2.0001"}, {"rev_ttm": "0.4"}) == "5.0003"
    )  # 5.00025 -> 5.0003
    assert valuation_a._ps_ttm({"total_mv": "10"}, {"rev_ttm": "-1"}) == ""
    assert valuation_a._ps_ttm({"total_mv": ""}, {"rev_ttm": "10"}) == ""


def test_pct_local_rank_percent_and_negative_pe() -> None:
    """名次法 (rank-1)/n*100、窗口裁剪、PE≤0 分位留空与 pe_reliable 门槛。"""
    series = [
        ("2022-01-01", "5"),
        ("2022-01-02", "10"),
        ("2022-01-03", "20"),
        ("2022-01-04", "30"),
    ]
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
    assert moneyflow_a.wind_six(["平安银行", "", "", "", "", "", ""]) == (
        blank,
        "blank",
    )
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


# ---------------------------------------------------------------------------
# W2 返工（#W206）补测：valuation F10 兜底 + moneyflow 缓存回放五路径
# ---------------------------------------------------------------------------


def _write_valuation_fixture(case_dir: Path, *, with_indicators: bool) -> Path:
    """写 universe / quotes_latest / 快照；按需预置 indicators 文件。"""
    src = case_dir / "collect"
    hub = case_dir / "hub"
    _write_csv(
        src / "universe.csv",
        contracts.UNIVERSE_COLUMNS,
        [
            ("000001", "平安银行", "SZ", "主板", "0"),
            ("600519", "贵州茅台", "SH", "主板", "0"),
        ],
    )
    _write_csv(
        src / "quotes_latest.csv",
        contracts.QUOTES_LATEST_COLUMNS,
        [
            ("000001", "平安银行", "11", "11", "11", "11", "11", "100", "0"),
            ("600519", "贵州茅台", "1600", "1600", "1600", "1600", "1600", "100", "0"),
        ],
    )
    snap_header = contracts.SNAPSHOT_COLUMNS
    snap_rows = []
    for code, last, pb, mv in (
        ("000001", "11.15", "0.55", "100.0000"),
        ("600519", "1500", "8.00", "2000.0000"),
    ):
        row = dict.fromkeys(snap_header, "")
        row.update({"code": code, "name": code, "last": last, "pb": pb, "total_mv": mv})
        snap_rows.append(tuple(row[c] for c in snap_header))
    _write_csv(hub / "收盘快照" / f"snapshot_{COMPACT}.csv", snap_header, snap_rows)
    if with_indicators:
        ind_header = contracts.INDICATORS_COLUMNS
        data = {
            "000001": {"eps_ttm": "2.50", "rev_ttm": "100.00", "pe_ttm": "4.4600"},
            "600519": {"eps_ttm": "50.00", "rev_ttm": "200.00", "pe_ttm": "30.0000"},
        }
        rows = []
        for code, vals in data.items():
            row = dict.fromkeys(ind_header, "")
            row.update({"code": code, "name": code, **vals})
            rows.append(tuple(row[c] for c in ind_header))
        _write_csv(
            hub / "财务" / "indicators" / f"indicators_{COMPACT}.csv",
            ind_header,
            rows,
        )
    return hub


def _write_moneyflow_fixture(case_dir: Path) -> tuple[Path, Path]:
    """写 universe/quotes_latest，返回 (src, hub)。"""
    src = case_dir / "collect"
    hub = case_dir / "hub"
    _write_csv(
        src / "universe.csv",
        contracts.UNIVERSE_COLUMNS,
        [
            ("000001", "平安银行", "SZ", "主板", "0"),
            ("600519", "贵州茅台", "SH", "主板", "0"),
        ],
    )
    _write_csv(
        src / "quotes_latest.csv",
        contracts.QUOTES_LATEST_COLUMNS,
        [
            ("000001", "平安银行", "11", "11", "11", "11", "11", "100", "0"),
            ("600519", "贵州茅台", "1600", "1600", "1600", "1600", "1600", "100", "0"),
        ],
    )
    return src, hub


def _write_replay_csv(
    hub: Path,
    stamp: str,
    rows: list[dict[str, str]],
) -> Path:
    """按 MONEYFLOW_OUT_COLUMNS 写一份带日期的回放缓存 CSV。"""
    header = list(moneyflow_a.MONEYFLOW_OUT_COLUMNS)
    table = [tuple(row.get(col, "") for col in header) for row in rows]
    path = (
        hub
        / moneyflow_a.MONEYFLOW_SUBDIR
        / f"{moneyflow_a.MONEYFLOW_PREFIX}_{stamp}.csv"
    )
    _write_csv(path, header, table)
    return path


def _patch_moneyflow_deps(
    monkeypatch: pytest.MonkeyPatch,
    *,
    em_ok: bool,
    rank: dict[str, dict[str, str]] | None = None,
    hub: Path | None = None,
    flows: dict[str, list[tuple[str, Decimal]]] | None = None,
    failures: list[tuple[str, str]] | None = None,
) -> list[str]:
    """替身掉全部网络取数；返回调用过的函数名列表（用于反证实时不读缓存）。

    参数：
        monkeypatch: pytest 的 monkeypatch。
        em_ok: 东财整源探测结果。
        rank: 腾讯排行榜替身结果。
        hub: 给了就把回放候选目录钉到该沙箱 hub。
        flows: 东财全量取数成功序列（默认空）。
        failures: 东财逐只失败明细（默认空，用于造部分失败）。
    """
    calls: list[str] = []
    if hub is not None:
        monkeypatch.setattr(
            moneyflow_a,
            "_replay_dirs",
            lambda hub_root: [hub / moneyflow_a.MONEYFLOW_SUBDIR],
        )
    monkeypatch.setattr(
        moneyflow_a, "fetch_tx_rank", lambda: _tap(calls, "rank", rank or {})
    )

    def _probe(codes: list[str], fetcher: object, label: str) -> tuple[bool, int, str]:
        calls.append(f"probe:{label}")
        return (em_ok if label == "em" else False), 20, ""

    monkeypatch.setattr(moneyflow_a, "probe_source", _probe)
    monkeypatch.setattr(
        moneyflow_a,
        "fetch_many",
        lambda codes, fetcher, **kwargs: _tap(
            calls, "fetch_many", (flows or {}, failures or [], len(codes), 0)
        ),
    )
    monkeypatch.setattr(
        moneyflow_a, "fetch_wind_flow", lambda codes: _tap(calls, "wind", ({}, []))
    )
    return calls


def test_valuation_f10_fallback_when_indicators_missing(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """缺 indicators 当日份（hub 与 src 两处）时走 fin_a 兜底，记 indicators_source='f10' 并带出兜底缺口。"""
    hub = _write_valuation_fixture(case_dir, with_indicators=False)
    seen: list[list[str]] = []

    def _fake_metrics(
        codes: list[str],
        snapshot_map: dict[str, dict[str, str]],
        day: date,
    ) -> tuple[dict[str, dict[str, str]], list[dict[str, str]]]:
        seen.append(codes)
        return (
            {
                "000001": {"eps_ttm": "2", "rev_ttm": "50", "pe_ttm": "5.575"},
                "600519": {"eps_ttm": "-0.0", "rev_ttm": "200", "pe_ttm": ""},
            },
            [{"code": "ALL(2)", "field": "EPSJB", "error": "F10 兜底缺口样本"}],
        )

    monkeypatch.setattr(valuation_a.fin_a, "fetch_valuation_metrics", _fake_metrics)
    rows, checks, gaps = valuation_a.load_valuation(case_dir / "collect", DAY, hub)
    assert seen == [["000001", "600519"]], "当日份全缺时必须调用 fin_a 兜底"
    assert checks["indicators_source"] == "f10"
    assert checks["pe_ttm_nonnull"] == 1
    assert checks["ps_ttm_nonnull"] == 2
    by_code = {row["code"]: row for row in rows}
    assert by_code["000001"]["pe_ttm"] == "5.575"
    assert by_code["000001"]["ps_ttm"] == "2"  # 100 / 50
    assert by_code["600519"]["pe_ttm"] == ""  # eps<=0 裁定：留空，不写 1e17 除零产物
    assert by_code["600519"]["ps_ttm"] == "10"  # 2000 / 200
    assert any(gap["error"] == "F10 兜底缺口样本" for gap in gaps), (
        "兜底缺口必须并入 gaps"
    )
    assert any(gap["field"] == "pe_pct/pb_pct/ps_pct/dv_ratio" for gap in gaps)


def test_valuation_file_path_does_not_call_f10(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """有 indicators 文件时走 file 且不联网调 fin_a。"""
    hub = _write_valuation_fixture(case_dir, with_indicators=True)

    def _forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("有 indicators 文件时禁止调用 fin_a")

    monkeypatch.setattr(valuation_a.fin_a, "fetch_valuation_metrics", _forbidden)
    rows, checks, gaps = valuation_a.load_valuation(case_dir / "collect", DAY, hub)
    assert checks["indicators_source"] == "file"
    assert cast(str, checks["indicators_path"]).endswith(f"indicators_{COMPACT}.csv")
    assert checks["pe_ttm_nonnull"] == 2
    assert checks["ps_ttm_nonnull"] == 2
    assert {row["code"]: row["pe_ttm"] for row in rows} == {
        "000001": "4.46",
        "600519": "30",
    }
    assert all(gap["error"] != "F10 兜底缺口样本" for gap in gaps)


def test_fin_a_eps_nonpositive_leaves_pe_blank() -> None:
    """裁定口径：eps_ttm<=0 时 pe_ttm 置空，不采用 BOT 1e17 除零产物。"""
    series = [
        {
            "REPORT_DATE": "2026-03-31",
            "EPSJB": "-0.6000",
            "TOTALOPERATEREVE": "100000000",
        },
        {
            "REPORT_DATE": "2025-12-31",
            "EPSJB": "1.0000",
            "TOTALOPERATEREVE": "1000000000",
        },
        {
            "REPORT_DATE": "2025-03-31",
            "EPSJB": "0.5000",
            "TOTALOPERATEREVE": "500000000",
        },
    ]
    metrics = fin_a._derive_metrics(series, {"last": "12.06"})
    assert metrics["eps_ttm"] == "-0.1"
    assert metrics["pe_ttm"] == ""
    zero = fin_a._derive_metrics(
        [dict(series[0], EPSJB="-0.5000")] + series[1:], {"last": "12.06"}
    )
    assert zero["eps_ttm"] == "0"
    assert zero["pe_ttm"] == ""
    zero = fin_a._derive_metrics(
        [dict(series[0], EPSJB="0.0000")] + series[1:], {"last": "12.06"}
    )
    assert zero["eps_ttm"] == "0.5"
    assert zero["pe_ttm"] == "24.12"
    assert (
        fin_a._derive_metrics(
            [dict(series[0], EPSJB="0.0000"), dict(series[1], EPSJB="0.0000")]
            + [dict(series[2], EPSJB="0.0000")],
            {"last": "12.06"},
        )["pe_ttm"]
        == ""
    )


def test_moneyflow_fallback_replay_uses_cache_and_flow_last_date(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """probe False + 有缓存 → fallback_used、来源日期、六列原样、flow_last_date 取缓存行。"""
    src, hub = _write_moneyflow_fixture(case_dir)
    _write_replay_csv(
        hub,
        "20261219",
        [
            {
                "code": "000001",
                "flow_last_date": "2026-12-19",
                "main_net_20d": "-7245.69",
                "main_net_20d_pct": "-7.2457",
                "days_20d": "12",
                "main_net_60d": "-12345.67",
                "main_net_60d_pct": "-12.3457",
                "days_60d": "34",
            },
            {"code": "600519", "flow_last_date": "2026-12-19"},
        ],
    )
    _patch_moneyflow_deps(monkeypatch, em_ok=False, hub=hub)
    rows, checks, gaps = moneyflow_a.load_moneyflow(src, DAY, hub)
    assert checks["fallback_used"] is True
    assert checks["fallback_source_date"] == "20261219"
    assert cast(str, checks["fallback_file"]).endswith("moneyflow_20261219.csv")
    assert cast(str, checks["flow_last_date_source"]).startswith("缓存回放行原值")
    for key in (
        "main_net_20d_nonnull",
        "main_net_20d_pct_nonnull",
        "main_net_60d_nonnull",
        "main_net_60d_pct_nonnull",
    ):
        assert checks[key] == 1
    by_code = {row["code"]: row for row in rows}
    assert by_code["000001"]["flow_last_date"] == "2026-12-19"
    assert by_code["000001"]["main_net_20d"] == "-7245.69"
    assert by_code["000001"]["main_net_20d_pct"] == "-7.2457"
    assert by_code["000001"]["days_20d"] == "12"
    assert by_code["000001"]["main_net_60d"] == "-12345.67"
    assert by_code["000001"]["main_net_60d_pct"] == "-12.3457"
    assert by_code["000001"]["days_60d"] == "34"
    assert all(by_code["600519"][col] == "" for col in moneyflow_a.REPLAY_SIX_COLUMNS)
    assert any("改回放 2026-12-19" in gap["error"] for gap in gaps)


def test_moneyflow_fallback_without_cache_leaves_six_columns_blank(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """probe False + 无缓存 → fallback_used=False、六列留空并写 gaps。"""
    src, hub = _write_moneyflow_fixture(case_dir)
    _patch_moneyflow_deps(monkeypatch, em_ok=False, hub=hub)
    rows, checks, gaps = moneyflow_a.load_moneyflow(src, DAY, hub)
    assert checks["fallback_used"] is False
    assert checks["fallback_source_date"] == ""
    assert checks["fallback_file"] == ""
    assert all(row[col] == "" for row in rows for col in moneyflow_a.REPLAY_SIX_COLUMNS)
    assert any("六列留空" in gap["error"] for gap in gaps)


def test_moneyflow_realtime_does_not_read_cache(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """probe True → 实时分支走 window_columns、fallback_used=False、不读缓存。"""
    src, hub = _write_moneyflow_fixture(case_dir)
    _write_replay_csv(
        hub,
        "20261219",
        [{"code": "000001", "main_net_20d": "SHOULD_NOT_BE_READ"}],
    )
    calls = _patch_moneyflow_deps(monkeypatch, em_ok=True, hub=hub)
    called_read: list[str] = []
    monkeypatch.setattr(
        moneyflow_a,
        "_read_replay_file",
        lambda path: _tap(called_read, str(path), None),
    )
    monkeypatch.setattr(
        moneyflow_a,
        "window_columns",
        lambda flow, amounts: {
            "main_net_20d": "111",
            "main_net_20d_pct": "1.11",
            "days_20d": "7",
            "main_net_60d": "222",
            "main_net_60d_pct": "2.22",
            "days_60d": "30",
        },
    )
    rows, checks, _gaps = moneyflow_a.load_moneyflow(src, DAY, hub)
    assert "probe:em" in calls and "probe:ths" in calls
    assert called_read == [], "实时分支不得触碰回放文件"
    assert checks["fallback_used"] is False
    assert checks["fallback_source_date"] == ""
    assert cast(str, checks["flow_last_date_source"]).startswith("东财日线末根")
    assert {row["code"]: row["main_net_20d"] for row in rows} == {
        "000001": "111",
        "600519": "111",
    }


def test_moneyflow_replay_rejects_future_cache(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """缓存文件日期晚于目标日不得被选中（只读更早的一份）。"""
    src, hub = _write_moneyflow_fixture(case_dir)
    _write_replay_csv(hub, "20261223", [{"code": "000001", "main_net_20d": "FUTURE"}])
    _write_replay_csv(hub, "20261219", [{"code": "000001", "main_net_20d": "PAST"}])
    _patch_moneyflow_deps(monkeypatch, em_ok=False, hub=hub)
    rows, checks, _gaps = moneyflow_a.load_moneyflow(src, DAY, hub)
    assert checks["fallback_source_date"] == "20261219"
    assert cast(str, checks["fallback_file"]).endswith("moneyflow_20261219.csv")
    assert {row["code"]: row["main_net_20d"] for row in rows}["000001"] == "PAST"


def test_moneyflow_replay_skips_all_blank_cache(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """六列全空的缓存判不可用，继续看更旧的一份。"""
    src, hub = _write_moneyflow_fixture(case_dir)
    blank_row = {"code": "000001", "main_net_20d": "", "days_60d": ""}
    _write_replay_csv(hub, "20261221", [blank_row])
    _write_replay_csv(
        hub,
        "20261218",
        [{"code": "000001", "main_net_20d": "OLDER_OK"}],
    )
    _patch_moneyflow_deps(monkeypatch, em_ok=False, hub=hub)
    rows, checks, _gaps = moneyflow_a.load_moneyflow(src, DAY, hub)
    assert checks["fallback_source_date"] == "20261218"
    assert cast(str, checks["fallback_file"]).endswith("moneyflow_20261218.csv")
    assert {row["code"]: row["main_net_20d"] for row in rows}["000001"] == "OLDER_OK"


def _write_wide_moneyflow_fixture(case_dir: Path) -> tuple[Path, Path]:
    """写 4 只票的 universe/quotes_latest，返回 (src, hub)。

    功能：专门给「部分失败率」用例用——2 只票时失败 1 只即 50%，永远超阈值，
        造不出「未超阈值」的一侧，故要 4 只票（失败 1 只 = 25%）。

    参数：
        case_dir: 用例自己的沙箱目录。

    返回：`(src, hub)`。

    异常：无。

    副作用：在 case_dir 下写两个 CSV。
    """
    src = case_dir / "collect"
    hub = case_dir / "hub"
    members = (
        ("000001", "平安银行"),
        ("000002", "万科A"),
        ("600519", "贵州茅台"),
        ("600036", "招商银行"),
    )
    _write_csv(
        src / "universe.csv",
        contracts.UNIVERSE_COLUMNS,
        [(code, name, "SZ", "主板", "0") for code, name in members],
    )
    _write_csv(
        src / "quotes_latest.csv",
        contracts.QUOTES_LATEST_COLUMNS,
        [
            (code, name, "11", "11", "11", "11", "11", "100", "0")
            for code, name in members
        ],
    )
    return src, hub


def test_moneyflow_partial_failure_below_limit_keeps_live_and_records_gap(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """部分失败未超阈值 → 保留实时值、fallback_used=False，但 gaps 必须登记失败只数/失败率/未启用回放。"""
    src, hub = _write_wide_moneyflow_fixture(case_dir)
    flows = {
        code: [("2026-12-22", Decimal(100))] for code in ("000001", "000002", "600519")
    }
    _patch_moneyflow_deps(
        monkeypatch,
        em_ok=True,
        hub=hub,
        flows=flows,
        failures=[("600036", "OSError: timed out")],
    )
    rows, checks, gaps = moneyflow_a.load_moneyflow(src, DAY, hub)
    assert checks["fallback_used"] is False
    assert checks["em_failed"] == 1
    assert checks["em_fail_ratio"] == "0.250"
    by_code = {row["code"]: row for row in rows}
    # 成功的那几只走真实 window_columns（一天 100 元 → 0.01 万元），失败的那只六列留空
    assert by_code["000001"]["main_net_20d"] == "0.01"
    assert all(by_code["600036"][col] == "" for col in moneyflow_a.REPLAY_SIX_COLUMNS)
    partial = [gap for gap in gaps if "部分失败" in gap["error"]]
    assert len(partial) == 1, gaps
    text = partial[0]["error"]
    assert "1/4" in text and "25.0%" in text and "未启用回放" in text
    assert "异常分布 OSError×1" in text and "首例原文：OSError: timed out" in text
    assert partial[0]["field"] == "/".join(moneyflow_a.REPLAY_SIX_COLUMNS)


def test_moneyflow_partial_failure_over_limit_degrades_to_replay(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """部分失败率超阈值 + 有缓存 → 整日改走回放（fallback_used=True）、缺口写明判源降级。"""
    src, hub = _write_moneyflow_fixture(case_dir)
    _write_replay_csv(
        hub,
        "20261219",
        [
            {"code": "000001", "main_net_20d": "-7245.69", "days_60d": "34"},
            {"code": "600519", "main_net_20d": ""},
        ],
    )
    _patch_moneyflow_deps(
        monkeypatch,
        em_ok=True,
        hub=hub,
        flows={"000001": [("2026-12-22", Decimal(100))]},
        failures=[("600519", "timeout")],
    )
    rows, checks, gaps = moneyflow_a.load_moneyflow(src, DAY, hub)
    assert checks["fallback_used"] is True
    assert checks["fallback_source_date"] == "20261219"
    assert checks["em_failed"] == 1
    assert checks["em_fail_ratio"] == "0.500"
    by_code = {row["code"]: row for row in rows}
    assert by_code["000001"]["main_net_20d"] == "-7245.69"
    degraded = [gap for gap in gaps if "判源降级" in gap["error"]]
    assert len(degraded) == 1, gaps
    assert "1/2" in degraded[0]["error"] and "50.0%" in degraded[0]["error"]
    assert "改回放 2026-12-19" in degraded[0]["error"]


def test_moneyflow_partial_failure_over_limit_without_cache_keeps_live_and_says_no_replay(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """部分失败率超阈值但无缓存 → 保留实时值、fallback_used=False，缺口必须写明「未启用回放」。"""
    src, hub = _write_moneyflow_fixture(case_dir)
    _patch_moneyflow_deps(
        monkeypatch,
        em_ok=True,
        hub=hub,
        flows={"000001": [("2026-12-22", Decimal(100))]},
        failures=[("600519", "timeout")],
    )
    rows, checks, gaps = moneyflow_a.load_moneyflow(src, DAY, hub)
    assert checks["fallback_used"] is False
    assert checks["fallback_source_date"] == ""
    by_code = {row["code"]: row for row in rows}
    assert by_code["000001"]["main_net_20d"] == "0.01"
    assert all(by_code["600519"][col] == "" for col in moneyflow_a.REPLAY_SIX_COLUMNS)
    texts = [gap["error"] for gap in gaps]
    assert any("判源降级" in text for text in texts), texts
    assert any(
        "缓存目录也没有可用回放文件" in text and "未启用回放" in text for text in texts
    ), texts


def test_wind_failure_gap_carries_exception_distribution_and_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wind 整源失败 → 一条聚合 gap：异常分布 + 首例原文 + 非 JSON 正文前 80 字。

    功能：钉住 W240-B1 —— 额度耗尽时服务端回的是中文提示而不是 JSON，
        `ValueError` 必须带出正文前 80 字，且不能一批评一条（93 批只写 1 条）。
    """
    quota = "原因：本月套餐工具调用额度已用完，请下月 1 号后再试"

    class _FakeClient:
        """只回一段非 JSON 正文的 Wind 客户端替身。"""

        def __init__(self, url: str, token: str) -> None:
            del url, token

        def call_tool(self, name: str, arguments: dict[str, object]) -> str:
            del name, arguments
            return quota

    monkeypatch.setattr(wind_mod, "_load_credentials", lambda: ("http://x", "t"))
    monkeypatch.setattr(wind_mod, "_McpClient", _FakeClient)
    _got, failures = moneyflow_a.fetch_wind_flow(["000001", "600519"])
    assert len(failures) == 1, failures
    text = failures[0]
    assert "1 批中 1 批失败" in text
    # 单批两次机会都失败 → ValueError 计 2 次
    assert "异常分布 ValueError×2" in text
    assert "首例原文：ValueError: 非 JSON 响应" in text
    assert "响应正文前 80 字" in text
    assert "额度已用完" in text
    # 不再逐批写「batch N 失败」
    assert "batch " not in text


def test_partial_fail_gap_aggregates_exception_types_with_first_example() -> None:
    """东财部分失败 gap 必须带异常分布（按类型计数）与各类型首例原文。"""
    failures = [
        ("600036", "ValueError: 非 JSON 响应：<html>"),
        ("000002", "OSError: 连接被重置"),
        ("600519", "ValueError: 非 JSON 响应：<html>"),
    ]
    gap = moneyflow_a._partial_fail_gap(10, 3, Decimal("0.3"), failures)
    text = gap["error"]
    assert "3/10" in text
    assert "异常分布 ValueError×2、OSError×1" in text
    assert "首例原文：ValueError: 非 JSON 响应：<html>" in text
    # 只留首例，不把每条都抄进来
    assert text.count("非 JSON 响应") == 1


def test_consecutive_failures_trip_breaker_and_stop_requesting() -> None:
    """连续失败达上限 → 停止提交剩余代码：cut 之前一只不少、之后零请求。"""
    codes = [f"{index:06d}" for index in range(300)]
    requested: list[str] = []

    def _fail(code: str) -> None:
        requested.append(code)
        raise OSError("连接被重置")

    results, failures, cut, trip_at = moneyflow_a.fetch_many(codes, _fail, breaker=True)
    assert results == {}
    # 触发熔断的是第 100 只连续失败；并发按 32 只一波，故已请求边界是 128
    assert trip_at == moneyflow_a.EM_CONSECUTIVE_FAIL_LIMIT
    assert cut == moneyflow_a.FETCH_WORKERS * 4
    assert len(failures) == cut
    # 并发按 32 只一波提交，第 100 只落在第 4 波（32×4=128）里
    assert len(requested) == moneyflow_a.FETCH_WORKERS * 4
    assert set(requested) == set(codes[:cut])
    assert not set(codes[cut:]) & set(requested)


def test_breaker_gap_says_start_index_and_how_many_not_requested(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """熔断缺口写明「第 k 只起熔断、剩余 m 只未请求、已取 n 只」，且无缓存时如实说未回放。

    回放查找直接钉成「无缓存」：`hub=legacy` 下 `_replay_dirs()` 无论 `hub_root`
    给什么，都会把 BOT 只读镜像挂成二级候选（`data_hub/资金流` 里有真缓存），
    本用例会随开关状态起落（W240 实测只在 legacy 下红）。回放查找本身的候选顺序
    由其它用例覆盖，这里只验缺口文案。
    """
    total = 300
    codes = [f"{index:06d}" for index in range(total)]
    failures = [(code, "OSError: 连接被重置") for code in codes[:100]]
    monkeypatch.setattr(
        moneyflow_a,
        "_collect_em",
        lambda codes: ({}, True, 20, failures, "", 128, 100),
    )
    monkeypatch.setattr(
        moneyflow_a,
        "_collect_ths",
        lambda flows, gaps: ({}, False),
    )
    monkeypatch.setattr(
        moneyflow_a,
        "_find_replay_cache",
        lambda hub_root, day: None,
    )
    gaps: list[dict[str, str]] = []
    sources = moneyflow_a._collect_sources(codes, gaps, tmp_path, DAY, {})
    assert sources.em_cut == 128
    assert sources.em_trip_at == 100
    assert sources.replay is None
    texts = [gap["error"] for gap in gaps]
    assert any(
        "连续失败达 100 只，第 100 只起熔断，剩余 172 只未请求（已取 0 只）" in text
        for text in texts
    ), texts
    assert any("未启用回放" in text for text in texts), texts
    assert any("异常分布 OSError×100" in text for text in texts), texts


# ---------------------------------------------------------------------------
# W229 修复：valuation 只认当日份 indicators，不跨日读 latest；构建序 indicators 先于 valuation
# ---------------------------------------------------------------------------


def _write_indicators_table(path: Path, rows: dict[str, dict[str, str]]) -> None:
    """按 INDICATORS_COLUMNS 写一份财务指标表夹具（缺省列留空）。"""
    ind_header = contracts.INDICATORS_COLUMNS
    table: list[tuple[str, ...]] = []
    for code, vals in rows.items():
        row = dict.fromkeys(ind_header, "")
        row.update({"code": code, "name": code, **vals})
        table.append(tuple(row[c] for c in ind_header))
    _write_csv(path, ind_header, table)


def test_valuation_ignores_stale_latest_indicators(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T1：hub 只有旧日份与 latest、没有当日份时，不得采用它们，改走 F10 兜底。"""
    hub = _write_valuation_fixture(case_dir, with_indicators=False)
    stale = {
        "000001": {"eps_ttm": "1.00", "rev_ttm": "50.00", "pe_ttm": "99.9900"},
        "600519": {"eps_ttm": "1.00", "rev_ttm": "50.00", "pe_ttm": "88.8800"},
    }
    _write_indicators_table(
        hub / "财务" / "indicators" / "indicators_20261221.csv", stale
    )
    _write_indicators_table(
        hub / "财务" / "indicators" / "indicators_latest.csv", stale
    )
    seen: list[list[str]] = []

    def _fake_metrics(
        codes: list[str],
        snapshot_map: dict[str, dict[str, str]],
        day: date,
    ) -> tuple[dict[str, dict[str, str]], list[dict[str, str]]]:
        seen.append(codes)
        return (
            {
                "000001": {"eps_ttm": "2", "rev_ttm": "100", "pe_ttm": "5.575"},
                "600519": {"eps_ttm": "50", "rev_ttm": "200", "pe_ttm": "30"},
            },
            [],
        )

    monkeypatch.setattr(valuation_a.fin_a, "fetch_valuation_metrics", _fake_metrics)
    rows, checks, _gaps = valuation_a.load_valuation(case_dir / "collect", DAY, hub)
    by_code = {row["code"]: row["pe_ttm"] for row in rows}
    assert seen == [["000001", "600519"]], "当日份缺失时必须走 F10 兜底"
    assert checks["indicators_source"] == "f10"
    assert checks["indicators_path"] == ""
    assert by_code == {"000001": "5.575", "600519": "30"}, "不得采用旧 latest 的 pe_ttm"


def test_build_datasets_indicators_before_valuation() -> None:
    """T2：全量构建执行序中 indicators 必须先于 valuation。"""
    # 包 __init__ 用函数 build 覆盖了同名子模块属性，故从 sys.modules 取模块对象
    build_module = sys.modules["stockgroup.data.hubbuild.build"]
    assert build_module.DATASETS.index("indicators") < build_module.DATASETS.index(
        "valuation"
    )
    assert build_module.DEFAULT_DATASETS == build_module.W1_DATASETS


# ---------------------------------------------------------------------------
# W242：pct_local 并发/请求预算、连续失败熔断、聚合缺口与 checks.fail_ratio
# ---------------------------------------------------------------------------


def _write_pct_universe(case_dir: Path, count: int) -> Path:
    """造 `pct_local` 的最小上游：universe.csv（5 列）+ quotes_latest.csv（9 列）。

    参数：
        case_dir: 用例独占目录。
        count: 代码只数（代码按 000001 起顺序编号）。

    返回：
        `--src` 根（`case_dir / "collect"`）。

    异常：无。

    副作用：写两份 CSV（LF）。
    """
    src = case_dir / "collect"
    codes = [f"{index + 1:06d}" for index in range(count)]
    _write_csv(
        src / "universe.csv",
        contracts.UNIVERSE_COLUMNS,
        [(code, f"票{code}", "SZ", "主板", "0") for code in codes],
    )
    _write_csv(
        src / "quotes_latest.csv",
        contracts.QUOTES_LATEST_COLUMNS,
        [
            (code, f"票{code}", "10", "10", "10", "10", "10", "100", "0")
            for code in codes
        ],
    )
    return src


def _ok_fields(code: str) -> dict[str, str]:
    """成功只的 `rank_percent` 形状（数值不重要，只要九列能落）。"""
    return {
        "pe_ttm": "10.0000",
        "pe_pct_5y": "50.0000",
        "pe_n": "1200",
        "pe_reliable": "1",
        "as_of_date": "2026-12-22",
        "note": "",
    }


def test_pct_local_aggregate_gap_carries_distribution_and_first_example(
    monkeypatch: pytest.MonkeyPatch,
    case_dir: Path,
) -> None:
    """W242 B：全池聚合缺口一带异常分布 top3 与首例原文，且逐条 gap 仍保留。"""

    def _fake_fetch(code: str) -> dict[str, str]:
        if code == "000002":
            raise ValueError("东财无 PE_TTM 序列")
        if code == "000004":
            raise OSError("连续 3 次取数失败: boom")
        return _ok_fields(code)

    monkeypatch.setattr(pct_local_a, "_fetch_one", _fake_fetch)
    monkeypatch.setattr(pct_local_a, "PCT_LOCAL_MODE", "live")
    src = _write_pct_universe(case_dir, 5)
    _rows, _checks, gaps = pct_local_a.load_pct_local(src, DAY)

    aggregate = [gap for gap in gaps if gap["code"] == "ALL(5)"]
    assert len(aggregate) == 1, gaps
    text = aggregate[0]["error"]
    assert aggregate[0]["field"] == "pe_pct_5y"
    assert "东财估值序列取数失败 2/5 只（失败率 40.0%）" in text, text
    assert "异常分布 " in text and "ValueError×1" in text and "OSError×1" in text, text
    assert "首例原文：ValueError: 东财无 PE_TTM 序列" in text, text
    assert "熔断" not in text, "未熔断时不得出现熔断补充"
    assert [gap["code"] for gap in gaps][:2] == ["000002", "000004"]


def test_pct_local_breaker_stops_at_limit_and_leaves_rest_unrequested(
    monkeypatch: pytest.MonkeyPatch,
    case_dir: Path,
) -> None:
    """W242 A3：连续失败达 100 只即熔断，剩余只零请求，缺口写清 1 起序号。"""
    requested: list[str] = []
    total = 300
    codes = [f"{index + 1:06d}" for index in range(total)]

    def _always_fail(code: str) -> dict[str, str]:
        requested.append(code)
        raise OSError("连续 3 次取数失败: boom")

    monkeypatch.setattr(pct_local_a, "_fetch_one", _always_fail)
    monkeypatch.setattr(pct_local_a, "PCT_LOCAL_MODE", "live")
    src = _write_pct_universe(case_dir, total)
    _rows, checks, gaps = pct_local_a.load_pct_local(src, DAY)

    # 滚窗 2×24 在途：第 100 只（1 起）触发熔断时窗口已提交到 cut，之后不得再提交
    cut = checks["consecutive_cut"]
    assert pct_local_a.WORKERS == 24
    assert isinstance(cut, int) and 100 <= cut <= 100 + pct_local_a.WORKERS * 2, checks
    assert requested == codes[:cut], "熔断后不得再提交剩余代码"
    assert len(requested) == cut, (len(requested), cut)
    assert checks["fetch_failed"] == cut
    assert checks["fail_ratio"] == "1.000"
    text = next(gap["error"] for gap in gaps if gap["code"] == f"ALL({total})")
    assert f"连续失败达 100 只，第 100 只起熔断，剩余 {total - cut} 只未请求" in text, (
        text
    )


def test_pct_local_fail_ratio_matches_actual_failure_rate(
    monkeypatch: pytest.MonkeyPatch,
    case_dir: Path,
) -> None:
    """W242 B5：checks.fail_ratio 为三位小数、与「失败/已判定」一致；未熔断时 consecutive_cut=0。"""

    def _fake_fetch(code: str) -> dict[str, str]:
        if code == "000007":
            raise ValueError("东财无 PE_TTM 序列")
        return _ok_fields(code)

    monkeypatch.setattr(pct_local_a, "_fetch_one", _fake_fetch)
    monkeypatch.setattr(pct_local_a, "PCT_LOCAL_MODE", "live")
    src = _write_pct_universe(case_dir, 10)
    _rows, checks, _gaps = pct_local_a.load_pct_local(src, DAY)

    assert checks["rows"] == 10
    assert checks["fetched"] == 9
    assert checks["fetch_failed"] == 1
    assert checks["fail_ratio"] == "0.100", checks
    assert checks["consecutive_cut"] == 0, checks


# ---------------------------------------------------------------------------
# W243：增量 PE 历史库（history 生产路径）与一次性回填
# ---------------------------------------------------------------------------


def _seed_pe_db(path: Path, rows: list[tuple[str, str, str]]) -> None:
    """按 `(code, trade_date, pe_ttm)` 造一个小 PE 库。

    参数：
        path: 库文件路径。
        rows: 三元组列表。

    返回：无。

    异常：
        `sqlite3.Error`: 建表或写入失败。

    副作用：写库文件。
    """
    conn = pe_history.connect(path)
    try:
        pe_history.upsert_day(conn, "seed", [])
        for day in sorted({row[1] for row in rows}):
            pe_history.upsert_day(
                conn,
                day,
                [(code, text) for code, trade_day, text in rows if trade_day == day],
            )
    finally:
        conn.close()


def test_pe_history_upsert_window_and_stats_are_idempotent(case_dir: Path) -> None:
    """W243 A：整批入库幂等、按代码取序列升序、统计行数与代码数一致。"""
    db_path = case_dir / "pe.db"
    _seed_pe_db(
        db_path,
        [
            ("000001", "2026-12-22", "5.1000"),
            ("000001", "2026-12-23", "5.2000"),
            ("600519", "2026-12-23", "23.3679"),
        ],
    )
    conn = pe_history.connect(db_path)
    try:
        assert pe_history.series_window(conn, "000001") == [
            ("2026-12-22", "5.1000"),
            ("2026-12-23", "5.2000"),
        ]
        assert pe_history.has_day_row(conn, "600519", "2026-12-23") is True
        assert pe_history.has_day_row(conn, "600519", "2026-12-22") is False
        # 同键重写只覆盖不新增
        pe_history.upsert_day(conn, "2026-12-23", [("000001", "5.2000")])
        stats = pe_history.db_stats(conn, min_points=2)
    finally:
        conn.close()
    assert stats["rows"] == 3, stats
    assert stats["codes"] == 2, stats
    assert stats["first_day"] == "2026-12-22" and stats["last_day"] == "2026-12-23", (
        stats
    )
    # 000001 有 2 点、600519 有 1 点 → 低于下限 2 点的只有 600519
    assert stats["below_min_codes"] == 1, stats


def test_pe_history_path_reuses_rank_percent_and_names_two_gap_kinds(
    monkeypatch: pytest.MonkeyPatch,
    case_dir: Path,
) -> None:
    """W243 B：history 路径口径复用 `rank_percent`；两类缺口文案各自点名。"""
    db_path = case_dir / "pe.db"
    _seed_pe_db(
        db_path,
        [
            ("000001", "2026-12-19", "10.0000"),
            ("000001", "2026-12-20", "11.0000"),
            ("000001", "2026-12-21", "12.0000"),
            # 000002 库里有历史，但当日批量不返回它
            ("000002", "2026-12-19", "8.0000"),
        ],
    )
    monkeypatch.setattr(pe_history, "PE_DB_PATH", db_path)
    monkeypatch.setattr(pe_history, "fetch_day", lambda day: [("000001", "13.0000")])
    src = _write_pct_universe(case_dir, 3)
    rows, checks, gaps = pct_local_a.load_pct_local(src, DAY)
    by_code = {row["code"]: row for row in rows}

    expected = pct_local_a.rank_percent(
        [
            ("2026-12-19", "10.0000"),
            ("2026-12-20", "11.0000"),
            ("2026-12-21", "12.0000"),
            ("2026-12-22", "13.0000"),
        ]
    )
    got = by_code["000001"]
    for column in ("pe_ttm", "pe_pct_5y", "pe_n", "pe_reliable", "as_of_date"):
        assert got[column] == expected[column], (column, got[column], expected[column])
    assert got["src"] == f"东财本地名次法(n={expected['pe_n']})"
    assert checks["mode"] == "history", checks
    assert checks["missing_day"] == 1 and checks["missing_db"] == 1, checks

    messages = {(gap["code"], gap["error"]) for gap in gaps}
    assert (
        "000002",
        "当日批量缺该只行（2026-12-22 无 PE_TTM 行，停牌/退市？），该只按库内最后交易日计算",
    ) in messages, messages
    assert ("000003", "本地库无该只序列（回填缺失）") in messages, messages
    assert by_code["000003"]["src"] == "本地库缺序列"
    assert "ALL(3)" in {gap["code"] for gap in gaps}


def test_pe_history_missing_db_raises_data_missing(
    monkeypatch: pytest.MonkeyPatch,
    case_dir: Path,
) -> None:
    """W243 B：本地库不存在时直接报错并给回填命令，不许悄悄退到 live。"""
    monkeypatch.setattr(pe_history, "PE_DB_PATH", case_dir / "absent.db")
    src = _write_pct_universe(case_dir, 1)
    with pytest.raises(DataMissingError) as excinfo:
        pct_local_a.load_pct_local(src, DAY)
    assert "本地 PE 库不存在" in str(excinfo.value)
    assert "pe_history --backfill" in str(excinfo.value)


def test_pe_history_backfill_resumes_from_progress(
    monkeypatch: pytest.MonkeyPatch,
    case_dir: Path,
) -> None:
    """W243 A：回填按进度跳过已完成交易日，重跑不再请求。"""
    db_path = case_dir / "pe.db"
    progress = case_dir / "progress.json"
    progress.write_text(
        '{"days_done": ["2026-12-22"], "days_failed": {}, "rows": 2, "requests": 4}',
        encoding="utf-8",
    )
    calls: list[str] = []

    def _fake_fetch(day: object) -> list[tuple[str, str]]:
        calls.append(str(day))
        return [("000001", "5.1000"), ("600519", "23.3679")]

    monkeypatch.setattr(pe_history, "fetch_day", _fake_fetch)
    days = ["2026-12-22", "2026-12-23"]
    first = pe_history.backfill(db_path=db_path, progress_path=progress, days=days)
    assert calls == ["2026-12-23"], calls
    assert first["done"] == 1 and first["failed"] == 0, first
    assert first["rows"] == 4, first

    calls.clear()
    second = pe_history.backfill(db_path=db_path, progress_path=progress, days=days)
    assert calls == [], "进度已覆盖全部交易日时不得再发请求"
    assert second["done"] == 0, second


def test_pct_local_source_text_follows_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """W244：meta.source 必须与取数方式一致——history 说批量落库，live 说逐只全序列。"""
    monkeypatch.setattr(pct_local_a, "PCT_LOCAL_MODE", "history")
    history_text = pct_local_a.PCT_LOCAL_SOURCE
    assert "按交易日批量取全市场" in history_text, history_text
    assert "落本地 PE 历史库" in history_text, history_text
    assert "逐只 PE_TTM 全序列" not in history_text, history_text

    monkeypatch.setattr(pct_local_a, "PCT_LOCAL_MODE", "live")
    live_text = pct_local_a.PCT_LOCAL_SOURCE
    assert live_text == (
        "东财 RPT_VALUEANALYSIS_DET 逐只 PE_TTM 全序列，本地按名次法算 5 年分位"
        "（pct=(rank-1)/n*100）"
    ), live_text
    assert "批量" not in live_text, live_text

    with pytest.raises(ValueError):
        pct_local_a._source_text("bogus")
