"""SQLite 连接与事务的唯一入口。

功能：
    全仓库只允许经本模块的 `connect()` 拿连接，好处是把规范 3.1 的四条硬规则
    集中在一处，任何人新增模块都不会漏掉：

    1. 每连接 `PRAGMA foreign_keys = ON;` —— SQLite 默认**不**校验外键，
       不显式开启时 `trade.account_id`、`ratchet.account_id` 这些外键只是装饰，
       写进一个不存在的账户也不报错，账户对账会静默错账。
    2. 写事务统一 `BEGIN IMMEDIATE` —— 默认的 `BEGIN` 是延迟锁，先读后写时锁升级
       可能失败（SQLITE_BUSY），流水线里「先查后写」的写法很常见，用 IMMEDIATE
       在事务开始就取得写锁，把冲突前移，避免半途失败留脏数据。
    3. `timeout=5000` —— 多进程（流水线各阶段）偶发争锁时等 5 秒而不是立刻报错。
    4. `PRAGMA journal_mode = WAL;` —— 读写不互斥，读侧（报告渲染、校验）与
       写侧（灌库、成交落账）可并发；不选默认的 DELETE 是因为它整库加锁。

    另外提供 `apply_migrations()` 按文件名顺序执行迁移脚本，以及
    `count_user_tables()` 供 `init` 输出 `tables=N`——**N 从 sqlite_master 数出来，
    不写死字面量**（规范 §3.6 判据型数字不许写死）。

参数：无。
返回：无。
异常：`MigrationError` 在迁移脚本执行失败时抛出。
副作用：
    会创建库文件与 `-wal`/`-shm` 旁文件；`-wal`/`-shm` 已在 `.gitignore` 排除，
    不进版本库（规范 3.1-3）。

依据：规范 v1.1 §3.1-1/2/3/4；plan.md 第 59 行「连接与事务」；data-model.md §2.8。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

# 默认库文件路径，相对仓库根；运行期产物目录 data/ 不进 git
DEFAULT_DB_PATH: str = "data/stockgroup.db"

# 迁移脚本目录，**包内**路径；仓库根的 data/migrations 是运行期目录，两者同名不同物
MIGRATIONS_DIR: str = "stockgroup/data/migrations"

# 争锁等待毫秒数；流水线各阶段偶发同库并发，5 秒足够跨过一次灌库的瞬时持锁
SQLITE_TIMEOUT_MS: int = 5000

# schema_version 表名；建表语句只在这里出现一次，供迁移执行器与计数复用
SCHEMA_VERSION_TABLE: str = "schema_version"


class MigrationError(RuntimeError):
    """迁移脚本执行失败。

    功能：
        把「哪个文件的哪一步失败」连同原始 SQLite 错误一起抛出，避免上层只看到
        一个裸 `sqlite3.OperationalError` 而不知道是哪个 migration 挂的。

    参数：
        继承自 `RuntimeError`，无额外字段；消息里必须带文件名。

    返回：无。
    异常：无。
    副作用：无。
    """


def connect(db_path: str | Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """打开数据库连接并落实四条连接级硬规则。

    功能：
        建父目录 → 连接 → 开外键 → 设 WAL → 关掉隐式事务管理。
        关闭 `isolation_level`（置 None）是关键：默认模式下 sqlite3 会自己
        在 DML 前偷偷 `BEGIN`，与我们要显式发的 `BEGIN IMMEDIATE` 撞车，
        报 `cannot start a transaction within a transaction`。

    参数：
        db_path: 库文件路径或 `:memory:`；父目录不存在时自动创建。

    返回：
        已配置好的连接；`row_factory` 设为 `sqlite3.Row`，可按列名取值。

    异常：
        sqlite3.OperationalError: 路径不可写或库文件损坏时抛出。

    副作用：
        可能创建库文件目录与 `-wal`/`-shm` 旁文件。
    """
    path_text = str(db_path)
    # :memory: 与 file: URI 没有父目录可建，且 WAL 对内存库无意义，需跳过落盘相关步骤
    is_memory = path_text == ":memory:" or path_text.startswith("file:")
    if not is_memory:
        Path(path_text).parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(path_text, timeout=SQLITE_TIMEOUT_MS / 1000)
    conn.row_factory = sqlite3.Row
    # 关掉 sqlite3 模块的隐式事务：我们自己发 BEGIN IMMEDIATE，双重 BEGIN 会报错
    conn.isolation_level = None

    # 外键默认为 OFF，不显式开则 trade/ratchet 的外键约束完全不生效
    conn.execute("PRAGMA foreign_keys = ON;")
    if not is_memory:
        # WAL 让读写不互斥；内存库不支持也没有意义，跳过
        conn.execute("PRAGMA journal_mode = WAL;")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """在一个 `BEGIN IMMEDIATE` 写事务里执行调用方代码。

    功能：
        进入时立刻取写锁，正常退出提交，抛异常则整体回滚并原样抛出——
        不做「吞异常继续」的处理，否则迁移或成交落账失败会被静默当成成功。

    参数：
        conn: 由 `connect()` 取得的连接。

    返回：
        生成器，yield 同一个连接对象供调用方执行语句。

    异常：
        原样向外抛出调用方代码里的任何异常；回滚后不会包装异常类型。

    副作用：
        提交或回滚数据库事务。
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        # 用 BaseException 而非 Exception：KeyboardInterrupt 也要先回滚再退出，
        # 否则中断会留下一个未结束的写事务，把库锁住直到连接关闭。
        conn.rollback()
        raise
    else:
        conn.commit()


def ensure_schema_version_table(conn: sqlite3.Connection) -> None:
    """建迁移登记表 `schema_version`（若不存在）。

    功能：
        记录已执行的迁移文件，供 `apply_migrations()` 跳过重复项。表本身也算一张
        用户表，`init` 输出的 `tables=N` 里包含它。

    参数：
        conn: 已开启外键的连接；本函数自己开事务。

    返回：
        无。

    异常：
        sqlite3.Error: 建表失败时抛出。

    副作用：
        在库内创建 `schema_version` 表。
    """
    with transaction(conn):
        conn.execute(
            f"""
            -- 迁移执行登记表：每个迁移文件一行，重复执行时按 version 跳过
            CREATE TABLE IF NOT EXISTS {SCHEMA_VERSION_TABLE} (
                -- 迁移序号，取自文件名前缀，主键保证同一序号只执行一次
                version    INTEGER PRIMARY KEY,
                -- 迁移文件名，如 '004_建口径表.sql'，便于人工核对
                file_name  TEXT NOT NULL,
                -- 执行完成时刻，UTC，'YYYY-MM-DD HH:MM:SS'
                applied_at TEXT NOT NULL
            )
            """
        )


def count_user_tables(conn: sqlite3.Connection) -> int:
    """数出库内全部用户表（含 `schema_version`，排除 sqlite 内部表）。

    功能：
        `init` 的 `tables=N` 必须由这个函数给出，不许写死 8——表数会随迁移增加，
        写死会让验收数字永远「通过」而实际已偏离（规范 §3.6 判据型数字不许写死）。

    参数：
        conn: 任意已连接的目标库。

    返回：
        用户表数量。

    异常：
        sqlite3.Error: 查询失败时抛出。

    副作用：
        无，只读 `sqlite_master`。
    """
    row = conn.execute(
        "SELECT count(*) AS n FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchone()
    return int(row["n"])


def apply_migrations(
    conn: sqlite3.Connection, migrations_dir: str | Path = MIGRATIONS_DIR
) -> list[str]:
    """按文件名顺序执行迁移脚本，跳过已登记的文件。

    功能：
        逐个 `.sql` 文件：读文本 → 取文件名前缀为 version → 已在 `schema_version`
        则跳过 → 否则在**一个** `BEGIN IMMEDIATE` 事务里 `executescript` 并登记。
        一个文件一个事务，失败即整文件回滚（规范 3.1-2），不会留下半套表。

    参数：
        conn: 由 `connect()` 取得的连接。
        migrations_dir: 迁移脚本目录，默认包内路径。

    返回：
        本次实际执行的文件名列表，按执行顺序；全部已执行过时返回空列表。

    异常：
        MigrationError: 目录不存在、文件名无序号前缀、或脚本执行失败时抛出，
            消息里带文件名与原始错误。

    副作用：
        在库内建表、插初值，并写 `schema_version` 登记行。
    """
    directory = Path(migrations_dir)
    if not directory.is_dir():
        raise MigrationError(f"迁移脚本目录不存在：{directory}")

    ensure_schema_version_table(conn)
    applied: list[str] = []
    for sql_path in sorted(directory.glob("*.sql"), key=lambda item: item.name):
        prefix = sql_path.name.split("_", 1)[0]
        if not prefix.isdigit():
            raise MigrationError(f"迁移文件名缺少数字序号前缀：{sql_path.name}")
        version = int(prefix)

        exists = conn.execute(
            f"SELECT 1 FROM {SCHEMA_VERSION_TABLE} WHERE version = ?", (version,)
        ).fetchone()
        if exists is not None:
            continue

        sql_text = sql_path.read_text(encoding="utf-8")
        try:
            # executescript 会自己发 COMMIT，与显式事务冲突；
            # 因此这里逐条拆分执行，保证整文件包在同一个 BEGIN IMMEDIATE 里。
            with transaction(conn):
                for statement in _split_sql_statements(sql_text):
                    conn.execute(statement)
                conn.execute(
                    f"INSERT INTO {SCHEMA_VERSION_TABLE} (version, file_name, applied_at) "
                    "VALUES (?, ?, datetime('now'))",
                    (version, sql_path.name),
                )
        except sqlite3.Error as err:
            raise MigrationError(f"迁移 {sql_path.name} 执行失败：{err}") from err
        applied.append(sql_path.name)
    return applied


def _split_sql_statements(sql_text: str) -> list[str]:
    """把 SQL 文本按分号拆成单条语句，剔除注释与空语句。

    功能：
        不用 `executescript`（它会隐式提交并绕过显式事务），改用逐条 `execute`。
        拆分时先整行剔除 `--` 注释行，再按 `;` 切分，最后丢掉空白项。

    参数：
        sql_text: 整个 .sql 文件文本。

    返回：
        非空语句列表，保持原顺序。

    异常：
        无（语法错误留给 sqlite3 在执行时抛）。

    副作用：
        无（纯函数）。
    """
    without_comments = "\n".join(
        line for line in sql_text.splitlines() if not line.strip().startswith("--")
    )
    return [chunk.strip() for chunk in without_comments.split(";") if chunk.strip()]
