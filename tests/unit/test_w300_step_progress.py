"""W300：`run_progress.json` 步骤内真实计数的回归测试。

功能：
    钉住首页「当前步骤进度条」的数据源口径（需求单 §五 Q-2）：
    ① 未开始阶段带 `progress` 字段且为 0/1；② `begin→set_progress→end/skip`
    后计数落盘；③ `on_progress=None` 时 `fetch_bars`/`collect_all` 行为与旧实现
    一致；④ 采集阶段回调把真实计数写进进度文件，total=应抓只数（个股+ETF+指数）；
    ⑤ 采集回调节流至多每 2 秒写一次且末次必写；⑥ 交易员决策按 3 位真实子项计数。

隔离：临时落点全部在 `data/tmp/test_w300_step_progress/<uuid12>`，用例结束只删
      本用例的 uuid 目录（不删根，避免并发用例互删）；网络与 universe 源一律
      用替身，不碰生产 `data/outputs/`、`data/collect/`、`data/stockgroup.db`。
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
from typing import Any

import pytest

from stockgroup.data import fetch
from stockgroup.data.fetch import CollectStat  # 复用真实统计载体，不重造
from stockgroup.data.fetch_io import UniverseRow
from stockgroup.pipeline import runner
from stockgroup.pipeline.progress import (
    PROGRESS_FILE_NAME,
    STAGE_COLLECT,
    STAGE_HUBBUILD,
    STAGE_INGEST_HUB,
    STAGE_NAMES,
    STAGE_TRADERS,
    RunProgress,
    blank_stage,
)

# 临时用例根：放仓库 data/tmp 下（已 gitignore），避开系统临时区 ACL 限制
CASE_ROOT: Path = (
    Path(__file__).resolve().parents[2] / "data" / "tmp" / "test_w300_step_progress"
)

# 跑批日与两种文本形式
AS_OF_TEXT: str = "2026-12-04"
AS_OF_DATE: date = date(2026, 12, 4)
AS_OF_COMPACT: str = "20261204"

# 假 universe 的 3 只 + 固定 ETF 5 只 + 固定指数 6 只 = 应抓 14 只（异源字面量，不读被测常量）
UNIVERSE_SIZE: int = 3
EXPECTED_COLLECT_TOTAL: int = 14
TRADER_COUNT: int = 3

# 假 universe 的代码（与测试里失败的那只区分开）
UNIVERSE_CODES: tuple[str, ...] = ("600000", "600036", "600519")
# 离线替身里固定失败的那只
FAILING_CODE: str = "600036"


@pytest.fixture
def case_dir() -> Iterator[Path]:
    """给出本用例独占的临时目录，用例结束只删除这个 uuid 目录。

    参数：无。

    返回：已创建的空目录路径。

    异常：目录创建失败即抛出（前置条件不成立，不许 skip）。

    副作用：创建并最终删除 `CASE_ROOT/<uuid12>`。
    """
    directory = CASE_ROOT / uuid.uuid4().hex[:12]
    directory.mkdir(parents=True, exist_ok=True)
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


class _RecordingProgress(RunProgress):
    """`flush` 时把内存状态深拷贝记进 `snapshots` 的进度子类。"""

    # 每次落盘前的一条进度快照（深拷贝，不与后续改动共享）
    snapshots: list[dict[str, Any]]

    def __post_init__(self) -> None:
        """先走父类预置，再初始化本子类的快照列表。

        参数：无。

        返回：无。

        异常：无。

        副作用：无。
        """
        super().__post_init__()
        self.snapshots = []

    def flush(self) -> Path:
        """先记录当前状态的深拷贝，再走父类真实原子落盘。

        参数：无。

        返回：父类 `flush` 写出的目标路径。

        异常：`OSError`: 同父类。

        副作用：向 `snapshots` 追加一份深拷贝；写目标文件。
        """
        self.snapshots.append(copy.deepcopy(self.state))
        return super().flush()


def _stage_of(state: dict[str, Any], name: str) -> dict[str, Any]:
    """从一份进度状态里取出指定阶段的字典。

    参数：
        state: 与 `run_progress.json` 同构的字典。
        name: 阶段名。

    返回：该阶段的字典。

    异常：`StopIteration`（阶段名不存在，属测试前提被破坏）。

    副作用：无。
    """
    return next(item for item in state["stages"] if item["name"] == name)


def _fake_universe() -> list[UniverseRow]:
    """造 3 只最小 universe（只给必填列，供 `load_universe` 替身返回）。

    参数：无。

    返回：`UniverseRow` 列表。

    异常：无。

    副作用：无。
    """
    return [
        UniverseRow(code="600000", name="测试甲", market="sh", board="沪主板", st=0),
        UniverseRow(code="600036", name="测试乙", market="sh", board="沪主板", st=0),
        UniverseRow(code="600519", name="测试丙", market="sh", board="沪主板", st=0),
    ]


def _fake_kline(prefix_code: str) -> list[dict[str, str]]:
    """离线日K替身：带 600036 的代码抛 OSError，其余返回一根固定日K。

    参数：
        prefix_code: 腾讯带前缀代码（如 sh600000）。

    返回：一根 2026-12-04 的日K（字段顺序按 fetch_kline 的键名）。

    异常：`OSError`: 模拟单只抓取失败。

    副作用：无。
    """
    if prefix_code.endswith(FAILING_CODE):
        raise OSError("离线替身：指定这只失败")
    return [
        {
            "day": AS_OF_TEXT,
            "open": "10.0000",
            "high": "10.5000",
            "low": "9.8000",
            "close": "10.2000",
            "vol": "1000",
        }
    ]


def test_blank_stage_has_progress_zero_of_one() -> None:
    """① 八个未开始阶段都带 progress=0/1，六个既有字段与 PENDING 语义不变。

    参数：无。

    返回：无（断言）。

    异常：断言失败即 AssertionError。

    副作用：无。
    """
    for name in STAGE_NAMES:
        stage = blank_stage(name)
        assert stage["progress"] == {"done": 0, "total": 1}, (
            f"{name} 缺 0/1 的 progress"
        )
        assert stage["name"] == name
        assert stage["status"] == "PENDING"
        assert stage["started_at"] is None
        assert stage["finished_at"] is None
        assert stage["elapsed_sec"] is None
        assert stage["message"] == "未开始"


def test_begin_set_progress_end_and_skip_land_on_disk(case_dir: Path) -> None:
    """② begin 写 0/total，set_progress 只改 progress 并落盘，end/skip 做满。

    参数：
        case_dir: 本用例独占的临时目录。

    返回：无（断言）。

    异常：断言失败即 AssertionError。

    副作用：写临时进度文件。
    """
    out_dir = case_dir / "out"
    progress = RunProgress(out_dir, AS_OF_TEXT)
    target = out_dir / PROGRESS_FILE_NAME

    progress.begin(STAGE_TRADERS, "三位交易员决策", total=TRADER_COUNT)
    stage = _stage_of(json.loads(target.read_text(encoding="utf-8")), STAGE_TRADERS)
    assert stage["status"] == "RUNNING"
    assert stage["progress"] == {"done": 0, "total": TRADER_COUNT}
    started_at = stage["started_at"]

    progress.set_progress(STAGE_TRADERS, 1, TRADER_COUNT)
    state = json.loads(target.read_text(encoding="utf-8"))
    stage = _stage_of(state, STAGE_TRADERS)
    assert stage["progress"] == {"done": 1, "total": TRADER_COUNT}
    assert stage["status"] == "RUNNING"
    assert stage["started_at"] == started_at
    assert state["current_stage"] == STAGE_TRADERS

    progress.set_progress(STAGE_TRADERS, 2, TRADER_COUNT)
    progress.end(STAGE_TRADERS, "OK", "三位都完成")
    stage = _stage_of(json.loads(target.read_text(encoding="utf-8")), STAGE_TRADERS)
    assert stage["status"] == "OK"
    assert stage["progress"] == {"done": TRADER_COUNT, "total": TRADER_COUNT}

    # W282：邮件阶段已移出 run 编排，SKIP 态改用派生层两阶段验（hub=legacy 即 SKIP）
    progress.begin(STAGE_HUBBUILD, "生产当日派生层数据")
    progress.skip(STAGE_HUBBUILD, "hub=legacy：跳过派生层生产")
    stage = _stage_of(json.loads(target.read_text(encoding="utf-8")), STAGE_HUBBUILD)
    assert stage["status"] == "SKIP"
    assert stage["progress"] == {"done": 1, "total": 1}

    progress.begin(STAGE_INGEST_HUB, "灌入当日派生层库")
    progress.skip(STAGE_INGEST_HUB, "hub=legacy：跳过派生层灌库")
    stage = _stage_of(json.loads(target.read_text(encoding="utf-8")), STAGE_INGEST_HUB)
    assert stage["status"] == "SKIP"
    assert stage["progress"] == {"done": 1, "total": 1}

    with pytest.raises(ValueError):
        progress.begin(STAGE_HUBBUILD, "非法 total", total=0)
    with pytest.raises(ValueError):
        progress.set_progress(STAGE_TRADERS, TRADER_COUNT + 1, TRADER_COUNT)
    with pytest.raises(TypeError):
        progress.set_progress(STAGE_TRADERS, True, TRADER_COUNT)


def test_fetch_bars_without_callback_matches_callback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """③ 不传回调与传回调的 fetch_bars 结果一致；回调计数为 1..3 且 total=3。

    参数：
        monkeypatch: pytest 补丁器（替换 fetch_kline 为离线替身）。

    返回：无（断言）。

    异常：断言失败即 AssertionError。

    副作用：替换 fetch.fetch_kline（用例结束还原）；不联网。
    """
    monkeypatch.setattr(fetch, "fetch_kline", _fake_kline)
    legacy_results, legacy_failed = fetch.fetch_bars(list(UNIVERSE_CODES), workers=2)
    calls: list[tuple[int, int]] = []
    seen_results, seen_failed = fetch.fetch_bars(
        list(UNIVERSE_CODES),
        workers=2,
        on_progress=lambda done, total: calls.append((done, total)),
    )
    assert seen_results == legacy_results
    assert seen_failed == legacy_failed == [FAILING_CODE]
    assert [done for done, _ in calls] == [1, 2, 3]
    assert {total for _, total in calls} == {len(UNIVERSE_CODES)}


def test_collect_all_relays_cumulative_progress_and_none_keeps_behavior(
    monkeypatch: pytest.MonkeyPatch, case_dir: Path
) -> None:
    """③④ collect_all 三类累计回调到 14/14；不传回调时统计与传回调完全一致。

    参数：
        monkeypatch: pytest 补丁器（替换 universe、日K、快照为离线替身）。
        case_dir: 本用例独占的临时目录。

    返回：无（断言）。

    异常：断言失败即 AssertionError。

    副作用：在 case_dir 下写两份临时落盘产物；不联网。
    """
    monkeypatch.setattr(fetch, "load_universe", _fake_universe)
    monkeypatch.setattr(fetch, "fetch_kline", _fake_kline)
    monkeypatch.setattr(
        fetch,
        "merge_snapshot",
        lambda universe, prefix_of: ({}, CollectStat()),
    )
    legacy = fetch.collect_all(case_dir / "legacy", workers=2)
    calls: list[tuple[int, int]] = []
    seen = fetch.collect_all(
        case_dir / "counted",
        workers=2,
        on_progress=lambda done, total: calls.append((done, total)),
    )
    assert seen == legacy
    assert legacy.stocks == 2
    assert legacy.fail == 1
    assert legacy.etf == 5
    assert legacy.index == 6
    assert [done for done, _ in calls] == list(range(1, EXPECTED_COLLECT_TOTAL + 1))
    assert {total for _, total in calls} == {EXPECTED_COLLECT_TOTAL}
    assert calls[-1] == (EXPECTED_COLLECT_TOTAL, EXPECTED_COLLECT_TOTAL)


def test_collect_stage_writes_real_counts_into_progress_file(
    monkeypatch: pytest.MonkeyPatch, case_dir: Path
) -> None:
    """④ 采集阶段：进度文件 stages[0].progress 的 done 递增，total=应抓只数 14。

    参数：
        monkeypatch: pytest 补丁器（替身 universe、collect_all、cmd_collect 与时钟）。
        case_dir: 本用例独占的临时目录。

    返回：无（断言）。

    异常：断言失败即 AssertionError。

    副作用：写临时进度文件；不联网、不写业务库。
    """
    monkeypatch.setattr(fetch, "load_universe", _fake_universe)
    delivered: dict[str, Any] = {}

    def fake_collect_all(
        out_dir: Any, workers: int = 16, on_progress: Any = None
    ) -> CollectStat:
        """离线替身：接过 hook 注入的回调，按 1..14 逐个上报真实计数。"""
        delivered["on_progress"] = on_progress
        if on_progress is not None:
            for done in range(1, EXPECTED_COLLECT_TOTAL + 1):
                on_progress(done, EXPECTED_COLLECT_TOTAL)
        return CollectStat()

    def fake_cmd_collect(collect_args: argparse.Namespace) -> int:
        """离线替身：像真 cmd_collect 一样经 fetch.collect_all 触发回调。"""
        fetch.collect_all(Path("unused"))
        return 0

    clock = {"next": 0.0}

    def fake_monotonic() -> float:
        """每次调用前进 1.0 秒的时钟替身（令节流边界可判定）。"""
        value = clock["next"]
        clock["next"] += 1.0
        return value

    monkeypatch.setattr(fetch, "collect_all", fake_collect_all)
    monkeypatch.setattr(runner.commands, "cmd_collect", fake_cmd_collect)
    monkeypatch.setattr(runner.time, "monotonic", fake_monotonic)

    out_dir = case_dir / "out"
    progress = _RecordingProgress(out_dir, AS_OF_TEXT)
    outcome = runner._Outcome()
    args = argparse.Namespace(db=str(case_dir / "offline.db"), json_output=False)
    progress.begin(STAGE_COLLECT, "抓全池日K", total=1)

    ok = runner._stage_collect(progress, outcome, args, AS_OF_COMPACT)

    assert ok is True, "离线替身下采集阶段应通过"
    assert delivered.get("on_progress") is not None, "hook 没把回调注入 collect_all"
    assert fetch.collect_all is fake_collect_all, "阶段结束后 hook 必须还原 collect_all"
    state = json.loads((out_dir / PROGRESS_FILE_NAME).read_text(encoding="utf-8"))
    stage = _stage_of(state, STAGE_COLLECT)
    assert stage["status"] == "OK"
    assert stage["progress"] == {
        "done": EXPECTED_COLLECT_TOTAL,
        "total": EXPECTED_COLLECT_TOTAL,
    }

    written = [
        _stage_of(snap, STAGE_COLLECT)["progress"] for snap in progress.snapshots
    ]
    assert written[0] == {"done": 0, "total": 1}, "run_pipeline 的 begin 缺省应是 0/1"
    assert written[1] == {"done": 0, "total": EXPECTED_COLLECT_TOTAL}
    sink_writes = written[2:-1]
    # 时钟每回调前进 1 秒：节流阈值 2 秒 → 放行 at 0,2,4,...→ done=1,3,5,7,9,11,13，末次 14 必写
    assert [item["done"] for item in sink_writes] == [1, 3, 5, 7, 9, 11, 13, 14]
    assert {item["total"] for item in sink_writes} == {EXPECTED_COLLECT_TOTAL}
    assert written[-1] == {
        "done": EXPECTED_COLLECT_TOTAL,
        "total": EXPECTED_COLLECT_TOTAL,
    }


class _ProgressSpy(RunProgress):
    """只记录放行后的 set_progress 调用、不落盘的替身（节流用例专用）。"""

    calls: list[tuple[str, int, int]]

    def __init__(self) -> None:
        """不调父类构造：本替身不需要真实进度文件。

        参数：无。

        返回：无。

        异常：无。

        副作用：无。
        """
        self.calls = []

    def set_progress(self, stage_name: str, done: int, total: int) -> None:
        """记录一次放行的计数写入。

        参数：
            stage_name: 阶段名。
            done: 已完成数。
            total: 总数。

        返回：无。

        异常：无。

        副作用：追加到 `calls`。
        """
        self.calls.append((stage_name, done, total))


def test_collect_sink_writes_at_most_once_per_two_seconds_and_always_last(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """⑤ 节流：首次必写、间隔不足 2 秒跳过、满 2 秒写、末次 done==total 必写。

    参数：
        monkeypatch: pytest 补丁器（替换 runner.time.monotonic 为可控时钟）。

    返回：无（断言）。

    异常：断言失败即 AssertionError。

    副作用：替换 time.monotonic（用例结束还原）。
    """
    clock = {"value": 100.0}

    def fake_monotonic() -> float:
        """返回用例逐步设定的单调时刻。"""
        return clock["value"]

    monkeypatch.setattr(runner.time, "monotonic", fake_monotonic)
    spy = _ProgressSpy()
    sink = runner._make_collect_sink(spy)
    script: tuple[tuple[float, int, int], ...] = (
        (100.0, 1, 10),  # 首次必写
        (101.9, 2, 10),  # 差 1.9 秒：跳过
        (102.0, 3, 10),  # 恰好满 2.0 秒：写（阈值是「< 跳过」）
        (103.0, 4, 10),  # 差 1.0 秒：跳过
        (103.5, 10, 10),  # 末次（done==total）：即使差 0.5 秒也必写
    )
    for at, done, total in script:
        clock["value"] = at
        sink(done, total)
    assert spy.calls == [
        (STAGE_COLLECT, 1, 10),
        (STAGE_COLLECT, 3, 10),
        (STAGE_COLLECT, 10, 10),
    ]


def test_traders_stage_counts_three_real_subitems(
    monkeypatch: pytest.MonkeyPatch, case_dir: Path
) -> None:
    """⑥ 交易员决策：begin 为 0/3，每完成一位 +1，结案 3/3（不按时间估算）。

    参数：
        monkeypatch: pytest 补丁器（替换 `_do_one_trader` 为瞬时替身）。
        case_dir: 本用例独占的临时目录。

    返回：无（断言）。

    异常：断言失败即 AssertionError。

    副作用：写临时进度文件；不写业务库。
    """
    seen: list[str] = []

    def fake_do_one_trader(
        progress: Any,
        outcome: Any,
        db_path: Any,
        trader_id: str,
        *rest: Any,
    ) -> bool:
        """离线替身：记录被调用的交易员并按成功返回。"""
        seen.append(trader_id)
        return True

    monkeypatch.setattr(runner, "_do_one_trader", fake_do_one_trader)
    out_dir = case_dir / "out"
    progress = _RecordingProgress(out_dir, AS_OF_TEXT)
    outcome = runner._Outcome()
    args = argparse.Namespace(
        db=str(case_dir / "offline.db"), commit=False, json_output=False
    )

    ok = runner._stage_traders(
        progress, outcome, args, AS_OF_DATE, AS_OF_TEXT, AS_OF_COMPACT, out_dir
    )

    assert ok is True
    assert seen == ["rightlong", "leftlong", "right"]
    written = [
        _stage_of(snap, STAGE_TRADERS)["progress"] for snap in progress.snapshots
    ]
    assert written == [
        {"done": 0, "total": TRADER_COUNT},
        {"done": 1, "total": TRADER_COUNT},
        {"done": 2, "total": TRADER_COUNT},
        {"done": 3, "total": TRADER_COUNT},
        {"done": 3, "total": TRADER_COUNT},
    ]
