"""`settle-orders` 子命令回归：跨日挂单判定、顺延 carry 与落库（契约 §15 / §2.4.7）。

功能：
    把 `ledger-write-contracts.md` §2.4.7.9 的 O 判据钉成回归：
    O-2 注册与帮助、O-3 上一交易日取真交易日、O-4 只读零写入、
    O-5 A 类按开盘价、O-6 B 类买单按挂单价、O-7 B 类卖单临界两侧、
    O-8 停牌顺延不改价、O-9 未触及原价顺延且无 N 日上限、
    O-10 买单缺 plan 退 2、O-11 口径变更退 2 且零写入；
    另补：缺 trader 文件 / 缺库退 3、`--commit` 幂等重跑 skip、
    同 `(code, side)` 新单作废 carry、carry 内部重复退 2、文本未来式、
    13 键键序与参数错误退 1、改动文件 LF 自查。

为什么不用 `tmp_path`：本机 pytest basetemp 在系统临时区，曾被沙箱 ACL
拒绝（`PermissionError: [WinError 5]`）。用例自建临时目录到仓库
`data/tmp/test_settle_orders/<uuid12>`（已 gitignore），用例结束整目录删除；
uuid 子目录避免两个 pytest 进程同时跑本文件时互删。

种子库来自 `tests/fixtures/seed_20261204.sql`，迁移走生产
`db.apply_migrations`。迁移 004 自带 caliber 初值（11-30~12-05），会让
12-04 之后的执行日一律撞口径拒比，故建库后先清空 caliber，再由需要拒比的
用例单独插一行。

依据：`specs/001-stockgroup-pipeline/contracts/cli-contracts.md` §15（L1456-1569）；
      `specs/001-stockgroup-pipeline/contracts/ledger-write-contracts.md` §2.4.7。

副作用：在 `data/tmp/test_settle_orders/` 下建临时目录与临时库，用例结束即删除；
        不碰真实 `data/stockgroup.db` 与 `data/outputs/`。
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from stockgroup import config
from stockgroup.cli import main as cli_main
from stockgroup.data import db

# 仓库根：本文件在 tests/unit/ 下，向上两级
REPO_ROOT: Path = Path(__file__).resolve().parents[2]

# 临时用例根目录：放仓库 data/tmp 下（已 gitignore），避开系统临时区 ACL 限制
CASE_ROOT: Path = REPO_ROOT / "data" / "tmp" / "test_settle_orders"

# 种子 SQL：2026-12-04 账户样本，与 test_settle_sells / test_settle_buys 同一份
SEED_FILE: Path = Path(__file__).resolve().parents[1] / "fixtures" / "seed_20261204.sql"

# 落库四表的固定顺序，便于逐项比对行数
FOUR_TABLES: tuple[str, ...] = ("trade", "holding", "ratchet", "stopcount")

# 种子里的交易日（也是第一天的上一交易日）与紧随其后的周一执行日
SEED_DAY: str = "2026-12-04"
EXEC_DAY: str = "2026-12-07"

# §15.4 的 13 键顺序（判据本身，不从被测代码读取）
PAYLOAD_KEYS: tuple[str, ...] = (
    "ok",
    "trader_id",
    "as_of",
    "committed",
    "prev_trading_day",
    "carry_from",
    "orders",
    "filled",
    "untouched",
    "deferred",
    "superseded",
    "will_carry",
    "skipped",
)


@pytest.fixture()
def case_dir() -> Iterator[Path]:
    """给出一次用例独占的临时目录，用例结束整目录删除。

    功能：
        在 `data/tmp/test_settle_orders/` 下建 `<uuid12>` 子目录，避开系统临时区
        的 ACL 限制；目录名必须一次性，避免并发 pytest 互删。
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


@pytest.fixture()
def sandbox(monkeypatch: pytest.MonkeyPatch, case_dir: Path) -> SimpleNamespace:
    """把 outputs 改到临时目录并建好种子库，杜绝触碰真实产物与真库。

    功能：
        1) `config.OUTPUTS_DIR` 指向 `case_dir/outputs`（`settle_orders` 通过
           `config` 模块读它，monkeypatch 同模块属性即生效）；
        2) 建种子库并清空迁移自带的 caliber 行（否则 12-04 之后一律撞拒比）。
    参数：
        monkeypatch: pytest 夹具，用于 monkeypatch config。
        case_dir: 本用例独占目录。
    返回：
        SimpleNamespace，含 `case_dir` / `outputs` / `db` 三个字段。
    异常：迁移或种子执行失败即抛出（前置条件不成立，不许 skip）。
    副作用：创建临时库文件并写入种子数据。
    """
    outputs = case_dir / "outputs"
    db_path = case_dir / "settle.db"
    _build_seed(db_path)
    monkeypatch.setattr(config, "OUTPUTS_DIR", outputs)
    return SimpleNamespace(case_dir=case_dir, outputs=outputs, db=db_path)


def _build_seed(db_path: Path) -> None:
    """在指定路径建库、跑生产迁移、灌入 2026-12-04 种子并清空 caliber。

    功能：复用生产 `db.connect` / `db.apply_migrations`；清空 caliber 是为了
        让本文件各行按需插入，而不被迁移 004 的初值一律拒比。
    参数：
        db_path: 目标库文件路径（父目录须已存在）。
    返回：无。
    异常：迁移或种子执行失败即抛出。
    副作用：创建库文件与 `-wal`/`-shm` 旁文件，并写入种子数据。
    """
    conn = db.connect(str(db_path))
    try:
        db.apply_migrations(conn, config.MIGRATIONS_DIR)
        conn.executescript(SEED_FILE.read_text(encoding="utf-8"))
        conn.execute("DELETE FROM caliber")
        conn.commit()
    finally:
        conn.close()


def _write_json(path: Path, payload: dict[str, Any]) -> Path:
    """把一个字典写成 UTF-8、LF 的 JSON 文件（父目录自动创建）。

    功能：造 trader 文件 / carry 文件等输入夹具，与生产写盘形态一致。
    参数：
        path: 目标路径。
        payload: 顶层对象。
    返回：写出的路径。
    异常：无（写盘失败由 OSError 上抛）。
    副作用：创建一个目录与一个 JSON 文件。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return path


def _write_trader_file(
    outputs: Path, day_dashed: str, trader_id: str, orders: list[dict[str, Any]]
) -> Path:
    """写 `outputs/<d 紧凑>/trader_<id>_<d 紧凑>.json`（只给 orders 键）。

    功能：`settle-orders` 只读该文件的 `orders` 数组，其余键此处不造。
    参数：
        outputs: 临时 outputs 根。
        day_dashed: 日期 `'YYYY-MM-DD'`。
        trader_id: 账户标识。
        orders: 挂单数组。
    返回：写出的路径。
    异常：无。
    副作用：创建一个 JSON 文件。
    """
    compact = day_dashed.replace("-", "")
    path = outputs / compact / f"trader_{trader_id}_{compact}.json"
    return _write_json(
        path, {"trader_id": trader_id, "as_of": day_dashed, "orders": orders}
    )


def _write_carry_file(
    outputs: Path, day_dashed: str, trader_id: str, orders: list[dict[str, Any]]
) -> Path:
    """写 `outputs/<d 紧凑>/orders_carry_<id>_<d 紧凑>.json`（历史 carry 夹具）。

    功能：按生产路径与文件名造一份历史 carry，供本日读取。
    参数：
        outputs: 临时 outputs 根。
        day_dashed: 所属日期 `'YYYY-MM-DD'`。
        trader_id: 账户标识。
        orders: carry 挂单数组。
    返回：写出的路径。
    异常：无。
    副作用：创建一个 JSON 文件。
    """
    compact = day_dashed.replace("-", "")
    path = outputs / compact / f"orders_carry_{trader_id}_{compact}.json"
    return _write_json(
        path,
        {
            "trader_id": trader_id,
            "as_of": day_dashed,
            "carry_from": "none",
            "orders": orders,
        },
    )


def _carry_path(outputs: Path, day_dashed: str, trader_id: str) -> Path:
    """给出某日某账户的 carry 文件路径（不创建文件）。

    功能：断言「写了 / 没写」与读回 orders 都靠它。
    参数：
        outputs: 临时 outputs 根。
        day_dashed: 日期 `'YYYY-MM-DD'`。
        trader_id: 账户标识。
    返回：carry 文件路径。
    异常：无。
    副作用：无。
    """
    compact = day_dashed.replace("-", "")
    return outputs / compact / f"orders_carry_{trader_id}_{compact}.json"


def _insert_bar(
    db_path: Path,
    code: str,
    day: str,
    *,
    open_cents: int,
    high_cents: int,
    low_cents: int,
    close_cents: int,
) -> None:
    """插入一根日 K（`kind='daily'`），构造执行日行情输入。

    功能：执行日 12-07 及以后种子没有行情，判成交前必须补上 `bar` 行；
        只构造输入，被判定的成交仍全走生产实现。
    参数：
        db_path: 库路径。
        code: 6 位股票代码。
        day: 交易日 `'YYYY-MM-DD'`。
        open_cents / high_cents / low_cents / close_cents: 四价（分）。
    返回：无。
    异常：`sqlite3.IntegrityError`: 同一 (kind, code, trade_date) 重复时抛出。
    副作用：向 `bar` 插一行。
    """
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO bar (code, kind, trade_date, open_cents, high_cents,"
            " low_cents, close_cents, vol, created_at, updated_at)"
            " VALUES (?, 'daily', ?, ?, ?, ?, ?, 0, ?, ?)",
            (
                code,
                day,
                open_cents,
                high_cents,
                low_cents,
                close_cents,
                f"{day} 12:00:00",
                f"{day} 12:00:00",
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _insert_caliber(db_path: Path, effective_date: str, item: str) -> None:
    """插一行口径变更，构造「跨日口径变更拒比」输入。

    功能：只造判据输入，拒比判定走生产的 `_reject_caliber_change`。
    参数：
        db_path: 库路径。
        effective_date: 生效日 `'YYYY-MM-DD'`。
        item: 口径项名。
    返回：无。
    异常：唯一键冲突时由 sqlite3 抛出。
    副作用：向 `caliber` 插一行。
    """
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO caliber (effective_date, item, value, reason, affected_count,"
            " created_at, updated_at) VALUES (?, ?, 'test_value', '用例构造', NULL, ?, ?)",
            (
                effective_date,
                item,
                f"{effective_date} 12:00:00",
                f"{effective_date} 12:00:00",
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _sell_order(
    code: str,
    price_cents: int | None,
    deferred: bool,
    op_type: str = "止损",
    qty: int = 0,
) -> dict[str, Any]:
    """造一条与 `orders_payload` 同构的卖出挂单（10 键）。

    功能：A 类给 `price_cents=None` + `deferred=True`；B 类给价格 + `deferred=False`。
    参数：
        code: 股票代码。
        price_cents: 挂单价格（分），None 表示甲类结构线。
        deferred: 是否顺延。
        op_type: `止损` 或 `止盈`。
        qty: 卖出股数，0 表示全卖。
    返回：挂单字典。
    异常：无。
    副作用：无。
    """
    return {
        "code": code,
        "side": "卖出",
        "source": "甲-止损价" if price_cents is None else "乙-5%线",
        "op_type": op_type,
        "price_cents": price_cents,
        "exec_date": EXEC_DAY,
        "deferred": deferred,
        "reason": "用例构造",
        "close_reason": "主动止损" if op_type == "止损" else None,
        "qty": qty,
    }


def _buy_plan(
    code: str,
    name: str,
    qty: int,
    price_cents: int,
    cost_total_cents: int,
    fee_cents: int,
    trade_date: str,
) -> dict[str, Any]:
    """造一份 `settle_buys` 所需的买入计划（8 个必填键）。

    功能：`pre` 子对象形态照契约 §2.3.2，`trade_date` 用挂单生成日（上一交易日）。
    参数：
        code / name: 代码与简称。
        qty / price_cents: 股数与挂单价（分）。
        cost_total_cents / fee_cents: 含费总成本与手续费（分）。
        trade_date: 计划交易日 `'YYYY-MM-DD'`。
    返回：买入计划字典。
    异常：无。
    副作用：无。
    """
    return {
        "code": code,
        "name": name,
        "qty": qty,
        "price_cents": price_cents,
        "cost_total_cents": cost_total_cents,
        "fee_cents": fee_cents,
        "tax_cents": 0,
        "trade_date": trade_date,
    }


def _buy_order(plan: dict[str, Any]) -> dict[str, Any]:
    """把买入计划包成 B 类买单挂单（带 `plan` 子对象）。

    功能：按契约 §2.4.7.5 的买单形态造 order，`deferred=False`。
    参数：
        plan: `_buy_plan` 产出的计划字典。
    返回：挂单字典。
    异常：无。
    副作用：无。
    """
    return {
        "code": plan["code"],
        "side": "买入",
        "price_cents": plan["price_cents"],
        "exec_date": EXEC_DAY,
        "deferred": False,
        "plan": plan,
    }


def _counts(db_path: Path) -> list[int]:
    """取落库四表行数，顺序固定 `trade/holding/ratchet/stopcount`。

    功能：作为「写了 / 没写」的客观判据，不依赖任何内存态。
    参数：
        db_path: 库路径。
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
    异常：账户行不存在时抛 AssertionError。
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


def _run_json(
    capsys: pytest.CaptureFixture[str], argv: list[str]
) -> tuple[int, dict[str, Any]]:
    """以 `--json` 方式调用 CLI，返回退出码与解析后的整包。

    功能：清空捕获 → `cli_main(argv)` → 读 stdout，断言恰好一行 JSON 再解析。
    参数：
        capsys: pytest 输出捕获夹具。
        argv: 命令行参数（不含程序名）。
    返回：`(退出码, JSON 字典)`。
    异常：stdout 不是一行合法 JSON 时抛 AssertionError。
    副作用：清空并读取 capsys 缓冲。
    """
    capsys.readouterr()
    exit_code = cli_main(argv)
    captured = capsys.readouterr()
    lines = [line for line in captured.out.splitlines() if line.strip()]
    assert len(lines) == 1, f"--json 应只打一行，实际：{captured.out!r}"
    return exit_code, json.loads(lines[0])


# ---------------------------------------------------------------- O-2 注册与帮助


def test_help_lists_settle_orders_and_commit(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """O-2：顶层 -h 列出 settle-orders，子命令 -h 含 --commit 与 --json。

    功能：子命令注册与六个位置/选项可见，不依赖任何数据。
    参数：
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：无（只解析参数并打印帮助）。
    """
    assert cli_main(["-h"]) == 0
    top_out = capsys.readouterr().out
    assert "settle-orders" in top_out
    assert cli_main(["settle-orders", "-h"]) == 0
    sub_out = capsys.readouterr().out
    assert "--commit" in sub_out
    assert "--json" in sub_out
    assert "--db" in sub_out


def test_usage_error_invalid_date_returns_json_1(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """§15.5：非法日期属 usage_error，`--json` 出一行四字段并退 1。

    功能：`parse_date` 抛 `UsageError` → `_parse_or_exit` 预扫 `--json` 转 JSON。
    参数：
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：无。
    """
    exit_code, payload = _run_json(
        capsys, ["settle-orders", "right", "2026-13-01", "--json"]
    )
    assert exit_code == 1
    assert payload["ok"] is False
    assert payload["code"] == "usage_error"
    assert payload["exit_code"] == 1


# ---------------------------------------------------------------- O-3 上一交易日


def test_prev_trading_day_is_real_trading_day(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """O-3：周一执行日 12-07 的上一交易日是 12-04，不是自然日减一天的 12-06。

    功能：种子只有 12-03 / 12-04 两根日历行，`prev_trading_day` 查 bar 得 12-04；
        同时验 13 键键序与空 orders 时的正常收尾。
    参数：
        sandbox: outputs 隔离 + 种子库。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：只读库与临时 outputs。
    """
    _write_trader_file(sandbox.outputs, SEED_DAY, "right", [])
    exit_code, payload = _run_json(
        capsys,
        ["settle-orders", "right", EXEC_DAY, "--db", str(sandbox.db), "--json"],
    )
    assert exit_code == 0
    assert tuple(payload.keys()) == PAYLOAD_KEYS
    assert payload["prev_trading_day"] == SEED_DAY
    assert payload["carry_from"] == "none"
    assert payload["orders"] == 0
    assert payload["will_carry"] == 0
    assert payload["committed"] is False
    assert payload["as_of"] == EXEC_DAY


# ---------------------------------------------------------------- O-4 只读零写入


def test_readonly_mode_writes_nothing(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """O-4：不加 `--commit` 时四表、现金与 carry 文件全部零变化。

    功能：B 类买单未触及（low=1001 > 挂单价 1000）跑只读模式，验零写入。
    参数：
        sandbox: 隔离环境。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：无（不 commit）。
    """
    _insert_bar(
        sandbox.db,
        "600519",
        EXEC_DAY,
        open_cents=1005,
        high_cents=1010,
        low_cents=1001,
        close_cents=1005,
    )
    plan = _buy_plan("600519", "贵州茅台", 100, 1000, 100030, 30, SEED_DAY)
    _write_trader_file(sandbox.outputs, SEED_DAY, "right", [_buy_order(plan)])
    before_counts = _counts(sandbox.db)
    before_cash = _cash_cents(sandbox.db, "right")

    exit_code, payload = _run_json(
        capsys,
        ["settle-orders", "right", EXEC_DAY, "--db", str(sandbox.db), "--json"],
    )

    assert exit_code == 0
    assert len(payload["untouched"]) == 1
    assert payload["will_carry"] == 1
    assert _counts(sandbox.db) == before_counts
    assert _cash_cents(sandbox.db, "right") == before_cash
    assert not _carry_path(sandbox.outputs, EXEC_DAY, "right").exists()


# ---------------------------------------------------------------- O-5 A 类按开盘价


def test_a_class_sell_fills_at_open_price(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """O-5：A 类卖单（price_cents=None、deferred=true）按执行日开盘价成交。

    功能：右长 600036 1500 股，12-07 开盘 4100；commit 后 trade 新增一行
        price_raw_cents=4100、side=卖出、trade_date=12-07，持仓清空，现金重放。
    参数：
        sandbox: 隔离环境。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：向临时库写一笔卖出（事务内）。
    """
    _insert_bar(
        sandbox.db,
        "600036",
        EXEC_DAY,
        open_cents=4100,
        high_cents=4200,
        low_cents=4000,
        close_cents=4150,
    )
    order = _sell_order("600036", None, True, op_type="止损")
    _write_trader_file(sandbox.outputs, SEED_DAY, "rightlong", [order])

    exit_code, payload = _run_json(
        capsys,
        [
            "settle-orders",
            "rightlong",
            EXEC_DAY,
            "--db",
            str(sandbox.db),
            "--json",
            "--commit",
        ],
    )

    assert exit_code == 0
    assert payload["filled"][0]["code"] == "600036"
    assert payload["filled"][0]["side"] == "卖出"
    assert payload["filled"][0]["price_cents"] == 4100
    assert payload["filled"][0]["qty"] == 1500
    row = _query_one(
        sandbox.db,
        "SELECT side, qty, price_raw_cents, trade_date, net_proceeds_cents, fee_cents,"
        " tax_cents FROM trade WHERE account_id = 'rightlong' AND code = '600036'"
        " AND trade_date = ?",
        (EXEC_DAY,),
    )
    assert row == ("卖出", 1500, 4100, EXEC_DAY, 6145080, 1845, 3075)
    assert _query_one(
        sandbox.db,
        "SELECT count(*) FROM holding WHERE account_id = 'rightlong' AND code = '600036'",
        (),
    ) == (0,)
    assert _cash_cents(sandbox.db, "rightlong") == 20000000 - 19073473 + 6145080


# ---------------------------------------------------------------- O-6 B 类买单


def test_b_class_buy_fills_at_limit_price_not_open(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """O-6：B 类买单开盘 950、最低 940 都低于挂单价 1000，仍按 1000 成交。

    功能：验成交价恒为挂单价（不是 950、不是 940），并验落库五处状态。
    参数：
        sandbox: 隔离环境。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：向临时库写一笔买入。
    """
    _insert_bar(
        sandbox.db,
        "600519",
        EXEC_DAY,
        open_cents=950,
        high_cents=1010,
        low_cents=940,
        close_cents=980,
    )
    plan = _buy_plan("600519", "贵州茅台", 100, 1000, 100030, 30, SEED_DAY)
    _write_trader_file(sandbox.outputs, SEED_DAY, "right", [_buy_order(plan)])

    exit_code, payload = _run_json(
        capsys,
        [
            "settle-orders",
            "right",
            EXEC_DAY,
            "--db",
            str(sandbox.db),
            "--json",
            "--commit",
        ],
    )

    assert exit_code == 0
    assert payload["filled"][0] == {
        "code": "600519",
        "side": "买入",
        "price_cents": 1000,
        "qty": 100,
    }
    row = _query_one(
        sandbox.db,
        "SELECT side, price_raw_cents, qty, trade_date, cost_total_cents"
        " FROM trade WHERE account_id = 'right' AND code = '600519'",
        (),
    )
    assert row == ("买入", 1000, 100, EXEC_DAY, 100030)
    assert _query_one(
        sandbox.db,
        "SELECT qty, cost_total_cents FROM holding"
        " WHERE account_id = 'right' AND code = '600519'",
        (),
    ) == (100, 100030)
    assert _query_one(
        sandbox.db,
        "SELECT peak_close_cents, chandelier_cents FROM ratchet"
        " WHERE account_id = 'right' AND code = '600519'",
        (),
    ) == (980, 0)
    assert _cash_cents(sandbox.db, "right") == 20000000 - 100030


# ---------------------------------------------------------------- O-7 B 类卖单临界


@pytest.mark.parametrize(("high_cents", "touched"), [(2000, True), (1999, False)])
def test_b_class_sell_boundary_high_price(
    sandbox: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    high_cents: int,
    touched: bool,
) -> None:
    """O-7：B 类卖单挂 2000，最高 2000 成交；最高 1999 不成交。

    功能：临界两侧各测一次，验「触及即成交、成交价恒为挂单价」。
    参数：
        sandbox: 隔离环境。
        capsys: 输出捕获。
        high_cents: 执行日最高价（分）。
        touched: 期望是否成交。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：成交分支向临时库写一笔卖出；未成交分支只写 carry。
    """
    _insert_bar(
        sandbox.db,
        "601398",
        EXEC_DAY,
        open_cents=1950,
        high_cents=high_cents,
        low_cents=1900,
        close_cents=1990,
    )
    order = _sell_order("601398", 2000, False, op_type="止盈")
    _write_trader_file(sandbox.outputs, SEED_DAY, "rightlong", [order])

    exit_code, payload = _run_json(
        capsys,
        [
            "settle-orders",
            "rightlong",
            EXEC_DAY,
            "--db",
            str(sandbox.db),
            "--json",
            "--commit",
        ],
    )

    assert exit_code == 0
    if touched:
        assert len(payload["filled"]) == 1
        assert payload["untouched"] == []
        assert payload["filled"][0]["price_cents"] == 2000
        assert _query_one(
            sandbox.db,
            "SELECT price_raw_cents, qty FROM trade WHERE account_id = 'rightlong'"
            " AND code = '601398' AND trade_date = ?",
            (EXEC_DAY,),
        ) == (2000, 7700)
    else:
        assert payload["filled"] == []
        assert len(payload["untouched"]) == 1
        assert payload["untouched"][0]["price_cents"] == 2000
        assert payload["will_carry"] == 1
        assert _query_one(
            sandbox.db,
            "SELECT count(*) FROM trade WHERE trade_date = ?",
            (EXEC_DAY,),
        ) == (0,)


# ---------------------------------------------------------------- O-8 停牌顺延


def test_suspended_day_deferred_keeps_price_and_no_write(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """O-8：执行日无该票 bar（末根早于执行日）→ 顺延、不落库、carry 原价不变。

    功能：600941 在 12-07 无 bar；commit 后四表不动、现金不动，carry 里该条
        `price_cents` 与原值逐字相等；`deferred` 数组长度 1（按 §15.4，无
        `deferred_count` 键）。
    参数：
        sandbox: 隔离环境。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：写一份 carry 文件。
    """
    order = _sell_order("600941", 11000, False, op_type="止盈")
    _write_trader_file(sandbox.outputs, SEED_DAY, "rightlong", [order])
    before_counts = _counts(sandbox.db)
    before_cash = _cash_cents(sandbox.db, "rightlong")

    exit_code, payload = _run_json(
        capsys,
        [
            "settle-orders",
            "rightlong",
            EXEC_DAY,
            "--db",
            str(sandbox.db),
            "--json",
            "--commit",
        ],
    )

    assert exit_code == 0
    assert len(payload["deferred"]) == 1
    assert payload["deferred"][0]["code"] == "600941"
    assert payload["deferred"][0]["cause"] == "停牌顺延"
    assert "deferred_count" not in payload
    assert _counts(sandbox.db) == before_counts
    assert _cash_cents(sandbox.db, "rightlong") == before_cash
    carry = json.loads(
        _carry_path(sandbox.outputs, EXEC_DAY, "rightlong").read_text(encoding="utf-8")
    )
    assert len(carry["orders"]) == 1
    assert carry["orders"][0]["price_cents"] == order["price_cents"] == 11000


# ---------------------------------------------------------------- O-9 无 N 日上限


def test_untouched_order_stays_in_carry_for_seven_trading_days(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """O-9：连续 7 个交易日未触及，第 7 日该条仍在 carry 且 price_cents 不变。

    功能：B 类买单挂 1000，7 天 low 恒 1001（未触及）；逐日 `--commit`，
        每天 carry 都保留原价 1000，结束后仍 1 条——证明没有 N 日上限。
    参数：
        sandbox: 隔离环境。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：逐日写 carry 文件；库不写（未触及）。
    """
    days = (
        "2026-12-07",
        "2026-12-08",
        "2026-12-09",
        "2026-12-10",
        "2026-12-11",
        "2026-12-14",
        "2026-12-15",
    )
    plan = _buy_plan("600519", "贵州茅台", 100, 1000, 100030, 30, SEED_DAY)
    order = _buy_order(plan)
    _write_trader_file(sandbox.outputs, SEED_DAY, "right", [order])
    for day in days:
        _insert_bar(
            sandbox.db,
            "600519",
            day,
            open_cents=1005,
            high_cents=1010,
            low_cents=1001,
            close_cents=1005,
        )
    trade_before = _counts(sandbox.db)

    for index, day in enumerate(days):
        if index > 0:
            # 前一日 trader 文件留空挂单，确保本日只承接 carry 里的那条
            _write_trader_file(sandbox.outputs, days[index - 1], "right", [])
        exit_code, payload = _run_json(
            capsys,
            [
                "settle-orders",
                "right",
                day,
                "--db",
                str(sandbox.db),
                "--json",
                "--commit",
            ],
        )
        assert exit_code == 0
        assert len(payload["untouched"]) == 1, (day, payload)
        assert payload["will_carry"] == 1, (day, payload)
        carry = json.loads(
            _carry_path(sandbox.outputs, day, "right").read_text(encoding="utf-8")
        )
        assert len(carry["orders"]) == 1, day
        assert carry["orders"][0]["price_cents"] == 1000, day
    assert _counts(sandbox.db) == trade_before


# ---------------------------------------------------------------- O-10 缺 plan


def test_buy_order_without_plan_is_gate_failure(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """O-10：买单缺 `plan` 子对象 → 退 2、gate_failure、message 点明缺 plan。

    功能：不许退 0 静默跳过、不许现算 qty；同时验零写入。
    参数：
        sandbox: 隔离环境。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：无（门禁在落库前退出）。
    """
    order = {
        "code": "600519",
        "side": "买入",
        "price_cents": 1000,
        "exec_date": EXEC_DAY,
        "deferred": False,
    }
    _write_trader_file(sandbox.outputs, SEED_DAY, "right", [order])
    before_counts = _counts(sandbox.db)

    exit_code, payload = _run_json(
        capsys,
        [
            "settle-orders",
            "right",
            EXEC_DAY,
            "--db",
            str(sandbox.db),
            "--json",
            "--commit",
        ],
    )

    assert exit_code == 2
    assert payload["ok"] is False
    assert payload["code"] == "gate_failure"
    assert "plan" in payload["message"]
    assert _counts(sandbox.db) == before_counts
    assert not _carry_path(sandbox.outputs, EXEC_DAY, "right").exists()


# ---------------------------------------------------------------- O-11 口径拒比


def test_caliber_change_between_days_rejects_with_zero_write(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """O-11：prev 之后、执行日及之前有 caliber 行 → 退 2、message 含 item 与日期。

    功能：先于任何落库与写盘；验零写入。
    参数：
        sandbox: 隔离环境。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：无（门禁在落库前退出）。
    """
    _insert_caliber(sandbox.db, EXEC_DAY, "test_caliber_item")
    _write_trader_file(sandbox.outputs, SEED_DAY, "right", [])
    before_counts = _counts(sandbox.db)

    exit_code, payload = _run_json(
        capsys,
        ["settle-orders", "right", EXEC_DAY, "--db", str(sandbox.db), "--json"],
    )

    assert exit_code == 2
    assert payload["code"] == "gate_failure"
    assert "test_caliber_item" in payload["message"]
    assert EXEC_DAY in payload["message"]
    assert _counts(sandbox.db) == before_counts
    assert not _carry_path(sandbox.outputs, EXEC_DAY, "right").exists()


# ---------------------------------------------------------------- 缺数据退 3


def test_missing_prev_trader_file_returns_data_missing(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """§15.5：上一交易日 trader 文件缺文件 → data_missing、退 3（不是 0）。

    功能：不许把缺文件当空 `orders`；同时验零写入。
    参数：
        sandbox: 隔离环境。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：无。
    """
    exit_code, payload = _run_json(
        capsys,
        ["settle-orders", "right", EXEC_DAY, "--db", str(sandbox.db), "--json"],
    )
    assert exit_code == 3
    assert payload["ok"] is False
    assert payload["code"] == "data_missing"
    assert "上一交易日挂单计划" in payload["message"]
    assert not _carry_path(sandbox.outputs, EXEC_DAY, "right").exists()


def test_missing_db_returns_data_missing_and_does_not_create_file(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """§15.5：库文件不存在 → data_missing 退 3，且不许顺手建一个空库。

    功能：`db.connect` 会新建空文件，命令必须先查存在性。
    参数：
        sandbox: 隔离环境。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：无。
    """
    missing = sandbox.case_dir / "nope.db"
    exit_code, payload = _run_json(
        capsys,
        ["settle-orders", "right", EXEC_DAY, "--db", str(missing), "--json"],
    )
    assert exit_code == 3
    assert payload["code"] == "data_missing"
    assert "数据库文件不存在" in payload["message"]
    assert not missing.exists()


# ---------------------------------------------------------------- 幂等与 carry 规则


def test_commit_rerun_skips_and_rewrites_carry_identically(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """§15.3：同日重复 `--commit`，七元组拦下已落库成交，carry 整份重写同内容。

    功能：同一 A 类卖单提交两次：第二次 `filled` 空、`skipped` 1 条、库行数
        与现金不变、carry 文件字节相同。
    参数：
        sandbox: 隔离环境。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：第一次向临时库写一笔卖出；第二次只读。
    """
    _insert_bar(
        sandbox.db,
        "600036",
        EXEC_DAY,
        open_cents=4100,
        high_cents=4200,
        low_cents=4000,
        close_cents=4150,
    )
    order = _sell_order("600036", None, True, op_type="止损")
    _write_trader_file(sandbox.outputs, SEED_DAY, "rightlong", [order])
    argv = [
        "settle-orders",
        "rightlong",
        EXEC_DAY,
        "--db",
        str(sandbox.db),
        "--json",
        "--commit",
    ]

    code1, _ = _run_json(capsys, argv)
    assert code1 == 0
    after_first_counts = _counts(sandbox.db)
    after_first_cash = _cash_cents(sandbox.db, "rightlong")
    carry_file = _carry_path(sandbox.outputs, EXEC_DAY, "rightlong")
    first_carry = carry_file.read_bytes()

    code2, payload2 = _run_json(capsys, argv)

    assert code2 == 0
    assert payload2["filled"] == []
    assert len(payload2["skipped"]) == 1
    assert payload2["skipped"][0]["code"] == "600036"
    assert payload2["skipped"][0]["price_cents"] == 4100
    assert payload2["skipped"][0]["qty"] == 1500
    assert _counts(sandbox.db) == after_first_counts
    assert _cash_cents(sandbox.db, "rightlong") == after_first_cash
    assert carry_file.read_bytes() == first_carry


def test_new_order_supersedes_same_code_and_side_carry(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """§2.4.7.6：同 `(code, side)` 的新挂单作废旧 carry 条目，只按新单成交。

    功能：carry 里 600036/卖出 挂 2000；12-07 新单 600036/卖出 挂 2100；
        12-08 最高 2200 → 只成交一笔且价 2100，`superseded=["600036/卖出"]`。
    参数：
        sandbox: 隔离环境。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：向临时库写一笔卖出并写 carry。
    """
    _insert_bar(
        sandbox.db,
        "600036",
        "2026-12-07",
        open_cents=2050,
        high_cents=2100,
        low_cents=2000,
        close_cents=2080,
    )
    _insert_bar(
        sandbox.db,
        "600036",
        "2026-12-08",
        open_cents=2050,
        high_cents=2200,
        low_cents=2000,
        close_cents=2150,
    )
    old_order = _sell_order("600036", 2000, False, op_type="止盈")
    _write_carry_file(sandbox.outputs, "2026-12-07", "rightlong", [old_order])
    new_order = _sell_order("600036", 2100, False, op_type="止盈")
    _write_trader_file(sandbox.outputs, "2026-12-07", "rightlong", [new_order])

    exit_code, payload = _run_json(
        capsys,
        [
            "settle-orders",
            "rightlong",
            "2026-12-08",
            "--db",
            str(sandbox.db),
            "--json",
            "--commit",
        ],
    )

    assert exit_code == 0
    assert payload["carry_from"] == "2026-12-07"
    assert payload["orders"] == 1
    assert payload["superseded"] == ["600036/卖出"]
    assert len(payload["filled"]) == 1
    assert payload["filled"][0]["price_cents"] == 2100
    assert _query_one(
        sandbox.db,
        "SELECT price_raw_cents FROM trade WHERE account_id = 'rightlong'"
        " AND code = '600036' AND trade_date = '2026-12-08'",
        (),
    ) == (2100,)
    carry = json.loads(
        _carry_path(sandbox.outputs, "2026-12-08", "rightlong").read_text(
            encoding="utf-8"
        )
    )
    assert carry["orders"] == []


def test_duplicate_keys_inside_carry_is_gate_failure(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """§15.5：carry 内部同 `(code, side)` 两条 → 退 2（不替它选一条）。

    功能：carry 文件放两条 600036/卖出，执行日 12-08 直接拒。
    参数：
        sandbox: 隔离环境。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：无（门禁在落库前退出）。
    """
    _insert_bar(
        sandbox.db,
        "600036",
        "2026-12-07",
        open_cents=2050,
        high_cents=2100,
        low_cents=2000,
        close_cents=2080,
    )
    dup_orders = [
        _sell_order("600036", 2000, False, op_type="止盈"),
        _sell_order("600036", 2100, False, op_type="止盈"),
    ]
    _write_carry_file(sandbox.outputs, "2026-12-07", "rightlong", dup_orders)
    _write_trader_file(sandbox.outputs, "2026-12-07", "rightlong", [])
    before_counts = _counts(sandbox.db)

    exit_code, payload = _run_json(
        capsys,
        [
            "settle-orders",
            "rightlong",
            "2026-12-08",
            "--db",
            str(sandbox.db),
            "--json",
            "--commit",
        ],
    )

    assert exit_code == 2
    assert payload["code"] == "gate_failure"
    assert "同一 (code, side)" in payload["message"]
    assert _counts(sandbox.db) == before_counts


# ---------------------------------------------------------------- 文本回执


def test_text_mode_uses_will_carry_and_carried_labels(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """§15.2 第 8 条：文本回执未 commit 用 `will_carry=`，commit 后用 `carried=`。

    功能：同一未触及 B 类买单，只读模式打 `will_carry=` 与 `carry_from=none`，
        commit 模式打 `carried=`；同时验未触及明细行形态。
    参数：
        sandbox: 隔离环境。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：commit 模式写一份 carry 文件。
    """
    _insert_bar(
        sandbox.db,
        "600519",
        EXEC_DAY,
        open_cents=1005,
        high_cents=1010,
        low_cents=1001,
        close_cents=1005,
    )
    plan = _buy_plan("600519", "贵州茅台", 100, 1000, 100030, 30, SEED_DAY)
    _write_trader_file(sandbox.outputs, SEED_DAY, "right", [_buy_order(plan)])
    base = ["settle-orders", "right", EXEC_DAY, "--db", str(sandbox.db)]

    capsys.readouterr()
    assert cli_main(base) == 0
    out_preview = capsys.readouterr().out
    assert "will_carry=1" in out_preview
    assert "carry_from=none" in out_preview
    assert "untouched  600519/买入  price_cents=1000" in out_preview
    assert "未加 --commit" in out_preview
    assert "carried=" not in out_preview

    capsys.readouterr()
    assert cli_main(base + ["--commit"]) == 0
    out_commit = capsys.readouterr().out
    assert "carried=1" in out_commit
    assert "will_carry=" not in out_commit


# ---------------------------------------------------------------- T-4 A 类买单费用重算


def test_a_class_buy_recomputes_fee_at_open_price(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """T-4（裁定 Q-2）：A 类买单按执行日开盘价成交，fee/cost_total 必须按开盘价重算。

    功能：旧 plan 按挂单日参考价 424 算（qty 15700、fee 1997、cost_total 6658797），
        执行日开盘 425，A 类（price_cents=None、deferred=False）按开盘价 425 成交；
        落库的 `fee_cents` / `tax_cents` / `cost_total_cents` 必须重算为
        2002 / 0 / 6674502（425×15700=6672500 + 2002），不得沿用旧值；
        `compute_fees` 是费率唯一出处，本用例按契约数值独立算期望。
    参数：
        sandbox: 隔离环境。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：向临时库写一笔买入（事务内）。
    """
    # 开盘 425 触发 A 类按开盘价成交；最低 420 也低于参考价，但 A 类不看 low
    _insert_bar(
        sandbox.db,
        "600930",
        EXEC_DAY,
        open_cents=425,
        high_cents=430,
        low_cents=420,
        close_cents=428,
    )
    plan = _buy_plan("600930", "华电新能", 15700, 424, 6658797, 1997, SEED_DAY)
    a_order = {
        "code": "600930",
        "side": "买入",
        "price_cents": None,
        "exec_date": EXEC_DAY,
        "deferred": False,
        "plan": plan,
    }
    _write_trader_file(sandbox.outputs, SEED_DAY, "right", [a_order])

    exit_code, payload = _run_json(
        capsys,
        [
            "settle-orders",
            "right",
            EXEC_DAY,
            "--db",
            str(sandbox.db),
            "--json",
            "--commit",
        ],
    )

    assert exit_code == 0
    assert payload["filled"] == [
        {"code": "600930", "side": "买入", "price_cents": 425, "qty": 15700}
    ]
    # 成交价与含费金额按开盘价重算，旧值（424/1997/6658797）不得残留
    assert _query_one(
        sandbox.db,
        "SELECT side, qty, price_raw_cents, fee_cents, tax_cents, cost_total_cents,"
        " trade_date FROM trade WHERE account_id = 'right' AND code = '600930'",
        (),
    ) == ("买入", 15700, 425, 2002, 0, 6674502, EXEC_DAY)
    assert _query_one(
        sandbox.db,
        "SELECT qty, cost_total_cents FROM holding"
        " WHERE account_id = 'right' AND code = '600930'",
        (),
    ) == (15700, 6674502)
    # 现金按重算后的含费成本扣减，不是旧值
    assert _cash_cents(sandbox.db, "right") == 20000000 - 6674502


def test_a_class_buy_recompute_is_idempotent_value(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """T-4 对照：同价 425 的 plan 若本来就按 425 算，重算结果与原值一致（不重复加费）。

    功能：反向对照——把 plan 的 fee/cost_total 先按 425 写成 2002/6674502，
        跑同一 A 类买单，落库仍是 2002/6674502，证明重算是「按成交价重算」
        而不是「在旧值上叠加」。
    参数：
        sandbox: 隔离环境。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：向临时库写一笔买入。
    """
    _insert_bar(
        sandbox.db,
        "600930",
        EXEC_DAY,
        open_cents=425,
        high_cents=430,
        low_cents=420,
        close_cents=428,
    )
    plan = _buy_plan("600930", "华电新能", 15700, 425, 6674502, 2002, SEED_DAY)
    a_order = {
        "code": "600930",
        "side": "买入",
        "price_cents": None,
        "exec_date": EXEC_DAY,
        "deferred": False,
        "plan": plan,
    }
    _write_trader_file(sandbox.outputs, SEED_DAY, "right", [a_order])

    exit_code, _ = _run_json(
        capsys,
        [
            "settle-orders",
            "right",
            EXEC_DAY,
            "--db",
            str(sandbox.db),
            "--json",
            "--commit",
        ],
    )
    assert exit_code == 0
    assert _query_one(
        sandbox.db,
        "SELECT fee_cents, tax_cents, cost_total_cents FROM trade"
        " WHERE account_id = 'right' AND code = '600930'",
        (),
    ) == (2002, 0, 6674502)


# ---------------------------------------------------------------- O-12 LF 自查


def test_changed_files_use_lf() -> None:
    """O-12：本次新建/改动的实现与用例文件必须是 LF（CR 计数为 0）。

    功能：仓库无 `.gitattributes`、`core.autocrlf` 未设；整篇写盘带 CRLF 会
        让 `git diff` 从真实改动量膨胀成整文件重写。
    参数：无。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：只读三个文件。
    """
    changed = (
        "stockgroup/cli/settle_orders.py",
        "stockgroup/cli/settle_orders_fill.py",
        "tests/unit/test_settle_orders.py",
    )
    for relative in changed:
        data = (REPO_ROOT / relative).read_bytes()
        assert b"\r" not in data, f"{relative} 必须是 LF（CR 计数应为 0）"
