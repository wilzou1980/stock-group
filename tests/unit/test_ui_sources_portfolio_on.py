"""按日资产与持仓读取器（read_portfolio_on）的承重用例（W140）。

功能：
    用隔离的临时 SQLite 库，逐支钉住 `stockgroup.ui.sources.read_portfolio_on`：
    ①快照优先：当日有 `equity_curve` 行即取快照三数，来源标 snapshot；
    ②缺快照退回流水回放：现金 = 本金 − Σ买入 + Σ卖出净得，市值 = 股数 × 当日收盘；
    ③清仓即出池：买卖相抵为 0 的票不得留在持仓明细；
    ④缺当日收盘价：该票市值/浮盈为 None、账户 unavailable、不借邻日价；
    ⑤流水金额列为 NULL：整行不计且账户 unavailable，不按 0 继续算账；
    ⑥快照与回放并存时给 replay_mismatch_cents，且数值可手工核对；
    ⑦非法日期与库缺失一律 ok=False、不抛异常；
    ⑧只读：调用前后各表行完全一致，且 available_dates 升序去重。
参数：无（常量见下）。
返回：无（pytest 收集）。
异常：断言失败抛 AssertionError。
副作用：在 `data/tmp/` 下建 `_w140_` 前缀临时目录，用例结束只删自建目录；
        不碰真实 `data/stockgroup.db` 与 `data/outputs/`。
"""

from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path
from typing import Any

import pytest

from stockgroup import config
from stockgroup.ui import sources

# 临时夹具根：沿用项目 TMP_DIR，不请 pytest 的 tmp_path（本机沙箱下会 WinError 5）
CASE_ROOT: Path = Path(config.TMP_DIR)

# 三账户本金：20 万元，与迁移 002 的初值一致
PRINCIPAL: int = 20000000

# 造数时间戳：UTC TEXT，与生产口径一致
TS: str = "2026-12-18 12:00:00"

# 建表脚本：列定义照 001/002/003/005/006 迁移补全，只去掉约束里的中文注释
SCHEMA_SQL: str = """
CREATE TABLE account (
    id TEXT PRIMARY KEY, trader TEXT NOT NULL, principal_cents INTEGER NOT NULL,
    cash_cents INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE bar (
    id INTEGER PRIMARY KEY, code TEXT NOT NULL, kind TEXT NOT NULL,
    trade_date TEXT NOT NULL, open_cents INTEGER NOT NULL, high_cents INTEGER NOT NULL,
    low_cents INTEGER NOT NULL, close_cents INTEGER NOT NULL, vol INTEGER NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE holding (
    id INTEGER PRIMARY KEY, account_id TEXT NOT NULL, code TEXT NOT NULL,
    name TEXT NOT NULL, qty INTEGER NOT NULL, cost_total_cents INTEGER,
    cost_px_cents INTEGER, stop_price_cents INTEGER, neckline_cents INTEGER,
    buy_date TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE trade (
    id INTEGER PRIMARY KEY, account_id TEXT NOT NULL, code TEXT NOT NULL,
    name TEXT NOT NULL, side TEXT NOT NULL, qty INTEGER NOT NULL,
    price_raw_cents INTEGER NOT NULL, cost_total_cents INTEGER,
    net_proceeds_cents INTEGER, fee_cents INTEGER NOT NULL, tax_cents INTEGER NOT NULL,
    trade_date TEXT NOT NULL, op_type TEXT NOT NULL, reason TEXT,
    close_reason TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE equity_curve (
    account_id TEXT NOT NULL, trade_date TEXT NOT NULL, cash_cents INTEGER NOT NULL,
    market_value_cents INTEGER NOT NULL, total_asset_cents INTEGER NOT NULL,
    PRIMARY KEY (account_id, trade_date)
);
"""

# 账户行：三账户各 20 万本金，库内现金不参与回放（回放从本金起算）
ACCOUNT_ROWS: tuple[tuple[Any, ...], ...] = (
    ("rightlong", "右侧长期持有交易员", PRINCIPAL, PRINCIPAL, TS, TS),
    ("leftlong", "左侧长期持有交易员", PRINCIPAL, PRINCIPAL, TS, TS),
    ("right", "右侧交易员", PRINCIPAL, PRINCIPAL, TS, TS),
)

# 行情行：12-10 与 12-11 各有 600036 收盘（证按日取价）；12-12 故意无 601398（测缺价）；
# 12-18 给 601398 收盘（测快照日的持仓市值）
BAR_ROWS: tuple[tuple[Any, ...], ...] = (
    ("600036", "daily", "2026-12-10", 500, 510, 498, 505, 1000, TS, TS),
    ("600036", "daily", "2026-12-11", 520, 535, 518, 530, 900, TS, TS),
    ("002155", "daily", "2026-12-10", 1650, 1700, 1640, 1690, 800, TS, TS),
    ("000807", "daily", "2026-12-11", 2400, 2450, 2380, 2410, 700, TS, TS),
    ("000807", "daily", "2026-12-18", 2390, 2440, 2380, 2410, 700, TS, TS),
    ("601398", "daily", "2026-12-18", 940, 960, 930, 950, 600, TS, TS),
)

# 成交流水：字段顺序即读取器 SELECT 顺序
# id1/2 右长：12-10 买 600036 1000 股、12-11 全部卖出 → 清仓出池，现金净增 30000 分
# id3 左长：12-10 买 002155 2000 股，一直持有 → 12-11 市值按 1690 分/股
# id4 右侧：12-12 买 601398 100 股，当日故意无 bar → 缺价分支
# id5 左长：12-11 买 000807 2600 股但成本列 NULL → 作废记录分支
TRADE_ROWS: tuple[tuple[Any, ...], ...] = (
    (
        1,
        "rightlong",
        "600036",
        "招商银行",
        "买入",
        1000,
        5000,
        500000,
        None,
        150,
        0,
        "2026-12-10",
        "买入",
        "首次建仓",
        None,
        TS,
        TS,
    ),
    (
        2,
        "rightlong",
        "600036",
        "招商银行",
        "卖出",
        1000,
        5300,
        None,
        530000,
        159,
        265,
        "2026-12-11",
        "止盈",
        "估值分位止盈",
        "止盈离场",
        TS,
        TS,
    ),
    (
        3,
        "leftlong",
        "002155",
        "湖南黄金",
        "买入",
        2000,
        1700,
        3400000,
        None,
        1020,
        0,
        "2026-12-10",
        "买入",
        "首次建仓",
        None,
        TS,
        TS,
    ),
    (
        4,
        "right",
        "601398",
        "工商银行",
        "买入",
        100,
        900,
        90000,
        None,
        27,
        0,
        "2026-12-12",
        "买入",
        "试仓",
        None,
        TS,
        TS,
    ),
    (
        5,
        "leftlong",
        "000807",
        "云铝股份",
        "买入",
        2600,
        2488,
        None,
        None,
        0,
        0,
        "2026-12-11",
        "买入",
        "作废记录",
        None,
        TS,
        TS,
    ),
)

# 净值快照：只造 12-18 一天，三账户都在；左长金额与回放无关（其流水有 NULL 行）
# 12-17 只给左长一条：用来测「非最新快照日不得借 holding 表兜底」的分支
SNAPSHOT_ROWS: tuple[tuple[Any, ...], ...] = (
    ("rightlong", "2026-12-18", 20030000, 0, 20030000),
    ("leftlong", "2026-12-18", 1000000, 500000, 1500000),
    ("right", "2026-12-18", 19910000, 95000, 20005000),
    ("leftlong", "2026-12-17", 1000000, 500000, 1500000),
)

# 持仓表行：只给左长（其流水含 NULL 行、无法重放），用于测「最新快照日」的明细兜底
HOLDING_ROWS: tuple[tuple[Any, ...], ...] = (
    (
        "leftlong",
        "000807",
        "云铝股份",
        2600,
        6468140,
        2488,
        2380,
        2410,
        "2026-11-10",
        TS,
        TS,
    ),
)


def _new_case_root() -> Path:
    """在 TMP_DIR 下建一个 UUID 临时根目录。

    功能：给每用例一个不重名的工作目录，避免并发时互相删库。
    参数：无。
    返回：已 mkdir 的绝对路径。
    异常：mkdir 失败时原样抛出（不静默跳过隔离）。
    副作用：建一层目录，用例结束由 fixture 只删该目录。
    """
    root = CASE_ROOT / f"_w140_{uuid.uuid4().hex[:12]}"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _seed_db(db_path: Path) -> None:
    """按迁移列结构建最小库并灌入承重造数。

    功能：建五表并插入能区分各口径的样本行（快照日、回放日、缺价日、NULL 行）。
    参数：
        db_path: 临时库绝对路径（与 config.DB_PATH 指向同一处）。
    返回：无。
    异常：sqlite3.Error 原样抛出（夹具有问题应红，不许吞）。
    副作用：写一个临时 SQLite 文件；写连接同样开 foreign_keys。
    """
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.executescript(SCHEMA_SQL)
        conn.executemany(
            "INSERT INTO account (id, trader, principal_cents, cash_cents, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            ACCOUNT_ROWS,
        )
        conn.executemany(
            "INSERT INTO bar (code, kind, trade_date, open_cents, high_cents, "
            "low_cents, close_cents, vol, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            BAR_ROWS,
        )
        conn.executemany(
            "INSERT INTO trade (id, account_id, code, name, side, qty, "
            "price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, "
            "tax_cents, trade_date, op_type, reason, close_reason, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
            "?, ?, ?, ?, ?, ?)",
            TRADE_ROWS,
        )
        conn.executemany(
            "INSERT INTO equity_curve (account_id, trade_date, cash_cents, "
            "market_value_cents, total_asset_cents) VALUES (?, ?, ?, ?, ?)",
            SNAPSHOT_ROWS,
        )
        conn.executemany(
            "INSERT INTO holding (account_id, code, name, qty, cost_total_cents, "
            "cost_px_cents, stop_price_cents, neckline_cents, buy_date, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            HOLDING_ROWS,
        )
        conn.commit()
    finally:
        conn.close()


def _snapshot_db(db_path: Path) -> dict[str, list[tuple[Any, ...]]]:
    """只读深拷贝五张表的全部行，作为「读取器不写库」的前后对比基准。

    功能：逐表 SELECT * ORDER BY rowid，供调用前后逐字节比对。
    参数：
        db_path: 临时库绝对路径。
    返回：表名 → 行元组列表。
    异常：sqlite3.Error 原样抛出。
    副作用：只读打开一次库，不写。
    """
    uri = f"file:{db_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        return {
            table: conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
            for table in ("account", "bar", "holding", "trade", "equity_curve")
        }
    finally:
        conn.close()


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Any:
    """把 config.DB_PATH 改到临时库并灌好造数。

    功能：read_portfolio_on 的公共夹具，保证测试绝不碰真实库。
    参数：
        monkeypatch: pytest 的 monkeypatch，用例结束自动还原 config。
    返回：含 root/db 两 Path 的字典。
    异常：建库失败时原样抛出。
    副作用：建 UUID 临时目录并写临时库；teardown 只删自建目录。
    """
    root = _new_case_root()
    db_path = root / "stockgroup.db"
    _seed_db(db_path)
    monkeypatch.setattr("stockgroup.config.DB_PATH", db_path)
    try:
        yield {"root": root, "db": db_path}
    finally:
        import shutil

        shutil.rmtree(root, ignore_errors=True)


def _by_account(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """把 accounts 列表转成账户标识 → 账户行的字典，方便逐项断言。

    功能：断言只关心某账户时省去线性查找。
    参数：
        result: read_portfolio_on 的返回体。
    返回：account_id → 账户行。
    异常：无。
    副作用：无。
    """
    return {item["account_id"]: item for item in result["accounts"]}


# ============ 一、快照优先 ============


def test_快照日三账户取快照且左长明细因流水缺失降级(env: Any) -> None:
    """12-18 有快照：三账户全标 snapshot，左长因流水 NULL 不下发明细。

    功能：钉住「快照优先」「快照自足」「明细需完整流水」三条一起成立。
    参数：
        env: 公共夹具（临时库）。
    返回：无。
    异常：任一项不符即 AssertionError。
    副作用：只读临时库。
    """
    result = sources.read_portfolio_on("2026-12-18")
    assert result["ok"] is True, result
    assert result["error"] is None
    accounts = _by_account(result)
    assert set(accounts) == set(config.ACCOUNT_IDS), accounts
    assert {item["source"] for item in accounts.values()} == {"snapshot"}, accounts

    # 三数逐字取快照，不做二次推算
    assert accounts["leftlong"]["cash_cents"] == 1000000
    assert accounts["leftlong"]["market_value_cents"] == 500000
    assert accounts["leftlong"]["total_asset_cents"] == 1500000
    # 左长流水含 NULL 成本行 → 明细改取 holding 表，并写明来源
    assert "明细取自 holding 表" in accounts["leftlong"]["reason"], accounts["leftlong"]
    # 右长与右侧流水完整 → 明细按回放下发，右侧持 601398 100 股 × 950 分
    right_rows = [r for r in result["holdings"] if r["account_id"] == "right"]
    assert len(right_rows) == 1, result["holdings"]
    assert right_rows[0]["code"] == "601398"
    assert right_rows[0]["qty"] == 100
    assert right_rows[0]["last_cents"] == 950
    assert right_rows[0]["market_value_cents"] == 95000
    assert right_rows[0]["profit_cents"] == 5000
    # 左长明细来自 holding 表：2600 股 × 2410 分
    left_rows = [r for r in result["holdings"] if r["account_id"] == "leftlong"]
    assert len(left_rows) == 1, result["holdings"]
    assert left_rows[0]["code"] == "000807"
    assert left_rows[0]["market_value_cents"] == 2600 * 2410
    # 顶部合计：三账户都有数才给
    assert result["totals"] == {
        "cash_cents": 20030000 + 1000000 + 19910000,
        "market_value_cents": 0 + 500000 + 95000,
        "total_asset_cents": 20030000 + 1500000 + 20005000,
    }, result["totals"]


# ============ 二、缺快照退回回放 ============


def test_无快照日按流水回放现金与市值(env: Any) -> None:
    """12-11 无快照：右长现金 = 本金 − 买入 + 卖出净得 = 20030000 分。

    功能：钉住式④现金口径（金额列已含费用，不得二次扣费）与 replay 来源标记。
    参数：
        env: 公共夹具（临时库）。
    返回：无。
    异常：任一项不符即 AssertionError。
    副作用：只读临时库。
    """
    result = sources.read_portfolio_on("2026-12-11")
    accounts = _by_account(result)
    rightlong = accounts["rightlong"]
    assert rightlong["source"] == "replay", rightlong
    assert rightlong["cash_cents"] == PRINCIPAL - 500000 + 530000
    assert rightlong["market_value_cents"] == 0  # 已清仓，市值 0 是真实值
    assert rightlong["total_asset_cents"] == 20030000
    # 左长同日有 NULL 成本行 → 整账户不可用，三项全 None
    leftlong = accounts["leftlong"]
    assert leftlong["source"] == "unavailable", leftlong
    assert leftlong["cash_cents"] is None
    assert leftlong["market_value_cents"] is None
    assert leftlong["total_asset_cents"] is None
    assert "id=5" in leftlong["reason"], leftlong["reason"]
    # 三账户未全部出数 → 合计不给，避免两账户之和冒充总资产
    assert result["totals"] is None, result["totals"]


def test_部分卖出按持仓成本扣减且不清仓(env: Any) -> None:
    """12-10 只买入未卖出：左长持 002155 2000 股，市值取当日收盘 1690 分。

    功能：钉住市值 = 股数 × 当日收盘、成本总额取买入金额、浮盈 = 市值 − 成本。
    参数：
        env: 公共夹具（临时库）。
    返回：无。
    异常：任一项不符即 AssertionError。
    副作用：只读临时库。
    """
    result = sources.read_portfolio_on("2026-12-10")
    holdings = {r["code"]: r for r in result["holdings"]}
    assert set(holdings) == {"600036", "002155"}, sorted(holdings)
    left = holdings["002155"]
    assert left["qty"] == 2000
    assert left["cost_total_cents"] == 3400000
    assert left["last_cents"] == 1690
    assert left["market_value_cents"] == 2000 * 1690
    assert left["profit_cents"] == 2000 * 1690 - 3400000
    # 右长当日刚买入 600036 1000 股，成本取 500000 分
    right = holdings["600036"]
    assert right["qty"] == 1000
    assert right["cost_total_cents"] == 500000
    assert right["market_value_cents"] == 1000 * 505


def test_清仓后当日不再出现在持仓明细(env: Any) -> None:
    """12-11 右长已全部卖出 600036：明细里不得残留 0 股或旧成本。

    功能：钉住「卖到 0 股即出池」，防止用残留行凑市值。
    参数：
        env: 公共夹具（临时库）。
    返回：无。
    异常：任一残留即 AssertionError。
    副作用：只读临时库。
    """
    result = sources.read_portfolio_on("2026-12-11")
    rightlong_codes = [
        r["code"] for r in result["holdings"] if r["account_id"] == "rightlong"
    ]
    assert rightlong_codes == [], rightlong_codes


# ============ 三、缺价与缺金额一律不可用 ============


def test_缺当日收盘价时账户降级且不借邻日价(env: Any) -> None:
    """12-12 右侧持 601398 但当日无 bar：市值 None、来源 unavailable。

    功能：钉住「0 不是价格」与不回退邻日价，同时该票不得出现在明细里充数。
    参数：
        env: 公共夹具（临时库）。
    返回：无。
    异常：任一项不符即 AssertionError。
    副作用：只读临时库。
    """
    result = sources.read_portfolio_on("2026-12-12")
    right = _by_account(result)["right"]
    assert right["source"] == "unavailable", right
    assert right["cash_cents"] is None
    assert right["market_value_cents"] is None
    assert "601398" in right["reason"], right["reason"]
    assert "缺当日收盘价" in right["reason"], right["reason"]
    codes = [r["code"] for r in result["holdings"] if r["account_id"] == "right"]
    assert codes == [], codes


def test_流水金额列为空时整行不计并点名(env: Any) -> None:
    """12-11 左长有 cost_total_cents 为 NULL 的买入：不得按 0 计入。

    功能：钉住 NULL 作废记录的分支：记入 reason（含成交 id 与列名），账户不可用。
    参数：
        env: 公共夹具（临时库）。
    返回：无。
    异常：任一项不符即 AssertionError。
    副作用：只读临时库。
    """
    result = sources.read_portfolio_on("2026-12-11")
    leftlong = _by_account(result)["leftlong"]
    assert leftlong["source"] == "unavailable", leftlong
    assert "id=5" in leftlong["reason"], leftlong["reason"]
    assert "cost_total_cents" in leftlong["reason"], leftlong["reason"]
    assert leftlong["total_asset_cents"] is None


# ============ 四、快照与回放差额自证 ============


def test_最新快照日的明细可用holding表兜底并标明差额(env: Any) -> None:
    """12-18 是库里最新快照日：左长流水缺笔，明细改取 holding 表并写明差额。

    功能：钉住兜底口径——只有「当日 = 最新快照日」才借 holding 表，且 reason 里
          必须给出明细市值与快照市值的差额，不许悄悄用另一套数顶上。
    参数：
        env: 公共夹具（临时库）。
    返回：无。
    异常：任一项不符即 AssertionError。
    副作用：只读临时库。
    """
    result = sources.read_portfolio_on("2026-12-18")
    leftlong = _by_account(result)["leftlong"]
    assert leftlong["source"] == "snapshot", leftlong
    assert "明细取自 holding 表" in leftlong["reason"], leftlong["reason"]
    rows = [r for r in result["holdings"] if r["account_id"] == "leftlong"]
    assert len(rows) == 1, result["holdings"]
    assert rows[0]["code"] == "000807"
    assert rows[0]["qty"] == 2600
    assert rows[0]["last_cents"] == 2410
    assert rows[0]["market_value_cents"] == 2600 * 2410
    # 快照给的左长市值为 500,000 分，与明细市值 6,266,000 分不符 → 差额写进 reason
    assert "相差 5766000 分" in leftlong["reason"], leftlong["reason"]


def test_非最新快照日不借holding表且如实报快照有账无明细(env: Any) -> None:
    """12-17 有左长快照但不是最新快照日：流水缺笔时不借 holding 表，只报原因。

    功能：钉住兜底的边界——历史日期的持仓不得用今日 holding 表冒充。
    参数：
        env: 公共夹具（临时库）。
    返回：无。
    异常：任一不符即 AssertionError。
    副作用：只读临时库。
    """
    result = sources.read_portfolio_on("2026-12-17")
    leftlong = _by_account(result)["leftlong"]
    assert leftlong["source"] == "snapshot", leftlong
    assert "快照有账无明细" in leftlong["reason"], leftlong["reason"]
    assert "cost_total_cents" in leftlong["reason"], leftlong["reason"]
    rows = [r for r in result["holdings"] if r["account_id"] == "leftlong"]
    assert rows == [], rows


def test_快照与回放并存时给出可核对的差额(env: Any) -> None:
    """12-18 快照与完整重放并存：给出差额（本造数下恰好为 0），不是 None。

    功能：钉住差额口径：只计「既有快照又能完整重放」的账户，左长（流水有 NULL）不计入。
    参数：
        env: 公共夹具（临时库）。
    返回：无。
    异常：任一数值不符即 AssertionError。
    副作用：只读临时库。
    """
    result = sources.read_portfolio_on("2026-12-18")
    # 右长：20000000 − 500000 + 530000 = 20030000，快照 20030000 → 差 0
    # 右侧：19910000 + 100 × 950 = 20005000，快照 20005000 → 差 0
    # 左长：流水有 NULL → 不计入差额
    assert result["replay_mismatch_cents"] == 0, result["replay_mismatch_cents"]


def test_差额在快照与回放不一致时如实报出(env: Any) -> None:
    """把右长快照改小 12345 分：差额必须正好是 12345，且不隐瞒。

    功能：钉住差额是有符号真差额（回放 − 快照），不是「差为 0」的假自证。
    参数：
        env: 公共夹具（临时库）。
    返回：无。
    异常：任一数值不符即 AssertionError。
    副作用：改临时库的 equity_curve 一行（不碰真实库）。
    """
    conn = sqlite3.connect(env["db"])
    try:
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute(
            "UPDATE equity_curve SET cash_cents = ?, total_asset_cents = ? "
            "WHERE account_id = 'rightlong' AND trade_date = '2026-12-18'",
            (20030000 - 12345, 20030000 - 12345),
        )
        conn.commit()
    finally:
        conn.close()
    result = sources.read_portfolio_on("2026-12-18")
    assert result["replay_mismatch_cents"] == 12345, result["replay_mismatch_cents"]


# ============ 五、失败分支与只读自证 ============


def test_非法日期与库缺失一律返回失败(
    env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """日期形状非法、日期不存在、库文件缺失：全部 ok=False 且不抛。

    功能：钉住输入校验与「库不存在」错误分支的返回形状一致。
    参数：
        env: 公共夹具（临时库）。
        monkeypatch: 用于把 DB_PATH 改到不存在的路径。
    返回：无。
    异常：任一项不符即 AssertionError。
    副作用：只读；最后一个断言把 config 指到临时目录下不存在的文件。
    """
    bad_shape = sources.read_portfolio_on("2026/12/18")
    assert bad_shape["ok"] is False
    assert bad_shape["accounts"] == []
    assert bad_shape["totals"] is None
    assert "日期格式非法" in bad_shape["error"], bad_shape["error"]

    bad_day = sources.read_portfolio_on("2026-02-30")
    assert bad_day["ok"] is False
    assert "日期格式非法" in bad_day["error"], bad_day["error"]

    monkeypatch.setattr("stockgroup.config.DB_PATH", env["root"] / "missing.db")
    missing = sources.read_portfolio_on("2026-12-18")
    assert missing["ok"] is False
    assert "数据库不存在" in missing["error"], missing["error"]


def test_读取不写库且可用日期升序去重(env: Any) -> None:
    """调用前后五表行完全一致；available_dates 含快照日与成交日、升序去重。

    功能：钉住只读（`mode=ro` 且无隐式建表）与日期清单口径。
    参数：
        env: 公共夹具（临时库）。
    返回：无。
    异常：任一行不一致即 AssertionError。
    副作用：只读临时库。
    """
    before = _snapshot_db(env["db"])
    result = sources.read_portfolio_on("2026-12-18")
    after = _snapshot_db(env["db"])
    assert before == after, "read_portfolio_on 不得写库"
    assert result["available_dates"] == [
        "2026-12-10",
        "2026-12-11",
        "2026-12-12",
        "2026-12-17",
        "2026-12-18",
    ], result["available_dates"]
