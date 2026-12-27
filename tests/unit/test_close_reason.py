"""Q-36 清仓原因枚举列（006 迁移 + close_reason 常量 + 止损判定填值）。

功能：
    守住 `docs/决策/拍板记录_20261207_Q36_Q37.md` 第三、四节的三条硬要求：
    ① `trade.close_reason` 的取值被 CHECK 约束限定为 5 项，非法值必须被数据库拒绝；
    ② 存量行的新列为 NULL 且不违约（`ADD COLUMN` 不会让旧数据失败）；
    ③ 甲乙结构线判定命中时必须填对 `close_reason`，且 Q-37 的
       `op_type='止损'` 一个字都不许改。

    本文件覆盖两个层面：数据层（迁移落库后的列与约束）与判定层
    （`TraderBase.apply_stops` 产出的 `ExitDecision.close_reason`）。

参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：全部用 `:memory:` 库，不落盘、不碰 `data/stockgroup.db`；
    本机 pytest 临时根目录不可写（`tempfile.mkdtemp()` 实测 PermissionError），
    因此本文件不使用 `tmp_path`。

依据：`docs/决策/拍板记录_20261207_Q36_Q37.md` §三（列定义与 5 项枚举、§3.5 需要改的位置）、
     §2.2（吊灯落库必须是 '止损'）；`specs/001-stockgroup-pipeline/data-model.md` §2.3；
     `specs/001-stockgroup-pipeline/contracts/trader-contracts.md` §2.8⑤。
"""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

from _trader_helpers import FakeData, bar, holding  # type: ignore[import-not-found]  # 同目录测试模块，无包结构

from stockgroup.account.models import (
    CLOSE_REASON_ACTIVE_STOP,
    CLOSE_REASON_CHANDELIER,
    CLOSE_REASON_DELIST,
    CLOSE_REASON_LOGIC,
    CLOSE_REASON_ST,
    CLOSE_REASONS,
    OP_TYPE_STOP_LOSS,
    OP_TYPE_TAKE_PROFIT,
    VALID_CLOSE_REASONS,
)
from stockgroup.data.db import (
    SCHEMA_VERSION_TABLE,
    apply_migrations,
    connect,
    ensure_schema_version_table,
)
from stockgroup.traders.rightlong import RightLongTrader
from stockgroup.traders.types import ExitDecision

# 仓库根：tests/unit/ 往上两级
PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]

# 包内真实迁移目录（001~006）
REAL_MIGRATIONS_DIR: Path = PROJECT_ROOT / "stockgroup" / "data" / "migrations"

# 五个合法枚举值，与 006 迁移 CHECK 里的字面量顺序逐字一致
EXPECTED_REASONS: tuple[str, ...] = (
    "主动止损",
    "吊灯离场",
    "ST强制",
    "退市强制",
    "逻辑失效",
)

# 写入一笔卖出的完整 SQL：只列 NOT NULL 且无默认值的列，close_reason 用参数占位
INSERT_TRADE_SQL: str = (
    "INSERT INTO trade"
    " (account_id, code, name, side, qty, price_raw_cents, fee_cents, tax_cents,"
    "  trade_date, op_type, reason, created_at, updated_at, close_reason)"
    " VALUES ('rightlong', '600036', '招商银行', '卖出', 100, 5000, 15, 25,"
    "  '2026-12-07', ?, '单元测试', datetime('now'), datetime('now'), ?)"
)


def _connect_memory() -> sqlite3.Connection:
    """建一个跑完全部迁移的内存库连接。

    功能：
        迁移用例必须在干净库上跑；内存库既不落盘，也不依赖本机不可写的临时目录。

    参数：无。
    返回：已执行 001~006 迁移的连接。
    异常：迁移失败时抛 `MigrationError`（不在本文件吞掉）。
    副作用：仅在内存里建表。
    """
    conn = connect(":memory:")
    apply_migrations(conn, REAL_MIGRATIONS_DIR)
    return conn


def _trade_columns(conn: sqlite3.Connection) -> dict[str, str]:
    """取 `trade` 表的列名到声明类型的映射。

    功能：用于断言 `close_reason` 列存在且类型为 TEXT；按名字取比按序号取稳，
         ALTER TABLE ADD COLUMN 会把新列追加在末尾，序号会随历史迁移变化。

    参数：
        conn: 目标连接。
    返回：`{列名: 类型}` 字典。
    异常：无。
    副作用：无（只读 PRAGMA）。
    """
    rows = conn.execute("PRAGMA table_info(trade)").fetchall()
    return {str(row["name"]): str(row["type"]) for row in rows}


def _insert_trade(
    conn: sqlite3.Connection, op_type: str, close_reason: str | None
) -> str:
    """尝试插入一笔卖出，返回结果字符串而不抛异常。

    功能：把「成功 / 被 CHECK 拒绝」两种结果都变成可断言的返回值，
         避免用 try/except 包住断言、也避免吞掉非 IntegrityError 的异常。

    参数：
        conn: 已迁移的连接。
        op_type: 成交类型，'止损' 或 '止盈'。
        close_reason: 清仓原因；None 表示留空。
    返回：
        `'OK'` 表示插入成功；`'IntegrityError: ...'` 表示被数据库拒绝。
    异常：非 `sqlite3.IntegrityError` 的异常照常抛出（不吞）。
    副作用：成功时向 `trade` 插一行并提交。
    """
    try:
        conn.execute(INSERT_TRADE_SQL, (op_type, close_reason))
        conn.commit()
    except sqlite3.IntegrityError as err:
        conn.rollback()
        return f"IntegrityError: {err}"
    return "OK"


# ---------------------------------------------------------------------------
# 一、006 迁移落地：列存在、类型正确
# ---------------------------------------------------------------------------


def test_migration_006_adds_close_reason_column() -> None:
    """006 跑完后 `trade` 必须有 `close_reason` 列且类型为 TEXT。

    功能：
        这是 Q-36 的最小可验收面：列都不在，后面所有填值与统计都不成立。
        断言类型而不仅是列名——写成 INTEGER 会让中文枚举插不进去。

    参数：无。
    返回：无。
    异常：列缺失或类型不是 TEXT 时断言失败。
    副作用：内存库建表。
    """
    conn = _connect_memory()
    columns = _trade_columns(conn)

    assert "close_reason" in columns, (
        f"006 迁移后 trade 表应有 close_reason 列，实际列={sorted(columns)}"
        "（Q-36 §3.1）"
    )
    assert columns["close_reason"].upper() == "TEXT", (
        f"close_reason 类型应为 TEXT，实得 {columns['close_reason']!r}"
        "（Q-36 §3.1 要求存中文枚举）"
    )


def test_migration_006_registers_version_six() -> None:
    """006 必须在 `schema_version` 登记 version=6，否则重跑会重复 ALTER。

    功能：
        `ALTER TABLE ADD COLUMN` 不支持 IF NOT EXISTS，重复执行会报
        duplicate column name。登记行是「只跑一次」的唯一凭据。

    参数：无。
    返回：无。
    异常：登记行缺失时断言失败。
    副作用：内存库建表。
    """
    conn = _connect_memory()
    row = conn.execute(
        f"SELECT file_name FROM {SCHEMA_VERSION_TABLE} WHERE version = ?", (6,)
    ).fetchone()

    assert row is not None, "006 的 version=6 未登记进 schema_version，重跑会重复 ALTER"
    assert row["file_name"] == "006_给成交加清仓原因.sql", (
        f"version=6 登记的文件名应为 006_给成交加清仓原因.sql，实际 {row['file_name']!r}"
    )


def test_migration_006_is_idempotent_across_reruns() -> None:
    """已执行过 006 的库再跑迁移必须无事可做，不许报 duplicate column。

    功能：
        ALTER TABLE ADD COLUMN 不可幂等，全靠执行器按版本号跳过；本用例钉死这一点。

    参数：无。
    返回：无。
    异常：第二次返回非空列表时断言失败。
    副作用：内存库重复执行迁移。
    """
    conn = _connect_memory()
    second = apply_migrations(conn, REAL_MIGRATIONS_DIR)

    assert second == [], f"第二次执行应全部跳过，实际返回 {second}"


# ---------------------------------------------------------------------------
# 二、取值约束：5 项通过、非法值被拒、NULL 合法
# ---------------------------------------------------------------------------


def test_migration_006_accepts_all_five_reasons() -> None:
    """五个枚举值各插一次都必须成功。

    功能：
        逐个插而不是只插一个——CHECK 的 IN 列表写成 4 项或拼错一项时，
        只测一个值可能正好测到合法那项而漏掉。

    参数：无。
    返回：无。
    异常：任一合法值被拒时断言失败并点名。
    副作用：内存库插五行。
    """
    conn = _connect_memory()
    for reason in EXPECTED_REASONS:
        result = _insert_trade(conn, OP_TYPE_STOP_LOSS, reason)
        assert result == "OK", (
            f"合法枚举 {reason!r} 应插入成功，实得 {result}（Q-36 §3.1）"
        )


def test_migration_006_rejects_lookalike_reason() -> None:
    """近似值 `'主动止损2'` 必须被 CHECK 拒绝。

    功能：
        这是「约束真的生效」的关键判据：没有 CHECK 时它会被静默接受，
        然后在统计里变成一个从未定义过的第六类原因。

    参数：无。
    返回：无。
    异常：插入成功时断言失败。
    副作用：内存库尝试插一行（被拒，不落数据）。
    """
    conn = _connect_memory()
    result = _insert_trade(conn, OP_TYPE_STOP_LOSS, "主动止损2")

    assert result.startswith("IntegrityError:"), (
        f"非法值 '主动止损2' 应被 CHECK 拒绝，实得 {result}"
    )
    assert "CHECK constraint failed" in result, (
        f"拒绝原因应是 CHECK constraint failed，实得 {result}"
    )


def test_migration_006_rejects_empty_string() -> None:
    """空串必须被拒——空串不等于 NULL，不能当成「没填」蒙过去。

    功能：
        程序用 `or ''` 之类的默认值填列时最容易产生空串，若不拒，
        统计里会出现一个既不是五项之一、也不是 NULL 的脏值。

    参数：无。
    返回：无。
    异常：空串被接受时断言失败。
    副作用：内存库尝试插一行（被拒）。
    """
    conn = _connect_memory()
    result = _insert_trade(conn, OP_TYPE_STOP_LOSS, "")

    assert result.startswith("IntegrityError:"), f"空串应被 CHECK 拒绝，实得 {result}"


def test_migration_006_rejects_take_profit_word() -> None:
    """`'止盈'` 不在枚举里，必须被拒。

    功能：
        `op_type` 有 `'止盈'` 这个值，容易被误填进 `close_reason`。
        契约 §3.2 明确真正的止盈不填 close_reason（留 NULL），故此处必须拒绝。

    参数：无。
    返回：无。
    异常：`'止盈'` 被接受时断言失败。
    副作用：内存库尝试插一行（被拒）。
    """
    conn = _connect_memory()
    result = _insert_trade(conn, OP_TYPE_TAKE_PROFIT, "止盈")

    assert result.startswith("IntegrityError:"), (
        f"'止盈' 不在 close_reason 枚举内，应被拒，实得 {result}"
    )


def test_migration_006_accepts_null_close_reason() -> None:
    """买入行与真正的止盈行留 NULL 必须合法。

    功能：
        CHECK 的 `IS NULL` 分支若漏写，所有买入记录都会插不进去——
        这是最致命的一种写法错误，必须单独钉死。

    参数：无。
    返回：无。
    异常：NULL 被拒时断言失败。
    副作用：内存库插一行。
    """
    conn = _connect_memory()
    result = _insert_trade(conn, OP_TYPE_TAKE_PROFIT, None)

    assert result == "OK", f"close_reason 为 NULL 应合法（真正止盈留空），实得 {result}"


# ---------------------------------------------------------------------------
# 三、存量数据：先有数据再加列，旧行不违约
# ---------------------------------------------------------------------------


def test_existing_rows_survive_migration_006() -> None:
    """先跑 001~004 并插一行，再跑 005/006，旧行的 close_reason 必须为 NULL 且不报错。

    功能：
        真实库不是空库：上线时 trade 表已有成交流水。`ADD COLUMN` 给旧行的默认值
        是 NULL，而 NULL 满足 CHECK 的 IS NULL 分支，因此迁移不该失败、旧行不该被改。
        本用例复现「有数据再加列」这条路径，而不是只在空库上验证。

    参数：无。
    返回：无。
    异常：迁移抛错、旧行丢失、或旧行 close_reason 非 NULL 时断言失败。
    副作用：内存库建表并插一行。
    """
    conn = connect(":memory:")
    # 先手工执行 001~004 并登记版本：模拟「006 上线前已存在的库」
    ensure_schema_version_table(conn)
    for sql_path in sorted(REAL_MIGRATIONS_DIR.glob("*.sql")):
        version = int(sql_path.name.split("_", 1)[0])
        if version > 4:
            continue
        conn.executescript(sql_path.read_text(encoding="utf-8"))
        conn.execute(
            f"INSERT INTO {SCHEMA_VERSION_TABLE} (version, file_name, applied_at)"
            " VALUES (?, ?, datetime('now'))",
            (version, sql_path.name),
        )
    conn.commit()
    # 插一行「006 之前就存在」的旧成交（此时表还没有 close_reason 列）
    conn.execute(
        "INSERT INTO trade"
        " (account_id, code, name, side, qty, price_raw_cents, fee_cents, tax_cents,"
        "  trade_date, op_type, reason, created_at, updated_at)"
        " VALUES ('rightlong', '600519', '贵州茅台', '卖出', 100, 150000, 45, 0,"
        "  '2026-12-04', '止损', '旧数据', datetime('now'), datetime('now'))"
    )
    conn.commit()

    applied = apply_migrations(conn, REAL_MIGRATIONS_DIR)
    assert "006_给成交加清仓原因.sql" in applied, f"005/006 应被补执行，实际 {applied}"

    row = conn.execute(
        "SELECT close_reason FROM trade WHERE code = '600519'"
    ).fetchone()
    assert row is not None, "旧成交行在迁移后丢失了"
    assert row["close_reason"] is None, (
        f"旧行的 close_reason 应为 NULL（ADD COLUMN 的默认值），实得 {row['close_reason']!r}"
    )


# ---------------------------------------------------------------------------
# 四、常量定义：与迁移 CHECK 逐字一致
# ---------------------------------------------------------------------------


def test_close_reason_constants_match_migration_order() -> None:
    """5 个常量拼成的元组必须与 006 CHECK 里的字面量顺序逐字一致。

    功能：
        常量与 CHECK 是两份手写的中文字面量，任何一处笔误都会让「代码认为合法」
        与「数据库认为合法」分叉；本用例把两边钉在同一条字符串上比对。

    参数：无。
    返回：无。
    异常：顺序或字面量不一致时断言失败。
    副作用：无（纯内存比对）。
    """
    assert CLOSE_REASONS == EXPECTED_REASONS, (
        f"CLOSE_REASONS 应为 {EXPECTED_REASONS}，实得 {CLOSE_REASONS}"
    )
    assert CLOSE_REASON_ACTIVE_STOP == "主动止损"
    assert CLOSE_REASON_CHANDELIER == "吊灯离场"
    assert CLOSE_REASON_ST == "ST强制"
    assert CLOSE_REASON_DELIST == "退市强制"
    assert CLOSE_REASON_LOGIC == "逻辑失效"
    assert VALID_CLOSE_REASONS == frozenset(EXPECTED_REASONS), (
        f"VALID_CLOSE_REASONS 应为 {frozenset(EXPECTED_REASONS)}，实得 {VALID_CLOSE_REASONS}"
    )


def test_op_type_values_untouched() -> None:
    """`op_type` 三值不许因为 Q-36 而改动（Q-36 是另开列，不是扩枚举）。

    功能：
        Q-36 的整个设计前提是「禁买期判定只认 op_type='止损'，一行不改」。
        若有人顺手把清仓原因塞进 op_type，本用例立刻红。

    参数：无。
    返回：无。
    异常：三值被改动时断言失败。
    副作用：无。
    """
    from stockgroup.account.models import VALID_OP_TYPES

    assert VALID_OP_TYPES == frozenset({"买入", "止盈", "止损"}), (
        f"op_type 必须仍是三值 {{买入, 止盈, 止损}}，实得 {VALID_OP_TYPES}（Q-36 §3.4）"
    )


# ---------------------------------------------------------------------------
# 五、判定层：ExitDecision.close_reason 的默认值与填值
# ---------------------------------------------------------------------------


def test_exit_decision_close_reason_defaults_to_none() -> None:
    """`ExitDecision` 不传 close_reason 时必须默认 None（插件离场不强制填）。

    功能：
        新字段带默认值才能不破坏既有构造点；三个插件的 should_exit 目前都返回 None，
        将来它们产出 ExitDecision 时若没想清清仓原因，也不该被迫编一个。

    参数：无。
    返回：无。
    异常：默认值不是 None 时断言失败。
    副作用：无。
    """
    decision = ExitDecision(
        code="600036",
        source="插件",
        op_type=OP_TYPE_TAKE_PROFIT,
        price_cents=5000,
        exec_date="2026-12-07",
        deferred=False,
        reason="测试",
    )

    assert decision.close_reason is None, (
        f"ExitDecision.close_reason 默认应为 None，实得 {decision.close_reason!r}"
    )


def test_five_percent_line_marks_active_stop() -> None:
    """乙·5% 线触发时 close_reason 必须是「主动止损」。

    功能：
        §3.2 五项含义表第一行：乙-5% 线触发归「主动止损」。
        同时钉死 op_type 仍是 '止损'（Q-37 不允许这里出现 '止盈'）。

    参数：无。
    返回：无。
    异常：close_reason 不对或 op_type 被改时断言失败。
    副作用：内存对象与假数据端口。
    """
    trader = RightLongTrader()
    held = holding(cost_px_cents=5000, stop_price_cents=0)
    # 5% 线 = 4750 分；最低价 4700 直接击穿，走乙分支
    hit = [bar(4800, 4850, 4700, 4720)]

    decisions = trader.apply_stops(
        [held], date(2026, 12, 2), FakeData({held.code: hit})
    )

    assert len(decisions) == 1, f"跌破 5% 线应产出 1 条离场判定，实得 {len(decisions)}"
    assert decisions[0].source == "乙-5%线", (
        f"来源应为乙-5%线，实得 {decisions[0].source!r}"
    )
    assert decisions[0].close_reason == CLOSE_REASON_ACTIVE_STOP, (
        f"乙-5% 线的 close_reason 应为「主动止损」，实得 {decisions[0].close_reason!r}"
        "（Q-36 §3.2）"
    )
    assert decisions[0].op_type == OP_TYPE_STOP_LOSS, (
        f"乙-5% 线的 op_type 必须仍是 '止损'，实得 {decisions[0].op_type!r}（Q-37）"
    )


def test_stop_price_line_marks_active_stop() -> None:
    """甲命中「止损价线」时 close_reason 必须是「主动止损」。

    功能：
        §3.2 第一行：甲-止损价线连续确认归「主动止损」。

    参数：无。
    返回：无。
    异常：close_reason 不对时断言失败。
    副作用：内存对象与假数据端口。
    """
    trader = RightLongTrader()
    # 止损价 4900；吊灯与颈线均为 0（不参与），只留止损价一条线触发
    held = holding(cost_px_cents=5000, stop_price_cents=4900)
    three_days = [
        bar(4950, 4960, 4800, 4890),
        bar(4890, 4900, 4800, 4880),
        bar(4880, 4890, 4800, 4870),
    ]

    decisions = trader.apply_stops(
        [held], date(2026, 12, 2), FakeData({held.code: three_days})
    )

    assert len(decisions) == 1, (
        f"连续 3 日破止损价应产出 1 条判定，实得 {len(decisions)}"
    )
    assert decisions[0].source == "甲-止损价", (
        f"来源应为甲-止损价，实得 {decisions[0].source!r}"
    )
    assert decisions[0].close_reason == CLOSE_REASON_ACTIVE_STOP, (
        f"甲-止损价线的 close_reason 应为「主动止损」，实得 {decisions[0].close_reason!r}"
    )
    assert decisions[0].op_type == OP_TYPE_STOP_LOSS, (
        f"甲-止损价线的 op_type 必须仍是 '止损'，实得 {decisions[0].op_type!r}"
    )


def test_chandelier_line_marks_chandelier_exit_and_stop_loss() -> None:
    """甲命中「吊灯线」时 close_reason 必须是「吊灯离场」，且 op_type 仍是「止损」。

    功能：
        这是 Q-37 的双重钉子：
        ① `close_reason` 必须是 `吊灯离场`，不能混进 `主动止损`——
           两者的策略含义相反（形态破坏 vs 浮盈回撤），复盘必须能分开统计（Q-36 §3.3）；
        ② `op_type` 必须是 `止损` 不能改 `止盈`——手册 7.3.8 的括号举例说吊灯是止盈，
           但 Q-37 拍板按第八章分类归被动止损，只有 `止损` 才进禁买期。

    参数：无。
    返回：无。
    异常：任一条不满足时断言失败。
    副作用：内存库建 ratchet 表并挂到探针实例的 conn 上。
    """
    conn = connect(":memory:")
    # 只建吊灯取价需要的最小 ratchet 表（rules.chandelier_line_cents 只查这一张）
    conn.execute(
        "CREATE TABLE ratchet (code TEXT NOT NULL, account_id TEXT NOT NULL,"
        " chandelier_cents INTEGER NOT NULL)"
    )
    # 吊灯线 5200 > 含费成本 5000，按 rules 的 live 判定参与甲计数
    conn.execute(
        "INSERT INTO ratchet (code, account_id, chandelier_cents) VALUES ('600036', 'rightlong', 5200)"
    )
    conn.commit()

    trader = RightLongTrader()
    trader.conn = conn
    # 止损价 0（不参与）、颈线 0（不参与），只有吊灯线一条线触发；
    # 收盘连续 3 日低于 5200，且最低价 4900 > 5% 线 4750，确保不打到乙分支
    held = holding(cost_px_cents=5000, stop_price_cents=0)
    three_days = [
        bar(5150, 5160, 4950, 5100),
        bar(5100, 5110, 4920, 5050),
        bar(5050, 5060, 4900, 5000),
    ]

    decisions = trader.apply_stops(
        [held], date(2026, 12, 2), FakeData({held.code: three_days})
    )

    assert len(decisions) == 1, (
        f"连续 3 日收盘低于吊灯线应产出 1 条判定，实得 {len(decisions)}"
    )
    assert decisions[0].source == "甲-吊灯", (
        f"来源应为甲-吊灯，实得 {decisions[0].source!r}"
    )
    assert decisions[0].close_reason == CLOSE_REASON_CHANDELIER, (
        f"甲-吊灯线的 close_reason 应为「吊灯离场」，实得 {decisions[0].close_reason!r}"
        "（Q-36 §3.3：必须与主动止损分开统计）"
    )
    assert decisions[0].op_type == OP_TYPE_STOP_LOSS, (
        f"吊灯离场的 op_type 必须是 '止损'（Q-37：归被动止损、进禁买期），"
        f"实得 {decisions[0].op_type!r}"
    )
    assert decisions[0].op_type != OP_TYPE_TAKE_PROFIT, (
        "吊灯离场的 op_type 被改成了 '止盈'，违反 Q-37（手册 7.3.8 的括号举例不采用）"
    )


def test_no_decision_yields_no_close_reason() -> None:
    """未触发任何线时不得产出判定（也就无从填 close_reason）。

    功能：
        防止「为了填 close_reason 而先生成一条判定」这类写法——不触发就不该有判定。

    参数：无。
    返回：无。
    异常：产出判定时断言失败。
    副作用：无。
    """
    trader = RightLongTrader()
    held = holding(cost_px_cents=5000, stop_price_cents=4900)
    # 收盘全在止损价 4900 之上，最低价在 5% 线 4750 之上
    safe = [bar(5000, 5050, 4950, 5000), bar(5000, 5050, 4950, 5010)]

    decisions = trader.apply_stops(
        [held], date(2026, 12, 2), FakeData({held.code: safe})
    )

    assert decisions == [], f"未触发任何线时不应产出判定，实得 {decisions}"
