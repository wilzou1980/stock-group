"""微信 txt 终稿渲染：只含三位交易员的四项，多一项即违约。

功能：
    按用户 2026-11-11 拍板的白名单渲染——每位交易员只写
    **资产总额 / 收益情况 / 持仓情况 / 次日交易计划** 四项，
    九类内容一个字都不许出现（`csv-contracts.md:189`）。

    白名单是**机器可检**的：`find_forbidden()` 逐条扫 `WECHAT_FORBIDDEN_KEYWORDS`，
    CLI 落盘后再调一次并把命中项报出来。这样「有人往微信版里加了一行筛选结果」
    这种事会在自检里暴露，而不是靠人肉 review。

    与简报的差别不只是「少了几节」：微信版是给手机屏幕看的，一条持仓必须挤在一行
    （`600941 中国移动 600 股｜含费成本 102.0306｜今收 103.51｜…`），
    所以本文件用 `｜` 分隔而不是 markdown 表格。

参数：无（模块级只有常量与纯函数）。
返回：无（无模块级状态）。
异常：
    `ValueError`: 账户数量不是 3 位时抛出（微信版必须三位齐，少一位读者会以为那位没交易）。
副作用：无（不读盘、不写盘、不连库）。

依据：`contracts/csv-contracts.md:186-193`、用户 2026-11-11 白名单拍板、
      `v1.2.md` F-08（九类禁写内容）。
"""

from __future__ import annotations

from stockgroup.report.brief import ReportModel
from stockgroup.report.model import (
    WECHAT_FORBIDDEN_KEYWORDS,
    AccountSummary,
    HoldingLine,
)
from stockgroup.report.model_build import holding_pnl
from stockgroup.report.text import close_price_text, price_text, ratio_text, yuan_text

# 中文序号：微信版按「一、二、三」分交易员，与简报的 `2.N` 不同——
# 手机上三级标题不如一个顿号省地方
CN_ORDINALS: tuple[str, ...] = ("一", "二", "三")

# 一项内容的行首标签，逐字取自用户看惯的既有 txt（`微信待推送_复盘_20261204.txt`）
LABEL_ASSET: str = "资产总额："
LABEL_PROFIT: str = "收益情况："
LABEL_HOLDING: str = "持仓情况"
LABEL_ORDERS: str = "次日交易计划"


def render_wechat(model: ReportModel) -> str:
    """把 `ReportModel` 渲染成微信 txt 终稿。

    功能：标题 + 三位交易员各四项，项与项之间不留空行（手机屏幕上空行太多要滑屏）。
        每位交易员之间空一行。

    参数：
        model: 报告输入（与简报同一份实例，保证两版同源）。

    返回：txt 全文，以换行结尾。

    异常：
        `ValueError`: 账户不是 3 位时抛出。

    副作用：无。
    """
    if len(model.accounts) != 3:
        raise ValueError(f"微信版需要 3 位交易员，收到 {len(model.accounts)} 位")
    blocks = [f"【股票投资组 · 复盘微信版 · {model.as_of}】"]
    for index, account in enumerate(model.accounts):
        ordinal = CN_ORDINALS[index] if index < len(CN_ORDINALS) else str(index + 1)
        blocks.append(_render_account(account, ordinal))
    return "\n\n".join(blocks).rstrip("\n") + "\n"


def _render_account(account: AccountSummary, ordinal: str) -> str:
    """渲染一位交易员的四项。

    功能：四项顺序固定（资产总额 → 收益情况 → 持仓情况 → 次日交易计划），
        顺序是 `spec.md` FR-121 的要求，不许换。

    参数：
        account: 该交易员摘要。
        ordinal: 中文序号（一/二/三）。

    返回：该交易员的 txt 块。

    异常：无。
    副作用：无。
    """
    lines = [
        f"{ordinal}、{account.trader_name}",
        f"{LABEL_ASSET}{yuan_text(account.total_asset_cents)} 元",
        (
            f"{LABEL_PROFIT}总盈亏 {yuan_text(account.profit_cum_cents, signed=True)} 元"
            f"（{ratio_text(account.profit_cum_pct)}%）；"
            f"当日盈亏 {yuan_text(account.profit_day_cents, signed=True)} 元"
            f"（{ratio_text(account.profit_day_pct)}%）"
        ),
        _holdings_block(account),
        _orders_block(account),
    ]
    return "\n".join(lines)


def _holdings_block(account: AccountSummary) -> str:
    """渲染「持仓情况」一段。

    功能：空仓写「持仓情况：空仓」一行；有持仓时写「持仓情况（N 只）：」再逐只一行。
        返回的是多行文本，所以本函数的返回值会被整块塞进调用方的行列表。

    参数：
        account: 该交易员摘要。

    返回：一段（可能多行）txt 文本。

    异常：无。
    副作用：无。
    """
    if not account.holdings:
        return f"{LABEL_HOLDING}：空仓"
    lines = [f"{LABEL_HOLDING}（{len(account.holdings)} 只）："]
    for item in account.holdings:
        lines.append(_holding_line(item))
    return "\n".join(lines)


def _holding_line(item: HoldingLine) -> str:
    """渲染一只持仓的单行文本。

    功能：`代码 名称 N 股｜含费成本 x｜今收 y｜浮盈/浮亏 z（p%）｜市值 w`。
        无收盘价时写 `—` 并**不再算浮盈亏**——没有价就没有浮盈，写 0 是编数。

    参数：
        item: 持仓行。

    返回：一行 txt。

    异常：无。
    副作用：无。
    """
    parts = [
        f"{item.code} {item.name} {item.qty:,} 股",
        f"含费成本 {price_text(item.cost_px_cents)}",
        f"今收 {close_price_text(item.last_cents)}",
    ]
    pnl_cents, pnl_pct = holding_pnl(item)
    if pnl_cents is None:
        parts.append("浮盈亏 无收盘价不可算")
    else:
        word = "浮盈" if pnl_cents >= 0 else "浮亏"
        parts.append(
            f"{word} {yuan_text(pnl_cents, signed=True)}（{ratio_text(pnl_pct)}%）"
        )
    parts.append(
        "市值 "
        + (
            yuan_text(item.market_value_cents)
            if item.market_value_cents is not None
            else "\u2014"
        )
    )
    return "｜".join(parts)


def _orders_block(account: AccountSummary) -> str:
    """渲染「次日交易计划」一段。

    功能：无挂单写「次日交易计划：无挂单」一行；有挂单时逐条一行。
        挂单价为 `None` 写「开盘市价」，**不写 0.00**。

    参数：
        account: 该交易员摘要。

    返回：一段（可能多行）txt 文本。

    异常：无。
    副作用：无。
    """
    if not account.orders:
        return f"{LABEL_ORDERS}：无挂单"
    lines = [f"{LABEL_ORDERS}："]
    for item in account.orders:
        price = "开盘市价" if item.price_cents is None else price_text(item.price_cents)
        trigger = item.reason or item.source
        reason = item.close_reason or "\u2014"
        name = item.name or "\u2014"
        qty = f"{item.qty:,} 股" if item.qty > 0 else "\u2014"
        lines.append(
            f"{item.side}（{item.op_type}）{item.code} {name} {qty} @{price}｜"
            f"触发：{trigger}｜清仓原因：{reason}"
        )
    return "\n".join(lines)


def find_forbidden(text: str) -> list[str]:
    """扫出文本里出现的九类禁写关键词。

    功能：逐条比对 `WECHAT_FORBIDDEN_KEYWORDS`，返回命中的关键词。
        微信版渲染完立刻扫一遍；CLI 落盘后再扫一遍同一份文本（双保险）。

    参数：
        text: 待检文本。

    返回：命中的关键词列表；全不命中返回空列表。

    异常：无。
    副作用：无。
    """
    return [keyword for keyword in WECHAT_FORBIDDEN_KEYWORDS if keyword in text]


# 本模块对外导出的名字
__all__ = ["find_forbidden", "render_wechat"]
