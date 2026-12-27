"""CLI 契约：退出码、摘要行格式与互斥参数。

功能：把 cli-contracts.md §退出码约定与各子命令的「期望输出」变成可执行断言。
      断言对象是**约定文本**（退出码 + 关键字段），不是某一日的业务数值；
      业务数值见 tests/unit/test_golden_replay.py。
参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：以子进程运行 CLI，会读 data/stockgroup.db；统一传 --db 指向临时库或只读命令，
      不写生产库。

运行前提：必须用 3.12 runtime 解释器并带 PYTHONPATH=vendor，
否则 sqlite3/pytest 版本与契约不符（系统 python 是 3.15.2，与 cp312 轮子不匹配）。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.unit import _hub_sandbox

# 项目根目录：本文件位于 tests/integration 之下
PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]

# 退出码约定（cli-contracts.md §退出码约定）
EXIT_OK = 0
EXIT_USAGE = 1
EXIT_GATE_FAILURE = 2
EXIT_DATA_MISSING = 3


def _run(args: list[str], *, timeout: int = 300) -> subprocess.CompletedProcess[str]:
    """以子进程运行 `python -m stockgroup <args>`。

    功能：统一构造运行环境（PYTHONPATH 指向 vendor），返回完整结果供断言。
    参数：
        args: 传给 stockgroup 的参数列表，不含解释器与模块名。
        timeout: 超时秒数，默认 300 秒。
    返回：
        CompletedProcess，含 returncode / stdout / stderr。
    异常：
        subprocess.TimeoutExpired: 超过 timeout 未结束时抛出。
    副作用：启动子进程；可能读取数据库文件。
    """
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PROJECT_ROOT / "vendor")
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, "-m", "stockgroup", *args],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=timeout,
        check=False,
    )


_SANDBOXED_CLI_CODE = (
    "import sys\n"
    "from pathlib import Path\n"
    "from stockgroup import config\n"
    "out_dir, tmp_dir, collect_dir = (Path(p) for p in sys.argv[1:4])\n"
    "config.OUTPUTS_DIR = out_dir\n"
    "config.TMP_DIR = tmp_dir\n"
    "config.COLLECT_OUT_DIR = collect_dir\n"
    "from stockgroup.cli import main\n"
    "raise SystemExit(main(sys.argv[4:]))\n"
)

# 同上，但把派生层根也指到用例独占目录：`hub=program` 时 `screen` 只读
# 本仓 `data/hub`，那里没有历史日（如 2026-12-04）的当日份，只能靠沙箱造。
_SANDBOXED_CLI_WITH_HUB_CODE = (
    "import sys\n"
    "from pathlib import Path\n"
    "from stockgroup import config\n"
    "out_dir, tmp_dir, collect_dir, hub_dir = (Path(p) for p in sys.argv[1:5])\n"
    "config.OUTPUTS_DIR = out_dir\n"
    "config.TMP_DIR = tmp_dir\n"
    "config.COLLECT_OUT_DIR = collect_dir\n"
    "config.DATA_HUB_BUILT_DIR = hub_dir\n"
    "config.DATA_HUB_DIR = hub_dir\n"
    "from stockgroup.cli import main\n"
    "raise SystemExit(main(sys.argv[5:]))\n"
)


def _run_sandboxed(
    args: list[str],
    *,
    outputs_dir: Path,
    tmp_dir: Path,
    collect_dir: Path,
    timeout: int = 600,
) -> subprocess.CompletedProcess[str]:
    """以子进程运行 CLI，但把三个落盘目录改到 tmp 副本目录。

    功能：`screen` 固定写 `config.OUTPUTS_DIR/<日期>/`，子进程无法用命令行参数改它；
          这里在子进程导入 CLI 前把 `OUTPUTS_DIR` / `TMP_DIR` / `COLLECT_OUT_DIR`
          指到用例独占目录，既保留真实子进程的退出码与 stdout，又不写真实产物目录。
    参数：
        args: 传给 stockgroup 的参数列表，不含解释器与模块名。
        outputs_dir: 本次用例独占的 outputs 根目录。
        tmp_dir: 本次用例独占的 tmp 根目录。
        collect_dir: 本次用例独占的 collect 根目录。
        timeout: 超时秒数。
    返回：
        CompletedProcess，含 returncode / stdout / stderr。
    异常：
        subprocess.TimeoutExpired: 超过 timeout 未结束时抛出。
    副作用：启动子进程；只在调用方给的三个临时目录下写文件。
    """
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PROJECT_ROOT / "vendor")
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [
            sys.executable,
            "-c",
            _SANDBOXED_CLI_CODE,
            str(outputs_dir),
            str(tmp_dir),
            str(collect_dir),
            *args,
        ],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=timeout,
        check=False,
    )


def _run_sandboxed_with_hub(
    args: list[str],
    *,
    hub_dir: Path,
    outputs_dir: Path,
    tmp_dir: Path,
    collect_dir: Path,
    timeout: int = 600,
) -> subprocess.CompletedProcess[str]:
    """以子进程运行 CLI，并把派生层根一并改到沙箱目录。

    功能：`hub=program` 时 `screen` 只读本仓 `data/hub`，而历史日（2026-12-03/04）
          的当日份只有 `build-hub` 真跑过才有；这里在子进程导入 CLI 前把
          `DATA_HUB_BUILT_DIR` / `DATA_HUB_DIR` 指到沙箱，既保留真实退出码与
          stdout，又不依赖本机建过哪几天。
    参数：
        args: 传给 stockgroup 的参数列表，不含解释器与模块名。
        hub_dir: 本次用例独占的派生层根（`_hub_sandbox` 造）。
        outputs_dir: 本次用例独占的 outputs 根目录。
        tmp_dir: 本次用例独占的 tmp 根目录。
        collect_dir: 本次用例独占的 collect 根目录。
        timeout: 超时秒数。
    返回：
        CompletedProcess，含 returncode / stdout / stderr。
    异常：
        subprocess.TimeoutExpired: 超过 timeout 未结束时抛出。
    副作用：启动子进程；只在调用方给的四个临时目录下写文件。
    """
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PROJECT_ROOT / "vendor")
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [
            sys.executable,
            "-c",
            _SANDBOXED_CLI_WITH_HUB_CODE,
            str(outputs_dir),
            str(tmp_dir),
            str(collect_dir),
            str(hub_dir),
            *args,
        ],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=timeout,
        check=False,
    )


def test_module_entrypoint_is_invocable() -> None:
    """`python -m stockgroup` 必须能被调用（无参数时给用法提示）。

    功能：证明包可执行入口存在，契约「命令入口」一行成立。
    参数：无。
    返回：无。
    异常：进程无法启动（模块不存在）时断言失败。
    副作用：启动子进程。
    """
    result = _run([], timeout=60)
    assert "No module named stockgroup" not in result.stderr, (
        f"stockgroup 包不存在，`python -m stockgroup` 无法运行。stderr={result.stderr!r}"
    )
    assert result.returncode in (EXIT_OK, EXIT_USAGE), (
        f"无参数调用应返回 0 或 1（用法提示），实得 {result.returncode}。stderr={result.stderr!r}"
    )


def test_unknown_subcommand_exits_usage_error() -> None:
    """未知子命令必须退出码 1。

    功能：cli-contracts.md 退出码表：未知子命令属于用法错误。
    参数：无。
    返回：无。
    异常：退出码不是 1 即断言失败。
    副作用：启动子进程。
    """
    result = _run(["not-a-real-subcommand"], timeout=60)
    assert result.returncode == EXIT_USAGE, (
        f"未知子命令应返回 1，实得 {result.returncode}。stdout={result.stdout!r} stderr={result.stderr!r}"
    )


def test_ingest_rejects_date_together_with_all() -> None:
    """`ingest <date>` 与 `--all` 互斥，同时给出必须退出码 1。

    功能：cli-contracts.md §1 明文规定互斥且退出码 1。
    参数：无。
    返回：无。
    异常：退出码不是 1 即断言失败。
    副作用：启动子进程（因互斥校验在读写之前，不会动数据库）。
    """
    result = _run(["ingest", "2026-12-04", "--all"], timeout=60)
    assert result.returncode == EXIT_USAGE, (
        f"ingest 日期与 --all 同时给出应返回 1，实得 {result.returncode}。"
        f"stdout={result.stdout!r} stderr={result.stderr!r}"
    )


@pytest.mark.parametrize("bad_date", ["2026-13-01", "202612"])
def test_bad_date_exits_usage_error(bad_date: str) -> None:
    """非法日期在入口就被拒，退出码 1。

    功能：cli-contracts.md §9 要求入口归一化并拒绝非法格式。
    参数：
        bad_date: 非法日期串。
    返回：无。
    异常：退出码不是 1 即断言失败。
    副作用：启动子进程。
    """
    result = _run(["check", bad_date], timeout=60)
    assert result.returncode == EXIT_USAGE, (
        f"非法日期 {bad_date} 应返回 1，实得 {result.returncode}。stderr={result.stderr!r}"
    )


def test_check_summary_line_format() -> None:
    """`check` 必须输出契约规定的单行摘要。

    功能：cli-contracts.md §2 期望
          `SUMMARY as_of=2026-12-04 rows=4606 mismatch=0 gaps=4 FAIL=0`。
          本用例只校验**字段名与顺序**，具体数值由 golden 用例校验。
    参数：无。
    返回：无。
    异常：缺字段或顺序不符即断言失败。
    副作用：启动子进程，读数据库。
    """
    result = _run(["check", "2026-12-04"], timeout=600)
    if result.returncode == EXIT_DATA_MISSING:
        pytest.fail(
            "check 返回 3（数据缺失）：data/stockgroup.db 尚未灌库。"
            f"需先跑 ingest。stderr={result.stderr!r}"
        )
    summary_lines = [
        line for line in result.stdout.splitlines() if line.startswith("SUMMARY ")
    ]
    assert summary_lines, (
        f"check 未输出 SUMMARY 行。stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    fields = summary_lines[-1].split()
    expected_order = ["SUMMARY", "as_of=", "rows=", "mismatch=", "gaps=", "FAIL="]
    assert fields[0] == "SUMMARY"
    for index, prefix in enumerate(expected_order[1:], start=1):
        assert index < len(fields) and fields[index].startswith(prefix), (
            f"SUMMARY 第 {index + 1} 个字段应以 {prefix!r} 开头，实得 {fields!r}"
        )


def test_screen_output_declares_two_calibers_and_m1_mode(tmp_path: Path) -> None:
    """`screen` 必须同时打印两套口径与 m1_mode 三态。

    功能：cli-contracts.md §4 要求主口径与对照口径都打印且都闭合，不许只打一套。
    参数：
        tmp_path: 用例临时目录（承载被重定向的 outputs 落盘目录）。
    返回：无。
    异常：缺任一口径或 m1_mode 行即断言失败；退 3 也判失败。
    副作用：启动子进程，读沙箱派生层与沙箱库；产物只写 tmp_path 下。
    """
    with _hub_sandbox.build_sandbox() as box:
        result = _run_sandboxed_with_hub(
            ["screen", _hub_sandbox.DAY_B, "--db", str(box.db_path)],
            hub_dir=box.hub,
            outputs_dir=tmp_path / "outputs",
            tmp_dir=tmp_path / "tmp",
            collect_dir=tmp_path / "collect",
            timeout=600,
        )
    assert result.returncode == EXIT_OK, (
        f"screen 退出码 {result.returncode}，期望 {EXIT_OK}。"
        f"stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    out = result.stdout
    assert "[screen]" in out, f"screen 未输出 [screen] 前缀行。stdout={out!r}"
    assert "main" in out, "screen 未打印主口径分档（main）"
    assert "east" in out, "screen 未打印对照口径分档（east）"
    assert "m1_mode" in out, "screen 未打印 m1_mode 三态"


def test_caliber_diff_same_day_is_comparable() -> None:
    """同一天比对自己必须判 IDENTICAL 且退出码 0。

    功能：cli-contracts.md §7 的同日基准。
    参数：无。
    返回：无。
    异常：退出码非 0 或未标 IDENTICAL 即断言失败。
    副作用：启动子进程，读数据库。
    """
    result = _run(["caliber-diff", "2026-12-04", "2026-12-04"], timeout=300)
    if result.returncode == EXIT_DATA_MISSING:
        pytest.fail(
            f"caliber-diff 返回 3（caliber 表或数据缺失）。stderr={result.stderr!r}"
        )
    assert result.returncode == EXIT_OK, (
        f"同日比对应返回 0，实得 {result.returncode}。stdout={result.stdout!r}"
    )
    assert "IDENTICAL" in result.stdout, (
        f"同日比对应输出 IDENTICAL，实得 {result.stdout!r}"
    )


def test_caliber_diff_across_source_change_is_not_comparable() -> None:
    """跨口径变更日必须判不可比并退出码 2。

    功能：cli-contracts.md §7 点名「必测用例」：20261203 vs 20261204 恰在换源当日，
          snapshot_price_cols 由 tencent_all 变为 wind_first_5cols_tencent_rest。
    参数：无。
    返回：无。
    异常：未判不可比或退出码非 2 即断言失败。
    副作用：启动子进程，读数据库。
    """
    result = _run(["caliber-diff", "2026-12-03", "2026-12-04"], timeout=300)
    if result.returncode == EXIT_DATA_MISSING:
        pytest.fail(
            f"caliber-diff 返回 3（口径表缺失，004_建口径表.sql 未落库）。stderr={result.stderr!r}"
        )
    assert result.returncode == EXIT_GATE_FAILURE, (
        f"跨换源日比对应返回 2（门禁失败），实得 {result.returncode}。stdout={result.stdout!r}"
    )
    assert "NOT COMPARABLE" in result.stdout, (
        f"应输出 NOT COMPARABLE，实得 {result.stdout!r}"
    )
    assert "snapshot_price_cols" in result.stdout, (
        f"应点名变化项 snapshot_price_cols，实得 {result.stdout!r}"
    )


def test_caliber_diff_rejects_before_first_effective_date() -> None:
    """早于口径表首行的日期必须被判不可比或被拒绝，不能当「无变化」。

    功能：防止实现在缺失口径记录时默认返回 IDENTICAL。
    参数：无。
    返回：无。
    异常：返回 0 且输出 IDENTICAL 即断言失败。
    副作用：启动子进程，读数据库。
    """
    result = _run(["caliber-diff", "2026-10-19", "2026-11-30"], timeout=300)
    assert result.returncode in (EXIT_GATE_FAILURE, EXIT_DATA_MISSING), (
        f"2026-10-19 早于口径表首个 effective_date，不应判可比。"
        f"实得退出码 {result.returncode}，stdout={result.stdout!r}"
    )


def test_report_refuses_on_missing_data() -> None:
    """数据缺失时 report 必须退出码 3，而不是生成一份空报告。

    功能：退出码 2（数据在但不对）与 3（数据没到）必须可区分。
    参数：无。
    返回：无。
    异常：生成了产物却返回 0 即断言失败。
    副作用：启动子进程；若实现不严谨可能写入 data/outputs。
    """
    result = _run(["report", "2020-01-02"], timeout=300)
    assert result.returncode == EXIT_DATA_MISSING, (
        f"2020-01-02 无数据，report 应返回 3，实得 {result.returncode}。stdout={result.stdout!r}"
    )
