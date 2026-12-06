"""交易员插件包：基类、数据端口与三个具体交易员。

功能：
    对外导出 `TraderBase`、`DataPort`、`Candidate`、`ExitDecision` 与三个插件类，
    插件注册表按 `trader_id` 索引，供流水线按名字取用。
    本包不 import `csv` / `sqlite3`：连接由调用方从 `data/db.py` 取来挂到实例上，
    策略层只通过 `DataPort` 取数（`test_plugin_boundary.py` 静态扫描守住这条）。

参数：无。
返回：无。
异常：按未知 `trader_id` 取插件时抛 `KeyError`。
副作用：无（导入时不建连接、不读文件）。
"""

from __future__ import annotations

from stockgroup.traders.base import (
    Candidate,
    DataPort,
    ExitDecision,
    TraderBase,
)
from stockgroup.traders.leftlong import LeftLongTrader
from stockgroup.traders.right import RightTrader
from stockgroup.traders.rightlong import RightLongTrader

# 插件注册表：键是 `trader_id`，值是插件类；顺序即报告里的展示顺序
TRADER_REGISTRY: dict[str, type[TraderBase]] = {
    "rightlong": RightLongTrader,
    "leftlong": LeftLongTrader,
    "right": RightTrader,
}


def get_trader_class(trader_id: str) -> type[TraderBase]:
    """按 `trader_id` 取插件类。

    功能：流水线与 CLI 只按名字取插件，不直接 import 具体模块，便于加插件不改调用方。

    参数：
        trader_id: 契约规定的三个标识之一（`rightlong` / `leftlong` / `right`）。

    返回：对应的插件类。

    异常：
        KeyError: 标识未注册时抛出，消息里列出全部可用标识。

    副作用：无。
    """
    if trader_id not in TRADER_REGISTRY:
        available = "、".join(sorted(TRADER_REGISTRY))
        raise KeyError(f"未知交易员 {trader_id!r}，可用：{available}")
    return TRADER_REGISTRY[trader_id]


# 本包对外导出的名字
__all__ = [
    "TRADER_REGISTRY",
    "Candidate",
    "DataPort",
    "ExitDecision",
    "LeftLongTrader",
    "RightLongTrader",
    "RightTrader",
    "TraderBase",
    "get_trader_class",
]
