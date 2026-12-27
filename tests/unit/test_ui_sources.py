"""六个界面只读读取器的承重用例（W276 / W115 第三件）。

功能：
    用隔离的临时 SQLite 库与临时产物目录，逐支钉住
    `stockgroup/ui/sources.py` 的 read_holdings_detail / read_trades /
    read_screen / read_trader_plans / read_gates / read_equity_series：
    ①字段逐值比对（缺字段留 None、绝不拿 0 当价格）；
    ②取价日取 daily 全局最新、成交取当日+前 5 个交易日且不晚于 as_of；
    ③文件缺失/损坏/非对象一律 ok=False、异常不外抛；
    ④调用前后库行深拷贝快照一致，证明只读不写盘。
参数：无（常量见下方）。
返回：无（pytest 收集）。
异常：断言失败抛 AssertionError。
副作用：在 data/tmp/ 下建 `_w276_` 前缀临时目录，用例结束只删自建目录；
        不碰真实 data/stockgroup.db 与 data/outputs/。
"""

from __future__ import annotations

import copy
import json
import shutil
import sqlite3
import uuid
from pathlib import Path
from typing import Any

import pytest

from stockgroup import config
from stockgroup.ui import sources

# 临时夹具根：用项目 TMP_DIR，不请 pytest 的 tmp_path（本机沙箱下会 WinError 5）
CASE_ROOT: Path = Path(config.TMP_DIR)

# 统一判定日与紧凑文件名日期段
AS_OF: str = "2026-12-11"
COMPACT: str = "20261211"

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

# 造数时间戳：UTC TEXT，与生产口径一致
TS: str = "2026-12-11 12:00:00"

# 三账户行：库内 trader 名故意与 config 映射不同，用来区分「JOIN 取 trader」与「映射取账户名」
ACCOUNT_ROWS: tuple[tuple[str, ...], ...] = (
    ("rightlong", "右长库内名", "20000000", "19987655", TS, TS),
    ("leftlong", "左长库内名", "20000000", "194198760", TS, TS),
    ("right", "右侧交易员", "20000000", "20000000", TS, TS),
)

# 行情行：12-11 是 daily 最新日；12-10 是次新日（证 MAX 不是 MIN）；
# 12-12 只有 index 行（证 kind='daily' 过滤不可去）；000001 当日无 daily（证缺价留 None）
BAR_ROWS: tuple[tuple[Any, ...], ...] = (
    ("600036", "daily", "2026-12-11", 520, 535, 518, 530, 1000, TS, TS),
    ("600036", "daily", "2026-12-10", 505, 522, 500, 520, 900, TS, TS),
    ("002155", "daily", "2026-12-11", 1680, 1720, 1670, 1700, 800, TS, TS),
    ("601398", "daily", "2026-12-11", 890, 910, 885, 900, 700, TS, TS),
    ("000001", "index", "2026-12-12", 9999, 9999, 9999, 9999, 10, TS, TS),
)

# 持仓行：order by account_id, code → 002155 / 000001 / 600036 / 601398
HOLDING_ROWS: tuple[tuple[Any, ...], ...] = (
    (
        "leftlong",
        "002155",
        "湖南黄金",
        3500,
        5801240,
        1657,
        1610,
        1593,
        "2026-11-20",
        TS,
        TS,
    ),
    (
        "rightlong",
        "000001",
        "平安银行",
        200,
        200000,
        1000,
        900,
        950,
        "2026-12-02",
        TS,
        TS,
    ),
    (
        "rightlong",
        "600036",
        "招商银行",
        1000,
        500000,
        500,
        480,
        470,
        "2026-11-01",
        TS,
        TS,
    ),
    (
        "rightlong",
        "601398",
        "工商银行",
        7700,
        6492200,
        843,
        800,
        820,
        "2026-12-01",
        TS,
        TS,
    ),
)

# 成交行：字段顺序即读取器 SELECT 顺序；12-03（超 6 日）与 12-12（未来）都应被排除
TRADE_ROWS: tuple[tuple[Any, ...], ...] = (
    (
        1,
        "rightlong",
        "600036",
        "招商银行",
        "卖出",
        1500,
        4224,
        None,
        6330931,
        1901,
        3168,
        "2026-12-11",
        "止盈",
        "估值分位止盈",
        "逻辑失效",
        TS,
        TS,
    ),
    (
        2,
        "leftlong",
        "002155",
        "湖南黄金",
        "买入",
        3500,
        1657,
        5801240,
        None,
        869,
        0,
        "2026-12-10",
        "买入",
        "首次建仓",
        None,
        TS,
        TS,
    ),
    (
        3,
        "rightlong",
        "601398",
        "工商银行",
        "买入",
        7700,
        843,
        6492200,
        None,
        1950,
        0,
        "2026-12-09",
        "买入",
        "计划内建仓",
        None,
        TS,
        TS,
    ),
    (
        4,
        "rightlong",
        "600036",
        "招商银行",
        "买入",
        1500,
        4100,
        6150000,
        None,
        1845,
        0,
        "2026-12-08",
        "买入",
        "加仓",
        None,
        TS,
        TS,
    ),
    (
        5,
        "leftlong",
        "002155",
        "湖南黄金",
        "卖出",
        500,
        1700,
        None,
        848500,
        255,
        850,
        "2026-12-07",
        "止损",
        "触发止损线",
        "主动止损",
        TS,
        TS,
    ),
    (
        6,
        "right",
        "000001",
        "平安银行",
        "买入",
        200,
        1000,
        200000,
        None,
        60,
        0,
        "2026-12-04",
        "买入",
        "试仓",
        None,
        TS,
        TS,
    ),
    (
        7,
        "right",
        "000001",
        "平安银行",
        "卖出",
        200,
        990,
        None,
        197000,
        60,
        99,
        "2026-12-03",
        "止损",
        "跌破止损",
        "主动止损",
        TS,
        TS,
    ),
    (
        8,
        "rightlong",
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
        "未来单",
        None,
        TS,
        TS,
    ),
)


def _new_case_root() -> Path:
    """在 TMP_DIR 下建一个 UUID 临时根目录。

    功能：给每用例一个不重名的工作目录，避免多进程并发时互相删库。
    参数：无。
    返回：已 mkdir 的绝对路径。
    异常：mkdir 失败时原样抛出（不静默跳过隔离）。
    副作用：建一层目录，用例结束由 fixture 只删该目录。
    """
    root = CASE_ROOT / f"_w276_{uuid.uuid4().hex[:12]}"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _seed_db(db_path: Path) -> None:
    """按迁移列结构建最小库并灌入承重造数。

    功能：建 account/bar/holding/trade 四表并插入错法可区分的样本行。
    参数：
        db_path: 临时库绝对路径（必须与 config.DB_PATH 指向同一处）。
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
            "INSERT INTO holding (account_id, code, name, qty, cost_total_cents, "
            "cost_px_cents, stop_price_cents, neckline_cents, buy_date, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            HOLDING_ROWS,
        )
        conn.executemany(
            "INSERT INTO trade (id, account_id, code, name, side, qty, "
            "price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, "
            "tax_cents, trade_date, op_type, reason, close_reason, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
            "?, ?, ?, ?, ?, ?)",
            TRADE_ROWS,
        )
        conn.commit()
    finally:
        conn.close()


def _snapshot_db(db_path: Path) -> dict[str, list[tuple[Any, ...]]]:
    """只读深拷贝四张表的全部行，作为「读取器不写库」的前后对比基准。

    功能：逐表 SELECT * ORDER BY rowid，结果再 deepcopy 一份，避免浅拷贝共享嵌套对象。
    参数：
        db_path: 临时库绝对路径。
    返回：表名 → 行元组列表的字典。
    异常：sqlite3.Error 原样抛出。
    副作用：只读打开一次库，不写。
    """
    uri = f"file:{db_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        raw = {
            table: conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
            for table in ("account", "bar", "holding", "trade")
        }
    finally:
        conn.close()
    return copy.deepcopy(raw)


def _write_output(outputs: Path, compact: str, stem: str, payload: Any) -> Path:
    """把一个 Python 对象写成产物 JSON（LF、UTF-8）。

    功能：给产物读取器造输入文件，显式 newline="\n" 避免 Windows 写 CRLF。
    参数：
        outputs: 临时 outputs 根目录。
        compact: 8 位紧凑日期，作为子目录名。
        stem: 文件名主干（screen/gates/trader_<id>）。
        payload: 要序列化的对象，可为非 dict 以测错误分支。
    返回：写好的文件绝对路径。
    异常：OSError/TypeError 原样抛出。
    副作用：在临时目录内建子目录并写一个 JSON 文件。
    """
    day_dir = outputs / compact
    day_dir.mkdir(parents=True, exist_ok=True)
    path = day_dir / f"{stem}_{compact}.json"
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False)
    return path


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Any:
    """把 config 的库与产物路径改到临时目录并灌好造数。

    功能：六个读取器的公共夹具，保证测试绝不写真实 data/。
    参数：
        monkeypatch: pytest 的 monkeypatch，用例结束自动还原 config。
    返回：含 root/db/outputs 三个 Path 的字典。
    异常：建库失败时原样抛出。
    副作用：建 UUID 临时目录并写临时库；teardown 只删自建目录。
    """
    root = _new_case_root()
    db_path = root / "stockgroup.db"
    outputs = root / "outputs"
    outputs.mkdir(parents=True, exist_ok=True)
    _seed_db(db_path)
    monkeypatch.setattr("stockgroup.config.DB_PATH", db_path)
    monkeypatch.setattr("stockgroup.config.OUTPUTS_DIR", outputs)
    try:
        yield {"root": root, "db": db_path, "outputs": outputs}
    finally:
        shutil.rmtree(root, ignore_errors=True)


# ============ 一、read_holdings_detail：取价口径、整数分、缺价留 None ============


def test_read_holdings_detail_按daily最新日算市值与浮盈亏(env: Any) -> None:
    """持仓明细必须对 daily 最新日逐票算整数分市值与浮盈，缺价留 None。

    功能：钉住跨表 JOIN、MAX(daily trade_date)、kind 过滤与「0 不是价格」口径。
    参数：
        env: 公共夹具（临时库/产物目录）。
    返回：无。
    异常：任一项不符即 AssertionError。
    副作用：只读临时库。
    """
    result = sources.read_holdings_detail()
    assert result["ok"] is True, result
    assert result["error"] is None
    assert result["price_date"] == "2026-12-11", result["price_date"]

    by_code = {item["code"]: item for item in result["rows"]}
    assert len(by_code) == 4, by_code

    # 002155：3500 股 × 1700 分 = 5,950,000；成本 5,801,240 → 浮盈 148,760（分）
    left = by_code["002155"]
    assert left["trader"] == "左长库内名", left  # trader 来自 JOIN，不取 config 映射
    assert left["account_name"] == config.ACCOUNT_TRADER_NAMES["leftlong"]
    assert left["qty"] == 3500 and left["cost_total_cents"] == 5801240
    assert left["last_cents"] == 1700
    assert left["market_value_cents"] == 5950000
    assert left["profit_cents"] == 148760

    # 000001：当日无 daily 行（index 行须被过滤）→ 三价字段留 None，不补 0
    no_bar = by_code["000001"]
    assert no_bar["last_cents"] is None, no_bar
    assert no_bar["market_value_cents"] is None
    assert no_bar["profit_cents"] is None

    # 600036：次新日 12-10 收 520、最新日 12-11 收 530，须取 530（MAX 不是 MIN）
    cmb = by_code["600036"]
    assert cmb["last_cents"] == 530
    assert cmb["market_value_cents"] == 1000 * 530
    assert cmb["profit_cents"] == 1000 * 530 - 500000

    # 601398：7,700 股 × 900 = 6,930,000；成本 6,492,200 → 浮盈 437,800
    icbc = by_code["601398"]
    assert icbc["market_value_cents"] == 6930000
    assert icbc["profit_cents"] == 437800
    assert set(by_code["002155"]) == {
        "code",
        "account_id",
        "account_name",
        "trader",
        "name",
        "qty",
        "cost_total_cents",
        "cost_px_cents",
        "stop_price_cents",
        "neckline_cents",
        "buy_date",
        "last_cents",
        "market_value_cents",
        "profit_cents",
    }


def test_read_holdings_detail_库不存在时返回空态(
    env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """库文件不存在时返回 ok=False 空态且不抛异常。

    功能：钉住「数据缺失是正常态」的入口守卫。
    参数：
        env: 公共夹具；monkeypatch: 改库路径指向不存在文件。
    返回：无。
    异常：不符即 AssertionError。
    副作用：无（只改本进程内 config）。
    """
    absent = env["root"] / "absent.db"
    monkeypatch.setattr("stockgroup.config.DB_PATH", absent)
    result = sources.read_holdings_detail()
    assert result["ok"] is False
    assert result["rows"] == [] and result["price_date"] is None
    assert "数据库不存在" in result["error"]


# ============ 二、read_trades：当日 + 前 5 个交易日、不晚于 as_of ============


def test_read_trades_取最近六个交易日且排除未来与超窗(env: Any) -> None:
    """成交读取器只取 <= as_of 的最近 6 个不同交易日，字段逐值不串列。

    功能：钉住 DISTINCT/LIMIT 6/trade_date<=as_of 与 15 字段的 zip 对应。
    参数：
        env: 公共夹具。
    返回：无。
    异常：不符即 AssertionError。
    副作用：只读临时库。
    """
    result = sources.read_trades(AS_OF)
    assert result["ok"] is True and result["error"] is None
    assert result["dates"] == [
        "2026-12-11",
        "2026-12-10",
        "2026-12-09",
        "2026-12-08",
        "2026-12-07",
        "2026-12-04",
    ], result["dates"]
    assert "2026-12-03" not in result["dates"]  # 第 7 个交易日被 LIMIT 6 排除
    assert "2026-12-12" not in result["dates"]  # 未来日被 <= as_of 排除
    assert len(result["rows"]) == 6, result["rows"]

    first = result["rows"][0]
    assert first == {
        "id": 1,
        "account_id": "rightlong",
        "code": "600036",
        "name": "招商银行",
        "side": "卖出",
        "qty": 1500,
        "price_raw_cents": 4224,
        "cost_total_cents": None,
        "net_proceeds_cents": 6330931,
        "fee_cents": 1901,
        "tax_cents": 3168,
        "trade_date": "2026-12-11",
        "op_type": "止盈",
        "reason": "估值分位止盈",
        "close_reason": "逻辑失效",
    }, first


def test_read_trades_无成交时返回空日期表(env: Any) -> None:
    """as_of 早于全部成交日时 dates 与 rows 都为空。

    功能：钉住空态形状，证 dates 不是拿 rows 反推的。
    参数：
        env: 公共夹具。
    返回：无。
    异常：不符即 AssertionError。
    副作用：只读临时库。
    """
    result = sources.read_trades("2026-12-01")
    assert result["ok"] is True
    assert result["dates"] == [] and result["rows"] == []


# ============ 三、read_screen：白名单字段、缺字段留 None ============


def test_read_screen_逐项取主池与m1_mode且丢弃多余键(env: Any) -> None:
    """选股产物只回传白名单字段，额外键不得透传。

    功能：钉住 main/m1_mode 的键白名单与 pool/as_of 的取值来源。
    参数：
        env: 公共夹具。
    返回：无。
    异常：不符即 AssertionError。
    副作用：在临时目录写一个 screen JSON。
    """
    _write_output(
        env["outputs"],
        COMPACT,
        "screen",
        {
            "as_of": AS_OF,
            "main": {"A": 35, "B": 87, "C": 22, "D": 4278, "sum": 4422, "junk": 999},
            "m1_mode": {
                "full": 3965,
                "lite": 35,
                "none": 422,
                "none_no_source": 420,
                "none_suspended": 2,
                "extra": 1,
            },
            "pool": 4422,
            "detail_csv": "screen_detail.csv",
            "funnel": [
                {
                    "stage": "全池 → 可交易池",
                    "in": 4606,
                    "out": 4422,
                    "dropped": 184,
                    "reasons": {"tradable ≠ 1": 184},
                    "junk": 999,
                },
                {
                    "stage": "F 四项全过",
                    "in": 4422,
                    "out": 4380,
                    "dropped": 42,
                    "reasons": {"F1 未过": 30},
                },
                "not-a-dict",
            ],
        },
    )
    result = sources.read_screen(AS_OF)
    assert result["ok"] is True and result["error"] is None
    assert result["as_of"] == AS_OF
    assert result["main"] == {"A": 35, "B": 87, "C": 22, "D": 4278, "sum": 4422}
    assert result["m1_mode"] == {
        "full": 3965,
        "lite": 35,
        "none": 422,
        "none_no_source": 420,
        "none_suspended": 2,
    }
    assert result["pool"] == 4422
    assert len(result["funnel"]) == 2
    assert set(result["funnel"][0]) == {"stage", "in", "out", "dropped", "reasons"}
    assert result["funnel"][0]["dropped"] == 184
    assert result["funnel"][1]["reasons"] == {"F1 未过": 30}


def test_read_screen_缺字段留None且文件缺失报错(env: Any) -> None:
    """产物字段残缺时留 None；文件不存在时 ok=False 空态。

    功能：钉住「不猜数」与「文件缺失正常态」两条口径。
    参数：
        env: 公共夹具。
    返回：无。
    异常：不符即 AssertionError。
    副作用：在临时目录写两个不同日期的 screen JSON。
    """
    _write_output(
        env["outputs"],
        "20261210",
        "screen",
        {
            "main": {"A": 7},
            "m1_mode": {"full": 9},
        },
    )
    partial = sources.read_screen("2026-12-10")
    assert partial["ok"] is True
    assert partial["main"] == {"A": 7, "B": None, "C": None, "D": None, "sum": None}
    assert partial["m1_mode"] == {
        "full": 9,
        "lite": None,
        "none": None,
        "none_no_source": None,
        "none_suspended": None,
    }
    assert partial["pool"] is None
    assert partial["funnel"] is None

    missing = sources.read_screen("2026-12-09")
    assert missing["ok"] is False and missing["as_of"] == "2026-12-09"
    assert (
        missing["main"] == {} and missing["m1_mode"] == {} and missing["pool"] is None
    )
    assert missing["funnel"] is None
    assert "文件不存在" in missing["error"]


# ============ 四、read_trader_plans：三份文件、卖买分流、部分缺失 ============


def test_read_trader_plans_卖买分流且摘要只取契约键(env: Any) -> None:
    """三份计划文件按账户 id 读取；卖单/买单字段白名单、摘要 10 键逐值比对。

    功能：钉住 sell_orders/buy_orders 的分类与字段裁剪、summary 键白名单。
    参数：
        env: 公共夹具。
    返回：无。
    异常：不符即 AssertionError。
    副作用：在临时目录写两份 trader JSON（right 故意缺失）。
    """
    _write_output(
        env["outputs"],
        COMPACT,
        "trader_rightlong",
        {
            "trader": "右侧长期持有交易员",
            "as_of": AS_OF,
            "total_asset_cents": 20000000,
            "principal_cents": 20000000,
            "profit_cum_cents": 0,
            "profit_cum_pct": 0.0,
            "profit_day_cents": 12345,
            "profit_day_pct": 0.0617,
            "cash_cents": 19987655,
            "market_value_cents": 12345,
            "candidate_count": 1,
            "summary_junk": "不应透传",
            "orders": [
                {
                    "side": "卖出",
                    "code": "600036",
                    "name": "招商银行",
                    "op_type": "止盈",
                    "close_reason": "逻辑失效",
                    "qty": 1500,
                    "price_cents": 4224,
                    "exec_date": "2026-12-12",
                    "deferred": False,
                    "reason": "估值分位止盈",
                    "ignored": "X",
                },
                {
                    "side": "买入",
                    "code": "002155",
                    "name": "湖南黄金",
                    "plan": "分批建仓",
                    "qty": 500,
                    "price_cents": 1657,
                    "exec_date": "2026-12-12",
                    "deferred": True,
                    "reason": "等待回踩",
                },
                {"side": "持有", "code": "601398", "name": "工商银行", "qty": 7700},
            ],
        },
    )
    _write_output(env["outputs"], COMPACT, "trader_leftlong", {"orders": []})

    result = sources.read_trader_plans(AS_OF)
    assert result["ok"] is True and result["error"] is None
    assert [item["trader_id"] for item in result["traders"]] == list(config.ACCOUNT_IDS)

    right = result["traders"][0]
    assert right["ok"] is True
    assert right["summary"] == {
        "as_of": AS_OF,
        "total_asset_cents": 20000000,
        "principal_cents": 20000000,
        "profit_cum_cents": 0,
        "profit_cum_pct": 0.0,
        "profit_day_cents": 12345,
        "profit_day_pct": 0.0617,
        "cash_cents": 19987655,
        "market_value_cents": 12345,
        "candidate_count": 1,
    }
    assert "summary_junk" not in right["summary"]
    assert right["sell_orders"] == [
        {
            "code": "600036",
            "name": "招商银行",
            "op_type": "止盈",
            "close_reason": "逻辑失效",
            "qty": 1500,
            "price_cents": 4224,
            "exec_date": "2026-12-12",
            "deferred": False,
            "reason": "估值分位止盈",
        }
    ]
    assert right["buy_orders"] == [
        {
            "code": "002155",
            "name": "湖南黄金",
            "plan": "分批建仓",
            "qty": 500,
            "price_cents": 1657,
            "exec_date": "2026-12-12",
            "deferred": True,
            "reason": "等待回踩",
        }
    ]
    assert right["error"] is None

    left = result["traders"][1]
    assert left["ok"] is True and left["trader"] is None and left["as_of"] is None
    assert set(left["summary"].values()) == {None}
    assert left["sell_orders"] == [] and left["buy_orders"] == []

    third = result["traders"][2]
    assert third["ok"] is False and third["trader_id"] == "right"
    assert "文件不存在" in third["error"]


def test_read_trader_plans_三份全缺时整体失败(env: Any) -> None:
    """三份计划文件全缺时 ok=False 且写明原因。

    功能：钉住「一条都没读到」才把整体置 False。
    参数：
        env: 公共夹具（不写任何 trader JSON）。
    返回：无。
    异常：不符即 AssertionError。
    副作用：无。
    """
    result = sources.read_trader_plans(AS_OF)
    assert result["ok"] is False
    assert result["error"] == "三位交易员计划均未落盘"
    assert len(result["traders"]) == 3
    assert all(item["ok"] is False for item in result["traders"])


# ============ 五、read_gates：门禁明细原文透传（含三态） ============


def test_read_gates_原文透传八项明细且保留DEFERRED(env: Any) -> None:
    """门禁明细的 items 原样透传，PASS/FAIL/DEFERRED 三态不被改写。

    功能：钉住 status 三值、blocks_downstream 与 message 原文不被翻译或过滤。
    参数：
        env: 公共夹具。
    返回：无。
    异常：不符即 AssertionError。
    副作用：在临时目录写一个 gates JSON。
    """
    items = [
        {
            "key": "team_equations",
            "label": "团队四式",
            "status": "PASS",
            "message": "四式对齐",
            "blocks_downstream": False,
            "stage": "全轮校验",
        },
        {
            "key": "stop_count",
            "label": "止损计数",
            "status": "DEFERRED",
            "message": "本次未要求复核",
            "blocks_downstream": False,
            "stage": "全轮校验",
        },
    ]
    _write_output(
        env["outputs"],
        COMPACT,
        "gates",
        {
            "as_of": AS_OF,
            "generated_at": "2026-12-11 20:30:00",
            "items": items,
        },
    )
    result = sources.read_gates(AS_OF)
    assert result["ok"] is True and result["error"] is None
    assert result["as_of"] == AS_OF
    assert result["generated_at"] == "2026-12-11 20:30:00"
    assert result["items"] == items
    assert result["items"][1]["status"] == "DEFERRED"


def test_read_gates_缺失与损坏均返回空态(env: Any) -> None:
    """门禁文件不存在/损坏时 ok=False、items 为空且错误文本带来源。

    功能：钉住 _read_output_json 的三种失败形态在 gates 上的落地。
    参数：
        env: 公共夹具。
    返回：无。
    异常：不符即 AssertionError。
    副作用：在临时目录写一个损坏的 gates JSON。
    """
    missing = sources.read_gates(AS_OF)
    assert missing["ok"] is False and missing["items"] == []
    assert missing["generated_at"] is None
    assert "当日门禁明细未落盘：文件不存在" in missing["error"]

    _write_output(env["outputs"], COMPACT, "gates", [1, 2, 3])
    broken = sources.read_gates(AS_OF)
    assert broken["ok"] is False and broken["items"] == []
    assert "不是 JSON 对象" in broken["error"]


# ============ 六、read_equity_series：固定未落库空态 ============


def test_read_equity_series_固定未落库空态(env: Any) -> None:
    """净值序列表空时返回 ok=False 空 points，不拿快照编曲线。

    功能：钉住 equity_curve 空表时 UI 调用点返回值（隔离临时库，不读真实库）。
    参数：env，公共夹具（已把 config.DB_PATH 改到临时库）。
    返回：无。
    异常：不符即 AssertionError。
    副作用：无（只读临时库）。
    """
    assert sources.read_equity_series() == {
        "ok": False,
        "points": [],
        "error": "净值序列尚未落库",
    }


# ============ 七、只读不写库：深拷贝快照前后一致 ============


def test_六个读取器调用前后库表深拷贝快照一致(env: Any) -> None:
    """连读六个读取器前后，四张表逐行深拷贝快照与库文件字节都不变。

    功能：证明 mode=ro 只读路径未落任何写，包含产物文件写入也不碰库。
    参数：
        env: 公共夹具。
    返回：无。
    异常：快照不等即 AssertionError。
    副作用：只在临时目录写产物 JSON，不写库。
    """
    _write_output(env["outputs"], COMPACT, "screen", {"pool": 4422})
    _write_output(env["outputs"], COMPACT, "gates", {"items": []})
    before = _snapshot_db(env["db"])
    before_bytes = env["db"].read_bytes()

    sources.read_holdings_detail()
    sources.read_trades(AS_OF)
    sources.read_screen(AS_OF)
    sources.read_trader_plans(AS_OF)
    sources.read_gates(AS_OF)
    sources.read_equity_series()

    assert _snapshot_db(env["db"]) == before
    assert env["db"].read_bytes() == before_bytes
