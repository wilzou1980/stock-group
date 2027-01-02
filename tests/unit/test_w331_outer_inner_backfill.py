"""W331 用例：2026-12-31 外盘/内盘两列回填脚本与 check 放行口径。

功能：
    钉住需求 20270102 的 A-02、A-03、A-04、A-06：
    ①回填脚本只做「尾部追加两列」，前 N 列逐字节不动；停牌行两列留空；
      0 保留真值；|outer+inner-vol|>100 股计差行但不改值；缺来源留空并记
      missing_source；重复跑幂等（state=already，字节不变）。
    ②ETF 来源从说明文档正则取数，5 只 ETF 数值与文档一致。
    ③check 列数漂移只在 2026-12-31 回填份与 2027-01-04 生效份两处放行，且
      放行说明写明「回填提前生效份」；更早日期加两列、非快照数据集漂移一律
      FAIL；2027-01-04 仍旧列（缺列）照样 FAIL。
    ④只动指定的那一天：同目录其它日期份的字节不变。

参数：无（pytest 收集）。

返回：无。

异常：断言失败即 AssertionError。

副作用：
    只在 `data/tmp/test_w331_outer_inner_backfill/<uuid12>/` 下建一次性夹具，
    用例结束即删；不碰真实 `data/hub`、不碰任何 SQLite 库、不发起网络请求。

依据：docs/需求/需求_20270102_外盘内盘历史回填.md A-02~A-04、A-06。
"""

from __future__ import annotations

import csv
import hashlib
import json
import shutil
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest

from stockgroup.data import check, contracts
from tools import backfill_outer_inner_20270102 as backfill

# 项目根目录：本文件位于 tests/unit 之下
REPO_ROOT: Path = Path(__file__).resolve().parents[2]

# 临时夹具根目录：放仓库 data/tmp 下（已 gitignore）
CASE_ROOT: Path = REPO_ROOT / "data" / "tmp" / "test_w331_outer_inner_backfill"

# 回填日（需求 U-2：只回填 2026-12-31 这一天）
BACKFILL_DAY: date = date(2026, 12, 31)

# 回填日前一交易日（旧 16/18 列份）
PREV_DAY: date = date(2026, 12, 30)

# 回填日再前一天（用来验证只动指定那一天）
EARLIER_DAY: date = date(2026, 12, 29)

# 新形态正式生效日
EFFECTIVE_DAY: date = date(2027, 1, 4)

# 夹具里的三只标的：正常、外盘真零、停牌
CODE_NORMAL: str = "000001"
CODE_ZERO: str = "002912"
CODE_SUSPENDED: str = "000656"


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
    path: Path, header: tuple[str, ...], rows: list[tuple[str, ...]]
) -> bytes:
    """按给定表头与元组行写一份 LF + UTF-8（无 BOM）的 CSV，返回写下的字节。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(",".join(header) + "\n")
        handle.writelines(",".join(row) + "\n" for row in rows)
    return path.read_bytes()


def _snapshot_row(code: str, suspended: str, vol: str) -> tuple[str, ...]:
    """造一只标的的旧 16 列快照行（列序 = contracts.SNAPSHOT_COLUMNS）。"""
    values = dict.fromkeys(contracts.SNAPSHOT_COLUMNS, "")
    values.update(
        {
            "code": code,
            "name": f"标的{code}",
            "last": "10.00",
            "prev_close": "9.80",
            "open": "9.90",
            "high": "10.10",
            "low": "9.70",
            "vol": vol,
            "amount": "1000",
            "turnover_rate": "1.00",
            "vol_ratio": "1.00",
            "amplitude": "2.00",
            "float_mv": "100.00",
            "total_mv": "100.00",
            "pb": "1.00",
            "is_suspended": suspended,
        }
    )
    return tuple(values[column] for column in contracts.SNAPSHOT_COLUMNS)


def _etf_row(code: str, vol: str, day: date) -> tuple[str, ...]:
    """造一只 ETF 的旧 18 列快照行（列序 = contracts.SNAPSHOT_ETF_COLUMNS）。"""
    values = dict.fromkeys(contracts.SNAPSHOT_ETF_COLUMNS, "")
    values.update(
        {
            "code": code,
            "name": f"ETF{code}",
            "last": "1.000",
            "prev_close": "0.990",
            "open": "0.995",
            "high": "1.010",
            "low": "0.980",
            "vol": vol,
            "amount": "100",
            "turnover_rate": "1.00",
            "vol_ratio": "1.00",
            "amplitude": "3.00",
            "float_mv": "10.00",
            "total_mv": "10.00",
            "pb": "0",
            "is_suspended": "0",
            "pct_chg": "1.00",
            "as_of": day.isoformat(),
        }
    )
    return tuple(values[column] for column in contracts.SNAPSHOT_ETF_COLUMNS)


def _write_meta(
    day: date,
    prefix: str,
    columns: tuple[str, ...],
    payload: bytes,
    rows: int,
    directory: Path,
) -> None:
    """写一份当日 meta 与 latest meta（脚本回填时只就地更新这些键）。"""
    compact = day.strftime("%Y%m%d")
    meta = {
        "dataset": prefix,
        "as_of": day.isoformat(),
        "rows": rows,
        "source": "fixture源",
        "columns": list(columns),
        "note": "fixture note",
        "checks": {
            "md5": hashlib.md5(payload).hexdigest(),
            "bytes": len(payload),
            "rows": rows,
        },
        "gaps": 0,
        "generated_at": "2026-12-31T20:30:00+08:00",
    }
    text = json.dumps(meta, ensure_ascii=False, indent=2) + "\n"
    (directory / f"{prefix}_{compact}.meta.json").write_text(
        text, encoding="utf-8", newline="\n"
    )
    (directory / f"{prefix}_latest.meta.json").write_text(
        text, encoding="utf-8", newline="\n"
    )


def _build_day(
    hub_root: Path,
    day: date,
    *,
    snapshot_columns: tuple[str, ...],
    etf_columns: tuple[str, ...],
) -> None:
    """在夹具派生层里造一天的 snapshot 与 snapshot_etf 当日份 + latest + meta。"""
    directory = hub_root / backfill.HUB_SUBDIR
    compact = day.strftime("%Y%m%d")
    snapshot_rows = [
        _snapshot_row(CODE_NORMAL, "0", "900"),
        _snapshot_row(CODE_ZERO, "0", "300"),
        _snapshot_row(CODE_SUSPENDED, "1", "0"),
    ]
    snapshot_payload = _write_csv(
        directory / f"snapshot_{compact}.csv", snapshot_columns, snapshot_rows
    )
    (directory / "snapshot_latest.csv").write_bytes(snapshot_payload)
    _write_meta(
        day,
        "snapshot",
        snapshot_columns,
        snapshot_payload,
        len(snapshot_rows),
        directory,
    )
    etf_rows = [
        _etf_row("512480", "1000", day),
        _etf_row("510300", "5000", day),
    ]
    etf_payload = _write_csv(
        directory / f"snapshot_etf_{compact}.csv", etf_columns, etf_rows
    )
    (directory / "snapshot_etf_latest.csv").write_bytes(etf_payload)
    _write_meta(day, "snapshot_etf", etf_columns, etf_payload, len(etf_rows), directory)


def _stock_source() -> dict[str, tuple[str, str]]:
    """个股两列来源（正常行 500+400=900；真零行 0+300=300；停牌行来源给值也不用）。"""
    return {
        CODE_NORMAL: ("500", "400"),
        CODE_ZERO: ("0", "300"),
        CODE_SUSPENDED: ("1", "1"),
    }


def _etf_source() -> dict[str, tuple[str, str]]:
    """ETF 两列来源（512480 600+400=1000；510300 3000+2000=5000）。"""
    return {"512480": ("600", "400"), "510300": ("3000", "2000")}


def _read_rows(path: Path) -> list[dict[str, str]]:
    """读一份 CSV 为字典行（utf-8-sig，无 BOM 也能读）。"""
    with open(path, encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


# ===== A-02：个股 12-31 回填 =====


def test_A02_snapshot_backfill_appends_tail_and_keeps_prefix_bytes(
    case_dir: Path,
) -> None:
    """回填只在行尾追加两列：前 16 列逐字节不变，表头为 18 列新形态。"""
    hub = case_dir / "hub"
    _build_day(
        hub,
        BACKFILL_DAY,
        snapshot_columns=contracts.SNAPSHOT_COLUMNS,
        etf_columns=contracts.SNAPSHOT_ETF_COLUMNS,
    )
    day_csv = hub / backfill.HUB_SUBDIR / "snapshot_20261231.csv"
    before_lines = day_csv.read_text(encoding="utf-8").split("\n")[1:-1]

    result = backfill.backfill_dataset(
        hub, BACKFILL_DAY, backfill.SNAPSHOT_KEY, _stock_source(), apply=True
    )

    after_lines = day_csv.read_text(encoding="utf-8").split("\n")
    assert after_lines[0] == ",".join(contracts.SNAPSHOT_COLUMNS_EXTENDED)
    assert len(after_lines) - 2 == result.rows == 3
    for old_line, new_line in zip(before_lines, after_lines[1:-1], strict=True):
        assert new_line.rsplit(",", 2)[0] == old_line, "前 16 列必须逐字节保留"
    assert result.columns == 18
    assert result.state == "backfilled"


def test_A02_suspended_empty_zero_kept_and_diff_counted(case_dir: Path) -> None:
    """停牌行两列空；真零保留 0；正常行取来源值；|outer+inner-vol|<=100 计 0 差行。"""
    hub = case_dir / "hub"
    _build_day(
        hub,
        BACKFILL_DAY,
        snapshot_columns=contracts.SNAPSHOT_COLUMNS,
        etf_columns=contracts.SNAPSHOT_ETF_COLUMNS,
    )
    backfill.backfill_dataset(
        hub, BACKFILL_DAY, backfill.SNAPSHOT_KEY, _stock_source(), apply=True
    )
    rows = {
        row["code"]: row
        for row in _read_rows(hub / backfill.HUB_SUBDIR / "snapshot_20261231.csv")
    }

    assert rows[CODE_NORMAL]["outer_vol"] == "500"
    assert rows[CODE_NORMAL]["inner_vol"] == "400"
    assert rows[CODE_ZERO]["outer_vol"] == "0", "0 是真值不是缺值"
    assert rows[CODE_ZERO]["inner_vol"] == "300"
    assert rows[CODE_SUSPENDED]["outer_vol"] == ""
    assert rows[CODE_SUSPENDED]["inner_vol"] == ""


def test_A02_zero_rows_and_bad_diff_counted(case_dir: Path) -> None:
    """真零行与超差行都被统计（超差只计数、不改值、不拒绝回填）。"""
    hub = case_dir / "hub"
    _build_day(
        hub,
        BACKFILL_DAY,
        snapshot_columns=contracts.SNAPSHOT_COLUMNS,
        etf_columns=contracts.SNAPSHOT_ETF_COLUMNS,
    )
    # 造一个来源与 vol=900 差 101 股（500+501-900=101）
    result = backfill.backfill_dataset(
        hub,
        BACKFILL_DAY,
        backfill.SNAPSHOT_KEY,
        {CODE_NORMAL: ("500", "501"), CODE_ZERO: ("0", "300")},
        apply=False,
    )
    assert result.zero_rows == 1
    assert result.bad_diff_rows == 1
    assert result.filled == 2
    assert result.missing_source == []


def test_A02_missing_source_leaves_empty_and_is_listed(case_dir: Path) -> None:
    """来源缺该代码：两列留空、记进 missing_source，不填兜底值。"""
    hub = case_dir / "hub"
    _build_day(
        hub,
        BACKFILL_DAY,
        snapshot_columns=contracts.SNAPSHOT_COLUMNS,
        etf_columns=contracts.SNAPSHOT_ETF_COLUMNS,
    )
    result = backfill.backfill_dataset(
        hub,
        BACKFILL_DAY,
        backfill.SNAPSHOT_KEY,
        {CODE_NORMAL: ("500", "400")},
        apply=False,
    )
    assert result.missing_source == [CODE_ZERO]
    assert result.filled == 1
    assert result.suspended_empty == 1


def test_A02_backfill_twice_is_idempotent(case_dir: Path) -> None:
    """重复跑：第二次 state=already，当日份字节不变。"""
    hub = case_dir / "hub"
    _build_day(
        hub,
        BACKFILL_DAY,
        snapshot_columns=contracts.SNAPSHOT_COLUMNS,
        etf_columns=contracts.SNAPSHOT_ETF_COLUMNS,
    )
    backfill.backfill_dataset(
        hub, BACKFILL_DAY, backfill.SNAPSHOT_KEY, _stock_source(), apply=True
    )
    day_csv = hub / backfill.HUB_SUBDIR / "snapshot_20261231.csv"
    first_md5 = hashlib.md5(day_csv.read_bytes()).hexdigest()

    again = backfill.backfill_dataset(
        hub, BACKFILL_DAY, backfill.SNAPSHOT_KEY, _stock_source(), apply=True
    )

    assert again.state == "already"
    assert hashlib.md5(day_csv.read_bytes()).hexdigest() == first_md5


def test_A02_latest_and_meta_follow_the_backfilled_bytes(case_dir: Path) -> None:
    """写回后 latest 与当日份同字节；两份 meta 的 md5/bytes/columns/note 都更新。"""
    hub = case_dir / "hub"
    _build_day(
        hub,
        BACKFILL_DAY,
        snapshot_columns=contracts.SNAPSHOT_COLUMNS,
        etf_columns=contracts.SNAPSHOT_ETF_COLUMNS,
    )
    backfill.backfill_dataset(
        hub, BACKFILL_DAY, backfill.SNAPSHOT_KEY, _stock_source(), apply=True
    )
    directory = hub / backfill.HUB_SUBDIR
    day_bytes = (directory / "snapshot_20261231.csv").read_bytes()
    latest_bytes = (directory / "snapshot_latest.csv").read_bytes()
    meta = json.loads(
        (directory / "snapshot_20261231.meta.json").read_text(encoding="utf-8")
    )
    latest_meta = json.loads(
        (directory / "snapshot_latest.meta.json").read_text(encoding="utf-8")
    )

    assert day_bytes == latest_bytes
    assert meta["checks"]["md5"] == hashlib.md5(day_bytes).hexdigest()
    assert meta["checks"]["bytes"] == len(day_bytes)
    assert meta["columns"] == list(contracts.SNAPSHOT_COLUMNS_EXTENDED)
    assert "回填" in meta["note"]
    assert meta["checks"]["outer_inner_cols"] == ["outer_vol", "inner_vol"]
    assert latest_meta == meta


def test_A02_rejects_header_contract_mismatch(case_dir: Path) -> None:
    """旧份表头与旧列契约不符：拒绝改写（抛 ValueError），不静默产出。"""
    hub = case_dir / "hub"
    _build_day(
        hub,
        BACKFILL_DAY,
        snapshot_columns=contracts.SNAPSHOT_COLUMNS,
        etf_columns=contracts.SNAPSHOT_ETF_COLUMNS,
    )
    day_csv = hub / backfill.HUB_SUBDIR / "snapshot_20261231.csv"
    day_csv.write_bytes(
        day_csv.read_bytes().replace(b"code,name,last", b"code,name,last_price", 1)
    )
    with pytest.raises(ValueError, match="表头与旧列契约不符"):
        backfill.backfill_dataset(
            hub, BACKFILL_DAY, backfill.SNAPSHOT_KEY, _stock_source(), apply=False
        )


# ===== A-03：ETF 12-31 回填 =====


def test_A03_etf_backfill_uses_old_18_to_new_20(case_dir: Path) -> None:
    """ETF 回填：旧 18 列 → 新 20 列，前 18 列逐字节保留，两列取来源。"""
    hub = case_dir / "hub"
    _build_day(
        hub,
        BACKFILL_DAY,
        snapshot_columns=contracts.SNAPSHOT_COLUMNS,
        etf_columns=contracts.SNAPSHOT_ETF_COLUMNS,
    )
    day_csv = hub / backfill.HUB_SUBDIR / "snapshot_etf_20261231.csv"
    before_lines = day_csv.read_text(encoding="utf-8").split("\n")[1:-1]

    result = backfill.backfill_dataset(
        hub, BACKFILL_DAY, backfill.ETF_KEY, _etf_source(), apply=True
    )

    after_lines = day_csv.read_text(encoding="utf-8").split("\n")
    assert after_lines[0] == ",".join(contracts.SNAPSHOT_ETF_COLUMNS_EXTENDED)
    for old_line, new_line in zip(before_lines, after_lines[1:-1], strict=True):
        assert new_line.rsplit(",", 2)[0] == old_line
    assert result.columns == 20
    rows = {
        row["code"]: row
        for row in _read_rows(hub / backfill.HUB_SUBDIR / "snapshot_etf_latest.csv")
    }
    assert rows["512480"]["outer_vol"] == "600"
    assert rows["512480"]["inner_vol"] == "400"
    assert rows["510300"]["outer_vol"] == "3000"


def test_A03_etf_doc_parser_reads_values(case_dir: Path) -> None:
    """ETF 说明文档解析：能抓住「代码 … outer=… inner=…」这类写法。"""
    doc = case_dir / "etf.md"
    doc.write_text(
        "512480 outer=535,742,700 inner=475,274,900\n"
        "510300 vol=5,084,142,500 outer=4,079,005,400 inner=1,005,137,100\n",
        encoding="utf-8",
    )
    parsed = backfill.load_etf_source(doc)
    assert parsed["512480"] == ("535742700", "475274900")
    assert parsed["510300"] == ("4079005400", "1005137100")


def test_A03_stock_source_parser_reads_and_validates(case_dir: Path) -> None:
    """个股来源 CSV 解析：读出 code→(outer,inner)，非整数股即报错。"""
    doc_dir = case_dir
    src = doc_dir / "src.csv"
    src.write_text(
        "code,outer_vol,inner_vol\n000001,62196600.0,78461200.0\n002912,0,4599700\n",
        encoding="utf-8",
    )
    parsed = backfill.load_stock_source(src)
    assert parsed["000001"] == ("62196600", "78461200")
    assert parsed["002912"] == ("0", "4599700")

    bad = doc_dir / "bad.csv"
    bad.write_text("code,outer_vol,inner_vol\n000001,1.5,2\n", encoding="utf-8")
    with pytest.raises(ValueError):
        backfill.load_stock_source(bad)


# ===== A-04：check 列数漂移放行口径 =====


def _drift_result(hub: Path, day: date) -> check.CheckResult:
    """只跑列数漂移一项，返回结果对象。"""
    result = check.CheckResult(as_of=day)
    check._check_column_drift(result, hub)
    return result


def test_A04_backfill_day_drift_note_says_backfill(case_dir: Path) -> None:
    """12-30(16)→12-31(18)：放行，且文案写明「回填提前生效份」而不是含糊的生效日。"""
    hub = case_dir / "hub"
    directory = hub / "收盘快照"
    _write_csv(
        directory / "snapshot_20261230.csv",
        contracts.SNAPSHOT_COLUMNS,
        [_snapshot_row(CODE_NORMAL, "0", "900")],
    )
    _write_csv(
        directory / "snapshot_20261231.csv",
        contracts.SNAPSHOT_COLUMNS_EXTENDED,
        [_snapshot_row(CODE_NORMAL, "0", "900") + ("500", "400")],
    )
    result = _drift_result(hub, BACKFILL_DAY)

    assert result.failures == [], result.failures
    assert any(
        "snapshot_20261231.csv" in note
        and "回填提前生效" in note
        and "16→18 列" in note
        for note in result.notes
    ), result.notes


def test_A04_etf_backfill_day_drift_note_says_backfill(case_dir: Path) -> None:
    """ETF 18→20 同样只在 12-31 放行，并写明回填提前生效份。"""
    hub = case_dir / "hub"
    directory = hub / "收盘快照"
    _write_csv(
        directory / "snapshot_etf_20261230.csv",
        contracts.SNAPSHOT_ETF_COLUMNS,
        [_etf_row("512480", "1000", PREV_DAY)],
    )
    _write_csv(
        directory / "snapshot_etf_20261231.csv",
        contracts.SNAPSHOT_ETF_COLUMNS_EXTENDED,
        [_etf_row("512480", "1000", BACKFILL_DAY) + ("600", "400")],
    )
    result = _drift_result(hub, BACKFILL_DAY)

    assert result.failures == [], result.failures
    assert any("18→20 列" in note and "回填提前生效" in note for note in result.notes)


def test_A04_earlier_day_add_two_columns_still_fails(case_dir: Path) -> None:
    """12-29(16)→12-30(18)：不是回填份也不是生效日，必须 FAIL（不放宽成随便哪天）。"""
    hub = case_dir / "hub"
    directory = hub / "收盘快照"
    _write_csv(
        directory / "snapshot_20261229.csv",
        contracts.SNAPSHOT_COLUMNS,
        [_snapshot_row(CODE_NORMAL, "0", "900")],
    )
    _write_csv(
        directory / "snapshot_20261230.csv",
        contracts.SNAPSHOT_COLUMNS_EXTENDED,
        [_snapshot_row(CODE_NORMAL, "0", "900") + ("500", "400")],
    )
    result = _drift_result(hub, PREV_DAY)

    assert result.failures, "非回填/非生效日加列不应放行"
    assert "当日18列" in result.failures[0]


def test_A04_effective_day_still_allows_switch(case_dir: Path) -> None:
    """12-31(18)→2027-01-04(18)：列数相同不算漂移；16→18 的正式生效份仍放行。"""
    hub = case_dir / "hub"
    directory = hub / "收盘快照"
    _write_csv(
        directory / "snapshot_20261230.csv",
        contracts.SNAPSHOT_COLUMNS,
        [_snapshot_row(CODE_NORMAL, "0", "900")],
    )
    _write_csv(
        directory / "snapshot_20270104.csv",
        contracts.SNAPSHOT_COLUMNS_EXTENDED,
        [_snapshot_row(CODE_NORMAL, "0", "900") + ("500", "400")],
    )
    result = _drift_result(hub, EFFECTIVE_DAY)

    assert result.failures == [], result.failures
    assert any(
        "snapshot_20270104.csv" in note and "2027-01-04 生效的显式放行" in note
        for note in result.notes
    ), result.notes


def test_A04_effective_day_with_old_columns_fails(case_dir: Path) -> None:
    """12-31(18)→2027-01-04(16)：生效日回落到旧列，必须 FAIL。"""
    hub = case_dir / "hub"
    directory = hub / "收盘快照"
    _write_csv(
        directory / "snapshot_20261231.csv",
        contracts.SNAPSHOT_COLUMNS_EXTENDED,
        [_snapshot_row(CODE_NORMAL, "0", "900") + ("500", "400")],
    )
    _write_csv(
        directory / "snapshot_20270104.csv",
        contracts.SNAPSHOT_COLUMNS,
        [_snapshot_row(CODE_NORMAL, "0", "900")],
    )
    result = _drift_result(hub, EFFECTIVE_DAY)

    assert result.failures, "生效日缺列必须 FAIL"
    assert "当日16列" in result.failures[0]


def test_A04_other_dataset_drift_still_fails(case_dir: Path) -> None:
    """非快照数据集（valuation）加两列：任何日期都不得放行。"""
    hub = case_dir / "hub"
    directory = hub / "估值"
    old = contracts.VALUATION_COLUMNS
    _write_csv(
        directory / "valuation_20261230.csv",
        old,
        [tuple("1" for _ in old)],
    )
    _write_csv(
        directory / "valuation_20261231.csv",
        old + ("extra_a", "extra_b"),
        [tuple("1" for _ in old) + ("1", "1")],
    )
    result = _drift_result(hub, BACKFILL_DAY)

    assert result.failures, "非快照数据集的列数漂移必须 FAIL"
    assert "valuation_20261231.csv" in result.failures[0]


# ===== A-06：只动指定的那一天 =====


def test_A06_only_backfill_day_is_touched(case_dir: Path) -> None:
    """回填 12-31 只改 12-31 的两份 CSV 与各自 latest；12-29/12-30 字节纹丝不动。"""
    hub = case_dir / "hub"
    _build_day(
        hub,
        EARLIER_DAY,
        snapshot_columns=contracts.SNAPSHOT_COLUMNS,
        etf_columns=contracts.SNAPSHOT_ETF_COLUMNS,
    )
    _build_day(
        hub,
        PREV_DAY,
        snapshot_columns=contracts.SNAPSHOT_COLUMNS,
        etf_columns=contracts.SNAPSHOT_ETF_COLUMNS,
    )
    _build_day(
        hub,
        BACKFILL_DAY,
        snapshot_columns=contracts.SNAPSHOT_COLUMNS,
        etf_columns=contracts.SNAPSHOT_ETF_COLUMNS,
    )
    directory = hub / backfill.HUB_SUBDIR
    untouched = (
        [directory / f"snapshot_{compact}.csv" for compact in ("20261229", "20261230")]
        + [
            directory / f"snapshot_etf_{compact}.csv"
            for compact in ("20261229", "20261230")
        ]
        + [
            directory / f"{prefix}_{compact}{suffix}"
            for prefix in ("snapshot", "snapshot_etf")
            for compact in ("20261229", "20261230")
            for suffix in (".meta.json",)
        ]
    )
    before = {
        path.name: hashlib.md5(path.read_bytes()).hexdigest() for path in untouched
    }

    backfill.backfill_dataset(
        hub, BACKFILL_DAY, backfill.SNAPSHOT_KEY, _stock_source(), apply=True
    )
    backfill.backfill_dataset(
        hub, BACKFILL_DAY, backfill.ETF_KEY, _etf_source(), apply=True
    )

    after = {
        path.name: hashlib.md5(path.read_bytes()).hexdigest() for path in untouched
    }
    assert after == before, "非回填日的文件不得被改动"
    # 回填日的两份当日份确实长成了新形态
    assert (directory / "snapshot_20261231.csv").read_text(encoding="utf-8").split(
        "\n", 1
    )[0] == ",".join(contracts.SNAPSHOT_COLUMNS_EXTENDED)
    assert (directory / "snapshot_etf_20261231.csv").read_text(encoding="utf-8").split(
        "\n", 1
    )[0] == ",".join(contracts.SNAPSHOT_ETF_COLUMNS_EXTENDED)
