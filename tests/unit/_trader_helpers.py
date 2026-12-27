"""交易员契约用例的公共夹具：探针插件、假数据端口、内存库与对象构造。

功能：给 `test_trader_ban_period.py` 与 `test_trader_contracts.py` 共用同一套构造，
      避免两份不一致的假实现让同一契约点被两套语义测出不同结论。
参数：无。
返回：无（被 import）。
异常：视图无。
副作用：无。所有连接都是 `:memory:`，不落盘、不碰 data/stockgroup.db。
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from stockgroup.account.models import Holding
from stockgroup.traders.base import TraderBase
from stockgroup.traders.leftlong import LeftLongTrader
from stockgroup.traders.right import RightTrader
from stockgroup.traders.rightlong import RightLongTrader

# 三个插件的账户标识（契约 :163 的 account_id 取值）
PLUGIN_CLASSES: tuple[type[TraderBase], ...] = (
    RightLongTrader,
    LeftLongTrader,
    RightTrader,
)

# 禁买期用例统一用 2026-12 真实交易日历（12-05/06 周末休市）
TRADING_DAYS_2026_12: tuple[str, ...] = (
    "2026-11-30",
    "2026-12-01",
    "2026-12-02",
    "2026-12-03",
    "2026-12-04",
    "2026-12-07",
    "2026-12-08",
    "2026-12-09",
)

# 最小建库脚本：只建 check_ban_period 用到的 trade 表与充当交易日历的 bar 表
BAN_SCHEMA_SQL: str = """
CREATE TABLE trade (
    account_id  TEXT NOT NULL,
    code        TEXT NOT NULL,
    op_type     TEXT NOT NULL,
    trade_date  TEXT NOT NULL
);
CREATE TABLE bar (
    kind        TEXT NOT NULL,
    code        TEXT NOT NULL,
    trade_date  TEXT NOT NULL
);
"""


class ProbeTrader(TraderBase):
    """可实例化的探针插件，只用来调用基类实现的方法。

    功能：实现抽象方法 scan_candidates；trader_id 固定为本文件的默认账户。
    参数：无。
    返回：无。
    异常：无。
    副作用：无。
    """

    trader_id = "rightlong"
    display_name = "探针"

    def scan_candidates(self, as_of: date, data: Any) -> list[Any]:
        """返回空候选，本文件不测选股。

        功能：满足抽象方法契约。
        参数：
            as_of: 复盘日。
            data: 数据端口（未使用）。
        返回：
            空列表。
        异常：无。
        副作用：无。
        """
        return []


class FakeData:
    """假数据端口：只为 apply_stops 提供指定形态的日 K。

    功能：实现 DataPort 的全部八个方法，仅 `bars()` 返回构造好的序列，
          其余方法一律返回 None（apply_stops 不消费它们）。
    参数：
        bars_by_code: 代码到日 K 列表的映射，每根含 open/high/low/close（分）。
        ban_conn: 需要的连接（apply_stops 不直接用，保留占位）。
    返回：无。
    异常：无。
    副作用：无。
    """

    def __init__(
        self,
        bars_by_code: dict[str, list[dict[str, int]]],
        ban_conn: sqlite3.Connection | None = None,
    ) -> None:
        """保存构造好的日 K 与可选连接。

        功能：记录用例给的数据。
        参数：
            bars_by_code: 代码到日 K 列表的映射。
            ban_conn: 需要的连接（保留占位，apply_stops 不直接用）。
        返回：无。
        异常：无。
        副作用：无。
        """
        self._bars = bars_by_code
        self._conn = ban_conn

    def bars(self, code: str, as_of: str, count: int) -> list[dict[str, Any]]:
        """返回该代码截至 as_of 的最近若干根日 K。

        功能：按契约 DataPort.bars 的语义返回升序日 K。
        参数：
            code: 股票代码。
            as_of: 截止日（本假实现忽略，直接取全量尾部）。
            count: 需要的根数。
        返回：
            日 K 列表（升序，末根为当日）。
        异常：无。
        副作用：无。
        """
        rows = self._bars.get(code, [])
        return rows[-count:] if count > 0 else rows

    def snapshot(self, code: str, as_of: str) -> dict[str, Any] | None:
        """假实现：不提供快照。

        功能：满足协议。
        参数：
            code: 股票代码。
            as_of: 复盘日。
        返回：
            None。
        异常：无。
        副作用：无。
        """
        return None

    def pool(self, as_of: str) -> list[dict[str, Any]]:
        """假实现：不提供可交易池。

        功能：满足协议。
        参数：
            as_of: 复盘日。
        返回：
            空列表。
        异常：无。
        副作用：无。
        """
        return []

    def indicators(self, code: str, as_of: str) -> dict[str, Any] | None:
        """假实现：不提供技术指标。

        功能：满足协议。
        参数：
            code: 股票代码。
            as_of: 复盘日。
        返回：
            None。
        异常：无。
        副作用：无。
        """
        return None

    def moneyflow(self, code: str, as_of: str) -> dict[str, Any] | None:
        """假实现：不提供资金流。

        功能：满足协议。
        参数：
            code: 股票代码。
            as_of: 复盘日。
        返回：
            None。
        异常：无。
        副作用：无。
        """
        return None

    def valuation(self, code: str, as_of: str) -> dict[str, Any] | None:
        """假实现：不提供估值。

        功能：满足协议。
        参数：
            code: 股票代码。
            as_of: 复盘日。
        返回：
            None。
        异常：无。
        副作用：无。
        """
        return None

    def hi_lo_52w(self, code: str, as_of: str) -> tuple[int, int] | None:
        """假实现：不提供 52 周高低。

        功能：满足协议。
        参数：
            code: 股票代码。
            as_of: 复盘日。
        返回：
            None。
        异常：无。
        副作用：无。
        """
        return None

    def industry(self, code: str, as_of: str) -> str | None:
        """假实现：不提供行业归属。

        功能：满足 `DataPort` 协议（同板块判据按「无行业」处理）。
        参数：
            code: 股票代码。
            as_of: 复盘日。
        返回：
            None。
        异常：无。
        副作用：无。
        """
        del code, as_of
        return None

    def close_on(self, code: str, day: str) -> int | None:
        """假实现：不提供历史收盘。

        功能：满足协议。
        参数：
            code: 股票代码。
            day: 交易日。
        返回：
            None。
        异常：无。
        副作用：无。
        """
        return None


def build_ban_db(
    op_type: str = "止损", account_id: str = "rightlong"
) -> sqlite3.Connection:
    """建一个只含 trade 与 bar 的内存库，写入一笔离场记录。

    功能：禁买期用例的数据前置；bar 表充当唯一交易日历。
    参数：
        op_type: 离场类型，'止损' 或 '止盈'。
        account_id: 成交记录所属账户。
    返回：
        已提交的连接。
    异常：建表失败时抛 sqlite3.Error。
    副作用：仅内存。
    """
    conn = sqlite3.connect(":memory:")
    conn.executescript(BAN_SCHEMA_SQL)
    conn.execute(
        "INSERT INTO trade (account_id, code, op_type, trade_date) VALUES (?, ?, ?, ?)",
        (account_id, "600036", op_type, "2026-12-01"),
    )
    conn.executemany(
        "INSERT INTO bar (kind, code, trade_date) VALUES ('daily', '600036', ?)",
        [(day,) for day in TRADING_DAYS_2026_12],
    )
    conn.commit()
    return conn


def holding(
    code: str = "600036",
    *,
    qty: int = 1000,
    cost_px_cents: int = 5000,
    stop_price_cents: int = 0,
    buy_date: str = "2026-11-20",
) -> Holding:
    """构造一笔在手持仓。

    功能：把用例关心的字段显式写出来，避免依赖默认值。
    参数：
        code: 股票代码。
        qty: 持有股数。
        cost_px_cents: 含费成本价（分/股）。
        stop_price_cents: 止损价（分/股）。
        buy_date: 买入日。
    返回：
        Holding 实例。
    异常：无。
    副作用：无。
    """
    return Holding(
        account_id="rightlong",
        code=code,
        name="招商银行",
        qty=qty,
        cost_total_cents=cost_px_cents * qty,
        cost_px_cents=cost_px_cents,
        stop_price_cents=stop_price_cents,
        buy_date=buy_date,
    )


def bar(
    open_cents: int, high_cents: int, low_cents: int, close_cents: int
) -> dict[str, int]:
    """构造一根日 K 的四个价格字段。

    功能：统一字段名，与 DataPort.bars 返回的字典键一致。
    参数：
        open_cents: 开盘价（分）。
        high_cents: 最高价（分）。
        low_cents: 最低价（分）。
        close_cents: 收盘价（分）。
    返回：
        日 K 字典。
    异常：无。
    副作用：无。
    """
    return {
        "open_cents": open_cents,
        "high_cents": high_cents,
        "low_cents": low_cents,
        "close_cents": close_cents,
    }
