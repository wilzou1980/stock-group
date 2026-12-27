"""`--json` 预扫与 `internal_error` / 退出码 4 的回归钉（W206 缺口的补齐）。

功能：
    把 W202 新增、W206 验收时实测通过但**没有任何回归用例**的四条行为钉死：

    ① **预扫命中**：`--json` 是子命令级选项，参数错时 argparse 在解析阶段就
       失败、走不到 handler。`_parse_or_exit()` 在 `parse_args` 之前预扫
       `arguments`，命中则把解析期失败也转成四字段 JSON（`usage_error` / 退 1）。
    ② **`--help` 不被预扫误伤**：`--json --help` 仍打帮助、退 0，帮助文本
       **不得**被换成 JSON。
    ③ **json 分支兜底**：`_dispatch()` 在 `--json` 下兜住任何未预期异常，
       打 `internal_error` / 退 4。
    ④ **文本模式不新增 4**：同一异常在文本模式仍冒泡、退 1、不打四字段 JSON
       （契约附录 B 末条；Q-34 未拍板前不加）。

为什么用子进程而不是进程内调 `main()`：
    退出码是**进程**属性，进程内调只能拿到返回值、拿不到「真的退了几」；而且
    文本模式的未预期异常在进程内会直接抛给 pytest，看不到「解释器把 traceback
    打到 stderr、进程退 1」这个真实形态。四条都起子进程，判据与 W206 报告里
    的 K1~K4 逐条对应。

为什么第 4 条要生成探针脚本：
    第 3、4 条都要「人为触发未预期异常」，而真实 CLI 没有这条路径。探针把
    `stockgroup.cli.commands.cmd_screen` 换成抛 `RuntimeError` 的替身再调
    `main()`——用替身而不用 monkeypatch fixture，是为了让异常真的穿过
    `_dispatch()`，而不是被 pytest 的捕获机制拦下。

依据：`specs/001-stockgroup-pipeline/contracts/cli-contracts.md:1324`（`4` 只在
      `--json` 下）、`:1385`（`internal_error` = 4）、`:1387`（为什么不复用 2）、
      `docs/测试/测试报告_20261213_W206_json预扫L8式②.md` 第二节 K1~K4。

副作用：在 `data/tmp/test_cli_json_exit/<uuid12>/` 下建临时目录（放探针脚本），
        用例结束即删；不碰 `data/stockgroup.db`，不写任何生产库。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

# 仓库根：本文件在 tests/unit/ 下，向上两级
REPO_ROOT: Path = Path(__file__).resolve().parents[2]

# vendor 目录：pytest / 第三方依赖都在这里，子进程要靠它找得到
VENDOR_DIR: Path = REPO_ROOT / "vendor"

# 项目解释器（3.12.14）。**不能**用 sys.executable：裸 python 是 3.15.2，
# vendor 里的轮子是 cp312，版本不同会让行为漂移（团队规范明文规定）
PY_EXE: str = (
    "D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"
)

# 临时用例根目录：放仓库 data/tmp 下（已 gitignore），避开系统临时区的 ACL 限制
CASE_ROOT: Path = REPO_ROOT / "data" / "tmp" / "test_cli_json_exit"

# 四字段失败 JSON 的键集合（契约附录 D.2）：四个键必须同时出现才算「四字段 JSON」
FAILURE_KEYS: frozenset[str] = frozenset({"ok", "code", "message", "exit_code"})

# 非法参数：`screen` 没有 `--workers`（它只属 `collect`），故 `--workers 1` 被
# 当成位置参数 `as_of`，走日期解析失败 → UsageError。与 W206 报告 K1 同一条
BAD_ARGV: tuple[str, ...] = ("screen", "--json", "--workers", "1")

# 探针脚本内容：把 `cmd_screen` 换成抛未预期异常的替身，再按 argv 决定走哪条路。
# 用 `%s` 而非 f-string 拼路径，避免 Windows 反斜杠在源码里被二次转义
_PROBE_TEMPLATE: str = '''"""W208 回归探针：注入未预期异常，验证 json 兜底与文本模式的分岔。"""
from __future__ import annotations

import sys

import stockgroup.cli.commands as commands
from stockgroup.cli import main


def _boom(namespace):  # noqa: ANN001, ARG001 - 替身必须接受原签名
    """替身处理函数：一被调用就抛未预期异常。"""
    raise RuntimeError("W208 注入的未预期异常")


commands.cmd_screen = _boom

argv = ["screen", "2026-12-04"]
if sys.argv[1] == "json":
    argv.append("--json")
sys.exit(main(argv))
'''


def _subprocess_env() -> dict[str, str]:
    """给出子进程的环境变量，保证它找得到 `stockgroup` 与 vendor 依赖。

    功能：
        `-m stockgroup` 需要仓库根在搜索路径上。pytest 进程的 `PYTHONPATH`
        可能是相对的（`vendor`），子进程不会继承那个相对值，故显式拼成绝对
        路径再传，避免依赖调用者的 shell 设置。`os.environ.copy()` 打底是必须
        的：少了它，Windows 上会丢 `SYSTEMROOT`，`ssl` 模块初始化直接失败。

    参数：无。
    返回：环境变量字典（含继承来的全部变量）。
    异常：无。
    副作用：无（只读 `os.environ` 的副本）。
    """
    env = os.environ.copy()
    pieces = [str(REPO_ROOT), str(VENDOR_DIR)]
    inherited = env.get("PYTHONPATH", "")
    if inherited:
        pieces.append(inherited)
    env["PYTHONPATH"] = os.pathsep.join(pieces)
    # 子进程输出里的中文按 UTF-8 回读，避免 GBK 环境把断言用的 JSON 打坏
    env["PYTHONIOENCODING"] = "utf-8"
    return env


@pytest.fixture()
def case_dir() -> Iterator[Path]:
    """给出一次用例独占的临时目录，用例结束整目录删除。

    功能：
        在 `data/tmp/test_cli_json_exit/` 下建 `<uuid12>` 子目录，避开系统临时区
        的 ACL 限制（本机 pytest basetemp 在系统临时区，被沙箱拒绝访问）。

        目录名必须是一次性 uuid、不是固定名字：两个 pytest 进程同时跑同一文件
        时，固定目录名会让后起的进程删掉先起进程正在用的脚本。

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


def _run_cli(arguments: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
    """起子进程跑一次真实 CLI。

    功能：`[PY_EXE, "-m", "stockgroup", *arguments]`，UTF-8 回读，不抛异常。

    参数：
        arguments: 子命令与参数列表（不含 `-m stockgroup`）。

    返回：`CompletedProcess`，含 `returncode` / `stdout` / `stderr`。

    异常：无（子进程失败也返回结果对象）。

    副作用：启动一个子进程；本组用例均为解析期失败或注入异常，不写库。
    """
    return subprocess.run(
        [PY_EXE, "-m", "stockgroup", *arguments],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_subprocess_env(),
        timeout=300,
        check=False,
    )


def _run_probe(case_dir: Path, mode: str) -> subprocess.CompletedProcess[str]:
    """生成探针脚本并起子进程跑它。

    功能：把 `_PROBE_TEMPLATE` 写成 `case_dir/probe.py`，再以 `mode` 为唯一
    位置参数启动。`mode` 为 `"json"` 时给 CLI 补 `--json`，否则走文本模式。

    参数：
        case_dir: 用例临时目录（探针脚本落在它下面）。
        mode: `"json"` 或 `"txt"`。

    返回：`CompletedProcess`。

    异常：无（脚本写失败会抛 OSError，属前置条件不成立，不许 skip）。

    副作用：在 `case_dir` 下写一个 `probe.py`；启动一个子进程。
    """
    probe = case_dir / "probe.py"
    probe.write_text(_PROBE_TEMPLATE, encoding="utf-8", newline="\n")
    return subprocess.run(
        [PY_EXE, str(probe), mode],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_subprocess_env(),
        timeout=300,
        check=False,
    )


def _single_line_json(stdout: str) -> dict[str, object]:
    """把「恰好一行」的 stdout 解成字典，并断言它确实是单行。

    功能：
        先断言 `stdout` 只有一行非空内容（`splitlines()` 长度为 1），再
        `json.loads`。两步分开是为了在失败时能指出到底是「多打了行」还是
        「内容不是 JSON」，比直接 `json.loads` 的报错好定位。

    参数：
        stdout: 子进程的标准输出全文。

    返回：解析后的字典。

    异常：行数不为 1 或不是合法 JSON 即 AssertionError。

    副作用：无。
    """
    lines = [line for line in stdout.splitlines() if line.strip()]
    assert len(lines) == 1, f"stdout 应恰好一行，实际 {len(lines)} 行：{stdout!r}"
    payload = json.loads(lines[0])
    assert isinstance(payload, dict), (
        f"stdout 应是 JSON 对象，实际 {type(payload).__name__}"
    )
    return payload


def test_json_prescan_usage_error() -> None:
    """非法参数 + `--json`：退 1，stdout 恰好一行四字段 JSON，`code=usage_error`。

    功能：
        钉住 W202 的 `--json` 预扫。没有预扫时 argparse 会在解析阶段直接
        `sys.exit(2)` 并把用法打到 stderr，stdout 恒空——调用方拿不到任何
        机器可读结果。本用例断言四字段齐全且 `exit_code` 与进程退出码相等。

    参数：无。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：起一个子进程；解析期失败，不碰库。
    """
    result = _run_cli(BAD_ARGV)

    assert result.returncode == 1, (
        f"退出码应为 1，实际 {result.returncode}；stderr={result.stderr!r}"
    )
    payload = _single_line_json(result.stdout)
    assert set(payload) == FAILURE_KEYS, f"四字段应齐全，实际键={sorted(payload)}"
    assert payload["ok"] is False, f"ok 应为 false，实际 {payload['ok']!r}"
    assert payload["code"] == "usage_error", (
        f"code 应为 usage_error，实际 {payload['code']!r}"
    )
    assert payload["exit_code"] == 1, f"exit_code 应为 1，实际 {payload['exit_code']!r}"
    # 契约 D.3「同一条信息不许只放在一处」：进程退出码必须与 JSON 里的 exit_code 相等
    assert payload["exit_code"] == result.returncode, (
        "JSON 的 exit_code 与进程退出码必须相等"
    )
    assert result.stderr.strip() == "", (
        f"json 模式下 stderr 应为空，实际 {result.stderr!r}"
    )


def test_json_prescan_help_exit_zero() -> None:
    """`--help` 带 `--json`：退 0，且 stdout 是帮助文本、不是四字段 JSON。

    功能：
        钉住预扫的边界：`SystemExit(0)` 属正常结束而非失败，不能把帮助文本
        换成 JSON（契约 D.3「`ok: true` ⟺ 退出码 0」要求成功形态才是 JSON，
        而 `--help` 不属于任何一种形态）。同时断言帮助文本确实打了 `usage:`，
        防止「退 0 但什么都没输出」这种假通过。

    参数：无。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：起一个子进程；只打帮助，不碰库。
    """
    result = _run_cli(("screen", "--json", "--help"))

    assert result.returncode == 0, (
        f"退出码应为 0，实际 {result.returncode}；stderr={result.stderr!r}"
    )
    assert "usage:" in result.stdout, f"帮助文本应含 usage:，实际 {result.stdout!r}"
    # 帮助文本不得被当成 JSON：整体解析必须失败，且不能有四字段的形态
    try:
        parsed = json.loads(result.stdout)
    except json.JSONDecodeError:
        parsed = None
    assert parsed is None, f"帮助文本不应是合法 JSON，实际解析出 {parsed!r}"
    assert "--json" in result.stdout, "帮助文本里应列出 --json 选项"


def test_json_dispatch_internal_error_exit4(case_dir: Path) -> None:
    """json 分支注入未预期异常：`code=internal_error`、退 4。

    功能：
        钉住 `_dispatch()` 的 json 兜底。`4` 是 0/1/2/3 之外**新增**的码，只由
        `--json` 的兜底分支使用；混进 `2`（数据在但不对）会让流水线把它当可
        重试的数据错误反复重跑（契约 `:1387`）。

    参数：
        case_dir: 用例临时目录（探针脚本落在它下面）。

    返回：无（断言）。

    异常：断言失败即 AssertionError。

    副作用：写一个探针脚本、起一个子进程；不碰库。
    """
    result = _run_probe(case_dir, "json")

    assert result.returncode == 4, (
        f"退出码应为 4，实际 {result.returncode}；stderr={result.stderr!r}"
    )
    payload = _single_line_json(result.stdout)
    assert set(payload) == FAILURE_KEYS, f"四字段应齐全，实际键={sorted(payload)}"
    assert payload["code"] == "internal_error", (
        f"code 应为 internal_error，实际 {payload['code']!r}"
    )
    assert payload["exit_code"] == 4, f"exit_code 应为 4，实际 {payload['exit_code']!r}"
    assert payload["exit_code"] == result.returncode, (
        "JSON 的 exit_code 与进程退出码必须相等"
    )
    # 异常类型与消息要透出来，否则调用方拿到 internal_error 也定位不到
    assert "RuntimeError" in str(payload["message"]), (
        f"message 应含异常类型，实际 {payload['message']!r}"
    )
    assert "W208 注入的未预期异常" in str(payload["message"]), (
        f"message 应含异常原文，实际 {payload['message']!r}"
    )
    assert result.stderr.strip() == "", (
        f"json 模式下 stderr 应为空，实际 {result.stderr!r}"
    )


def test_text_mode_no_exit4(case_dir: Path) -> None:
    """文本模式同一异常：退 1（不是 4），打 traceback，stdout 无四字段 JSON。

    功能：
        钉住「`4` 只在 `--json` 下存在」。文本模式沿用补齐前的行为：异常冒泡、
        解释器打 traceback、进程退 1。若这里出现 4，说明有人给文本模式也加了
        总兜底，会改掉既有退出码语义（Q-34 尚未拍板）。

    参数：
        case_dir: 用例临时目录（探针脚本落在它下面）。

    返回：无（断言）。

    异常：断言失败即 AssertionError。

    副作用：写一个探针脚本、起一个子进程；不碰库。
    """
    result = _run_probe(case_dir, "txt")

    assert result.returncode == 1, (
        f"退出码应为 1，实际 {result.returncode}；stdout={result.stdout!r}"
    )
    assert result.returncode != 4, "文本模式不得出现退出码 4（Q-34 未拍板）"
    assert "Traceback (most recent call last):" in result.stderr, (
        f"文本模式应打 traceback，实际 stderr={result.stderr!r}"
    )
    assert "RuntimeError: W208 注入的未预期异常" in result.stderr, (
        f"traceback 末行应含异常原文，实际 stderr={result.stderr!r}"
    )
    # stdout 不得出现四字段 JSON：逐行试解析，任何一行能解出四键即失败
    for line in result.stdout.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            assert set(parsed) != FAILURE_KEYS, (
                f"文本模式不得输出四字段 JSON，实际 {stripped!r}"
            )
