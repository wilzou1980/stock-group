"""账户、持仓与成交的数据结构（纯数据，不碰数据库）。

功能：
    本模块只放**数据结构与字面量常量**，不含任何 SQL 与 `sqlite3` 依赖，
    这样 `traders/base.py` 引用它时不会把数据库方言漏到策略层。
    三处字段命名直接对上 `data-model.md` §2.2~§2.6 的列名：金额一律 `*_cents`、
    日期一律 `'YYYY-MM-DD'` 文本、时间戳一律 UTC `'YYYY-MM-DD HH:MM:SS'`。

参数：无。
返回：无。
异常：`Holding` 的派生量在成本价非正时抛 `ValueError`。
副作用：无（不读写数据库、不建目录）。

依据：`data-model.md` §2.2~§2.6、`trader-contracts.md` §2.4/§2.6、规范 1.6。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

# 买卖方向：只认这两个中文字面，与 003 迁移里 ck_trade_side 的取值集合逐字一致
SIDE_BUY: str = "买入"
SIDE_SELL: str = "卖出"

# 合法买卖方向集合；用于 compute_fees 等处的严格校验，不做大小写归一
VALID_SIDES: frozenset[str] = frozenset({SIDE_BUY, SIDE_SELL})

# 成交类型三值：注意**不对称**——只有"止损"触发禁买期，"止盈"不进（trader-contracts.md §2.4）
OP_TYPE_BUY: str = "买入"
OP_TYPE_TAKE_PROFIT: str = "止盈"
OP_TYPE_STOP_LOSS: str = "止损"

# 合法成交类型集合，对应 ck_trade_op_type
VALID_OP_TYPES: frozenset[str] = frozenset(
    {OP_TYPE_BUY, OP_TYPE_TAKE_PROFIT, OP_TYPE_STOP_LOSS}
)

# 甲的三条结构线类型；三条线**各自独立计数**，不得合并成一个计数器（contract §2.5）
LINE_STOP_PRICE: str = "止损价"
LINE_NECKLINE: str = "颈线"
LINE_CHANDELIER: str = "吊灯"

# 三条结构线的固定顺序，落库与遍历都按此序，便于人工核对
LINE_TYPES: tuple[str, ...] = (LINE_STOP_PRICE, LINE_NECKLINE, LINE_CHANDELIER)

# 清仓原因五值（Q-36 拍板，2026-12-07）：写入 trade.close_reason，仅卖出填、买入留 NULL。
# 这些常量只用于在代码里拼接 SQL 参数、避免手写字符串拼错，
# **不替代数据库的 CHECK 约束**——取值合法性由 006 迁移里 close_reason 的 CHECK 兜底，
# 应用层再校验属于重复防线，但常量本身不是防线。
# 主动止损：甲-止损价线连续确认，或乙-5% 线当日触发
CLOSE_REASON_ACTIVE_STOP: str = "主动止损"
# 吊灯离场：甲-吊灯线连续确认（Q-37 拍板归止损、进禁买期，与主动止损分开统计）
CLOSE_REASON_CHANDELIER: str = "吊灯离场"
# ST强制：持仓股被实施风险警示后强制清仓（触发条件属 Q-38，尚未拍板）
CLOSE_REASON_ST: str = "ST强制"
# 退市强制：持仓股进入退市整理/终止上市后强制清仓（触发条件属 Q-38，尚未拍板）
CLOSE_REASON_DELIST: str = "退市强制"
# 逻辑失效：基本面恶化、行业逻辑破坏或估值锚失效（触发条件属 Q-38，尚未拍板）
CLOSE_REASON_LOGIC: str = "逻辑失效"

# 清仓原因的固定顺序，与 006 迁移里 CHECK 的取值顺序逐字一致
CLOSE_REASONS: tuple[str, ...] = (
    CLOSE_REASON_ACTIVE_STOP,
    CLOSE_REASON_CHANDELIER,
    CLOSE_REASON_ST,
    CLOSE_REASON_DELIST,
    CLOSE_REASON_LOGIC,
)

# 合法清仓原因集合；注意它**不是** ck_trade_op_type 的替代，也不参与禁买期判定
VALID_CLOSE_REASONS: frozenset[str] = frozenset(CLOSE_REASONS)

# 价格的两位小数刻度：所有金额舍入一律 quantize 到这个刻度，禁内置 round()
_PRICE_STEP: Decimal = Decimal("0.01")

# 百分比读数保留 4 位小数（与 golden_20261204.json 的收益率口径一致）
_RATIO_STEP: Decimal = Decimal("0.0001")


@dataclass(slots=True)
class Account:
    """一个交易员账户的期初与当前现金。

    功能：对应 `account` 表一行；本金恒 200,000 元（20,000,000 分），
        是累计收益率的分母，不随总资产漂移。

    参数：
        account_id: 账户标识，取 `rightlong` / `leftlong` / `right`。
        trader: 交易员中文名，进报告用。
        principal_cents: 本金（分），恒 `config.PRINCIPAL_CENTS`。
        cash_cents: 当前可用现金（分）。

    返回：无。
    异常：无。
    副作用：无。
    """

    # 账户标识，与 trade.account_id 外键一致
    account_id: str
    # 交易员中文名
    trader: str
    # 本金（分）
    principal_cents: int
    # 当前现金（分）
    cash_cents: int


@dataclass(slots=True)
class Holding:
    """一笔在手持仓（对应 `holding` 表一行）。

    功能：
        承载止损判据需要的全部派生量入口：含费成本价、5% 无条件止损线、
        棘轮峰值。**可从已有列算出来的**派生量一律按需重算、不落库，避免两份
        真相互相打架；**买入后无法从持仓反推的**量（如形态颈线价）则必须落库，
        它们不是派生量，没有第二真相可言。

    参数：
        account_id: 账户标识。
        code: 6 位股票代码。
        name: 股票名称。
        qty: 持有股数（股，不是手）。
        cost_total_cents: 含费总成本（分）= 成交额 + 手续费，买入税为 0。
        cost_px_cents: 含费成本价（分/股），用于算 5% 线。
        stop_price_cents: 买入时按 close − 2×ATR14 定的止损价（分）。
        neckline_cents: 形态颈线价（分），选股阶段算出后落库；0 表示无形态、
            该线不参与甲判定计数。
        buy_date: 买入日 `'YYYY-MM-DD'`。

    返回：无。
    异常：`hard_stop_line_cents()` 在成本价非正时抛 `ValueError`。
    副作用：无。
    """

    # 账户标识
    account_id: str
    # 股票代码
    code: str
    # 股票名称
    name: str
    # 持有股数（股）
    qty: int
    # 含费总成本（分）
    cost_total_cents: int
    # 含费成本价（分/股）
    cost_px_cents: int
    # 止损价（分）
    stop_price_cents: int
    # 买入日
    buy_date: str
    # 形态颈线价（分）；0 表示无形态、该线不参与甲判定计数
    neckline_cents: int = 0

    def hard_stop_line_cents(self) -> int:
        """算「乙」的 5% 无条件止损线。

        功能：
            契约原文是「跌破含费成本价 × 0.95 即无条件离场」，所以分母必须是
            **含费**成本价 `cost_px_cents`，用成交价会系统性低估成本、把线画低。

        参数：无。

        返回：
            5% 线价格（分），已按 0.01 元刻度 `ROUND_HALF_UP` 舍入。

        异常：
            ValueError: 含费成本价 ≤ 0 时抛出（成本价非正说明落库数据已坏）。

        副作用：无（纯计算）。
        """
        if self.cost_px_cents <= 0:
            raise ValueError(
                f"{self.code} 含费成本价必须为正，实得 {self.cost_px_cents} 分"
            )
        # 用 Decimal 走定点乘法，避免 float 在 0.95 这种二进制无限小数上带误差
        line = (Decimal(self.cost_px_cents) * Decimal("0.95")).quantize(
            _PRICE_STEP, rounding=ROUND_HALF_UP
        )
        return int(line)

    def market_value_cents(self, last_cents: int) -> int:
        """按最新收盘价算持仓市值。

        功能：总资产 = 现金 + 持仓市值（等式①）里的市值项。

        参数：
            last_cents: 最新收盘价（分/股）。

        返回：
            持仓市值（分）= 股数 × 价格。

        异常：无。

        副作用：无。
        """
        return self.qty * last_cents


@dataclass(slots=True)
class Trade:
    """一笔已成交记录（对应 `trade` 表一行）。

    功能：
        买卖两个方向共用一张表，字段按方向二选一填充：买入填 `cost_total_cents`、
        卖出填 `net_proceeds_cents`，另一个留空（`data-model.md` §2.3 的写法）。

    参数：
        account_id: 账户标识。
        code: 股票代码。
        name: 股票名称。
        side: `买入` 或 `卖出`。
        qty: 成交股数。
        price_raw_cents: 成交价（分/股，未扣费）。
        fee_cents: 手续费（分），双边都收。
        tax_cents: 印花税（分），仅卖出收。
        trade_date: 成交日 `'YYYY-MM-DD'`。
        op_type: `买入` / `止盈` / `止损`。
        reason: 离场或买入理由，七项之一或自由文本。
        cost_total_cents: 买入含费成本（分），卖出时为 None。
        net_proceeds_cents: 卖出净得（分），买入时为 None。

    返回：无。
    异常：无。
    副作用：无。
    """

    # 账户标识
    account_id: str
    # 股票代码
    code: str
    # 股票名称
    name: str
    # 买卖方向
    side: str
    # 成交股数
    qty: int
    # 成交价（分/股）
    price_raw_cents: int
    # 手续费（分）
    fee_cents: int
    # 印花税（分）
    tax_cents: int
    # 成交日
    trade_date: str
    # 成交类型
    op_type: str
    # 理由
    reason: str
    # 买入含费成本（分），卖出留空
    cost_total_cents: int | None = None
    # 卖出净得（分），买入留空
    net_proceeds_cents: int | None = None


@dataclass(slots=True)
class TraderReport:
    """一位交易员的复盘四段数据（对应简报第二节的逐人四段）。

    功能：
        只承载**已经算好并校验过**的数字，不在这里做任何业务判定；
        四等式的校验在 `traders/base.py::TraderBase.check_equations` 里做，
        不平即抛 `GateFailure`，绝不允许带着不平的账出报告。

    参数：
        trader_id: 交易员标识。
        as_of: 复盘日 `'YYYY-MM-DD'`。
        principal_cents: 本金（分）。
        total_asset_cents: 总资产（分）。
        cash_cents: 现金（分）。
        market_value_cents: 持仓市值（分）。
        profit_cum_cents: 累计盈亏（分）= 总资产 − 本金。
        profit_day_cents: 当日盈亏（分）。
        profit_cum_pct: 累计收益率（百分点，4 位小数）。
        profit_day_pct: 当日盈亏率（百分点，4 位小数），分母是**前一日**总资产。
        holdings: 在手持仓明细。
        trades: 当日成交明细。
        next_plan: 次日交易计划（逐条中文说明）。

    返回：无。
    异常：无。
    副作用：无。
    """

    # 交易员标识
    trader_id: str
    # 复盘日
    as_of: str
    # 本金（分）
    principal_cents: int
    # 总资产（分）
    total_asset_cents: int
    # 现金（分）
    cash_cents: int
    # 持仓市值（分）
    market_value_cents: int
    # 累计盈亏（分）
    profit_cum_cents: int
    # 当日盈亏（分）
    profit_day_cents: int = 0
    # 累计收益率（百分点）
    profit_cum_pct: Decimal = Decimal(0)
    # 当日盈亏率（百分点）
    profit_day_pct: Decimal = Decimal(0)
    # 在手持仓
    holdings: list[Holding] = field(default_factory=list)
    # 当日成交
    trades: list[Trade] = field(default_factory=list)
    # 次日交易计划
    next_plan: list[str] = field(default_factory=list)

    def ratio_step_cents_to_pct(
        self, numerator_cents: int, denominator_cents: int
    ) -> Decimal:
        """把「分子分 / 分母分」换算成百分点，保留 4 位小数。

        功能：
            累计收益率与当日盈亏率同用这一处换算，避免两处各写一遍除法而口径漂移：
            **累计收益率分母恒为本金 200,000 元**，**当日盈亏率分母为前一日总资产**，
            分母由调用方传入，本方法不替调用方选分母。

        参数：
            numerator_cents: 分子（分），可以是负数。
            denominator_cents: 分母（分），必须为正。

        返回：
            百分点数值，`ROUND_HALF_UP` 保留 4 位小数。

        异常：
            ValueError: 分母非正时抛出（拿 0 当分母会得到未定义结果）。

        副作用：无。
        """
        if denominator_cents <= 0:
            raise ValueError(f"收益率分母必须为正，实得 {denominator_cents} 分")
        ratio = Decimal(numerator_cents) / Decimal(denominator_cents) * Decimal(100)
        return ratio.quantize(_RATIO_STEP, rounding=ROUND_HALF_UP)
