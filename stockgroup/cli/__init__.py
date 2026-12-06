"""命令行入口：作为包对外只暴露 `main` 与解析器装配件。

功能：
    原 `stockgroup/cli.py` 单文件 701 行超出单文件 600 行上限，按开发经理
    2026-12-06 裁定拆成包，**纯搬移、不改逻辑、不改措辞**：

    - `parser.py`：子命令与选项注册（`build_parser`、`SUBCOMMAND_PURPOSE`、
      `_ArgumentParser`、`_add_common_options`）
    - `schema.py`：日期归一化与库结构校验（`parse_date`、`_display_path`、
      `_expected_table_columns`、`_verify_schema`、`_current_schema_version`）
    - `commands.py`：11 个 `cmd_*` 处理函数
    - 本文件：`main()`（参数解析 → 分发 → 异常翻退出码）与对外导出

    命令行调用方式完全不变：`python -m stockgroup <子命令> ...`；
    `from stockgroup.cli import main` 与 `from stockgroup.cli import parse_date`
    两条现存导入继续可用（`tests/unit/test_cli_dates.py:19` 用的是后者）。

参数：
    见各子命令的 `--help`；全局 `--db <path>` 覆盖库路径、`--json` 请求
    机器可读输出（本批仅解析并透传，尚未有命令使用）。

返回：
    `main()` 返回进程退出码，由 `__main__.py` 交给 `sys.exit()`。

异常：
    `UsageError` → 退出码 1；`MigrationError` / `GateFailure` → 2；
    `DataMissingError` → 3。以上都在 `main()` 内转成退出码，不向外抛。

副作用：
    写 `data/stockgroup.db`（或 `--db` 指定路径）及其 `-wal`/`-shm` 旁文件；
    向标准输出打印一行结果，向标准错误打印错误摘要。

依据：`contracts/cli-contracts.md` 第 0 节 `init`、第 0b 节 `account init`、
      第 8~17 行退出码表；`quickstart.md:30-53`。
"""

from __future__ import annotations

import sys

from stockgroup.cli.parser import build_parser
from stockgroup.cli.schema import parse_date
from stockgroup.data import db
from stockgroup.errors import DataMissingError, GateFailure, UsageError

__all__ = ["build_parser", "main", "parse_date"]


def main(argv: list[str] | None = None) -> int:
    """程序入口：解析参数、分发子命令、把异常翻成退出码。

    功能：
        把四类异常各自映射到契约里的退出码，任何一条路径都不静默吞掉：
        `UsageError` → 1、`MigrationError` / `GateFailure` → 2、
        `DataMissingError` → 3。未实现子命令暂时退 1 并打印「尚未实现」，
        便于在流水线里区分「还没写」与「写错」。

    参数：
        argv: 命令行参数列表（不含程序名）；None 时取 `sys.argv[1:]`。

    返回：
        进程退出码，取值 0/1/2/3。

    异常：
        无。所有项目异常都在此转成退出码。

    副作用：
        向标准输出/标准错误写文本。
    """
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    try:
        namespace = parser.parse_args(arguments)
    except UsageError as err:
        print(f"用法错误：{err}", file=sys.stderr)
        return 1
    except SystemExit as exc:  # --help 走这条路，argparse 内部已打印用法
        return int(exc.code or 0)

    handler = getattr(namespace, "handler", None)
    if handler is None:
        # 没有子命令（含只给了 `account` 没给子子命令）：打印用法，按用法错误处理
        parser.print_help()
        return 1

    try:
        return int(handler(namespace))
    except UsageError as err:
        print(f"用法错误：{err}", file=sys.stderr)
        return 1
    except db.MigrationError as err:
        print(f"迁移失败：{err}", file=sys.stderr)
        return 2
    except GateFailure as err:
        print(f"门禁失败：{err}", file=sys.stderr)
        return 2
    except DataMissingError as err:
        print(f"数据缺失：{err}", file=sys.stderr)
        return 3
    except NotImplementedError as err:
        print(f"尚未实现：{err}", file=sys.stderr)
        return 1
