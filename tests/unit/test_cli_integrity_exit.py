"""`sqlite3.IntegrityError` 必须翻成退出码 2（契约缺口补齐的回归钉）。

功能：
    把 `contracts/cli-contracts.md:224`「2 = GateFailure（CHECK/FK/NOT NULL 违反、
    四等式不平）」这条判据钉成回归，三条性质各一条用例：

    ① **文本模式**：退出码 2，stderr 首行是 `门禁失败：…`，**全文不得有
       `Traceback`**。补齐前实测退出码是 1、stderr 是 23 行 traceback。
    ② **`--json` 模式**：退出码 2，stdout **恰好一行**且能 `json.loads`，
       四字段 `ok` / `code` / `message` / `exit_code` 齐全，`code == "gate_failure"`。
    ③ **整笔回滚**：失败后四表与 `account.cash_cents` 与跑前逐项相等——
       `IntegrityError` 被 `main()` 吃掉不等于「事务被提交了一半」。

为什么用 SQLite 触发器注入而不是 monkeypatch：契约说的就是「数据库真的拒绝写入」
这条路径，触发器让 `INSERT trade` 在 SQLite 层 ABORT，抛出的正是
`sqlite3.IntegrityError` 的子类（`sqlite3.IntegrityError: 注入违约`），
路径与真实 CHECK/FK 违反一致；monkeypatch 一个异常对象只能测到映射表，
测不到「异常真的会从驱动层冒到 `main()`」。

临时目录与种子：与 `tests/unit/test_settle_sells.py` 同一份
`tests/fixtures/seed_20261204.sql`、同一交易日 2026-12-04；目录建在
`data/tmp/test_cli_integrity/<uuid12>`（本机 pytest basetemp 在系统临时区，
被沙箱 ACL 拒绝，故不用 `tmp_path`）。

依据：`specs/001-stockgroup-pipeline/contracts/cli-contracts.md:224`、
      `contracts/ledger-write-contracts.md:145`（已知缺口登记）与 §十二 L-5。

副作用：在 `data/tmp/test_cli_integrity/` 下建临时目录与临时库，用例结束即删；
        不碰真实 `data/stockgroup.db`。
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from stockgroup import config
from stockgroup.cli import main as cli_main
from stockgroup.data import db

# 临时用例根目录：放仓库 data/tmp 下（已 gitignore），避开系统临时区 ACL 限制
CASE_ROOT: Path = (
    Path(__file__).resolve().parents[2] / "data" / "tmp" / "test_cli_integrity"
)

# 种子 SQL 与交易日：与 `test_settle_sells.py` 同一份样本、同一日
SEED_FILE: Path = Path(__file__).resolve().parents[1] / "fixtures" / "seed_20261204.sql"
AS_OF: str = "2026-12-04"

# 交易员标识：rightlong 的 600036 有真实持仓，成本价 4306，5% 线 = 4090
TRADER_ID: str = "rightlong"
CODE: str = "600036"

# 人为压低的当日最低价（分）：低于 5% 线 4090，触发乙类「已定价」决策，
# 否则 `orders` 为空、根本走不到落库那一步，触发器也就永远不触发
PATCHED_LOW_CENTS: int = 4000

# 落库四条表的固定顺序（与写入顺序一致，便于逐项比对行数）
FOUR_TABLES: tuple[str, ...] = ("trade", "holding", "ratchet", "stopcount")

# 注入违约的触发器：在任何 trade 插入前 ABORT，驱动层抛 IntegrityError。
# 用触发器而不是改表结构，是因为它只影响这一次插入、不动 DDL，用例结束随库一起删
_FAIL_TRIGGER_SQL: str = (
    "CREATE TRIGGER t_fail BEFORE INSERT ON trade"
    " BEGIN SELECT RAISE(ABORT,'注入违约'); END"
)


@pytest.fixture()
def case_dir() -> Iterator[Path]:
    """给出一次用例独占的临时目录，用例结束整目录删除。

    功能：
        在 `data/tmp/test_cli_integrity/` 下建 `<uuid12>` 子目录，避开系统临时区
        的 ACL 限制（本机 pytest basetemp 在系统临时区，被沙箱拒绝访问）。

        目录名必须是一次性 uuid、不是固定名字：两个 pytest 进程同时跑同一文件时，
        固定目录名会让后起的进程删掉先起进程正在用的库（W194 实测
        `FileExistsError: [WinError 183]`）。UUID 后两进程各用各的目录。

    参数：无。
    返回：已创建的空目录路径。
    异常：目录创建失败即抛出（前置条件不成立，不许 skip）。
    副作用：创建并最终删除 `CASE_ROOT/<uuid12>` 这一个目录。
    """
    directory = CASE_ROOT / uuid.uuid4().hex[:12]
    directory.mkdir(parents=True, exist_ok=True)
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _build_seed(db_path: Path) -> None:
    """在指定路径建库、跑生产迁移、灌入 2026-12-04 种子，并加违约触发器。

    功能：复用生产 `db.connect` / `db.apply_migrations`，测试不重复实现 DDL。
    参数：
        db_path: 目标库文件路径（父目录须已存在）。
    返回：无。
    异常：迁移或种子执行失败即抛出（前置条件不成立，不许 skip）。
    副作用：创建库文件与 `-wal`/`-shm` 旁文件，并写入种子与触发器。
    """
    conn = db.connect(str(db_path))
    try:
        db.apply_migrations(conn, config.MIGRATIONS_DIR)
        conn.executescript(SEED_FILE.read_text(encoding="utf-8"))
        # 压低 600036 当日最低价，让乙·5% 线触发出一条「已定价」卖出决策；
        # 改的是行情输入，不是结论——判据与写入仍走生产实现
        cursor = conn.execute(
            "UPDATE bar SET low_cents = ? WHERE code = ? AND trade_date = ?",
            (PATCHED_LOW_CENTS, CODE, AS_OF),
        )
        if cursor.rowcount != 1:
            raise AssertionError(
                f"补丁未命中：{CODE} {AS_OF} 应有且仅有一根 bar，"
                f"实际改到 {cursor.rowcount} 行"
            )
        conn.execute(_FAIL_TRIGGER_SQL)
        conn.commit()
    finally:
        conn.close()


def _snapshot(db_path: Path) -> tuple[list[int], int]:
    """取四表行数与 rightlong 的现金，作为「是否被写」的客观判据。

    功能：失败后必须与跑前逐项相等，证明整笔回滚、没有留下半截数据。
    参数：db_path: 库路径。
    返回：`(四表行数列表, cash_cents)`。
    异常：表不存在时抛出（迁移没跑），不吞。
    副作用：只读。
    """
    conn = sqlite3.connect(str(db_path))
    try:
        counts = [
            int(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0])
            for table in FOUR_TABLES
        ]
        cash = int(
            conn.execute(
                "SELECT cash_cents FROM account WHERE id = ?", (TRADER_ID,)
            ).fetchone()[0]
        )
    finally:
        conn.close()
    return counts, cash


def test_integrity_error_exits_two_text_mode(
    case_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """文本模式下 `INSERT trade` 撞触发器 → 退出码 2、一行「门禁失败」、无 traceback。

    功能：
        补齐前实测：`EXIT=1`、stdout 空、stderr 首行 `Traceback (most recent call last):`、
        共 23 行。补齐后：`EXIT=2`、stderr 首行以 `门禁失败：` 开头、全文无 `Traceback`。

    参数：
        case_dir: 用例临时目录。
        capsys: pytest 输出捕获夹具。

    返回：无（断言）。

    异常：断言失败即 AssertionError。

    副作用：建库；进程内跑一次 CLI（写库在触发器处被拒）。
    """
    db_path = case_dir / "integrity.db"
    _build_seed(db_path)
    before = _snapshot(db_path)

    exit_code = cli_main(
        ["trader", TRADER_ID, AS_OF, "--db", str(db_path), "--commit"]
    )
    captured = capsys.readouterr()

    assert exit_code == 2, f"契约要求 2，实际 {exit_code}"
    first_line = captured.err.splitlines()[0] if captured.err else ""
    assert first_line.startswith("门禁失败："), f"stderr 首行是：{first_line!r}"
    assert "Traceback" not in captured.err
    assert captured.out == "", "文本模式 stdout 不该有输出（一行人读结论写 stderr）"

    after = _snapshot(db_path)
    assert after == before, f"整笔回滚失败：跑前 {before} 跑后 {after}"


def test_integrity_error_exits_two_json_mode(
    case_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--json` 模式下同一场景 → 退出码 2、stdout 恰好一行四字段 JSON。

    功能：
        契约给 `--json` 的调用方留的是机器可读出口，四字段缺一就得改客户端。
        断言 `ok is False`、`code == "gate_failure"`、`exit_code == 2`，
        且 `message` 以 `门禁失败：` 开头（与文本模式同源，便于人读时对得上）。

    参数：
        case_dir: 用例临时目录。
        capsys: pytest 输出捕获夹具。

    返回：无（断言）。

    异常：断言失败即 AssertionError。

    副作用：建库；进程内跑一次 CLI。
    """
    db_path = case_dir / "integrity_json.db"
    _build_seed(db_path)
    before = _snapshot(db_path)

    exit_code = cli_main(
        ["trader", TRADER_ID, AS_OF, "--db", str(db_path), "--commit", "--json"]
    )
    captured = capsys.readouterr()

    assert exit_code == 2
    lines = captured.out.strip().splitlines()
    assert len(lines) == 1, f"stdout 必须恰好一行 JSON，实际 {len(lines)} 行"
    payload = json.loads(lines[0])
    assert payload["ok"] is False
    assert payload["code"] == "gate_failure"
    assert payload["exit_code"] == 2
    assert payload["message"].startswith("门禁失败：")
    assert "Traceback" not in captured.err

    assert _snapshot(db_path) == before, "整笔回滚失败"
