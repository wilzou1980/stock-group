"""交易员禁买期契约：账户口径、as_of 边界、止盈不触发、返回值类型、未绑定连接。

功能：守住 trader-contracts.md §2.4.1（:136-175）的明文规定。
      这一组用例覆盖的是「止损后 5 个交易日内不得再买同一只」的入口闸门，
      算错方向会直接放进违规买入，属风险最高的条款之一。
参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：每个用例用 SQLite 内存库，不落盘、不碰 data/stockgroup.db。

契约行号索引（本文件所有「契约 :NNN」均指
specs/001-stockgroup-pipeline/contracts/trader-contracts.md，578 行版，
md5 0ea171ead0f1d66d75dabf21278e9f27）：
  :176-186  §2.4 check_ban_period 签名与规则；:186 同时含「止盈不进禁买期」
  :189      验收例子：止损日 2026-12-01（周二）→ 12-01/02/03/04/07 禁买、12-08 可买
  :190      若最近一次是 op_type='止盈'，则不禁买
  :196-198  §2.4.1 说明原 §2.4 缺「连接从哪来、交易日历从哪来」，已补口
  :200-205  ① 连接来源 self.conn，未绑定必须抛 AttributeError
  :210-219  ② 交易日历取 bar 表 DISTINCT trade_date；止损日 max(trade_date) 且带 <= :as_of
  :220      账户口径 account_id = self.trader_id
  :223-229  ③ as_of 无 bar 不报错；返回值必须是 bool 字面量
data-model.md:188  op_type 三值不对称是故意的：只有「止损」触发禁买期
"""

from __future__ import annotations

from datetime import date

import pytest
from _trader_helpers import PLUGIN_CLASSES, build_ban_db  # type: ignore[import-not-found]  # 同目录测试模块，无包结构

from stockgroup.traders.rightlong import RightLongTrader

# 逐日判定用例：止损日 2026-12-01，离场日计第 1 日，D6 = 2026-12-08 解禁。
# 2026-12-05/06 是周末休市，故 D5 落在 2026-12-07（周一）。
BAN_CASES: tuple[tuple[str, bool], ...] = (
    ("2026-12-01", True),  # 离场当日即 D1，禁买
    ("2026-12-02", True),  # D2
    ("2026-12-03", True),  # D3
    ("2026-12-04", True),  # D4
    ("2026-12-07", True),  # D5（前一交易日 12-04 之后的第一个交易日）
    ("2026-12-08", False),  # D6，解禁
    ("2026-12-09", False),
    ("2026-12-10", False),
)

# 契约例子经勘误后的禁买日集合，必须与上面的规则逐日一致
CONTRACT_EXAMPLE_BANNED: frozenset[str] = frozenset(
    {"2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07"}
)


def _ban(trader: RightLongTrader, code: str, as_of: str) -> bool:
    """按契约签名调用一次禁买判定。

    功能：统一把字符串日期转成 date，并强制检查返回值必须是 bool。
    参数：
        trader: 已绑定 conn 的被测实例。
        code: 股票代码。
        as_of: 交易日字符串。
    返回：
        True 表示禁买。
    异常：
        TypeError: 返回值不是 bool 时抛出（契约 :229）。
    副作用：无。
    """
    result = trader.check_ban_period(code, date.fromisoformat(as_of))
    if not isinstance(result, bool):
        raise TypeError(
            f"check_ban_period 必须返回 bool 字面量，收到 {type(result).__name__}（契约 :229）"
        )
    return result


def test_ban_period_uses_trader_id_as_account_id() -> None:
    """禁买期只查本交易员账户，契约 :220 规定 account_id = self.trader_id。

    功能：止损记录挂在 rightlong 名下时，rightlong 实例必须判禁买，
          而 leftlong / right 实例判不禁买——否则会把别的账户的止损算到自己头上。
    参数：无。
    返回：无。
    异常：口径写错时断言失败。
    副作用：仅内存库。
    """
    conn = build_ban_db("止损", account_id="rightlong")
    try:
        results: dict[str, bool] = {}
        for cls in PLUGIN_CLASSES:
            trader = cls()
            trader.conn = conn
            results[trader.trader_id] = trader.check_ban_period(
                "600036", date(2026, 12, 2)
            )
        assert results["rightlong"] is True, (
            f"止损记录挂在 rightlong 名下，2026-12-02 应判禁买，实得 {results['rightlong']}"
            "（契约 :220 account_id = self.trader_id）"
        )
        assert results["leftlong"] is False, (
            f"leftlong 无止损记录，不得被 rightlong 的止损牵连，实得 {results['leftlong']}"
        )
        assert results["right"] is False, (
            f"right 无止损记录，不得被判禁买，实得 {results['right']}"
        )
    finally:
        conn.close()


@pytest.mark.parametrize(("as_of", "expected_banned"), BAN_CASES)
def test_ban_period_after_stop_loss(as_of: str, expected_banned: bool) -> None:
    """止损后 5 个交易日内禁买，第 6 个交易日起可买，契约 :186、:189。

    功能：逐日校验禁买判定，覆盖离场当日、第 5 日与解禁日三个边界。
    参数：
        as_of: 待判定的交易日。
        expected_banned: 期望是否禁买。
    返回：无。
    异常：判定结果与期望不符即断言失败。
    副作用：仅内存库。
    """
    conn = build_ban_db("止损", account_id="rightlong")
    try:
        trader = RightLongTrader()
        trader.conn = conn
        actual = _ban(trader, "600036", as_of)
        assert actual is expected_banned, (
            f"止损日 2026-12-01，{as_of} 的禁买判定应为 {expected_banned}，实得 {actual}"
            "（契约 :186 离场日计第 1 日、第 6 日可买；:189 给出 12-01→12-08 的正向例子）"
        )
    finally:
        conn.close()


def test_contract_example_matches_trading_day_rule() -> None:
    """契约例子与契约规则必须一致，本条把「两者相等」正向钉死。

    功能：契约 :189 已按 2026-12 真实日历给出正向例子「止损日 2026-12-01（周二），
          则 12-01/02/03/04/07 禁买（5 个交易日）、12-08 可买（第 6 日）」；
          :194 明令旧例子（12-02/03/04/05/08 禁买、12-09 可买）作废、任何测试
          不得引用。本条断言契约例子的禁买日集合恰好等于按交易日数规则推出的
          集合，任一侧被改动即失败。
    参数：无。
    返回：无。
    异常：两侧集合不等即断言失败。
    副作用：无。
    """
    rule_banned = {day for day, banned in BAN_CASES if banned}
    assert set(CONTRACT_EXAMPLE_BANNED) == rule_banned, (
        "契约例子与交易日规则不一致："
        f"例子多出 {sorted(set(CONTRACT_EXAMPLE_BANNED) - rule_banned)}，"
        f"规则多出 {sorted(rule_banned - set(CONTRACT_EXAMPLE_BANNED))}"
    )
    assert "2026-12-05" not in rule_banned, (
        "2026-12-05 是周六休市，不应出现在禁买日集合中"
    )
    assert "2026-12-07" in rule_banned, "按交易日规则 12-07 是 D5，应在禁买期内"


def test_ban_period_only_affects_the_stopped_code() -> None:
    """禁买期只对止损的那只票生效，不牵连其它代码。

    功能：防止实现把禁买做成账户级或全市场级。
    参数：无。
    返回：无。
    异常：其它代码被判禁买时断言失败。
    副作用：仅内存库。
    """
    conn = build_ban_db("止损", account_id="rightlong")
    try:
        trader = RightLongTrader()
        trader.conn = conn
        assert _ban(trader, "600036", "2026-12-02") is True, "600036 在禁买期内"
        assert _ban(trader, "000001", "2026-12-02") is False, (
            "000001 未止损，不应被 600036 的禁买期牵连"
        )
    finally:
        conn.close()


def test_ban_period_expires_after_window() -> None:
    """久远之前的止损不再产生禁买。

    功能：防止实现把「最近一次止损」判成「任意一次止损」。
    参数：无。
    返回：无。
    异常：一个月后仍禁买即断言失败。
    副作用：仅内存库。
    """
    conn = build_ban_db("止损", account_id="rightlong")
    try:
        trader = RightLongTrader()
        trader.conn = conn
        assert _ban(trader, "600036", "2027-01-15") is False, (
            "2027-01-15 距 12-01 已远超 5 个交易日，不应禁买"
        )
    finally:
        conn.close()


def test_ban_period_ignores_stop_loss_after_as_of() -> None:
    """止损日必须带 trade_date <= as_of，契约 :219。

    功能：回放到 2026-11-30 时库里有 12-01 的止损记录，该记录属于「未来」，
          不得算进当日判定，应返回 False。
    参数：无。
    返回：无。
    异常：实现漏掉 trade_date <= :as_of 时断言失败。
    副作用：仅内存库。
    """
    conn = build_ban_db("止损", account_id="rightlong")
    try:
        trader = RightLongTrader()
        trader.conn = conn
        actual = _ban(trader, "600036", "2026-11-30")
        assert actual is False, (
            f"2026-11-30 早于止损日 2026-12-01，应判不禁买，实得 {actual}"
            "（契约 :219 必须带 trade_date <= :as_of，否则会把未来算进来）"
        )
    finally:
        conn.close()


def test_ban_period_take_profit_does_not_trigger_ban() -> None:
    """止盈不进禁买期，契约 :186、:190、data-model.md:188。

    功能：最近一次离场是 op_type='止盈' 时，同一代码不得被判禁买。
    参数：无。
    返回：无。
    异常：实现把止盈也算进禁买期时断言失败。
    副作用：仅内存库。
    """
    conn = build_ban_db("止盈", account_id="rightlong")
    try:
        trader = RightLongTrader()
        trader.conn = conn
        for day_text in ("2026-12-01", "2026-12-02", "2026-12-04", "2026-12-07"):
            assert _ban(trader, "600036", day_text) is False, (
                f"最近一次离场是止盈，{day_text} 不得判禁买"
                "（契约 :186「止盈不进禁买期」、:190 验收「最近一次是 op_type='止盈' 则不禁买」；data-model.md:188 op_type 三值不对称是故意的）"
            )
    finally:
        conn.close()


def test_ban_period_returns_bool_literal() -> None:
    """返回值必须是 bool 字面量，契约 :229。

    功能：拦 int / None / 可 truthy 对象；报告层与门禁会按 is True 判定。
    参数：无。
    返回：无。
    异常：返回非 bool 时断言失败。
    副作用：仅内存库。
    """
    conn = build_ban_db("止损", account_id="rightlong")
    try:
        trader = RightLongTrader()
        trader.conn = conn
        for day in (date(2026, 12, 1), date(2026, 12, 8)):
            result = trader.check_ban_period("600036", day)
            assert isinstance(result, bool), (
                f"check_ban_period 必须返回 bool 字面量，收到 {type(result).__name__}（契约 :229）"
            )
    finally:
        conn.close()


def test_ban_period_unbound_conn_raises_attribute_error() -> None:
    """未绑定 self.conn 时必须抛 AttributeError，契约 :200-205（§2.4.1①）。

    功能：不许静默返回 True/False——吞掉会变成「静默不禁买」，属违规买入的风险方向。
    参数：无。
    返回：无。
    异常：不抛 AttributeError（例如返回 False）时断言失败。
    副作用：无。
    """
    trader = RightLongTrader()
    with pytest.raises(AttributeError):
        trader.check_ban_period("600036", date(2026, 12, 2))
