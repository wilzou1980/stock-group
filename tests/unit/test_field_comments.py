"""D-01-EXT：dataclass 字段注释检查器 `tools/check_field_comments.py` 的行为。

功能：守住规范 v1.1 R-01「不留未注释的变量」与 R-03「注释一律简体中文」的机器检查。
      检查器本身也是产出物，它自己判错会让规范形同虚设——所以正反两个方向都必须钉住：
      该过的必须过（不缺报），该报的必须报（不漏报），且退出码与问题行号要能被人直接用来复现。
参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：以子进程运行检查器脚本，读取 tests/fixtures/field_comments/ 下的样本文件。

依据：specs/001-stockgroup-pipeline/contracts/coding-standard-compliance.md §三 D-01-EXT；
      规范 v1.1 §4 D-01 与 §3.2；本文件对应的历史缺口见 docs/测试/ 报告 C-01。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

# 仓库根：tests/unit/ 往上两级
PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]

# 被检查的脚本
CHECKER: Path = PROJECT_ROOT / "tools" / "check_field_comments.py"

# 样本目录
SAMPLE_DIR: Path = PROJECT_ROOT / "tests" / "fixtures" / "field_comments"

# 正向样本：所有字段都有中文注释，期望缺注释数=0、退出码 0
GOOD_SAMPLE: Path = SAMPLE_DIR / "good_sample.py"

# 反向样本：qty 无注释、cost_cents 英文注释、name 英文注释，code 是正确对照组
BAD_SAMPLE: Path = SAMPLE_DIR / "bad_sample.py"

# 反向样本里必须被报出的三个字段（类名.字段名）
EXPECTED_MISSING_FIELDS: tuple[str, ...] = (
    "BadHolding.qty",
    "BadHolding.cost_cents",
    "BadHolding.name",
)

# 反向样本里的正确对照组，绝不允许被误报
CONTROL_FIELD: str = "BadHolding.code"

# 缺注释字段为 0 时的汇总行，逐字取自脚本
PASS_SUMMARY: str = "D-01-EXT 缺注释的 dataclass 字段数=0"

# 用法错误退出码
EXIT_USAGE: int = 2


def _run_checker(*targets: str) -> subprocess.CompletedProcess[str]:
    """以子进程运行字段注释检查器。

    功能：
        用当前解释器跑 `tools/check_field_comments.py`，把目标文件作为位置参数传入，
        与人工在终端里执行的写法完全一致，保证「命令行能复现」而不是只在进程内调函数。

    参数：
        targets: 要检查的目标路径（相对仓库根或绝对路径均可）。

    返回：
        已完成进程对象，含 returncode、stdout、stderr。

    异常：
        subprocess.SubprocessError: 子进程无法启动时抛出。

    副作用：
        启动一个子进程，只读文件。
    """
    return subprocess.run(
        [sys.executable, str(CHECKER), *targets],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )


def test_checker_script_exists() -> None:
    """检查器脚本必须存在，否则 D-01-EXT 无法执行。

    功能：把「脚本缺失」与「脚本判错」区分开——前者是契约落空（历史缺口 C-01），
          后者是检查逻辑有 bug，两者交给人处理的方式不同。
    参数：无。
    返回：无。
    异常：脚本不存在即断言失败。
    副作用：无。
    """
    assert CHECKER.is_file(), f"D-01-EXT 检查器缺失：{CHECKER}"


def test_good_sample_passes_with_zero_missing_fields() -> None:
    """正向样本：字段注释齐全时必须判通过。

    功能：
        三个字段分别是行尾内联注释、上一行注释、带默认值的行尾注释三种合法写法，
        任一写法被误判都会让开发者被迫改写正确代码去迁就检查器。

    参数：无。
    返回：无。
    异常：退出码非 0 或缺注释数不为 0 时断言失败。
    副作用：运行子进程。
    """
    result = _run_checker(str(GOOD_SAMPLE))

    assert result.returncode == 0, (
        f"正向样本被判失败，退出码={result.returncode}\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    assert PASS_SUMMARY in result.stdout, (
        f"正向样本的输出里缺少通过汇总行 {PASS_SUMMARY!r}\n实际 stdout:\n{result.stdout}"
    )


def test_bad_sample_reports_every_missing_field_with_line_number() -> None:
    """反向样本：每个缺注释字段都必须被报出，且带可定位的行号。

    功能：
        漏报比误报更危险——漏报会让不合规代码悄悄通过检查。逐字段断言而不是只数总数，
        这样将来某个字段换了行号或换了判定分支，失败信息直接指出是哪一个字段。

    参数：无。
    返回：无。
    异常：任一字段未被报出、或报告缺少行号时断言失败。
    副作用：运行子进程。
    """
    result = _run_checker(str(BAD_SAMPLE))

    assert result.returncode == 1, (
        f"反向样本应判失败（退出码 1），实际退出码={result.returncode}\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )

    # 每个期望字段都要出现在报告里，并且形如 "<路径>:<行号> 类名.字段名"
    for field_ref in EXPECTED_MISSING_FIELDS:
        matching = [line for line in result.stdout.splitlines() if field_ref in line]
        assert matching, (
            f"缺注释字段 {field_ref} 未被报出\n实际 stdout:\n{result.stdout}"
        )
        line_text = matching[0]
        assert ":" in line_text, f"报告行缺少行号：{line_text!r}"
        # 行号必须是正整数，否则人工无法按行定位
        parts = line_text.rsplit(":", 1)
        assert len(parts) == 2, f"报告行格式应为 '路径:行号 类.字段'：{line_text!r}"
        line_no_text = parts[1].strip().split(" ", 1)[0]
        assert line_no_text.isdigit() and int(line_no_text) > 0, (
            f"报告行号不是正整数：{line_text!r}"
        )


def test_bad_sample_reports_exact_count() -> None:
    """反向样本：缺注释字段数必须精确等于 3，多报或少报都算失败。

    功能：
        精确计数能同时抓住两类回归——漏报（数变小）与英文字段被判为"有注释"（数变小），
        以及把正确字段 code 误报（数变大）。
    参数：无。
    返回：无。
    异常：汇总数字不等于 3 时断言失败。
    副作用：运行子进程。
    """
    result = _run_checker(str(BAD_SAMPLE))
    expected_summary = (
        f"D-01-EXT 缺注释的 dataclass 字段数={len(EXPECTED_MISSING_FIELDS)}"
    )

    assert expected_summary in result.stdout, (
        f"缺注释字段数不为 {len(EXPECTED_MISSING_FIELDS)}\n"
        f"期望汇总行：{expected_summary}\n实际 stdout:\n{result.stdout}"
    )


def test_correct_field_is_not_reported() -> None:
    """对照组字段 `code` 有中文注释，绝不允许被误报。

    功能：防止检查器「宁可多报」的实现——多报会让开发者对检查结果失去信任。
    参数：无。
    返回：无。
    异常：code 字段出现在问题列表里时断言失败。
    副作用：运行子进程。
    """
    result = _run_checker(str(BAD_SAMPLE))
    offending = [line for line in result.stdout.splitlines() if CONTROL_FIELD in line]

    assert not offending, f"对照组字段 {CONTROL_FIELD} 被误报：{offending}"


def test_unknown_option_is_usage_error() -> None:
    """无法识别的选项必须判用法错误并退出 2，不许静默忽略。

    功能：
        静默忽略会让检查器照常扫默认目录并返回 0，看起来"通过"，实际样本根本没被检查。
        这类假绿灯比直接报错更有害，因此退出码必须与"检查失败(1)"区分开。

    参数：无。
    返回：无。
    异常：退出码不为 2 时断言失败。
    副作用：运行子进程。
    """
    result = _run_checker("--not-a-real-option")

    assert result.returncode == EXIT_USAGE, (
        f"未知选项应退出 {EXIT_USAGE}，实际 {result.returncode}\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )


def test_missing_target_directory_does_not_crash() -> None:
    """目标目录不存在时不许崩，要明确告知并判通过（与 check_docstrings.py 同口径）。

    功能：目标写错路径是常见操作失误，此时应打出"未找到可检查的 Python 文件"，
          而不是抛 Traceback 让整条验收命令失败。
    参数：无。
    返回：无。
    异常：退出码非 0 或输出不含告知信息时断言失败。
    副作用：运行子进程。
    """
    result = _run_checker("tests/fixtures/field_comments/__not_exist__")

    assert result.returncode == 0, (
        f"目标不存在时不应判失败，实际退出码={result.returncode}\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    assert "未找到可检查的 Python 文件" in result.stdout, (
        f"目标不存在时应明确告知，实际 stdout:\n{result.stdout}"
    )


@pytest.mark.parametrize(
    "target",
    [
        "tests/fixtures/field_comments/good_sample.py",
        "tests/fixtures/field_comments/bad_sample.py",
    ],
)
def test_checker_is_read_only(target: str) -> None:
    """检查器只读，运行前后目标文件的字节内容必须完全一致。

    功能：检查器若顺手改写源码（例如自动补注释），会掩盖问题并污染工作区。
    参数：
        target: 被检查的样本文件相对路径。
    返回：无。
    异常：文件内容被改动时断言失败。
    副作用：读取文件两次。
    """
    path = PROJECT_ROOT / target
    before = path.read_bytes()
    _run_checker(target)
    after = path.read_bytes()

    assert before == after, f"检查器改动了被检查文件：{target}"
