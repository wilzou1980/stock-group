"""次日条件监控载荷的契约用例（D-7 / D-8，`daily-write-gaps-contracts.md` §二）。

功能：
    守住 `cli/monitors.py::monitors_payload` 的硬约束（2026-12-31 裁定 #4 起逐线分行）
    ——① 每持仓 0~4 行、固定顺序 止损价→颈线→吊灯→5%线，三线为 0 时仍出 5% 线一行；
    ② 每行恰好 9 键（含 `trigger_status`），`side` 恒为卖出、
    `five_line_cents` 取含费成本 × 0.95；
    ③ `trigger_rule` 逐字固定；前三线按甲规则（连续 3 日收盘低于线）判触发状态，
    5% 线按乙规则（当日 low_cents ≤ 5% 线）判。
    有效线与触发状态均由本文件异源字面量算期望，不 import 实现内部常量当期望。

参数：无（pytest 收集）。
返回：无。
异常：断言失败即 AssertionError。
副作用：全部用 SQLite 内存库，不落盘、不碰 `data/stockgroup.db`。

金额一律整数分；时间用 UTC TEXT 'YYYY-MM-DD HH:MM:SS'。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from stockgroup.account.models import Holding
from stockgroup.cli.monitors import monitors_payload

# ratchet 表最小结构（字段名与 data-model.md §2.4 一致，桩列结构照真实迁移 DDL）
RATCHET_SCHEMA: str = """
CREATE TABLE ratchet (
    id                INTEGER PRIMARY KEY,
    code              TEXT    NOT NULL,
    account_id        TEXT    NOT NULL,
    peak_close_cents  INTEGER NOT NULL,
    peak_date         TEXT    NOT NULL,
    chandelier_cents  INTEGER NOT NULL,
    created_at        TEXT    NOT NULL,
    updated_at        TEXT    NOT NULL
);
CREATE UNIQUE INDEX uk_ratchet_code_account_id ON ratchet (code, account_id);
"""

# 契约 §2.1 逐字固定的触发规则文案（全角冒号）——异源字面量，不从实现 import
EXPECTED_TRIGGER_RULE: str = (
    "甲：连续 3 日收盘低于线→次日开盘卖；乙：盘中触及 5% 线按该价卖（跳空按开盘价）"
)

# 契约 D-8 逐字规定的 9 键集合——异源字面量（sorted 序）
EXPECTED_KEYS: tuple[str, ...] = (
    "code",
    "five_line_cents",
    "line_cents",
    "line_type",
    "name",
    "qty",
    "side",
    "trigger_rule",
    "trigger_status",
)

# 契约 §2.1 逐线分行的固定顺序——异源字面量
EXPECTED_LINE_ORDER: tuple[str, ...] = ("止损价", "颈线", "吊灯", "5%线")


def _open_db(rows: list[tuple[str, str, int]]) -> sqlite3.Connection:
    """建内存 ratchet 库并写入给定吊灯线。

    功能：给 `chandelier_line_cents` 提供真实的 ratchet 查询环境；每行是
          `(code, account_id, chandelier_cents)`，峰值/日期/时间用固定占位值。
    参数：
        rows: 要写入的 ratchet 行。
    返回：
        已开启 foreign_keys 的连接。
    异常：
        AssertionError: foreign_keys 未生效时抛。
    副作用：仅进程内内存。
    """
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys=ON")
    enabled = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    assert enabled == 1
    conn.executescript(RATCHET_SCHEMA)
    for code, account_id, chandelier in rows:
        conn.execute(
            "INSERT INTO ratchet (code, account_id, peak_close_cents, peak_date,"
            " chandelier_cents, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                code,
                account_id,
                chandelier,
                "2026-12-04",
                chandelier,
                "2026-12-04 00:00:00",
                "2026-12-04 00:00:00",
            ),
        )
    conn.commit()
    return conn


def _holding(
    code: str,
    *,
    qty: int = 1000,
    cost_px_cents: int = 10000,
    stop_price_cents: int = 0,
    neckline_cents: int = 0,
    name: str = "测试股",
) -> Holding:
    """构造一笔在手持仓，显式写出用例关心的字段。

    功能：避免依赖 `tests/unit/_trader_helpers.holding` 的固定账户/名称，
          本文件需要自定义 neckline 与成本价。
    参数：
        code: 股票代码。
        qty: 股数。
        cost_px_cents: 含费成本价（分）。
        stop_price_cents: 止损价（分）。
        neckline_cents: 颈线价（分）。
        name: 证券简称。
    返回：
        Holding 实例（account_id 固定 rightlong）。
    异常：无。
    副作用：无。
    """
    return Holding(
        account_id="rightlong",
        code=code,
        name=name,
        qty=qty,
        cost_total_cents=cost_px_cents * qty,
        cost_px_cents=cost_px_cents,
        stop_price_cents=stop_price_cents,
        neckline_cents=neckline_cents,
        buy_date="2026-11-20",
    )


def _five_line(cost_px_cents: int) -> int:
    """异源算 5% 硬止损线：含费成本 × 0.95，按 0.01 元 ROUND_HALF_UP。

    功能：测试自己按契约算式算期望值，不调 `Holding.hard_stop_line_cents`。
    参数：
        cost_px_cents: 含费成本价（分）。
    返回：
        5% 线（分）。
    异常：无。
    副作用：无。
    """
    return int(
        (Decimal(cost_px_cents) * Decimal("0.95")).quantize(
            Decimal(1), rounding=ROUND_HALF_UP
        )
    )


def _bars_of_closes(closes: list[int]) -> Callable[[str], list[dict[str, Any]]]:
    """造一个 `bars_of` 替身：任意代码都返回这组收盘价。

    功能：新契约要求 `monitors_payload` 传 `bars_of`（拿不到 bars 不得当未触发），
          测试用这组收盘价供甲规则数连续跌破天数。
    参数：
        closes: 由旧到新排列的收盘价（整数分）。
    返回：
        收代码返回日 K 列表的函数。
    异常：无。
    副作用：无。
    """
    # 日 K 替身只保留判据用到的 close_cents 列，其余列不参与本判据
    bars = [{"close_cents": int(close)} for close in closes]
    return lambda _code: list(bars)


def _low_of(low_cents: int | None) -> Callable[[str], int | None]:
    """造一个 `low_of` 替身：任意代码都返回这当日最低价（分）。

    功能：供乙规则（5% 线）判定 `low_cents <= 五档线`。
    参数：
        low_cents: 当日最低价（分），None 模拟取不到。
    返回：
        收代码返回最低价的函数。
    异常：无。
    副作用：无。
    """
    return lambda _code: low_cents


def _call(
    holdings: list[Holding],
    conn: sqlite3.Connection,
    *,
    closes: list[int] | None = None,
    low_cents: int | None = 99999,
) -> list[dict[str, Any]]:
    """带默认替身调一次 `monitors_payload`，省掉每个用例都写两个 lambda。

    功能：默认收盘价 99999（远高于任何测试线，三线均未触发）、当日最低 99999
          （5% 线未触发）——用例只覆盖自己关心的一条规则。
    参数：
        holdings: 在手持仓列表。
        conn: 内存 ratchet 库连接。
        closes: 由旧到新的收盘价；None 时用默认高位。
        low_cents: 当日最低价（分）。
    返回：
        `monitors_payload` 的返回（逐线分行载荷）。
    异常：无。
    副作用：仅内存库读。
    """
    return monitors_payload(
        holdings,
        conn,
        bars_of=_bars_of_closes(closes if closes is not None else [99999] * 3),
        low_of=_low_of(low_cents),
    )


def test_monitors_payload_eight_keys_exact() -> None:
    """D-8：每行恰好 9 键，集合与契约逐字一致。

    功能：多一个字段（如把 `plan` 混进来）或漏一个字段即红。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：仅内存库。
    """
    conn = _open_db([])
    holding = _holding("600036", stop_price_cents=9800)
    rows = _call([holding], conn)
    # 止损价 + 5%线 两行（颈线 0、吊灯不 live 不出行）
    assert len(rows) == 2
    for row in rows:
        assert tuple(sorted(row.keys())) == EXPECTED_KEYS


def test_monitors_payload_trigger_rule_fixed_text() -> None:
    """D-8：触发规则文案逐字固定（全角冒号、箭头、分号都不能改写）。

    功能：与契约原文逐字比对，防实现里少一个标点或换成半角。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：仅内存库。
    """
    conn = _open_db([])
    holding = _holding("600036", stop_price_cents=9800)
    rows = _call([holding], conn)
    assert rows[0]["trigger_rule"] == EXPECTED_TRIGGER_RULE
    assert all(row["trigger_rule"] == EXPECTED_TRIGGER_RULE for row in rows)


def test_monitors_payload_row_fields_from_external_expectation() -> None:
    """D-7/D-8：9 键取值全部由异源期望核对（逐线 4 行，三线触发状态混测）。

    功能：
        止损 9800 / 颈线 10000 / 吊灯 10500（> 含费成本 10200，live），
        5% 线 = 10200×0.95 = 9690。收盘价由旧到新 [10200, 10200, 9900]：
        吊灯 10500 连破 3 日→已触发；颈线 10000 只破 1 日→未触发；
        止损 9800 未破→未触发；当日最低 9700 > 9690 → 5%线未触发。
        期望值全部在测试里独立算出。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：仅内存库。
    """
    conn = _open_db([("600036", "rightlong", 10500)])
    holding = _holding(
        "600036",
        qty=1500,
        cost_px_cents=10200,
        stop_price_cents=9800,
        neckline_cents=10000,
    )
    rows = _call([holding], conn, closes=[10200, 10200, 9900], low_cents=9700)

    def want(line_cents: int, line_type: str, trigger_status: str) -> dict[str, Any]:
        """异源拼一行期望载荷。

        功能：按契约 9 键逐项给定，避免用实现返回值拼期望。
        参数：
            line_cents: 本行线价（分）。
            line_type: 线型。
            trigger_status: 触发状态。
        返回：
            期望的载荷字典。
        异常：无。
        副作用：无。
        """
        return {
            "code": "600036",
            "name": "测试股",
            "side": "卖出",
            "line_cents": line_cents,
            "line_type": line_type,
            "five_line_cents": 9690,
            "qty": 1500,
            "trigger_rule": EXPECTED_TRIGGER_RULE,
            "trigger_status": trigger_status,
        }

    assert rows == [
        want(9800, "止损价", "未触发"),
        want(10000, "颈线", "未触发"),
        want(10500, "吊灯", "已触发"),
        want(9690, "5%线", "未触发"),
    ]
    assert tuple(row["line_type"] for row in rows) == EXPECTED_LINE_ORDER


def test_monitors_payload_skips_holding_with_no_line() -> None:
    """三线全 0 的持仓仍出 5% 线一行（不造占位行，但 5% 线行恒出）。

    功能：止损/颈线/吊灯为 0 时只跳过这三线，5% 线（含费成本×0.95）始终有值，
          `line_cents == five_line_cents`；最低价 ≤ 5% 线时该行为已触发。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：仅内存库。
    """
    conn = _open_db([])
    holding = _holding("600036", cost_px_cents=10000)
    rows = _call([holding], conn, low_cents=9499)
    five = _five_line(10000)
    assert [row["line_type"] for row in rows] == ["5%线"]
    assert rows[0]["line_cents"] == five == rows[0]["five_line_cents"]
    assert rows[0]["trigger_status"] == "已触发"


def test_monitors_payload_no_holdings_returns_empty() -> None:
    """无持仓时返回空列表。

    功能：空账户如实为空，不写占位行。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：无。
    """
    assert _call([], _open_db([])) == []


def test_monitors_payload_order_follows_input() -> None:
    """产出顺序与入参持仓顺序一致（每持仓多行也不重排）。

    功能：`load_holdings` 按代码升序，装配层按此顺序展示，本函数不得重排。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：仅内存库。
    """
    conn = _open_db([])
    holdings = [
        _holding("601398", stop_price_cents=877),
        _holding("600941", stop_price_cents=10220),
    ]
    rows = _call(holdings, conn)
    # 两持仓各出止损价 + 5%线 两行，代码序与入参一致
    assert [row["code"] for row in rows] == ["601398", "601398", "600941", "600941"]
    assert [row["line_type"] for row in rows] == [
        "止损价",
        "5%线",
        "止损价",
        "5%线",
    ]


def test_monitors_payload_chandelier_not_live_excluded() -> None:
    """吊灯线 ≤ 含费成本时该线行不出（反向对照：live 时出行）。

    功能：
        正反两组只在 ratchet 吊灯线上不同——9200（≤ 成本 10000）时不出吊灯行，
        只剩止损价 9800 与 5%线 两行；10800（> 成本）时多出吊灯行 10800。
        若实现漏了 live 门槛，第一组会错出吊灯行而红。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：仅内存库。
    """
    holding = _holding("600036", cost_px_cents=10000, stop_price_cents=9800)
    conn_not_live = _open_db([("600036", "rightlong", 9200)])
    rows_not_live = _call([holding], conn_not_live)
    assert [row["line_type"] for row in rows_not_live] == ["止损价", "5%线"]
    assert all(row["line_cents"] != 9200 for row in rows_not_live)
    conn_live = _open_db([("600036", "rightlong", 10800)])
    rows_live = _call([holding], conn_live)
    assert [row["line_type"] for row in rows_live] == ["止损价", "吊灯", "5%线"]
    assert rows_live[1]["line_cents"] == 10800


def test_monitors_payload_line_type_priority() -> None:
    """止损价与颈线同值时两行各出（逐线分行，不取 max、不去重）。

    功能：
        止损 9800、颈线 10000：三线各出一行，线序 止损价→颈线→5%线。
        把止损改成与颈线同值 10000：两行都在、线价都 10000，        线型各自为「止损价」「颈线」。
        若实现退回「取有效线一行」或合并同值线，第二组会红。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：仅内存库。
    """
    conn = _open_db([])
    rows = _call(
        [
            _holding(
                "600036",
                cost_px_cents=9000,
                stop_price_cents=9800,
                neckline_cents=10000,
            )
        ],
        conn,
    )
    assert [row["line_type"] for row in rows] == ["止损价", "颈线", "5%线"]
    assert [row["line_cents"] for row in rows[:2]] == [9800, 10000]
    rows_tie = _call(
        [
            _holding(
                "600036",
                cost_px_cents=9000,
                stop_price_cents=10000,
                neckline_cents=10000,
            )
        ],
        conn,
    )
    assert [row["line_type"] for row in rows_tie] == ["止损价", "颈线", "5%线"]
    assert rows_tie[0]["line_cents"] == 10000
    assert rows_tie[1]["line_cents"] == 10000
