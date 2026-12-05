"""D-09 检查器：SQL 字段注释、foreign_keys、WAL 残留。

对应规范 v1.1 第 4 节 D-09（L656-672），三项合并为一次运行：
    ① `.sql` 里 CREATE TABLE 的每个字段行，其上一行必须是 `--` 中文注释；
    ② 全仓库 `PRAGMA foreign_keys` 至少命中一处（规范 3.1-1 要求每连接开启）；
    ③ 仓库内不得残留 `*-wal` / `*-shm`（规范 3.1-3 要求 WAL 文件不进版本库）。

为什么用 Python 而不是 awk + grep：
    awk 版在 Windows/Git-Bash 下对 UTF-8 BOM 与 CRLF 的字段行判定不稳，
    且「上一行是注释」这类逐行状态判断用脚本表达更可靠。

用法：
    <python> tools/check_sql.py [--root 仓库根]

副作用：
    无。只读文件，不写文件，不联网。

退出码：
    0 表示三项全过；1 表示任一项不通过。
"""

import sys
from pathlib import Path

# Windows 控制台默认 GBK，直接打印中文会乱码；在任何输出前切到 UTF-8。
# stderr 也必须切：用法错误与门禁提示走 stderr，不切会成一串问号，看不出错在哪。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

# SQL 迁移脚本目录，相对仓库根。
# 方案定的是包内路径 stockgroup/data/migrations（见 specs/001-stockgroup-pipeline/plan.md 源码结构），
# 不是仓库根的 data/migrations（那是运行期产物目录，不进 git）。
MIGRATIONS_DIR: str = "stockgroup/data/migrations"

# 兼容旧路径：两个目录都扫，避免迁移脚本放哪儿被漏检
MIGRATIONS_DIR_FALLBACK: str = "data/migrations"

# 查找 PRAGMA foreign_keys 的搜索目录
PRAGMA_SEARCH_DIRS: tuple[str, ...] = ("stockgroup", "tools", "data")

# 跳过目录：第三方与缓存
SKIP_DIR_NAMES: frozenset[str] = frozenset({"vendor", "__pycache__", ".git", ".venv"})


def normalize_line(raw: str) -> str:
    """去掉 BOM、行尾空白与 CRLF 残留。

    Args:
        raw: 原始行文本。

    Returns:
        去除首尾空白与 BOM 后的行文本。

    Raises:
        无。

    副作用：
        无。
    """
    return raw.replace("\ufeff", "").strip()


def is_comment_line(line: str) -> bool:
    """判断该行是否为 SQL 注释行。

    Args:
        line: 已归一化的行文本。

    Returns:
        以 `--` 开头时返回 True。

    Raises:
        无。

    副作用：
        无。
    """
    return line.startswith("--")


def is_inline_comment(line: str) -> bool:
    """判断该行是否为行内注释（对已归一化行，仅看其内部是否含 `--`）。

    Args:
        line: 已归一化的行文本。

    Returns:
        非注释行但含 `--` 时返回 True，用于把行内注释当作已注释行。

    Raises:
        无。

    副作用：
        无。
    """
    return "--" in line and not line.startswith("--")


def collect_create_table_columns(sql_text: str) -> list[tuple[int, str, str]]:
    """抽出一个 SQL 文件里所有 CREATE TABLE 的字段行。

    Args:
        sql_text: 整个 .sql 文件文本。

    Returns:
        (行号, 表名, 行文本) 三元组列表，只含字段定义行与内联约束行。

    Raises:
        无。

    副作用：
        无。
    """
    rows: list[tuple[int, str, str]] = []
    current_table: str = ""
    depth: int = 0
    for index, raw in enumerate(sql_text.splitlines(), start=1):
        line = normalize_line(raw)
        if not line:
            continue
        upper = line.upper()
        if upper.startswith("CREATE TABLE"):
            depth = 1
            # 表名取 IF NOT EXISTS 之后或 CREATE TABLE 之后的第一个词
            tokens = line.replace("(", " ").replace("IF NOT EXISTS", " ").split()
            current_table = tokens[2] if len(tokens) > 2 else "<未知>"
            continue
        if depth == 0:
            continue
        if line.startswith(")"):
            depth = 0
            current_table = ""
            continue
        if is_comment_line(line):
            continue
        # 字段行与表级约束行（PRIMARY KEY/UNIQUE/FOREIGN KEY 等）都要求带注释，
        # 因此这里不区分类型，统一收集
        rows.append((index, current_table, line))
    return rows


def check_sql_comments(migrations_dir: Path) -> list[str]:
    """检查每个字段行上一行是否为 `--` 注释。

    Args:
        migrations_dir: 迁移脚本目录。

    Returns:
        问题列表，格式 "文件:行号 表名 字段行缺注释"。

    Raises:
        无。

    副作用：
        无。
    """
    return check_sql_comments_multi([migrations_dir])


def check_sql_comments_multi(migrations_dirs: list[Path]) -> list[str]:
    """检查多个迁移目录下所有 .sql 的字段行注释。

    Args:
        migrations_dirs: 迁移脚本目录列表，不存在或非目录的项被跳过。

    Returns:
        问题列表，格式 "文件:行号 表名 字段行缺注释"；目录全不存在时返回空列表。

    Raises:
        无。

    副作用：
        无。
    """
    problems: list[str] = []
    for migrations_dir in migrations_dirs:
        problems.extend(_check_one_dir(migrations_dir))
    return problems


def _check_one_dir(migrations_dir: Path) -> list[str]:
    """检查单个迁移目录下所有 .sql 的字段行注释。

    Args:
        migrations_dir: 单个迁移脚本目录。

    Returns:
        该目录下的问题列表。

    Raises:
        无。

    副作用：
        无。
    """
    problems: list[str] = []
    if not migrations_dir.is_dir():
        return problems
    for path in sorted(migrations_dir.glob("*.sql")):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as err:
            problems.append(f"{path}:0 无法读取: {err}")
            continue
        lines = [normalize_line(item) for item in text.splitlines()]
        for line_no, table, line in collect_create_table_columns(text):
            if is_inline_comment(line):
                continue
            previous = lines[line_no - 2] if line_no >= 2 else ""
            if is_comment_line(previous):
                continue
            problems.append(f"{path.name}:{line_no} {table} 字段行缺注释: {line[:40]}")
    return problems


def find_pragma_foreign_keys(root: Path) -> list[str]:
    """找出真正执行了 `PRAGMA foreign_keys` 的文件。

    只认「代码里出现该 PRAGMA 且该行不是注释」的情况，并按文件名排除
    检查器自身——否则本脚本自己的说明文字会被算成一次命中，形成假阳性。

    Args:
        root: 仓库根目录。

    Returns:
        命中文件的相对路径列表，按路径排序。

    Raises:
        无。

    副作用：
        无，只读文件。
    """
    hits: list[str] = []
    for name in PRAGMA_SEARCH_DIRS:
        directory = root / name
        if not directory.is_dir():
            continue
        for path in directory.rglob("*.py"):
            if any(part in SKIP_DIR_NAMES for part in path.parts):
                continue
            if path.name.startswith("check_"):
                # 检查器自身会提到该 PRAGMA，不能计入
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            for raw in text.splitlines():
                line = raw.strip()
                if line.startswith("#"):
                    continue
                if "PRAGMA foreign_keys" in line:
                    hits.append(str(path.relative_to(root)))
                    break
    return sorted(set(hits))


def find_wal_files(root: Path) -> list[str]:
    """找出仓库内的 WAL 与 SHM 残留文件。

    Args:
        root: 仓库根目录。

    Returns:
        相对路径字符串列表。

    Raises:
        无。

    副作用：
        无，只读目录项。
    """
    found: list[str] = []
    for pattern in ("*-wal", "*-shm"):
        for path in root.rglob(pattern):
            if any(part in SKIP_DIR_NAMES for part in path.parts):
                continue
            found.append(str(path.relative_to(root)))
    return sorted(set(found))


def main(argv: list[str]) -> int:
    """脚本入口：跑 D-09 三项并打印汇总行。

    Args:
        argv: 命令行参数，仅支持 `--root <路径>` 指定仓库根，默认为当前目录。
            任何其它参数（含位置参数）都会判为用法错误并退出，不做静默忽略。

    Returns:
        进程退出码，0 为通过、1 为存在问题、2 为用法错误。

    Raises:
        无。

    副作用：
        向标准输出打印明细与汇总行，向标准错误打印用法错误（脚本工具输出，非日志）。
    """
    root = Path(".")
    args = argv[1:]
    if "--root" in args:
        position = args.index("--root")
        if position + 1 < len(args):
            root = Path(args[position + 1])
    # 逐项核对参数：除 --root 及其取值外一律视为用法错误。
    # 不做静默忽略——位置参数被悄悄丢弃时，检查器照常扫当前目录并返回 0，
    # 看起来像「通过」，实际样本目录根本没被检查，比直接报错更误导验收。
    known: set[str] = {"--root"}
    unknown: list[str] = []
    skip_next = False
    for index, item in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if item == "--root":
            if index + 1 >= len(args):
                print("D-09 用法错误：--root 缺少取值", file=sys.stderr)
                return 2
            skip_next = True
            continue
        if item not in known:
            unknown.append(item)
    if unknown:
        print(
            "D-09 用法错误：无法识别的参数 "
            + " ".join(unknown)
            + "。本脚本只接受 `--root <路径>`；"
            "要检查某个样本目录请写成 `--root <该目录>`，位置参数不会被当成目录。",
            file=sys.stderr,
        )
        return 2

    migrations_dirs = [root / MIGRATIONS_DIR, root / MIGRATIONS_DIR_FALLBACK]
    comment_problems = check_sql_comments_multi(migrations_dirs)
    for item in comment_problems:
        print(item)
    pragma_hits = find_pragma_foreign_keys(root)
    wal_files = find_wal_files(root)
    for item in wal_files:
        print(f"WAL 残留: {item}")

    passed = (
        not comment_problems
        and len(pragma_hits) >= 1
        and not wal_files
    )
    existing_dirs = [item for item in migrations_dirs if item.is_dir()]
    if not existing_dirs:
        print(
            f"D-09 提示：{MIGRATIONS_DIR} 与 {MIGRATIONS_DIR_FALLBACK} 都不存在，"
            "字段注释检查未执行"
        )
    for item in pragma_hits:
        print(f"PRAGMA foreign_keys 命中于: {item}")

    print(
        f"D-09 SQL 注释缺项={len(comment_problems)}  "
        f"PRAGMA foreign_keys 命中={len(pragma_hits)}  WAL 残留={len(wal_files)}"
    )
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
