"""买入挂单生产者的契约用例（D-1~D-6，`daily-write-gaps-contracts.md` §一）。

功能：
    守住 `cli/buy_orders.py::build_buy_orders` 的四条硬约束——
    ① `plan` 原样放入、不重算任何字段；
    ② A 类（right）`price_cents=None`、B 类（rightlong/leftlong）`price_cents=参考价`；
    ③ `exec_date=next_date_text`、无次日传空串不编日期；
    ④ 缺价跳过、`trader.buy` 返回 None 的候选不挂单。
    期望值全部用异源字面量，不 import 实现内部常量当期望。

参数：无（pytest 收集）。
返回：无。
异常：断言失败即 AssertionError。
副作用：无（假行情端口、假交易员，不碰数据库）。

金额一律整数分。
"""

from __future__ import annotations

from datetime import date
from typing import Any

from stockgroup.account.models import Holding
from stockgroup.cli.buy_orders import build_buy_orders
from stockgroup.traders.types import Candidate


class FakePort:
    """假行情端口：提供 `last_close_cents` 与 `buy` 需要的四个取价方法。

    功能：`close_on` 返回给定收盘价；`bars` / `valuation` / `indicators` 返回可辨识的
          哨兵对象，用来验证 `build_buy_orders` 把它们原样转交 `trader.buy`。
    参数：
        close_by_code: 代码到收盘价的映射；缺键表示该票无价。
    返回：无。
    异常：无。
    副作用：无。
    """

    def __init__(
        self,
        close_by_code: dict[str, int],
        industry_by_code: dict[str, str | None] | None = None,
    ) -> None:
        """保存收盘价映射与行业映射。

        功能：记录用例给的行情与行业归属；未给行业的代码默认返回「行业-<code>」，
              使既有用例不因同板块上限而意外少挂单（同代码必同行业，异代码必异行业）。
        参数：
            close_by_code: 代码到收盘价（分）。
            industry_by_code: 代码到行业字符串；值为 None 表示当日份查不到该股。
        返回：无。
        异常：无。
        副作用：无。
        """
        self._close = close_by_code
        self._industry = industry_by_code or {}
        self.calls: list[tuple[str, str, str]] = []

    def industry(self, code: str, as_of: str) -> str | None:
        """返回该票当日份 f10 的行业归属。

        功能：`W269` 同板块 ≤2 判据的数据入口；未显式给映射时按代码生成互不相同的行业。
        参数：
            code: 代码。
            as_of: 交易日。
        返回：
            行业字符串；映射里显式给 None 时返回 None（模拟当日份缺该股）。
        异常：无。
        副作用：无。
        """
        if code in self._industry:
            return self._industry[code]
        return f"行业-{code}"

    def close_on(self, code: str, day: str) -> int | None:
        """返回该票当日收盘价；无价返回 None。

        功能：`last_close_cents` 首查此口。
        参数：
            code: 代码。
            day: 日期。
        返回：收盘价（分）或 None。
        异常：无。
        副作用：记一次调用。
        """
        self.calls.append(("close_on", code, day))
        return self._close.get(code)

    def bars(self, code: str, as_of: str, count: int) -> list[dict[str, Any]]:
        """返回带哨兵的日 K 序列。

        功能：验证 `build_buy_orders` 用 `config.LEFTLONG_MIN_BARS` 取数并原样转交。
        参数：
            code: 代码。
            as_of: 截止日。
            count: 根数。
        返回：单根哨兵日 K。
        异常：无。
        副作用：记一次调用。
        """
        self.calls.append(("bars", code, f"{as_of}|{count}"))
        # 缺价票连一根 K 线都没有：`last_close_cents` 退到 bars 时也必须取不到价
        if code not in self._close:
            return []
        return [{"open_cents": 1, "high_cents": 2, "low_cents": 0, "close_cents": 1}]

    def valuation(self, code: str, as_of: str) -> dict[str, Any]:
        """返回哨兵估值字典。

        功能：验证原样转交。
        参数：
            code: 代码。
            as_of: 截止日。
        返回：哨兵字典。
        异常：无。
        副作用：记一次调用。
        """
        self.calls.append(("valuation", code, as_of))
        return {"sentinel": "valuation"}

    def indicators(self, code: str, as_of: str) -> dict[str, Any]:
        """返回哨兵指标字典。

        功能：验证原样转交。
        参数：
            code: 代码。
            as_of: 截止日。
        返回：哨兵字典。
        异常：无。
        副作用：记一次调用。
        """
        self.calls.append(("indicators", code, as_of))
        return {"sentinel": "indicators"}


class FakeTrader:
    """假交易员：记录 `buy` 的入参、返回预设计划。

    功能：不涉及真实策略，只验证 `build_buy_orders` 的委托与计划透传。
    参数：
        trader_id: 账户标识。
        plans: 代码到计划的映射；缺键表示 `buy` 返回 None（拒买）。
    返回：无。
    异常：无。
    副作用：无。
    """

    def __init__(self, trader_id: str, plans: dict[str, dict[str, Any]]) -> None:
        """保存账户标识与预设计划。

        功能：记录用例给的买受结果。
        参数：
            trader_id: 账户标识。
            plans: 代码到计划字典。
        返回：无。
        异常：无。
        副作用：无。
        """
        self.trader_id = trader_id
        self._plans = plans
        self.calls: list[dict[str, Any]] = []
        # 禁买期命中集合：显式列出的代码视为「止损后 5 个交易日内」
        self._banned: set[str] = set()

    def check_ban_period(self, code: str, as_of: date) -> bool:
        """按预设集合判定禁买期。

        功能：`W269` 禁买期守卫的替身；只有 `_banned` 里列出的代码返回 True。
        参数：
            code: 6 位股票代码。
            as_of: 交易日。
        返回：
            True 表示该票仍在止损后禁买期内。
        异常：无。
        副作用：无。
        """
        return code in self._banned

    def buy(
        self,
        candidate: Candidate,
        as_of: date,
        price_cents: int,
        cash_cents: int,
        total_asset_cents: int,
        held_codes: list[str],
        *,
        holding: Holding | None = None,
        bars: list[dict[str, Any]] | None = None,
        valuation: dict[str, Any] | None = None,
        indicators: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """记录入参并返回预设计划。

        功能：把全部委托参数留痕，供用例核对透传。
        参数：见 `TraderBase.buy` 签名。
        返回：预设计划或 None。
        异常：无。
        副作用：追加一条调用记录。
        """
        self.calls.append(
            {
                "code": candidate.code,
                "as_of": as_of,
                "price_cents": price_cents,
                "cash_cents": cash_cents,
                "total_asset_cents": total_asset_cents,
                "held_codes": list(held_codes),
                "holding": holding,
                "bars": bars,
                "valuation": valuation,
                "indicators": indicators,
            }
        )
        return self._plans.get(candidate.code)


def _candidate(code: str, name: str = "测试股", reason: str = "六条过") -> Candidate:
    """构造一只候选。

    功能：给买挂单用例提供最小候选对象。
    参数：
        code: 代码。
        name: 简称。
        reason: 触发说明。
    返回：
        Candidate 实例。
    异常：无。
    副作用：无。
    """
    return Candidate(code=code, name=name, reason=reason, tier="A")


def _plan(code: str, qty: int = 1000, **extra: Any) -> dict[str, Any]:
    """构造一份成交计划（异源字面量，模拟 `plan_buy` 返回）。

    功能：给透传用例一份带多种字段的计划，验证 `plan` 原样落进 order。
    参数：
        code: 代码。
        qty: 股数。
        extra: 附加字段（如 `is_add_position`）。
    返回：
        计划字典。
    异常：无。
    副作用：无。
    """
    plan: dict[str, Any] = {
        "code": code,
        "name": "测试股",
        "qty": qty,
        "price_cents": 424,
        "cost_total_cents": 424000,
        "fee_cents": 127,
        "tax_cents": 0,
        "trade_date": "2026-12-11",
    }
    plan.update(extra)
    return plan


def _build(
    trader: FakeTrader,
    candidates: list[Candidate],
    port: FakePort,
    *,
    next_date_text: str = "2026-12-14",
    holdings: list[Holding] | None = None,
    cash_cents: int = 20000000,
    total_asset_cents: int = 20000000,
) -> list[dict[str, Any]]:
    """调 `build_buy_orders` 的固定参数封装。

    功能：各用例只关心候选/计划差异，统一封装其余入参。
    参数：
        trader: 假交易员。
        candidates: 候选列表。
        port: 假行情端口。
        next_date_text: 次日文本。
        holdings: 在手持仓。
        cash_cents: 可用现金。
        total_asset_cents: 总资产。
    返回：
        挂单列表。
    异常：无。
    副作用：无。
    """
    return build_buy_orders(
        trader,
        candidates,
        as_of=date(2026, 12, 11),
        as_of_text="2026-12-11",
        cash_cents=cash_cents,
        total_asset_cents=total_asset_cents,
        holdings=holdings or [],
        port=port,
        next_date_text=next_date_text,
        conn=None,
    )


def test_a_class_order_price_none_and_plan_passthrough() -> None:
    """D-2：A 类（right）`price_cents=None`、`plan` 原样落进 order。

    功能：
        right 账户的挂单价留空走次日开盘价；`plan` 是同一份对象原样放入，
        且 `qty` 取自 `plan`、12 键齐全、`source` 为「右交-A」。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：无。
    """
    plan = _plan("600930", qty=15700)
    trader = FakeTrader("right", {"600930": plan})
    port = FakePort({"600930": 424})
    orders = _build(trader, [_candidate("600930")], port)
    assert len(orders) == 1
    order = orders[0]
    assert order["price_cents"] is None
    assert order["deferred"] is False
    assert order["qty"] == 15700
    assert order["source"] == "右交-A"
    assert order["op_type"] == "买入"
    assert order["side"] == "买入"
    assert order["exec_date"] == "2026-12-14"
    assert order["plan"] is plan
    assert order["close_reason"] == ""
    assert order["reason"] == "六条过"


def test_b_class_order_price_is_reference() -> None:
    """B 类（rightlong/leftlong）`price_cents=参考价`（与 A 类反向对照）。

    功能：rightlong 挂单价取当日收盘价 424，不是 None。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：无。
    """
    trader = FakeTrader("rightlong", {"600930": _plan("600930")})
    port = FakePort({"600930": 424})
    orders = _build(trader, [_candidate("600930")], port)
    assert orders[0]["price_cents"] == 424
    assert orders[0]["source"] == "右长-候选"


def test_no_next_day_uses_empty_exec_date() -> None:
    """无次日行情时 `exec_date=""`，不编日期。

    功能：契约 Q-1 无次日 → 执行日空串；本函数原样透传 `next_date_text`。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：无。
    """
    trader = FakeTrader("right", {"600930": _plan("600930")})
    port = FakePort({"600930": 424})
    orders = _build(trader, [_candidate("600930")], port, next_date_text="")
    assert orders[0]["exec_date"] == ""


def test_missing_price_skips_candidate() -> None:
    """缺价候选跳过，不编价、不调 `trader.buy`。

    功能：行情端口无该票收盘价 → 该候选不挂单，且 `buy` 从未被调用。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：无。
    """
    trader = FakeTrader("right", {"600930": _plan("600930")})
    port = FakePort({})
    orders = _build(trader, [_candidate("600930")], port)
    assert orders == []
    assert trader.calls == []


def test_buy_reject_skips_candidate() -> None:
    """`trader.buy` 返回 None 的候选不挂单。

    功能：预设计划映射缺该票 → buy 返回 None → 不挂单。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：无。
    """
    trader = FakeTrader("right", {})
    port = FakePort({"600930": 424})
    orders = _build(trader, [_candidate("600930")], port)
    assert orders == []
    assert len(trader.calls) == 1


def test_delegates_all_market_args_to_buy() -> None:
    """参考价、持仓代码、bars/valuation/indicators 原样转交 `trader.buy`。

    功能：防实现少传或改传参数（如把 holding 传错、bars 根数写死）。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：无。
    """
    held = _holding = Holding(
        account_id="leftlong",
        code="600930",
        name="测试股",
        qty=1000,
        cost_total_cents=500000,
        cost_px_cents=5000,
        stop_price_cents=4900,
        buy_date="2026-11-20",
    )
    trader = FakeTrader("leftlong", {"600930": _plan("600930", is_add_position=True)})
    port = FakePort({"600930": 424})
    _build(
        trader,
        [_candidate("600930")],
        port,
        holdings=[held],
        cash_cents=12345,
        total_asset_cents=67890,
    )
    call = trader.calls[0]
    assert call["price_cents"] == 424
    assert call["cash_cents"] == 12345
    assert call["total_asset_cents"] == 67890
    assert call["held_codes"] == ["600930"]
    assert call["holding"] is held
    assert call["valuation"] == {"sentinel": "valuation"}
    assert call["indicators"] == {"sentinel": "indicators"}
    assert call["bars"] == [
        {"open_cents": 1, "high_cents": 2, "low_cents": 0, "close_cents": 1}
    ]


def test_leftlong_add_source_routing() -> None:
    """左长加仓/首仓的 `source` 分流（反向对照）。

    功能：计划带 `is_add_position=True` → 「左长-加仓」；不带 → 「左长-首仓」。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：无。
    """
    trader_add = FakeTrader(
        "leftlong", {"600930": _plan("600930", is_add_position=True)}
    )
    port = FakePort({"600930": 424})
    assert _build(trader_add, [_candidate("600930")], port)[0]["source"] == "左长-加仓"
    trader_first = FakeTrader("leftlong", {"600930": _plan("600930")})
    assert (
        _build(trader_first, [_candidate("600930")], port)[0]["source"] == "左长-首仓"
    )


def test_cash_not_decremented_between_orders() -> None:
    """多张挂单之间现金不递减（挂单是计划，不是成交）。

    功能：两只候选各自用同一份初始现金委托 `buy`，第二只拿到的现金不是扣掉第一只后的。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：无。
    """
    trader = FakeTrader("right", {"600930": _plan("600930"), "601398": _plan("601398")})
    port = FakePort({"600930": 424, "601398": 843})
    orders = _build(
        trader, [_candidate("600930"), _candidate("601398")], port, cash_cents=500000
    )
    assert len(orders) == 2
    assert [call["cash_cents"] for call in trader.calls] == [500000, 500000]
    assert [order["code"] for order in orders] == ["600930", "601398"]


# ===== W269：禁买期 + 同板块 ≤2（rightlong-fivegates-contracts.md §二/§三）=====


def _holding(code: str, account_id: str = "rightlong") -> Holding:
    """构造一笔在手持仓。

    功能：给同板块计数用例一份最小持仓对象。
    参数：
        code: 持仓代码。
        account_id: 账户标识。
    返回：
        Holding 实例。
    异常：无。
    副作用：无。
    """
    return Holding(
        account_id=account_id,
        code=code,
        name="测试股",
        qty=1000,
        cost_total_cents=500000,
        cost_px_cents=5000,
        stop_price_cents=4900,
        buy_date="2026-11-20",
    )


def test_ban_period_hit_skips_order_and_frees_sector_slot() -> None:
    """禁买期命中：该候选不挂单，且不占同板块额度（W269 §3.1）。

    功能：
        4 只候选同属「医药商业」，第 1 只在禁买期内。若禁买期在挂单前判且不占额度，
        应挂出第 2、3 只（板块上限 2）；若先占额度再判，只能挂出第 2 只。
        这是禁买期与同板块上限之间的顺序对照。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：无。
    """
    codes = ["600930", "601398", "603883", "603939"]
    plans = {code: _plan(code) for code in codes}
    trader = FakeTrader("rightlong", plans)
    trader._banned = {"600930"}
    port = FakePort({code: 424 for code in codes}, {code: "医药商业" for code in codes})
    orders = _build(trader, [_candidate(code) for code in codes], port)
    assert [order["code"] for order in orders] == ["601398", "603883"], (
        "禁买期命中不得占用同板块额度；期望挂出第 2、3 只"
    )
    assert [call["code"] for call in trader.calls] == ["601398", "603883"]


def test_sector_cap_two_per_industry() -> None:
    """同板块最多 2 只：4 只同板块候选只挂出前 2 只（W269 §2.1）。

    功能：按 `candidates` 顺序先到先得，第 3、4 只不挂单、连 `trader.buy` 都不调。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：无。
    """
    codes = ["600930", "601398", "603883", "603939"]
    plans = {code: _plan(code) for code in codes}
    trader = FakeTrader("rightlong", plans)
    port = FakePort({code: 424 for code in codes}, {code: "医药商业" for code in codes})
    orders = _build(trader, [_candidate(code) for code in codes], port)
    assert [order["code"] for order in orders] == ["600930", "601398"]
    assert [call["code"] for call in trader.calls] == ["600930", "601398"]


def test_sector_cap_counts_existing_holdings() -> None:
    """同板块占用量含在手持仓：已持 1 只同行业 → 本批只再挂 1 只（W269 §2.1）。

    功能：占用量 = 持仓同行业只数 + 本批已挂出只数，达到 2 即截止。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：无。
    """
    codes = ["600930", "601398", "603883"]
    plans = {code: _plan(code) for code in codes}
    trader = FakeTrader("rightlong", plans)
    industries: dict[str, str | None] = {code: "医药商业" for code in codes}
    industries["600036"] = "医药商业"
    port = FakePort({code: 424 for code in codes}, industries)
    orders = _build(
        trader,
        [_candidate(code) for code in codes],
        port,
        holdings=[_holding("600036")],
    )
    assert [order["code"] for order in orders] == ["600930"]
    assert [call["code"] for call in trader.calls] == ["600930"]


def test_candidate_industry_missing_skips_only_that() -> None:
    """候选行业不可判：只剔该只，其余照出（W269 §2.3）。

    功能：`industry()` 返回 None 的候选不挂单，不抛异常、不连累同批其它候选。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：无。
    """
    codes = ["600930", "601398", "603883"]
    plans = {code: _plan(code) for code in codes}
    trader = FakeTrader("rightlong", plans)
    port = FakePort(
        {code: 424 for code in codes},
        {"600930": None, "601398": "银行Ⅱ", "603883": "医药商业"},
    )
    orders = _build(trader, [_candidate(code) for code in codes], port)
    assert [order["code"] for order in orders] == ["601398", "603883"]


def test_holding_industry_missing_blocks_whole_batch() -> None:
    """持仓行业不可判：右长本批全部不挂（fail-closed，W269 §2.3）。

    功能：任一在手持仓查不到行业即无法判断已占用板块，按契约不得默认放行。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：无。
    """
    trader = FakeTrader("rightlong", {"600930": _plan("600930")})
    port = FakePort({"600930": 424}, {"600930": "医药商业", "600036": None})
    orders = _build(trader, [_candidate("600930")], port, holdings=[_holding("600036")])
    assert orders == []
    assert trader.calls == []


def test_sector_cap_only_applies_to_rightlong() -> None:
    """同板块上限只作用于右长：right / leftlong 同板块 4 只照挂（W269 §2.1 范围）。

    功能：反向对照，证明限制没有被实现成「全账户生效」。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：无。
    """
    codes = ["600930", "601398", "603883", "603939"]
    plans = {code: _plan(code) for code in codes}
    port = FakePort({code: 424 for code in codes}, {code: "医药商业" for code in codes})
    for trader_id in ("right", "leftlong"):
        trader = FakeTrader(trader_id, plans)
        orders = _build(trader, [_candidate(code) for code in codes], port)
        assert len(orders) == 4, f"{trader_id} 不应受同板块 ≤2 限制"
