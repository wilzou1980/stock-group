"""真库账本回填一次性脚本（依据 ledger-backfill-contracts.md）。

功能：
    把 `data/stockgroup.db` 的 `trade`/`holding`/`ratchet`/`stopcount` 四表与
    `account.cash_cents` 从空账本回填到 2026-12-11 状态。阶段 1 在账本四表全空时
    于一个事务里执行 S-1 seed 按表过滤后的 57 条语句；阶段 2 把 S-2 golden 的
    12-07 卖出决策交给既有 `settle_sells` 落库，不自行拼 SQL、不再套事务。

用法：
    <python> -X utf8 tools/backfill_ledger.py [--db PATH] [--json]

参数：
    --db PATH：目标库路径，缺省 `config.DB_PATH`；--json：只输出机器可读 JSON。

返回：
    无（脚本入口返回进程退出码）。

异常：
    任一前置校验失败、输入哈希不符或状态冲突都转成退出码 2，原因写到 stderr
    （`--json` 时写 stdout JSON），不向外抛未捕获异常；fail-closed 规则见契约 §二。

副作用：
    写目标库四表与 `account.cash_cents`；只读 seed / golden；不写
    `data/outputs/`、`data/collect/`、BOT 目录、switches.json 与 schema。

退出码：
    0 回填完成或已是目标状态；2 前置校验失败或状态冲突（零写入）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from datetime import date
from pathlib import Path
from typing import Any

# Windows 控制台默认 GBK，直接打印中文会乱码；在任何输出前切到 UTF-8
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

# 仓库根目录：本脚本位于 <根>/tools/backfill_ledger.py，故取上一级
_REPO_ROOT: Path = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    # 直接运行脚本时当前目录不一定是仓库根，补上以便导入 stockgroup 包
    sys.path.insert(0, str(_REPO_ROOT))

from stockgroup import config
from stockgroup.account import ledger
from stockgroup.account.models import SIDE_SELL
from stockgroup.account.settle import is_settleable, settle_sells
from stockgroup.cli import trader_run
from stockgroup.data import db
from stockgroup.errors import GateFailure
from stockgroup.traders import get_trader_class

# S-1 输入：12-04 三账户账本基线种子（硬编码路径，不吃任何命令行开关）
SEED_PATH: Path = _REPO_ROOT / "tests" / "fixtures" / "seed_20261204.sql"
# S-2 输入：12-07~12-11 五交易日账本基准 golden
GOLDEN_PATH: Path = _REPO_ROOT / "tests" / "golden" / "golden_week_20261207_11.json"
# S-1 锁定哈希（契约 §二）
SEED_SHA256: str = "e06eee9e14c192c4896e5ce1d14bd07ba22b0d1a693aeee4ebf906cfeb24f2f5"
# S-2 锁定哈希（契约 §二）
GOLDEN_SHA256: str = "9a0b87dc915fde2cfd2e57fc44d1b5e17327869a0eb163f32497b9f96746f4f0"
# 四张账本表，顺序固定用于计数与打印
LEDGER_TABLES: tuple[str, ...] = ("trade", "holding", "ratchet", "stopcount")
# 脚本依赖的表（缺任一即拒跑，避免在残缺库上写半套）
REQUIRED_TABLES: tuple[str, ...] = (
    "account",
    "trade",
    "holding",
    "ratchet",
    "stopcount",
)
# 阶段 1 seed 按表过滤后各表应有的条数（契约 §二）
SEED_TABLE_COUNTS: dict[str, int] = {
    "trade": 24,
    "holding": 6,
    "ratchet": 6,
    "stopcount": 18,
}
# 阶段 1 seed 中 account 现金 UPDATE 语句应有的条数（契约 §二）
SEED_ACCOUNT_UPDATE_COUNT: int = 3
# 阶段 1 seed 过滤后应保留的语句总数（24+6+6+18+3）
SEED_STATEMENT_TOTAL: int = 57
# 阶段 1 结束后三账户现金（分，契约 §二.5）
CASH_AFTER_PHASE1: dict[str, int] = {
    "leftlong": 81175,
    "right": 20000000,
    "rightlong": 926527,
}
# 阶段 2 结束（回填终态）三账户现金（分，契约 §3.2）
CASH_FINAL: dict[str, int] = {
    "leftlong": 81175,
    "right": 20000000,
    "rightlong": 7257458,
}
# 回填终态四表行数（契约 §3.2）
FINAL_COUNTS: dict[str, int] = {
    "trade": 25,
    "holding": 5,
    "ratchet": 5,
    "stopcount": 15,
}
# 七元组判重列（与 settle._trade_exists 同序）
SEVEN_TUPLE_COLUMNS: tuple[str, ...] = (
    "account_id",
    "code",
    "trade_date",
    "side",
    "qty",
    "price_raw_cents",
    "op_type",
)
# golden 卖出计划的数值列（与落库行逐项相等）
GOLDEN_NUMERIC_COLUMNS: tuple[str, ...] = (
    "qty",
    "price_raw_cents",
    "net_proceeds_cents",
    "fee_cents",
    "tax_cents",
)
# S-2 中承载 12-07 卖出成交的顶层键
GOLDEN_TRADES_KEY: str = "new_trades_after_1204"
# 阶段 2 固定时间戳（确定性常量，不取当前钟；契约 §3.1）
NOW_UTC: str = "2026-12-07 12:00:00"
# 三条结构线的类型取值（与 stopcount 表的 CHECK 一致）
STOPCOUNT_LINE_TYPES: tuple[str, ...] = ("止损价", "颈线", "吊灯")


def _sha256_file(path: Path) -> str:
    """计算文件的 sha256 十六进制摘要。

    功能：
        对锁定输入源做整文件哈希比对，字节级读取，不做换行转换。

    参数：
        path: 待计算的文件路径。

    返回：
        小写 sha256 十六进制字符串。

    异常：
        OSError: 文件不存在或不可读时抛出。

    副作用：无（只读文件）。
    """
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _split_statements(sql_text: str) -> list[str]:
    """把 SQL 文本按分号拆成单条语句，剔除注释与空语句。

    功能：
        与 `stockgroup/data/db.py:_split_sql_statements` 同口径：先整行剔除
        `--` 注释行，再按 `;` 切分并丢掉空白项；不用 `executescript`。

    参数：
        sql_text: 整个 .sql 文件文本。

    返回：
        非空语句列表，保持原顺序。

    异常：无（语法错误留给 sqlite3 在执行时抛）。

    副作用：无（纯函数）。
    """
    without_comments = "\n".join(
        line for line in sql_text.splitlines() if not line.strip().startswith("--")
    )
    return [chunk.strip() for chunk in without_comments.split(";") if chunk.strip()]


def _statement_head(statement: str) -> tuple[str, str] | None:
    """取一条 SQL 语句的动词与表名。

    功能：
        seed 按表过滤的判据：只认 `INSERT INTO <表>` 与 `UPDATE <表>` 两种开头，
        其余语句返回 `None` 由调用方忽略。

    参数：
        statement: 单条 SQL 语句文本。

    返回：
        `(动词大写, 表名小写)`；不是 INSERT/UPDATE 开头时返回 None。

    异常：无。

    副作用：无（纯函数）。
    """
    matched = re.match(
        r"^\s*(INSERT\s+INTO|UPDATE)\s+([A-Za-z_][A-Za-z0-9_]*)",
        statement,
        re.IGNORECASE,
    )
    if matched is None:
        return None
    # 动词统一大写、表名统一小写，便于与常量比较
    return matched.group(1).upper(), matched.group(2).lower()


def load_seed_statements() -> list[str]:
    """校验 S-1 哈希并按表过滤出 57 条账本语句。

    功能：
        读取 seed 原文 → 比对锁定 sha256 → 拆语句 → 只保留
        `trade/holding/ratchet/stopcount` 的 INSERT 与 `account` 的 UPDATE →
        断言总数 57、分表条数 24/6/6/18、account UPDATE 3 条。
        `bar` 的 7 条 INSERT 必被剔除（会撞真库唯一索引）。

    参数：无。

    返回：
        保留的语句列表，保持 seed 中的原顺序。

    异常：
        GateFailure: 哈希不符、语句不能按分号拆分、条数与分表计数不符时抛出。

    副作用：只读 seed 文件。
    """
    raw = SEED_PATH.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SEED_SHA256:
        raise GateFailure(f"S-1 seed 哈希不符：{SEED_PATH}（拒绝继续，零写入）")
    statements = _split_statements(raw.decode("utf-8"))
    # 过滤后的账本语句
    kept: list[str] = []
    # 按表累计的保留条数
    per_table: dict[str, int] = {name: 0 for name in LEDGER_TABLES}
    # account 现金 UPDATE 条数
    account_updates: int = 0
    for statement in statements:
        head = _statement_head(statement)
        if head is None:
            continue
        verb, table = head
        if verb == "INSERT INTO" and table in per_table:
            kept.append(statement)
            per_table[table] += 1
        elif verb == "UPDATE" and table == "account":
            kept.append(statement)
            account_updates += 1
    if len(kept) != SEED_STATEMENT_TOTAL:
        raise GateFailure(
            f"seed 按表过滤后条数 {len(kept)} != {SEED_STATEMENT_TOTAL}（拒绝继续，零写入）"
        )
    if per_table != SEED_TABLE_COUNTS:
        raise GateFailure(f"seed 分表条数不符：{per_table} != {SEED_TABLE_COUNTS}")
    if account_updates != SEED_ACCOUNT_UPDATE_COUNT:
        raise GateFailure(
            f"seed account UPDATE 条数 {account_updates} != {SEED_ACCOUNT_UPDATE_COUNT}"
        )
    return kept


def load_golden_trade() -> dict[str, Any]:
    """校验 S-2 哈希并取出唯一的那笔 12-07 卖出成交。

    功能：
        读取 golden 原文 → 比对锁定 sha256 → 解析 JSON →
        断言 `new_trades_after_1204` 恰好 1 条且 `side == '卖出'`，
        并检查脚本要用的键齐全。

    参数：无。

    返回：
        golden 里那笔成交的字典（含 id/account_id/code/name/side/qty/
        price_raw_cents/net_proceeds_cents/fee_cents/tax_cents/trade_date/
        op_type/reason 等键）。

    异常：
        GateFailure: 哈希不符、JSON 非法、条数不为 1、方向不是卖出或缺键时抛出。

    副作用：只读 golden 文件。
    """
    raw = GOLDEN_PATH.read_bytes()
    if hashlib.sha256(raw).hexdigest() != GOLDEN_SHA256:
        raise GateFailure(f"S-2 golden 哈希不符：{GOLDEN_PATH}（拒绝继续，零写入）")
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise GateFailure(f"S-2 golden 不是合法 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise GateFailure("S-2 golden 顶层必须是 JSON 对象")
    trades = data.get(GOLDEN_TRADES_KEY)
    if not isinstance(trades, list) or len(trades) != 1:
        raise GateFailure(
            f"S-2 {GOLDEN_TRADES_KEY} 长度必须为 1，实际 {trades!r}（拒绝继续）"
        )
    trade = trades[0]
    if not isinstance(trade, dict):
        raise GateFailure("S-2 成交元素必须是 JSON 对象")
    if str(trade.get("side")) != SIDE_SELL:
        raise GateFailure(f"S-2 成交方向必须是 {SIDE_SELL}，实际 {trade.get('side')!r}")
    # 脚本阶段 2 需要的键，缺一即 fail-closed
    required_keys: tuple[str, ...] = (
        "account_id",
        "code",
        "name",
        "qty",
        "price_raw_cents",
        "net_proceeds_cents",
        "fee_cents",
        "tax_cents",
        "trade_date",
        "op_type",
        "reason",
    )
    for key in required_keys:
        if key not in trade or trade[key] is None:
            raise GateFailure(f"S-2 成交缺少必需键：{key}")
    return trade


def _counts(conn: sqlite3.Connection) -> dict[str, int]:
    """统计四张账本表的行数。

    功能：
        以 `LEDGER_TABLES` 固定顺序返回 `{表名: 行数}`，供打印与判据比对。

    参数：
        conn: 已打开的连接。

    返回：
        四表行数字典；键顺序即 `LEDGER_TABLES` 顺序。

    异常：
        sqlite3.Error: 查询失败（缺表等）时由 SQLite 抛出。

    副作用：无（只读）。
    """
    return {
        table: int(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0])
        for table in LEDGER_TABLES
    }


def _cash_map(conn: sqlite3.Connection) -> dict[str, int]:
    """读取三账户当前现金。

    功能：
        按账户 id 升序取 `account.cash_cents`，与 `CASH_AFTER_PHASE1` /
        `CASH_FINAL` 按键比对。

    参数：
        conn: 已打开的连接。

    返回：
        `{账户id: 现金分}`。

    异常：
        sqlite3.Error: 查询失败时由 SQLite 抛出。

    副作用：无（只读）。
    """
    rows = conn.execute("SELECT id, cash_cents FROM account ORDER BY id").fetchall()
    return {str(row["id"]): int(row["cash_cents"]) for row in rows}


def _trade_tuple_list(conn: sqlite3.Connection) -> list[tuple[Any, ...]]:
    """取出 trade 表全部行的七元组列表（含重复行）。

    功能：
        逐行按七元组列取值，保留重复行，供「集合包含 + 行数」与「无重复」两种判据使用。

    参数：
        conn: 已打开的连接。

    返回：
        七元组列表，顺序为库内自然顺序。

    异常：
        sqlite3.Error: 查询失败时由 SQLite 抛出。

    副作用：无（只读）。
    """
    columns = ", ".join(SEVEN_TUPLE_COLUMNS)
    rows = conn.execute(f"SELECT {columns} FROM trade").fetchall()
    return [tuple(row[column] for column in SEVEN_TUPLE_COLUMNS) for row in rows]


def _holding_keys(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    """取 holding 表的 `(account_id, code)` 键集合。

    功能：
        用于终态构成核验（5 只持仓）与阶段 1 基线核验。

    参数：
        conn: 已打开的连接。

    返回：
        二元组集合。

    异常：
        sqlite3.Error: 查询失败时由 SQLite 抛出。

    副作用：无（只读）。
    """
    rows = conn.execute("SELECT account_id, code FROM holding").fetchall()
    return {(str(row["account_id"]), str(row["code"])) for row in rows}


def _ratchet_keys(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    """取 ratchet 表的 `(account_id, code)` 键集合。

    功能：
        用于终态构成核验（棘轮与持仓一一对应，不含已清仓的票）。

    参数：
        conn: 已打开的连接。

    返回：
        二元组集合。

    异常：
        sqlite3.Error: 查询失败时由 SQLite 抛出。

    副作用：无（只读）。
    """
    rows = conn.execute("SELECT account_id, code FROM ratchet").fetchall()
    return {(str(row["account_id"]), str(row["code"])) for row in rows}


def _stopcount_map(
    conn: sqlite3.Connection,
) -> dict[tuple[str, str, str], tuple[int, str]]:
    """取 stopcount 表每行的 `(below_days, last_date)`。

    功能：
        按 `(account_id, code, line_type)` 索引，用于核对「每持仓三行、
        below_days / last_date 与 seed 基线一致」。

    参数：
        conn: 已打开的连接。

    返回：
        键为 `(account_id, code, line_type)`，值为 `(below_days, last_date)`。

    异常：
        sqlite3.Error: 查询失败时由 SQLite 抛出。

    副作用：无（只读）。
    """
    rows = conn.execute(
        "SELECT account_id, code, line_type, below_days, last_date FROM stopcount"
    ).fetchall()
    return {
        (str(row["account_id"]), str(row["code"]), str(row["line_type"])): (
            int(row["below_days"]),
            str(row["last_date"]),
        )
        for row in rows
    }


def _target_tuple(golden_trade: dict[str, Any]) -> tuple[Any, ...]:
    """拼出 golden 那笔成交对应的七元组判重键。

    功能：
        七元组 = `(account_id, code, trade_date, side, qty, price_raw_cents, op_type)`，
        取值全部来自 golden 成交，不写字面量。

    参数：
        golden_trade: S-2 的那笔卖出成交字典。

    返回：
        七元组。

    异常：无。

    副作用：无（纯函数）。
    """
    return (
        str(golden_trade["account_id"]),
        str(golden_trade["code"]),
        str(golden_trade["trade_date"]),
        SIDE_SELL,
        int(golden_trade["qty"]),
        int(golden_trade["price_raw_cents"]),
        str(golden_trade["op_type"]),
    )


def _target_rows(
    conn: sqlite3.Connection, target: tuple[Any, ...]
) -> list[sqlite3.Row]:
    """按七元组查 trade 中已存在的目标成交行。

    功能：
        阶段 2 预检用：区分「目标行尚未落库」「恰 1 行已是目标态」「多行冲突」。

    参数：
        conn: 已打开的连接。
        target: `_target_tuple()` 产出的七元组。

    返回：
        命中的行列表（完整列）。

    异常：
        sqlite3.Error: 查询失败时由 SQLite 抛出。

    副作用：无（只读）。
    """
    return conn.execute(
        "SELECT * FROM trade WHERE account_id = ? AND code = ? AND trade_date = ?"
        " AND side = ? AND qty = ? AND price_raw_cents = ? AND op_type = ? ORDER BY id",
        target,
    ).fetchall()


def _verify_golden_plan(plan: dict[str, Any], golden_trade: dict[str, Any]) -> None:
    """核对 `trader.sell()` 产出的成交计划与 golden 逐项相等。

    功能：
        阶段 2 写入前预演：比较 qty / price_raw_cents / net_proceeds_cents /
        fee_cents / tax_cents / op_type / trade_date。任一不等即抛
        `GateFailure`，保证「整体回滚」在写目标库之前就成立。

    参数：
        plan: `TraderBase.sell()` 返回的成交计划字典。
        golden_trade: S-2 的那笔卖出成交字典。

    返回：
        无。

    异常：
        GateFailure: 任一业务列与 golden 不等时抛出，消息列出差异项。

    副作用：无（纯比较）。
    """
    mismatches: list[str] = []
    for column in GOLDEN_NUMERIC_COLUMNS:
        # sell() 返回的字典用 price_cents，而 trade 列与 golden 用 price_raw_cents
        plan_key = "price_cents" if column == "price_raw_cents" else column
        if int(plan.get(plan_key, -1)) != int(golden_trade[column]):
            mismatches.append(
                f"{column}: 计划 {plan.get(plan_key)!r} != golden {golden_trade[column]!r}"
            )
    for column in ("op_type", "trade_date"):
        if str(plan.get(column)) != str(golden_trade[column]):
            mismatches.append(
                f"{column}: 计划 {plan.get(column)!r} != golden {golden_trade[column]!r}"
            )
    if mismatches:
        raise GateFailure(
            "golden 卖出计划预演与 S-2 不符，拒绝写入：" + "；".join(mismatches)
        )


def _verify_sell_plan_on_conn(
    conn: sqlite3.Connection, golden_trade: dict[str, Any]
) -> None:
    """在给定连接上预演阶段 2 的卖出计划并对照 golden。

    功能：
        用目标账户的 `load_holdings` / `get_trader_class` / `sell()` 算出计划
        （与 `settle_sells` 内部同一路径），再交给 `_verify_golden_plan` 比对。
        对内存基线库与目标库各跑一次：前者在动目标库之前暴露费率/口径差异，
        后者在 `settle_sells` 写入前确认目标库持仓与 golden 匹配。

    参数：
        conn: 已打开的连接（只读调用，不写）。
        golden_trade: S-2 的那笔卖出成交字典。

    返回：
        无。

    异常：
        GateFailure: 持仓行缺失、不可卖（T+1 未到 / 股数为 0）或计划与 golden
            不等时抛出。

    副作用：无（只读 holdings；`sell()` 纯计算）。
    """
    trader_id = str(golden_trade["account_id"])
    trade_date_text = str(golden_trade["trade_date"])
    # 账户对应的策略实例；sell() 只用持仓与费率，不访问 conn 以外的数据
    trader = get_trader_class(trader_id)()
    trader.conn = conn
    holdings = trader_run.load_holdings(conn, trader_id, trade_date_text)
    holding = next(
        (item for item in holdings if str(item.code) == str(golden_trade["code"])), None
    )
    if holding is None:
        raise GateFailure(
            f"持仓表里没有 {trader_id} 的 {golden_trade['code']}，无法产出 golden 的卖出计划"
        )
    plan = trader.sell(
        holding,
        date.fromisoformat(trade_date_text),
        int(golden_trade["price_raw_cents"]),
        str(golden_trade["op_type"]),
        str(golden_trade["reason"]),
        qty=int(golden_trade["qty"]),
    )
    if plan is None:
        raise GateFailure(
            f"{trade_date_text} 卖出 {golden_trade['code']} 被判为不可卖（T+1 未到或股数为 0）"
        )
    _verify_golden_plan(plan, golden_trade)


def _build_seed_baseline(
    seed_statements: list[str], golden_trade: dict[str, Any]
) -> dict[str, Any]:
    """在内存库重放 seed 基线并预演阶段 2，返回阶段 1 基线快照。

    功能：
        在 `:memory:` 库执行全部迁移后逐条执行 seed 的 57 条语句，取出四表基线
        结构与 trade 七元组集合；再在同一内存基线上预演 golden 卖出计划，
        使哈希/口径/持仓问题在触碰目标库之前全部暴露。

    参数：
        seed_statements: `load_seed_statements()` 过滤后的 57 条语句。
        golden_trade: `load_golden_trade()` 取出的那笔卖出成交。

    返回：
        基线快照字典，键：`trade_tuples`（集合）、`holding_keys`、`ratchet_keys`、
        `stopcount`（映射），全部取自 seed 执行后的内存库。

    异常：
        GateFailure: seed 在内存库执行后行数/七元组不合约，或阶段 2 预演不符时抛出。

    副作用：只在内存库读写，不触碰磁盘与目标库。
    """
    memory = db.connect(":memory:")
    try:
        db.apply_migrations(memory, config.MIGRATIONS_DIR)
        for statement in seed_statements:
            memory.execute(statement)
        trade_rows = _trade_tuple_list(memory)
        trade_tuples = set(trade_rows)
        if len(trade_rows) != SEED_TABLE_COUNTS["trade"]:
            raise GateFailure(
                f"内存基线 trade 行数 {len(trade_rows)} != {SEED_TABLE_COUNTS['trade']}"
            )
        if len(trade_tuples) != len(trade_rows):
            raise GateFailure("内存基线 trade 七元组存在重复，seed 不可继续使用")
        holding_keys = _holding_keys(memory)
        if len(holding_keys) != SEED_TABLE_COUNTS["holding"]:
            raise GateFailure(
                f"内存基线 holding 行数 {len(holding_keys)} != {SEED_TABLE_COUNTS['holding']}"
            )
        ratchet_keys = _ratchet_keys(memory)
        if len(ratchet_keys) != SEED_TABLE_COUNTS["ratchet"]:
            raise GateFailure(
                f"内存基线 ratchet 行数 {len(ratchet_keys)} != {SEED_TABLE_COUNTS['ratchet']}"
            )
        stopcount = _stopcount_map(memory)
        if len(stopcount) != SEED_TABLE_COUNTS["stopcount"]:
            raise GateFailure(
                f"内存基线 stopcount 行数 {len(stopcount)} != {SEED_TABLE_COUNTS['stopcount']}"
            )
        # 阶段 2 预演：在写入任何目标库之前确认 golden 能由基线持仓算出
        _verify_sell_plan_on_conn(memory, golden_trade)
    finally:
        memory.close()
    return {
        "trade_tuples": trade_tuples,
        "holding_keys": holding_keys,
        "ratchet_keys": ratchet_keys,
        "stopcount": stopcount,
    }


def _verify_baseline_state(conn: sqlite3.Connection, baseline: dict[str, Any]) -> None:
    """核对连接当前状态等于阶段 1 基线。

    功能：
        阶段 1 写入后（提交前）或非空账本走阶段 2 之前调用：四表行数 =
        24/6/6/18、现金 = 926527/81175/20000000、trade 七元组集合等于 seed
        基线的 24 条且无重复、holding/ratchet/stopcount 与 seed 基线键集/计数一致。

    参数：
        conn: 已打开的连接（可能处于写事务内）。
        baseline: `_build_seed_baseline()` 返回的基线快照。

    返回：
        无。

    异常：
        GateFailure: 任一不符时抛出（在事务内抛出即整体回滚）。

    副作用：无（只读）。
    """
    counts = _counts(conn)
    if counts != SEED_TABLE_COUNTS:
        raise GateFailure(f"阶段 1 基线四表行数不符：{counts} != {SEED_TABLE_COUNTS}")
    cash = _cash_map(conn)
    if cash != CASH_AFTER_PHASE1:
        raise GateFailure(f"阶段 1 基线现金不符：{cash} != {CASH_AFTER_PHASE1}")
    trade_rows = _trade_tuple_list(conn)
    if len(trade_rows) != len(baseline["trade_tuples"]):
        raise GateFailure(
            f"阶段 1 基线 trade 行数 {len(trade_rows)} != {len(baseline['trade_tuples'])}"
        )
    if set(trade_rows) != baseline["trade_tuples"]:
        raise GateFailure("阶段 1 基线 trade 七元组集合与 seed 不一致")
    if _holding_keys(conn) != baseline["holding_keys"]:
        raise GateFailure("阶段 1 基线 holding 键集合与 seed 不一致")
    if _ratchet_keys(conn) != baseline["ratchet_keys"]:
        raise GateFailure("阶段 1 基线 ratchet 键集合与 seed 不一致")
    if _stopcount_map(conn) != baseline["stopcount"]:
        raise GateFailure("阶段 1 基线 stopcount 内容与 seed 不一致")


def _verify_final_state(
    conn: sqlite3.Connection,
    golden_trade: dict[str, Any],
    baseline: dict[str, Any],
) -> None:
    """核对回填终态（契约 §3.2）。

    功能：
        检查：四表行数 25/5/5/15；现金 7257458/81175/20000000；
        目标七元组恰 1 行且 qty/price_raw_cents/net_proceeds_cents/fee_cents/
        tax_cents/op_type 与 golden 逐项相等，side=卖出、close_reason 为空；
        trade 无重复七元组；holding/ratchet 键集合 = seed 基线减去该票；
        stopcount = seed 基线减去该票三行（below_days / last_date 保持 seed 值）。

    参数：
        conn: 已打开的连接。
        golden_trade: S-2 的那笔卖出成交字典。
        baseline: `_build_seed_baseline()` 返回的基线快照。

    返回：
        无。

    异常：
        GateFailure: 任一终态判据不符时抛出。

    副作用：无（只读）。
    """
    counts = _counts(conn)
    if counts != FINAL_COUNTS:
        raise GateFailure(f"终态四表行数不符：{counts} != {FINAL_COUNTS}")
    cash = _cash_map(conn)
    if cash != CASH_FINAL:
        raise GateFailure(f"终态现金不符：{cash} != {CASH_FINAL}")
    target = _target_tuple(golden_trade)
    rows = _target_rows(conn, target)
    if len(rows) != 1:
        raise GateFailure(f"终态目标七元组应恰有 1 行，实际 {len(rows)} 行：{target}")
    row = rows[0]
    mismatches: list[str] = []
    for column in GOLDEN_NUMERIC_COLUMNS:
        if int(row[column]) != int(golden_trade[column]):
            mismatches.append(
                f"{column}: 库 {row[column]!r} != golden {golden_trade[column]!r}"
            )
    if str(row["op_type"]) != str(golden_trade["op_type"]):
        mismatches.append(
            f"op_type: 库 {row['op_type']!r} != golden {golden_trade['op_type']!r}"
        )
    expected_identity = (
        str(golden_trade["account_id"]),
        str(golden_trade["code"]),
        str(golden_trade["trade_date"]),
        SIDE_SELL,
    )
    actual_identity = (
        str(row["account_id"]),
        str(row["code"]),
        str(row["trade_date"]),
        str(row["side"]),
    )
    if actual_identity != expected_identity:
        mismatches.append(
            f"身份四列: 库 {actual_identity!r} != golden {expected_identity!r}"
        )
    if row["close_reason"] is not None:
        mismatches.append(f"close_reason 必须为 NULL，实际 {row['close_reason']!r}")
    if mismatches:
        raise GateFailure("终态 12-07 成交行与 golden 不符：" + "；".join(mismatches))
    # A-5：七元组无重复
    duplicates = conn.execute(
        "SELECT account_id, code, trade_date, side, qty, price_raw_cents, op_type, COUNT(*) AS c"
        " FROM trade GROUP BY account_id, code, trade_date, side, qty, price_raw_cents, op_type"
        " HAVING c > 1"
    ).fetchall()
    if duplicates:
        raise GateFailure(f"trade 存在 {len(duplicates)} 组重复七元组，终态校验不过")
    # 终态构成：基线减去已清仓的那只票
    cleared_key = (str(golden_trade["account_id"]), str(golden_trade["code"]))
    expected_holding = baseline["holding_keys"] - {cleared_key}
    expected_ratchet = baseline["ratchet_keys"] - {cleared_key}
    expected_stopcount = {
        key: value
        for key, value in baseline["stopcount"].items()
        if (key[0], key[1]) != cleared_key
    }
    if _holding_keys(conn) != expected_holding:
        raise GateFailure("终态 holding 键集合与基线减清仓票不符")
    if _ratchet_keys(conn) != expected_ratchet:
        raise GateFailure("终态 ratchet 键集合与基线减清仓票不符")
    if _stopcount_map(conn) != expected_stopcount:
        raise GateFailure("终态 stopcount 内容与基线减清仓票不符")
    # 每只持仓三条线各一行（5×3=15 由行数与键集合共同保证，此处显式核对类型齐全）
    present_lines = {key[2] for key in _stopcount_map(conn)}
    if present_lines != set(STOPCOUNT_LINE_TYPES):
        raise GateFailure(f"终态 stopcount 线类型不全：{sorted(present_lines)}")


def _require_tables(conn: sqlite3.Connection) -> None:
    """确认目标库具备脚本依赖的表。

    功能：
        从 `sqlite_master` 读取用户表名集合，缺任一必需表即拒跑。

    参数：
        conn: 已打开的连接。

    返回：
        无。

    异常：
        GateFailure: 缺表时抛出，消息列出缺失表名。

    副作用：无（只读）。
    """
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
    existing = {str(row["name"]) for row in rows}
    missing = [name for name in REQUIRED_TABLES if name not in existing]
    if missing:
        raise GateFailure(f"目标库缺少必需表：{missing}（拒绝回填，零写入）")


def _build_order(golden_trade: dict[str, Any]) -> dict[str, Any]:
    """把 golden 成交翻成 `settle_sells` 的挂单计划。

    功能：
        字段与契约 §3.1 样张一致：`code` / `side=卖出` / `price_cents` /
        `op_type` / `reason` / `qty` / `deferred=False` / `close_reason=None`；
        金额与股数取 int，不引 float、不写死数值。

    参数：
        golden_trade: S-2 的那笔卖出成交字典。

    返回：
        可传给 `is_settleable` 与 `settle_sells` 的挂单计划字典。

    异常：无。

    副作用：无（纯构造）。
    """
    return {
        "code": str(golden_trade["code"]),
        "side": SIDE_SELL,
        "price_cents": int(golden_trade["price_raw_cents"]),
        "op_type": str(golden_trade["op_type"]),
        "reason": str(golden_trade["reason"]),
        "qty": int(golden_trade["qty"]),
        "deferred": False,
        "close_reason": None,
    }


def _apply_phase2(
    conn: sqlite3.Connection, golden_trade: dict[str, Any]
) -> list[dict[str, Any]]:
    """调既有 `settle_sells` 落阶段 2 的 12-07 卖出成交。

    功能：
        按契约 §3.1 样张：`tid = account_id`，取插件类实例挂 `conn`，
        用 `load_holdings(conn, tid, trade_date)` 与 `load_account(conn, tid)`
        读当前状态，再调 `settle_sells(conn, account, holdings, [order], trader,
        date, trade_date, NOW_UTC)`。事务在 `settle_sells` 内部，本函数不再套事务。

    参数：
        conn: 已打开的连接（已通过预检）。
        golden_trade: S-2 的那笔卖出成交字典。

    返回：
        `settle_sells` 的完整回执列表（含 trade/holding/ratchet/stopcount 项）。

    异常：
        GateFailure: 挂单不可落库、持仓缺失、账户缺失或回执方向不符时抛出。

    副作用：写四表并回写现金（由 `settle_sells` 的事务提交或回滚）。
    """
    order = _build_order(golden_trade)
    if not is_settleable(order):
        raise GateFailure("阶段 2 挂单计划不满足 is_settleable（缺价或顺延），拒绝落库")
    trader_id = str(golden_trade["account_id"])
    trade_date_text = str(golden_trade["trade_date"])
    # 策略实例：只需费率与 T+1 判定，连接由调用方注入
    trader = get_trader_class(trader_id)()
    trader.conn = conn
    holdings = trader_run.load_holdings(conn, trader_id, trade_date_text)
    account = trader_run.load_account(conn, trader_id)
    return settle_sells(
        conn,
        account,
        holdings,
        [order],
        trader,
        date.fromisoformat(trade_date_text),
        trade_date_text,
        NOW_UTC,
    )


def run_backfill(db_path: str | Path) -> dict[str, Any]:
    """执行两阶段回填并返回结构化结果。

    功能：
        顺序：校验 S-1/S-2（哈希 + 结构）→ 内存基线重放与阶段 2 预演 →
        确认目标库存在、表齐全、`ledger=program` → 四表全空走阶段 1（单事务，
        提交前核对基线）否则跳过阶段 1 并校验含 seed 七元组 → 阶段 2 预检
        （目标七元组多行/已存在但非终态/基线被改一律退 2 零写入）→
        调 `settle_sells` → 核对回执与终态。

    参数：
        db_path: 目标库路径（`--db` 传入或 `config.DB_PATH`）。

    返回：
        结果字典：`ok` / `db` / `phase1{action,counts,cash}` /
        `phase2{trade_receipts,receipts}` / `after{counts,cash}` / `lines`。

    异常：
        GateFailure: 任一 fail-closed 判据不过时抛出（主入口转退出码 2）。
        OSError / sqlite3.Error: 文件或数据库错误，由主入口统一转退出码 2。

    副作用：
        写目标库四表与 `account.cash_cents`（仅在全部预检通过之后）。
    """
    # 输入校验在开库之前：哈希或结构不符时目标库零写入
    seed_statements = load_seed_statements()
    golden_trade = load_golden_trade()
    # 内存基线：同时在目标库之外预演阶段 2（费率/股数/净得与 golden 不符即止）
    baseline = _build_seed_baseline(seed_statements, golden_trade)

    target_text = str(db_path)
    if not Path(target_text).is_file():
        raise GateFailure(f"目标库不存在：{target_text}（拒绝新建空库回填，零写入）")

    conn = db.connect(target_text)
    try:
        _require_tables(conn)
        # 开关预检：ledger=legacy 时在写入之前拒绝（settle_sells 头行也会再查一次）
        ledger.require_ledger_writable()
        # 打印行：按执行顺序累积
        lines: list[str] = []
        before_counts = _counts(conn)
        if not any(before_counts.values()):
            # 阶段 1：四表全空，在一个 BEGIN IMMEDIATE 事务里执行 57 条 seed 语句
            with db.transaction(conn):
                for statement in seed_statements:
                    conn.execute(statement)
                # 提交前核对基线（不符则在事务内抛错，整体回滚零写入）
                _verify_baseline_state(conn, baseline)
            phase1: dict[str, Any] = {
                "action": "applied",
                "counts": _counts(conn),
                "cash": _cash_map(conn),
            }
            lines.append(f"phase1 seed applied: {phase1['counts']}")
        else:
            # 非全空不重放 seed：只校验已有 trade 七元组包含 seed 的 24 条
            existing_tuples = set(_trade_tuple_list(conn))
            seed_tuples = baseline["trade_tuples"]
            if (
                len(existing_tuples) < len(seed_tuples)
                or not seed_tuples <= existing_tuples
            ):
                raise GateFailure(
                    f"账本非空但 trade 七元组不包含 seed 的 {len(seed_tuples)} 条，拒绝继续"
                )
            phase1 = {
                "action": "skipped",
                "counts": before_counts,
                "cash": _cash_map(conn),
            }
            lines.append(f"phase1 skipped (ledger already populated): {before_counts}")

        # 阶段 2 预检：目标七元组行数
        target = _target_tuple(golden_trade)
        target_rows = _target_rows(conn, target)
        if len(target_rows) > 1:
            raise GateFailure(
                f"目标七元组在 trade 中已有 {len(target_rows)} 行，拒绝继续"
            )
        if len(target_rows) == 1:
            # 已落库：其余三表与现金必须已是 §3.2 终态，否则退 2 零写入
            _verify_final_state(conn, golden_trade, baseline)
        else:
            # 未落库：当前必须是阶段 1 基线（行数/现金/三表键集与 seed 一致）
            _verify_baseline_state(conn, baseline)
            # 再用目标库实际持仓预演一次卖出计划，防「目标库持仓被改」导致提交后才发现不符
            _verify_sell_plan_on_conn(conn, golden_trade)

        receipts = _apply_phase2(conn, golden_trade)
        trade_receipts = [
            str(item.get("action")) for item in receipts if item.get("table") == "trade"
        ]
        for item in receipts:
            lines.append(str(item.get("line", "")))
        expected_receipt = "skip" if len(target_rows) == 1 else "insert"
        if trade_receipts != [expected_receipt]:
            raise GateFailure(
                f"阶段 2 trade 回执应为 [{expected_receipt!r}]，实际 {trade_receipts!r}"
            )
        lines.append(f"phase2 trade receipts: {trade_receipts}")
        # 落库后终态核对（预检已保证这里能通过；仍显式复核，不符退 2）
        _verify_final_state(conn, golden_trade, baseline)
        after_counts = _counts(conn)
        after_cash = _cash_map(conn)
        lines.append(f"after: {after_counts}")
        lines.append(f"cash: {after_cash}")
        return {
            "ok": True,
            "db": target_text,
            "phase1": phase1,
            "phase2": {
                "trade_receipts": trade_receipts,
                "receipts": [
                    {
                        "table": str(item.get("table")),
                        "action": str(item.get("action")),
                        "key": str(item.get("key")),
                        "line": str(item.get("line")),
                    }
                    for item in receipts
                ],
            },
            "after": {"counts": after_counts, "cash": after_cash},
            "lines": lines,
        }
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    """脚本入口：解析参数、执行回填、按契约输出并返回退出码。

    功能：
        仅接受 `--db PATH` 与 `--json`（不接受 --force/--from/--to/--seed 等开关）；
        成功（含已是目标态的 skip）退 0；任何校验失败或异常写原因并退 2。
        文本模式把结果行逐行打印到 stdout，错误写 stderr；`--json` 模式 stdout 只出
        JSON 对象（失败时为 `{"ok": false, ..., "exit_code": 2, "error": ...}`）。

    参数：
        argv: 命令行参数列表（不含脚本名）；None 时取 `sys.argv[1:]`。

    返回：
        进程退出码：0 成功或已目标态；2 fail-closed；argparse 用法错误由
        argparse 自身以 2 退出（不产生 1）。

    异常：
        SystemExit: 参数用法错误时由 argparse 抛出（退出码 2）。

    副作用：
        打印结果行或 JSON；写目标库（仅在成功路径上由 run_backfill 写入）。
    """
    parser = argparse.ArgumentParser(
        description="真库账本回填一次性脚本（ledger-backfill-contracts.md）"
    )
    parser.add_argument(
        "--db",
        default=str(config.DB_PATH),
        help="目标库路径，缺省 config.DB_PATH（data/stockgroup.db）",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="只输出机器可读的 JSON 结果",
    )
    args = parser.parse_args(argv)

    try:
        result = run_backfill(args.db)
    except Exception as exc:  # noqa: BLE001 - 入口统一 fail-closed：任何失败都转退出码 2 并报原因
        # fail-closed：把任何失败（校验、门禁、文件、SQLite 错误）转成退出码 2 并报原因，
        # 不静默吞掉；此前已由事务回滚或预检保证目标库零写入
        message = f"{type(exc).__name__}: {exc}"
        if args.json:
            print(
                json.dumps(
                    {"ok": False, "db": str(args.db), "exit_code": 2, "error": message},
                    ensure_ascii=False,
                )
            )
        else:
            print(f"fail-closed: {message}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        for line in result["lines"]:
            print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
