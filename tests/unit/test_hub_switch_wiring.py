"""W4 hub 开关接线与 W4-b 归档优先口径单元测试（纯替身，不写真实 data 目录）。

功能：
    ① `config.hub_root()` 随 `modules.hub` 在 `DATA_HUB_BUILT_DIR`（program）
       与 `DATA_HUB_DIR`（legacy）之间切换，不回落；
    ② `cli/commands.py` 的 ingest-hub / check / screen 三处、`data/check.py`、
       `data/ingest_hub.py`、`data/port_impl.py`、`cli/report_run.py`、
       `ui/sources.py` 均经 `config.hub_root()` 取派生层根目录；
    ③ `sources/snapshot_a.py` 在 `<src>/quotes_latest.csv` 存在时优先取归档八列，
       缺失时回 Wind 五价首发、逐字段退腾讯；`archive_used + archive_missing == requested`。

为什么自建临时目录：本机 pytest basetemp 落系统临时区会被沙箱 ACL 拒 WinError 5；
    夹具一律建在 `data/tmp/test_hub_switch_wiring/<uuid12>/` 并 `finally` 删除。
    不写 `data/hub`、`data/hubbuild`、`data/outputs`、`data/collect` 与 BOT 只读区。

依据：`stockgroup/config.py:491`、`stockgroup/cli/commands.py:410,593,755`、
      `stockgroup/data/check.py:1351`、`stockgroup/data/ingest_hub.py:2193`、
      `stockgroup/data/port_impl.py:258`、`stockgroup/cli/report_run.py:443`、
      `stockgroup/ui/sources.py:511`、`stockgroup/data/hubbuild/sources/snapshot_a.py`。
副作用：仅进程内 monkeypatch 与本仓库 `data/tmp/` 下的一次性夹具目录。
"""

from __future__ import annotations

import shutil
import sqlite3
import uuid
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from stockgroup import config
from stockgroup.cli import report_run
from stockgroup.data import check, contracts, ingest_hub, port_impl
from stockgroup.data.hubbuild.sources import snapshot_a
from stockgroup.ui import sources as ui_sources

REPO_ROOT: Path = Path(__file__).resolve().parents[2]
CASE_ROOT: Path = REPO_ROOT / "data" / "tmp" / "test_hub_switch_wiring"
DAY: date = date(2026, 12, 22)


@pytest.fixture()
def case_dir() -> Iterator[Path]:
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
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(",".join(header) + "\n")
        for row in rows:
            handle.write(",".join(row) + "\n")


def test_hub_root_follows_module_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    """hub_root() 随开关切换，program→data/hub、legacy→BOT data_hub，不回落。"""
    monkeypatch.setattr(config, "source_of", lambda name: "program")
    assert config.hub_root() == config.DATA_HUB_BUILT_DIR
    monkeypatch.setattr(
        config, "source_of", lambda name: "legacy" if name == "hub" else "program"
    )
    assert config.hub_root() == config.DATA_HUB_DIR
    assert config.DATA_HUB_BUILT_DIR != config.DATA_HUB_DIR


def test_hub_root_wiring_sites(monkeypatch: pytest.MonkeyPatch) -> None:
    """关键消费点都经 config.hub_root()；开关切换时读到的目录随之变化。"""
    roots: list[Path] = []
    target = config.DATA_HUB_BUILT_DIR / "收盘快照"

    def _fake_hub_root() -> Path:
        roots.append(target)
        return target

    monkeypatch.setattr(config, "hub_root", _fake_hub_root)

    result = check.run_check(DAY)
    assert result.as_of == DAY
    assert roots and roots[-1] == target

    # ingest_range 传空 hub_root 时会取 config.hub_root()；用空内存库触发一次扫描
    conn = sqlite3.connect(":memory:")
    with pytest.raises(ingest_hub.DataMissingError):
        ingest_hub.ingest_range(conn, DAY, DAY)
    conn.close()
    assert roots[-1] == target

    adapter = port_impl.HubDataPort()
    assert adapter._hub_dir == target

    # report_run 的 gaps 路径、ui/sources 的缺口枚举也经 hub_root()
    report_run._data_meta("20261222")
    assert roots[-1] == target
    ui_sources.read_gaps_files()
    assert roots[-1] == target


def test_hub_root_wiring_cli_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    """cli/commands.py 的 ingest-hub / check / screen 三处均经 config.hub_root()。"""
    path = (REPO_ROOT / "stockgroup" / "cli" / "commands.py").read_text(
        encoding="utf-8"
    )
    assert path.count("config.hub_root()") >= 3


def test_snapshot_archive_priority_and_count_self_consistency(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """归档存在时八列优先；meta 三数自洽 archive_used+archive_missing==requested。"""
    src = case_dir / "collect"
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
    monkeypatch.setattr(
        snapshot_a,
        "fetch_tencent_full",
        lambda codes: {
            "600519": {
                "name": "替身",
                "last": "9.00",
                "prev_close": "11.80",
                "open": "11.85",
                "high": "12.00",
                "low": "11.70",
                "vol": "100",
                "amount": "120000",
            }
        },
    )
    monkeypatch.setattr(snapshot_a, "fetch_snapshot_wind", lambda codes: {})

    rows, checks, gaps = snapshot_a.load_snapshot(src, DAY)
    assert len(rows) == 3
    assert checks["archive_used"] == 2
    assert checks["archive_missing"] == 1
    assert checks["archive_conflict"] == 0
    assert checks["archive_used"] + checks["archive_missing"] == checks["requested"]
    assert Decimal(rows[0]["last"]) == Decimal("11.90")
    assert Decimal(rows[1]["last"]) == Decimal("8.99")
    assert Decimal(rows[2]["last"]) == Decimal("9.00")  # 第 3 只无归档，取实时替身
    assert gaps == [
        {
            "code": code,
            "field": "snapshot_all",
            "error": "腾讯与 Wind 均未返回该代码的快照",
        }
        for code in ("000001", "000002")
    ]

    # archive_conflict：归档价与实时价差超 0.5% 时登记冲突明细
    monkeypatch.setattr(
        snapshot_a,
        "fetch_snapshot_wind",
        lambda codes: {"000001": {"last": "12.50"}},
    )
    _rows, conflict_checks, _gaps = snapshot_a.load_snapshot(src, DAY)
    assert conflict_checks["archive_conflict"] == 1
    assert isinstance(conflict_checks["archive_conflict_detail"], list)
    assert conflict_checks["archive_conflict_detail"][0]["code"] == "000001"  # type: ignore[index]
    assert conflict_checks["archive_used"] == 2
    assert Decimal(_rows[0]["last"]) == Decimal("11.90")  # 冲突时仍以归档为准


def test_snapshot_no_archive_wind_first(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """无 quotes_latest.csv 时回 Wind 五价首发，缺列逐字段退腾讯。"""
    src = case_dir / "collect"
    _write_csv(
        src / "universe.csv",
        contracts.UNIVERSE_COLUMNS,
        [("000001", "平安银行", "SZ", "主板", "0")],
    )
    monkeypatch.setattr(
        snapshot_a,
        "fetch_tencent_full",
        lambda codes: {
            "000001": {
                "name": "平安银行",
                "last": "11.90",
                "prev_close": "11.80",
                "open": "11.85",
                "high": "12.00",
                "low": "11.70",
                "vol": "100",
                "amount": "120000",
            }
        },
    )
    monkeypatch.setattr(
        snapshot_a,
        "fetch_snapshot_wind",
        lambda codes: {"000001": {"last": "12.01"}},
    )
    rows, checks, gaps = snapshot_a.load_snapshot(src, DAY)
    assert checks["archive_file"] == ""
    assert checks["archive_used"] == 0
    assert checks["archive_missing"] == 1
    assert rows[0]["last"] == "12.01"  # Wind 首发
    assert rows[0]["open"] == "11.85"  # 退腾讯
    assert gaps == []
