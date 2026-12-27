"""D-01-EXT 检查器：dataclass 字段注释。

对应规范 v1.1 第 4 节 D-01（L531 起）的 R-01「不留未注释的变量」。规范原版 D-01
是 Java 的 awk 版字段注释检查，Python 没有对应项，本脚本是方案补的等价检查
（见 specs/001-stockgroup-pipeline/contracts/coding-standard-compliance.md §三 D-01-EXT）。

判据：
    被 `@dataclass` 装饰的类里，每个带类型标注的字段（`AnnAssign`）必须有中文注释，
    形式为以下任一：
      ① 同行行尾内联注释，如 `qty: int = 0  # 持仓数量（股）`；
      ② 字段上一行的 `#` 注释，如 `# 持仓数量（股）` 后接 `qty: int = 0`。
    带 `field(...)` 或纯默认值的字段同样适用——注释讲的是字段语义，与写法无关。
    `ClassVar` 常量不在此脚本范围（由 D-07 docstring 与人工审阅覆盖）。

为什么必须要求中文：
    规范 R-03 明确注释一律简体中文。一个英文注释虽然「有注释」，但违反 R-03，
    因此本检查把「注释里不含任何汉字」也算缺注释。

用法：
    <python> tools/check_field_comments.py [目标目录或文件 ...]
    不给目标时默认检查 `stockgroup` 与 `tools`。

副作用：
    无。只读文件，不写文件，不联网。

退出码：
    0 表示缺注释的字段数为 0；1 表示存在缺注释字段；2 表示用法错误。
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

# Windows 控制台默认 GBK，直接打印中文会乱码；在任何输出前切到 UTF-8。
# stderr 也必须切：用法错误走 stderr，不切会成一串问号，看不出错在哪。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

# 默认检查目标：源码包与工具目录，与 check_docstrings.py 保持一致
DEFAULT_TARGETS: tuple[str, ...] = ("stockgroup", "tools")

# 跳过目录：第三方与缓存，与其它检查器口径一致
SKIP_DIR_NAMES: frozenset[str] = frozenset({"vendor", "__pycache__", ".git", ".venv"})

# 汉字区间：用于判定注释是否为中文（R-03）
CJK_PATTERN: re.Pattern[str] = re.compile(r"[\u4e00-\u9fff]")


def iter_python_files(targets: tuple[Path, ...]) -> list[Path]:
    """收集待检查的 Python 文件。

    功能：
        目标是文件且后缀为 .py 时直接收下；是目录则递归收集其下 .py，
        并跳过 SKIP_DIR_NAMES 里的目录（vendor 里是第三方轮子，不该被本项目规范约束）。

    参数：
        targets: 目标目录或文件路径列表。

    返回：
        按路径排序去重后的 .py 文件列表；目标不存在时该项被跳过。

    异常：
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


def is_dataclass_node(node: ast.ClassDef) -> bool:
    """判断一个类定义是否被 `@dataclass` 装饰。

    功能：
        兼容 `@dataclass`、`@dataclass()`、`@dataclass(frozen=True)` 与
        `@dataclasses.dataclass` 四种写法——都取装饰器表达式的末端名字比对。

    参数：
        node: 类定义节点。

    返回：
        是 dataclass 时返回 True，否则 False。

    异常：
        无。

    副作用：
        无（纯函数）。
    """
    for decorator in node.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        name = ""
        if isinstance(target, ast.Name):
            name = target.id
        elif isinstance(target, ast.Attribute):
            name = target.attr
        if name == "dataclass":
            return True
    return False


def _inline_comment_of(source_lines: list[str], line_no: int) -> str:
    """取出某行（1-based）的行尾内联注释文本。

    功能：
        从行尾往前找 `#`，但要避开字符串内部的 `#`——这里不可能完美解析
        （注释与字符串的区分需要完整词法分析），因此采用保守做法：
        只有 `#` 前面是空白或行首时才当作注释起始，字符串里紧贴字符的 `#` 不算。

    参数：
        source_lines: 文件按行切分的列表（无换行符）。
        line_no: 1-based 行号。

    返回：
        注释正文（已 strip）；没有内联注释时返回空串。

    异常：
        无；行号越界时返回空串。

    副作用：
        无（纯函数）。
    """
    if line_no < 1 or line_no > len(source_lines):
        return ""
    line = source_lines[line_no - 1]
    cursor = 0
    while True:
        position = line.find("#", cursor)
        if position == -1:
            return ""
        if position == 0 or line[position - 1] in " \t":
            return line[position + 1 :].strip()
        cursor = position + 1


def _has_preceding_comment(source_lines: list[str], line_no: int) -> bool:
    """判断某行（1-based）的上一行是否为纯注释行。

    功能：
        允许把字段注释写在字段上一行（多行说明或同类字段对齐注释的常见写法）。

    参数：
        source_lines: 文件按行切分的列表。
        line_no: 字段所在的 1-based 行号。

    返回：
        上一行 strip 后以 `#` 开头时为 True。

    异常：
        无；行号为 1 时返回 False。

    副作用：
        无（纯函数）。
    """
    if line_no <= 1 or line_no - 2 >= len(source_lines):
        return False
    return source_lines[line_no - 2].strip().startswith("#")


def find_uncommented_dataclass_fields(source: str, path_label: str) -> list[str]:
    """在一个源文件里找出缺中文注释的 dataclass 字段。

    功能：
        解析 AST → 遍历 dataclass 类 → 对每个 `AnnAssign`（带类型标注的字段）
        依次检查行尾内联注释与上一行注释，两者都无（或都有但无汉字）即记为问题。

    参数：
        source: 该文件的完整源码文本。
        path_label: 用于结果展示的文件路径字符串。

    返回：
        形如 "路径:行号 类名.字段名" 的问题列表；语法错误时返回单条语法错误说明。

    异常：
        无。语法错误被捕获后转为问题条目，避免一个坏文件中断整轮检查。

    副作用：
        无。
    """
    try:
        tree = ast.parse(source, filename=path_label)
    except SyntaxError as err:
        return [f"{path_label}:{err.lineno} 语法错误，无法解析: {err.msg}"]

    source_lines = source.splitlines()
    problems: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef) or not is_dataclass_node(node):
            continue
        for statement in node.body:
            if not isinstance(statement, ast.AnnAssign):
                continue
            # 只关心普通字段名；下标/属性等复杂目标（项目里不会出现）跳过
            if not isinstance(statement.target, ast.Name):
                continue
            field_name = statement.target.id
            comment = _inline_comment_of(source_lines, statement.lineno)
            if not comment and _has_preceding_comment(source_lines, statement.lineno):
                # 上一行是注释时取其文本用于中文判定
                comment = source_lines[statement.lineno - 2].strip().lstrip("#").strip()
            if comment and CJK_PATTERN.search(comment):
                continue
            problems.append(f"{path_label}:{statement.lineno} {node.name}.{field_name}")
    return problems


def main(argv: list[str]) -> int:
    """脚本入口：遍历目标并打印缺注释的 dataclass 字段。

    功能：
        支持 `--root <路径>` 指定仓库根（与 check_sql.py 一致），也支持直接给
        目标路径（与 check_docstrings.py 一致）。无法识别的选项判为用法错误并退出 2，
        不做静默忽略——参数被悄悄丢掉时检查器照常扫默认目录并返回 0，
        看起来像「通过」，实际样本目录根本没被检查。

    参数：
        argv: 命令行参数列表，第 0 项是脚本名。

    返回：
        进程退出码：0 通过、1 存在缺注释字段、2 用法错误。

    异常：
        无。

    副作用：
        向标准输出打印明细与汇总行，向标准错误打印用法错误（脚本工具输出，非日志）。
    """
    args = argv[1:]
    root = Path(".")
    targets_raw: list[str] = []
    index = 0
    while index < len(args):
        item = args[index]
        if item == "--root":
            if index + 1 >= len(args):
                print("D-01-EXT 用法错误：--root 缺少取值", file=sys.stderr)
                return 2
            root = Path(args[index + 1])
            index += 2
            continue
        if item.startswith("-"):
            print(
                f"D-01-EXT 用法错误：无法识别的选项 {item}。"
                "本脚本只接受 `--root <路径>` 与若干目标路径。",
                file=sys.stderr,
            )
            return 2
        targets_raw.append(item)
        index += 1

    raw_targets = targets_raw or list(DEFAULT_TARGETS)
    targets = tuple(root / item for item in raw_targets)
    files = iter_python_files(targets)

    if not files:
        # 目标不存在时不判失败，明确告知即可（与 check_docstrings.py 同口径）
        print(f"D-01-EXT 未找到可检查的 Python 文件，目标={raw_targets}")
        print("D-01-EXT 缺注释的 dataclass 字段数=0")
        return 0

    all_problems: list[str] = []
    for path in files:
        try:
            source = path.read_text(encoding="utf-8")
        except OSError as err:
            all_problems.append(f"{path}:0 无法读取: {err}")
            continue
        all_problems.extend(find_uncommented_dataclass_fields(source, str(path)))

    for problem in all_problems:
        print(problem)

    print(f"D-01-EXT 共检查 {len(files)} 个文件")
    print(f"D-01-EXT 缺注释的 dataclass 字段数={len(all_problems)}")
    return 0 if not all_problems else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
