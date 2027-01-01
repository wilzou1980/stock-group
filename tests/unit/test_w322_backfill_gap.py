"""#W322 缺口回补工具与 pct_local 离线分支的单测（纯本地替身，不联网、不写真实数据目录）。

功能：
    钉住 2027-01-01 缺口回补的三件行为：
    ① `pct_local_a._load_history` 的离线优先分支——库里已有该日 PE 行时既不调
       `pe_history.fetch_day` 也不调 `pe_history.upsert_day`（零 HTTPS、零写库），
       当日缺行的那只仍按「当日批量缺该只行」点名；库里当日一行都没有时退回在线；
    ② `tools/backfill_gap_20270101.py` 的落盘规则——只写当日份 CSV + meta，
       不碰 latest、不动 bom_manifest；BOM 按 writer.DATASET_BOM；meta 补 md5/bytes/rows；
    ③ BOT 搬运与归档——CSV 转 LF 保 BOM、逐字节（去 CR 后）一致，meta 的 cols 是整数、
       BOT 原有口径标注原样保留；空壳 CSV 与 meta 一起移进归档目录、字节数不变。

为什么不用 pytest 的 `tmp_path`：本机 basetemp 落在系统临时区，被沙箱 ACL 拒绝
    （`PermissionError: [WinError 5]`），故同 `test_hubbuild_w2.py` 自建
    `data/tmp/test_w322/<uuid12>/` 并在用例结束后删除；不写真实
    `data/hub`、`data/outputs`、`data/collect`、`D:\\AI文档\\BOT`。

依据：`docs/需求/需求_20270101_缺口回补.md` A-01~A-07；
      `stockgroup/data/hubbuild/sources/pct_local_a.py`；
      `tools/backfill_gap_20270101.py`。
副作用：仅在本仓库 `data/tmp/` 下建、删一次性夹具目录；monkeypatch 只作用于进程内。
"""

from __future__ import annotations

import ast
import csv
import hashlib
import json
import shutil
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest

from stockgroup.data import contracts
from stockgroup.data.hubbuild import pe_history, writer
from stockgroup.data.hubbuild.sources import pct_local_a
from tools import backfill_gap_20270101 as backfill

REPO_ROOT: Path = Path(__file__).resolve().parents[2]
CASE_ROOT: Path = REPO_ROOT / "data" / "tmp" / "test_w322"
DAY: date = date(2026, 11, 2)
DAY_TEXT: str = "2026-11-02"


@pytest.fixture()
def case_dir() -> Iterator[Path]:
    """用例独占目录：`data/tmp/test_w322/<uuid12>`，结束后整目录删除。

    参数：无。
    返回：用例目录路径。
    异常：无。
    副作用：建目录、结束时删除。
    """
    path = CASE_ROOT / uuid.uuid4().hex[:12]
    path.mkdir(parents=True, exist_ok=True)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _write_csv(
    path: Path,
    header: tuple[str, ...] | list[str],
    rows: list[tuple[str, ...]],
    *,
    bom: bool = False,
    crlf: bool = False,
) -> None:
    """按指定 BOM 与行尾写一份夹具 CSV。

    参数：
        path: 目标文件路径。
        header: 表头列序。
        rows: 数据行。
        bom: 是否带 UTF-8 BOM。
        crlf: 是否用 CRLF 行尾。
    返回：无。
    异常：`OSError`: 写盘失败。
    副作用：写文件（父目录自动建）。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    lineterminator = "\r\n" if crlf else "\n"
    encoding = "utf-8-sig" if bom else "utf-8"
    with path.open("w", encoding=encoding, newline="") as handle:
        writer_ = csv.writer(handle, lineterminator=lineterminator)
        writer_.writerow(list(header))
        for row in rows:
            writer_.writerow(list(row))


def _write_pct_universe(src: Path, codes: list[str]) -> Path:
    """造 `pct_local` 的最小上游：universe.csv（5 列）+ quotes_latest.csv（9 列）。

    参数：
        src: `--src` 根。
        codes: 6 位代码列表。
    返回：`src`。
    异常：无。
    副作用：写两份 CSV（LF、无 BOM）。
    """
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


def _seed_pe_db(path: Path, rows: list[tuple[str, str, str]]) -> None:
    """按 `(code, trade_date, pe_ttm)` 造一个小 PE 库。

    参数：
        path: 库文件路径。
        rows: 三元组列表。
    返回：无。
    异常：`sqlite3.Error`: 建表或写入失败。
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


# ---------------------------------------------------------------------------
# ① pct_local history 路径的离线优先分支（需求单 A-03）
# ---------------------------------------------------------------------------


def test_offline_branch_skips_fetch_and_upsert_when_day_rows_present(
    monkeypatch: pytest.MonkeyPatch,
    case_dir: Path,
) -> None:
    """A-03：库内已有该日 PE 行时，`fetch_day` 与 `upsert_day` 一次都不许被调用。"""
    db_path = case_dir / "pe.db"
    _seed_pe_db(
        db_path,
        [
            ("000001", "2026-10-30", "10.0000"),
            ("000001", DAY_TEXT, "11.0000"),
            ("000002", "2026-10-30", "8.0000"),
            ("000002", DAY_TEXT, "9.0000"),
        ],
    )
    monkeypatch.setattr(pe_history, "PE_DB_PATH", db_path)
    calls: list[str] = []

    def _no_fetch(day: object) -> list[tuple[str, str]]:
        calls.append("fetch_day")
        raise AssertionError("离线分支不得再发 HTTPS 取当日批量")

    def _no_upsert(conn: object, day: object, rows: object) -> int:
        calls.append("upsert_day")
        raise AssertionError("离线分支不得再写 pe_history.db")

    monkeypatch.setattr(pe_history, "fetch_day", _no_fetch)
    monkeypatch.setattr(pe_history, "upsert_day", _no_upsert)
    src = _write_pct_universe(case_dir / "src", ["000001", "000002"])
    before = hashlib.sha256(db_path.read_bytes()).hexdigest()
    rows, checks, gaps = pct_local_a.load_pct_local(src, DAY)
    after = hashlib.sha256(db_path.read_bytes()).hexdigest()
    assert calls == [], calls
    assert before == after, "离线分支不得改库内容"
    assert checks["mode"] == "history", checks
    assert checks["offline"] is True, checks
    assert checks["requests"] == 0, checks
    assert checks["missing_db"] == 0 and checks["missing_day"] == 0, checks
    assert checks["batch_rows"] == 2 and checks["batch_codes"] == 2, checks
    assert len(rows) == 2 and all(row["pe_pct_5y"] != "" for row in rows), rows
    assert gaps == [], gaps
    by_code = {row["code"]: row for row in rows}
    # 离线结果与 rank_percent 现算的分位必须一字不差
    expected = pct_local_a.rank_percent(
        [("2026-10-30", "10.0000"), (DAY_TEXT, "11.0000")]
    )
    for column in ("pe_ttm", "pe_pct_5y", "pe_n", "pe_reliable", "as_of_date"):
        assert by_code["000001"][column] == expected[column], column


def test_offline_branch_still_names_code_missing_from_day_batch(
    monkeypatch: pytest.MonkeyPatch,
    case_dir: Path,
) -> None:
    """A-03：库里有该只老序列但当日无行时，点名「当日批量缺该只行」。"""
    db_path = case_dir / "pe.db"
    _seed_pe_db(
        db_path,
        [
            ("000001", "2026-10-30", "10.0000"),
            ("000001", DAY_TEXT, "11.0000"),
            # 000002 只有老序列，当日无行
            ("000002", "2026-10-30", "8.0000"),
            # 000003 库里完全没有
        ],
    )
    monkeypatch.setattr(pe_history, "PE_DB_PATH", db_path)
    monkeypatch.setattr(
        pe_history,
        "fetch_day",
        lambda day: (_ for _ in ()).throw(AssertionError("不应再发 HTTPS")),
    )
    src = _write_pct_universe(case_dir / "src", ["000001", "000002", "000003"])
    _rows, checks, gaps = pct_local_a.load_pct_local(src, DAY)
    assert checks["offline"] is True and checks["requests"] == 0, checks
    assert checks["missing_day"] == 1 and checks["missing_db"] == 1, checks
    assert checks["batch_rows"] == 1 and checks["batch_codes"] == 1, checks
    messages = {(gap["code"], gap["error"]) for gap in gaps}
    missing_text = f"当日批量缺该只行（{DAY_TEXT} 无 PE_TTM 行，停牌/退市？），该只按库内最后交易日计算"
    assert ("000002", missing_text) in messages, messages
    assert ("000003", "本地库无该只序列（回填缺失）") in messages, messages
    assert "ALL(3)" in {gap["code"] for gap in gaps}, gaps


def test_no_day_rows_falls_back_to_online_fetch(
    monkeypatch: pytest.MonkeyPatch,
    case_dir: Path,
) -> None:
    """库里当日一行都没有（未回填过的交易日）时，仍走在线批量取数。"""
    db_path = case_dir / "pe.db"
    _seed_pe_db(db_path, [("000001", "2026-10-30", "10.0000")])
    monkeypatch.setattr(pe_history, "PE_DB_PATH", db_path)
    fetched: list[str] = []

    def _fake_fetch(day: object) -> list[tuple[str, str]]:
        fetched.append(str(day))
        return [("000001", "11.0000")]

    monkeypatch.setattr(pe_history, "fetch_day", _fake_fetch)
    src = _write_pct_universe(case_dir / "src", ["000001"])
    _rows, checks, _gaps = pct_local_a.load_pct_local(src, DAY)
    assert fetched == [DAY_TEXT], fetched
    assert checks["offline"] is False, checks
    batch_rows = checks["batch_rows"]
    batch_codes = checks["batch_codes"]
    requests = checks["requests"]
    assert isinstance(batch_rows, int) and batch_rows == 1, checks
    assert isinstance(batch_codes, int) and batch_codes == 1, checks
    assert isinstance(requests, int) and requests >= 0, checks


# ---------------------------------------------------------------------------
# ② 回补工具落盘规则（需求单 A-01/A-02 与「只写当日份」边界）
# ---------------------------------------------------------------------------


def test_day_lists_match_requirement_numbers() -> None:
    """需求单 §一 的点名天数：lhb/block 各 11 天、pct_local 17 天、搬运 13 份、空壳 3 份。"""
    assert len(backfill.EVENT_DAYS) == 11, backfill.EVENT_DAYS
    assert len(set(backfill.EVENT_DAYS)) == 11, backfill.EVENT_DAYS
    assert len(backfill.PCT_DAYS) == 17, backfill.PCT_DAYS
    assert len(set(backfill.PCT_DAYS)) == 17, backfill.PCT_DAYS
    assert len(backfill.BOT_ITEMS) == 13, backfill.BOT_ITEMS
    assert len({(key, compact) for key, compact, _sub in backfill.BOT_ITEMS}) == 13
    assert len(backfill.EMPTY_SHELLS) == 3, backfill.EMPTY_SHELLS
    # lhb/block 的日期与 pct_local 的前缀应都落在 11-02~12-31
    for text in (*backfill.EVENT_DAYS, *backfill.PCT_DAYS):
        assert "2026-11-02" <= text <= "2026-12-31", text
    assert backfill.EVENT_DAYS[:4] == (
        "2026-11-02",
        "2026-11-03",
        "2026-11-04",
        "2026-11-05",
    ), backfill.EVENT_DAYS


def test_write_day_dataset_only_writes_day_files(case_dir: Path) -> None:
    """只写当日份 CSV + meta：latest 与 bom_manifest.json 不许被建或改。

    参数：case_dir（用例独占目录）。
    """
    hub = case_dir / "hub"
    (hub / "事件").mkdir(parents=True, exist_ok=True)
    manifest = hub / "bom_manifest.json"
    manifest_before = b'{"lhb": "noBOM"}'
    manifest.write_bytes(manifest_before)
    columns = ("code", "name", "reason")
    rows = [{"code": "000001", "name": "平安银行", "reason": "涨幅偏离"}]
    got = backfill.write_day_dataset(
        hub,
        DAY,
        key="lhb",
        prefix="lhb",
        subdir="事件",
        columns=columns,
        rows=rows,
        source="测试来源",
        checks={"unique_codes": 1},
        gaps=0,
        note="测试口径",
    )
    day_csv = hub / "事件" / "lhb_20261102.csv"
    day_meta = hub / "事件" / "lhb_20261102.meta.json"
    assert got["day_csv"] == day_csv and got["day_meta"] == day_meta
    assert day_csv.is_file() and day_meta.is_file()
    # 不许写 latest、不许动 bom_manifest
    assert not (hub / "事件" / "lhb_latest.csv").exists()
    assert not (hub / "事件" / "lhb_latest.meta.json").exists()
    assert manifest.read_bytes() == manifest_before, "bom_manifest 不许被改"
    raw = day_csv.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), "lhb 约定 noBOM"
    assert raw.count(b"\r") == 0, "必须 LF"
    meta = json.loads(day_meta.read_text(encoding="utf-8"))
    assert meta["dataset"] == "lhb" and meta["as_of"] == DAY_TEXT, meta
    assert meta["rows"] == 1 and meta["gaps"] == 0, meta
    assert meta["columns"] == list(columns), meta
    assert meta["checks"]["md5"] == hashlib.md5(raw).hexdigest(), meta
    assert meta["checks"]["bytes"] == len(raw), meta
    assert meta["checks"]["rows"] == 1 and meta["checks"]["unique_codes"] == 1, meta
    assert meta["note"] == "测试口径", meta
    assert "generated_at" in meta, meta


def test_write_day_dataset_uses_dataset_bom_table(case_dir: Path) -> None:
    """BOM 按 `writer.DATASET_BOM`：pct_local 要 BOM、lhb 不要。"""
    hub = case_dir / "hub"
    for prefix, subdir, columns, want_bom in (
        ("pct_local", "估值", contracts.PCT_LOCAL_COLUMNS, True),
        ("lhb", "事件", ("code",), False),
    ):
        rows = [dict.fromkeys(columns, "x")]
        backfill.write_day_dataset(
            hub,
            DAY,
            key=prefix,
            prefix=prefix,
            subdir=subdir,
            columns=columns,
            rows=rows,
            source="测试来源",
            checks={},
            gaps=0,
        )
        raw = (hub / subdir / f"{prefix}_20261102.csv").read_bytes()
        assert raw.startswith(b"\xef\xbb\xbf") is want_bom, prefix
        assert raw.count(b"\r") == 0, prefix


def test_backfill_pct_local_delegates_to_loader_and_reports(
    monkeypatch: pytest.MonkeyPatch,
    case_dir: Path,
) -> None:
    """`backfill_pct_local` 只调 `load_pct_local` 并落当日份，不直接碰网络。"""
    hub = case_dir / "hub"
    src = _write_pct_universe(case_dir / "src", ["000001"])
    seen: list[str] = []

    def _fake_load(
        src_root: Path, day: date
    ) -> tuple[list[dict[str, str]], dict[str, object], list[dict[str, str]]]:
        seen.append(f"{src_root.name}:{day.isoformat()}")
        row = dict.fromkeys(contracts.PCT_LOCAL_COLUMNS, "")
        row.update(
            {"code": "000001", "name": "票000001", "pe_n": "0", "pe_reliable": "0"}
        )
        return [row], {"mode": "history", "offline": True, "requests": 0}, []

    monkeypatch.setattr(pct_local_a, "load_pct_local", _fake_load)
    lines = backfill.backfill_pct_local(hub, src, ("2026-11-02",))
    assert seen == ["src:2026-11-02"], seen
    assert len(lines) == 1 and "offline=True" in lines[0], lines
    meta = json.loads(
        (hub / "估值" / "pct_local_20261102.meta.json").read_text("utf-8")
    )
    assert meta["rows"] == 1 and meta["checks"]["requests"] == 0, meta
    assert not (hub / "估值" / "pct_local_latest.csv").exists()


# ---------------------------------------------------------------------------
# ③ BOT 搬运与空壳归档（需求单 A-05/A-06/A-07）
# ---------------------------------------------------------------------------


def _bot_meta(compact: str, key: str, cols_obj: object, rows: int) -> dict[str, object]:
    """按 BOT 实测形态造一份 meta（cols 可以是数组，policy 无 dataset/gaps）。"""
    meta: dict[str, object] = {
        "as_of": f"{compact[:4]}-{compact[4:6]}-{compact[6:]}",
        "rows": rows,
        "source": "测试来源",
        "checks": {"carried_forward": True, "report_period": "2026-09-30"},
        "generated_at": "2026-12-29T18:39:00+08:00",
    }
    if key != "policy":
        meta["dataset"] = key
        meta["cols"] = cols_obj
        meta["gaps"] = 0
    else:
        meta["columns"] = cols_obj
        meta["window"] = "2026-12-31..2026-12-31"
        meta["window_type"] = "当日窗"
    return meta


def test_carry_one_converts_crlf_keeps_bom_and_rewrites_meta(case_dir: Path) -> None:
    """A-05/A-06：CSV 转 LF 保 BOM 且去 CR 后逐字节一致；meta 的 cols 是整数、口径标注原样保留。"""
    bot = case_dir / "bot"
    hub = case_dir / "hub"
    compact = "20261229"
    _write_csv(
        bot / "事件" / "audit_20261229.csv",
        ("code", "name", "audit_type", "audit_firm", "report_date"),
        [("000001", "平安银行", "标准无保留", "某某所", "2025-12-31")],
        bom=True,
        crlf=True,
    )
    bot_meta = _bot_meta(
        compact, "audit", ["code", "name", "audit_type", "audit_firm", "report_date"], 1
    )
    meta_path = bot / "事件" / "audit_20261229.meta.json"
    meta_path.write_text(json.dumps(bot_meta, ensure_ascii=False), encoding="utf-8")
    line = backfill.carry_one(bot, hub, "audit", compact, "事件")
    assert "rows=1" in line and "cr=0" in line and "cols=5" in line, line
    raw_src = (bot / "事件" / "audit_20261229.csv").read_bytes()
    raw_dst = (hub / "事件" / "audit_20261229.csv").read_bytes()
    assert raw_src.count(b"\r") > 0, "夹具应含 CRLF"
    assert raw_dst.count(b"\r") == 0, "落盘必须 LF"
    assert raw_dst.startswith(b"\xef\xbb\xbf"), "audit 约定 BOM"
    assert raw_dst == b"\xef\xbb\xbf" + raw_src[3:].replace(b"\r\n", b"\n")
    meta = json.loads(
        (hub / "事件" / "audit_20261229.meta.json").read_text(encoding="utf-8")
    )
    assert isinstance(meta["cols"], int) and meta["cols"] == 5, meta
    assert meta["dataset"] == "audit" and meta["as_of"] == "2026-12-29", meta
    assert meta["rows"] == 1 and meta["gaps"] == 0, meta
    assert meta["generated_at"] == "2026-12-29T18:39:00+08:00", meta
    assert meta["checks"]["carried_forward"] is True, meta
    assert meta["checks"]["report_period"] == "2026-09-30", meta
    assert meta["checks"]["carried_from_bot"] is True, meta
    assert meta["checks"]["md5"] == hashlib.md5(raw_dst).hexdigest(), meta
    assert not (hub / "事件" / "audit_latest.csv").exists()


def test_carry_one_policy_keeps_columns_and_window(case_dir: Path) -> None:
    """policy 的 BOT meta 无 dataset/gaps 但有 columns/window/window_type：搬运后照样保留。"""
    bot = case_dir / "bot"
    hub = case_dir / "hub"
    columns = [
        "title",
        "issuer",
        "doc_no",
        "pub_date",
        "url",
        "grade",
        "beneficiary",
        "note",
    ]
    _write_csv(
        bot / "政策" / "policy_20261231.csv",
        columns,
        [
            (
                "标题",
                "国务院",
                "国发〔2026〕1号",
                "2026-12-31",
                "http://example",
                "方向受益",
                "某",
                "注",
            )
        ],
        bom=True,
        crlf=True,
    )
    bot_meta = _bot_meta("20261231", "policy", columns, 1)
    (bot / "政策" / "policy_20261231.meta.json").write_text(
        json.dumps(bot_meta, ensure_ascii=False), encoding="utf-8"
    )
    backfill.carry_one(bot, hub, "policy", "20261231", "政策")
    meta = json.loads(
        (hub / "政策" / "policy_20261231.meta.json").read_text(encoding="utf-8")
    )
    for required in ("dataset", "as_of", "rows", "cols", "source", "checks", "gaps"):
        assert required in meta, (required, meta)
    assert isinstance(meta["cols"], int) and meta["cols"] == 8, meta
    assert meta["columns"] == columns, meta
    assert meta["window"] == "2026-12-31..2026-12-31", meta
    assert meta["window_type"] == "当日窗", meta
    assert meta["dataset"] == "policy" and meta["rows"] == 1, meta


def test_carry_one_rejects_row_count_mismatch_and_bom_mismatch(case_dir: Path) -> None:
    """搬运前自校验：行数与 meta 不符、BOM 与约定不符，都直接报错不硬搬。"""
    bot = case_dir / "bot"
    hub = case_dir / "hub"
    _write_csv(
        bot / "事件" / "bank_20261229.csv",
        ("code", "name", "a", "b", "c", "d"),
        [("000001", "平安银行", "1", "2", "3", "4")],
        bom=True,
        crlf=True,
    )
    meta_path = bot / "事件" / "bank_20261229.meta.json"
    meta_path.write_text(
        json.dumps(_bot_meta("20261229", "bank", 6, 2), ensure_ascii=False),
        encoding="utf-8",
    )
    with pytest.raises(OSError) as excinfo:
        backfill.carry_one(bot, hub, "bank", "20261229", "事件")
    assert "不一致" in str(excinfo.value), str(excinfo.value)

    # 行数改成一致后，BOM 缺失应当被拒（bank 约定 BOM）
    meta_path.write_text(
        json.dumps(_bot_meta("20261229", "bank", 6, 1), ensure_ascii=False),
        encoding="utf-8",
    )
    raw = (bot / "事件" / "bank_20261229.csv").read_bytes()
    (bot / "事件" / "bank_20261229.csv").write_bytes(raw[3:])
    with pytest.raises(OSError) as excinfo2:
        backfill.carry_one(bot, hub, "bank", "20261229", "事件")
    assert "BOM" in str(excinfo2.value), str(excinfo2.value)


def test_archive_empty_shells_moves_csv_and_meta(case_dir: Path) -> None:
    """A-07：3 个空壳的 CSV 与 meta 一起移入归档目录，字节数与原文件一致。"""
    hub = case_dir / "hub"
    archive = case_dir / "archive"
    sizes: dict[str, int] = {}
    for rel in backfill.EMPTY_SHELLS:
        csv_path = hub / rel
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        csv_path.write_bytes(
            b"\xef\xbb\xbfcode,name\n" if rel.startswith("估值") else b"title,issuer\n"
        )
        csv_path.with_name(f"{csv_path.stem}.meta.json").write_text(
            '{"rows": 0}', encoding="utf-8"
        )
        sizes[rel] = csv_path.stat().st_size
    lines = backfill.archive_empty_shells(hub, archive)
    assert len(lines) == 3 and all("archived" in line for line in lines), lines
    for rel in backfill.EMPTY_SHELLS:
        assert not (hub / rel).exists(), rel
        meta_in_hub = (hub / rel).with_name(f"{Path(rel).stem}.meta.json")
        assert not meta_in_hub.exists(), meta_in_hub
        archived = archive / Path(rel).parent.name / Path(rel).name
        assert archived.is_file(), archived
        assert archived.stat().st_size == sizes[rel], rel
        assert archived.with_name(f"{Path(rel).stem}.meta.json").is_file(), rel


def test_bot_items_and_shells_match_requirement_targets() -> None:
    """搬运清单逐项对齐需求单：audit/bank/connect 各 3 天、policy 4 天；空壳只点 3 个。"""
    got = {(key, compact) for key, compact, _sub in backfill.BOT_ITEMS}
    assert got == {
        ("audit", "20261229"),
        ("audit", "20261230"),
        ("audit", "20261231"),
        ("bank", "20261229"),
        ("bank", "20261230"),
        ("bank", "20261231"),
        ("connect", "20261229"),
        ("connect", "20261230"),
        ("connect", "20261231"),
        ("policy", "20261228"),
        ("policy", "20261229"),
        ("policy", "20261230"),
        ("policy", "20261231"),
    }, got
    assert set(backfill.EMPTY_SHELLS) == {
        "估值/pct_watchlist_20261231.csv",
        "政策/policy_20261124.csv",
        "政策/policy_20261214.csv",
    }, backfill.EMPTY_SHELLS
    # latest 绝不进搬运与归档清单
    for key, compact, _sub in backfill.BOT_ITEMS:
        assert "latest" not in key and compact.isdigit(), (key, compact)
    for rel in backfill.EMPTY_SHELLS:
        assert "latest" not in rel, rel
    # 需要 BOM 的数据集：DATASET_BOM 表必须覆盖每个搬运前缀
    for key, _compact, _sub in backfill.BOT_ITEMS:
        assert writer.DATASET_BOM[key] == "BOM", key
    # 工具模块不得调用 writer.write_dataset（它会复制 latest 并改 manifest）
    tree = ast.parse(Path(backfill.__file__).read_text(encoding="utf-8"))
    called = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert "write_dataset" not in called, "回补工具不得调用 writer.write_dataset"
