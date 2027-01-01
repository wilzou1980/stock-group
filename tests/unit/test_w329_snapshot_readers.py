"""W329 用例：收盘快照两形态的读取侧（需求 20270101 A-04）。

功能：
    钉住 A-04：旧 16 列份与新 18 列份都能被三处读取侧接受（`valuation_a` 的
    估值快照、`moneyflow_a` 的停牌标记、`port_impl` 的 `snapshot()`）；
    19 列、列序错、未知列仍抛 `ContractError`；`port_impl` 读新份时返回值带
    `outer_vol`/`inner_vol` 原值，读旧份时没有这两键。

参数：无（pytest 收集）。

返回：无。

异常：断言失败即 AssertionError。

副作用：
    只在 `data/tmp/test_w329_snapshot_readers/<uuid12>/` 下建一次性夹具
    （含一份最小 SQLite `bar` 表），用例结束即删；不碰真实 `data/hub` 与库；
    不发起网络请求。

依据：docs/需求/需求_20270101_收盘快照外盘内盘两列.md A-04。
"""

from __future__ import annotations

import csv
import importlib
import shutil
import sqlite3
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest

from stockgroup.data import contracts, csvio
from stockgroup.data.port_impl import HubDataPort
from stockgroup.errors import ContractError

# moneyflow_a 经 importlib 取：`sources` 包可能重导出同名函数（避免遮蔽）
moneyflow_a = importlib.import_module("stockgroup.data.hubbuild.sources.moneyflow_a")
valuation_a = importlib.import_module("stockgroup.data.hubbuild.sources.valuation_a")

# 项目根目录
REPO_ROOT: Path = Path(__file__).resolve().parents[2]

# 临时夹具根目录
CASE_ROOT: Path = REPO_ROOT / "data" / "tmp" / "test_w329_snapshot_readers"

# 旧形态日期（16 列）
OLD_DAY: date = date(2026, 12, 31)

# 新形态日期（18 列）
NEW_DAY: date = date(2027, 1, 4)

# 夹具股票代码
CODE: str = "000001"

# 夹具股票名称
NAME: str = "替身股"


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
    rows: list[list[str]],
) -> None:
    """按 LF + UTF-8（无 BOM）写一份夹具 CSV。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(list(header))
        for row in rows:
            writer.writerow(list(row))


def _row_for(columns: tuple[str, ...], **overrides: str) -> list[str]:
    """按列集生成一行夹具快照（未覆盖列给健康默认值，未知两列给原值）。"""
    values = {
        "code": CODE,
        "name": NAME,
        "last": "10.00",
        "prev_close": "9.80",
        "open": "9.90",
        "high": "10.20",
        "low": "9.70",
        "vol": "100000",
        "amount": "1000.50",
        "turnover_rate": "1.25",
        "vol_ratio": "1.10",
        "amplitude": "2.00",
        "float_mv": "100.00",
        "total_mv": "200.00",
        "pb": "0.90",
        "is_suspended": "0",
        "outer_vol": "60000",
        "inner_vol": "40000",
        "pct_chg": "2.04",
        "as_of": "2027-01-04",
    }
    values.update(overrides)
    # 未知列（如故意塞进来验契约的列）给个占位值，不因夹具取值报错
    return [values.get(column, "") for column in columns]


def _write_snapshot_hub(hub: Path, day: date, header: tuple[str, ...]) -> Path:
    """在 `<hub>/收盘快照/` 写一份指定表头的快照当日份，返回路径。"""
    path = hub / "收盘快照" / f"snapshot_{day.strftime('%Y%m%d')}.csv"
    _write_csv(path, header, [_row_for(header)])
    return path


def _make_db(db_path: Path) -> None:
    """造一个只有 `bar` 表的最小 SQLite 库（`HubDataPort` 构造校验用）。"""
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE bar (kind TEXT, code TEXT, trade_date TEXT)")
        conn.commit()
    finally:
        conn.close()


# ===== A-04：三处读取侧接受两形态 =====


def test_A04_valuation_reads_old_16_columns(case_dir: Path) -> None:
    """valuation_a 读旧 16 列份：返回 built 来源、行里没有 outer_vol/inner_vol。"""
    hub = case_dir / "hub"
    _write_snapshot_hub(hub, OLD_DAY, contracts.SNAPSHOT_COLUMNS)
    snapshot_map, source = valuation_a._load_snapshot_map(
        case_dir / "collect", OLD_DAY, hub
    )
    assert source == "built"
    assert snapshot_map[CODE]["last"] == "10.00"
    assert "outer_vol" not in snapshot_map[CODE]
    assert "inner_vol" not in snapshot_map[CODE]


def test_A04_valuation_reads_new_18_columns(case_dir: Path) -> None:
    """valuation_a 读新 18 列份：两增长列原值可读。"""
    hub = case_dir / "hub"
    _write_snapshot_hub(hub, NEW_DAY, contracts.SNAPSHOT_COLUMNS_EXTENDED)
    snapshot_map, source = valuation_a._load_snapshot_map(
        case_dir / "collect", NEW_DAY, hub
    )
    assert source == "built"
    assert snapshot_map[CODE]["outer_vol"] == "60000"
    assert snapshot_map[CODE]["inner_vol"] == "40000"


def test_A04_moneyflow_reads_both_shapes(case_dir: Path) -> None:
    """moneyflow_a 读停牌标记：旧 16 列与新 18 列都能得到 {code: is_suspended}。"""
    hub = case_dir / "hub"
    _write_snapshot_hub(hub, OLD_DAY, contracts.SNAPSHOT_COLUMNS)
    _write_snapshot_hub(hub, NEW_DAY, contracts.SNAPSHOT_COLUMNS_EXTENDED)
    assert moneyflow_a._load_suspension(hub, OLD_DAY) == {CODE: "0"}
    assert moneyflow_a._load_suspension(hub, NEW_DAY) == {CODE: "0"}


def test_A04_port_snapshot_reads_both_shapes(case_dir: Path) -> None:
    """port_impl.snapshot()：旧份无两键、新份带原值，两形态都带五个 *_cents。"""
    hub = case_dir / "hub"
    db_path = case_dir / "hub.db"
    _make_db(db_path)
    _write_snapshot_hub(hub, OLD_DAY, contracts.SNAPSHOT_COLUMNS)
    _write_snapshot_hub(hub, NEW_DAY, contracts.SNAPSHOT_COLUMNS_EXTENDED)

    port = HubDataPort(db_path=db_path, hub_dir=hub)
    try:
        old_payload = port.snapshot(CODE, OLD_DAY.isoformat())
        assert old_payload is not None
        assert old_payload["last"] == "10.00"
        assert old_payload["last_cents"] == 1000
        assert old_payload["prev_close_cents"] == 980
        assert "outer_vol" not in old_payload
        assert "inner_vol" not in old_payload

        new_payload = port.snapshot(CODE, NEW_DAY.isoformat())
        assert new_payload is not None
        assert new_payload["outer_vol"] == "60000"
        assert new_payload["inner_vol"] == "40000"
        assert new_payload["last_cents"] == 1000
        # 两形态分别缓存，不互相污染
        assert port.snapshot("999999", NEW_DAY.isoformat()) is None
    finally:
        port.close()


# ===== A-04：非法形态仍 ContractError =====


def test_A04_nineteen_columns_rejected(case_dir: Path) -> None:
    """19 列（旧 16 + 两新 + 多一列）不在两形态内：三处读取都拒绝。"""
    hub = case_dir / "hub"
    db_path = case_dir / "hub.db"
    _make_db(db_path)
    bad_header = contracts.SNAPSHOT_COLUMNS_EXTENDED + ("extra_col",)
    path = _write_snapshot_hub(hub, NEW_DAY, bad_header)

    with pytest.raises(ContractError):
        csvio.read_csv_any(path, contracts.SNAPSHOT_COLUMN_VARIANTS)
    with pytest.raises(ContractError):
        valuation_a._load_snapshot_map(case_dir / "collect", NEW_DAY, hub)

    port = HubDataPort(db_path=db_path, hub_dir=hub)
    try:
        with pytest.raises(ContractError):
            port.snapshot(CODE, NEW_DAY.isoformat())
    finally:
        port.close()


def test_A04_wrong_order_rejected(case_dir: Path) -> None:
    """列数对但列序错（两新列在前）：ContractError，不做子集/宽松匹配。"""
    hub = case_dir / "hub"
    db_path = case_dir / "hub.db"
    _make_db(db_path)
    swapped = contracts.SNAPSHOT_OUTER_INNER_COLUMNS + contracts.SNAPSHOT_COLUMNS
    path = _write_snapshot_hub(hub, NEW_DAY, swapped)

    with pytest.raises(ContractError):
        csvio.read_csv_any(path, contracts.SNAPSHOT_COLUMN_VARIANTS)
    with pytest.raises(ContractError):
        valuation_a._load_snapshot_map(case_dir / "collect", NEW_DAY, hub)

    port = HubDataPort(db_path=db_path, hub_dir=hub)
    try:
        with pytest.raises(ContractError):
            port.snapshot(CODE, NEW_DAY.isoformat())
    finally:
        port.close()


def test_A04_unknown_column_rejected(case_dir: Path) -> None:
    """未知列（18 列里混入未登记列）：ContractError，消息含列契约不符。"""
    hub = case_dir / "hub"
    db_path = case_dir / "hub.db"
    _make_db(db_path)
    weird = contracts.SNAPSHOT_COLUMNS + ("mystery_col", "outer_vol")
    path = _write_snapshot_hub(hub, NEW_DAY, weird)

    with pytest.raises(ContractError, match="列契约不符"):
        csvio.read_csv_any(path, contracts.SNAPSHOT_COLUMN_VARIANTS)
    with pytest.raises(ContractError):
        valuation_a._load_snapshot_map(case_dir / "collect", NEW_DAY, hub)

    port = HubDataPort(db_path=db_path, hub_dir=hub)
    try:
        with pytest.raises(ContractError):
            port.snapshot(CODE, NEW_DAY.isoformat())
    finally:
        port.close()


def test_A04_moneyflow_swallows_bad_contract_as_missing(case_dir: Path) -> None:
    """moneyflow_a 既有设计：列契约不符不抛错，当缺快照返回 {}（不阻断资金流）。"""
    hub = case_dir / "hub"
    bad_header = contracts.SNAPSHOT_COLUMNS_EXTENDED + ("extra_col",)
    _write_snapshot_hub(hub, NEW_DAY, bad_header)
    assert moneyflow_a._load_suspension(hub, NEW_DAY) == {}
