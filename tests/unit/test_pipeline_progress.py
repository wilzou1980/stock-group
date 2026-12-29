"""`run` 首版进度一致性回归（W254，契约 §9.1）。

功能：
    钉住 W252 验收发现的毫秒级观察项：`run_pipeline` 取锁后写出的第一版
    `run_progress.json` 里，`current_stage="采集行情"` 时该项 `stages[0].status`
    必须是 `RUNNING`、其余七项 `PENDING`（契约 §9.1「overall_status=RUNNING」
    一行括号内的口径）。同时逐版检查「`current_stage` 非 null ⇒ 对应阶段是
    `RUNNING`；`current_stage` 为 null ⇒ 没有任何 `RUNNING`」这条不变量。

参数：无（模块级只有常量）。

返回：无。

异常：断言失败即 `AssertionError`。

副作用：在仓库 `data/tmp/test_pipeline_progress/<uuid>` 下建临时产物目录，
        用例结束删除该子目录（不删根，避免并发用例互删）；不碰生产库与生产
        `data/outputs/`、`data/collect/`。
"""

from __future__ import annotations

import argparse
import copy
import json
import shutil
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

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
    RunProgress,
)

# 临时用例根：放仓库 data/tmp 下（已 gitignore），避开系统临时区 ACL 限制
CASE_ROOT: Path = (
    Path(__file__).resolve().parents[2] / "data" / "tmp" / "test_pipeline_progress"
)

# 跑批日与紧凑形式
AS_OF: date = date(2026, 12, 4)
COMPACT: str = "20261204"

# 契约 §9.1 的八阶段名，逐字照抄（不从被测常量读取，防改名后用例跟着绿；
# W282 照契约新阶段表补了「派生层生产」「派生层灌库」，去掉了「邮件」）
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

# 契约 §9.1 要求的首版形态：当前阶段是采集行情，动作摘要是采集动作
FIRST_STAGE_MESSAGE: str = "抓全池前复权日K与当日快照"


@pytest.fixture
def sandbox(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """把 CLI 落点全部改到临时目录，并让出参带上当日产物目录。

    参数：
        monkeypatch: pytest 补丁器，用于改 `config` 的三个落点。

    返回：SimpleNamespace（root/out_dir/tmp_dir/db）。

    异常：无。

    副作用：建临时根目录；用例结束递归删除本用例子目录。
    """
    case_dir = CASE_ROOT / uuid.uuid4().hex[:12]
    case_dir.mkdir(parents=True, exist_ok=False)
    out_root = case_dir / "outputs"
    tmp_dir = case_dir / "tmp"
    db_path = case_dir / "offline.db"
    monkeypatch.setattr(config, "OUTPUTS_DIR", out_root)
    monkeypatch.setattr(config, "TMP_DIR", tmp_dir)
    monkeypatch.setattr(config, "DB_PATH", db_path)
    try:
        yield SimpleNamespace(
            root=case_dir,
            out_dir=out_root / COMPACT,
            tmp_dir=tmp_dir,
            db=str(db_path),
        )
    finally:
        shutil.rmtree(case_dir, ignore_errors=True)


def _args(sandbox: SimpleNamespace) -> argparse.Namespace:
    """造 `run_pipeline` 的入参命名空间（不发送邮件、不强制、非 --json）。

    参数：
        sandbox: 临时沙盒。

    返回：argparse.Namespace。

    异常：无。

    副作用：无。
    """
    return argparse.Namespace(
        as_of=AS_OF,
        send_mail=False,
        force=False,
        db=sandbox.db,
        json_output=False,
    )


def _stage_stub(name: str, *, begin: bool) -> Any:
    """造一个只推进进度、不跑业务短替身。

    参数：
        name: 阶段名。
        begin: 是否在替身里调 `begin`；采集阶段传 False（首版 begin 已由
            `run_pipeline` 完成，替身只做 `end`，与修复后的真实 `_stage_collect`
            同构）。

    返回：阶段替身函数。

    异常：无。

    副作用：写进度文件。
    """

    def stub(progress: Any, outcome: Any, *_a: Any, **_kw: Any) -> bool:
        if begin:
            progress.begin(name, f"stub {name} begin")
        progress.end(name, "OK", f"stub {name} ok")
        outcome.messages[name] = f"stub {name} ok"
        return True

    return stub


def _recheck_stub(progress: Any, outcome: Any, *_a: Any, **_kw: Any) -> bool:
    """阶段 6 后复核的替身：照真实路径用 amend 改结论。

    参数：
        progress: 进度对象。
        outcome: 结果载体。
        *_a 与其他关键字参数: 忽略的额外位置/关键字参数。

    返回：恒 True。

    异常：无。

    副作用：写进度文件。
    """
    progress.amend(STAGE_GATES, "OK", "stub recheck ok")
    outcome.messages[STAGE_GATES] = "stub recheck ok"
    return True


def _install_stubs(monkeypatch: pytest.MonkeyPatch) -> None:
    """把八个业务阶段与复核换成短替身（W282 起含派生层生产、派生层灌库两步）。

    参数：
        monkeypatch: pytest 补丁器。

    返回：无。

    异常：无。

    副作用：替换 runner 模块内阶段函数。
    """
    plan: tuple[tuple[str, str], ...] = (
        ("_stage_hubbuild", STAGE_HUBBUILD),
        ("_stage_ingest_hub", STAGE_INGEST_HUB),
        ("_stage_check", STAGE_CHECK),
        ("_stage_screen", STAGE_SCREEN),
        ("_stage_traders", STAGE_TRADERS),
        ("_stage_gates", STAGE_GATES),
        ("_stage_report", STAGE_REPORT),
    )
    # 采集阶段替身不调 begin：首版 begin 已由 run_pipeline 在取锁后写好
    monkeypatch.setattr(
        runner, "_stage_collect", _stage_stub(STAGE_COLLECT, begin=False)
    )
    for fn_name, stage in plan:
        monkeypatch.setattr(runner, fn_name, _stage_stub(stage, begin=True))
    monkeypatch.setattr(runner, "_stage_gates_recheck", _recheck_stub)


class _RecordingProgress(RunProgress):
    """`flush` 时把内存状态深拷贝记进列表的进度子类，供逐版比对。"""

    # 每版状态的深拷贝快照（类属性由工厂按用例实例化后写入）
    versions: ClassVar[list[dict[str, Any]]] = []

    def flush(self) -> Path:
        """记录当前内存状态（深拷贝），再走父类真实原子落盘。

        参数：无。

        返回：父类 flush 写出的目标路径。

        异常：`OSError`: 同父类。

        副作用：向 `versions` 追加一份快照；写 `.tmp` 与目标文件。
        """
        self.versions.append(copy.deepcopy(self.state))
        return super().flush()


def _make_recording_progress() -> tuple[type[RunProgress], list[dict[str, Any]]]:
    """造一个带独立快照列表的 RecordingProgress 子类。

    参数：无。

    返回：`(子类, 快照列表)`。

    异常：无。

    副作用：无。
    """
    snapshots: list[dict[str, Any]] = []

    class Recorder(_RecordingProgress):
        versions: ClassVar[list[dict[str, Any]]] = snapshots

    return Recorder, snapshots


def _assert_consistent(version: dict[str, Any], index: int) -> None:
    """断言单个版本满足「current_stage 与阶段 RUNNING 状态一一对应」。

    参数：
        version: 某一版进度的内存快照。
        index: 从 0 起的版本序号（报错信息用）。

    返回：无。

    异常：断言失败即 AssertionError。

    副作用：无。
    """
    by_name = {item["name"]: item for item in version["stages"]}
    running = [
        item["name"] for item in version["stages"] if item["status"] == "RUNNING"
    ]
    current = version["current_stage"]
    assert len(running) <= 1, f"第 {index + 1} 版有多个 RUNNING 阶段：{running}"
    if current is None:
        assert running == [], (
            f"第 {index + 1} 版 current_stage=null 但仍有 RUNNING：{running}"
        )
        return
    assert current in by_name, (
        f"第 {index + 1} 版 current_stage={current} 不是八阶段之一"
    )
    assert by_name[current]["status"] == "RUNNING", (
        f"第 {index + 1} 版 current_stage={current} 但该项状态为 "
        f"{by_name[current]['status']}（应为 RUNNING）"
    )
    assert running == [current], (
        f"第 {index + 1} 版 RUNNING 列表 {running} 与 current_stage={current} 不一致"
    )


def test_first_progress_version_marks_current_stage_running(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """W254：取锁后写出的首版进度里 `current_stage="采集行情"` 且该项 RUNNING，其余六项 PENDING。

    功能：
        复现 W252 观察项的路径：装上六个阶段短替身，跑完整 `run_pipeline`，取
        第一次落盘的内存快照逐字段断言。修复前该快照 `stages[0].status` 为
        `PENDING`，本用例会红。

    参数：
        sandbox: 临时沙盒。
        monkeypatch: pytest 补丁器。

    返回：无。

    异常：断言失败即 AssertionError。

    副作用：写临时产物目录（用例结束删除）。
    """
    _install_stubs(monkeypatch)
    recorder, versions = _make_recording_progress()
    monkeypatch.setattr(runner, "RunProgress", recorder)

    code = runner.run_pipeline(_args(sandbox))

    assert code == 0, f"替身跑完整轮应退 0，实得 {code}"
    assert versions, "整轮没有写过进度"
    first = versions[0]
    assert first["overall_status"] == "RUNNING"
    assert first["current_stage"] == STAGE_COLLECT
    assert first["as_of"] == "2026-12-04"
    assert first["tz"] == "UTC"
    assert isinstance(first["pid"], int) and first["pid"] > 0
    assert first["finished_at"] is None
    assert first["exit_code"] is None
    assert first["error"] is None
    assert [item["name"] for item in first["stages"]] == list(CONTRACT_STAGE_NAMES)
    first_stage = first["stages"][0]
    assert first_stage["status"] == "RUNNING", (
        f"首版 current_stage=采集行情 但该项 status={first_stage['status']}，契约 §9.1 要求 RUNNING"
    )
    assert first_stage["started_at"] is not None, "RUNNING 阶段缺 started_at"
    assert first_stage["finished_at"] is None
    assert first_stage["elapsed_sec"] is None
    assert first_stage["message"] == FIRST_STAGE_MESSAGE, (
        f"首版采集阶段 message 应为当前动作，实得 {first_stage['message']!r}"
    )
    for item in first["stages"][1:]:
        assert item["status"] == "PENDING", (
            f"首版 {item['name']} 应为 PENDING，实得 {item['status']}"
        )
        assert item["started_at"] is None
        assert item["finished_at"] is None
        assert item["elapsed_sec"] is None
    # 落盘文件此刻已是后续版本（最终 SUCCESS），与快照分开：这里只确认文件确实写过
    written = json.loads(
        (sandbox.out_dir / PROGRESS_FILE_NAME).read_text(encoding="utf-8")
    )
    assert written["overall_status"] == "SUCCESS"


def test_every_written_version_keeps_current_stage_consistent(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """W254：逐版断言 current_stage 与 RUNNING 状态一一对应，最终版 SUCCESS 且 current_stage=null。

    功能：
        记录整轮每一次 `flush` 的内存快照，对每一版跑同一条不变量：
        current_stage 非 null ⇒ 该项为 RUNNING 且它是唯一 RUNNING；
        current_stage 为 null ⇒ 没有任何 RUNNING。另验首版 `updated_at` 等于
        `started_at` 形态合法（UTC TEXT 19 字符），末尾成功态字段未变。

    参数：
        sandbox: 临时沙盒。
        monkeypatch: pytest 补丁器。

    返回：无。

    异常：断言失败即 AssertionError。

    副作用：写临时产物目录（用例结束删除）。
    """
    _install_stubs(monkeypatch)
    recorder, versions = _make_recording_progress()
    monkeypatch.setattr(runner, "RunProgress", recorder)

    code = runner.run_pipeline(_args(sandbox))

    assert code == 0, f"替身跑完整轮应退 0，实得 {code}"
    assert len(versions) >= 8, f"每次 begin/end 都应落盘，实得仅 {len(versions)} 版"
    for index, version in enumerate(versions):
        _assert_consistent(version, index)
    first = versions[0]
    assert (
        len(first["started_at"]) == 19
        and first["started_at"][4] == "-"
        and first["started_at"][10] == " "
    )
    assert (
        len(first["updated_at"]) == 19
        and first["updated_at"][4] == "-"
        and first["updated_at"][10] == " "
    )
    last = versions[-1]
    assert last["overall_status"] == "SUCCESS"
    assert last["current_stage"] is None
    assert last["exit_code"] == 0
    assert last["error"] is None
    assert last["finished_at"] is not None
    statuses = {item["name"]: item["status"] for item in last["stages"]}
    assert statuses[STAGE_COLLECT] == "OK"
    assert statuses[STAGE_GATES] == "OK"
    assert statuses[STAGE_HUBBUILD] == "OK"
    assert statuses[STAGE_INGEST_HUB] == "OK"
    assert "邮件" not in statuses, "邮件阶段已移出 run 编排，不得再出现在进度里"
    assert all(st in ("OK", "SKIP") for st in statuses.values())
    assert all(item["name"] in STAGE_NAMES for item in last["stages"])
