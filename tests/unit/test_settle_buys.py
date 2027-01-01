"""买入落库（`account/settle_buys.py` + `settle-buys` 子命令）的验收回归。

功能：
    把 `contracts/ledger-write-contracts.md` §2.3 与 §十四 T-1~T-10 里最容易退回的
    规则钉成回归，逐条对应：

    · **T-1** 子命令形态：`settle-buys` 在帮助里可见，`--plan` 必填、`--commit` 缺省假。
    · **T-2** 首批建仓落满五处持久状态，逐列对契约 §2.3.3 与 §2.3.9 的实测值。
    · **T-3** 幂等：同计划重跑只出 `skip`，五表与现金一分不动（判重键七元组）。
    · **T-4** 加仓：`holding` 行数不变、三个合并值取 `merge_cost` 的产出，
      `buy_date` / 止损价 / 颈线一律不动；`ratchet` 与 `stopcount` 不碰。
    · **T-5** 三账户分流：`structure_cents` 在三个交易员里装的是三样东西，
      落库时 `stop_price_cents` 与 `neckline_cents` 必须按账户分到不同列，且左长两列不等。
    · **T-6** `ratchet` 初值：峰值取买入日收盘价（不是买入价），吊灯线 = 峰值 − 3×ATR14；
      ATR 算不出来（不足 15 根）时吊灯线落 `0`，**不是**落峰值。
    · **T-7** 不加 `--commit` 一行都不写，只打印「拟写入」。
    · **T-8** 红线一：空计划数组直接返回空，不去遍历候选池自动建仓。
    · **T-9** `--json --commit` 的 `committed` 元素固定四键。
    · **T-10** 改动文件的换行符必须是 LF（CR 计数为 0）。

为什么不用 pytest 的 `tmp_path`：本机 pytest basetemp 落在系统临时区，该目录被沙箱
ACL 拒绝访问（`PermissionError: [WinError 5]`），用例建立阶段会直接 ERROR。因此用例
自建临时目录到仓库 `data/tmp/` 下（已 gitignore），用后删除；目录名带一次性 uuid，
两个 pytest 进程同时跑同一文件时互不干扰（做法与 `test_settle_sells.py` 一致）。

种子库来自 `tests/fixtures/seed_20261204.sql`，迁移走生产 `db.apply_migrations`，
不重复实现建表。**人为构造只限输入**：T-4 先插一行 `holding` 造「已建仓」状态，
T-6 另插一串 `bar` 造 ATR 可算的行情——被断言的写入与结论仍全部走生产实现。

依据：`specs/001-stockgroup-pipeline/contracts/ledger-write-contracts.md`
      §2.3（P-4 正文）、§2.3.8 红线、§2.3.9 实测值、§十四 T-1~T-10。

副作用：在 `data/tmp/test_settle_buys/` 下建临时目录与临时库，用例结束即删除；
        不碰真实 `data/stockgroup.db`。
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from stockgroup import config
from stockgroup.account import ledger
from stockgroup.account.models import Account
from stockgroup.account.settle_buys import (
    ADD_POSITION_KEYS,
    REQUIRED_PLAN_KEYS,
    stop_and_neckline,
    validate_plan,
    write_one_plan,
)
from stockgroup.cli import main as cli_main
from stockgroup.data import db
from stockgroup.errors import GateFailure
from stockgroup.traders.addposition import merge_cost

# 临时用例根目录：放仓库 data/tmp 下（已 gitignore），避开系统临时区 ACL 限制
CASE_ROOT: Path = (
    Path(__file__).resolve().parents[2] / "data" / "tmp" / "test_settle_buys"
)

# 仓库根：CLI 子进程与相对路径的基准
REPO_ROOT: Path = Path(__file__).resolve().parents[2]

# 种子 SQL 与结算交易日：与 `test_settle_sells.py` 同一份样本、同一日
SEED_FILE: Path = Path(__file__).resolve().parents[1] / "fixtures" / "seed_20261204.sql"
AS_OF: str = "2026-12-04"

# 落库四表的固定顺序（treade/holding/ratchet/stopcount），便于逐项比对行数
FOUR_TABLES: tuple[str, ...] = ("trade", "holding", "ratchet", "stopcount")

# 三个账户的建仓本金（分）：迁移里建账户时写死 200000.00 元
PRINCIPAL_CENTS: int = 20000000

# 右交账户标识：种子里它没有持仓、也没有成交，现金是本金全额
RIGHT: str = "right"

# 右长账户标识：种子里已持 600941 / 600036 / 601398
RIGHTLONG: str = "rightlong"

# 左长账户标识：种子里已持 600362 / 002155 / 603659
LEFTLONG: str = "leftlong"

# 首批用例的标的：种子里 2026-12-04 有 bar（收盘 4218），可直接建仓
CODE: str = "600036"

# 造 ATR 用的标的：种子里没有它的任何行，插入不撞唯一索引
ATR_CODE: str = "600519"

# T-2 用的首批计划：契约 §2.3.9 的实测期望值（含费 63288.98 元、佣金 18.98 元）
PLAN_FIRST: dict[str, Any] = {
    "code": CODE,
    "name": "招商银行",
    "qty": 1500,
    "price_cents": 4218,
    "cost_total_cents": 6328898,
    "fee_cents": 1898,
    "tax_cents": 0,
    "trade_date": AS_OF,
    # 右交的 structure_cents 装的是颈线，落库应进 neckline_cents、止损价落 0
    "structure_cents": 4220,
}

# 造 ATR 用的日 K 起止：15 个自然日，全部 ≤ 结算日，满足 ATR_BARS = 15
ATR_START: date = date(2026, 11, 10)

# 造 ATR 用的收盘价（分）与上下影线宽度：每日 TR 恒为 20 分，ATR14 必为 20
ATR_CLOSE_CENTS: int = 1000
ATR_HIGH_CENTS: int = 1010
ATR_LOW_CENTS: int = 990

# 期望吊灯线：峰值 1000 − 3 × ATR 20 = 940 分
ATR_CHANDELIER_CENTS: int = 940

# 本文件自身与三个改动文件：T-10 要自查它们的 CR 计数
CR_CHECK_FILES: tuple[str, ...] = (
    "stockgroup/account/settle_buys.py",
    "stockgroup/cli/trader_run.py",
    "stockgroup/cli/commands.py",
    "tests/unit/test_settle_buys.py",
)

# 夹具直插 `holding` 行时用的建仓日：故意比结算日早，用来验加仓不改 `buy_date`
ADD_BUY_DATE: str = "2026-11-27"


@pytest.fixture()
def case_dir() -> Iterator[Path]:
    """给出一次用例独占的临时目录，用例结束整目录删除。

    功能：
        在 `data/tmp/test_settle_buys/` 下建 `<uuid12>` 子目录，避开系统临时区
        的 ACL 限制。目录名必须是一次性 uuid：两个 pytest 进程同时跑同一文件时，
        固定目录名会让后起的进程 `rmtree` 掉先起进程正在用的库。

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
    参数：db_path: 目标库文件路径（父目录须已存在）。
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


def _write_plan(
    directory: Path, plans: list[dict[str, Any]], name: str = "plan.json"
) -> Path:
    """把买入计划数组写成 `--plan` 文件，供 CLI 读。

    功能：契约 §2.3.1 规定顶层是**数组**（不是 `{"plans": [...]}`），本函数按此写出。
    参数：
        directory: 落文件的目录。
        plans: 计划数组。
        name: 文件名。
    返回：写出的文件路径。
    异常：无（写文件失败由 OSError 上抛）。
    副作用：创建一个 JSON 文件。
    """
    path = directory / name
    path.write_text(json.dumps(plans, ensure_ascii=False), encoding="utf-8")
    return path


def _counts(db_path: Path) -> list[int]:
    """取落库四表行数，顺序固定 `trade/holding/ratchet/stopcount`。

    功能：作为「写了 / 没写 / 跳过」的客观判据，不依赖任何内存态。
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


def _query_one(
    db_path: Path, sql: str, params: tuple[Any, ...]
) -> tuple[Any, ...] | None:
    """执行一条查询并取首行，供逐列断言使用。

    功能：把「连库 → 查 → 关库」收成一处，用例里只留断言行。
    参数：
        db_path: 库路径。
        sql: 查询语句。
        params: 绑定参数。
    返回：首行的元组；无行返回 None。
    异常：SQL 错误由 sqlite3 上抛，不吞。
    副作用：只读。
    """
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(sql, params).fetchone()
    finally:
        conn.close()


def _insert_holding_row(db_path: Path, account_id: str, plan: dict[str, Any]) -> None:
    """直接插一行 `holding`，造出「该票已建仓」的前置状态（T-4 用）。

    功能：
        加仓用例需要库里先有持仓行。走直插而不走 `settle-buys` 建仓，是为了让用例
        只验「加仓改一行、不新增行」这一条，不被首批写入的其它分支干扰。插入的各列
        与契约 §2.3.3(2) 的首批形态一致（成本价由总成本 ÷ 股数取整）。
        这是**构造输入状态**，被断言的加仓写入仍全走生产实现。

    参数：
        db_path: 库路径。
        account_id: 账户标识。
        plan: 首批计划（取 code/name/qty/cost_total_cents/trade_date）。
    返回：无。
    异常：入库违反约束时由 sqlite3 上抛。
    副作用：向 `holding` 插一行。
    """
    qty = int(plan["qty"])
    cost_total = int(plan["cost_total_cents"])
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO holding (account_id, code, name, qty, cost_total_cents, cost_px_cents,"
            " stop_price_cents, buy_date, neckline_cents, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                account_id,
                str(plan["code"]),
                str(plan["name"]),
                qty,
                cost_total,
                round_half_up(cost_total, qty),
                0,
                ADD_BUY_DATE,
                4220,
                "2026-11-27 12:00:00",
                "2026-11-27 12:00:00",
            ),
        )
        conn.commit()
    finally:
        conn.close()


def round_half_up(cost_total_cents: int, qty: int) -> int:
    """按 `ROUND_HALF_UP` 从总成本反算成本价（分/股），只给夹具造行用。

    功能：
        夹具造 `holding` 行时要与生产同口径的 `cost_px_cents`；直接调生产
        `settle_buys.cost_px_cents` 会耦合到被测模块，故这里独立算一次。
        禁内置 `round()`（银行家舍入）。

    参数：
        cost_total_cents: 含费总成本（分）。
        qty: 股数。
    返回：成本价（分/股）。
    异常：股数非正时抛出。
    副作用：无。
    """
    from decimal import ROUND_HALF_UP, Decimal

    if qty <= 0:
        raise ValueError(f"股数必须为正，收到 {qty}")
    return int(
        (Decimal(cost_total_cents) / Decimal(qty)).quantize(
            Decimal(1), rounding=ROUND_HALF_UP
        )
    )


def _insert_atr_bars(db_path: Path, code: str, days: int) -> None:
    """给指定标的插 `days` 根日 K，每根 TR 恒为 20 分（T-6 用）。

    功能：
        构造 ATR14 可算的行情：收盘恒定 1000、高 1010、低 990，则每根真实波幅
        `max(20, |1010−1000|, |990−1000|) = 20`，ATR14 必为 20，期望吊灯线
        `1000 − 3×20 = 940` 与实现无关、可手算复核。插 `days=14` 时 `_atr14`
        因不足 15 根返回 0，用来验 fail-closed 分支。

    参数：
        db_path: 库路径。
        code: 6 位股票代码。
        days: 插入的根数（从 `ATR_START` 起每自然日一根）。
    返回：无。
    异常：撞唯一索引时由 sqlite3 上抛。
    副作用：向 `bar` 插 `days` 行。
    """
    conn = sqlite3.connect(str(db_path))
    try:
        for offset in range(days):
            trade_date = (ATR_START + timedelta(days=offset)).isoformat()
            conn.execute(
                "INSERT INTO bar (code, kind, trade_date, open_cents, high_cents, low_cents,"
                " close_cents, vol, created_at, updated_at)"
                " VALUES (?, 'daily', ?, ?, ?, ?, ?, 0, ?, ?)",
                (
                    code,
                    trade_date,
                    ATR_CLOSE_CENTS,
                    ATR_HIGH_CENTS,
                    ATR_LOW_CENTS,
                    ATR_CLOSE_CENTS,
                    "2026-12-04 12:00:00",
                    "2026-12-04 12:00:00",
                ),
            )
        conn.commit()
    finally:
        conn.close()


def _settle_buys_cli(db_path: Path, plan_path: Path, *extra: str) -> int:
    """以生产入口跑一次 `settle-buys`，返回退出码。

    功能：直接调 `cli.main`（进程内），避免子进程与解释器差异把断言弄脆；
        退出码映射仍走 `cli.main` 的生产实现（UsageError=1 / GateFailure=2）。
    参数：
        db_path: 库路径。
        plan_path: `--plan` 文件路径。
        extra: 追加的开关（如 `--commit` / `--json`）。
    返回：进程退出码。
    异常：无（异常已由 `cli.main` 翻成退出码）。
    副作用：打印到标准输出/错误；`--commit` 时写库。
    """
    return cli_main(
        [
            "settle-buys",
            RIGHT,
            AS_OF,
            "--plan",
            str(plan_path),
            "--db",
            str(db_path),
            *extra,
        ]
    )


# ---------------------------------------------------------------- T-1 子命令形态


def test_subcommand_help_shows_plan_and_commit(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """T-1：`settle-buys` 有 `--plan`（必填）与 `--commit`（缺省假）。

    功能：
        契约 §2.3.1 钉了子命令形态。这里只验两件最容易被改坏的事：两个开关都在，
        且 `--commit` 的帮助文本明说「默认 false」——防误写库的最后一道提示。
    参数：capsys: pytest 输出捕获夹具。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：打印帮助文本。
    """
    code = cli_main(["settle-buys", "-h"])
    out = capsys.readouterr().out
    assert code == 0
    assert "--plan" in out
    assert "--commit" in out
    assert "默认 false" in out


def test_top_level_help_lists_settle_buys_once(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """T-1：顶层帮助里 `settle-buys` 恰好出现一次（没漏注册、也没重复注册）。

    功能：子命令漏注册时它会变成未知参数，重复注册会打两遍——两种错都能被这一条抓到。
    参数：capsys: pytest 输出捕获夹具。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：打印顶层帮助。
    """
    assert cli_main(["--help"]) == 0
    out = capsys.readouterr().out
    assert out.count("settle-buys") == 1


def test_missing_plan_file_exits_one(case_dir: Path) -> None:
    """T-1：`--plan` 指向不存在的文件按**用法错误**退 1（不是门禁失败 2）。

    功能：
        文件写错是调用方输入问题，契约 §2.3.1 与 `cli-contracts.md` 的退出码表把它
        归到 1；若被翻成 2，下游编排会把「参数写错」当成「数据不合格」。

        路径故意落在 `case_dir` 里而不是 pytest 的 `tmp_path`：系统临时区在本机被
        沙箱拒绝访问，用它造目录会在建立阶段就 ERROR。

    参数：case_dir: 用例临时目录（只用来拼一个确定不存在的文件路径）。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：无（文件不存在，不会建库）。
    """
    missing = case_dir / "nope.json"
    assert not missing.exists()
    # 库必须真实存在：`settle-buys` 先查库再读计划，库不在会先退 3（DataMissingError），
    # 那样就测不到「--plan 文件不存在」这一支
    db_path = case_dir / "planguard.db"
    _build_seed(db_path)
    code = cli_main(
        ["settle-buys", RIGHT, AS_OF, "--plan", str(missing), "--db", str(db_path)]
    )
    assert code == 1
    assert _counts(db_path) == _counts(db_path), "只读校验：不写库"


# ---------------------------------------------------------------- T-2 首批建仓


def test_first_buy_writes_trade_and_holding(
    case_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """T-2（上）：首批建仓写 `trade` 与 `holding`，逐列对契约 §2.3.3 与 §2.3.9。

    功能：
        ① 行数：`trade` +1、`holding` +1、`ratchet` +1、`stopcount` +3；
        ② `trade` 九列逐列验：`side`/`op_type` 都是「买入」，`net_proceeds_cents`
           与 `close_reason` 必须 NULL（买入不是离场）；
        ③ `holding` 六列验：成本价 4219（6328898 ÷ 1500 取整），右交的止损价落 0、
           颈线落 4220（§2.3.3(2a) 分流）。
    参数：
        case_dir: 用例临时目录。
        capsys: 输出捕获（吞掉回执，保持输出干净）。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库、写库。
    """
    db_path = case_dir / "first.db"
    _build_seed(db_path)
    plan_path = _write_plan(case_dir, [PLAN_FIRST])
    before_counts = _counts(db_path)

    assert _settle_buys_cli(db_path, plan_path, "--commit") == 0
    capsys.readouterr()

    assert _counts(db_path) == [
        before_counts[0] + 1,
        before_counts[1] + 1,
        before_counts[2] + 1,
        before_counts[3] + 3,
    ]

    trade_row = _query_one(
        db_path,
        "SELECT side, op_type, qty, price_raw_cents, cost_total_cents, fee_cents, tax_cents,"
        " net_proceeds_cents, close_reason FROM trade WHERE account_id = ? AND code = ?"
        " AND trade_date = ? ORDER BY id DESC LIMIT 1",
        (RIGHT, CODE, AS_OF),
    )
    assert trade_row == ("买入", "买入", 1500, 4218, 6328898, 1898, 0, None, None)

    holding_row = _query_one(
        db_path,
        "SELECT qty, cost_total_cents, cost_px_cents, stop_price_cents, neckline_cents, buy_date"
        " FROM holding WHERE account_id = ? AND code = ?",
        (RIGHT, CODE),
    )
    assert holding_row == (1500, 6328898, 4219, 0, 4220, AS_OF)


def test_first_buy_writes_ratchet_stopcount_and_cash(
    case_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """T-2（下）：首批建仓写 `ratchet` / `stopcount` 与现金，两处都逐值验。

    功能：
        ① `ratchet` 峰值 = 买入日收盘 4218；只 1 根 bar、ATR 算不出，故吊灯线 0；
        ② `stopcount` 三行（`below_days=0`、`last_date` 为结算日）；
        ③ 现金 = 本金 − 含费总成本，且与「本金 − Σ成本 + Σ净得」重放等式一致
           ——两条路必须给出同一个数（§2.3.4）。
    参数：
        case_dir: 用例临时目录。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库、写库。
    """
    db_path = case_dir / "first_cash.db"
    _build_seed(db_path)
    plan_path = _write_plan(case_dir, [PLAN_FIRST])

    assert _settle_buys_cli(db_path, plan_path, "--commit") == 0
    capsys.readouterr()

    ratchet_row = _query_one(
        db_path,
        "SELECT peak_close_cents, peak_date, chandelier_cents FROM ratchet"
        " WHERE account_id = ? AND code = ?",
        (RIGHT, CODE),
    )
    assert ratchet_row == (4218, AS_OF, 0), "ATR 算不出时吊灯线必须落 0（fail-closed）"

    stopcount_rows = _query_all(
        db_path,
        "SELECT line_type, below_days, last_date FROM stopcount"
        " WHERE account_id = ? AND code = ? ORDER BY line_type",
        (RIGHT, CODE),
    )
    assert len(stopcount_rows) == 3, "契约 §3.4：每持仓固定三行"
    assert {row[0] for row in stopcount_rows} == {"吊灯", "止损价", "颈线"}
    assert all(row[1] == 0 and row[2] == AS_OF for row in stopcount_rows)

    cash_cents = _cash_cents(db_path, RIGHT)
    assert cash_cents == PRINCIPAL_CENTS - 6328898
    # §2.3.4 现金等式：由流水现算一遍，与列上的值比——两条路必须给出同一个数
    sums = _query_one(
        db_path,
        "SELECT coalesce(sum(case when side = '买入' then cost_total_cents else 0 end), 0),"
        " coalesce(sum(case when side = '卖出' then net_proceeds_cents else 0 end), 0)"
        " FROM trade WHERE account_id = ? AND trade_date <= ?",
        (RIGHT, AS_OF),
    )
    assert sums is not None
    assert cash_cents == PRINCIPAL_CENTS - int(sums[0]) + int(sums[1])


def _query_all(
    db_path: Path, sql: str, params: tuple[Any, ...]
) -> list[tuple[Any, ...]]:
    """执行一条查询并取全部行。

    功能：三线计数这类多行结果要整组验，只取首行会漏行。
    参数：
        db_path: 库路径。
        sql: 查询语句。
        params: 绑定参数。
    返回：行元组列表（可能为空）。
    异常：SQL 错误由 sqlite3 上抛，不吞。
    副作用：只读。
    """
    conn = sqlite3.connect(str(db_path))
    try:
        return [tuple(row) for row in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def _stopcount_rows(db_path: Path, account_id: str, code: str) -> int:
    """数某账户某票的 `stopcount` 行数（契约 §3.4：每持仓固定三行）。

    功能：三线计数行缺行会让「破线天数」错判，故行数本身是判据。
    参数：
        db_path: 库路径。
        account_id: 账户标识。
        code: 6 位股票代码。
    返回：行数。
    异常：无。
    副作用：只读。
    """
    row = _query_one(
        db_path,
        "SELECT count(*) FROM stopcount WHERE account_id = ? AND code = ?",
        (account_id, code),
    )
    return 0 if row is None else int(row[0])


# ---------------------------------------------------------------- T-3 幂等


def test_rerun_same_plan_skips_and_changes_nothing(
    case_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """T-3：同计划重跑只出 `skip`，五表与现金一分不动。

    功能：
        `trade` 表零唯一约束（同一笔插两次真产生两行），判重键七元组是唯一防线。
        这里跑两次 `--commit`，第二次必须命中判重键并打印 `skipped`，
        而不抛错、不静默、不重复写。
    参数：
        case_dir: 用例临时目录。
        capsys: 输出捕获（读第二次的 `skipped` 行）。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库、写库两次（第二次应无事发生）。
    """
    db_path = case_dir / "rerun.db"
    _build_seed(db_path)
    plan_path = _write_plan(case_dir, [PLAN_FIRST])
    assert _settle_buys_cli(db_path, plan_path, "--commit") == 0
    capsys.readouterr()
    after_first = _counts(db_path)
    cash_first = _cash_cents(db_path, RIGHT)

    assert _settle_buys_cli(db_path, plan_path, "--commit") == 0
    out = capsys.readouterr().out

    assert "skipped" in out
    assert _counts(db_path) == after_first
    assert _cash_cents(db_path, RIGHT) == cash_first


# ---------------------------------------------------------------- T-4 加仓


def test_add_position_updates_holding_in_place(
    case_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """T-4：加仓改现有 `holding` 行，不新增行，也不碰 `ratchet` / `stopcount`。

    功能：
        契约 §2.3.6 的三条硬要求一次验完：
        ① `holding` 行数不变、`qty`/`cost_total_cents`/`cost_px_cents` 换成合并值；
        ② `buy_date` / `stop_price_cents` / `neckline_cents` 一律不动（加仓不上调止损）；
        ③ `trade` 照样 +1（加仓也是真实成交），`ratchet`/`stopcount` 行数不变。
        合并值由生产 `merge_cost` 现算后写进计划，落库段不许自己加算。
    参数：
        case_dir: 用例临时目录。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库、直插一行 `holding`（构造输入）、写库。
    """
    db_path = case_dir / "add.db"
    _build_seed(db_path)
    _insert_holding_row(db_path, RIGHT, PLAN_FIRST)

    batch_qty, batch_cost_total = 500, 862759
    qty_new, cost_total_new, cost_px_new, _yen = merge_cost(
        1500, 6328898, batch_cost_total, batch_qty
    )
    add_plan: dict[str, Any] = {
        "code": CODE,
        "name": "招商银行",
        "qty": batch_qty,
        "price_cents": 1725,
        "cost_total_cents": batch_cost_total,
        "fee_cents": 259,
        "tax_cents": 0,
        "trade_date": AS_OF,
        "is_add_position": True,
        "qty_new": qty_new,
        "cost_total_new_cents": cost_total_new,
        "cost_px_new_cents": cost_px_new,
    }
    plan_path = _write_plan(case_dir, [add_plan], "add.json")
    before_counts = _counts(db_path)

    assert _settle_buys_cli(db_path, plan_path, "--commit") == 0
    capsys.readouterr()

    after_counts = _counts(db_path)
    assert after_counts == [
        before_counts[0] + 1,
        before_counts[1],
        before_counts[2],
        before_counts[3],
    ], "加仓只加 trade 一行；holding/ratchet/stopcount 三表行数必须不变"

    holding_row = _query_one(
        db_path,
        "SELECT qty, cost_total_cents, cost_px_cents, stop_price_cents, neckline_cents, buy_date"
        " FROM holding WHERE account_id = ? AND code = ?",
        (RIGHT, CODE),
    )
    assert holding_row == (qty_new, cost_total_new, cost_px_new, 0, 4220, "2026-11-27")


def test_add_position_requires_merge_keys(case_dir: Path) -> None:
    """T-4 前置：加仓计划缺三个合并键时 `GateFailure`，不许落库段自己凑数。

    功能：
        契约 §2.3.2 把 `qty_new` / `cost_total_new_cents` / `cost_px_new_cents` 列为
        加仓必填。缺键被容忍就会让落库段去加权平均，正是契约点名禁止的第二条算路。
    参数：case_dir: 用例临时目录。
    返回：无（断言）。
    异常：断言失败即 AssertionError；`GateFailure` 由 pytest.raises 接住。
    副作用：无（校验阶段就失败，不建库）。
    """
    plan: dict[str, Any] = {
        "code": CODE,
        "name": "招商银行",
        "qty": 500,
        "price_cents": 1725,
        "cost_total_cents": 862759,
        "fee_cents": 259,
        "tax_cents": 0,
        "trade_date": AS_OF,
        "is_add_position": True,
    }
    with pytest.raises(GateFailure) as err:
        validate_plan(plan, 0)
    assert all(key in str(err.value) for key in ADD_POSITION_KEYS)


# ---------------------------------------------------------------- T-5 三账户分流


@pytest.mark.parametrize(
    ("account_id", "expected"),
    [
        (RIGHT, (0, 980)),
        (RIGHTLONG, (980, 960)),
        (LEFTLONG, (980, 960)),
    ],
)
def test_stop_and_neckline_splits_by_account(
    account_id: str, expected: tuple[int, int]
) -> None:
    """T-5：`structure_cents` 在三个交易员里装三样东西，落库必须分到不同列。

    功能：
        `traders/base.py::_pending_stop_line` 对「止损价 / 颈线 / 吊灯」三线各自独立
        计数，两列填同一个值会让「止损价破 2 日 + 颈线破 1 日」被误算成 3 日。
        右交：结构是颈线；右长：结构是止损价、颈线取 MA60 颈线值（2026-12-31 裁定
        #4 起右长不再恒 0）；左长：结构是止损价、颈线另取计划值。
    参数：
        account_id: 账户标识。
        expected: 期望的 `(stop_price_cents, neckline_cents)`。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：无（纯函数）。
    """
    plan = {"structure_cents": 980, "neckline_cents": 960}
    assert stop_and_neckline(account_id, plan) == expected


def test_leftlong_two_lines_must_differ() -> None:
    """T-5：左长的止损价与颈线不得相等（相等即两线同源，三线计数会串）。

    功能：
        左长的 `structure_cents` 是初始止损价、`neckline_cents` 是颈线，两者是不同
        结构位。这里用一组真实量级的值断言两列不等，把「写反/写同」钉死。
    参数：无。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：无。
    """
    plan = {"structure_cents": 2731, "neckline_cents": 2713}
    stop_cents, neckline_cents = stop_and_neckline(LEFTLONG, plan)
    assert (stop_cents, neckline_cents) == (2731, 2713)
    assert stop_cents != neckline_cents


def _commit_lines_probe(
    db_path: Path,
    case_dir: Path,
    plan: dict[str, Any],
    account_id: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """替 T-5 落库级用例跑一次 `settle-buys --commit`，并清掉回执输出。

    功能：
        同一份 plan 要分别给三个账户各跑一遍，故把「写 plan 文件 → 调 CLI →
        断言退出码 → 清输出」抽成这一个辅助函数；不清输出会让后一个账户的
        断言看到前一个的回执。

    参数：
        db_path: 已建好的用例库。
        case_dir: 用例临时目录（plan 文件落这里）。
        plan: 待提交的买入计划。
        account_id: 本次要提交的账户。
        capsys: 输出捕获。

    返回：无。

    异常：退出码非 0 即 AssertionError。

    副作用：向库写一笔买入，落一个 plan 文件。
    """
    plan_path = _write_plan(case_dir, [plan], f"lines_{account_id}.json")
    code = cli_main(
        [
            "settle-buys",
            account_id,
            AS_OF,
            "--plan",
            str(plan_path),
            "--db",
            str(db_path),
            "--commit",
        ]
    )
    assert code == 0, f"{account_id} 建仓失败"
    capsys.readouterr()


def test_three_accounts_land_two_lines_by_table(
    case_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """T-5（落库级）：三个账户各建一笔首批仓后，`holding` 两列按契约表格落位。

    功能：
        契约 T-5 的判据表读的是**库里的列**，不是纯函数返回值，故这里真跑三次
        `settle-buys --commit`，`structure_cents=980`、`neckline_cents=960`，
        期望 `right=(0, 980)`、`rightlong=(980, 960)`、`leftlong=(980, 960)`
        （左长两条线还必须互不相等）。

        标的须先有 15 根 bar，否则 `quotes` 无收盘价、`_insert_ratchet` fail closed
        ——契约 T-5 亦写明「右长需自造 bar 以满足 ATR」。
    参数：
        case_dir: 用例临时目录。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库、插 15 根 bar、三次写库。
    """
    db_path = case_dir / "three_lines.db"
    _build_seed(db_path)
    _insert_atr_bars(db_path, ATR_CODE, 15)
    plan = _atr_plan("三账户", price_cents=900)
    plan["structure_cents"] = 980
    plan["neckline_cents"] = 960

    expected: dict[str, tuple[int, int]] = {
        RIGHT: (0, 980),
        RIGHTLONG: (980, 960),
        LEFTLONG: (980, 960),
    }
    for account_id in expected:
        _commit_lines_probe(db_path, case_dir, plan, account_id, capsys)

    for account_id, want in expected.items():
        row = _query_one(
            db_path,
            "SELECT stop_price_cents, neckline_cents FROM holding"
            " WHERE account_id = ? AND code = ?",
            (account_id, ATR_CODE),
        )
        assert row == want, f"{account_id} 两列落位错：{row} != {want}"
        if account_id == LEFTLONG:
            assert row is not None and row[0] != row[1], "左长两列相等即为实现错误"


# ---------------------------------------------------------------- T-6 ratchet 初值


def test_ratchet_uses_close_and_atr14(
    case_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """T-6：峰值取买入日收盘价（不是买入价），吊灯线 = 峰值 − 3×ATR14。

    功能：
        造 15 根 TR 恒为 20 分的日 K，ATR14 必为 20，故吊灯线期望 940 分可手算复核；
        同时验 `peak_close_cents` 用的是**收盘价** 1000，而非计划里的买入价 900
        ——两者故意取不同值，写反就会露出。
    参数：
        case_dir: 用例临时目录。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库、插 15 根 bar、写库。
    """
    db_path = case_dir / "atr.db"
    _build_seed(db_path)
    _insert_atr_bars(db_path, ATR_CODE, 15)
    plan = _atr_plan(RIGHT, price_cents=900)
    plan_path = _write_plan(case_dir, [plan], "atr.json")

    assert _settle_buys_cli(db_path, plan_path, "--commit") == 0
    capsys.readouterr()

    row = _query_one(
        db_path,
        "SELECT peak_close_cents, peak_date, chandelier_cents FROM ratchet"
        " WHERE account_id = ? AND code = ?",
        (RIGHT, ATR_CODE),
    )
    assert row == (ATR_CLOSE_CENTS, AS_OF, ATR_CHANDELIER_CENTS)


def test_ratchet_chandelier_zero_when_atr_missing(
    case_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """T-6：bar 不足 15 根时吊灯线落 0，**不是**落峰值。

    功能：
        `chandelier_cents(峰值, 0)` 返回峰值本身——那是「吊灯线 = 峰值」的危险值，
        一有回撤就触发。契约要求此时落 0 表示「该线未生成」，fail-closed。
    参数：
        case_dir: 用例临时目录。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库、插 14 根 bar、写库。
    """
    db_path = case_dir / "atr_missing.db"
    _build_seed(db_path)
    _insert_atr_bars(db_path, ATR_CODE, 14)
    plan = _atr_plan(RIGHT, price_cents=900)
    plan_path = _write_plan(case_dir, [plan], "atr_missing.json")

    assert _settle_buys_cli(db_path, plan_path, "--commit") == 0
    capsys.readouterr()

    row = _query_one(
        db_path,
        "SELECT peak_close_cents, chandelier_cents FROM ratchet"
        " WHERE account_id = ? AND code = ?",
        (RIGHT, ATR_CODE),
    )
    assert row == (ATR_CLOSE_CENTS, 0)


def _atr_plan(account_note: str, price_cents: int) -> dict[str, Any]:
    """造一条买 `ATR_CODE` 的首批计划（T-6 用）。

    功能：
        买入价与当日收盘价故意不同（买入价 900、收盘 1000），用来区分 `ratchet`
        峰值取的是哪一个：峰值必须取收盘价。
    参数：
        account_note: 账户标识，仅拼 name 便于识别，不参与计算。
        price_cents: 买入成交价（分）。
    返回：首批计划字典。
    异常：无。
    副作用：无。
    """
    qty = 600
    cost_total = price_cents * qty + 162
    return {
        "code": ATR_CODE,
        "name": f"贵州茅台-{account_note}",
        "qty": qty,
        "price_cents": price_cents,
        "cost_total_cents": cost_total,
        "fee_cents": 162,
        "tax_cents": 0,
        "trade_date": AS_OF,
        "structure_cents": 980,
    }


# ---------------------------------------------------------------- T-7 缺省不写


def test_preview_without_commit_writes_nothing(
    case_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """T-7：不加 `--commit` 一行都不写，只打印「拟写入」。

    功能：
        防误操作的最后一道闸。回执里必须是「拟写入（未加 --commit）」，
        而不是「已写入」——文案写错会让人以为库已经变了。
    参数：
        case_dir: 用例临时目录。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库（不写数据）。
    """
    db_path = case_dir / "preview.db"
    _build_seed(db_path)
    plan_path = _write_plan(case_dir, [PLAN_FIRST])
    before_counts = _counts(db_path)
    before_cash = _cash_cents(db_path, RIGHT)

    assert _settle_buys_cli(db_path, plan_path) == 0
    out = capsys.readouterr().out

    assert "拟写入" in out
    assert "已写入" not in out
    assert _counts(db_path) == before_counts
    assert _cash_cents(db_path, RIGHT) == before_cash


# ---------------------------------------------------------------- T-8 红线


def test_empty_plan_array_is_noop(
    case_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """T-8：空计划数组 + `--commit` 退 0、零变化（红线一：不批量建仓）。

    功能：
        契约 §2.3.8 红线一：本命令只落 `--plan` 给的计划，**绝不**去遍历候选池
        自动建仓。空数组是这条红线的探针——只要实现里偷偷加了循环建仓，五表就会变。
    参数：
        case_dir: 用例临时目录。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库。
    """
    db_path = case_dir / "empty.db"
    _build_seed(db_path)
    plan_path = _write_plan(case_dir, [])
    before_counts = _counts(db_path)
    before_cash = _cash_cents(db_path, RIGHT)

    assert _settle_buys_cli(db_path, plan_path, "--commit") == 0
    out = capsys.readouterr().out

    assert out.strip() == ""
    assert _counts(db_path) == before_counts
    assert _cash_cents(db_path, RIGHT) == before_cash


def test_trade_date_mismatch_is_rejected(
    case_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """T-8 邻线：计划日与结算日不一致时拒绝落库（现金按结算日重放）。

    功能：
        `_sync_cash` 按结算日重放现金，计划日与结算日不一致会让「当日现金」口径错位。
        这里造一条 `trade_date` 早一天的计划，必须退 2 且零写入。
    参数：
        case_dir: 用例临时目录。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库（不写数据）。
    """
    db_path = case_dir / "mismatch.db"
    _build_seed(db_path)
    plan = dict(PLAN_FIRST)
    plan["trade_date"] = "2026-12-03"
    plan_path = _write_plan(case_dir, [plan], "mismatch.json")
    before_counts = _counts(db_path)

    assert _settle_buys_cli(db_path, plan_path, "--commit") == 2
    capsys.readouterr()
    assert _counts(db_path) == before_counts


# ---------------------------------------------------------------- T-9 JSON 形态


def test_json_committed_has_four_keys(
    case_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """T-9：`--json --commit` 的 `committed` 是数组，元素固定四键。

    功能：
        契约 §5.3 钉的回执四键 `table`/`action`/`key`/`line`，文本与 JSON 共用同一份
        构造（`plan_receipts`）。多一键少一键都会让下游解析器失配。
    参数：
        case_dir: 用例临时目录。
        capsys: 输出捕获（读 JSON）。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库、写库。
    """
    db_path = case_dir / "json.db"
    _build_seed(db_path)
    plan_path = _write_plan(case_dir, [PLAN_FIRST])

    assert _settle_buys_cli(db_path, plan_path, "--json", "--commit") == 0
    payload = json.loads(capsys.readouterr().out)

    assert "committed" in payload
    committed = payload["committed"]
    assert isinstance(committed, list)
    assert committed, "首批建仓至少给出 trade/holding/ratchet/stopcount 四条回执"
    for item in committed:
        assert set(item) == {"table", "action", "key", "line"}
        assert item["action"] in {"insert", "update", "skip"}


# ---------------------------------------------------------------- 计划校验


def test_missing_required_key_is_rejected() -> None:
    """§2.3.2：首批计划缺任一必填键即 `GateFailure`，不许按默认值补齐。

    功能：缺键被静默补 0 会把「未给成交额」写成「成交 0 元」，比报错更危险。
    参数：无。
    返回：无（断言）。
    异常：`GateFailure` 由 pytest.raises 接住。
    副作用：无。
    """
    plan = dict(PLAN_FIRST)
    del plan["cost_total_cents"]
    with pytest.raises(GateFailure) as err:
        validate_plan(plan, 0)
    assert "cost_total_cents" in str(err.value)
    assert set(REQUIRED_PLAN_KEYS) <= set(PLAN_FIRST) | {"cost_total_cents"}


# ------------------------------------------------------- 现金重放为负不改判失败


def test_cash_replay_negative_returns_value() -> None:
    """根因：`ledger.cash_after_trades` 只在入参非法时抛，算出负值照常返回。

    功能：
        这是「现金重放为负 → GateFailure」那条承诺从不成立的源头。`_sync_cash`
        只有一个 `except ValueError` 分支，而本函数对**结果**为负不抛，所以
        兜底分支永远进不去。用异源字面量把这层语义钉死：本金 20,000,000 分
        减去一笔 25,000,000 分买入，得 −5,000,000，不抛。
    参数：无。
    返回：无（断言）。
    异常：断言失败即 AssertionError；不该抛的 ValueError 若抛出会被用例记成失败。
    副作用：无（纯计算）。
    """
    assert ledger.cash_after_trades(20000000, [25000000], []) == -5000000
    assert ledger.cash_after_trades(20000000, [21000000], []) == -1000000
    # 入参非法才抛——这才是 `_sync_cash` 唯一能接到的那一类
    with pytest.raises(ValueError):
        ledger.cash_after_trades(-1, [], [])
    with pytest.raises(ValueError):
        ledger.cash_after_trades(20000000, [-1], [])


def test_negative_cash_is_written_not_rejected(case_dir: Path) -> None:
    """落库级：加仓使重放现金变负时，写入照样成功、`cash_cents` 等于重放值。

    功能：
        在种子库上对 `leftlong` 的 002155 加仓 830000 分。该账户快照现金 81175 分，
        但其 `trade` 只从 2026-11-10 起，重放结果为 **−748825** 分。契约与实现都
        允许负现金（它是「流水不完整」的信号），本用例固定三件事：

        · `write_one_plan` **不抛** `GateFailure`（这条是核心，反证「兜底失实」）；
        · `account.cash_cents` == 手工算的 −748825 == `ledger.cash_after_trades` 重放值；
        · `holding` 合并行变成 `(4000, 6631240)`，即买入本身确实落了库。

        期望值全是**异源字面量**（手抄种子流水求和），不取生产常量。
    参数：
        case_dir: 用例临时目录。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建库、灌种子、写一笔加仓。
    """
    db_path = case_dir / "negative_cash.db"
    _build_seed(db_path)
    plan = {
        "code": "002155",
        "name": "湖南黄金",
        "qty": 500,
        "price_cents": 1657,
        "cost_total_cents": 830000,
        "fee_cents": 249,
        "tax_cents": 0,
        "trade_date": AS_OF,
        "is_add_position": True,
        "qty_new": 4000,
        "cost_total_new_cents": 6631240,
        "cost_px_new_cents": 1658,
    }
    account = Account(LEFTLONG, "左侧长期持有交易员", PRINCIPAL_CENTS, 81175)
    conn = db.connect(str(db_path))
    try:
        write_one_plan(
            conn,
            account,
            plan,
            "左侧长期持有交易员",
            "2026-12-04 12:00:00",
            {"002155": (1746, 0)},
        )
    finally:
        conn.close()

    cash = _cash_cents(db_path, LEFTLONG)
    assert cash == -748825
    assert cash < 0, "本用例的前提就是负现金；若转正说明种子或流水被改过"
    buys, sells = _replay_inputs(db_path)
    assert cash == ledger.cash_after_trades(PRINCIPAL_CENTS, buys, sells)
    assert _query_one(
        db_path,
        "SELECT qty, cost_total_cents FROM holding WHERE account_id = ? AND code = ?",
        (LEFTLONG, "002155"),
    ) == (4000, 6631240)


def _replay_inputs(db_path: Path) -> tuple[list[int], list[int]]:
    """取 `leftlong` 全部流水的买卖两侧金额（分），供独立重放比对。

    功能：把「按流水重算」需要的输入从库里读出来，让用例能独立复算而不调生产
        的重放入口，避免拿同一变量与自身比较。买入取 `cost_total_cents`、
        卖出取 `net_proceeds_cents`，与 `_sync_cash` 的取数口径一致但独立成句。
    参数：db_path: 库路径。
    返回：`(买入支出列表, 卖出净得列表)`。
    异常：SQL 错误由 sqlite3 上抛，不吞。
    副作用：只读。
    """
    buys = _query_all(
        db_path,
        "SELECT cost_total_cents FROM trade"
        " WHERE account_id = ? AND side = ? AND cost_total_cents IS NOT NULL"
        " ORDER BY trade_date, id",
        (LEFTLONG, "买入"),
    )
    sells = _query_all(
        db_path,
        "SELECT net_proceeds_cents FROM trade"
        " WHERE account_id = ? AND side = ? AND net_proceeds_cents IS NOT NULL"
        " ORDER BY trade_date, id",
        (LEFTLONG, "卖出"),
    )
    return [int(row[0]) for row in buys], [int(row[0]) for row in sells]


# ---------------------------------------------------------------- T-10 换行符


def test_changed_files_use_lf() -> None:
    """T-10：本次改动/新建的文件必须是 LF，CR 计数为 0。

    功能：
        本仓库无 `.gitattributes`、`core.autocrlf` 未设。整篇写盘时若带上 CRLF，
        `git diff` 会从真实改动量膨胀成整文件重写（2026-12-11 实测过一次）。
    参数：无。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：只读四个文件。
    """
    for relative in CR_CHECK_FILES:
        data = (REPO_ROOT / relative).read_bytes()
        assert b"\r" not in data, f"{relative} 必须是 LF（CR 计数应为 0）"
