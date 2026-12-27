"""`run --commit` 落库开关（`pipeline/runner.py::_stage_traders`）的回归。

功能：
    把 `contracts/cli-contracts.md` §9.0.2 的三条硬要求钉成回归：

    ① **缺省不写**：不给 `--commit` 时四表与 `account.cash_cents` 六项逐项不变，
       且 `--json` 的 `commit` 块必须是 `{"enabled": false}`。
    ② **开了才写**：给 `--commit` 后已定价的卖出决策真落库——`trade` 增一行、
       清仓则 `holding` 减一行、`ratchet`/`stopcount` 随之删除、现金回补。
    ③ **幂等**：同日同决策重跑只 skip，不产生第二行，四表与现金不再变化。

为什么自建临时目录而不用 `tmp_path`：本机 pytest basetemp 落在系统临时区，该目录
被沙箱 ACL 拒绝（`WinError 5`）。用例建在仓库 `data/tmp/` 下（已 gitignore），
目录名取一次性 uuid，避免两个 pytest 进程互相删库。

种子来自 `tests/fixtures/seed_20261204.sql`，迁移走生产 `db.apply_migrations`；
为了让乙·5% 线（唯一会给成交价的决策）触发，用例把 `600036` 在 `2026-12-04` 的
`low_cents` 压到 4000 分（原 4143，5% 线 4090）——构造的是**输入行情**，不是结论。

依据：`specs/001-stockgroup-pipeline/contracts/cli-contracts.md` §9.0.2。

副作用：在 `data/tmp/test_run_commit/` 下建临时目录与临时库，用例结束即删除；
        不碰真实 `data/stockgroup.db`。
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any, cast

import pytest

from stockgroup import config
from stockgroup.cli.parser import build_parser
from stockgroup.data import db
from stockgroup.errors import GateFailure
from stockgroup.pipeline import runner

# 临时用例根目录：放仓库 data/tmp 下（已 gitignore），避开系统临时区 ACL 限制
CASE_ROOT: Path = (
    Path(__file__).resolve().parents[2] / "data" / "tmp" / "test_run_commit"
)

# 种子 SQL 与交易日
SEED_FILE: Path = Path(__file__).resolve().parents[1] / "fixtures" / "seed_20261204.sql"
AS_OF: str = "2026-12-04"
AS_OF_DATE: date = date(2026, 12, 4)
AS_OF_COMPACT: str = "20261204"

# 人为压低的当日最低价（分）：低于 5% 线 4090，用来触发乙类「已定价」决策
PATCHED_LOW_CENTS: int = 4000

# 被压价的持仓代码：rightlong 在种子里持有 1500 股，成本价 4306
CODE: str = "600036"

# 参与「六项不变」比对的四张表
FOUR_TABLES: tuple[str, ...] = ("trade", "holding", "ratchet", "stopcount")


@pytest.fixture()
def case_dir() -> Iterator[Path]:
    """给出一次用例独占的临时目录，用例结束整目录删除。

    功能：
        在 `data/tmp/test_run_commit/` 下建 `<uuid12>` 子目录。目录名必须是一次性
        uuid：两个 pytest 进程同时跑本文件时，固定名会让后起进程删掉先起进程正在
        用的库。**前缀不删**——删 `CASE_ROOT` 会连累别人的目录。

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


def _build_seed(db_path: Path, patch_low: bool) -> None:
    """建库、跑生产迁移、灌种子；`patch_low` 为真时压低 600036 的最低价。

    功能：
        复用生产 `db.connect` / `db.apply_migrations`，测试不重复实现 DDL。

    参数：
        db_path: 目标库路径（父目录须已存在）。
        patch_low: 是否构造乙类触发条件。

    返回：无。
    异常：迁移或种子失败即抛出；补丁未命中一行也抛出（前提不符不许静默通过）。
    副作用：创建库文件与 `-wal`/`-shm`，写入种子与补丁。
    """
    conn = db.connect(str(db_path))
    try:
        db.apply_migrations(conn, config.MIGRATIONS_DIR)
        conn.executescript(SEED_FILE.read_text(encoding="utf-8"))
        conn.commit()
        if patch_low:
            cursor = conn.execute(
                "UPDATE bar SET low_cents = ? WHERE code = ? AND trade_date = ?",
                (PATCHED_LOW_CENTS, CODE, AS_OF),
            )
            if cursor.rowcount != 1:
                raise AssertionError(
                    f"补丁未命中：{CODE} {AS_OF} 应有且仅有一根 bar，实际 {cursor.rowcount} 行"
                )
            conn.commit()
    finally:
        conn.close()


def _snapshot(db_path: Path) -> dict[str, object]:
    """取「四表行数 + 三账户现金」的六项快照。

    功能：作为「写了没写」的客观判据，不依赖任何内存态。

    参数：db_path: 库路径。

    返回：`{"tables": {表名: 行数}, "cash": {账户: 分}}`。

    异常：表不存在时抛出（迁移没跑），不吞。
    副作用：只读。
    """
    conn = sqlite3.connect(str(db_path))
    try:
        tables = {
            name: int(conn.execute(f"SELECT count(*) FROM {name}").fetchone()[0])
            for name in FOUR_TABLES
        }
        cash = {
            str(row[0]): int(row[1])
            for row in conn.execute("SELECT id, cash_cents FROM account").fetchall()
        }
    finally:
        conn.close()
    return {"tables": tables, "cash": cash}


def _stage(db_path: Path, out_dir: Path, commit: bool) -> runner._Outcome:
    """以给定 `commit` 取值跑一次阶段 4。

    功能：
        直接转调生产 `_stage_traders`，不模拟它的内部逻辑；`args` 用
        `Namespace` 造，键集与 CLI 解析结果一致（`db`/`commit`/`json_output`）。

    参数：
        db_path: 库路径。
        out_dir: 产物目录。
        commit: 是否落库。

    返回：该次运行的结果载体。

    异常：阶段内部异常原样抛出（失败路径由 `outcome` 承载，不该抛）。
    副作用：写进度文件与三份载荷；`commit` 为真时写库。
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    args = argparse.Namespace(db=str(db_path), commit=commit, json_output=True)
    outcome = runner._Outcome()
    progress = runner.RunProgress(out_dir, AS_OF)
    ok = runner._stage_traders(
        progress, outcome, args, AS_OF_DATE, AS_OF, AS_OF_COMPACT, out_dir
    )
    assert ok is True, "三位交易员应当全部通过（种子数据齐备）"
    return outcome


def test_run_commit_flag_defaults_false() -> None:
    """`run --commit` 必须在 help 里可见且缺省 false（契约 §9.0.2）。

    功能：
        解析 `run 2026-12-04` 不带开关，断言 `commit is False`；带开关断言 True。
        另断言 help 文案写明「默认 false」（防误操作要求）。

    参数：无。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：无（只解析参数）。
    """
    parser = build_parser()
    without = parser.parse_args(["run", AS_OF])
    with_flag = parser.parse_args(["run", AS_OF, "--commit"])
    assert without.commit is False
    assert with_flag.commit is True
    run_actions = (
        cast("Any", parser._subparsers)._group_actions[0].choices["run"]._actions
    )
    commit_action = next(action for action in run_actions if action.dest == "commit")
    assert "默认 false" in commit_action.help


def test_commit_off_writes_nothing(case_dir: Path) -> None:
    """不给 `--commit`：六项逐项不变，`commit` 块为 `enabled=false`（契约 §9.0.2 可观测 ③）。

    功能：
        先造出乙类触发条件（真有可落库的决策），再以 `commit=False` 跑阶段 4，
        断言四表行数与三账户现金全部不变、且结果载体里没有落库汇总。

    参数：case_dir: 用例临时目录。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库、写产物；只读库。
    """
    db_path = case_dir / "off.db"
    _build_seed(db_path, patch_low=True)
    before = _snapshot(db_path)

    outcome = _stage(db_path, case_dir / "out", commit=False)

    assert _snapshot(db_path) == before
    assert outcome.commit is None
    assert runner._commit_result(outcome) == {"enabled": False}


def test_commit_on_writes_trade_and_shrinks_holding(case_dir: Path) -> None:
    """`--commit`：trade 增一行、持仓清仓减一行、现金回补（契约 §9.0.2 可观测 ②）。

    功能：
        补丁行情让 600036 命中 5% 线（持仓 1500 股全部卖出），断言：
        `trade` 行数 +1、`holding` 行数 -1、该账户现金增加恰为成交净得、
        `--json` 的 `commit` 块里四表增量与 `receipts.insert == 1` 自洽。

    参数：case_dir: 用例临时目录。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库、写产物与落库四表。
    """
    db_path = case_dir / "on.db"
    _build_seed(db_path, patch_low=True)
    before = _snapshot(db_path)

    outcome = _stage(db_path, case_dir / "out", commit=True)
    after = _snapshot(db_path)

    before_tables = before["tables"]
    after_tables = after["tables"]
    assert isinstance(before_tables, dict) and isinstance(after_tables, dict)
    assert after_tables["trade"] - before_tables["trade"] == 1
    assert after_tables["holding"] - before_tables["holding"] == -1
    # 清仓会删掉该票的棘轮与三线计数（契约 §5.2），故两条都应为负
    assert after_tables["ratchet"] - before_tables["ratchet"] < 0
    assert after_tables["stopcount"] - before_tables["stopcount"] < 0

    before_cash = before["cash"]
    after_cash = after["cash"]
    assert isinstance(before_cash, dict) and isinstance(after_cash, dict)
    cash_delta = after_cash["rightlong"] - before_cash["rightlong"]
    assert cash_delta > 0, "卖出应回补现金"

    commit = runner._commit_result(outcome)
    assert commit["enabled"] is True
    assert commit["tables"]["trade"] == 1
    assert commit["tables"]["holding"] == -1
    assert commit["cash_cents"] == cash_delta
    assert commit["receipts"]["insert"] == 1
    assert commit["receipts"]["skip"] == 0


def test_commit_rerun_is_idempotent(case_dir: Path) -> None:
    """同日同决策重跑 `--commit`：只 skip，不产生第二行（契约 §9.0.2 幂等）。

    功能：
        连跑两次带 `--commit` 的阶段 4，断言第二次四表与现金不再变化、
        `receipts.insert == 0`。

    参数：case_dir: 用例临时目录。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库、写产物与落库四表。
    """
    db_path = case_dir / "rerun.db"
    _build_seed(db_path, patch_low=True)

    _stage(db_path, case_dir / "out1", commit=True)
    after_first = _snapshot(db_path)
    outcome = _stage(db_path, case_dir / "out2", commit=True)
    after_second = _snapshot(db_path)

    assert after_second == after_first
    commit = runner._commit_result(outcome)
    assert commit["tables"] == {name: 0 for name in runner.COMMIT_TABLE_NAMES}
    assert commit["cash_cents"] == 0
    assert commit["receipts"]["insert"] == 0


def test_commit_off_without_priced_decision_is_noop(case_dir: Path) -> None:
    """无已定价决策时（种子原样）：开与关都是零写入。

    功能：
        不压价跑 `--commit`，断言四表与现金不变、`commit` 块各增量全零——
        证明「开了但没东西可落」不会被误报成写了行。

    参数：case_dir: 用例临时目录。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库、写产物；只读库。
    """
    db_path = case_dir / "noop.db"
    _build_seed(db_path, patch_low=False)
    before = _snapshot(db_path)

    outcome = _stage(db_path, case_dir / "out", commit=True)

    assert _snapshot(db_path) == before
    commit = runner._commit_result(outcome)
    assert commit["enabled"] is True
    assert commit["tables"] == {name: 0 for name in runner.COMMIT_TABLE_NAMES}
    assert commit["cash_cents"] == 0
    assert commit["receipts"] == {"insert": 0, "skip": 0}


def test_commit_failure_fails_stage_and_keeps_partial_totals(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """落库失败：阶段 4 记 FAIL、退出码 2、下游不跑，已提交的账户仍如实上报。

    功能：
        让第二位交易员的落库抛 `GateFailure`（第一位已提交），断言：
        ① 阶段 4 记 `FAIL`、`error.code = gate_failure`、退出码 2；
        ② 后续两位不再跑（载荷只有一位）；
        ③ `commit` 块报的是「已经写进去的那部分」而不是零——不回滚别人的事务，
           也不假装什么都没发生（契约 §9.0.2 退出码段）。

    参数：
        case_dir: 用例临时目录。
        monkeypatch: pytest 的替换装置。

    返回：无（断言）。

    异常：断言失败即 AssertionError。

    副作用：建库；第一位交易员的落库真写入四表。
    """
    db_path = case_dir / "fail.db"
    _build_seed(db_path, patch_low=True)
    real = runner._commit_one_trader
    calls = {"count": 0}

    def failing(conn: Any, account: Any, payload: dict[str, Any], *rest: Any) -> Any:
        """第二位交易员的落库替身：直接抛门禁失败。"""
        calls["count"] += 1
        if calls["count"] == 2:
            raise GateFailure("第二位交易员落库失败（用例构造）")
        return real(conn, account, payload, *rest)

    monkeypatch.setattr(runner, "_commit_one_trader", failing)

    out_dir = case_dir / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    args = argparse.Namespace(db=str(db_path), commit=True, json_output=True)
    progress = runner.RunProgress(out_dir, AS_OF)
    outcome = runner._Outcome()
    ok = runner._stage_traders(
        progress, outcome, args, AS_OF_DATE, AS_OF, AS_OF_COMPACT, out_dir
    )

    assert ok is False
    assert outcome.failed_stage == runner.STAGE_TRADERS
    assert outcome.failed_code == "gate_failure"
    assert outcome.failed_exit_code == 2
    assert len(outcome.trader_payloads) == 1, "第二位失败后不该继续跑第三位"
    commit = runner._commit_result(outcome)
    assert commit["enabled"] is True
    assert commit["tables"]["trade"] == 1, "第一位已提交的部分要如实上报"


def test_json_result_carries_commit_block() -> None:
    """`--json` 结果对象必须带 `commit` 键：关时 `{"enabled": false}`。

    功能：
        直接调 `_result_payload` 两次（载体无 commit / 有 commit），断言该键存在
        且两态取值符合契约 §9.0.2 可观测项 ②。

    参数：无。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：无（不落盘，只组内存字典）。
    """
    tmp_root = CASE_ROOT / uuid.uuid4().hex[:12]
    tmp_root.mkdir(parents=True, exist_ok=True)
    try:
        progress = runner.RunProgress(tmp_root, AS_OF)
        outcome = runner._Outcome()
        off = runner._result_payload(progress, outcome, tmp_root, 0.5, 0)
        assert off["commit"] == {"enabled": False}
        outcome.commit = {
            "enabled": True,
            "tables": {"trade": 1, "holding": -1, "ratchet": -1, "stopcount": -3},
            "cash_cents": 6130091,
            "receipts": {"insert": 1, "skip": 0},
        }
        on = runner._result_payload(progress, outcome, tmp_root, 0.5, 0)
        assert on["commit"]["enabled"] is True
        assert on["commit"]["tables"]["trade"] == 1
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
