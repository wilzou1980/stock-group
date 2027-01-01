"""交易员框架的纯数据类型：候选、离场判定与插件公共常量。

功能：
    把 `Candidate` / `ExitDecision` 两个数据类、插件中文名映射与几个共用常量
    从 `base.py` 抽出来，避免基类文件超过单文件 600 行上限（`plan.md` Q-23 拆法）。
    本模块只声明数据结构，不含任何业务判断，也不 import sqlite3 / csv。

参数：无。
返回：无。
异常：无。
副作用：无（导入时不建连接、不读文件）。

依据：`trader-contracts.md` §二（基类接口）、`plan.md` 源码结构。
"""

from __future__ import annotations

from dataclasses import dataclass

# 满额卖出（清仓）时 qty 的约定值：0 表示「按持仓全卖」，由 sell 展开成实际股数
SELL_ALL: int = 0

# 每手股数：A 股一手 100 股，买入股数必须取整到手的整数倍
LOT_SIZE: int = 100

# 插件标识到中文名的映射：插件类体里不许写 display_name（会被判越权成员），
# 因此中文名集中登记在这里，由元类在 `__getattr__` 里按 `_plugin_name` 派生
PLUGIN_DISPLAY_NAMES: dict[str, str] = {
    "rightlong": "右侧长期持有交易员",
    "leftlong": "左侧长期持有交易员",
    "right": "右侧交易员",
}


@dataclass(slots=True)
class Candidate:
    """一只通过筛选的候选股（插件选股的返回单元）。

    功能：插件只负责「挑出来」，不负责下单；下单由基类 `buy` 按仓位上限执行。

    参数：见下列字段。
    返回：无。
    异常：无。
    副作用：无。
    """

    # 6 位股票代码
    code: str
    # 股票名称
    name: str
    # 触发买入的判据说明，进报告用
    reason: str
    # 分档结果 A/B/C/D，非右交策略时留空
    tier: str = ""
    # 结构位价格（分/股），用于后续止损价参考，可为 None。
    # 各账户语义不同：右交 = 颈线价（历史遗留）、右长 = 2×ATR 止损价、左长 = 初始止损价
    structure_cents: int | None = None
    # 颈线价（分/股）：左长 = 区间最低收盘×0.98；右长 = 买入信号日 MA60（2026-12-31
    # 裁定 #4）；右交该字段为 None（颈线走 structure_cents）。
    # 必须与 structure_cents 分开存，不得合并成一个值：`_pending_stop_line`
    # （`base.py:371`）对「止损价」「颈线」「吊灯线」三条线各自独立计数，
    # 两列填同一个价会让「止损价破 2 日 + 颈线破 1 日」被误判成已满 3 日
    # （`base.py:395-397` 注释明令禁止）
    neckline_cents: int | None = None


@dataclass(slots=True)
class ExitDecision:
    """一次离场判定（由基类止损规则或插件 `should_exit` 产出）。

    功能：把「为什么卖、按什么价卖、哪天卖」三件事一起返回，避免调用方二次推断。

    参数：见下列字段。
    返回：无。
    异常：无。
    副作用：无。
    """

    # 6 位股票代码
    code: str
    # 触发来源：乙-5%线 / 甲-止损价 / 甲-颈线 / 甲-吊灯 / 插件
    source: str
    # 成交类型：止盈 或 止损
    op_type: str
    # 执行价（分/股）；None 表示取次日开盘价
    price_cents: int | None
    # 执行日 `'YYYY-MM-DD'`
    exec_date: str
    # 是否顺延到下一交易日执行（T+1 或次日开盘卖）
    deferred: bool
    # 判定理由，进报告用
    reason: str
    # 清仓原因枚举（`account.models.CLOSE_REASONS` 五值之一），落 trade.close_reason；
    # None 表示不填（真正的止盈、或插件未指定），写在末尾带默认值以免既有构造点全炸
    close_reason: str | None = None
    # 卖出股数：0 表示全卖（沿用 `SELL_ALL` 约定），正数表示只卖这么多股；
    # 写在末尾带默认值，不破坏既有构造点（如基类乙/甲与强制清仓，它们都是全卖）
    qty: int = SELL_ALL


__all__ = [
    "LOT_SIZE",
    "PLUGIN_DISPLAY_NAMES",
    "SELL_ALL",
    "Candidate",
    "ExitDecision",
]
