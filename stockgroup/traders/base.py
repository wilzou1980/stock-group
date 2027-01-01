"""交易员插件框架：抽象基类与共用规则入口。

功能：
    把「所有交易员都一样」的部分集中在这里：费率、仓位上限、T+1、禁买期、
    甲乙丙止损、四等式校验。三个具体交易员插件只写各自选股与离场判断，
    不许覆盖这里的任何方法（`test_plugin_boundary.py` 会按 `vars(cls)` 逐项检查）。
    本模块**不 import sqlite3 / csv**：连接以 `Any` 承载由调用方注入。
    纯数据类型在 `traders/types.py`，数据端口协议在 `traders/ports.py`，
    拆开是为了守住单文件 600 行上限（`plan.md` Q-23）。

参数：无。
返回：无。
异常：`TraderBase.report` 在四等式不平时抛 `GateFailure`。
副作用：无（本模块不建连接、不读文件；连接由调用方挂到实例的 `conn` 属性）。

依据：`trader-contracts.md` §二（基类接口）、§2.1~§2.6、`data-model.md` §2.2~§2.6。
"""

from __future__ import annotations

from abc import abstractmethod
from datetime import date
from decimal import Decimal
from typing import Any, ClassVar

from stockgroup import config
from stockgroup.account.fees import compute_fees as _compute_fees
from stockgroup.account.ledger import check_equations as _check_equations
from stockgroup.account.models import (
    CLOSE_REASON_ACTIVE_STOP,
    CLOSE_REASON_CHANDELIER,
    LINE_CHANDELIER,
    LINE_NECKLINE,
    LINE_STOP_PRICE,
    LINE_TYPES,
    OP_TYPE_STOP_LOSS,
    SIDE_SELL,
    Holding,
)
from stockgroup.account.position import position_limit as _position_limit
from stockgroup.traders import forceexit, rules
from stockgroup.traders.ports import DataPort
from stockgroup.traders.types import (
    LOT_SIZE,
    PLUGIN_DISPLAY_NAMES,
    SELL_ALL,
    Candidate,
    ExitDecision,
)


def stop_line_streak(bars: list[dict[str, Any]], limit_cents: int) -> int:
    """数某条线「连续收盘低于线」的根数（甲规则的唯一实现）。

    功能：
        从末根往前逐根比 `close_cents < limit_cents`，遇不满足即停。
        `_pending_stop_line` 与 `cli/monitors.py` 的 trigger_status 共用本函数，
        保证同一算法只有一个实现（契约 §2.9 要求「与 _pending_stop_line 同一算法」）。

    参数：
        bars: 日 K 升序列表（末根为当日）。
        limit_cents: 线价（分）；须为正（调用方先滤掉 <=0 的线）。

    返回：连续满足的根数；首根即不满足返回 0；bars 为空返回 0。

    异常：无。

    副作用：无（纯计算）。
    """
    streak = 0
    for bar in reversed(bars):
        if int(bar["close_cents"]) < limit_cents:
            streak += 1
        else:
            break
    return streak


class _TraderMeta(type):
    """交易员元类：派生 `trader_id` 与 `display_name` 而不写进 `vars(cls)`。

    功能：
        插件边界检查要求插件类体里除 `scan_candidates` / `should_exit` / `_plugin_name`
        之外**不许有任何成员**，但契约又要求插件声明 `trader_id` 与 `display_name`。
        这两条只能靠元类在属性查找时派生：写进类体就会被判越权，派生则 `vars(cls)` 干净。
        基类取 `type` 而不是 `ABCMeta`：`ABCMeta` 会在每个非抽象子类上写入
        `__abstractmethods__` 与 `_abc_impl` 两个成员，正好违反上面那条「不许有额外成员」，
        改由 `scan_candidates` 内 `raise NotImplementedError` 承担「必须实现」的约束。

    参数：无。
    返回：无。
    异常：无。
    副作用：无。
    """

    def __getattr__(cls, name: str) -> Any:
        """在类属性缺失时按 `_plugin_name` 派生标识与中文名。

        功能：只接管 `trader_id` 与 `display_name` 两个名字，其它一律抛 AttributeError，
            避免把拼写错误静默吞成 None。

        参数：
            name: 被查找的属性名。

        返回：
            `trader_id` 时返回 `_plugin_name`；`display_name` 时返回登记的中文名；
            基类自身未设 `_plugin_name` 时两者都返回空串。

        异常：
            AttributeError: 名字不是上述两个，或类上没有 `_plugin_name` 且不是已知插件。

        副作用：无。
        """
        if name not in ("trader_id", "display_name"):
            raise AttributeError(f"{cls.__name__} 没有属性 {name}")
        # 插件标识只能来自类体里的 _plugin_name；基类自身没有，返回空串便于 isinstance 判断
        plugin = cls.__dict__.get("_plugin_name")
        if plugin is None:
            return ""
        if name == "trader_id":
            return plugin
        # 中文名必须登记在 PLUGIN_DISPLAY_NAMES，未登记即视为新插件忘了补映射
        if plugin not in PLUGIN_DISPLAY_NAMES:
            raise AttributeError(f"插件 {plugin} 未在 PLUGIN_DISPLAY_NAMES 登记中文名")
        return PLUGIN_DISPLAY_NAMES[plugin]


class TraderBase(metaclass=_TraderMeta):
    """所有交易员的基类：费率、仓位、T+1、禁买期、止损、报告四等式。

    功能：
        子类只实现 `scan_candidates`（可选覆盖 `should_exit`），其余一律继承；
        `test_plugin_boundary.py` 会逐项断言子类**没有**覆盖这些保护方法。

    参数：无。
    返回：无。
    异常：`report` 在四等式不平时抛 `GateFailure`。
    副作用：无；数据库连接由调用方挂到实例的 `conn` 属性（基类不自己 connect）。
    """

    # 插件标识：基类留空注解，具体值由元类按子类的 _plugin_name 派生
    trader_id: ClassVar[str]
    # 交易员中文名：同上，由元类派生
    display_name: ClassVar[str]
    # 只读数据库连接：由调用方注入，基类不设默认值也不自己连接
    conn: Any = None

    def __getattr__(self, name: str) -> Any:
        """实例属性缺失时把 `trader_id` / `display_name` 转发到类级派生值。

        功能：
            `trader_id` 与 `display_name` 由元类按子类的 `_plugin_name` 派生，
            本质是**类级**属性。Python 的属性查找顺序是「实例 `__dict__` → 类型链 →
            元类 `__getattr__`」，实例在类型链上找不到时**不会**走到元类，
            于是 `self.trader_id` 会直接抛 AttributeError。
            禁买期判定取账户、止损与成交落账取账户都靠 `self.trader_id`，
            缺了这条转发，真实调用面一定崩（2026-12-06 审计的缺陷 A）。
            本方法只做转发，不往类体里写字段，`vars(cls)` 仍然干净。

        参数：
            name: 被查找的属性名。

        返回：
            `trader_id` 返回类级派生的插件标识；`display_name` 返回登记的中文名。

        异常：
            AttributeError: 名字不是上述两个（保持真正的"缺属性"语义，不静默吞成 None）。

        副作用：无。
        """
        if name in ("trader_id", "display_name"):
            # 转发到类型级查找：子类没写同名值时由 _TraderMeta.__getattr__ 派生
            return getattr(type(self), name)
        raise AttributeError(f"{type(self).__name__} 没有属性 {name}")

    @abstractmethod
    def scan_candidates(self, as_of: date, data: DataPort) -> list[Candidate]:
        """挑出当日可以买入的候选股。

        功能：每个插件唯一的必写方法；只做筛选，不做下单与仓位计算。

        参数：
            as_of: 复盘日。
            data: 只读数据端口。

        返回：候选股列表，可为空。

        异常：由具体实现决定。

        副作用：无（只读）。
        """
        raise NotImplementedError

    def should_exit(
        self, holding: Holding, as_of: date, data: DataPort
    ) -> ExitDecision | None:
        """插件的额外离场判断（默认不额外离场）。

        功能：
            在基类的甲/乙止损之后调用；返回 None 表示「插件不再补充离场理由」。
            注意左长插件因 Q-06 拍板不得实现 60 日时间止损，只能在此实现逻辑失效类判断。

        参数：
            holding: 在手持仓。
            as_of: 复盘日。
            data: 只读数据端口。

        返回：离场判定；不额外离场返回 None。

        异常：无。

        副作用：无（只读）。
        """
        return None

    def compute_fees(self, side: str, amount: Decimal) -> tuple[Decimal, Decimal]:
        """按方向算手续费与印花税。

        功能：
            买入 `fee = amount × 0.0003`、`tax = 0`；
            卖出 `fee = amount × 0.0003`、`tax = amount × 0.0005`。
            费率一律取 `config.FEE_RATE` / `config.TAX_RATE`，不许在函数体里写死数字。
            方法不读实例状态，允许以未绑定方式调用（测试即如此调用）。

        参数：
            side: `买入` 或 `卖出`，严格字面比对。
            amount: 成交金额（元，Decimal）。

        返回：(手续费元, 印花税元)，均为 Decimal。

        异常：
            ValueError: 方向不是这两个中文字面时抛出。

        副作用：无（纯计算）。
        """
        return _compute_fees(side, amount)

    def calc_position_size(self, total_asset: Decimal) -> Decimal:
        """算单只开仓金额上限。

        功能：
            上限 = 当时总资产 / 3。这是**金额上限，不是现金门槛**：现金少于上限时，
            仍允许用现金内的金额开仓（用户 2026-10-24 拍板）。

        参数：
            total_asset: 当时总资产（元，Decimal）。

        返回：开仓金额上限（元，Decimal，两位小数）。

        异常：
            ValueError: 总资产非正时抛出。

        副作用：无（纯计算）。
        """
        return _position_limit(total_asset)

    def check_t_plus_1(self, buy_date: str, as_of: str) -> bool:
        """判断持仓是否已过 T+1 可卖。

        功能：A 股 T+1，买入当日不得卖出；按日期字符串比较即可（同为 `'YYYY-MM-DD'`）。

        参数：
            buy_date: 买入日 `'YYYY-MM-DD'`。
            as_of: 交易日 `'YYYY-MM-DD'`。

        返回：True 表示可卖，False 表示当日买入不可卖。

        异常：无。

        副作用：无。
        """
        return as_of > buy_date

    def check_ban_period(self, code: str, as_of: date) -> bool:
        """判断某只股票当日是否处于止损后的禁买期。

        功能：
            止损后 5 个交易日内禁买，离场日计第 1 日，第 6 日可买（契约 §2.4）。
            交易日一律从 `bar` 表按 `kind='daily'` 数 `DISTINCT trade_date`，
            **不按 code 过滤**——否则池内某只停牌就会把禁买期算短。
            止盈不进禁买期，只认 `op_type = '止损'`。

        参数：
            code: 6 位股票代码。
            as_of: 判定日。

        返回：True 表示禁买，False 表示可买（含「从未止损过」与「禁买期已满」）。

        异常：
            AttributeError: 实例未挂 `conn` 时抛出（契约明确要求不许静默返回）。

        副作用：只读两次数据库（纯 SELECT，不开写事务）。
        """
        as_of_text = as_of.strftime(config.DATE_FORMAT_DASHED)
        # 取截止 as_of 的最近一次止损日；必须带 trade_date <= as_of，否则会读到未来
        stop_row = self.conn.execute(
            "SELECT max(trade_date) FROM trade"
            " WHERE account_id = ? AND code = ? AND op_type = ? AND trade_date <= ?",
            (self.trader_id, code, OP_TYPE_STOP_LOSS, as_of_text),
        ).fetchone()
        stop_date = stop_row[0] if stop_row is not None else None
        if stop_date is None:
            return False
        # 数区间内已灌的交易日个数；n<=5 禁买、n>=6 可买
        span_row = self.conn.execute(
            "SELECT count(DISTINCT trade_date) FROM bar"
            " WHERE kind = 'daily' AND trade_date BETWEEN ? AND ?",
            (stop_date, as_of_text),
        ).fetchone()
        traded_days = int(span_row[0]) if span_row is not None else 0
        return traded_days <= config.BAN_PERIOD_TRADING_DAYS

    def apply_stops(
        self,
        holdings: list[Holding],
        as_of: date,
        data: DataPort,
    ) -> list[ExitDecision]:
        """按甲/乙顺序判定所有持仓的离场。

        功能：
            先算有效止损线与 5% 无条件线；**乙优先于甲**（同日两线同时触发按乙记）；
            甲的止损价/颈线/吊灯三条线**各自独立计数**，任一满 3 个交易日收盘确认即次一交易日开盘卖；
            最后给插件 `should_exit` 一次机会。乙在买入当日触发则记触发、执行顺延 T+1。

        参数：
            holdings: 在手持仓列表。
            as_of: 交易日。
            data: 只读数据端口。

        返回：离场判定列表，按触发顺序排列。

        异常：无（数据缺失当日跳过该只，不猜）。

        副作用：无（只读，不写库）。
        """
        as_of_text = as_of.strftime(config.DATE_FORMAT_DASHED)
        # 第 0 步：强制清仓（ST/退市整理）优先级最高，命中即当日清仓（Q-38 拍板）
        force_exits = forceexit.force_exit_map(holdings, as_of_text, data)
        decisions: list[ExitDecision] = list(force_exits.values())
        # 其余持仓按乙/甲/插件顺序判；已被强制清仓的不再重复判定
        for holding in holdings:
            if holding.code in force_exits:
                continue
            bars = data.bars(holding.code, as_of_text, config.STOP_CONFIRM_DAYS)
            if not bars:
                continue
            today = bars[-1]
            low_cents = int(today["low_cents"])
            open_cents = int(today["open_cents"])
            five_line = holding.hard_stop_line_cents()
            # 乙：当日最低价跌破含费成本 5% 线即无条件离场，执行价取 5% 线价（开盘更低则取开盘价）
            if low_cents <= five_line:
                exec_price = min(five_line, open_cents)
                sellable = self.check_t_plus_1(holding.buy_date, as_of_text)
                decisions.append(
                    ExitDecision(
                        code=holding.code,
                        source="乙-5%线",
                        op_type=OP_TYPE_STOP_LOSS,
                        price_cents=exec_price,
                        exec_date=as_of_text,
                        deferred=not sellable,
                        reason=f"最低价 {low_cents} 分 ≤ 5% 线 {five_line} 分",
                        close_reason=CLOSE_REASON_ACTIVE_STOP,
                    )
                )
                continue
            # 甲：三条结构线各自独立计数，任一连续 3 个交易日收盘低于线即次日开盘卖
            pending = self._pending_stop_line(
                holding,
                bars,
                neckline_cents=rules.neckline_cents(holding),
                chandelier_line_cents=rules.chandelier_line_cents(holding, self.conn),
            )
            if pending is not None:
                # 吊灯线单列「吊灯离场」，其余两条结构线（止损价、颈线）归「主动止损」：
                # 颈线属形态结构破坏，不是棘轮锁盈，不能与吊灯混在一起统计（Q-36 §3.3）
                line_reason = (
                    CLOSE_REASON_CHANDELIER
                    if pending == LINE_CHANDELIER
                    else CLOSE_REASON_ACTIVE_STOP
                )
                decisions.append(
                    ExitDecision(
                        code=holding.code,
                        source=f"甲-{pending}",
                        op_type=OP_TYPE_STOP_LOSS,
                        price_cents=None,
                        exec_date=as_of_text,
                        deferred=True,
                        reason=f"{pending} 连续 {config.STOP_CONFIRM_DAYS} 个交易日收盘低于线",
                        close_reason=line_reason,
                    )
                )
                continue
            plugin_exit = self.should_exit(holding, as_of, data)
            if plugin_exit is not None:
                decisions.append(plugin_exit)
        return decisions

    def _pending_stop_line(
        self,
        holding: Holding,
        bars: list[dict[str, Any]],
        neckline_cents: int = 0,
        chandelier_line_cents: int = 0,
    ) -> str | None:
        """判断某条结构线是否已凑满连续确认天数。

        功能：
            三条线（止损价/颈线/吊灯）用同一套「连续 N 个交易日收盘低于线」规则，
            但**各自独立计数**：任一条满足即返回该线名，都不满足返回 None。
            计数只数从末根往前连续满足的根数，中间断一天即归零。

        参数：
            holding: 在手持仓，提供止损价线。
            bars: 截至当日的最近若干根日 K，升序，末根为当日。
            neckline_cents: 形态颈线价（分）；无形态传 0，表示该线不设。
            chandelier_line_cents: 吊灯线（分）；未生成或未高于含费成本时传 0，表示该线不设。

        返回：触发线名；未触发返回 None。

        异常：无。

        副作用：无（纯内存判定）。
        """
        # 三条线各自取自己的线价：止损价来自持仓，颈线与吊灯线由调用方按形态/棘轮传入。
        # 不能把三条线都指向同一个值——那等于把「独立计数」合并成「有效防线」一个计数器，
        # 会让「止损价破 2 日 + 颈线破 1 日」被误判成已满 3 日（trader-contracts.md §2.5）。
        limits: dict[str, int] = {
            LINE_STOP_PRICE: holding.stop_price_cents,
            LINE_NECKLINE: neckline_cents,
            LINE_CHANDELIER: chandelier_line_cents,
        }
        for line_name in LINE_TYPES:
            limit = limits[line_name]
            if limit <= 0:
                continue
            # 从末根往前数连续收盘低于该线的根数，遇不满足即停（共用实现）
            if stop_line_streak(bars, limit) >= config.STOP_CONFIRM_DAYS:
                return line_name
        return None

    def buy(
        self,
        candidate: Candidate,
        as_of: date,
        price_cents: int,
        cash_cents: int,
        total_asset_cents: int,
        held_codes: list[str],
        holding: Holding | None = None,
        bars: list[dict[str, Any]] | None = None,
        valuation: dict[str, Any] | None = None,
        indicators: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """按仓位上限与同持上限决定是否买入、买多少。

        功能：
            首仓三条硬约束与「已持仓能否再加一批」都收口在这里，但判定逻辑本身
            在 `traders/addposition.py`（`plan_buy`）——本方法只做薄委托，因为
            本文件已接近单文件 600 行上限（Q-23）。

            已持仓时按账户类型分流：
            - 右长 / 右交：**一律返回 None**，契约 §2.7① 硬禁止，无例外；
            - 左长：交给 `check_add_position` 判契约 §2.7② 五条件与两条禁止项，
              全过才返回合并后的成交计划（含 `is_add_position=True` 与合并后成本）。

        参数：
            candidate: 候选股。
            as_of: 交易日。
            price_cents: 计划成交价（分/股）。
            cash_cents: 可用现金（分）。
            total_asset_cents: 当时总资产（分）。
            held_codes: 当前已持仓代码列表。
            holding: 该代码的在手持仓；加仓时必传，首仓不传（None）。
            bars: 截至当日的日 K；加仓时必传。
            valuation: 估值分位字典；加仓时用于复检门①。
            indicators: 财务指标字典；加仓时用于四道基本面门槛。

        返回：
            成交计划字典（含 qty/cost_total_cents/fee_cents）；不可买返回 None。
            加仓成功时额外含 `is_add_position` / `qty_new` /
            `cost_total_new_cents` / `cost_px_new_cents`。

        异常：无。

        副作用：无（本方法只算不下单，落库由 `account/ledger.py` 负责）。
        """
        # 延迟 import：`buy` 依赖 `addposition`，`addposition` 又依赖 `leftlong`，
        # 而 `leftlong` 要 `base`——顶层互相 import 会成环。只在真正调用 buy 时导入。
        from stockgroup.traders import buy as _buy

        return _buy.plan_buy(
            self,
            candidate,
            as_of,
            price_cents,
            cash_cents,
            total_asset_cents,
            held_codes,
            holding=holding,
            bars=bars,
            valuation=valuation,
            indicators=indicators,
        )

    def sell(
        self,
        holding: Holding,
        as_of: date,
        price_cents: int,
        op_type: str,
        reason: str,
        qty: int = SELL_ALL,
    ) -> dict[str, Any] | None:
        """按 T+1 与股数决定卖出、算净得。

        功能：
            卖出前必须过 T+1；`qty=0` 表示清仓（按持仓股数全卖）。
            净得 = 成交额 − 手续费 − 印花税（契约 §2.1）。

        参数：
            holding: 在手持仓。
            as_of: 交易日。
            price_cents: 计划成交价（分/股）。
            op_type: `止盈` 或 `止损`。
            reason: 离场理由。
            qty: 卖出股数；0 表示全部。

        返回：成交计划字典；不可卖（T+1 未到、股数为 0）返回 None。

        异常：无。

        副作用：无（只算不下单）。
        """
        as_of_text = as_of.strftime(config.DATE_FORMAT_DASHED)
        if not self.check_t_plus_1(holding.buy_date, as_of_text):
            return None
        sell_qty = holding.qty if qty == SELL_ALL else min(qty, holding.qty)
        if sell_qty <= 0:
            return None
        amount = Decimal(price_cents) * Decimal(sell_qty) / Decimal(100)
        fee, tax = self.compute_fees(SIDE_SELL, amount)
        fee_cents = int(fee * Decimal(100))
        tax_cents = int(tax * Decimal(100))
        return {
            "code": holding.code,
            "name": holding.name,
            "qty": sell_qty,
            "price_cents": price_cents,
            "net_proceeds_cents": price_cents * sell_qty - fee_cents - tax_cents,
            "fee_cents": fee_cents,
            "tax_cents": tax_cents,
            "op_type": op_type,
            "reason": reason,
            "trade_date": as_of_text,
        }

    def report(self, payload: dict[str, Any]) -> dict[str, Any]:
        """校验并产出复盘四段数据。

        功能：
            四等式（总资产=现金+市值、总盈亏=已实现+浮盈、累计收益率=总资产/本金−1、
            现金=本金−Σ买入支出+Σ卖出净得）任一不平即抛 `GateFailure`，
            绝不允许带着不平的账出报告。当日盈亏率分母是**前一日**总资产。

        参数：
            payload: 四段数据字典，键名见 `data-model.md` 报告段。

        返回：原字典（四等式已校验），便于直接进报告层。

        异常：
            GateFailure: 任一等式不平时抛出，消息里点明是哪一条、差多少分。

        副作用：无（只读入参，不写库）。
        """
        _check_equations(payload)
        return payload

    def report_text(self, payload: dict[str, Any]) -> list[str]:
        """把四段数据渲染成简报第二节的逐人四段文字。

        功能：固定四项顺序（资产总额 / 收益情况 / 持仓情况 / 次日交易计划），
            顺序不许换（`spec.md` FR-121 硬要求）。

        参数：
            payload: 已经过 `report` 校验的四段数据。

        返回：四行文本，按四项顺序排列。

        异常：无。

        副作用：无。
        """
        total_cents = int(payload.get("total_asset_cents", 0))
        cash_cents = int(payload.get("cash_cents", 0))
        profit_cum_cents = int(payload.get("profit_cum_cents", 0))
        profit_day_cents = int(payload.get("profit_day_cents", 0))
        return [
            (
                f"- 资产总额：{Decimal(total_cents) / Decimal(100)} 元"
                f"（现金 {Decimal(cash_cents) / Decimal(100)} 元）"
            ),
            (
                f"- 收益情况：累计 {Decimal(profit_cum_cents) / Decimal(100)} 元，"
                f"当日 {Decimal(profit_day_cents) / Decimal(100)} 元"
            ),
            f"- 持仓情况：{payload.get('holdings_text', '无持仓')}",
            f"- 次日交易计划：{payload.get('next_plan_text', '无')}",
        ]


# 本模块对外导出的名字：数据类与端口协议在此 re-export，插件只需 import base
__all__ = [
    "LOT_SIZE",
    "PLUGIN_DISPLAY_NAMES",
    "SELL_ALL",
    "Candidate",
    "DataPort",
    "ExitDecision",
    "TraderBase",
]
