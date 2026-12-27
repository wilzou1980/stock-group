"""W4-b：`snapshot_a` 当日归档优先（quotes_latest.csv）的单元测试。

功能：
    钉住 2026-12-25 由开发经理批准的「归档优先」口径，全部用本地替身、不联网：
    ① 无 `quotes_latest.csv` 时行为与旧版完全一致（Wind 五列首发 + 腾讯逐列回退，
       `checks.archive_used` 为 0）；
    ② 有归档时 name/last/prev_close/open/high/low/vol/amplitude 八列取归档值，
       `vol` 由手换算成股（×100），缺失的 amount/float_mv 等仍回源腾讯；
    ③ 归档表头与九列契约不符时抛 `ContractError`，不静默降级；
    ④ 归档缺某只代码时该只整体回源，并计入 `archive_missing`。

为什么自建夹具目录：本机 basetemp 落在系统临时区被沙箱 ACL 拒绝，故同
    `test_hubbuild_w2.py` 在 `data/tmp/` 下建一次性目录并在用例结束删除；
    不写真实 `data/hub`、`data/collect`、`D:\\AI文档\\BOT`。

依据：`stockgroup/data/hubbuild/sources/snapshot_a.py`、`stockgroup/data/contracts.py`。
副作用：仅在本仓库 `data/tmp/` 下建、删一次性夹具目录；monkeypatch 只作用于进程内。
"""

from __future__ import annotations

import csv
import shutil
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest

from stockgroup.data import contracts
from stockgroup.data.hubbuild.sources import etf_a, snapshot_a
from stockgroup.errors import ContractError

REPO_ROOT: Path = Path(__file__).resolve().parents[2]
CASE_ROOT: Path = REPO_ROOT / "data" / "tmp" / "test_hubbuild_w2_quotes"
DAY: date = date(2026, 12, 22)

UNIVERSE_ROWS: list[tuple[str, ...]] = [
    ("000001", "平安银行", "SZ", "主板", "0"),
    ("000002", "万  科Ａ", "SZ", "主板", "0"),
]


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


def _write_universe(src: Path) -> None:
    """写两只股票的标的池夹具。"""
    _write_csv(src / "universe.csv", contracts.UNIVERSE_COLUMNS, UNIVERSE_ROWS)


def _tencent_stub() -> dict[str, dict[str, str]]:
    """腾讯回源替身：000001/000002 各 16 列里非归档的 8 列（含 vol 股数）。"""
    text = "\n".join(
        [
            _tx_line(
                {
                    "code": "000001",
                    "name": "平安银行",
                    "last": "11.98",
                    "prev_close": "11.88",
                    "open": "11.90",
                    "high": "12.05",
                    "low": "11.75",
                    "vol": "110",
                    "amount": "130000.5",
                    "turnover_rate": "1.30",
                    "vol_ratio": "1.15",
                    "amplitude": "2.60",
                    "float_mv": "2400.10",
                    "total_mv": "2400.20",
                    "pb": "0.58",
                }
            ),
            _tx_line(
                {
                    "code": "000002",
                    "name": "万  科Ａ",
                    "last": "9.02",
                    "prev_close": "8.95",
                    "open": "8.97",
                    "high": "9.10",
                    "low": "8.88",
                    "vol": "200",
                    "amount": "180000.0",
                    "turnover_rate": "1.50",
                    "vol_ratio": "1.20",
                    "amplitude": "2.45",
                    "float_mv": "1000.30",
                    "total_mv": "1050.40",
                    "pb": "0.42",
                }
            ),
        ]
    )
    parsed: dict[str, dict[str, str]] = {}
    snapshot_a._parse_tx_lines(text, parsed)
    return parsed


def _wind_stub() -> dict[str, dict[str, str]]:
    """Wind 五列替身：000001 全给、000002 只给 last。"""
    return {
        "000001": {
            "last": "12.01",
            "prev_close": "11.81",
            "open": "11.86",
            "high": "12.02",
            "low": "11.71",
        },
        "000002": {"last": "8.99"},
    }


def test_without_archive_keeps_wind_first(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """无 quotes_latest.csv 时完全走旧版：Wind 五列首发、腾讯补缺、archive_used=0。"""
    src = case_dir / "collect"
    src.mkdir(parents=True, exist_ok=True)
    _write_universe(src)
    monkeypatch.setattr(snapshot_a, "fetch_tencent_full", lambda codes: _tencent_stub())
    monkeypatch.setattr(snapshot_a, "fetch_snapshot_wind", lambda codes: _wind_stub())

    rows, checks, gaps = snapshot_a.load_snapshot(src, DAY)

    assert [row["code"] for row in rows] == ["000001", "000002"]
    assert rows[0]["last"] == "12.01"  # Wind 首发
    assert rows[1]["open"] == "8.97"  # Wind 缺列 → 腾讯
    assert rows[0]["vol"] == "11000"  # 腾讯 vol 手×100
    assert checks["archive_used"] == 0
    assert checks["archive_rows"] == 0
    assert gaps == []


def test_archive_first_overrides_eight_columns(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """有归档时八列取归档（vol 换算成股），amount/float_mv 等仍回源腾讯。"""
    src = case_dir / "collect"
    src.mkdir(parents=True, exist_ok=True)
    _write_universe(src)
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
            ("000002", "万  科Ａ", "8.99", "8.90", "8.95", "9.10", "8.80", "0", "3.37"),
        ],
    )
    monkeypatch.setattr(snapshot_a, "fetch_tencent_full", lambda codes: _tencent_stub())
    monkeypatch.setattr(snapshot_a, "fetch_snapshot_wind", lambda codes: _wind_stub())

    rows, checks, gaps = snapshot_a.load_snapshot(src, DAY)

    assert rows[0]["last"] == "11.9"  # 归档压过 Wind 的 12.01（数值归一化）
    assert rows[0]["name"] == "平安银行"
    assert rows[0]["vol"] == "10000"  # 归档 100 手 → 10000 股
    assert rows[0]["amount"] == "130000.5"  # 归档无 amount → 腾讯
    assert rows[0]["float_mv"] == "2400.1"  # 归档无 float_mv → 腾讯
    assert rows[0]["amplitude"] == "2.54"  # 归档第九列
    assert rows[1]["is_suspended"] == "1"  # 归档 vol=0
    assert checks["archive_used"] == 2
    assert checks["archive_missing"] == 0
    assert checks["archive_conflict"] == 1  # 000001 归档 11.9 vs 实时 12.01
    assert checks["wind_got"] == 0  # 归档供上后不再用 Wind
    assert gaps == []


def test_archive_header_mismatch_raises(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """归档表头与九列契约不符 → ContractError，不静默跳过。"""
    src = case_dir / "collect"
    src.mkdir(parents=True, exist_ok=True)
    _write_universe(src)
    _write_csv(
        src / "quotes_latest.csv",
        ("code", "name", "last", "prev_close"),
        [("000001", "平安银行", "11.90", "11.80")],
    )
    monkeypatch.setattr(snapshot_a, "fetch_tencent_full", lambda codes: _tencent_stub())
    monkeypatch.setattr(snapshot_a, "fetch_snapshot_wind", lambda codes: _wind_stub())

    with pytest.raises(ContractError):
        snapshot_a.load_snapshot(src, DAY)


def test_archive_missing_code_falls_back(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """归档只有 000001 时，000002 整体回源并计入 archive_missing。"""
    src = case_dir / "collect"
    src.mkdir(parents=True, exist_ok=True)
    _write_universe(src)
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
            )
        ],
    )
    monkeypatch.setattr(snapshot_a, "fetch_tencent_full", lambda codes: _tencent_stub())
    monkeypatch.setattr(snapshot_a, "fetch_snapshot_wind", lambda codes: _wind_stub())

    rows, checks, gaps = snapshot_a.load_snapshot(src, DAY)

    assert rows[0]["last"] == "11.9"
    assert rows[1]["last"] == "8.99"  # 回源 Wind
    assert checks["archive_used"] == 1
    assert checks["archive_missing"] == 1
    assert gaps == []
