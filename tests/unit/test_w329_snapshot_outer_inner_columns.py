"""W329 补丁用例：收盘快照加外盘/内盘两列（需求 20270101）的列契约、按日裁决与取数口径。

功能：
    钉住需求单 A-01~A-03：①`contracts` 列常量与 `CSV_COLUMNS` 两键指向新形态；
    ②`build-hub` 按目标日裁决写盘列集（2027-01-04 起 18/20 列，之前 16/18 列），
    meta 的 note/source/checks 也按日分派；③腾讯 f7/f8 取数口径：手×100 转股、
    0 是真值、取不到写空串并记 gap、停牌行两列为空。

参数：无（pytest 收集）。

返回：无。

异常：断言失败即 AssertionError。

副作用：
    只在 `data/tmp/test_w329_snapshot_outer_inner_columns/<uuid12>/` 下建一次性夹具，
    用例结束即删；不碰真实 `data/hub`、`data/collect` 与库；不发起网络请求。

依据：docs/需求/需求_20270101_收盘快照外盘内盘两列.md A-01~A-03。
"""

from __future__ import annotations

import csv
import importlib
import json
import shutil
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from types import ModuleType

import pytest

from stockgroup.data import contracts
from stockgroup.data.hubbuild.sources import etf_a, snapshot_a

# 取 build 模块本体：包的 build 属性被同名导出函数遮蔽，直接 import 拿到的是函数
build_mod: ModuleType = importlib.import_module("stockgroup.data.hubbuild.build")

# 项目根目录：本文件位于 tests/unit 之下
REPO_ROOT: Path = Path(__file__).resolve().parents[2]

# 临时夹具根目录：放仓库 data/tmp 下（已 gitignore）
CASE_ROOT: Path = REPO_ROOT / "data" / "tmp" / "test_w329_snapshot_outer_inner_columns"

# 新形态生效日（2027-01-04）之前的一个交易日
OLD_DAY: date = date(2026, 12, 31)

# 新形态生效日当天
NEW_DAY: date = date(2027, 1, 4)

# 腾讯响应替身：f7=0（0 为真值）的代码
CODE_ZERO_F7: str = "000001"

# 腾讯响应替身：f7 非数值的代码
CODE_BAD_F7: str = "000002"

# 腾讯响应替身：停牌的代码
CODE_SUSPENDED: str = "600519"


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
    """按 LF + UTF-8 写一份夹具 CSV（不带 BOM）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(list(header))
        for row in rows:
            writer.writerow(list(row))


def _quote_fields(**overrides: str) -> dict[str, str]:
    """给出一只股票的腾讯字段字典（默认健康值，可覆盖任一项）。"""
    fields = {
        "name": "替身股",
        "last": "10.00",
        "prev_close": "9.80",
        "open": "9.90",
        "high": "10.20",
        "low": "9.70",
        "vol": "1000",
        "outer_vol": "600",
        "inner_vol": "400",
        "amount": "1000",
        "turnover_rate": "1.00",
        "vol_ratio": "1.10",
        "amplitude": "2.00",
        "float_mv": "100",
        "total_mv": "200",
        "pb": "0.90",
    }
    fields.update(overrides)
    return fields


def _tx_text(entries: list[tuple[str, dict[str, str]]]) -> str:
    """把若干 (带前缀代码, 字段) 拼成腾讯行情原始响应文本（一行一只）。"""
    lines: list[str] = []
    for prefixed, fields in entries:
        slots = [""] * 55
        for key, index in snapshot_a._TX_INDEX.items():
            slots[index] = fields.get(key, "")
        slots[snapshot_a._TX_INDEX["code"]] = prefixed[-6:]
        lines.append(f'v_{prefixed}="' + "~".join(slots) + '";')
    return "\n".join(lines)


def _parsed(text: str) -> dict[str, dict[str, str]]:
    """用被测解析器把腾讯响应文本解析成 `{code: 字段}`（A-03 走真实解析路径）。"""
    quotes: dict[str, dict[str, str]] = {}
    snapshot_a._parse_tx_lines(text, quotes)
    return quotes


def _write_src(src: Path, codes: tuple[str, ...], day: date) -> None:
    """写最小的 `--src`：universe.csv（5 列旧形态）与 meta.json（as_of 对齐目标日）。"""
    _write_csv(
        src / "universe.csv",
        contracts.UNIVERSE_COLUMNS,
        [(code, f"标的{code}", "SZ", "主板", "0") for code in codes],
    )
    (src / "meta.json").write_text(
        json.dumps({"as_of": day.isoformat()}, ensure_ascii=False), encoding="utf-8"
    )


def _stub_snapshot_sources(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    """把 snapshot_a 的腾讯/Wind 取数换成响应文本替身（不碰网络）。"""
    monkeypatch.setattr(snapshot_a, "fetch_tencent_full", lambda codes: _parsed(text))
    monkeypatch.setattr(snapshot_a, "fetch_snapshot_wind", lambda codes: {})


def _stub_etf_source(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    """把 etf_a 的腾讯请求换成响应文本替身（不碰网络）。"""
    monkeypatch.setattr(etf_a, "http_get", lambda url, encoding="gb18030": text)


# ===== A-01：列契约 =====


def test_A01_snapshot_new_columns_contract() -> None:
    """snapshot 新形态 18 列 = 旧 16 列 + 末尾 outer_vol、inner_vol（顺序固定）。"""
    assert len(contracts.SNAPSHOT_COLUMNS) == 16
    assert contracts.SNAPSHOT_OUTER_INNER_COLUMNS == ("outer_vol", "inner_vol")
    assert contracts.SNAPSHOT_COLUMNS_EXTENDED == contracts.SNAPSHOT_COLUMNS + (
        "outer_vol",
        "inner_vol",
    )
    assert len(contracts.SNAPSHOT_COLUMNS_EXTENDED) == 18
    assert (
        contracts.SNAPSHOT_COLUMNS_EXTENDED[-2:]
        == contracts.SNAPSHOT_OUTER_INNER_COLUMNS
    )
    assert contracts.CSV_COLUMNS["snapshot"] == contracts.SNAPSHOT_COLUMNS_EXTENDED
    assert contracts.SNAPSHOT_OUTER_INNER_EFFECTIVE_DATE == "2027-01-04"


def test_A01_snapshot_etf_new_columns_contract() -> None:
    """snapshot_etf 新形态 20 列 = 旧 18 列 + 同两列；CSV_COLUMNS 指新形态。"""
    assert len(contracts.SNAPSHOT_ETF_COLUMNS) == 18
    assert contracts.SNAPSHOT_ETF_COLUMNS_EXTENDED == (
        contracts.SNAPSHOT_ETF_COLUMNS + ("outer_vol", "inner_vol")
    )
    assert len(contracts.SNAPSHOT_ETF_COLUMNS_EXTENDED) == 20
    assert (
        contracts.CSV_COLUMNS["snapshot_etf"] == contracts.SNAPSHOT_ETF_COLUMNS_EXTENDED
    )
    assert contracts.SNAPSHOT_COLUMN_VARIANTS == (
        contracts.SNAPSHOT_COLUMNS,
        contracts.SNAPSHOT_COLUMNS_EXTENDED,
    )
    assert contracts.SNAPSHOT_ETF_COLUMN_VARIANTS == (
        contracts.SNAPSHOT_ETF_COLUMNS,
        contracts.SNAPSHOT_ETF_COLUMNS_EXTENDED,
    )


def test_A01_effective_switch_by_day() -> None:
    """按目标日裁决：01-04 前为旧形态，当日与之后为新形态。"""
    assert contracts.outer_inner_effective(OLD_DAY) is False
    assert contracts.outer_inner_effective(NEW_DAY) is True
    assert contracts.snapshot_columns_for(OLD_DAY) == contracts.SNAPSHOT_COLUMNS
    assert (
        contracts.snapshot_columns_for(NEW_DAY) == contracts.SNAPSHOT_COLUMNS_EXTENDED
    )
    assert contracts.snapshot_etf_columns_for(OLD_DAY) == contracts.SNAPSHOT_ETF_COLUMNS
    assert (
        contracts.snapshot_etf_columns_for(NEW_DAY)
        == contracts.SNAPSHOT_ETF_COLUMNS_EXTENDED
    )


# ===== A-02：按日裁决写盘 =====


def test_A02_build_columns_note_source_by_day() -> None:
    """`build` 内部按日分派：表头列、note、source 三类都随目标日变化。"""
    assert build_mod._columns_for_day("snapshot", OLD_DAY) == contracts.SNAPSHOT_COLUMNS
    assert (
        build_mod._columns_for_day("snapshot", NEW_DAY)
        == contracts.SNAPSHOT_COLUMNS_EXTENDED
    )
    assert (
        build_mod._columns_for_day("snapshot_etf", OLD_DAY)
        == contracts.SNAPSHOT_ETF_COLUMNS
    )
    assert (
        build_mod._columns_for_day("snapshot_etf", NEW_DAY)
        == contracts.SNAPSHOT_ETF_COLUMNS_EXTENDED
    )
    assert build_mod._note_for_day("snapshot", OLD_DAY) == snapshot_a.SNAPSHOT_NOTE
    assert (
        build_mod._note_for_day("snapshot", NEW_DAY)
        == snapshot_a.SNAPSHOT_NOTE_EXTENDED
    )
    assert build_mod._note_for_day("snapshot_etf", OLD_DAY) == etf_a.SNAPSHOT_ETF_NOTE
    assert (
        build_mod._note_for_day("snapshot_etf", NEW_DAY)
        == etf_a.SNAPSHOT_ETF_NOTE_EXTENDED
    )
    assert build_mod._source_for_day("snapshot", OLD_DAY) == snapshot_a.SNAPSHOT_SOURCE
    assert (
        build_mod._source_for_day("snapshot", NEW_DAY)
        == snapshot_a.SNAPSHOT_SOURCE_EXTENDED
    )
    assert (
        build_mod._source_for_day("snapshot_etf", OLD_DAY) == etf_a.SNAPSHOT_ETF_SOURCE
    )
    assert (
        build_mod._source_for_day("snapshot_etf", NEW_DAY)
        == etf_a.SNAPSHOT_ETF_SOURCE_EXTENDED
    )
    # 其余数据集不随日期变化
    assert (
        build_mod._columns_for_day("universe", NEW_DAY)
        == build_mod.DATASET_SPECS["universe"].columns
    )
    assert (
        build_mod._note_for_day("universe", NEW_DAY)
        == build_mod.DATASET_SPECS["universe"].note
    )


def test_A02_build_new_day_writes_18_and_20_columns(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """新日期 build 落盘：snapshot 18 列、snapshot_etf 20 列，meta 用扩展 note/source。"""
    src = case_dir / "collect"
    out = case_dir / "hub"
    _write_src(src, (CODE_ZERO_F7,), NEW_DAY)
    stock_text = _tx_text([("sh" + CODE_ZERO_F7, _quote_fields(name="替身股"))])
    etf_text = _tx_text(
        [("sh" + code, _quote_fields(name=f"ETF{code}")) for code in etf_a.ETF_CODES]
    )
    _stub_snapshot_sources(monkeypatch, stock_text)
    _stub_etf_source(monkeypatch, etf_text)

    build_mod.build(NEW_DAY, out_root=out, src_root=src, only="snapshot,snapshot_etf")

    compact = NEW_DAY.strftime("%Y%m%d")
    snapshot_path = out / "收盘快照" / f"snapshot_{compact}.csv"
    snapshot_lines = snapshot_path.read_text(encoding="utf-8").splitlines()
    assert snapshot_lines[0] == ",".join(contracts.SNAPSHOT_COLUMNS_EXTENDED)
    assert len(snapshot_lines[0].split(",")) == 18
    etf_path = out / "收盘快照" / f"snapshot_etf_{compact}.csv"
    etf_lines = etf_path.read_text(encoding="utf-8").splitlines()
    assert etf_lines[0] == ",".join(contracts.SNAPSHOT_ETF_COLUMNS_EXTENDED)
    assert len(etf_lines[0].split(",")) == 20

    meta = json.loads(
        (out / "收盘快照" / f"snapshot_{compact}.meta.json").read_text(encoding="utf-8")
    )
    assert meta["note"] == snapshot_a.SNAPSHOT_NOTE_EXTENDED
    assert meta["source"] == snapshot_a.SNAPSHOT_SOURCE_EXTENDED
    assert meta["checks"]["outer_inner_cols"] == ["outer_vol", "inner_vol"]
    assert meta["checks"]["outer_inner_source"] == snapshot_a.OUTER_INNER_SOURCE
    assert meta["checks"]["outer_inner_empty"] == 0
    assert meta["checks"]["tencent_keep_cols"] == list(
        snapshot_a.TENCENT_KEEP_COLS_EXTENDED
    )
    etf_meta = json.loads(
        (out / "收盘快照" / f"snapshot_etf_{compact}.meta.json").read_text(
            encoding="utf-8"
        )
    )
    assert etf_meta["note"] == etf_a.SNAPSHOT_ETF_NOTE_EXTENDED
    assert etf_meta["source"] == etf_a.SNAPSHOT_ETF_SOURCE_EXTENDED
    assert etf_meta["checks"]["cols"] == 20


def test_A02_build_old_day_keeps_16_and_18_columns(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """老日期 build 落盘：snapshot 16 列、snapshot_etf 18 列，meta 仍用原 note/source。"""
    src = case_dir / "collect"
    out = case_dir / "hub"
    _write_src(src, (CODE_ZERO_F7,), OLD_DAY)
    stock_text = _tx_text([("sh" + CODE_ZERO_F7, _quote_fields(name="替身股"))])
    etf_text = _tx_text(
        [
            (
                "sz" + code if code[0] != "5" else "sh" + code,
                _quote_fields(name=f"ETF{code}"),
            )
            for code in etf_a.ETF_CODES
        ]
    )
    _stub_snapshot_sources(monkeypatch, stock_text)
    _stub_etf_source(monkeypatch, etf_text)

    build_mod.build(OLD_DAY, out_root=out, src_root=src, only="snapshot,snapshot_etf")

    compact = OLD_DAY.strftime("%Y%m%d")
    snapshot_lines = (
        (out / "收盘快照" / f"snapshot_{compact}.csv")
        .read_text(encoding="utf-8")
        .splitlines()
    )
    assert snapshot_lines[0] == ",".join(contracts.SNAPSHOT_COLUMNS)
    assert len(snapshot_lines[0].split(",")) == 16
    assert "outer_vol" not in snapshot_lines[0]
    etf_lines = (
        (out / "收盘快照" / f"snapshot_etf_{compact}.csv")
        .read_text(encoding="utf-8")
        .splitlines()
    )
    assert etf_lines[0] == ",".join(contracts.SNAPSHOT_ETF_COLUMNS)
    assert len(etf_lines[0].split(",")) == 18

    meta = json.loads(
        (out / "收盘快照" / f"snapshot_{compact}.meta.json").read_text(encoding="utf-8")
    )
    assert meta["note"] == snapshot_a.SNAPSHOT_NOTE
    assert meta["source"] == snapshot_a.SNAPSHOT_SOURCE
    assert "outer_inner_cols" not in meta["checks"]
    assert "outer_inner_source" not in meta["checks"]
    assert "outer_inner_empty" not in meta["checks"]
    assert meta["checks"]["tencent_keep_cols"] == list(snapshot_a.TENCENT_KEEP_COLS)
    etf_meta = json.loads(
        (out / "收盘快照" / f"snapshot_etf_{compact}.meta.json").read_text(
            encoding="utf-8"
        )
    )
    assert etf_meta["note"] == etf_a.SNAPSHOT_ETF_NOTE
    assert etf_meta["source"] == etf_a.SNAPSHOT_ETF_SOURCE
    assert etf_meta["checks"]["cols"] == 18


# ===== A-03：腾讯 f7/f8 取数口径 =====


def test_A03_f7_zero_and_bad_and_suspended(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """腾讯原始响应替身：f7=0 保留为 0；f7 非数值留空并记 gap；停牌行两列为空。"""
    src = case_dir / "collect"
    _write_csv(
        src / "universe.csv",
        contracts.UNIVERSE_COLUMNS,
        [
            (CODE_ZERO_F7, "标的1", "SZ", "主板", "0"),
            (CODE_BAD_F7, "标的2", "SZ", "主板", "0"),
            (CODE_SUSPENDED, "标的3", "SH", "主板", "0"),
        ],
    )
    text = _tx_text(
        [
            (
                "sz" + CODE_ZERO_F7,
                _quote_fields(outer_vol="0", inner_vol="500", vol="500"),
            ),
            (
                "sz" + CODE_BAD_F7,
                _quote_fields(outer_vol="--", inner_vol="500", vol="500"),
            ),
            (
                "sh" + CODE_SUSPENDED,
                _quote_fields(last="0", vol="0", outer_vol="10", inner_vol="20"),
            ),
        ]
    )
    _stub_snapshot_sources(monkeypatch, text)

    rows, checks, gaps = snapshot_a.load_snapshot(src, NEW_DAY)
    by_code = {row["code"]: row for row in rows}

    # f7=0 是真值：保留 "0"；f7/f8/vol 都手×100 转股
    zero_row = by_code[CODE_ZERO_F7]
    assert zero_row["outer_vol"] == "0"
    assert zero_row["inner_vol"] == "50000"
    assert zero_row["vol"] == "50000"
    assert zero_row["is_suspended"] == "0"

    # f7 非数值：outer_vol 留空、inner_vol 照填，并逐列记 gap（不判失败）
    bad_row = by_code[CODE_BAD_F7]
    assert bad_row["outer_vol"] == ""
    assert bad_row["inner_vol"] == "50000"
    assert bad_row["is_suspended"] == "0"
    assert {"code": CODE_BAD_F7, "field": "outer_vol"}.items() <= next(
        item for item in gaps if item["code"] == CODE_BAD_F7
    ).items()

    # 停牌行：两列必须为空串，即使腾讯返回了值
    suspended_row = by_code[CODE_SUSPENDED]
    assert suspended_row["is_suspended"] == "1"
    assert suspended_row["outer_vol"] == ""
    assert suspended_row["inner_vol"] == ""

    # checks 新增三键
    assert checks["outer_inner_cols"] == ["outer_vol", "inner_vol"]
    assert checks["outer_inner_source"] == snapshot_a.OUTER_INNER_SOURCE
    assert checks["outer_inner_empty"] == 2
    # 列名齐全且 is_suspended 没被卷进取数循环
    assert set(rows[0]) == set(contracts.SNAPSHOT_COLUMNS_EXTENDED)


def test_A03_old_day_has_no_outer_inner(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """老日期 load_snapshot 不出两列，checks 也不写三键（历史口径不变）。"""
    src = case_dir / "collect"
    _write_csv(
        src / "universe.csv",
        contracts.UNIVERSE_COLUMNS,
        [(CODE_ZERO_F7, "标的1", "SZ", "主板", "0")],
    )
    text = _tx_text([("sz" + CODE_ZERO_F7, _quote_fields())])
    _stub_snapshot_sources(monkeypatch, text)

    rows, checks, _gaps = snapshot_a.load_snapshot(src, OLD_DAY)
    assert set(rows[0]) == set(contracts.SNAPSHOT_COLUMNS)
    assert "outer_vol" not in rows[0]
    assert "inner_vol" not in rows[0]
    assert "outer_inner_cols" not in checks
    assert "outer_inner_source" not in checks
    assert "outer_inner_empty" not in checks
    assert checks["tencent_keep_cols"] == list(snapshot_a.TENCENT_KEEP_COLS)


def test_A03_etf_outer_inner_scaled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ETF 侧：新日期 20 列、f7/f8×100、停牌行两列为空；老日期 18 列且无两键。"""

    def etf_fields(code: str, **overrides: str) -> dict[str, str]:
        base = _quote_fields(name=f"ETF{code}")
        base.update(overrides)
        return base

    entries = []
    for code in etf_a.ETF_CODES:
        prefix = "sh" if code[0] in "65" else "sz"
        entries.append((prefix + code, etf_fields(code)))
    # 一只 ETF 停牌（vol=0），一只 f7=0
    entries[0] = (
        entries[0][0],
        etf_fields(etf_a.ETF_CODES[0], vol="0", outer_vol="66", inner_vol="77"),
    )
    entries[1] = (
        entries[1][0],
        etf_fields(etf_a.ETF_CODES[1], outer_vol="0", inner_vol="300", vol="300"),
    )
    text = _tx_text(entries)
    _stub_etf_source(monkeypatch, text)

    rows, checks, _gaps = etf_a.load_snapshot_etf(NEW_DAY)
    assert checks["cols"] == 20
    by_code = {row["code"]: row for row in rows}
    assert set(rows[0]) == set(contracts.SNAPSHOT_ETF_COLUMNS_EXTENDED)
    assert by_code[etf_a.ETF_CODES[0]]["is_suspended"] == "1"
    assert by_code[etf_a.ETF_CODES[0]]["outer_vol"] == ""
    assert by_code[etf_a.ETF_CODES[0]]["inner_vol"] == ""
    assert by_code[etf_a.ETF_CODES[1]]["outer_vol"] == "0"
    assert by_code[etf_a.ETF_CODES[1]]["inner_vol"] == "30000"
    assert by_code[etf_a.ETF_CODES[1]]["vol"] == "30000"

    old_rows, old_checks, _old_gaps = etf_a.load_snapshot_etf(OLD_DAY)
    assert old_checks["cols"] == 18
    assert set(old_rows[0]) == set(contracts.SNAPSHOT_ETF_COLUMNS)
    assert "outer_vol" not in old_rows[0]
    assert "outer_inner_cols" not in old_checks
