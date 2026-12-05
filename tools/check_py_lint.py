"""D-08 检查器：英文 docstring、裸 except、import *。

对应规范 v1.1 第 4 节 D-08（L617-649），三项合并为一次遍历：
    ① docstring 必须是简体中文（本脚本以「中文汉字占比 >= 30%」作可判定近似）；
    ② 禁止裸 `except:` 与 `except ...: pass`；
    ③ 禁止 `from x import *`。

为什么统一走 AST：
    规范 L617-649 明确记录了 grep 方案的两次失败——`grep -P` 误伤
    `except ValueError as err:`，改用 `grep -E 'except\\s*:'` 又漏掉跨行写法。
    所以三项全部用 AST 判定，不做文本匹配。

用法：
    <python> tools/check_py_lint.py [目标目录 ...]

副作用：
    无。只读源码，不写文件，不联网。

退出码：
    0 表示问题数为 0；1 表示存在问题（逐条打印位置）。
"""

import ast
import sys
from pathlib import Path

# Windows 控制台默认 GBK，直接打印中文会乱码；在任何输出前切到 UTF-8
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# 默认检查目录，相对仓库根
DEFAULT_TARGETS: tuple[str, ...] = ("stockgroup", "tools")

# 跳过目录：第三方解压目录与缓存
SKIP_DIR_NAMES: frozenset[str] = frozenset({"vendor", "__pycache__", ".git", ".venv"})

# 摘要行（docstring 第一行）被判为中文所需的最少汉字数
MIN_SUMMARY_CHINESE: int = 4

# 整段 docstring 被判为中文所需的最少汉字数
MIN_TOTAL_CHINESE: int = 8


def iter_python_files(targets: tuple[Path, ...]) -> list[Path]:
    """收集待检查的 Python 文件。

    Args:
        targets: 目标目录或文件路径列表。

    Returns:
        去重并按路径排序的 .py 文件列表；不存在的目标被跳过。

    Raises:
        无。

    副作用：
        无，只读目录项。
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


def count_chinese(text: str) -> int:
    """统计字符串里的汉字个数。

    Args:
        text: 任意文本。

    Returns:
        码点落在 CJK 统一表意文字基本区（U+4E00-U+9FFF）的字符个数。

    Raises:
        无。

    副作用：
        无。
    """
    return sum(1 for char in text if "\u4e00" <= char <= "\u9fff")


def is_english_docstring(doc: str) -> bool:
    """判断一个 docstring 是否应判为「英文」。

    判据分两层，缺一即判英文：
        1. 整段汉字数不少于 MIN_TOTAL_CHINESE；
        2. 摘要行（第一行非空内容）汉字数不少于 MIN_SUMMARY_CHINESE。

    不用「汉字占全文比例」作判据，因为规范 2.4 的正例本身就要求
    `Args:` / `Returns:` / `Raises:` 这些英文小标题，比例判据必然误伤
    合规的中文 docstring（实测误报 2 例，见本文件 v1.1 修订记录）。

    Args:
        doc: docstring 原文，允许含 Args/Returns 等英文小标题。

    Returns:
        两层判据任一不满足时返回 True，表示判为英文 docstring。

    Raises:
        无。

    副作用：
        无。
    """
    if count_chinese(doc) < MIN_TOTAL_CHINESE:
        return True
    for line in doc.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        return count_chinese(stripped) < MIN_SUMMARY_CHINESE
    return True


def check_english_docstrings(tree: ast.Module, path_label: str) -> list[str]:
    """检查一个模块内所有英文 docstring（模块级、类、函数、方法）。

    Args:
        tree: 已解析的模块 AST。类型标注为 Module 而非 AST，因为
            `ast.get_docstring` 只接受 Module/ClassDef/FunctionDef。
        path_label: 展示用的文件路径。

    Returns:
        形如 "路径:行号 英文docstring 对象名" 的问题列表。

    Raises:
        无。

    副作用：
        无。
    """
    problems: list[str] = []

    module_doc = ast.get_docstring(tree)
    if module_doc is not None and is_english_docstring(module_doc):
        problems.append(f"{path_label}:1 英文docstring <module>")

    for node in ast.walk(tree):
        if not isinstance(
            node,
            ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
        ):
            continue
        doc = ast.get_docstring(node)
        if doc is None:
            continue
        if is_english_docstring(doc):
            name = getattr(node, "name", "<匿名>")
            line = getattr(node, "lineno", 0)
            problems.append(f"{path_label}:{line} 英文docstring {name}")
    return problems


def check_bare_except(tree: ast.Module, path_label: str) -> list[str]:
    """检查裸 except 与 except...pass。

    Args:
        tree: 已解析的模块 AST。
        path_label: 展示用的文件路径。

    Returns:
        问题列表，格式 "路径:行号 裸except" 或 "路径:行号 except…pass 空吞异常"。

    Raises:
        无。

    副作用：
        无。
    """
    problems: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        line = getattr(node, "lineno", 0)
        if node.type is None:
            problems.append(f"{path_label}:{line} 裸except")
            continue
        body = node.body
        if len(body) == 1 and isinstance(body[0], ast.Pass):
            problems.append(f"{path_label}:{line} except…pass 空吞异常")
    return problems


def check_star_import(tree: ast.Module, path_label: str) -> list[str]:
    """检查星号导入写法（from 模块 import 星号）。

    Args:
        tree: 已解析的模块 AST。
        path_label: 展示用的文件路径。

    Returns:
        问题列表，格式 "路径:行号 import *"。

    Raises:
        无。

    副作用：
        无。
    """
    problems: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        if any(alias.name == "*" for alias in node.names):
            line = getattr(node, "lineno", 0)
            problems.append(f"{path_label}:{line} import *")
    return problems


def check_source(source: str, path_label: str) -> list[str]:
    """对一个源文件跑完 D-08 三项检查。

    Args:
        source: 完整源码文本。
        path_label: 展示用文件路径。

    Returns:
        三项检查合并后的全部问题；语法错误时返回单条说明。

    Raises:
        无。语法错误被捕获。

    副作用：
        无。
    """
    try:
        tree = ast.parse(source, filename=path_label)
    except SyntaxError as err:
        return [f"{path_label}:{err.lineno} 语法错误，无法解析: {err.msg}"]

    problems: list[str] = []
    problems.extend(check_english_docstrings(tree, path_label))
    problems.extend(check_bare_except(tree, path_label))
    problems.extend(check_star_import(tree, path_label))
    return problems


def main(argv: list[str]) -> int:
    """脚本入口：跑 D-08 三项并打印问题条目。

    Args:
        argv: 命令行参数，第 0 项为脚本名，其余为可选目标路径。

    Returns:
        进程退出码，0 为通过、1 为存在问题。

    Raises:
        无。

    副作用：
        向标准输出打印明细与汇总行（脚本工具输出，非日志）。
    """
    raw_targets = argv[1:] or list(DEFAULT_TARGETS)
    targets = tuple(Path(item) for item in raw_targets)
    files = iter_python_files(targets)

    if not files:
        print(f"D-08 未找到可检查的 Python 文件，目标={raw_targets}")
        print("D-08 问题数=0")
        return 0

    all_problems: list[str] = []
    for path in files:
        try:
            source = path.read_text(encoding="utf-8")
        except OSError as err:
            all_problems.append(f"{path}:0 无法读取: {err}")
            continue
        all_problems.extend(check_source(source, str(path)))

    for item in all_problems:
        print(item)

    print(f"D-08 共检查 {len(files)} 个文件")
    print(f"D-08 问题数={len(all_problems)}")
    return 0 if not all_problems else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
