"""W329 用例：check 的外盘/内盘校验（A-05）与 ingest-hub 两新列入库（A-06）。

功能：
    钉住需求 20270101 的 A-05、A-06：
    ①`check.run_check` 在 2027-01-04 当日检查 snapshot/snapshot_etf 两增长列：
      两份齐 → PASS；缺列 → FAIL；非停牌 |outer+inner-vol|>100 股 → FAIL；
      停牌但两列非空 → FAIL；2026-12-31 旧份（16/18 列）不 FAIL。
    ②列数漂移在 2027-01-04 这一次 16→18 / 18→20 显式放行，其它日期不放行。
    ③`ingest-hub` 灌库：旧 16 列份两新列入 NULL，新 18 列份入原值；表结构带
      可空的 `outer_vol`/`inner_vol INTEGER` 列；真实 `init` 后 `schema_version`
      含 019。

参数：无（pytest 收集）。

返回：无。

异常：断言失败即 AssertionError。

副作用：
    只在 `data/tmp/test_w329_snapshot_check_and_ingest/<uuid12>/` 下建一次性
    夹具与 SQLite 库，用例结束即删；不碰真实 `data/hub`、`data/stockgroup.db`
    与 `data/stockgroup_hub.db`；不发起网络请求。

依据：docs/需求/需求_20270101_收盘快照外盘内盘两列.md A-05、A-06。
"""

from __future__ import annotations

import csv
import json
import shutil
import sqlite3
import uuid
from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path

import pytest

from stockgroup.cli import main as cli_main
from stockgroup.data import check, contracts, db, ingest_hub

# 项目根目录：本文件位于 tests/unit 之下
REPO_ROOT: Path = Path(__file__).resolve().parents[2]

# 临时夹具根目录：放仓库 data/tmp 下（已 gitignore）
CASE_ROOT: Path = REPO_ROOT / "data" / "tmp" / "test_w329_snapshot_check_and_ingest"

# 新形态生效日（在 check 中触发外盘/内盘校验）
NEW_DAY: date = date(2027, 1, 4)

# 生效日前的旧日期（16/18 列旧份）
OLD_DAY: date = date(2026, 12, 31)

# 夹具里的两只标的（与 tests/unit/test_check.py 同款）
CODES: tuple[str, ...] = ("000001", "600519")

# 夹具里的收盘价
LAST_PRICE: str = "10.00"


@pytest.fixture()
def case_dir() -> Iterator[Path]:
    """一次用例独占的临时目录，结束即删；不触碰真实数据目录。"""
    directory = CASE_ROOT / uuid.uuid4().hex[:12]
    directory.mkdir(parents=True, exist_ok=True)
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _now_text() -> str:
    """给出当前本机时间（带时区偏移），满足 meta 的 generated_at 校验。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _write_csv(
    path: Path, header: tuple[str, ...], rows: list[dict[str, str]]
) -> bytes:
    """按给定表头写一份 LF + UTF-8（无 BOM）的 CSV，返回写下的字节。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(header), lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path.read_bytes()


def _snapshot_rows(
    header: tuple[str, ...], day: date, **extra: str
) -> list[dict[str, str]]:
    """造两只标的的快照行；新形态时给出足以通过外盘/内盘校验的默认值。"""
    rows: list[dict[str, str]] = []
    for code in CODES:
        row = dict.fromkeys(header, "")
        row["code"] = code
        row["name"] = f"标的{code}"
        row["last"] = LAST_PRICE
        # ingest-hub 对 snapshot 要求 prev_close/is_suspended 必填（旧 16 列份也要填）
        row["prev_close"] = "9.80"
        row["is_suspended"] = "0"
        if "outer_vol" in header:
            row["outer_vol"] = "120"
            row["inner_vol"] = "80"
            row["vol"] = "200"
            row["is_suspended"] = "0"
        if "pct_chg" in header:
            row["pct_chg"] = "1.00"
            row["as_of"] = day.isoformat()
        # 只覆盖本表头里存在的列（旧 16 列份没有 outer_vol/inner_vol 两列，不能塞进去）
        for key, value in extra.items():
            if key in header:
                row[key] = value
        rows.append(row)
    return rows


def _dataset_rows(prefix: str) -> tuple[tuple[str, ...], list[dict[str, str]]]:
    """按契约列集造一份当日截面数据集的两行夹具（健康默认值）。"""
    header = contracts.CSV_COLUMNS[prefix]
    rows: list[dict[str, str]] = []
    for code in CODES:
        row = dict.fromkeys(header, "")
        row["code"] = code
        row["name"] = f"标的{code}"
        if prefix == "snapshot":
            row["last"] = LAST_PRICE
        if prefix == "price_index":
            row["last_close"] = LAST_PRICE
        if prefix == "moneyflow":
            row["main_net"] = "1000"
            row["main_net_5d"] = "2000"
            row["main_net_20d"] = "3000"
            row["main_net_20d_pct"] = "1.5"
            row["days_20d"] = "20"
            row["main_net_60d"] = "4000"
            row["main_net_60d_pct"] = "2.5"
            row["days_60d"] = "60"
            row["main_net_status"] = "real"
            row["main_net_5d_status"] = "real"
        if prefix == "indicators":
            row["close"] = "1.00"
        rows.append(row)
    return header, rows


def _build_hub(
    root: Path,
    day: date,
    *,
    snapshot_header: tuple[str, ...] | None = None,
    snapshot_rows: list[dict[str, str]] | None = None,
    with_etf: bool = True,
) -> Path:
    """造一个按目标日的「十项全绿」派生层夹具（含 snapshot_etf 当日份）。

    功能：在 tests/unit/test_check.py 的 `_build_hub` 基础上做了两件事：
        ①把日期参数化（原夹具固定 2026-12-04，测不到 2027-01-04 起的校验）；
        ②snapshot/snapshot_etf 的表头与行可外部覆盖（测缺列、停牌非空等故障）。
    """
    compact = day.strftime("%Y%m%d")
    iso = day.isoformat()
    manifest: dict[str, str] = {}
    for _label, subdir, prefix in check.REQUIRED_TABLE_SPECS:
        if prefix == "snapshot" and snapshot_header is not None:
            header = snapshot_header
            rows = snapshot_rows if snapshot_rows is not None else []
        else:
            header, rows = _dataset_rows(prefix)
        directory = root / subdir
        day_path = directory / f"{prefix}_{compact}.csv"
        payload = _write_csv(day_path, header, rows)
        (directory / f"{prefix}_latest.csv").write_bytes(payload)
        meta = {
            "as_of": iso,
            "generated_at": _now_text(),
            "rows": len(rows),
            "source": "fixture",
            "gaps": {"total_in_file": 0, "file": f"gaps_{compact}.json"},
        }
        (directory / f"{prefix}_{compact}.meta.json").write_text(
            json.dumps(meta, ensure_ascii=False), encoding="utf-8"
        )
        (directory / f"{prefix}_latest.meta.json").write_text(
            json.dumps(meta, ensure_ascii=False), encoding="utf-8"
        )
        manifest[prefix] = "noBOM"
    # snapshot_etf 不在 REQUIRED_TABLE_SPECS 里，但外盘/内盘校验要查它
    if with_etf:
        etf_header = contracts.snapshot_etf_columns_for(day)
        etf_rows = _snapshot_rows(etf_header, day)
        directory = root / "收盘快照"
        etf_path = directory / f"snapshot_etf_{compact}.csv"
        etf_payload = _write_csv(etf_path, etf_header, etf_rows)
        (directory / "snapshot_etf_latest.csv").write_bytes(etf_payload)
        etf_meta = {
            "as_of": iso,
            "generated_at": _now_text(),
            "rows": len(etf_rows),
            "source": "fixture",
            "gaps": {"total_in_file": 0, "file": f"gaps_{compact}.json"},
        }
        (directory / f"snapshot_etf_{compact}.meta.json").write_text(
            json.dumps(etf_meta, ensure_ascii=False), encoding="utf-8"
        )
        (directory / "snapshot_etf_latest.meta.json").write_text(
            json.dumps(etf_meta, ensure_ascii=False), encoding="utf-8"
        )
        manifest["snapshot_etf"] = "noBOM"
    (root / "bom_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    (root / f"gaps_{compact}.json").write_text(
        json.dumps({"count": 0, "gaps": []}, ensure_ascii=False), encoding="utf-8"
    )
    return root


def _failures_text(result: check.CheckResult) -> str:
    """把全部 FAIL 消息拼成一段（含路径与时间，只做关键词断言）。"""
    return "\n".join(result.failures)


# ===== A-05：2027-01-04 当日的外盘/内盘校验 =====


def test_A05_both_files_present_passes(case_dir: Path) -> None:
    """20270104 两份齐、数值自洽：不 FAIL，且列数漂移被放行（记 note）。"""
    hub = _build_hub(
        case_dir / "hub",
        NEW_DAY,
        snapshot_header=contracts.snapshot_columns_for(NEW_DAY),
        snapshot_rows=_snapshot_rows(contracts.snapshot_columns_for(NEW_DAY), NEW_DAY),
    )
    result = check.run_check(NEW_DAY, hub)

    text = _failures_text(result)
    assert result.is_ok is True, f"20270104 健康夹具不应 FAIL：{text}"
    assert any("外盘/内盘一致 2 份" in item for item in result.passed), result.passed


def test_A05_missing_columns_fails(case_dir: Path) -> None:
    """20270104 当日份缺 outer_vol/inner_vol（仍旧 16 列）→ FAIL 且点出缺列。"""
    hub = _build_hub(
        case_dir / "hub",
        NEW_DAY,
        snapshot_header=contracts.SNAPSHOT_COLUMNS,
        snapshot_rows=_snapshot_rows(contracts.SNAPSHOT_COLUMNS, NEW_DAY),
    )
    result = check.run_check(NEW_DAY, hub)

    text = _failures_text(result)
    assert "snapshot_" in text and "当日份缺列" in text
    assert "outer_vol" in text and "inner_vol" in text
    assert result.is_ok is False


def test_A05_outer_inner_off_by_101_fails(case_dir: Path) -> None:
    """非停牌行 |outer+inner-vol|=101 股 > 容差 100 → FAIL。"""
    header = contracts.snapshot_columns_for(NEW_DAY)
    rows = _snapshot_rows(header, NEW_DAY, outer_vol="200", inner_vol="1", vol="100")
    hub = _build_hub(
        case_dir / "hub", NEW_DAY, snapshot_header=header, snapshot_rows=rows
    )
    result = check.run_check(NEW_DAY, hub)

    text = _failures_text(result)
    assert "外盘/内盘校验不过" in text
    assert "外盘+内盘 与 vol 差 101 股" in text
    assert result.is_ok is False


def test_A05_outer_inner_off_by_100_passes(case_dir: Path) -> None:
    """恰好差 100 股是容差边界（> 才判错），不得误伤。"""
    header = contracts.snapshot_columns_for(NEW_DAY)
    rows = _snapshot_rows(header, NEW_DAY, outer_vol="200", inner_vol="0", vol="100")
    hub = _build_hub(
        case_dir / "hub", NEW_DAY, snapshot_header=header, snapshot_rows=rows
    )
    result = check.run_check(NEW_DAY, hub)
    assert "外盘/内盘校验不过" not in _failures_text(result)


def test_A05_suspended_non_empty_fails(case_dir: Path) -> None:
    """停牌行（is_suspended=1）两列非空 → FAIL。"""
    header = contracts.snapshot_columns_for(NEW_DAY)
    rows = _snapshot_rows(header, NEW_DAY, is_suspended="1")
    hub = _build_hub(
        case_dir / "hub", NEW_DAY, snapshot_header=header, snapshot_rows=rows
    )
    result = check.run_check(NEW_DAY, hub)

    text = _failures_text(result)
    assert "停牌但外盘/内盘非空" in text
    assert result.is_ok is False


def test_A05_old_day_not_checked(case_dir: Path) -> None:
    """20261231 旧份（16/18 列）不做外盘/内盘校验，不 FAIL。"""
    hub = _build_hub(
        case_dir / "hub",
        OLD_DAY,
        snapshot_header=contracts.SNAPSHOT_COLUMNS,
        snapshot_rows=_snapshot_rows(contracts.SNAPSHOT_COLUMNS, OLD_DAY),
    )
    result = check.run_check(OLD_DAY, hub)

    assert result.is_ok is True, _failures_text(result)
    assert not any("外盘/内盘" in item for item in result.failures)
    assert not any("2027-01-04 起" in item for item in result.passed)


def test_A05_column_drift_switch_allowed_only_across_20270104(case_dir: Path) -> None:
    """列数漂移只在 20270104 这一次放行：旧→新 放行，之后再加列仍 FAIL。"""
    hub = case_dir / "hub"
    compact_old = OLD_DAY.strftime("%Y%m%d")
    compact_new = NEW_DAY.strftime("%Y%m%d")
    # 旧份 16 列 + 新份 18 列
    _write_csv(
        hub / "收盘快照" / f"snapshot_{compact_old}.csv",
        contracts.SNAPSHOT_COLUMNS,
        _snapshot_rows(contracts.SNAPSHOT_COLUMNS, OLD_DAY),
    )
    _write_csv(
        hub / "收盘快照" / f"snapshot_{compact_new}.csv",
        contracts.SNAPSHOT_COLUMNS_EXTENDED,
        _snapshot_rows(contracts.SNAPSHOT_COLUMNS_EXTENDED, NEW_DAY),
    )
    result = check.CheckResult(as_of=NEW_DAY)
    check._check_column_drift(result, hub)
    assert result.failures == [], result.failures
    assert any("16→18 列" in note for note in result.notes), result.notes

    # 生效日之后再添一列（18→19）不属于放行范围，必须 FAIL
    later = date(2027, 1, 5)
    _write_csv(
        hub / "收盘快照" / f"snapshot_{later.strftime('%Y%m%d')}.csv",
        contracts.SNAPSHOT_COLUMNS_EXTENDED + ("extra_col",),
        _snapshot_rows(contracts.SNAPSHOT_COLUMNS_EXTENDED, later),
    )
    later_result = check.CheckResult(as_of=later)
    check._check_column_drift(later_result, hub)
    assert later_result.failures, "20270105 追加列不应放行"
    assert "不一致" in later_result.failures[0]


# ===== A-06：ingest-hub 两新列入库 =====


def _make_src_hub(root: Path, day: date, *, old_columns: bool) -> Path:
    """造一份最小 hub_root：universe + snapshot(+snapshot_etf) 当日份与 meta。"""
    compact = day.strftime("%Y%m%d")
    iso = day.isoformat()
    snapshot_header = (
        contracts.SNAPSHOT_COLUMNS
        if old_columns
        else contracts.snapshot_columns_for(day)
    )
    snapshot_rows = _snapshot_rows(
        snapshot_header, day, outer_vol="120", inner_vol="80"
    )
    _write_csv(
        root / "标的池" / f"universe_{compact}.csv",
        contracts.UNIVERSE_DAILY_COLUMNS,
        [
            {
                "code": code,
                "name": f"标的{code}",
                "market": "SZ",
                "board": "主板",
                "st": "0",
                "delist_phase": "0",
            }
            for code in CODES
        ],
    )
    _write_csv(
        root / "收盘快照" / f"snapshot_{compact}.csv",
        snapshot_header,
        snapshot_rows,
    )
    (root / "收盘快照" / f"snapshot_{compact}.meta.json").write_text(
        json.dumps({"as_of": iso}, ensure_ascii=False), encoding="utf-8"
    )
    return root


def _init_db(db_path: Path) -> None:
    """用 cli 的 init 子命令在临时库上跑全部迁移。"""
    code = cli_main(["init", "--db", str(db_path)])
    assert code == 0


def test_A06_init_adds_nullable_columns_and_schema_version(case_dir: Path) -> None:
    """init 后两表带可空 outer_vol/inner_vol INTEGER，schema_version 含 019。"""
    db_path = case_dir / "hub.db"
    _init_db(db_path)
    conn = sqlite3.connect(db_path)
    try:
        for table in ("snapshot", "snapshot_etf"):
            info = conn.execute(f"PRAGMA table_info({table})").fetchall()
            columns = {row[1]: row for row in info}
            for column in contracts.SNAPSHOT_OUTER_INNER_COLUMNS:
                assert column in columns, f"{table} 缺 {column}"
                # PRAGMA table_info 列序：cid, name, type, notnull, dflt_value, pk
                assert columns[column][2].upper() == "INTEGER"
                assert columns[column][3] == 0, f"{table}.{column} 必须可空"
        versions = [
            row[0]
            for row in conn.execute("SELECT version FROM schema_version").fetchall()
        ]
        assert 19 in versions, f"schema_version 应含 19，实得 {sorted(versions)}"
    finally:
        conn.close()


def test_A06_ingest_old_and_new_rows(case_dir: Path) -> None:
    """旧 16 列份两新列入 NULL，新 18 列份入原值（含 snapshot_etf 同理）。"""
    db_path = case_dir / "hub.db"
    _init_db(db_path)
    hub_root = _make_src_hub(case_dir / "hub", OLD_DAY, old_columns=True)
    conn = db.connect(db_path)
    try:
        ingest_hub.ingest_range(conn, OLD_DAY, OLD_DAY, hub_root=hub_root)
        rows = [
            tuple(row)
            for row in conn.execute(
                "SELECT code, outer_vol, inner_vol FROM snapshot ORDER BY code"
            ).fetchall()
        ]
        assert rows == [(code, None, None) for code in CODES], rows
    finally:
        conn.close()

    # 新日期：换一份新 18 列份，补贴 snapshot_etf 20 列份
    hub_new = _make_src_hub(case_dir / "hub_new", NEW_DAY, old_columns=False)
    compact = NEW_DAY.strftime("%Y%m%d")
    etf_header = contracts.snapshot_etf_columns_for(NEW_DAY)
    etf_rows = _snapshot_rows(etf_header, NEW_DAY)
    _write_csv(
        hub_new / "收盘快照" / f"snapshot_etf_{compact}.csv", etf_header, etf_rows
    )
    (hub_new / "收盘快照" / f"snapshot_etf_{compact}.meta.json").write_text(
        json.dumps({"as_of": NEW_DAY.isoformat()}, ensure_ascii=False), encoding="utf-8"
    )
    conn = db.connect(db_path)
    try:
        ingest_hub.ingest_range(conn, NEW_DAY, NEW_DAY, hub_root=hub_new)
        # 新日期是另起一批（as_of 不同），按 as_of 只看新份
        rows = [
            tuple(row)
            for row in conn.execute(
                "SELECT code, outer_vol, inner_vol FROM snapshot "
                "WHERE as_of = ? ORDER BY code",
                (NEW_DAY.isoformat(),),
            ).fetchall()
        ]
        assert rows == [(code, 120, 80) for code in CODES], rows
        etf_rows_db = [
            tuple(row)
            for row in conn.execute(
                "SELECT code, outer_vol, inner_vol FROM snapshot_etf ORDER BY code"
            ).fetchall()
        ]
        assert etf_rows_db == [(code, 120, 80) for code in CODES], etf_rows_db
        table_info = conn.execute("PRAGMA table_info(snapshot)").fetchall()
        assert "outer_vol" in {row[1] for row in table_info}
    finally:
        conn.close()
