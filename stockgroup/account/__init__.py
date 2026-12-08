"""账户层：数据结构、资金流水、仓位与棘轮规则。

功能：
    对外只暴露四组能力：数据结构（models）、资金流水与四等式（ledger）、
    仓位上限（position）、棘轮与吊灯线（ratchet）。本包不依赖 `sqlite3` 与 `csv`，
    也不依赖上层 `traders` / `pipeline` / `report`，保证分层不反向。

参数：无。
返回：无。
异常：无（导入本包不产生异常）。
副作用：无（导入时不建连接、不读文件）。
"""

from __future__ import annotations

from stockgroup.account.ledger import (
    cash_after_trades,
    check_equations,
    cumulative_return_pct,
    daily_return_pct,
)
from stockgroup.account.models import (
    CLOSE_REASON_ACTIVE_STOP,
    CLOSE_REASON_CHANDELIER,
    CLOSE_REASON_DELIST,
    CLOSE_REASON_LOGIC,
    CLOSE_REASON_ST,
    CLOSE_REASONS,
    LINE_CHANDELIER,
    LINE_NECKLINE,
    LINE_STOP_PRICE,
    LINE_TYPES,
    OP_TYPE_BUY,
    OP_TYPE_STOP_LOSS,
    OP_TYPE_TAKE_PROFIT,
    SIDE_BUY,
    SIDE_SELL,
    VALID_CLOSE_REASONS,
    VALID_OP_TYPES,
    VALID_SIDES,
    Account,
    Holding,
    Trade,
    TraderReport,
)
from stockgroup.account.position import affordable_qty, position_limit
from stockgroup.account.ratchet import (
    chandelier_cents,
    effective_stop_cents,
    is_new_peak,
)

# 本包对外导出的名字，便于 `from stockgroup.account import ...` 直接取用
__all__ = [
    "CLOSE_REASONS",
    "CLOSE_REASON_ACTIVE_STOP",
    "CLOSE_REASON_CHANDELIER",
    "CLOSE_REASON_DELIST",
    "CLOSE_REASON_LOGIC",
    "CLOSE_REASON_ST",
    "LINE_CHANDELIER",
    "LINE_NECKLINE",
    "LINE_STOP_PRICE",
    "LINE_TYPES",
    "OP_TYPE_BUY",
    "OP_TYPE_STOP_LOSS",
    "OP_TYPE_TAKE_PROFIT",
    "SIDE_BUY",
    "SIDE_SELL",
    "VALID_CLOSE_REASONS",
    "VALID_OP_TYPES",
    "VALID_SIDES",
    "Account",
    "Holding",
    "Trade",
    "TraderReport",
    "affordable_qty",
    "cash_after_trades",
    "chandelier_cents",
    "check_equations",
    "cumulative_return_pct",
    "daily_return_pct",
    "effective_stop_cents",
    "is_new_peak",
    "position_limit",
]
