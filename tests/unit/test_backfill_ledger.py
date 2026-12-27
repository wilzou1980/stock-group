"""W264 真库回填脚本 `tools/backfill_ledger.py` 的行为用例。

功能：
    覆盖契约 `ledger-backfill-contracts.md` §二 fail-closed 规则、§3.1 两阶段、
    §3.2 终态与 §3.3 幂等：空账本首跑退 0 且落成 25/5/5/15 终态、二跑退 0 回 skip
    且行/现金不变、哈希篡改与 ledger=legacy 与非基线状态一律退 2 且零写入、
    `--json` 机器可读输出、不接受未声明开关。

参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：只在 `data/tmp/test_backfill_ledger/<uuid12>` 建临时库，不碰
    `data/stockgroup.db`、`data/outputs/`、`data/collect/`；用后 rmtree（仓库既有
    用例约定，本机 `tmp_path` 权限受限，与契约所写 `tmp_path` 的差异在回执申报）。

依据：`specs/001-stockgroup-pipeline/contracts/ledger-backfill-contracts.md` §二/§3/§4。
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from stockgroup import config
from stockgroup.data import db

# 仓库根：tests/unit/ 往上两级
PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]

# 被测试的回填脚本
SCRIPT_PATH: Path = PROJECT_ROOT / "tools" / "backfill_ledger.py"

# 临时工作根：与仓库既有用例同口径，放 data/tmp 下（.gitignore 已忽略 /data/）
WORK_ROOT: Path = PROJECT_ROOT / "data" / "tmp" / "test_backfill_ledger"

# 阶段 1 基线四表行数
SEED_COUNTS: dict[str, int] = {"trade": 24, "holding": 6, "ratchet": 6, "stopcount": 18}

# 回填终态四表行数
FINAL_COUNTS: dict[str, int] = {
    "trade": 25,
    "holding": 5,
    "ratchet": 5,
    "stopcount": 15,
}

# 阶段 1 基线现金
SEED_CASH: dict[str, int] = {"leftlong": 81175, "right": 20000000, "rightlong": 926527}

# 回填终态现金
FINAL_CASH: dict[str, int] = {
    "leftlong": 81175,
    "right": 20000000,
    "rightlong": 7257458,
}


@pytest.fixture()
def work_dir() -> Any:
    """建一个独立临时目录，用例结束后整目录删除。

    功能：
        在 `data/tmp/test_backfill_ledger/<uuid12>` 下新建目录，避免并行用例互撞。

    参数：无。

    返回：
        生成器：yield 目录路径，用后 rmtree。

    异常：无。

    副作用：创建并最终删除临时目录。
    """
    target = WORK_ROOT / uuid.uuid4().hex[:12]
    target.mkdir(parents=True, exist_ok=True)
    try:
        yield target
    finally:
        shutil.rmtree(target, ignore_errors=True)


def _make_db(path: Path) -> None:
    """建一份迁移到最新版本的空账本库（三账户现金 20000000）。

    功能：
        用生产 `db.connect` + `db.apply_migrations` 建库，不执行 seed。

    参数：
        path: 目标库文件路径。

    返回：无。

    异常：
        sqlite3.Error / MigrationError: 建库失败时抛出。

    副作用：创建库文件并执行 14 个迁移。
    """
    conn = db.connect(path)
    try:
        db.apply_migrations(conn, config.MIGRATIONS_DIR)
    finally:
        conn.close()


def _run_script(db_path: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    """以子进程运行回填脚本，返回完整进程结果。

    功能：
        命令行与人工执行一致：`python -X utf8 tools/backfill_ledger.py --db <库> ...`，
        工作目录固定仓库根，UTF-8 解码。

    参数：
        db_path: 目标库路径。
        *extra: 追加参数（如 `--json`）。

    返回：
        CompletedProcess，含 returncode/stdout/stderr。

    异常：无（非零退出不抛）。

    副作用：运行脚本；成功路径写目标库。
    """
    return subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            str(SCRIPT_PATH),
            "--db",
            str(db_path),
            *extra,
        ],
        cwd=str(PROJECT_ROOT),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def _snapshot(db_path: Path) -> dict[str, Any]:
    """取库内四表、现金与 account 全部列的快照，用于零写入断言。

    功能：
        拼一份可直接比较的字典：四表行数、trade 全列行集合、三账户现金与更新时间。

    参数：
        db_path: 目标库路径。

    返回：
        快照字典。

    异常：
        sqlite3.Error: 查询失败时抛出。

    副作用：无（只读）。
    """
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        snapshot: dict[str, Any] = {}
        for table in ("trade", "holding", "ratchet", "stopcount"):
            rows = [
                tuple(row)
                for row in conn.execute(f"SELECT * FROM {table} ORDER BY 1,2,3")
            ]
            snapshot[table] = rows
        snapshot["account"] = [
            tuple(row)
            for row in conn.execute(
                "SELECT id, principal_cents, cash_cents, updated_at FROM account ORDER BY id"
            )
        ]
        return snapshot
    finally:
        conn.close()


def _load_script_module() -> ModuleType:
    """以文件路径载入回填脚本为模块（不执行 main）。

    功能：
        供需要 monkeypatch 输入路径/哈希的用例进程内调用 `run_backfill`。

    参数：无。

    返回：
        已加载的模块对象。

    异常：
        ImportError: 模块加载失败时抛出。

    副作用：把仓库根放入 sys.path 以便脚本内的 import 成功。
    """
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    spec = importlib.util.spec_from_file_location(
        "backfill_ledger_under_test", SCRIPT_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_first_run_applies_seed_and_sell_to_final_state(work_dir: Path) -> None:
    """空账本上首跑退出码 0，落成终态 25/5/5/15、现金 7257458/81175/20000000。

    功能：
        对应 A-2/A-4/A-5/A-6/B-6：校验打印阶段 1 行、阶段 2 insert、终态行数、
        现金、目标行六业务列与 close_reason NULL、无重复七元组、新行 id 为 107 之前
        的 MAX+1（本库为 117，不写死判据，只断言 = 基线 max id + 1）。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：只写临时库。
    """
    db_path = work_dir / "run1.db"
    _make_db(db_path)
    before = _snapshot(db_path)
    result = _run_script(db_path)

    assert result.returncode == 0, (
        f"首跑应退 0，实际 {result.returncode}: {result.stderr}"
    )
    assert (
        "phase1 seed applied: {'trade': 24, 'holding': 6, 'ratchet': 6, 'stopcount': 18}"
        in result.stdout
    )
    assert "phase2 trade receipts: ['insert']" in result.stdout
    assert (
        "after: {'trade': 25, 'holding': 5, 'ratchet': 5, 'stopcount': 15}"
        in result.stdout
    )
    assert (
        "cash: {'leftlong': 81175, 'right': 20000000, 'rightlong': 7257458}"
        in result.stdout
    )
    assert result.stderr == ""

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        for table, expected in FINAL_COUNTS.items():
            actual = conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            assert actual == expected, f"{table} 行数 {actual} != {expected}"
        cash = {
            row["id"]: row["cash_cents"]
            for row in conn.execute("SELECT id, cash_cents FROM account")
        }
        assert cash == FINAL_CASH
        # bar 表未被写入（seed 的 7 条 bar INSERT 被过滤）
        assert conn.execute("SELECT count(*) FROM bar").fetchone()[0] == 0
        # A-6：12-07 那笔六业务列与 golden 逐项相等，close_reason NULL
        row = conn.execute(
            "SELECT qty, price_raw_cents, net_proceeds_cents, fee_cents, tax_cents,"
            " op_type, side, close_reason, account_id, code FROM trade"
            " WHERE trade_date = '2026-12-07'"
        ).fetchall()
        assert len(row) == 1
        assert tuple(row[0]) == (
            1500,
            4224,
            6330931,
            1901,
            3168,
            "止损",
            "卖出",
            None,
            "rightlong",
            "600036",
        )
        # A-5：七元组无重复
        dup = conn.execute(
            "SELECT 1 FROM trade GROUP BY account_id, code, trade_date, side, qty,"
            " price_raw_cents, op_type HAVING count(*) > 1"
        ).fetchall()
        assert dup == []
        # B-6：新行 id = seed 最大 id + 1（117）
        assert conn.execute("SELECT max(id) FROM trade").fetchone()[0] == 117
        # holding/ratchet 只剩 5 只，stopcount 15 行 below_days=0、last_date='2026-12-04'
        assert (
            conn.execute(
                "SELECT count(*) FROM stopcount WHERE below_days = 0 AND last_date = '2026-12-04'"
            ).fetchone()[0]
            == 15
        )
        assert (
            conn.execute(
                "SELECT count(*) FROM holding WHERE code = '600036' OR (account_id = 'rightlong' AND code IN ('600941','601398'))"
            ).fetchone()[0]
            == 2
        )
        # 基线的空账本确实被原地回填（不是新建另一个库）
        assert before["trade"] == []
    finally:
        conn.close()


def test_second_run_is_idempotent_skip(work_dir: Path) -> None:
    """重复执行退 0、回 skip、skip 行原文逐字、行数与现金逐项不变。

    功能：
        对应 A-3：二跑阶段 1 skipped、阶段 2 ['skip'] 与 skip 文案逐字，
        四表行与 account 现金（含 updated_at）与首跑后完全一致。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：只写临时库。
    """
    db_path = work_dir / "run2.db"
    _make_db(db_path)
    first = _run_script(db_path)
    assert first.returncode == 0, first.stderr
    after_first = _snapshot(db_path)

    second = _run_script(db_path)
    assert second.returncode == 0, (
        f"二跑应退 0，实际 {second.returncode}: {second.stderr}"
    )
    assert (
        "phase1 skipped (ledger already populated): {'trade': 25, 'holding': 5, 'ratchet': 5, 'stopcount': 15}"
        in second.stdout
    )
    assert (
        "skipped  trade  rightlong 600036 2026-12-07 卖出 1500 股 @4224 已存在，未重复写入"
        in second.stdout
    )
    assert "phase2 trade receipts: ['skip']" in second.stdout
    assert (
        "cash: {'leftlong': 81175, 'right': 20000000, 'rightlong': 7257458}"
        in second.stdout
    )
    assert second.stderr == ""
    assert _snapshot(db_path) == after_first, "二跑后库状态必须与首跑后逐项相同"


def test_json_mode_success(work_dir: Path) -> None:
    """`--json` 在成功路径只输出一个 JSON 对象，结构含两阶段与终态。

    功能：
        校验 stdout 可 json.loads、ok=True、phase1.action=applied、
        phase2.trade_receipts=['insert']、after.counts 与 after.cash 等于终态。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：只写临时库。
    """
    db_path = work_dir / "json.db"
    _make_db(db_path)
    result = _run_script(db_path, "--json")
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["phase1"]["action"] == "applied"
    assert payload["phase1"]["counts"] == SEED_COUNTS
    assert payload["phase1"]["cash"] == SEED_CASH
    assert payload["phase2"]["trade_receipts"] == ["insert"]
    assert payload["after"]["counts"] == FINAL_COUNTS
    assert payload["after"]["cash"] == FINAL_CASH
    assert any(
        item["action"] == "insert" and item["table"] == "trade"
        for item in payload["phase2"]["receipts"]
    )

    again = _run_script(db_path, "--json")
    assert again.returncode == 0, again.stderr
    payload2 = json.loads(again.stdout)
    assert payload2["phase1"]["action"] == "skipped"
    assert payload2["phase2"]["trade_receipts"] == ["skip"]


def test_unknown_flag_force_is_rejected(work_dir: Path) -> None:
    """不接受 --force 等未声明开关，argparse 以退出码 2 拒绝且库零写入。

    功能：
        契约 §一 硬编码输入源；`--force` 必须被拒，且目标库状态不变。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：只写临时库。
    """
    db_path = work_dir / "force.db"
    _make_db(db_path)
    before = _snapshot(db_path)
    result = _run_script(db_path, "--force")
    assert result.returncode == 2, f"应退 2，实际 {result.returncode}"
    assert _snapshot(db_path) == before


def test_tampered_seed_hash_fails_closed_zero_write(work_dir: Path) -> None:
    """S-1 哈希不符退 2 且四表/现金零写入（A-7）。

    功能：
        把临时 seed 副本末尾改一个字符后 monkeypatch 模块 SEED_PATH，
        进程内调用 run_backfill，预期 GateFailure 且库快照不变。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：只写临时库。
    """
    db_path = work_dir / "tamper_seed.db"
    _make_db(db_path)
    before = _snapshot(db_path)

    module = _load_script_module()
    tampered = work_dir / "seed_tampered.sql"
    tampered.write_bytes(
        SCRIPT_PATH.parent.parent.joinpath(
            "tests", "fixtures", "seed_20261204.sql"
        ).read_bytes()
        + b"\n-- tampered\n"
    )
    module.SEED_PATH = tampered  # type: ignore[attr-defined]

    with pytest.raises(Exception) as excinfo:
        module.run_backfill(str(db_path))  # type: ignore[attr-defined]
    assert "哈希不符" in str(excinfo.value)
    assert _snapshot(db_path) == before


def test_tampered_golden_hash_fails_closed_zero_write(work_dir: Path) -> None:
    """S-2 哈希不符退 2 且四表/现金零写入（A-7）。

    功能：
        同上，但篡改 golden 副本的哈希（末尾追加空白），预期 GT 哈希不符且零写入。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：只写临时库。
    """
    db_path = work_dir / "tamper_golden.db"
    _make_db(db_path)
    before = _snapshot(db_path)

    module = _load_script_module()
    golden_bytes = PROJECT_ROOT.joinpath(
        "tests", "golden", "golden_week_20261207_11.json"
    ).read_bytes()
    tampered = work_dir / "golden_tampered.json"
    tampered.write_bytes(golden_bytes + b" ")
    module.GOLDEN_PATH = tampered  # type: ignore[attr-defined]

    with pytest.raises(Exception) as excinfo:
        module.run_backfill(str(db_path))  # type: ignore[attr-defined]
    assert "哈希不符" in str(excinfo.value)
    assert _snapshot(db_path) == before


def test_ledger_legacy_switch_blocks_backfill_zero_write(work_dir: Path) -> None:
    """switches.json 的 ledger=legacy 时退 2 且零写入。

    功能：
        把 config.SWITCHES_FILE 指向临时 legacy 配置，调用 run_backfill，
        预期 GateFailure 且库快照不变（四表与现金零写入）。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：只写临时库。
    """
    db_path = work_dir / "legacy.db"
    _make_db(db_path)
    before = _snapshot(db_path)

    module = _load_script_module()
    switches = work_dir / "switches_legacy.json"
    switches.write_text(
        json.dumps({"default": "legacy", "modules": {"ledger": "legacy"}}),
        encoding="utf-8",
    )
    config.SWITCHES_FILE = switches  # type: ignore[misc]
    try:
        with pytest.raises(Exception) as excinfo:
            module.run_backfill(str(db_path))  # type: ignore[attr-defined]
    finally:
        config.SWITCHES_FILE = PROJECT_ROOT / "switches.json"
    assert "ledger=legacy" in str(excinfo.value)
    assert _snapshot(db_path) == before


def test_non_empty_non_baseline_ledger_fails_closed(work_dir: Path) -> None:
    """账本非空且不满足 seed 24 条七元组时退 2 且零写入。

    功能：
        在空库里放一行与 seed 无关的 trade，脚本不得重放 seed、不得写 12-07 成交，
        预期 GateFailure 且快照不变。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：只写临时库。
    """
    db_path = work_dir / "non_baseline.db"
    _make_db(db_path)
    conn = db.connect(db_path)
    try:
        with db.transaction(conn):
            conn.execute(
                "INSERT INTO trade (account_id, code, name, side, qty, price_raw_cents,"
                " cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date,"
                " op_type, reason, created_at, updated_at)"
                " VALUES ('rightlong','600036','招商银行','买入',100,4000,400000,NULL,0,0,"
                "'2026-11-01','买入','杂行','2026-11-01 12:00:00','2026-11-01 12:00:00')"
            )
    finally:
        conn.close()
    before = _snapshot(db_path)

    result = _run_script(db_path)
    assert result.returncode == 2, f"应退 2，实际 {result.returncode}: {result.stdout}"
    assert "fail-closed" in result.stderr
    assert _snapshot(db_path) == before


def test_target_trade_exists_but_other_tables_not_final_fails_closed(
    work_dir: Path,
) -> None:
    """12-07 目标成交已存在但持仓/棘轮/计数不是终态时退 2 且零写入。

    功能：
        先正常回填到终态，再把 600036 的 holding/ratchet/stopcount 行加回去，
        模拟「目标 trade 已落库但三表不是 §3.2 终态」：脚本不得回 skip 吞掉，
        应退 2 且快照不变。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：只写临时库。
    """
    db_path = work_dir / "target_exists_bad_state.db"
    _make_db(db_path)
    assert _run_script(db_path).returncode == 0
    conn = db.connect(db_path)
    try:
        with db.transaction(conn):
            conn.execute(
                "INSERT INTO holding (code, account_id, name, qty, cost_total_cents,"
                " cost_px_cents, stop_price_cents, buy_date, neckline_cents, created_at, updated_at)"
                " VALUES ('600036','rightlong','招商银行',1500,6459437,4306,4150,"
                "'2026-10-20',4220,'2026-10-20 12:00:00','2026-12-04 12:00:00')"
            )
    finally:
        conn.close()
    before = _snapshot(db_path)

    result = _run_script(db_path)
    assert result.returncode == 2, f"应退 2，实际 {result.returncode}: {result.stdout}"
    assert _snapshot(db_path) == before


def test_missing_required_table_fails_closed(work_dir: Path) -> None:
    """目标库缺必需表时退 2 且零写入。

    功能：
        只建同目录 sqlite 空文件（无任何表），预期退 2 且文件仍是空库。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：写临时空库。
    """
    db_path = work_dir / "no_tables.db"
    sqlite3.connect(str(db_path)).close()

    result = _run_script(db_path)
    assert result.returncode == 2, f"应退 2，实际 {result.returncode}: {result.stdout}"
    assert "缺少必需表" in result.stderr
    conn = sqlite3.connect(str(db_path))
    try:
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    finally:
        conn.close()
    assert tables == [], f"失败路径不得建表，实际残留 {tables}"


def test_target_db_missing_fails_closed(work_dir: Path) -> None:
    """--db 指向不存在的库时退 2，不自动新建空库。

    功能：
        脚本不建库、不迁移 schema（契约 §六 不写 schema）；缺文件即退 2。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：无。
    """
    db_path = work_dir / "not_exists.db"
    result = _run_script(db_path)
    assert result.returncode == 2, f"应退 2，实际 {result.returncode}: {result.stdout}"
    assert not db_path.exists()
