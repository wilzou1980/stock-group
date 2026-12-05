"""D-07 检查器：统计缺 docstring 的 def。

对应规范 v1.1 第 4 节 D-07（L595-615）。规范要求「缺 docstring 的函数数=0」。
本脚本只解析 AST、不导入被测模块，因此无需任何第三方依赖，也无需 vendor。

为什么必须用 AST 而不是 grep：
    规范 L617-649 已记录教训——grep 版会误伤 `except ValueError as err:`，
    改成 `grep -E 'except\\s*:'` 又漏检跨行写法。docstring 检测同理：
    装饰器、多行签名、async def 都会让 grep 的行计数出错。

用法：
    <python> tools/check_docstrings.py [目标目录 ...]

    不给参数时默认检查 stockgroup 与 tools 两个目录。

副作用：
    无。只读源码文件，不写任何文件，不联网。

Returns（脚本退出码）：
    0 表示缺 docstring 的函数数为 0；
    1 表示存在缺 docstring 的函数（并逐个打印位置）。
"""

import ast
import sys
from pathlib import Path

# Windows 控制台默认 GBK，直接打印中文会乱码；在任何输出前切到 UTF-8
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# 默认检查的目录，相对仓库根
DEFAULT_TARGETS: tuple[str, ...] = ("stockgroup", "tools")

# 跳过不检查的目录名：第三方工具解压目录与缓存
SKIP_DIR_NAMES: frozenset[str] = frozenset({"vendor", "__pycache__", ".git", ".venv"})


def iter_python_files(targets: tuple[Path, ...]) -> list[Path]:
    """收集待检查的 Python 文件。

    Args:
        targets: 目标目录或文件路径列表，相对路径以当前工作目录为基准。

    Returns:
        按路径排序的 .py 文件列表；目标不存在时该项被跳过。

    Raises:
        无。

    副作用：
        无，只读文件系统目录项。
    """
    collected: list[Path] = []
    for target in targets:
        if target.is_file() and target.suffix == ".py":
            collected.append(target)
            continue
        if not target.is_dir():
            continue
        for path in target.rglob("*.py"):
            if any(part in SKIP_DIR_NAMES for part in path.parts):
                continue
            collected.append(path)
    return sorted(set(collected))


def find_missing_docstrings(source: str, path_label: str) -> list[str]:
    """在一个源文件里找出所有缺 docstring 的函数。

    Args:
        source: 该文件的完整源码文本。
        path_label: 用于结果展示的文件路径字符串。

    Returns:
        形如 "路径:行号 函数名" 的问题列表；语法错误时返回单条语法错误说明。

    Raises:
        无。语法错误被捕获后转为问题条目，避免一个坏文件中断整轮检查。

    副作用：
        无。
    """
    try:
        tree = ast.parse(source, filename=path_label)
    except SyntaxError as err:
        return [f"{path_label}:{err.lineno} 语法错误，无法解析: {err.msg}"]

    problems: list[str] = []
    for node in ast.walk(tree):
        # 先用 isinstance 收窄类型，mypy 才能确认 get_docstring 的入参合法
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if ast.get_docstring(node) is None:
            problems.append(f"{path_label}:{node.lineno} {node.name}")
    return problems


def main(argv: list[str]) -> int:
    """脚本入口：遍历目标并打印缺 docstring 的函数。

    Args:
        argv: 命令行参数列表，第 0 项是脚本名下，其余为可选目标路径。

    Returns:
        进程退出码，0 为通过、1 为存在问题。

    Raises:
        无。

    副作用：
        向标准输出打印检查明细与汇总结果行（脚本工具输出，非日志）。
    """
    raw_targets = argv[1:] or list(DEFAULT_TARGETS)
    targets = tuple(Path(item) for item in raw_targets)
    files = iter_python_files(targets)

    if not files:
        # 目标不存在时不判失败，明确告知即可
        print(f"D-07 未找到可检查的 Python 文件，目标={raw_targets}")
        print("D-07 缺 docstring 的函数数=0")
        return 0

    all_problems: list[str] = []
    for path in files:
        try:
            source = path.read_text(encoding="utf-8")
        except OSError as err:
            all_problems.append(f"{path}:0 无法读取: {err}")
            continue
        all_problems.extend(find_missing_docstrings(source, str(path)))

    for item in all_problems:
        print(item)

    print(f"D-07 共检查 {len(files)} 个文件")
    print(f"D-07 缺 docstring 的函数数={len(all_problems)}")
    return 0 if not all_problems else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
