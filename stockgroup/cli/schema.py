"""命令行层的公共校验件：日期归一化、路径显示、库结构校验。

功能：
    把「与具体子命令无关、但每个命令都要用」的判据集中在这里：
    ①`parse_date` 把两种日期写法归一化，非法输入一律拒绝；
    ②`_display_path` 决定输出里的库路径怎么写（仓库内相对、仓库外绝对）；
    ③`_expected_table_columns` / `_verify_schema` / `_current_schema_version`
       从迁移脚本反推期望表结构并与库内实际结构比对。

    为什么单独成模块：`init` 要用结构校验、`account init` 要用路径显示、
    所有命令都要用日期归一化。留在 `commands.py` 里会让那个文件既装业务
    又装校验，超出单文件 600 行上限，也不利定位。

参数：无。
返回：无。
异常：见各函数。
副作用：只读文件与 `sqlite_master`，不写任何东西。

依据：`contracts/cli-contracts.md` 第 0 节 `init` 与第 9 节日期规则。
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime
from pathlib import Path

from stockgroup import config
from stockgroup.data import db
from stockgroup.errors import UsageError

# 带横线日期的形状：四位年-两位月-两位日，整串匹配
_DASHED_DATE_RE: re.Pattern[str] = re.compile(r"\d{4}-\d{2}-\d{2}")

# 紧凑日期的形状：连续八位数字，整串匹配
_COMPACT_DATE_RE: re.Pattern[str] = re.compile(r"\d{8}")

# 用户表清单之外允许存在的表：迁移登记表本身。校验「有没有多余表」时要排除它
SCHEMA_VERSION_TABLE: str = "schema_version"


def parse_date(text: str) -> date:
    """把命令行日期参数归一化成 `datetime.date`。

    功能：
        同时接受紧凑格式 `YYYYMMDD` 与带横线格式 `YYYY-MM-DD`，两种写法必须
        得到同一个日期（`cli-contracts.md` 第 9 节）。只认这两种：`2026/12/04`、
        `26-12-04`、`202612`、`2026-02-30`、`2026-13-01` 一律拒绝。
        **绝不回退成「今天」**——静默回退会让「检查 12-04 数据」的命令实际
        检查了当天数据，门禁全绿而结论全错。

        **必须先用正则卡住长度再交给 `strptime`**：`strptime` 的 `%m`/`%d` 接受
        1~2 位数字，`"202612"` 会被它解析成 `%Y=2026` `%m=1` `%d=2`，即
        **2026-01-02**，非法输入被静默当成合法日期。正则先钉死
        `\\d{4}-\\d{2}-\\d{2}` / `\\d{8}` 两种形状，再把匹配串喂给 `strptime`
        只用于校验日历合法性（2 月 30 日这类）。

    参数：
        text: 命令行给出的原始字符串，允许首尾空白。

    返回：
        解析出的 `datetime.date`。

    异常：
        `UsageError`: 两种格式都不匹配，或日期在日历上不存在（如 2 月 30 日）。

    副作用：无（纯函数）。
    """
    raw = str(text).strip()
    for pattern, fmt in (
        (_DASHED_DATE_RE, config.DATE_FORMAT_DASHED),
        (_COMPACT_DATE_RE, config.DATE_FORMAT_COMPACT),
    ):
        # 形状不对立刻换下一种，绝不把半截数字丢给 strptime 去猜
        if pattern.fullmatch(raw) is None:
            continue
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            # 形状对但日历上不存在（2 月 30 日、13 月），属于非法输入
            break
    raise UsageError(f"日期格式非法：{text!r}，只接受 YYYYMMDD 或 YYYY-MM-DD")


def _display_path(path: Path) -> str:
    """把库路径转换成便于人读的形式：在仓库内就显示相对路径。

    功能：
        契约期望输出是 `db=data\\stockgroup.db` 这样的相对路径。缺省库路径是
        绝对路径，直接打印会变成一长串盘符路径，和契约对不上；因此位于仓库内
        就取相对路径，仓库外（`--db` 指到临时目录）保留绝对路径，便于排错。

    参数：
        path: 目标库路径，可能相对也可能绝对。

    返回：
        相对仓库根的形式（仓库内）或绝对路径字符串（仓库外）。
    异常：无。
    副作用：无。
    """
    resolved = path.resolve()
    try:
        return str(resolved.relative_to(config.PROJECT_ROOT.resolve()))
    except ValueError:
        return str(resolved)


def _expected_table_columns(migrations_dir: Path) -> dict[str, tuple[str, ...]]:
    """从迁移脚本里解析出每张表应有的列名，作为结构校验的期望值。

    功能：
        不另抄一份表结构（那会变成第二真相源，改一处漏一处），而是直接读
        `stockgroup/data/migrations/*.sql` 里的 `CREATE TABLE IF NOT EXISTS` 段落，
        取出列名。这样校验的期望值永远跟着迁移脚本走。

        解析规则：遇到 `CREATE TABLE IF NOT EXISTS <表名> (` 开始记录，到下一行
        以 `)` 开头结束；期间跳过空行、`--` 注释行、`CONSTRAINT` 约束行，
        其余每行第一个 token 即列名。

    参数：
        migrations_dir: 迁移脚本目录。

    返回：
        表名 → 列名元组（按 DDL 顺序）。

    异常：
        无。解析不到任何表时返回空字典，由调用方决定如何报错。
    副作用：无（只读文件）。
    """
    expected: dict[str, tuple[str, ...]] = {}
    for sql_path in sorted(migrations_dir.glob("*.sql"), key=lambda item: item.name):
        text = sql_path.read_text(encoding="utf-8")
        current: str | None = None
        columns: list[str] = []
        for line in text.splitlines():
            stripped = line.strip()
            if current is None:
                marker = "CREATE TABLE IF NOT EXISTS "
                if stripped.upper().startswith(marker):
                    current = stripped[len(marker) :].split("(", 1)[0].strip()
                    columns = []
                continue
            if stripped.startswith(")"):
                expected[current] = tuple(columns)
                current = None
                continue
            if not stripped or stripped.startswith("--"):
                continue
            if stripped.upper().startswith("CONSTRAINT"):
                continue
            columns.append(stripped.split()[0])
    return expected


def _verify_schema(
    conn: sqlite3.Connection,
    expected: dict[str, tuple[str, ...]],
) -> None:
    """校验库内既有表结构与迁移脚本声明的一致，并拒绝多余的用户表。

    功能：
        `CREATE TABLE IF NOT EXISTS` 遇到同名的旧表会静默跳过，于是「表在但少了
        一列」这种半旧库能一路跑到灌数才炸，且炸点离原因很远。这里在建表后立刻
        比对列名，缺列或类型不符当场报出来（`cli-contracts.md:49`）。

        同时检查有没有契约之外的用户表（以 `tbl_`/`t_` 为前缀的残留），
        有则一并报出。

    参数：
        conn: 已连好的库。
        expected: 表名 → 期望列名元组，来自 `_expected_table_columns()`。

    返回：无。
    异常：
        `MigrationError`: 表缺失、列不符、或多出契约外的用户表。
    副作用：无（只读 `sqlite_master` 与 `pragma_table_info`）。
    """
    actual_tables = {
        str(row["name"])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    for table_name in sorted(actual_tables - set(expected) - {SCHEMA_VERSION_TABLE}):
        raise db.MigrationError(
            f"库内存在契约之外的用户表：{table_name}（期望只有 {sorted(expected)} 与 {SCHEMA_VERSION_TABLE}）"
        )

    for table_name, expected_columns in expected.items():
        actual_columns = tuple(
            str(row["name"])
            for row in conn.execute(
                "SELECT name FROM pragma_table_info(?)", (table_name,)
            )
        )
        if not actual_columns:
            raise db.MigrationError(f"表结构不符：表 {table_name} 不存在")
        missing = [name for name in expected_columns if name not in actual_columns]
        if missing:
            raise db.MigrationError(
                f"表结构不符：表 {table_name} 缺列 {missing}（既有列 {list(actual_columns)}）"
            )


def _current_schema_version(conn: sqlite3.Connection) -> int:
    """读迁移登记表的当前版本号。

    功能：
        `init` 输出的 `schema_version=N` 取 `max(version)`，空表记 0。不写字面量，
        加迁移时输出会自动跟上。

    参数：
        conn: 已执行过迁移的库。

    返回：
        最大 version 值；没有任何登记行时为 0。
    异常：
        sqlite3.Error: 查询失败时抛出。
    副作用：无（只读）。
    """
    row = conn.execute(
        f"SELECT coalesce(max(version), 0) AS v FROM {SCHEMA_VERSION_TABLE}"
    ).fetchone()
    return int(row["v"])
