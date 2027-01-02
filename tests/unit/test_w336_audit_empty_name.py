"""W336：审计意见 name 为空不再阻断入库（build-hub 兜底 + ingest-hub 兜底）的单元测试。

功能：
    逐条钉住需求 `docs/需求/需求_20270102_审计意见空名称阻断入库.md` 的验收口径：
    ① A-01：`name` 空但审计三列有值时该行照常产出、`empty_codes` 不含它、
       `filled == list_rows`；
    ② A-02：`name` 空且审计三列也空时该行仍产出、`name` 以 `code` 兜底、
       `empty_codes` 含它、`gaps` 有 1 条该 code 的逐只缺口；
    ③ A-03：该 CSV 灌 `ingest-hub` 退出码 0、`event_audit` 行存在且 `name` 非空、
       `PRAGMA quick_check` 为 ok、`schema_version` 仍为 19；
    ④ 回归：`audit` 规格的 `required`/`special` 与其它数据集的 `required` 未被动过、
       `AUDIT_CHECK_COLUMNS` 只含审计三列、`_audit_name` 三级兜底顺序。

为什么不用 pytest 的 `tmp_path`：本机 basetemp 落系统临时区被沙箱 ACL 拒绝，故自建
    `data/tmp/test_w336_audit_empty_name/<uuid12>/` 并在用例结束后删除；不写真实
    `data/hub`、`data/collect`、`data/outputs`。

副作用：仅在本仓库 `data/tmp/` 下建、删一次性夹具目录；monkeypatch 只作用于进程内。
"""

from __future__ import annotations

import csv
import json
import shutil
import sqlite3
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest

from stockgroup import config
from stockgroup.cli import main as cli_main
from stockgroup.data import contracts, ingest_hub
from stockgroup.data import wind as wind_mod
from stockgroup.data.hubbuild.build import DATASET_SPECS as HUBBUILD_DATASET_SPECS
from stockgroup.data.hubbuild.sources import audit_a, watchlist_a

# 仓库根：本文件在 tests/unit/ 下，向上两级
REPO_ROOT: Path = Path(__file__).resolve().parents[2]

# 临时用例根目录（放仓库 data/tmp 下，已 gitignore，避开系统临时区 ACL）
CASE_ROOT: Path = REPO_ROOT / "data" / "tmp" / "test_w336_audit_empty_name"

# 目标交易日（与需求单 A-01~A-03 同日）
DAY: date = date(2026, 12, 31)

# 紧凑日期文本（文件名与 CLI 入参用）
COMPACT: str = DAY.strftime("%Y%m%d")

# 早于目标日的历史 audit 份日期（覆盖已覆盖个股用）
HISTORY_COMPACT: str = "20261211"

# 审计 CSV 的列契约（5 列）
AUDIT_COLUMNS: tuple[str, ...] = contracts.AUDIT_COLUMNS

# 空名称 + 审计三列有值的历史行（浦发银行）与对应 universe 名称
COVERED_CODE: str = "600000"

# 无历史覆盖、审计三列也空的目标股（平安银行）
BLANK_CODE: str = "000001"


@pytest.fixture()
def case_dir() -> Iterator[Path]:
    """一次用例独占的临时目录，结束即删；不触碰真实数据目录。

    功能：在 `data/tmp/test_w336_audit_empty_name/` 下建 `<uuid12>` 一次性目录，
        避免两个 pytest 进程互相 `rmtree`；只删该子目录，不删 `CASE_ROOT` 本身。
    参数：无。
    返回：已创建的空目录路径。
    异常：目录创建失败即抛出（前置条件不成立，不许 skip）。
    副作用：创建并最终删除该目录。
    """
    directory = CASE_ROOT / uuid.uuid4().hex[:12]
    directory.mkdir(parents=True, exist_ok=True)
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _write_csv(
    path: Path,
    header: tuple[str, ...] | list[str],
    rows: list[list[str]] | list[dict[str, str]],
) -> Path:
    """用 LF 行尾与 UTF-8（无 BOM）写一份测试用 CSV。

    功能：按 csv.writer 写表头与数据行（行尾显式 `\n`），供夹具构造源与历史份。
    参数：
        path: 目标文件路径（父目录由本函数建）。
        header: 表头列名。
        rows: 数据行序列（每行是列表或按列名取的字典）。
    返回：写成的文件路径。
    异常：`OSError`/字典缺列时直接抛出，不吞。
    副作用：创建父目录并覆盖写 `path`。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        csv_writer = csv.writer(handle, lineterminator="\n")
        csv_writer.writerow(list(header))
        for row in rows:
            if isinstance(row, dict):
                csv_writer.writerow([row[column] for column in header])
            else:
                csv_writer.writerow(row)
    return path


def _write_request(root: Path, codes: list[str]) -> Path:
    """写一份名单请求文件（UTF-8-BOM，一行一个代码）。

    功能：调 `watchlist_a.request_path` 定位 `<root>/名单请求/pct_watchlist_<d>.txt`，
        供 `build-hub --only audit` 读。
    参数：
        root: build-hub 输出根。
        codes: 6 位代码列表（按名单顺序）。
    返回：请求文件路径。
    异常：`OSError` 直接抛出。
    副作用：建目录并覆盖写该文件。
    """
    path = watchlist_a.request_path(root, DAY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\ufeff" + "\n".join(codes) + "\n", encoding="utf-8")
    return path


def _write_universe(root: Path, rows: list[tuple[str, str]]) -> Path:
    """写当日 universe 份（`标的池/universe_<d>.csv`，6 列）。

    功能：名称表的来源；每行 `code/name` 由入参给，market/board/st/delist_phase 用固定值。
    参数：
        root: build-hub 输出根（或 hub 根）。
        rows: (code, name) 序列。
    返回：写成的 CSV 路径。
    异常：`OSError` 直接抛出。
    副作用：建目录并覆盖写该文件。
    """
    return _write_csv(
        root / "标的池" / f"universe_{COMPACT}.csv",
        contracts.UNIVERSE_DAILY_COLUMNS,
        [
            {
                "code": code,
                "name": name,
                "market": "SH" if code.startswith("6") else "SZ",
                "board": "主板",
                "st": "0",
                "delist_phase": "0",
            }
            for code, name in rows
        ],
    )


def _make_src(root: Path) -> Path:
    """造一份最小行情层源目录（只有 `meta.json`，本单 `--only audit` 不读行情源）。

    功能：`--src` 守卫要求它是目录且 `meta.json` 是对象、`as_of` 等于目标日，
        故只写这一份。
    参数：
        root: 用例独占目录；本函数在其下建 `src/`。
    返回：源目录路径。
    异常：写盘失败按 `OSError` 抛出。
    副作用：写 `root/src/meta.json`。
    """
    src = root / "src"
    src.mkdir(parents=True, exist_ok=True)
    (src / "meta.json").write_text(
        json.dumps({"as_of": DAY.isoformat(), "last_day": DAY.isoformat()}) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return src


def _wind_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    """把 Wind 审计补取替换成「返回空审计行」的桩（未覆盖股不取到值）。

    功能：`audit_a.load_audit` 对未覆盖股会调 Wind；桩只回一只空审计的
        `get_stock_fundamentals` 报文（审计意见与机构都空），实测实现里空审计
        不进 records、`stop_reason` 仍为 None，于是未覆盖股的审计三列留空并走
        逐只 gap 分支（正是 A-02 要的场景）。
    参数：
        monkeypatch: pytest 夹具（自动还原 `_load_credentials`/`_McpClient`）。
    返回：无。
    异常：无。
    副作用：改 `wind_mod` 的两个模块级名字（monkeypatch 保证还原）。
    """
    payload = json.dumps(
        {
            "data": {
                "data": [
                    {
                        "columns": [
                            {"name": "Wind代码"},
                            {"name": "证券简称"},
                            {"name": "2025年审计意见类别"},
                            {"name": "2025年审计机构名称"},
                        ],
                        "rows": [[f"{BLANK_CODE}.SZ", "平安银行", "", ""]],
                    }
                ]
            }
        },
        ensure_ascii=False,
    )

    class _StubClient:
        """Wind MCP 桩：构造收下 url/token，`call_tool` 固定回空审计报文。"""

        def __init__(self, url: str, token: str) -> None:
            """收下连接参数（桩不真正连接）。"""

        def call_tool(self, name: str, arguments: dict[str, object]) -> str:
            """忽略问句，固定回一份空审计的 `get_stock_fundamentals` 报文。"""
            return payload

    monkeypatch.setattr(wind_mod, "_load_credentials", lambda: ("http://stub", "t"))
    monkeypatch.setattr(wind_mod, "_McpClient", _StubClient)


def _read_meta(path: Path) -> dict[str, object]:
    """读一份 `.meta.json` 并断言它是对象。

    功能：测试断言辅助；解析失败直接暴露。
    参数：
        path: meta 文件路径。
    返回：解析出的字典。
    异常：`ValueError`/`AssertionError` 直接抛出，不吞。
    副作用：只读该文件。
    """
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict), f"{path.name} 顶层应为对象"
    return payload


def _event_rows(out: Path, compact: str = COMPACT) -> list[dict[str, str]]:
    """把 `out/事件/audit_<d>.csv` 读成行字典列表（按列名取值）。

    功能：断言产物行内容用；表头必须逐字等于 `AUDIT_COLUMNS`。
    参数：
        out: build-hub 输出根。
        compact: 8 位日期文本。
    返回：行字典列表（顺序同文件）。
    异常：`AssertionError`（表头不符）。
    副作用：只读该文件。
    """
    path = out / "事件" / f"audit_{compact}.csv"
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        header = tuple(next(reader))
        assert header == AUDIT_COLUMNS, f"audit 表头不符：{header}"
        return [dict(zip(header, fields, strict=True)) for fields in reader if fields]


def _gaps_of(out: Path) -> list[dict[str, str]]:
    """读 `out/gaps_<d>.json` 的 `gaps` 列表。

    功能：断言逐只缺口用；`count` 必须等于列表长度。
    参数：
        out: build-hub 输出根。
    返回：缺口字典列表。
    异常：`AssertionError`（`count` 与长度不符）。
    副作用：只读该文件。
    """
    payload = json.loads((out / f"gaps_{COMPACT}.json").read_text(encoding="utf-8"))
    gaps = payload["gaps"]
    assert payload["count"] == len(gaps), payload
    return list(gaps)


# ===== A-01：name 空但审计三列有值 =====


def test_A01_name_empty_with_audit_values_is_filled_and_not_empty(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A-01：name 空 + 审计三列有值 → 行产出、name 由 universe 名称表补齐、不算 empty。"""
    out, _src = _build_audit_setup(case_dir)
    # 名单 1 只；历史份里该股 name 为空、审计三列有真实值；universe 当日份有名称
    _write_request(out, [COVERED_CODE])
    _write_csv(
        out / "事件" / f"audit_{HISTORY_COMPACT}.csv",
        AUDIT_COLUMNS,
        [
            {
                "code": COVERED_CODE,
                "name": "",
                "audit_type": "标准无保留意见",
                "audit_firm": "毕马威华振会计师事务所",
                "report_date": "2025-12-31",
            }
        ],
    )
    _write_universe(out, [(COVERED_CODE, "浦发银行")])

    assert _run_build_audit(out, _src, monkeypatch) == 0

    rows = _event_rows(out)
    assert [row["code"] for row in rows] == [COVERED_CODE]
    # name 由 universe 名称表按 code 补齐（需求 §1 第二条），不再是空串
    assert rows[0]["name"] == "浦发银行", rows
    assert rows[0]["audit_type"] == "标准无保留意见"
    assert rows[0]["audit_firm"] == "毕马威华振会计师事务所"
    assert rows[0]["report_date"] == "2025-12-31"
    meta = _read_meta(out / "事件" / f"audit_{COMPACT}.meta.json")
    checks = meta["checks"]
    assert isinstance(checks, dict)
    assert checks["list_rows"] == 1
    assert checks["filled"] == 1
    assert checks["empty"] == 0
    assert checks["empty_codes"] == []
    assert COVERED_CODE not in checks["empty_codes"]
    assert checks["filled"] == checks["list_rows"]
    # 审计三列齐 → 不该有该 code 的逐只缺口
    assert [gap for gap in _gaps_of(out) if gap["code"] == COVERED_CODE] == []


def test_A01_name_falls_back_to_code_without_universe_or_history_name(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A-01 附：无 universe 名称表且历史行 name 空时，name 以 code 兜底且仍不算 empty。"""
    out, src = _build_audit_setup(case_dir)
    _write_request(out, [COVERED_CODE])
    _write_csv(
        out / "事件" / f"audit_{HISTORY_COMPACT}.csv",
        AUDIT_COLUMNS,
        [
            {
                "code": COVERED_CODE,
                "name": "",
                "audit_type": "标准无保留意见",
                "audit_firm": "毕马威华振会计师事务所",
                "report_date": "2025-12-31",
            }
        ],
    )

    assert _run_build_audit(out, src, monkeypatch) == 0

    rows = _event_rows(out)
    assert rows[0]["name"] == COVERED_CODE, rows
    checks = _read_meta(out / "事件" / f"audit_{COMPACT}.meta.json")["checks"]
    assert isinstance(checks, dict)
    assert checks["empty_codes"] == []
    assert checks["filled"] == checks["list_rows"] == 1


# ===== A-02：name 空且审计三列也空 =====


def test_A02_name_and_audit_empty_row_still_produced_with_code_fallback(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A-02：name 空 + 审计三列空 → 行产出、name 兜底 code、empty_codes 含它、1 条逐只 gap。"""
    out, src = _build_audit_setup(case_dir)
    _write_request(out, [COVERED_CODE, BLANK_CODE])
    # 600000 历史覆盖（审计三列齐、name 有值）；000001 无历史、Wind 桩回空审计
    _write_csv(
        out / "事件" / f"audit_{HISTORY_COMPACT}.csv",
        AUDIT_COLUMNS,
        [
            {
                "code": COVERED_CODE,
                "name": "浦发银行",
                "audit_type": "标准无保留意见",
                "audit_firm": "毕马威华振会计师事务所",
                "report_date": "2025-12-31",
            }
        ],
    )

    assert _run_build_audit(out, src, monkeypatch) == 0

    rows = _event_rows(out)
    assert [row["code"] for row in rows] == [COVERED_CODE, BLANK_CODE]
    by_code = {row["code"]: row for row in rows}
    blank = by_code[BLANK_CODE]
    assert blank["name"] == BLANK_CODE, f"name 应为 code 兜底，实得 {blank['name']!r}"
    assert blank["name"] != ""
    assert blank["audit_type"] == "" and blank["audit_firm"] == ""
    assert blank["report_date"] == ""
    meta = _read_meta(out / "事件" / f"audit_{COMPACT}.meta.json")
    checks = meta["checks"]
    assert isinstance(checks, dict)
    assert checks["list_rows"] == 2
    assert checks["filled"] == 1
    assert checks["empty"] == 1
    assert checks["empty_codes"] == [BLANK_CODE]
    assert checks["stop_reason"] is None
    blank_gaps = [gap for gap in _gaps_of(out) if gap["code"] == BLANK_CODE]
    assert len(blank_gaps) == 1, blank_gaps
    assert blank_gaps[0]["field"] == "audit_type/audit_firm"
    assert "不猜不补" in blank_gaps[0]["error"]


# ===== A-03：灌库不阻断 =====


def _isolate_ingest_paths(
    monkeypatch: pytest.MonkeyPatch, hub_root: Path, case_dir: Path
) -> None:
    """把 `ingest-hub` 的派生层根与缺省库路径都指到夹具，任何用例都碰不到真实库。

    功能：`cmd_ingest_hub` 读 `config.hub_root()`（hub=program 取
        `DATA_HUB_BUILT_DIR`、legacy 取 `DATA_HUB_DIR`），两个常量一起改才不会
        随本机 `switches.json` 飘到真实 `data/hub`；同时把 `DB_PATH`/`HUB_DB_PATH`
        指到临时目录，防止实现写错时写进生产库。
    参数：
        monkeypatch: pytest 夹具（自动还原四个模块级常量）。
        hub_root: 夹具派生层根目录。
        case_dir: 用例独占目录（放两个缺省库文件）。
    返回：无。
    异常：无。
    副作用：改 `config` 的四个模块级常量（monkeypatch 保证还原）。
    """
    monkeypatch.setattr(config, "DATA_HUB_DIR", hub_root)
    monkeypatch.setattr(config, "DATA_HUB_BUILT_DIR", hub_root)
    monkeypatch.setattr(config, "DB_PATH", case_dir / "default_market.db")
    monkeypatch.setattr(config, "HUB_DB_PATH", case_dir / "default_hub.db")


def _init_db(db_path: Path) -> None:
    """用 cli 的 init 子命令在临时库上跑全部迁移。

    功能：让 `_require_hub_tables` 能过（`ingest_gap` 等表由 init 建）。
    参数：
        db_path: 目标库文件路径。
    返回：无。
    异常：`AssertionError`（init 非 0）。
    副作用：创建库文件与全部业务表。
    """
    assert cli_main(["init", "--db", str(db_path)]) == 0


def test_A03_ingest_hub_accepts_empty_name_and_keeps_quick_check_ok(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A-03：name 空的 audit CSV 灌 `ingest-hub` 退 0，`event_audit.name` 非空、quick_check=ok。"""
    hub = case_dir / "hub"
    db_path = case_dir / "hub.db"
    _write_csv(
        hub / "事件" / f"audit_{COMPACT}.csv",
        AUDIT_COLUMNS,
        [
            # 审计三列有值、name 空：入库层必须以 code 兜底，不许 NULL 进 NOT NULL 列
            {
                "code": COVERED_CODE,
                "name": "",
                "audit_type": "标准无保留意见",
                "audit_firm": "毕马威华振会计师事务所",
                "report_date": "2025-12-31",
            },
            # 审计三列也空、name 空：同样要落库（缺失字段留 NULL，name 兜底 code）
            {
                "code": BLANK_CODE,
                "name": "",
                "audit_type": "",
                "audit_firm": "",
                "report_date": "",
            },
        ],
    )
    # 交易日历由 universe 份定：必须放当日 universe 份
    _write_universe(hub, [(COVERED_CODE, "浦发银行"), (BLANK_CODE, "平安银行")])
    _init_db(db_path)
    _isolate_ingest_paths(monkeypatch, hub, case_dir)

    assert (
        cli_main(
            [
                "ingest-hub",
                "--from",
                COMPACT,
                "--to",
                COMPACT,
                "--hub-db",
                str(db_path),
            ]
        )
        == 0
    )

    conn = sqlite3.connect(db_path)
    try:
        rows = [
            tuple(row)
            for row in conn.execute(
                "SELECT as_of, code, name, audit_type, audit_firm, report_date "
                "FROM event_audit WHERE as_of = ? ORDER BY code",
                (DAY.isoformat(),),
            ).fetchall()
        ]
        quick_check = conn.execute("PRAGMA quick_check").fetchone()
        versions = [
            row[0]
            for row in conn.execute("SELECT version FROM schema_version").fetchall()
        ]
    finally:
        conn.close()

    assert rows == [
        (
            DAY.isoformat(),
            BLANK_CODE,
            BLANK_CODE,
            None,
            None,
            None,
        ),
        (
            DAY.isoformat(),
            COVERED_CODE,
            COVERED_CODE,
            "标准无保留意见",
            "毕马威华振会计师事务所",
            "2025-12-31",
        ),
    ], rows
    assert all(row[2] for row in rows), "event_audit.name 必须非空"
    assert quick_check is not None and quick_check[0] == "ok", quick_check
    assert max(versions) == 19, sorted(versions)


def test_A03_ingest_hub_accepts_audit_csv_from_build_hub(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A-03 续：把 build-hub 产出的 audit CSV 直接灌库，退 0 且行数一致。"""
    out, src = _build_audit_setup(case_dir)
    _write_request(out, [COVERED_CODE, BLANK_CODE])
    _write_csv(
        out / "事件" / f"audit_{HISTORY_COMPACT}.csv",
        AUDIT_COLUMNS,
        [
            {
                "code": COVERED_CODE,
                "name": "",
                "audit_type": "标准无保留意见",
                "audit_firm": "毕马威华振会计师事务所",
                "report_date": "2025-12-31",
            }
        ],
    )
    _write_universe(out, [(COVERED_CODE, "浦发银行")])
    assert _run_build_audit(out, src, monkeypatch) == 0
    # 灌库的 universe 份也来自 build 输出根：把 out 当 hub 根
    db_path = case_dir / "hub.db"
    _init_db(db_path)
    _isolate_ingest_paths(monkeypatch, out, case_dir)

    assert (
        cli_main(
            [
                "ingest-hub",
                "--from",
                COMPACT,
                "--to",
                COMPACT,
                "--hub-db",
                str(db_path),
            ]
        )
        == 0
    )

    conn = sqlite3.connect(db_path)
    try:
        rows = [
            tuple(row)
            for row in conn.execute(
                "SELECT code, name FROM event_audit WHERE as_of = ? ORDER BY code",
                (DAY.isoformat(),),
            ).fetchall()
        ]
    finally:
        conn.close()
    assert rows == [(BLANK_CODE, BLANK_CODE), (COVERED_CODE, "浦发银行")], rows


# ===== 回归：规格与常量 =====


def test_audit_spec_only_requires_code_and_others_untouched() -> None:
    """回归：`audit` 的 `required` 只剩 `code`、`special` 为 `audit`，其它规格原样。"""
    specs = {spec.short: spec for spec in ingest_hub._ALL_SPECS}
    audit_spec = specs["audit"]
    assert audit_spec.required == ("code",)
    assert audit_spec.special == "audit"
    assert audit_spec.table == "event_audit"
    # 其它数据集的 required 不得被动过
    assert specs["bank"].required == ("code", "name")
    assert specs["lhb"].required == ("code", "name")
    assert specs["block"].required == ("code", "name")
    assert specs["snapshot"].required == (
        "code",
        "name",
        "last",
        "prev_close",
        "is_suspended",
    )
    assert specs["universe"].required == ("code", "name", "market", "board", "st")
    assert specs["tradable_pool"].required == (
        "code",
        "name",
        "market",
        "board",
        "st",
        "delist_phase",
        "tradable",
    )


def test_audit_check_columns_exclude_name_and_name_fallback_order() -> None:
    """回归：判空只看审计三列；`_audit_name` 三级兜底顺序历史行 → 名称表 → code。"""
    assert audit_a.AUDIT_CHECK_COLUMNS == ("audit_type", "audit_firm", "report_date")
    assert "name" not in audit_a.AUDIT_CHECK_COLUMNS
    names = {"000001": "名称表名"}
    # 一级：历史行自己带 name
    assert audit_a._audit_name("000001", {"name": "历史行名"}, names) == "历史行名"
    # 二级：历史行无（或 name 空）→ 名称表
    assert audit_a._audit_name("000001", {"name": ""}, names) == "名称表名"
    assert audit_a._audit_name("000001", None, names) == "名称表名"
    # 三级：名称表也无 / 名称为空 → code 兜底
    assert audit_a._audit_name("000002", None, names) == "000002"
    assert audit_a._audit_name("000002", {"name": "  "}, {"000002": " "}) == "000002"
    assert audit_a._audit_name("000002", None, {}) == "000002"


# ===== 夹具装配（放在断言之后，按需调用） =====


def _build_audit_setup(case_dir: Path) -> tuple[Path, Path]:
    """造空的 build-hub 输出根与源目录，返回 `(out, src)`。

    功能：只建目录与 `src/meta.json`，名单请求/历史份/名称表由各用例自己写。
    参数：
        case_dir: 用例独占目录。
    返回：`(out, src)`。
    异常：`OSError` 直接抛出。
    副作用：建目录、写 `meta.json`。
    """
    out = case_dir / "out"
    out.mkdir(parents=True, exist_ok=True)
    return out, _make_src(case_dir)


def _run_build_audit(out: Path, src: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    """装 Wind 桩后调 CLI 跑 `build-hub --only audit`，返回退出码。

    功能：避免每个用例重复写 CLI 参数；`--json` 打开，断言只看退出码与产物。
    参数：
        out: 输出根。
        src: 源目录。
        monkeypatch: pytest 夹具（Wind 桩）。
    返回：CLI 退出码。
    异常：无（失败体现为退出码非 0）。
    副作用：调 Wind 桩不触网；写 `out` 下产物。
    """
    _wind_stub(monkeypatch)
    return cli_main(
        [
            "build-hub",
            COMPACT,
            "--out",
            str(out),
            "--src",
            str(src),
            "--only",
            "audit",
            "--json",
        ]
    )


def test_hubbuild_audit_dataset_spec_exists() -> None:
    """回归：`build-hub` 的 DATASET_SPECS 仍有 audit 键且列契约 5 列。"""
    assert AUDIT_COLUMNS == contracts.AUDIT_COLUMNS
    assert len(AUDIT_COLUMNS) == 5
    assert HUBBUILD_DATASET_SPECS["audit"].prefix == "audit"
    assert HUBBUILD_DATASET_SPECS["audit"].columns == AUDIT_COLUMNS
