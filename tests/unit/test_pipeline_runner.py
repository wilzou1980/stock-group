"""pipeline/runner.py 行为回归：取锁、当日完成、阶段推进与失败传播。

功能：
    把 W184（docs/测试/_回执_20261212_W184.md）用一次性脚本验过的 K 判据
    固化成可重复运行的 pytest 用例。此前仓库只有 test_contract_surface.py 的
    「模块可导入」检查，runner 的取锁/推进/退码全无自动回归保护。

    隔离：monkeypatch config.OUTPUTS_DIR / TMP_DIR / DB_PATH 到 tmp_path，
    并把八个阶段全换成短替身（采集真跑要 400~900 秒；W282 起另两个派生层阶段
    也换成替身，防真跑 build-hub / ingest-hub 的 12 份产物），绝不碰
    data/stockgroup.db。

依据：specs/001-stockgroup-pipeline/contracts/cli-contracts.md 命令 9 与 §9.1
      （八阶段名、取锁失败一个字节都不写、下游记 PENDING 不记 SKIP、--json 单行）。
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from stockgroup import config
from stockgroup.pipeline import runner
from stockgroup.pipeline.progress import (
    PROGRESS_FILE_NAME,
    STAGE_CHECK,
    STAGE_COLLECT,
    STAGE_GATES,
    STAGE_HUBBUILD,
    STAGE_INGEST_HUB,
    STAGE_NAMES,
    STAGE_REPORT,
    STAGE_SCREEN,
    STAGE_TRADERS,
)

AS_OF = date(2026, 12, 4)
COMPACT = "20261204"

# 契约 cli-contracts.md §9.1 的八阶段名，逐字照抄、顺序即执行顺序。
# 这是判据本身，不从被测代码读取，避免被测代码改名后用例跟着绿。
# W282：2026-12-29 21:33 拍板把邮件阶段移出 run，并接入派生层两阶段。
CONTRACT_STAGE_NAMES: tuple[str, ...] = (
    "采集行情",
    "派生层生产",
    "派生层灌库",
    "数据门禁",
    "选股",
    "交易员决策",
    "全轮校验",
    "报告",
)


@pytest.fixture
def sandbox(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """把 CLI 的三个落点全部改到 tmp_path，杜绝触碰生产库与生产产物目录。"""
    out_root = tmp_path / "outputs"
    tmp_dir = tmp_path / "tmp"
    db_path = tmp_path / "offline.db"
    monkeypatch.setattr(config, "OUTPUTS_DIR", out_root)
    monkeypatch.setattr(config, "TMP_DIR", tmp_dir)
    monkeypatch.setattr(config, "DB_PATH", db_path)
    return SimpleNamespace(
        root=tmp_path,
        out_dir=out_root / COMPACT,
        tmp_dir=tmp_dir,
        db=str(db_path),
    )


def _args(
    sandbox: SimpleNamespace,
    *,
    force: bool = False,
    json_output: bool = False,
    send_mail: bool = False,
) -> argparse.Namespace:
    """造 run_pipeline 的入参命名空间，db 指向 sandbox 内的离线路径。"""
    return argparse.Namespace(
        as_of=AS_OF,
        send_mail=send_mail,
        force=force,
        db=sandbox.db,
        json_output=json_output,
    )


def _ok_stage(name: str) -> Callable[..., bool]:
    """造一个只推进度的阶段替身，不执行任何真实阶段业务。"""

    def stub(progress: Any, outcome: Any, *_a: Any, **_kw: Any) -> bool:
        progress.begin(name, f"stub {name} begin")
        progress.end(name, "OK", f"stub {name} ok")
        outcome.messages[name] = f"stub {name} ok"
        return True

    return stub


def _recheck_stub(progress: Any, outcome: Any, *_a: Any, **_kw: Any) -> bool:
    """阶段 6 后复核的替身：真实实现用 amend() 改结论，这里照同样路径推进。"""
    progress.amend(STAGE_GATES, "OK", "stub recheck ok")
    outcome.messages[STAGE_GATES] = "stub recheck ok"
    return True


def _install_ok_stages(
    monkeypatch: pytest.MonkeyPatch, *, stub_hub: bool = True
) -> None:
    """把八个阶段与复核换成短替身。

    参数：
        monkeypatch: pytest 补丁器。
        stub_hub: 是否也把派生层生产、派生层灌库两阶段换掉；传 False 时这两项
            跑真实实现（在 hub=legacy 下验 SKIP 态）。

    返回：无。

    异常：无。

    副作用：替换 runner 模块内阶段函数。
    """
    pairs: list[tuple[str, str]] = [
        ("_stage_collect", STAGE_COLLECT),
        ("_stage_check", STAGE_CHECK),
        ("_stage_screen", STAGE_SCREEN),
        ("_stage_traders", STAGE_TRADERS),
        ("_stage_gates", STAGE_GATES),
        ("_stage_report", STAGE_REPORT),
    ]
    if stub_hub:
        pairs.extend(
            [
                ("_stage_hubbuild", STAGE_HUBBUILD),
                ("_stage_ingest_hub", STAGE_INGEST_HUB),
            ]
        )
    for fn_name, stage in pairs:
        monkeypatch.setattr(runner, fn_name, _ok_stage(stage))
    monkeypatch.setattr(runner, "_stage_gates_recheck", _recheck_stub)


def _read_progress(sandbox: SimpleNamespace) -> dict[str, Any]:
    """读落盘的进度 JSON，文件不存在时直接抛错，不放宽断言。"""
    return json.loads(
        (sandbox.out_dir / PROGRESS_FILE_NAME).read_text(encoding="utf-8")
    )


def _flag_path(sandbox: SimpleNamespace) -> Path:
    return sandbox.tmp_dir / runner.SKIP_FLAG_TEMPLATE.format(compact=COMPACT)


# ---------------------------------------------------------------- A: 取锁与当日完成


def test_skip_flag_blocks_without_force(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """A-1：当日 skip flag 存在且未给 --force → 退 1，不写进度、不删 flag、不取锁。"""
    sandbox.tmp_dir.mkdir(parents=True, exist_ok=True)
    flag = _flag_path(sandbox)
    flag.write_text("seed flag\n", encoding="utf-8")
    before = flag.read_bytes()

    code = runner.run_pipeline(_args(sandbox, force=False))

    assert code == 1, f"期望退 1（当日已完成），实得 {code}"
    assert flag.read_bytes() == before, "flag 被改动或删除"
    assert not sandbox.out_dir.exists(), "取锁前应返回，不应创建产物目录"
    assert "当日已完成" in capsys.readouterr().err


def test_force_bypasses_skip_flag(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A-2：给 --force → 越过 flag 检查，真正跑完阶段并写进度（退 0，不是退 1）。"""
    _install_ok_stages(monkeypatch)
    sandbox.tmp_dir.mkdir(parents=True, exist_ok=True)
    flag = _flag_path(sandbox)
    flag.write_text("seed flag\n", encoding="utf-8")

    code = runner.run_pipeline(_args(sandbox, force=True))

    assert code == 0, f"--force 后应跑通退 0，实得 {code}"
    progress = _read_progress(sandbox)
    assert progress["overall_status"] == "SUCCESS", "进度文件未写，说明没越过 flag 检查"
    assert progress["exit_code"] == 0
    assert flag.is_file(), "成功路径应重写 flag"
    assert "seed flag" not in flag.read_text(encoding="utf-8"), "flag 未被当日结果覆盖"


def test_lock_contention_writes_nothing(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """A-3：预置 .lock → 退 2，产物目录里一个对象都不新增/变更。"""
    sandbox.out_dir.mkdir(parents=True, exist_ok=True)
    lock = sandbox.out_dir / runner.LOCK_FILE_NAME
    seed = b"pid=99999999 at=2026-12-13T00:00:00\n"
    lock.write_bytes(seed)

    code = runner.run_pipeline(_args(sandbox))

    assert code == 2, f"期望退 2（取锁失败），实得 {code}"
    assert sorted(p.name for p in sandbox.out_dir.iterdir()) == [
        runner.LOCK_FILE_NAME
    ], "取锁失败后不应新增任何文件"
    assert lock.read_bytes() == seed, "预置的 .lock 被改动"
    assert not (sandbox.out_dir / PROGRESS_FILE_NAME).exists(), "取锁失败竟写了进度文件"
    assert not (sandbox.out_dir / runner.FAILED_FILE_NAME).exists(), (
        "取锁失败竟写了 FAILED.json"
    )
    assert "取锁失败" in capsys.readouterr().err


def test_success_releases_lock_and_writes_flag(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A-4：成功路径 → .lock 被删除、skip flag 被写、进度 SUCCESS。"""
    _install_ok_stages(monkeypatch)

    code = runner.run_pipeline(_args(sandbox))

    assert code == 0, f"期望退 0，实得 {code}"
    assert not (sandbox.out_dir / runner.LOCK_FILE_NAME).exists(), ".lock 未释放"
    assert _flag_path(sandbox).is_file(), "skip flag 未写"
    progress = _read_progress(sandbox)
    assert progress["overall_status"] == "SUCCESS"
    assert progress["error"] is None


# ------------------------------------------------------- B: 阶段推进与失败传播


def test_midstage_failure_leaves_downstream_pending_and_writes_failed_json(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B-1：数据门禁失败 → 该阶段 FAIL、下游 4 项 PENDING（不是 SKIP）、FAILED.json 八字段齐。"""
    _install_ok_stages(monkeypatch)

    def fail_check(progress: Any, outcome: Any, *_a: Any, **_kw: Any) -> bool:
        progress.begin(STAGE_CHECK, "stub check begin")
        runner._mark_failure(
            progress, outcome, STAGE_CHECK, "gate_failure", "stub gate fail", 2
        )
        return False

    monkeypatch.setattr(runner, "_stage_check", fail_check)

    code = runner.run_pipeline(_args(sandbox))

    assert code == 2, f"失败阶段退出码应透传 2，实得 {code}"
    progress = _read_progress(sandbox)
    assert progress["overall_status"] == "FAILED"
    assert progress["error"] == {
        "stage": STAGE_CHECK,
        "code": "gate_failure",
        "message": "stub gate fail",
    }
    statuses = {item["name"]: item["status"] for item in progress["stages"]}
    assert statuses[STAGE_COLLECT] == "OK"
    assert statuses[STAGE_HUBBUILD] == "OK"
    assert statuses[STAGE_INGEST_HUB] == "OK"
    assert statuses[STAGE_CHECK] == "FAIL"
    for name in (STAGE_SCREEN, STAGE_TRADERS, STAGE_GATES, STAGE_REPORT):
        assert statuses[name] == "PENDING", (
            f"{name} 应为 PENDING，实得 {statuses[name]}"
        )

    failed = json.loads(
        (sandbox.out_dir / runner.FAILED_FILE_NAME).read_text(encoding="utf-8")
    )
    assert set(failed) == {
        "as_of",
        "tz",
        "stage",
        "code",
        "message",
        "exit_code",
        "failed_at",
        "stages",
    }, f"FAILED.json 八字段不齐，实得 {sorted(failed)}"
    assert failed["stage"] == STAGE_CHECK
    assert failed["code"] == "gate_failure"
    assert failed["exit_code"] == 2
    assert len(failed["stages"]) == 8


def test_json_stdout_is_exactly_one_line_and_human_log_goes_stderr(
    sandbox: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """B-2：--json → stdout 恰好一行合法 JSON，人读摘要走 stderr。"""
    _install_ok_stages(monkeypatch)

    code = runner.run_pipeline(_args(sandbox, json_output=True))
    captured = capsys.readouterr()

    assert code == 0
    lines = captured.out.splitlines()
    assert len(lines) == 1, f"stdout 应恰好一行，实得 {len(lines)} 行：{captured.out!r}"
    payload = json.loads(lines[0])
    assert payload["ok"] is True
    assert payload["exit_code"] == 0
    assert payload["as_of"] == AS_OF.strftime(config.DATE_FORMAT_DASHED)
    assert "[run]" in captured.err, "人读摘要没有改道 stderr"
    assert captured.err.count("[run]") >= 2


def test_stage_names_and_order_match_contract(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B-3：八阶段名与顺序与契约 §9.1 逐字一致（常量层 + 落盘层双验）。"""
    _install_ok_stages(monkeypatch)

    assert STAGE_NAMES == CONTRACT_STAGE_NAMES, "progress 常量与契约阶段名/顺序漂移"
    assert runner.run_pipeline(_args(sandbox)) == 0
    names = tuple(item["name"] for item in _read_progress(sandbox)["stages"])
    assert names == CONTRACT_STAGE_NAMES, f"落盘阶段名/顺序漂移：{names}"


def test_skip_is_independent_state_not_failure(
    sandbox: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """C-2（runner 侧）：hub=legacy 时派生层两阶段记 SKIP，与 FAIL 并列、不算失败。

    2026-12-29 21:33 起邮件阶段已移出 run 编排，SKIP 态改由派生层两阶段在
    hub=legacy 下承载（此时两阶段不换替身，跑真实实现以验 SKIP 文案）。
    """
    switches = tmp_path / "switches.json"
    switches.write_text(
        json.dumps(
            {"default": "program", "modules": {"hub": "legacy"}}, ensure_ascii=False
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "SWITCHES_FILE", switches)
    _install_ok_stages(monkeypatch, stub_hub=False)

    code = runner.run_pipeline(_args(sandbox, send_mail=False))
    captured = capsys.readouterr()
    progress = _read_progress(sandbox)
    statuses = {item["name"]: item["status"] for item in progress["stages"]}

    assert code == 0
    assert statuses[STAGE_HUBBUILD] == "SKIP", (
        f"派生层生产应为 SKIP，实得 {statuses[STAGE_HUBBUILD]}"
    )
    assert statuses[STAGE_INGEST_HUB] == "SKIP", (
        f"派生层灌库应为 SKIP，实得 {statuses[STAGE_INGEST_HUB]}"
    )
    assert "邮件" not in statuses, "邮件阶段已移出 run 编排"
    assert "SKIP" in captured.out, (
        f"非 --json 模式人读日志应走 stdout，实得 {captured!r}"
    )
    assert progress["overall_status"] == "SUCCESS", "SKIP 不应把整轮判失败"
    assert not (sandbox.out_dir / runner.FAILED_FILE_NAME).exists()
    assert _flag_path(sandbox).is_file(), "全 OK/SKIP 应写 skip flag"
