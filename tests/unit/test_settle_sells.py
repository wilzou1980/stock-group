"""卖出落库（`account/settle.py` + `trader --commit`）的判据与幂等防线。

功能：
    把 `contracts/ledger-write-contracts.md` 里四条最容易退回错误的规则钉成回归：

    ① **落库判据只有一条**（§2.2）：`price_cents is not None and deferred is False`。
       甲类三条结构线（止损价 / 颈线 / 吊灯）决策 `price_cents=None`、`deferred=True`，
       一律不得写 `trade`——`trade.price_raw_cents` 是 NOT NULL，把它们当成交写
       必撞约束。用例同时验「有价的落」与「无价的不落」两个方向。
    ② **一次调用一个事务**（§4.1）：任何一步失败整笔回滚，四表与现金一行不留。
    ③ **幂等**（§5.1/§5.2）：判重键七元组，重跑只打印 `skipped`，不产生第二行，
       现金也不重复累加。
    ④ **缺省不写**（§八）：不加 `--commit` 时四表与 `account.cash_cents` 零变化，
       加了才写；落库失败按 `GateFailure` 翻退出码 2。

为什么不用 pytest 的 `tmp_path`：本机 pytest 的 basetemp 落在系统临时区，该目录
被当前沙箱 ACL 拒绝访问（`PermissionError: [WinError 5]`），用例建立阶段会直接
ERROR。因此用例自建临时目录到仓库 `data/tmp/` 下（已 gitignore），用后删除。

种子库来自 `tests/fixtures/seed_20261204.sql`，迁移走生产 `db.apply_migrations`，
不重复实现建表；为了让乙·5% 线（唯一一类会给出成交价的决策）触发，用例把
`600036` 在 `2026-12-04` 的 `low_cents` 改到 4000 分（原 4143，5% 线 4090），
这是唯一一处人为构造，且构造的是**输入行情**而不是结论。

依据：`specs/001-stockgroup-pipeline/contracts/ledger-write-contracts.md`
      §二/§四/§五/§八/§九（L-1~L-5、L-11）。

副作用：在 `data/tmp/test_settle_sells/` 下建临时目录与临时库，用例结束即删除；
        不碰真实 `data/stockgroup.db`。
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any, cast

import pytest

from stockgroup import config
from stockgroup.account.models import Account
from stockgroup.account.settle import _partial_holding, is_settleable, settle_sells
from stockgroup.cli import main as cli_main
from stockgroup.cli.trader_run import load_account, load_holdings
from stockgroup.data import db
from stockgroup.errors import GateFailure
from stockgroup.traders import get_trader_class

# 临时用例根目录：放仓库 data/tmp 下（已 gitignore），避开系统临时区 ACL 限制
CASE_ROOT: Path = (
    Path(__file__).resolve().parents[2] / "data" / "tmp" / "test_settle_sells"
)

# 仓库根：CLI 子进程的工作目录，`-m stockgroup` 靠它找到包
REPO_ROOT: Path = Path(__file__).resolve().parents[2]

# 仓库 vendor 目录：子进程要给 PYTHONPATH，与运行 pytest 的进程保持一致
VENDOR_DIR: Path = REPO_ROOT / "vendor"

# 种子 SQL 与交易日：与 `test_20261204_seed_replay.py` 同一份样本、同一日
SEED_FILE: Path = Path(__file__).resolve().parents[1] / "fixtures" / "seed_20261204.sql"
AS_OF: str = "2026-12-04"
AS_OF_DATE: date = date(2026, 12, 4)

# 交易员标识：rightlong 的 600036 有真实持仓，成本价 4306，5% 线 = 4090
TRADER_ID: str = "rightlong"
CODE: str = "600036"

# 人为压低的当日最低价（分）：低于 5% 线 4090，用来触发乙类「已定价」决策
PATCHED_LOW_CENTS: int = 4000

# 部分卖出用例用的持仓代码：600036 在种子里有 rightlong 的 1500 股持仓
HOLD_CODE: str = "600036"

# 部分卖出用例的卖出股数：小于持仓 1500，才走得到「减仓」分支
SELL_QTY: int = 500

# 部分卖出用例传入的行时间戳：用来断言 `updated_at` 被原样写入
PARTIAL_NOW_UTC: str = "2026-12-13 01:00:00"

# 落库四条表的固定顺序（与写入顺序一致，便于逐项比对行数）
FOUR_TABLES: tuple[str, ...] = ("trade", "holding", "ratchet", "stopcount")

# 生产解释器：CLI 子进程用，避免与 pytest 进程的解释器差异
PY_EXE: str = (
    "D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"
)

# 落库段的固定时间戳：只作 `created_at`/`updated_at` 取值，不参与任何判定
NOW_UTC: str = "2026-12-12 00:00:00"


def _subprocess_env() -> dict[str, str]:
    """给出 CLI 子进程的环境变量，保证它找得到 `stockgroup` 与 vendor 依赖。

    功能：
        `-m stockgroup` 需要仓库根在搜索路径上；pytest 进程是靠 `PYTHONPATH=vendor`
        与环境里的 cwd 起作用的，子进程不会继承那个相对 PYTHONPATH，故显式拼成
        绝对路径再传，避免依赖调用者的 shell 设置。

    参数：无。
    返回：环境变量字典（含继承来的全部变量）。
    异常：无。
    副作用：无（只读 `os.environ` 的副本）。
    """
    env = dict(os.environ)
    pieces = [str(REPO_ROOT), str(VENDOR_DIR)]
    inherited = env.get("PYTHONPATH", "")
    if inherited:
        pieces.append(inherited)
    env["PYTHONPATH"] = os.pathsep.join(pieces)
    # 子进程输出里的中文按 UTF-8 回读，避免 GBK 环境把断言用的回执行打坏
    env["PYTHONIOENCODING"] = "utf-8"
    return env


@pytest.fixture()
def case_dir() -> Iterator[Path]:
    """给出一次用例独占的临时目录，用例结束整目录删除。

    功能：
        在 `data/tmp/test_settle_sells/` 下建 `<uuid12>` 子目录，避开系统临时区
        的 ACL 限制（本机 pytest basetemp 在系统临时区，被沙箱拒绝访问）。

        目录名必须是一次性 uuid、不是固定名字：两个 pytest 进程同时跑同一文件时
        （组里天天发生），固定目录名会让后起的进程 `rmtree` 掉先起进程正在用的库，
        实测报 `5 passed, 9 errors` / `FileExistsError`；uuid 后两进程各用各的目录，
        互不干扰。**前缀一律不删**——删 `CASE_ROOT` 本身会连累别人的目录。
        正例见 `tests/unit/test_check.py:83`。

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


def _build_seed(db_path: Path) -> None:
    """在指定路径建库、跑生产迁移、灌入 2026-12-04 种子。

    功能：复用生产 `db.connect` / `db.apply_migrations`，测试不重复实现 DDL。
    参数：
        db_path: 目标库文件路径（父目录须已存在）。
    返回：无。
    异常：迁移或种子执行失败即抛出（前置条件不成立，不许 skip）。
    副作用：创建库文件与 `-wal`/`-shm` 旁文件，并写入种子数据。
    """
    conn = db.connect(str(db_path))
    try:
        db.apply_migrations(conn, config.MIGRATIONS_DIR)
        conn.executescript(SEED_FILE.read_text(encoding="utf-8"))
        conn.commit()
    finally:
        conn.close()


def _patch_low(db_path: Path, code: str, low_cents: int) -> None:
    """把某只票在交易日的当日最低价改成指定值，制造乙类触发。

    功能：
        `apply_stops`（`traders/base.py:324`）的乙分支条件是
        `low_cents <= hard_stop_line_cents()`，命中即给出**有成交价**的决策；
        种子原样跑不出任何已定价决策（`orders == []`），所以必须改输入行情。
        改的是行情而不是结论：判据与写入仍走生产实现。

    参数：
        db_path: 库路径。
        code: 6 位股票代码。
        low_cents: 目标最低价（分）。
    返回：无。
    异常：UPDATE 未命中行说明种子与用例前提不符，直接抛出。
    副作用：改一行 `bar`。
    """
    conn = sqlite3.connect(str(db_path))
    try:
        cursor = conn.execute(
            "UPDATE bar SET low_cents = ? WHERE code = ? AND trade_date = ?",
            (low_cents, code, AS_OF),
        )
        if cursor.rowcount != 1:
            raise AssertionError(
                f"补丁未命中：{code} {AS_OF} 应有且仅有一根 bar，实际改到 {cursor.rowcount} 行"
            )
        conn.commit()
    finally:
        conn.close()


def _counts(db_path: Path) -> list[int]:
    """取落库四表行数，顺序固定 `trade/holding/ratchet/stopcount`。

    功能：作为「写了 / 没写 / 回滚了」的客观判据，不依赖任何内存态。
    参数：db_path: 库路径。
    返回：四个整数组成的列表。
    异常：表不存在时抛出（迁移没跑），不吞。
    副作用：只读。
    """
    conn = sqlite3.connect(str(db_path))
    try:
        return [
            int(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0])
            for table in FOUR_TABLES
        ]
    finally:
        conn.close()


def _cash_cents(db_path: Path, account_id: str) -> int:
    """取某账户的 `cash_cents`。

    功能：现金是落库的第五处持久状态，必须与四表一起验。
    参数：
        db_path: 库路径。
        account_id: 账户标识。
    返回：现金（分）。
    异常：账户行不存在时抛出。
    副作用：只读。
    """
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT cash_cents FROM account WHERE id = ?", (account_id,)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise AssertionError(f"account 表里没有 {account_id}")
    return int(row[0])


def _sell_decision(price_cents: int | None, deferred: bool) -> dict:
    """造一条与 `orders_payload` 同构的挂单计划字典。

    功能：只造判据用到的键，避免用例依赖 `orders_payload` 的全部 9 个字段。
    参数：
        price_cents: 成交价（分）；None 表示甲类三线的「次日开盘价成交」。
        deferred: 是否顺延到次日。
    返回：挂单计划字典。
    异常：无。
    副作用：无。
    """
    return {
        "code": CODE,
        "side": "卖出",
        "source": "乙-5%线",
        "op_type": "止损",
        "price_cents": price_cents,
        "exec_date": AS_OF,
        "deferred": deferred,
        "reason": "用例构造",
        "close_reason": "主动止损",
    }


def _run_settle(db_path: Path, orders: list[dict]) -> list[dict]:
    """以生产口径调用 `settle_sells`（持仓与账户都从库里现读）。

    功能：
        复刻 `trader_run.run_trader` 的 `--commit` 分支：读账户、读在手持仓、
        取策略实例（只为调 `sell()`），再交给 `settle_sells`。
    参数：
        db_path: 库路径。
        orders: 挂单计划列表。
    返回：落库回执列表。
    异常：`GateFailure` / `sqlite3.IntegrityError` 原样抛出（用例按它断言回滚）。
    副作用：写库（在 `settle_sells` 的事务内）。
    """
    conn = db.connect(str(db_path))
    try:
        account: Account = load_account(conn, TRADER_ID)
        holdings = load_holdings(conn, account.account_id, AS_OF)
        trader = get_trader_class(TRADER_ID)()
        trader.conn = conn
        return settle_sells(
            conn,
            account,
            holdings,
            orders,
            trader,
            AS_OF_DATE,
            AS_OF,
            NOW_UTC,
        )
    finally:
        conn.close()


# ---------------------------------------------------------------- 落库判据


@pytest.mark.parametrize(
    ("price_cents", "deferred", "expected"),
    [
        (4090, False, True),
        (4090, True, False),
        (None, False, False),
        (None, True, False),
    ],
)
def test_is_settleable_only_priced_and_not_deferred(
    price_cents: int | None, deferred: bool, expected: bool
) -> None:
    """判据只有一条：有成交价且未顺延，才算当次成交（契约 §2.2）。

    功能：四种组合逐一验，确保「缺价」「顺延」任一成立即不得落库。
    参数：
        price_cents: 成交价（分）或 None。
        deferred: 是否顺延。
        expected: 期望返回值。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：无。
    """
    order = _sell_decision(price_cents, deferred)
    assert is_settleable(order) is expected


def test_unpriced_decisions_write_nothing(case_dir: Path) -> None:
    """甲类无价决策不得写任何表（NOT NULL 约束的反向防线）。

    功能：
        原样种子（不补丁行情）跑 `settle_sells`，即使硬塞一条 `price_cents=None`
        的决策进来，也只可能走「不落库」分支：四表与现金必须逐项不变。
    参数：case_dir: 用例临时目录。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库、写库（应无事发生）。
    """
    db_path = case_dir / "unpriced.db"
    _build_seed(db_path)
    before_counts = _counts(db_path)
    before_cash = _cash_cents(db_path, TRADER_ID)

    results = _run_settle(db_path, [_sell_decision(None, True)])

    assert results == [], "无价决策不应产生任何落库回执"
    assert _counts(db_path) == before_counts
    assert _cash_cents(db_path, TRADER_ID) == before_cash


# ---------------------------------------------------------------- 正常落库


def test_priced_sell_writes_trade_holding_lines_and_cash(case_dir: Path) -> None:
    """一次已定价卖出落满五处持久状态（契约 §三 逐列映射）。

    功能：
        补丁行情触发乙·5% 线后跑落库，逐项验：
        ① `trade` 恰好 +1 行且 `side='卖出'`、`cost_total_cents IS NULL`；
        ② 卖出恒等式 `price×qty − fee − tax == net_proceeds` 成立（§九 L-3）；
        ③ 清仓则 `holding` / `ratchet` / `stopcount` 三表各 −1 行；
        ④ `account.cash_cents` 按流水重放后变大（卖出净得入账）。
    参数：case_dir: 用例临时目录。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库、写库。
    """
    db_path = case_dir / "priced.db"
    _build_seed(db_path)
    _patch_low(db_path, CODE, PATCHED_LOW_CENTS)
    before_counts = _counts(db_path)
    before_cash = _cash_cents(db_path, TRADER_ID)

    orders = [_sell_decision(4090, False)]
    results = _run_settle(db_path, orders)

    # 回执里有 trade 插入与 holding 删除两类动作，动作名由实现给定
    actions = {(item["table"], item["action"]) for item in results}
    assert ("trade", "insert") in actions
    assert ("holding", "delete") in actions

    after_counts = _counts(db_path)
    assert after_counts == [
        before_counts[0] + 1,
        before_counts[1] - 1,
        before_counts[2] - 1,
        # stopcount 每持仓固定三行（契约 §3.4），清仓一次删三行
        before_counts[3] - 3,
    ]

    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents,"
            " fee_cents, tax_cents, op_type, close_reason"
            " FROM trade ORDER BY id DESC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    side, qty, price, cost_total, net_proceeds, fee, tax, op_type, close_reason = row
    assert side == "卖出"
    assert qty == 1500, "全仓卖出应取持仓股数"
    assert price == 4090
    assert cost_total is None
    assert net_proceeds == price * qty - fee - tax
    assert op_type == "止损"
    assert close_reason == "主动止损"
    assert _cash_cents(db_path, TRADER_ID) == before_cash + net_proceeds


# ---------------------------------------------------------------- 部分卖出


def test_partial_holding_deducts_cost_and_rounds_half_up(case_dir: Path) -> None:
    """部分卖出：股数、成本额、成本价三处扣减都对，且用的是 ROUND_HALF_UP。

    功能：
        `_partial_holding`（`stockgroup/account/settle.py:441`）当前从 CLI 走不到——
        `ExitDecision`（`traders/types.py:60`）没有 `qty` 字段，`settle.py::_plan_one`
        调 `sale()` 时用默认 `qty=SELL_ALL`（`traders/base.py:491`），`sell_qty` 恒等于
        持仓股数。故本用例**直接调该函数**，把「部分卖出」这条预留分支钉住：

        入参构造（刻意让剩余成本价落在 .5 上，以证明用的是 `ROUND_HALF_UP`
        而不是内置 `round()` 的银行家舍入）：
            持仓 qty=1500、cost_total_cents=6,459,500、cost_px_cents=4306，
            本次卖出 500 股。
        → `扣减 = 4306 × 500 = 2,153,000`（两个整数相乘是精确值，quantize 不改变数值）
        → 剩余 `qty = 1000`
        → 剩余 `cost_total_cents = 6,459,500 − 2,153,000 = 4,306,500`
        → 剩余 `cost_px_cents = ROUND_HALF_UP(4,306,500 / 1000) = ROUND_HALF_UP(4306.5) = 4307`
          （若误用内置 `round()`，4306.5 会得 4306，本断言即失败）

    参数：case_dir: 用例临时目录。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库、改一行 `holding`。
    """
    db_path = case_dir / "partial.db"
    _build_seed(db_path)

    # 造一条已知数额的持仓行：直接改既有行，避免手工拼齐 holding 的全部 NOT NULL 列
    conn = db.connect(str(db_path))
    try:
        conn.execute(
            "UPDATE holding SET qty = 1500, cost_total_cents = 6459500,"
            " cost_px_cents = 4306, updated_at = '2026-10-20 12:00:00'"
            " WHERE code = ? AND account_id = ?",
            (HOLD_CODE, TRADER_ID),
        )
        conn.commit()
        row = conn.execute(
            "SELECT qty, cost_total_cents, cost_px_cents FROM holding"
            " WHERE code = ? AND account_id = ?",
            (HOLD_CODE, TRADER_ID),
        ).fetchone()
        assert row is not None

        results: list[dict] = []
        _partial_holding(
            conn,
            TRADER_ID,
            {"code": HOLD_CODE},
            row,
            SELL_QTY,
            PARTIAL_NOW_UTC,
            results,
        )
        conn.commit()

        after = conn.execute(
            "SELECT qty, cost_total_cents, cost_px_cents, updated_at FROM holding"
            " WHERE code = ? AND account_id = ?",
            (HOLD_CODE, TRADER_ID),
        ).fetchone()
    finally:
        conn.close()

    assert after is not None
    # ① 股数扣对了
    assert after[0] == 1500 - 500, "剩余股数应为原 1500 减 500"
    # ② 成本总额 = 原值 − ROUND_HALF_UP(成本价 × 卖出股数)
    assert after[1] == 6459500 - 4306 * 500
    # ③ 剩余成本价 = ROUND_HALF_UP(剩余成本总额 / 剩余股数)，.5 进位到 4307
    assert after[2] == 4307, (
        "4306.5 必须按 ROUND_HALF_UP 进位成 4307（内置 round 会得 4306）"
    )
    # ④ 时间戳写成传入的 now_utc
    assert after[3] == PARTIAL_NOW_UTC
    # ⑤ results 里追加了一条 holding/update 回执
    assert [(item["table"], item["action"]) for item in results] == [
        ("holding", "update")
    ], results


# ---------------------------------------------------------------- 幂等


def test_second_commit_skips_and_keeps_one_row(case_dir: Path) -> None:
    """同一计划落两次只留一行，第二次打印 `skipped`（契约 §5.2）。

    功能：
        连跑两次 `settle_sells`，第二次的回执必须是 `skip`，四表行数、现金、
        `trade` 里那笔的净得全部与第一次结束后逐项相等——现金不得重复累加。
    参数：case_dir: 用例临时目录。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库、写库两次。
    """
    db_path = case_dir / "idempotent.db"
    _build_seed(db_path)
    _patch_low(db_path, CODE, PATCHED_LOW_CENTS)
    orders = [_sell_decision(4090, False)]

    _run_settle(db_path, orders)
    after_first = _counts(db_path)
    cash_first = _cash_cents(db_path, TRADER_ID)

    results = _run_settle(db_path, orders)

    assert [item["action"] for item in results] == ["skip"], results
    assert "skipped" in results[0]["line"]
    assert _counts(db_path) == after_first
    assert _cash_cents(db_path, TRADER_ID) == cash_first


# ---------------------------------------------------------------- 回滚


def test_failure_rolls_back_whole_transaction(case_dir: Path) -> None:
    """中途违约整笔回滚，四表与现金逐项回到调用前（契约 §4.2）。

    功能：
        把 `close_reason` 置成枚举外的 `'测试'`，落库必撞 006 迁移的无名 CHECK。
        验：异常如实抛出（不吞）、四表行数、现金全部与调用前相等。
    参数：case_dir: 用例临时目录。
    返回：无（断言）。
    异常：用例内部捕获 `sqlite3.IntegrityError`；若实现吞掉异常则断言失败。
    副作用：建库、写库（应回滚）。
    """
    db_path = case_dir / "rollback.db"
    _build_seed(db_path)
    _patch_low(db_path, CODE, PATCHED_LOW_CENTS)
    before_counts = _counts(db_path)
    before_cash = _cash_cents(db_path, TRADER_ID)

    bad = _sell_decision(4090, False)
    bad["close_reason"] = "测试"
    with pytest.raises(sqlite3.IntegrityError) as excinfo:
        _run_settle(db_path, [bad])
    assert "close_reason" in str(excinfo.value)

    assert _counts(db_path) == before_counts, "落库失败必须整笔回滚"
    assert _cash_cents(db_path, TRADER_ID) == before_cash


def test_missing_holding_row_raises_gate_failure(case_dir: Path) -> None:
    """决策指向的持仓行不存在时 fail closed（数据在但不对 → 退出码 2）。

    功能：
        在同构库里把 `holding` 里该票删掉，但 `orders` 仍带它的已定价卖出，
        落库必须在写任何行之前抛 `GateFailure`（而不是写一笔无持仓的成交）。
    参数：case_dir: 用例临时目录。
    返回：无（断言）。
    异常：用例内部按 `GateFailure` 断言。
    副作用：建库、写库（应一行不写）。
    """
    db_path = case_dir / "missing_holding.db"
    _build_seed(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "DELETE FROM holding WHERE code = ? AND account_id = ?", (CODE, TRADER_ID)
        )
        conn.commit()
    finally:
        conn.close()
    before_counts = _counts(db_path)
    before_cash = _cash_cents(db_path, TRADER_ID)

    with pytest.raises(GateFailure):
        _run_settle(db_path, [_sell_decision(4090, False)])

    assert _counts(db_path) == before_counts
    assert _cash_cents(db_path, TRADER_ID) == before_cash


# ---------------------------------------------------------------- CLI 接线


def test_commit_flag_absent_by_default() -> None:
    """`--commit` 必须在 `trader --help` 里可见，且缺省 false（契约 §八 / L-1）。

    功能：
        解析 `trader rightlong 2026-12-04` 不带 `--commit`，断言 `commit is False`；
        再带 `--commit` 断言为 True。直接调解析器，不起子进程。
    参数：无。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：无（只解析参数）。
    """
    from stockgroup.cli.parser import build_parser

    parser = build_parser()
    without = parser.parse_args(["trader", TRADER_ID, AS_OF])
    with_flag = parser.parse_args(["trader", TRADER_ID, AS_OF, "--commit"])
    assert without.commit is False
    assert with_flag.commit is True
    # help 文案必须写明「默认 false」（契约 §八 防误操作要求）
    commit_action = next(
        action
        for action in cast("Any", parser._subparsers)
        ._group_actions[0]
        .choices["trader"]
        ._actions
        if action.dest == "commit"
    )
    assert "默认 false" in commit_action.help


def test_cli_without_commit_writes_nothing(case_dir: Path) -> None:
    """不加 `--commit` 跑 CLI：四表与现金零变化（契约 §八 / L-2）。

    功能：
        补丁行情让乙类触发（即真有可落库的决策），但不给 `--commit`，
        断言退出码 0 且四表行数、现金全部不变。
    参数：case_dir: 用例临时目录。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库；跑一次只读 CLI。
    """
    db_path = case_dir / "no_commit.db"
    _build_seed(db_path)
    _patch_low(db_path, CODE, PATCHED_LOW_CENTS)
    before_counts = _counts(db_path)
    before_cash = _cash_cents(db_path, TRADER_ID)

    result = subprocess.run(
        [PY_EXE, "-m", "stockgroup", "trader", TRADER_ID, AS_OF, "--db", str(db_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
        env=_subprocess_env(),
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert _counts(db_path) == before_counts
    assert _cash_cents(db_path, TRADER_ID) == before_cash


def test_cli_with_commit_writes_one_trade(case_dir: Path) -> None:
    """加 `--commit` 跑 CLI：真正落一行成交并打印回执（端到端接线）。

    功能：
        验「解析器挂的参数 → `run_trader` 的落库分支 → `settle_sells`」这条链
        真的通了：`trade` +1、标准输出含 `inserted  trade`。
    参数：case_dir: 用例临时目录。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库；跑一次写库 CLI。
    """
    db_path = case_dir / "commit.db"
    _build_seed(db_path)
    _patch_low(db_path, CODE, PATCHED_LOW_CENTS)
    before_counts = _counts(db_path)

    result = subprocess.run(
        [
            PY_EXE,
            "-m",
            "stockgroup",
            "trader",
            TRADER_ID,
            AS_OF,
            "--db",
            str(db_path),
            "--commit",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
        env=_subprocess_env(),
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "inserted  trade" in result.stdout
    assert _counts(db_path)[0] == before_counts[0] + 1


def test_cli_gate_failure_exits_two(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """落库段抛 `GateFailure` 时退出码必须是 2（契约 §4.2 退出码表）。

    功能：
        用 monkeypatch 把 `trader_run.settle_sells` 换成抛 `GateFailure` 的桩，
        只验「异常穿过 `run_trader` → `cli.main()` 后翻成 2」这一段映射，
        不碰真实数据，也不改任何断言。
    参数：
        case_dir: 用例临时目录。
        monkeypatch: pytest 夹具，用完自动还原。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库；进程内跑一次 CLI（在抛异常前未写库）。
    """
    db_path = case_dir / "gate.db"
    _build_seed(db_path)
    before_counts = _counts(db_path)

    from stockgroup.cli import trader_run

    def _raise(*_args: object, **_kwargs: object) -> list[dict]:
        """替身：直接抛门禁失败，模拟落库段判定不一致。"""
        raise GateFailure("用例构造的落库失败")

    monkeypatch.setattr(trader_run, "settle_sells", _raise)

    exit_code = cli_main(["trader", TRADER_ID, AS_OF, "--db", str(db_path), "--commit"])

    assert exit_code == 2
    assert _counts(db_path) == before_counts
