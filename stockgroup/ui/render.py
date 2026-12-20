"""页面渲染：把只读快照渲染成三页 HTML（服务端拼接，无模板引擎）。

功能：提供 render_page(snapshot, route) 与 render_run_status(...)，
      输出整页 HTML 与 /api 的 JSON 文本。
参数：见各函数。
返回：见各函数（均为 str）。
异常：render_page 对未知 route 抛 KeyError。
副作用：无（纯函数，不读盘、不写盘）。

设计约束：
  · 样式全部走 /static 下的既有设计资产（tokens.css / prototypes/app.css），
    页内不内联任何十六进制颜色，满足需求 C-03。
  · 所有数字来自 snapshot，拿不到就渲染空态；本模块不出现任何写死的业务数值。
  · 三个页面的骨架照抄原型 v3.0 的 `.app > .rail + .main` 布局与区块编号。

依据：`docs/设计/UI设计方案_20261205.md`；
      `docs/设计/prototypes/00-首页.html` / `01-交易情况.html` / `02-异常与待办.html`。
"""

from __future__ import annotations

import html
import json
from collections.abc import Sequence
from typing import Any

from stockgroup import config

# 导航三项：顺序与原型一致，第四项「各 Bot 工作情况页」用户尚未要求落地，故只放三项
NAV_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("01", "/", "首页"),
    ("02", "/trading", "交易情况"),
    ("03", "/issues", "异常与待办"),
)


def esc(value: Any) -> str:
    """HTML 转义，所有插入页面的外部文本都过这一层。

    功能：把任意值转成转义后的字符串；None 显式渲染成空态占位「—」。
    参数：
        value: 任意要上页面的值。
    返回：
        转义后的 str；None 返回破折号占位符。
    异常：无。
    副作用：无（纯函数）。
    """
    if value is None:
        return "—"
    return html.escape(str(value), quote=True)


def money(cents: int | None) -> str:
    """整数分换算成带千分位的两位小数元金额。

    功能：全程整数运算，不经 float，避免金额显示出现 199999.99 这类误差。
    参数：
        cents: 整数分金额，None 表示无数据。
    返回：
        形如 "200,000.00" 的字符串；None 返回「—」。
    异常：
        TypeError: 入参既非 int 也非 None 时抛出。
    副作用：无（纯函数）。
    """
    if cents is None:
        return "—"
    if not isinstance(cents, int):
        raise TypeError(f"分金额必须是 int，收到 {type(cents).__name__}")
    sign = "-" if cents < 0 else ""
    whole, frac = divmod(abs(cents), 100)
    return f"{sign}{whole:,}.{frac:02d}"


def _thousands(n: int | None) -> str:
    """整数加千分位。

    功能：只数、行数等大整数显示用。
    参数：
        n: 整数，None 表示无数据。
    返回：
        形如 "2,907,003" 的字符串；None 返回「—」。
    异常：无。
    副作用：无（纯函数）。
    """
    return "—" if n is None else f"{n:,}"


def _badge(kind: str, text: str) -> str:
    """渲染一枚徽标。

    功能：统一徽标结构，kind 对应 app.css 里的 .badge--<kind>。
    参数：
        kind: 徽标语义，如 "full"/"lite"/"none"/"live"/"fail"。
        text: 徽标文字（会转义）。
    返回：
        徽标 HTML 片段。
    异常：无。
    副作用：无（纯函数）。
    """
    return f'<span class="badge badge--{kind}">{esc(text)}</span>'


def _empty(strong: str, body: str) -> str:
    """渲染轻量空态块（.empty）。

    功能：用于「此处本应有数据、但确实没有」的位置，带粗体结论与一行说明。
    参数：
        strong: 粗体结论短语。
        body: 说明文字（允许已含 HTML 片段，调用方需自行转义外部值）。
    返回：
        .empty 块 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    return (
        '<div class="empty">'
        f"<strong>{esc(strong)}</strong>\n{body}"
        "</div>"
    )


def _empty_state(title: str, body: str, sql: str) -> str:
    """渲染完整空态块（.empty-state）。

    功能：用于区块级「数据未接入」占位，含标题、说明与可复现的取数条件。
    参数：
        title: 空态标题。
        body: 说明文字。
        sql: 说明「本该查什么却查到空」的一行条件，作可追溯证据。
    返回：
        .empty-state 块 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    return (
        '<div class="empty-state">'
        f'<div class="empty-state__title">{esc(title)}</div>'
        f'<p class="empty-state__body">{body}</p>'
        f'<p class="empty-state__sql">{esc(sql)}</p>'
        "</div>"
    )


def _section_head(num: str, title: str, note: str) -> str:
    """渲染区块标题行。

    功能：统一「编号 + 标题 + 右侧说明」三段结构。
    参数：
        num: 区块编号，如 "01"。
        title: 区块标题。
        note: 右侧一行说明。
    返回：
        区块标题 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    return (
        '<div class="section__head">'
        f'<h2 class="section__title"><span class="section__num">{esc(num)}</span>{esc(title)}</h2>'
        f'<span class="section__note">{esc(note)}</span>'
        "</div>"
    )


def _rail(current: str) -> str:
    """渲染左侧导航。

    功能：三项导航，当前页恰好一个 aria-current="page"。
    参数：
        current: 当前路由，如 "/"、"/trading"、"/issues"。
    返回：
        nav.rail 的 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    links = []
    for idx, href, label in NAV_ITEMS:
        aria = ' aria-current="page"' if href == current else ""
        links.append(
            f'<a class="rail__link" href="{esc(href)}"{aria}>'
            f'<span class="rail__idx">{esc(idx)}</span>{esc(label)}</a>'
        )
    return (
        '<nav class="rail" aria-label="主导航">'
        '<div class="rail__brand">'
        '<span class="rail__mark">stockgroup</span>'
        '<span class="rail__sub">A 股每日复盘</span>'
        "</div>"
        f'<div class="rail__nav">{"".join(links)}</div>'
        '<div class="rail__foot">本机看板 · 默认只读<br>127.0.0.1</div>'
        "</nav>"
    )


def _run_dialog() -> str:
    """渲染「启动复盘」弹窗的静态骨架（无数据、无内联脚本）。

    功能：需求 §一③ 的四项要求落在这份骨架上——
          ① 八个阶段以人话描述列出（文案见 /static/run-panel.js 的 STEPS）；
          ② 顶部一条总进度条（第 x / 7 阶段 + 百分比）；
          ③ 失败只显示一句人话原因，不暴露堆栈与文件名；
          ④ 运行中关闭要二次确认，并另有「终止并回滚」按钮。
          进度与状态全部由 /static/run-panel.js 从 /api/run-status 填，
          这里只写结构与中性文案，不含任何示例数字。
    参数：无。
    返回：
        `<dialog>` 的 HTML 片段。
    异常：无。
    副作用：无（纯函数）。
    """
    return (
        '<dialog class="modal" id="runDialog" aria-labelledby="runDlgTitle" '
        'aria-describedby="runDlgDesc">\n'
        '  <div class="modal__head">\n'
        '    <h2 class="modal__title" id="runDlgTitle">启动最新交易日复盘 · '
        '<span id="dlgStateLabel">未运行</span></h2>\n'
        '    <button type="button" class="modal__close" aria-label="关闭弹窗" '
        'data-close-dialog>×</button>\n'
        "  </div>\n"
        '  <div class="modal__body">\n'
        '    <p class="modal__dek" id="runDlgDesc">复盘会按顺序跑完 8 个阶段，'
        "进度在这里逐段亮起。运行中可以关掉弹窗让它在后台继续，"
        "也可以选择终止本次运行，回到点击启动之前的状态。</p>\n"
        '    <div class="run-notice" id="runNotice" role="status" hidden>\n'
        '      <div class="run-notice__title" id="runNoticeTitle"></div>\n'
        '      <div class="run-notice__body" id="runNoticeBody"></div>\n'
        "    </div>\n"
        '    <div class="progress" id="progressWrap" hidden>\n'
        '      <div class="progress__meta">\n'
        '        <span id="progressText">第 0 / 8 阶段</span>\n'
        '        <span class="num" id="progressPct">0%</span>\n'
        "      </div>\n"
        '      <div class="progress__track" role="progressbar" id="progressBar" '
        'aria-label="复盘总进度" aria-valuemin="0" aria-valuemax="8" aria-valuenow="0">\n'
        '        <span class="progress__bar" id="progressFill"></span>\n'
        "      </div>\n"
        "    </div>\n"
        '    <div id="runLoading" class="run-loading" role="status" hidden>\n'
        '      <span class="run-loading__spin" aria-hidden="true"></span>\n'
        "      <span>正在读取复盘进度…</span>\n"
        "    </div>\n"
        # 状态变化播报（视觉隐藏）：只为读屏软件，不重复朗读阶段列表
        '    <span class="sr-only" id="runAnnounce" role="status" aria-live="polite"></span>\n'
        '    <div class="steps" id="stepList" role="list"></div>\n'
        '    <div class="run-error" id="runError" role="alert" hidden>\n'
        '      <div class="run-error__title" id="runErrorTitle"></div>\n'
        '      <p class="run-error__body" id="runErrorText"></p>\n'
        "    </div>\n"
        '    <div class="modal__confirm" id="closeConfirm" role="alertdialog" '
        'aria-labelledby="closeConfirmQ" hidden>\n'
        '      <p class="modal__confirm-q" id="closeConfirmQ">'
        "终止本次复盘？将回滚今天的所有操作。</p>\n"
        '      <div class="modal__confirm-actions">\n'
        '        <button type="button" class="btn btn--ghost" id="confirmStay">'
        "继续运行</button>\n"
        '        <button type="button" class="btn btn--danger" id="confirmClose">'
        "终止并回滚</button>\n"
        "      </div>\n"
        "    </div>\n"
        "  </div>\n"
        '  <div class="modal__foot">\n'
        '    <button type="button" class="btn btn--danger" id="abortBtn" hidden>'
        "终止并回滚</button>\n"
        '    <button type="button" class="btn btn--primary" id="launchInDlg">'
        "启动复盘</button>\n"
        '    <button type="button" class="btn btn--ghost" data-close-dialog>'
        "关闭</button>\n"
        "  </div>\n"
        "</dialog>\n"
    )


def _shell(route: str, title: str, topbar_meta: str, body: str) -> str:
    """套上整页骨架（跳过链接 + 导航 + 顶栏 + 正文 + 启动复盘弹窗）。

    功能：三页共用的外层结构，保证无障碍入口与导航一致。
          弹窗骨架与 /static/run-panel.js 放三页都有，供首页按钮与后续扩展复用。
    参数：
        route: 当前路由，供导航高亮。
        title: 页面标题（同时用于 <title> 与顶栏）。
        topbar_meta: 顶栏右侧徽标区 HTML。
        body: 正文 HTML。
    返回：
        整页 HTML 字符串。
    异常：无。
    副作用：无（纯函数）。
    """
    return (
        "<!doctype html>\n"
        '<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{esc(title)} · stockgroup</title>\n"
        '<link rel="stylesheet" href="/static/tokens.css">\n'
        '<link rel="stylesheet" href="/static/prototypes/app.css">\n'
        '<link rel="stylesheet" href="/static/page-fixes.css">\n'
        '<script src="/static/run-panel.js" defer></script>\n'
        "</head>\n<body>\n"
        '<a class="skip-link" href="#main">跳到主要内容</a>\n'
        '<div class="app">\n'
        f"{_rail(route)}\n"
        '<div class="main">\n'
        '<header class="topbar">'
        f'<span class="topbar__title">{esc(title)}</span>'
        f'<div class="topbar__meta">{topbar_meta}</div>'
        "</header>\n"
        '<main class="page" id="main">\n'
        f"{body}\n"
        "</main>\n</div>\n</div>\n"
        f"{_run_dialog()}"
        "</body>\n</html>\n"
    )


def _lag_notice(snap: dict[str, Any], meta: dict[str, Any]) -> str:
    """渲染「采集层最新日」与「库中数据日」不一致的提示。

    功能：两者同日时返回空串；不同日时给出提示，写明两边各自是哪天、
          差几天、以及为什么看板仍以库中数据日为准。
          依据：2026-12-11 实测 meta.last_day=2026-12-11，而 bar 表最新
          交易日只有 2026-12-09（差 2 天）——采集层已交付 12-11 的行情快照，
          尚未灌进库。这不是错误，是两层交付节奏不同，必须让人看见，不能藏。
    参数：
        snap: collect_snapshot() 的快照字典。
        meta: trade_data/meta.json 解析后的字典。
    返回：
        notice HTML 或空串。
    异常：无。
    副作用：无（纯函数）。
    """
    last_day = meta.get("last_day")
    if not isinstance(last_day, str) or not last_day:
        return ""
    if snap["as_of_source"] != "bar" or last_day == snap["as_of"]:
        return ""
    return (
        '<div class="notice notice--warn" role="status">'
        '<span class="notice__tag">日期不一致</span>'
        "<span>采集层 <span class=\"num\">meta.last_day</span> 已是 "
        f'<span class="num">{esc(last_day)}</span>，而库中 <span class="num">bar</span> '
        f'最新交易日是 <span class="num">{esc(snap["as_of"])}</span>，'
        "两者不同步。本看板所有行情数字一律以库中数据日为准，"
        "不拿采集层日期顶替，也不做跨日拼接。</span></div>"
    )


def _footline(items: Sequence[str]) -> str:
    """渲染页脚两段说明。

    功能：把「数据来源」与「口径依据」分行呈现。
    参数：
        items: 一到两段说明文字（可含已转义 HTML）。
    返回：
        footer.pagefoot HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    spans = "".join(f"<span>{t}</span>" for t in items)
    return f'<footer class="pagefoot">{spans}</footer>'


def _as_of_note(snap: dict[str, Any]) -> str:
    """渲染「数据日从哪来」的口径说明，供页脚使用。

    功能：把数据日的来源如实写出来。用户 2026-12-12 拍板看板默认显示 12-09，
          即 bar 最新交易日；因此数据日不再是服务器时钟，必须让人看得出它哪天到哪天。
          读不到 bar 时说明回退到服务器当日的原因，不静默换成今天。
    参数：
        snap: collect_snapshot() 的快照字典。
    返回：
        页脚第二段文字（已转义）。
    异常：无。
    副作用：无（纯函数）。
    """
    if snap["as_of_source"] == "bar":
        return (
            f'数据日 <span class="num">{esc(snap["as_of"])}</span>'
            '＝ <span class="num">bar</span> 表最新交易日（个股日 K，非服务器当日）。'
            '所有数字可追溯到 SQLite 或磁盘产物；拿不到即空态。'
        )
    return (
        f'数据日 <span class="num">{esc(snap["as_of"])}</span> 为回退值：'
        f'{esc(snap["as_of_error"] or "读不到 bar 最新交易日")}。'
        "所有数字可追溯到 SQLite 或磁盘产物；拿不到即空态。"
    )


# ============ 首页 ============


def _run_state_badge(state: str) -> tuple[str, str]:
    """把进度状态映射成徽标种类与中文标签。

    功能：「未运行」用 idle（待启动），不是 none（无数据/不适用）——两者语义不同，
          idle 定义补在 stockgroup/ui/static/page-fixes.css。
    参数：
        state: read_run_progress() 的 state。
    返回：
        (徽标种类, 中文标签)；未知状态原样回显并归到 none。
    异常：无。
    副作用：无（纯函数）。
    """
    badge_map = {
        "NOT_STARTED": ("idle", "未运行"),
        "RUNNING": ("live", "运行中"),
        "SUCCESS": ("full", "已完成"),
        "FAILED": ("fail", "已失败"),
        "STALLED": ("lite", "疑似中断"),
        "MALFORMED": ("fail", "进度文件异常"),
        # 需求 §一④：用户在弹窗里「终止并回滚」后，进度文件已随产物一起还原，
        # 靠 server 的内存标记报出 ABORTED，页面须如实显示「已终止」而非「未运行」。
        "ABORTED": ("none", "已终止"),
    }
    return badge_map.get(state, ("none", state))


def _metric_card(label: str, value: str, foot: str) -> str:
    """渲染一个指标卡（标签 / 数值 / 口径脚注）。

    功能：首页 01 区块的四个指标卡结构一致，抽出来避免各处手抄 `.metric`
          结构走样；脚注一律写字段名或表名，保证每个数字可追溯。
    参数：
        label: 指标名。
        value: 已渲染好的数值 HTML（可含 `<span class="num">`）。
        foot: 口径来源说明（纯文本，函数内转义）。
    返回：
        `div.metric` 的 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    return (
        '<div class="metric">'
        f'<div class="metric__label">{esc(label)}</div>'
        f'<div class="metric__value">{value}</div>'
        f'<div class="metric__foot">{esc(foot)}</div>'
        "</div>"
    )


def _launch_dock() -> str:
    """渲染固定在视口右下角的单个「启动最新交易日复盘」按钮（需求 §一②，W137 收紧）。

    功能：只输出一个按钮 + 定位容器，**不含任何说明文字**：
          用户 2026-12-20 否决了首版的悬浮卡片——容器不再有背景、圆角、边框、
          阴影与内边距，也不再挂「等价命令 / 数据日」两行旁注。定位与尺寸全部
          由 page-fixes.css 的 `.launch-dock`（`position: fixed`，距右/距下 24px）
          与 `.launch-dock__btn`（`min-height: var(--target-min)`，可点目标 ≥44px）承担。
    参数：无。
    返回：
        `div.launch-dock` 包一个 `button#run-launch` 的 HTML（无旁注节点）。
    异常：无。
    副作用：无（纯函数）。
    """
    return (
        '<div class="launch-dock">'
        '<button type="button" class="btn btn--primary launch-dock__btn" '
        'id="run-launch">启动最新交易日复盘</button>'
        "</div>"
    )


def _delivery_block(snap: dict[str, Any]) -> str:
    """渲染首页 01 区块「最新行情层交付」：四个可追溯的数字。

    功能：最新交易日 / 全池标的 / 可交易池 / 日 K 行数，逐个写明来源；
          任一读不到就显示「—」并在脚注写原因，绝不用采集层口径顶替池口径。
    参数：
        snap: collect_snapshot() 的快照字典（含 ui_data.pools）。
    返回：
        指标组 HTML（含 meta 与 bar 日期不一致的提示）。
    异常：无。
    副作用：无（纯函数）。
    """
    ui = _ui_data(snap)
    pools = ui.get("pools") or {}
    bar = snap["bar"]
    meta = snap["trade_meta"]
    meta_ok = bool(meta["ok"] and meta["meta"])
    meta_obj = meta["meta"] if meta_ok else {}

    # 日 K 行数只认 bar 表 kind='daily' 的真实行数；读不到就给「—」，不猜
    daily_rows: int | None = None
    if bar["ok"]:
        info = bar["kinds"].get("daily")
        daily_rows = int(info["rows"]) if info else None

    stock_value = _thousands(meta_obj.get("stocks")) if meta_ok else "—"
    if pools.get("ok") and pools.get("tradable"):
        tradable_value = _thousands(pools["tradable"])
        tradable_foot = "tradable_pool 表行数"
    else:
        tradable_value = "—"
        tradable_foot = "tradable_pool 表 0 行，池未落库"
    rows_value = _thousands(daily_rows) if daily_rows is not None else "—"

    cards = (
        _metric_card("最新交易日", f'<span class="num">{esc(snap["as_of"])}</span>',
                     "bar 表 daily 最新 trade_date")
        + _metric_card("全池标的", stock_value, "meta.stocks（行情层交付口径）")
        + _metric_card("可交易池", tradable_value, tradable_foot)
        + _metric_card("日 K 行数", rows_value, "bar 表 kind='daily' 行数")
    )
    return f'<div class="metrics">{cards}</div>' + _lag_notice(snap, meta_obj)


def _trader_title(account_id: str, trader: Any) -> str:
    """取交易员的中文显示名。

    功能：块标题必须是人名而不是账户 id：先查 `config.ACCOUNT_TRADER_NAMES`，
          再退 account 表的 trader 列，最后才退账户 id（保证标题永不为空）。
    参数：
        account_id: account 表主键（如 "leftlong"）。
        trader: account.trader 列原值，可能为空或 None。
    返回：
        交易员显示名。
    异常：无。
    副作用：无（纯函数）。
    """
    named = config.ACCOUNT_TRADER_NAMES.get(account_id)
    if named:
        return str(named)
    text = str(trader or "").strip()
    return text or account_id


def _trader_block(
    account_id: str,
    trader: Any,
    cash_cents: int | None,
    rows: Sequence[dict[str, Any]],
) -> str:
    """渲染一位交易员的「持仓情况」块：三个指标 + 该交易员的持仓明细。

    功能：按用户 2026-12-20 口径，一位交易员一块——顶部只放
          「资产总额 / 持仓总额 / 现金」三个数，下面跟 7 列明细
          （代码/名称/股数/成本价/现价/市值/浮盈亏）。
          资产总额 = account.cash_cents + 该账户所有持仓市值之和；
          任一持仓当日无收盘价（last_cents 为 None）时，持仓总额与资产总额
          一律显示「—」并在块内注明原因，绝不拿 0 或成本价顶替。
          空仓的交易员同样渲染这一块，明细处写「空仓」。
    参数：
        account_id: account 表主键，用于 data-account 标记。
        trader: account.trader 列原值（标题兜底用）。
        cash_cents: 该账户现金（整数分），None 表示读不到。
        rows: 该账户的 holding 明细行（sources.read_holdings_detail 的 rows 子集）。
    返回：
        `article.trader-block` 的 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    missing_price = any(row.get("last_cents") is None for row in rows)
    market_sum = sum(int(row.get("market_value_cents") or 0) for row in rows)
    if missing_price or cash_cents is None:
        total_text = "—"
        market_text = "—" if missing_price else money(market_sum)
    else:
        market_text = money(market_sum)
        total_text = money(int(cash_cents) + market_sum)
    cash_text = money(cash_cents)

    metrics = (
        '<div class="metrics metrics--trio">'
        + _metric_card(
            "资产总额",
            total_text if total_text == "—" else f'<span class="num">{total_text}</span>',
            "account.cash_cents + 持仓市值",
        )
        + _metric_card(
            "持仓总额",
            market_text if market_text == "—" else f'<span class="num">{market_text}</span>',
            "Σ holding 市值（数量×当日收盘价）",
        )
        + _metric_card(
            "现金",
            cash_text if cash_text == "—" else f'<span class="num">{cash_text}</span>',
            "account.cash_cents",
        )
        + "</div>"
    )

    if missing_price:
        warn = (
            '<p class="trader-block__warn" role="status">'
            "缺当日收盘价，资产总额与持仓总额暂不计算</p>"
        )
    else:
        warn = ""

    if rows:
        body_rows = [
            "<tr>"
            f'<td class="is-mono">{esc(row.get("code"))}</td>'
            f'<td>{esc(row.get("name"))}</td>'
            f'<td class="is-num">{_thousands(row.get("qty"))}</td>'
            f'<td class="is-num">{money(row.get("cost_px_cents"))}</td>'
            f'<td class="is-num">{money(row.get("last_cents"))}</td>'
            f'<td class="is-num">{money(row.get("market_value_cents"))}</td>'
            + _cell_num(row.get("profit_cents"), sign_color=True)
            + "</tr>"
            for row in rows
        ]
        detail = _data_table(
            "来源：holding × bar 当日收盘价 · 浮盈亏＝(现价−成本价)×股数",
            ("代码", "名称", "股数", "成本价", "现价", "市值", "浮盈亏"),
            body_rows,
            numeric_cols=(2, 3, 4, 5, 6),
        )
    else:
        detail = '<p class="trader-block__empty">空仓</p>'

    return (
        f'<article class="trader-block" data-account="{esc(account_id)}">'
        f'<h3 class="trader-block__title">{esc(_trader_title(account_id, trader))}</h3>'
        + metrics
        + warn
        + detail
        + "</article>"
    )


def _holdings_section(snap: dict[str, Any]) -> str:
    """渲染首页 02 区块「持仓情况」：一位交易员一块，读到什么画什么。

    功能：以 account 表为块清单（三行就是三块），把 holding 明细按 account_id
          分组落到各自的块里；现金取 account.cash_cents。account 表本身读不到
          时退回区块级空态，不画示例持仓（设计方案 §1A.7）。
    参数：
        snap: collect_snapshot() 的快照字典（含 ui_data.holdings / ui_data.accounts）。
    返回：
        `div.trader-blocks` 包三个交易员块的 HTML，或区块级空态 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    ui = _ui_data(snap)
    accounts_block = ui.get("accounts") or {}
    accounts = accounts_block.get("rows") or []
    holdings_block = ui.get("holdings") or {}
    rows = holdings_block.get("rows") or []

    if not accounts:
        return _empty_state(
            "数据未接入 · 持仓为空",
            '<span class="num">account</span> / <span class="num">holding</span> 两张表'
            "当前没有可用的账户行，按空态呈现，不画示例持仓。",
            "account → 0 行",
        )

    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(str(row.get("account_id")), []).append(row)

    blocks: list[str] = []
    seen: set[str] = set()
    for account in accounts:
        account_id = str(account.get("id"))
        seen.add(account_id)
        blocks.append(
            _trader_block(
                account_id,
                account.get("trader"),
                account.get("cash_cents"),
                grouped.get(account_id, []),
            )
        )
    # 数据异常兜底：holding 里出现 account 表没有的账户时也要露出来，
    # 否则这部分持仓会被静默吞掉（宁可在页面上显形，也不假装它不存在）。
    for account_id in sorted(set(grouped) - seen):
        sample = grouped[account_id][0]
        blocks.append(
            _trader_block(
                account_id,
                sample.get("account_name") or sample.get("trader"),
                None,
                grouped[account_id],
            )
        )
    return f'<div class="trader-blocks">{"".join(blocks)}</div>'


def _page_index(snap: dict[str, Any]) -> str:
    """渲染首页（三块：最新行情层交付 / 持仓情况 / 近 5 个交易日净值）。

    功能：按 `docs/需求/需求_20261220_首页UI改版.md` §一① 把首页收成三块，
          每个数字可追溯到 SQLite 或磁盘产物，读不到即空态；
          「启动复盘」做成右下角常驻浮动按钮（§一②），由 /static/run-panel.js
          接入 POST /api/run 与 POST /api/run/abort。
          旧版的数据健康 / 筛选结果 / 任务卡片 / 阶段耗时 / 校验明细五块已按需求删除。
    参数：
        snap: collect_snapshot()+_attach_ui_data() 的快照字典。
    返回：
        首页正文 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    state = snap["progress"]["state"]
    kind, label = _run_state_badge(state)
    ui = _ui_data(snap)
    head = (
        '<div class="pagehead">'
        '<span class="pagehead__kicker">复盘总览 · 默认落地页</span>'
        '<div class="pagehead__row">'
        '<h1 class="pagehead__title">一天的事，从这一个按钮开始</h1></div>'
        '<p class="pagehead__dek">行情层交付、持仓、近 5 日净值，三块都从库里读出来，'
        "读不到就如实显示空态。</p>"
        "</div>"
    )
    section_01 = (
        '<section class="section" aria-labelledby="delivery">'
        + _section_head(
            "01",
            "最新行情层交付",
            f"数据日 {snap['as_of']} · 跑批日 {snap['run_date']}",
        )
        + _delivery_block(snap)
        + "</section>"
    )
    # 取价日全页只写一次（用户 2026-12-20 口径：不要每块重复）
    price_date = (ui.get("holdings") or {}).get("price_date")
    holdings_note = (
        f"收盘价取 {price_date}" if price_date else "无当日收盘价"
    )
    section_02 = (
        '<section class="section" aria-labelledby="holdings">'
        + _section_head("02", "持仓情况", holdings_note)
        + _holdings_section(snap)
        + "</section>"
    )
    section_03 = (
        '<section class="section" aria-labelledby="curve">'
        + _section_head(
            "03",
            "近 5 个交易日净值",
            "equity_curve 逐日快照 · 分母为三账户本金合计",
        )
        + _curve_block(ui, 5)
        + "</section>"
    )
    body = (
        head
        + section_01
        + section_02
        + section_03
        + _launch_dock()
        + _footline(
            (
                '本机看板 · 只绑 <span class="num">127.0.0.1</span>',
                _as_of_note(snap),
            )
        )
        # 浮动按钮是 position:fixed，末尾留一行等高占位，页脚不会被压住
        + '<div class="launch-dock__spacer" aria-hidden="true"></div>'
    )
    return _shell(
        "/",
        "首页",
        f'{_badge(kind, label)}<span class="num">数据日 {esc(snap["as_of"])}</span>',
        body,
    )


# ============ 真实数据块（server 注入的 ui_data 各读取器结果） ============


def _ui_data(snap: dict[str, Any]) -> dict[str, Any]:
    """取 server 注入的真实数据块。

    功能：各读取器结果放在 snap["ui_data"]；缺省返回空字典，各块据此走空态。
    参数：
        snap: collect_snapshot()+_attach_ui_data() 的快照字典。
    返回：
        ui_data 字典（可能为空字典）。
    异常：无。
    副作用：无（纯函数）。
    """
    data = snap.get("ui_data")
    return data if isinstance(data, dict) else {}


def _cell_num(cents: int | None, *, sign_color: bool = False) -> str:
    """把整数分渲染成数字单元格，可按正负着色。

    功能：金额换算走 money()（整数运算）；正走 .up（A 股红涨）、负走 .down（绿跌）。
    参数：
        cents: 整数分，None 显示「—」。
        sign_color: 是否按正负着色。
    返回：
        形如 <td class="is-num up">1,234.00</td> 的单元格 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    if cents is None:
        return '<td class="is-num">—</td>'
    cls = "is-num"
    if sign_color and cents > 0:
        cls += " up"
    elif sign_color and cents < 0:
        cls += " down"
    return f'<td class="{cls}">{money(cents)}</td>'


def _data_table(
    caption: str,
    head: Sequence[str],
    rows: Sequence[str],
    numeric_cols: Sequence[int] = (1,),
) -> str:
    """拼一张统一风格的数据表（.tablewrap + table.data）。

    功能：表头按 numeric_cols 指定列右对齐并走等宽数字；行由调用方拼好 <tr>。
    参数：
        caption: 表格上方说明文字（会转义）。
        head: 表头文字列表。
        rows: 已拼好的 <tr> 字符串列表。
        numeric_cols: 需要右对齐的数字列下标（0 起）。
    返回：
        tablewrap 包好的表格 HTML；rows 为空时返回空串（空态由调用方给）。
    异常：无。
    副作用：无（纯函数）。
    """
    if not rows:
        return ""
    nums = set(numeric_cols)
    ths = "".join(
        f'<th class="is-num">{esc(text)}</th>' if index in nums else f"<th>{esc(text)}</th>"
        for index, text in enumerate(head)
    )
    return (
        f'<div class="tablewrap"><table class="data"><caption>{esc(caption)}</caption>'
        f"<thead><tr>{ths}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
    )


def _symbol_cell(code: Any, name: Any) -> str:
    """拼「代码 + 名称」的双行单元格。

    功能：代码走等宽字体，名称作为副行；两段都转义，None 显示「—」。
    参数：
        code: 证券代码。
        name: 证券名称。
    返回：
        形如 <td class="is-mono">601766<span class="cell-sub">中国中车</span></td>。
    异常：无。
    副作用：无（纯函数）。
    """
    return f'<td class="is-mono">{esc(code)}<span class="cell-sub">{esc(name)}</span></td>'


def _holdings_table(ui: dict[str, Any]) -> str:
    """渲染持仓明细表（account/holding/bar 三表联读的真实结果）。

    功能：逐行给出账户、标的、数量、成本价、最新价、市值、浮盈亏、止损价、买入日；
          浮盈亏按正负着色，金额全部经 money() 由整数分换算。
    参数：
        ui: ui_data["holdings"] 的来源字典。
    返回：
        表格 HTML；无持仓时返回空串。
    异常：无。
    副作用：无（纯函数）。
    """
    block = ui.get("holdings") or {}
    rows = []
    for row in block.get("rows") or []:
        rows.append(
            "<tr>"
            f'<td class="cell-strong">{esc(row.get("account_name"))}'
            f'<span class="cell-sub">{esc(row.get("trader"))}</span></td>'
            + _symbol_cell(row.get("code"), row.get("name"))
            + f'<td class="is-num">{_thousands(row.get("qty"))}</td>'
            f'<td class="is-num">{money(row.get("cost_px_cents"))}</td>'
            f'<td class="is-num">{money(row.get("last_cents"))}</td>'
            f'<td class="is-num">{money(row.get("market_value_cents"))}</td>'
            + _cell_num(row.get("profit_cents"), sign_color=True)
            + f'<td class="is-num">{money(row.get("stop_price_cents"))}</td>'
            f'<td class="is-mono">{esc(row.get("buy_date"))}</td>'
            "</tr>"
        )
    caption = (
        f"来源：account/holding/bar 联读 · 价格日 {esc(block.get('price_date'))} · "
        "浮盈亏＝(最新价−成本价)×数量"
    )
    return _data_table(
        caption,
        ("账户", "标的", "数量", "成本价", "最新价", "市值", "浮动盈亏", "止损价", "买入日"),
        rows,
        numeric_cols=(2, 3, 4, 5, 6, 7),
    )


def _curve_block(ui: dict[str, Any], limit: int | None = None) -> str:
    """渲染资金曲线区。

    功能：有净值序列才画点；没有就如实空态，绝不画示意曲线。
    参数：
        ui: ui_data 字典。
        limit: 只显示最近几个交易日；None 表示全部（首页 03 区块取 5）。
    返回：
        曲线区块 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    equity = ui.get("equity") or {}
    points = equity.get("points") or []
    if equity.get("ok") and points:
        shown = points[-limit:] if limit is not None and limit > 0 else points
        rows = [
            "<tr>"
            f'<td class="is-mono">{esc(point.get("date"))}</td>'
            f'<td class="is-num">{money(point.get("total_asset_cents"))}</td>'
            f'<td class="is-num">{esc(point.get("nav_pct"))}</td>'
            "</tr>"
            for point in shown
        ]
        caption = "来源：equity_curve 表逐日净值 · 分母为三账户本金合计"
        if limit is not None and 0 < limit < len(points):
            caption = f"最近 {limit} 个交易日 · " + caption
        return _data_table(caption,
                           ("日期", "总资产", "净值%"), rows, numeric_cols=(1, 2))
    reason = equity.get("error") or "净值序列尚未落库"
    return (
        '<div class="curve-empty">'
        '<div class="curve-empty__title">数据未接入 · 曲线为空</div>'
        '<p class="curve-empty__body">'
        f"{esc(reason)}。<span class=\"num\">account</span> 表只有期初本金与当前现金，"
        "没有逐日净值历史；此处空态，不画任何点。"
        "</p>"
        "</div>"
    )


def _trades_table(ui: dict[str, Any], caption: str, only_as_of: str | None = None) -> str:
    """渲染成交流水表（trade 表真实行）。

    功能：逐行给出日期、标的、方向、数量、成交价、净额/成本、费用、操作类型；
          可按交易日过滤出「当日成交」。
    参数：
        ui: ui_data 字典。
        caption: 表格说明。
        only_as_of: 只保留该交易日的行；None 表示全部。
    返回：
        表格 HTML；无匹配行时返回空串。
    异常：无。
    副作用：无（纯函数）。
    """
    rows = []
    for row in (ui.get("trades") or {}).get("rows") or []:
        if only_as_of is not None and str(row.get("trade_date")) != only_as_of:
            continue
        net = row.get("net_proceeds_cents")
        if net is None:
            net = row.get("cost_total_cents")
        fee = (row.get("fee_cents") or 0) + (row.get("tax_cents") or 0)
        kind = str(row.get("op_type") or "")
        extra = str(row.get("close_reason") or "")
        rows.append(
            "<tr>"
            f'<td class="is-mono">{esc(row.get("trade_date"))}</td>'
            + _symbol_cell(row.get("code"), row.get("name"))
            + f'<td>{esc(row.get("side"))}</td>'
            f'<td class="is-num">{_thousands(row.get("qty"))}</td>'
            f'<td class="is-num">{money(row.get("price_raw_cents"))}</td>'
            f'<td class="is-num">{money(net)}</td>'
            f'<td class="is-num">{money(fee)}</td>'
            f'<td>{esc(kind)}<span class="cell-sub">{esc(extra)}</span></td>'
            "</tr>"
        )
    return _data_table(
        caption,
        ("日期", "标的", "方向", "数量", "成交价", "净额/成本", "费用", "操作类型"),
        rows,
        numeric_cols=(3, 4, 5, 6),
    )


def _pct(value: float | None) -> str:
    """把百分比数值渲染成两位小数字符串。

    功能：只做显示格式化；None 显示「—」。收益率不是金额，不涉及分/元换算。
    参数：
        value: 百分数，如 0.52 表示 0.52%。
    返回：
        形如 "0.52%" 的字符串；None 返回「—」。
    异常：无。
    副作用：无（纯函数）。
    """
    if value is None:
        return "—"
    return f"{float(value):.2f}%"


def _plans_conclusion(ui: dict[str, Any]) -> str:
    """渲染 01 当日结论：三位交易员的总资产/当日盈亏/累计/现金/候选数。

    功能：逐账户取 trader 产物摘要，盈亏按正负着色；缺某份只少一行，不影响其余。
    参数：
        ui: ui_data 字典。
    返回：
        表格 HTML；三份都读不到时返回空串。
    异常：无。
    副作用：无（纯函数）。
    """
    rows = []
    for trader in (ui.get("plans") or {}).get("traders") or []:
        if not trader.get("ok"):
            continue
        summary = trader.get("summary") or {}
        rows.append(
            "<tr>"
            f'<td class="cell-strong">{esc(trader.get("trader"))}'
            f'<span class="cell-sub">{esc(trader.get("trader_id"))}</span></td>'
            f'<td class="is-num">{money(summary.get("total_asset_cents"))}</td>'
            + _cell_num(summary.get("profit_day_cents"), sign_color=True)
            + f'<td class="is-num">{_pct(summary.get("profit_day_pct"))}</td>'
            + _cell_num(summary.get("profit_cum_cents"), sign_color=True)
            + f'<td class="is-num">{money(summary.get("cash_cents"))}</td>'
            f'<td class="is-num">{money(summary.get("market_value_cents"))}</td>'
            f'<td class="is-num">{_thousands(summary.get("candidate_count"))}</td>'
            "</tr>"
        )
    return _data_table(
        f"来源：trader_&lt;id&gt;_&lt;日期&gt;.json · 三账户合计 · 数据日 {esc(_plans_as_of(ui))}",
        ("交易员", "总资产", "当日盈亏", "当日%", "累计盈亏", "现金", "持仓市值", "候选数"),
        rows,
        numeric_cols=(1, 2, 3, 4, 5, 6, 7),
    )


def _plans_as_of(ui: dict[str, Any]) -> str:
    """取交易员产物里的 as_of（用于表格说明）。

    功能：三份中第一个非空的 as_of；都没有时返回「—」。
    参数：
        ui: ui_data 字典。
    返回：
        形如 "2026-12-11" 的日期串或「—」。
    异常：无。
    副作用：无（纯函数）。
    """
    for trader in (ui.get("plans") or {}).get("traders") or []:
        if trader.get("as_of"):
            return str(trader["as_of"])
    return "—"


def _order_row(
    trader: dict[str, Any], order: dict[str, Any], side: str, kind: Any
) -> str:
    """拼一条挂单表格行。

    功能：统一的卖出/买入行结构；价格与数量按数字列渲染，说明列给出 reason。
    参数：
        trader: 该笔所属的交易员条目。
        order: 单条挂单字典。
        side: "卖出" 或 "买入"。
        kind: 卖出取 op_type/close_reason，买入取 plan。
    返回：
        <tr> 字符串。
    异常：无。
    副作用：无（纯函数）。
    """
    name = trader.get("trader") or trader.get("trader_id")
    return (
        "<tr>"
        f'<td class="cell-strong">{esc(name)}</td>'
        f'<td>{esc(side)}</td>'
        + _symbol_cell(order.get("code"), order.get("name"))
        + f'<td>{esc(kind)}</td>'
        f'<td class="is-num">{_thousands(order.get("qty"))}</td>'
        f'<td class="is-num">{money(order.get("price_cents"))}</td>'
        f'<td class="is-mono">{esc(order.get("exec_date"))}</td>'
        f'<td>{esc(order.get("reason"))}</td>'
        "</tr>"
    )


def _plans_orders(ui: dict[str, Any]) -> str:
    """渲染 04 次日挂单计划：三份 trader 产物的 orders。

    功能：卖出单标 op_type 与 close_reason，买入单标 plan；deferred 单标注「顺延」。
    参数：
        ui: ui_data 字典。
    返回：
        表格 HTML；三份都无挂单时返回空串。
    异常：无。
    副作用：无（纯函数）。
    """
    rows = []
    for trader in (ui.get("plans") or {}).get("traders") or []:
        for order in trader.get("sell_orders") or []:
            kind = str(order.get("op_type") or "")
            reason = str(order.get("close_reason") or order.get("reason") or "")
            rows.append(_order_row(trader, order, "卖出", f"{kind} {reason}".strip()))
        for order in trader.get("buy_orders") or []:
            plan = str(order.get("plan") or "")
            if order.get("deferred"):
                plan = f"{plan} · 顺延".strip()
            rows.append(_order_row(trader, order, "买入", plan))
    return _data_table(
        "来源：三份 trader 产物的 orders · 卖单标 op_type/close_reason，买单标 plan",
        ("交易员", "方向", "标的", "类型/计划", "数量", "价格", "执行日", "说明"),
        rows,
        numeric_cols=(4, 5),
    )


def _screen_row(label: str, counts: dict[str, Any]) -> str:
    """拼一行选股分档计数。

    功能：A/B/C/D/合计 五列；缺值显示「—」，不做 0 填充。
    参数：
        label: 口径名（main / east）。
        counts: 该口径的分档字典。
    返回：
        <tr> 字符串。
    异常：无。
    副作用：无（纯函数）。
    """
    cells = "".join(
        f'<td class="is-num">{_thousands(counts.get(key))}</td>'
        for key in ("A", "B", "C", "D", "sum")
    )
    return f'<tr><td class="cell-strong">{esc(label)}</td>{cells}</tr>'


def _screen_counts(ui: dict[str, Any]) -> str:
    """渲染 05 选股结果：main/east 两口径分档 + 池规模。

    功能：数字全部来自 screen 产物；两口径并列但不相加（口径不同不可拼接）。
    参数：
        ui: ui_data 字典。
    返回：
        表格 HTML；读不到 screen 产物时返回空串。
    异常：无。
    副作用：无（纯函数）。
    """
    screen = ui.get("screen") or {}
    if not screen.get("ok"):
        return ""
    rows = [_screen_row("main（主口径）", screen.get("main") or {})]
    if screen.get("east"):
        rows.append(_screen_row("east（东财口径）", screen.get("east") or {}))
    caption = (
        f"来源：screen_{esc(screen.get('as_of'))}.json · 可交易池 "
        f"{_thousands(screen.get('pool'))} 只 · 两口径不可相加"
    )
    return _data_table(caption, ("口径", "A", "B", "C", "D", "合计"), rows,
                       numeric_cols=(1, 2, 3, 4, 5))


def _funnel_block(ui: dict[str, Any]) -> str:
    """渲染 06 筛选取舍漏斗（screen 产物 funnel 六层）。

    功能：有 funnel 键就逐层列出进/出/剔除与成因；没有就如实空态，
          不拿旧日期顶替、不自己推算层数。
    参数：
        ui: ui_data 字典。
    返回：
        表格 HTML 或空态 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    screen = ui.get("screen") or {}
    if not screen.get("ok"):
        return _empty_state(
            "当日 screen 产物未落盘",
            "<span class=\"num\">screen_&lt;日期&gt;.json</span> 读不到，故不显示漏斗。"
            "不拿旧日期数字顶替。",
            "数据日 screen_<YYYYMMDD>.json → 未生成",
        )
    layers = screen.get("funnel")
    if not layers:
        return _empty_state(
            "screen 产物不含逐层剔除明细",
            "本日 <span class=\"num\">screen_&lt;日期&gt;.json</span> 没有 "
            "<span class=\"num\">funnel</span> 键，故不显示漏斗；"
            "要出漏斗须先重跑 screen 落盘分层明细。",
            "screen_<YYYYMMDD>.json → 无 funnel 键",
        )
    rows = []
    for layer in layers:
        reasons = layer.get("reasons") or {}
        parts = [
            f"{esc(key)} <span class=\"num\">{_thousands(value)}</span>"
            for key, value in reasons.items()
        ]
        reason_html = "；".join(parts) if parts else "—"
        rows.append(
            "<tr>"
            f"<td>{esc(layer.get('stage') or '—')}</td>"
            f"<td class=\"is-num\">{_thousands(layer.get('in'))}</td>"
            f"<td class=\"is-num\">{_thousands(layer.get('out'))}</td>"
            f"<td class=\"is-num\">{_thousands(layer.get('dropped'))}</td>"
            f"<td>{reason_html}</td>"
            "</tr>"
        )
    caption = (
        f"来源：screen_{esc(screen.get('as_of'))}.json · funnel 键 · "
        "每层 in 即上层 out · 成因只给有计数的层"
    )
    return _data_table(
        caption, ("层", "进", "出", "剔除", "成因"), rows, numeric_cols=(1, 2, 3)
    )


def _screen_candidates(ui: dict[str, Any]) -> str:
    """渲染 07 A 档清单：三位交易员候选里 tier=A 的标的。

    功能：逐交易员列出候选总数，再列 tier=A 的代码/名称；无 A 档时如实写无。
    参数：
        ui: ui_data 字典。
    返回：
        表格 HTML 或空态 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    rows = []
    counts = []
    for trader in (ui.get("plans") or {}).get("traders") or []:
        candidates = trader.get("candidates") or []
        name = trader.get("trader") or trader.get("trader_id")
        counts.append(f"{name} {len(candidates)} 只")
        for item in candidates:
            if str(item.get("tier")) != "A":
                continue
            rows.append(
                "<tr>"
                f'<td class="cell-strong">{esc(name)}</td>'
                + _symbol_cell(item.get("code"), item.get("name"))
                + '<td><span class="badge badge--a">A 档</span></td>'
                "</tr>"
            )
    if not rows:
        return _empty_state(
            "产物中没有 tier=A 的候选",
            "候选来自三份 trader 产物：" + "；".join(esc(text) for text in counts)
            + "。这些候选的 tier 字段为空或非 A，按原样不升级为 A 档清单。",
            "trader 产物 candidates 中 tier='A' → 0 行",
        )
    return _data_table(
        "来源：trader 产物 candidates · 仅列 tier=A · 其余候选：" + "；".join(counts),
        ("交易员", "标的", "档位"),
        rows,
        numeric_cols=(),
    )


def _ban_block(ui: dict[str, Any]) -> str:
    """渲染 10 禁买期：以最近 5 个交易日的成交记录为窗口，找 op_type='止损' 的离场。

    功能：窗口取自 trade 表自身出现的日期（不引入外部交易日历），命中即为生效中禁买。
    参数：
        ui: ui_data 字典。
    返回：
        表格 HTML；无命中时返回空串（调用方给空态）。
    异常：无。
    副作用：无（纯函数）。
    """
    trades = (ui.get("trades") or {}).get("rows") or []
    dates = sorted({str(row.get("trade_date")) for row in trades if row.get("trade_date")})
    window = dates[-5:]
    rows = []
    for row in trades:
        if str(row.get("op_type")) != "止损":
            continue
        trade_date = str(row.get("trade_date"))
        if trade_date not in window:
            continue
        rows.append(
            "<tr>"
            + _symbol_cell(row.get("code"), row.get("name"))
            + f'<td class="is-mono">{esc(trade_date)}</td>'
            f'<td>{esc(row.get("close_reason"))}</td>'
            "</tr>"
        )
    return _data_table(
        "来源：trade 表 op_type='止损' · 窗口＝最近 5 个交易日（取库内实际成交日）",
        ("标的", "离场日", "离场原因"),
        rows,
        numeric_cols=(),
    )


def _holdings_exit_block(ui: dict[str, Any]) -> str:
    """渲染 09 当前持仓 · 离场线：止损价与颈线。

    功能：止损取 holding.stop_price_cents，颈线取 holding.neckline_cents；
          两者都缺时显示「—」，不推算替代值。
    参数：
        ui: ui_data 字典。
    返回：
        表格 HTML；无持仓时返回空串。
    异常：无。
    副作用：无（纯函数）。
    """
    rows = []
    for row in (ui.get("holdings") or {}).get("rows") or []:
        rows.append(
            "<tr>"
            + _symbol_cell(row.get("code"), row.get("name"))
            + f'<td class="cell-strong">{esc(row.get("account_name"))}</td>'
            f'<td class="is-num">{money(row.get("stop_price_cents"))}</td>'
            f'<td class="is-num">{money(row.get("neckline_cents"))}</td>'
            f'<td class="is-num">{money(row.get("last_cents"))}</td>'
            f'<td class="is-mono">{esc(row.get("buy_date"))}</td>'
            "</tr>"
        )
    return _data_table(
        "来源：holding 表 · 止损价与颈线原样引用，不推算",
        ("标的", "账户", "止损价", "颈线", "最新价", "买入日"),
        rows,
        numeric_cols=(2, 3, 4),
    )


# ============ 交易情况页 ============


def _trading_sections_open(
    ui: dict[str, Any],
    as_of: str,
    accounts_block: str,
    accounts_note: str,
) -> list[str]:
    """拼交易情况页 01–04（结论 / 账户 / 当日操作 / 挂单） 区块。

    功能：按原型信息架构逐区块给出「有真实来源就填、没有就空态并写明为什么空」。
          分段只为单函数不超 60 行（代码规范 D-05 硬约束），顺序与文案须与拆分前逐字一致。
    参数：
        ui: server 注入的真实数据块。
        as_of: 数据日（用于筛「当日成交」）。
        accounts_block: 02 分账户区块 HTML。
        accounts_note: 02 区块副标题。
    返回：本段的区块 HTML 列表。
    异常：无。
    副作用：无（纯函数）。
    """
    return [
        f'<section class="section" aria-labelledby="s1">{_section_head("01", "当日结论", "来源：三份 trader 产物摘要")}'
        + (
            _plans_conclusion(ui)
            or _empty(
                "交易员计划产物未落盘",
                "三份 <span class=\"num\">trader_&lt;id&gt;_&lt;日期&gt;.json</span> 都没读到，"
                "故无当日结论。不展示任何示例金额。",
            )
        )
        + "</section>",
        f'<section class="section" aria-labelledby="s2">{_section_head("02", "分账户明细", accounts_note)}{accounts_block}</section>',
        f'<section class="section" aria-labelledby="s3">{_section_head("03", "当日操作", "成交判定：买当日最低≤挂单价 / 卖当日最高≥挂单价")}'
        + (
            _trades_table(ui, f"来源：trade 表 · 本交易日 {as_of}", only_as_of=as_of)
            or _empty(
                "当日无成交记录",
                f"<span class=\"num\">trade</span> 表本交易日（{esc(as_of)}）0 行。",
            )
        )
        + "</section>",
        f'<section class="section" aria-labelledby="s4">{_section_head("04", "次日挂单计划", "挂单由交易员上报，Chief 事后核对")}'
        + (
            _plans_orders(ui)
            or _empty(
                "三份产物当日均无挂单",
                "三份 trader 产物的 <span class=\"num\">orders</span> 都是空数组，"
                "即当日三位交易员没有新增卖出/买入挂单。",
            )
        )
        + "</section>",
]


def _trading_sections_screen(
    ui: dict[str, Any],
) -> list[str]:
    """拼交易情况页 05–08（选股结果 / 漏斗 / A 档 / 观察名单） 区块。

    功能：按原型信息架构逐区块给出「有真实来源就填、没有就空态并写明为什么空」。
          分段只为单函数不超 60 行（代码规范 D-05 硬约束），顺序与文案须与拆分前逐字一致。
    参数：
        ui: server 注入的真实数据块。
    返回：本段的区块 HTML 列表。
    异常：无。
    副作用：无（纯函数）。
    """
    return [
        f'<section class="section" aria-labelledby="s5">{_section_head("05", "选股结果 · 口径选择", "切换会改变下方全部数字")}'
        + (
            _screen_counts(ui)
            or _empty_state(
                "当日 screen 产物未落盘",
                "<span class=\"num\">screen_&lt;日期&gt;.json</span> 读不到，故不显示分档数字。"
                "不拿旧日期数字顶替。",
                "数据日 screen_<YYYYMMDD>.json → 未生成",
            )
        )
        + "</section>",
        f'<section class="section" aria-labelledby="s6">{_section_head("06", "筛选取舍漏斗", "每一层剔除数量必须闭合到 A+B+C+D")}'
        + _funnel_block(ui)
        + "</section>",
        f'<section class="section" aria-labelledby="s7">{_section_head("07", "A 档清单（可买）", "按资金流强度降序")}'
        + _screen_candidates(ui)
        + "</section>",
    ]


def _trading_sections_book(
    ui: dict[str, Any],
    blank_sql: str,
) -> list[str]:
    """拼交易情况页 08–13（观察名单 / 持仓离场线 / 禁买期 / 流水 / 分批 / 空态说明） 区块。

    功能：按原型信息架构逐区块给出「有真实来源就填、没有就空态并写明为什么空」。
          分段只为单函数不超 60 行（代码规范 D-05 硬约束），顺序与文案须与拆分前逐字一致。
    参数：
        ui: server 注入的真实数据块。
        blank_sql: 四表行数的一句话（空态脚注）。
    返回：本段的区块 HTML 列表。
    异常：无。
    副作用：无（纯函数）。
    """
    return [
        f'<section class="section" aria-labelledby="s8">{_section_head("08", "pct_watchlist 观察名单", "上限 40 为硬阈值")}'
        + _empty_state(
            "观察名单暂无来源",
            "<span class=\"num\">pct_watchlist</span> 依赖估值三套表与分位数据，当前库里未建对应表。",
            "pct_watchlist → 表不存在",
        )
        + "</section>",
        f'<section class="section" aria-labelledby="s9">{_section_head("09", "当前持仓 · 离场线分组", "左长可计划内分批")}'
        + (
            _holdings_exit_block(ui)
            or _empty_state(
                "当前无持仓",
                "止损价、颈线直接取 holding 表；该表 0 行时无可列标的。"
                "ratchet / stopcount 参与吊灯线与止损计数，不在此推算。",
                blank_sql,
            )
        )
        + "</section>",
        f'<section class="section" aria-labelledby="s10">{_section_head("10", "禁买期（丙）", "四类离场全记 op_type=\'止损\'，全进 5 交易日禁买期")}'
        + (
            _ban_block(ui)
            or _empty(
                "当前无生效中的禁买标的",
                "以最近 5 个交易日成交记录为窗口，<span class=\"num\">trade</span> 表里"
                "没有 <span class=\"num\">op_type='止损'</span> 的离场记录。",
            )
        )
        + "</section>",
        f'<section class="section" aria-labelledby="s11">{_section_head("11", "交易流水 · 清仓原因", "op_type 三值 ≠ 离场原因")}'
        + (
            _trades_table(ui, "来源：trade 表全部行 · 按交易日倒序")
            or _empty_state(
                "暂无成交流水",
                "<span class=\"num\">trade</span> 表当前零行，没有可列出的买卖记录。",
                "trade → 0 行",
            )
        )
        + "</section>",
    ]

def _trading_sections_notes(
    blank_sql: str,
) -> list[str]:
    """拼交易情况页 12–13 区块（计划内分批 / 空态说明）。

    功能：与其它段同构，只为单函数不超 60 行（代码规范 D-05 硬约束）而分段；
          顺序与文案须与拆分前逐字一致。
    参数：
        blank_sql: 四表行数的一句话（空态脚注）。
    返回：12–13 共 2 个区块 HTML 的列表。
    异常：无。
    副作用：无（纯函数）。
    """
    return [
        f'<section class="section" aria-labelledby="s12">{_section_head("12", "计划内分批（仅 leftlong）", "右长 / 右交维持一次性买入")}'
        + '<div class="statuslist" role="table" aria-label="leftlong 分批规则">'
        '<div class="statusrow statusrow--triple statusrow--head" role="row">'
        '<span role="columnheader">批</span>'
        '<span role="columnheader" style="text-align:right">金额上限</span>'
        '<span role="columnheader">约束</span></div>'
        '<div class="statusrow statusrow--triple" role="row">'
        '<span class="statusrow__name" role="cell">第 1 批（首批）</span>'
        '<span class="statusrow__num" role="cell">预算 40%</span>'
        '<span role="cell">不受「每批 ≤ 预算 1/3」限制（条件④只约束第 2 批起）</span></div>'
        '<div class="statusrow statusrow--triple" role="row">'
        '<span class="statusrow__name" role="cell">第 2 批及以后</span>'
        '<span class="statusrow__num" role="cell">≤ 前批实际成交 80%</span>'
        '<span role="cell">批间距 ≥5 交易日；合计 ≤ 总资产 1/3；批数无硬上限（自然收敛）</span></div>'
        "</div></section>",
        f'<section class="section" aria-labelledby="s13">{_section_head("13", "空态：四张表现在都是空的", "这是当前真实状态，不是错误页")}'
        + _empty_state(
            "暂无持仓与成交记录",
            "四张表的写入入口是 <span class=\"num\">python -m stockgroup settle-buys "
            "--commit</span>（已实现），当前库内零行，说明这些日子的买入计划未以 "
            "<span class=\"num\">--commit</span> 落库，不是因为「零写入代码」。"
            "上方各表是数据接入后的设计稿，不是真实库读取结果。",
            blank_sql,
        )
        + "</section>",
    ]


def _trading_accounts(snap: dict[str, Any]) -> tuple[str, str]:
    """渲染 02 分账户明细：本金与现金取真实行，总资产不合并估算。

    功能：总资产需要持仓市值，而 holding 零行，故留空并写明原因，不给替代数字。
    参数：
        snap: collect_snapshot() 的快照字典。
    返回：
        (账户卡片区块 HTML, 02 区块副标题)。
    异常：无。
    副作用：无（纯函数）。
    """
    if not (snap["account"]["ok"] and snap["account"]["rows"]):
        return (
            _empty("account 表读不到或无数据", esc(snap["account"]["error"] or "account 表 0 行")),
            "无可用账户数据",
        )
    cards = []
    for row in snap["account"]["rows"]:
        cards.append(
            '<article class="account">'
            '<div class="account__head">'
            f'<h3 class="account__name">{esc(row["trader"])}</h3>'
            f'<span class="account__strat num">{esc(row["id"])}</span>'
            "</div>"
            f'<div class="account__total">{money(row["cash_cents"])}</div>'
            '<div class="account__rows">'
            '<div class="account__row"><span class="account__k">期初本金</span>'
            f'<span class="account__v num">{money(row["principal_cents"])}</span></div>'
            '<div class="account__row"><span class="account__k">现金余额</span>'
            f'<span class="account__v num">{money(row["cash_cents"])}</span></div>'
            '<div class="account__row"><span class="account__k">持仓市值</span>'
            '<span class="account__v">— <span style="color:var(--fg-subtle);'
            'font-size:var(--text-xs)">holding 零行</span></span></div>'
            '<div class="account__row"><span class="account__k">总资产</span>'
            '<span class="account__v">— <span style="color:var(--fg-subtle);'
            'font-size:var(--text-xs)">缺持仓市值，不合并估算</span></span></div>'
            "</div>"
            "</article>"
        )
    return (
        f'<div class="accounts">{"".join(cards)}</div>',
        "本金与现金取自 account 表；总资产因缺持仓市值故留空，不估算。",
    )


def _page_trading(snap: dict[str, Any]) -> str:
    """渲染交易情况页。

    功能：按原型 13 个区块的信息架构，只把有真实来源的区块填上数字，
          其余一律空态并写明「为什么空」。
    参数：
        snap: collect_snapshot() 的快照字典。
    返回：
        交易情况页正文 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    counts = snap["row_counts"]["counts"] if snap["row_counts"]["ok"] else {}
    ui = _ui_data(snap)
    accounts_block, accounts_note = _trading_accounts(snap)
    blank_sql = (
        f"trade {counts.get('trade', 0)} 行 / holding {counts.get('holding', 0)} 行 / "
        f"ratchet {counts.get('ratchet', 0)} 行 / stopcount {counts.get('stopcount', 0)} 行"
    )
    sections = _trading_sections_open(
        ui, str(snap["as_of"]), accounts_block, accounts_note
    )
    sections += _trading_sections_screen(ui)
    sections += _trading_sections_book(ui, blank_sql)
    sections += _trading_sections_notes(blank_sql)

    body = (
        '<div class="pagehead">'
        f'<span class="pagehead__kicker">数据日 {esc(snap["as_of"])} · 跑批日 {esc(snap["run_date"])}</span>'
        '<div class="pagehead__row"><h1 class="pagehead__title">当天交易 · 明日计划 · 选股</h1></div>'
        '<p class="pagehead__dek">'
        "当天发生什么、明天怎么挂、可选的标的有哪些。每个数字可由明细独立重算；没有来源的区块一律空态。"
        "</p>"
        "</div>" + "".join(sections)
        + _footline(
            (
                f"数据源：trade {counts.get('trade', '—')} 行 · holding {counts.get('holding', '—')} 行 · "
                + f"ratchet {counts.get('ratchet', '—')} 行 · stopcount {counts.get('stopcount', '—')} 行",
                "离场语义：手册 7.4 / 7.3.8",
            )
        )
    )
    trade_open = counts.get("trade", 0) > 0
    kind = "full" if trade_open else "none"
    label = "有成交数据" if trade_open else "四表零行"
    meta_html = f'{_badge(kind, label)}<span class="num">数据日 {esc(snap["as_of"])}</span>'
    return _shell("/trading", "交易情况", meta_html, body)


# ============ 异常与待办页 ============


def _caliber_block(snap: dict[str, Any]) -> tuple[str, str]:
    """渲染 04 口径沿革与断点（本页唯一能读真库的区块）。

    功能：断点判定＝同一 item 连续两次 value 变化；先按日期升序遍历求「上一次的值」，
          再倒序渲染，判定才成立。只读，不推断缺失行。
    参数：
        snap: collect_snapshot() 的快照字典。
    返回：
        (沿革区块 HTML, 副标题)。
    异常：无。
    副作用：无（纯函数）。
    """
    cal = snap["caliber"]
    if not (cal["ok"] and cal["rows"]):
        return _empty("口径沿革读不到", esc(cal["error"] or "caliber 表 0 行")), "caliber 表无数据"

    rows = sorted(cal["rows"], key=lambda r: r["effective_date"], reverse=True)
    prev_value_by_item: dict[str, str] = {}
    break_keys: set[tuple[str, str]] = set()
    for row in sorted(rows, key=lambda r: r["effective_date"]):
        item, value = str(row["item"]), str(row["value"])
        prev = prev_value_by_item.get(item)
        if prev is not None and prev != value:
            break_keys.add((str(row["effective_date"]), item))
        prev_value_by_item[item] = value

    tl_items = []
    for row in rows:
        key = (str(row["effective_date"]), str(row["item"]))
        is_break = key in break_keys
        cls = "tl tl--break" if is_break else "tl"
        tag = _badge("lite", "断点") if is_break else ""
        affected = row["affected_count"]
        aff = (
            f' · 影响 <span class="num">{_thousands(affected)}</span> 只'
            if affected is not None
            else ""
        )
        tl_items.append(
            f'<div class="{cls}">'
            f'<div class="tl__date">{esc(row["effective_date"])} {tag}</div>'
            '<div class="tl__body">'
            f'<span class="num">{esc(row["item"])}</span> = '
            f'<strong>{esc(row["value"])}</strong>{aff}'
            f'{(" · " + esc(row["reason"])) if row["reason"] else ""}'
            "</div></div>"
        )
    return f'<div class="timeline">{"".join(tl_items)}</div>', f"caliber 表实读 {len(rows)} 行"


def _gaps_block(snap: dict[str, Any]) -> tuple[str, str]:
    """渲染 05 数据缺口：只报有没有这些文件，不猜内容。

    功能：列出 data_hub 下 gaps_*.json 的份数与日期跨度；不解析缺口明细、不补零。
    参数：
        snap: collect_snapshot() 的快照字典。
    返回：
        (缺口区块 HTML, 副标题)。
    异常：无。
    副作用：无（纯函数）。
    """
    gaps = snap["gaps"]
    if not gaps["ok"]:
        return _empty("gaps 目录读不到", esc(gaps["error"])), "外部目录不可读"
    if not gaps["dates"]:
        return _empty("当前无缺口文件", "data_hub 目录下没有 gaps_*.json。"), "gaps_*.json 0 份"
    dates = gaps["dates"]
    span = f"{dates[0]} ~ {dates[-1]}" if len(dates) > 1 else dates[0]
    block = (
        f'<p>数据整理层在 <code>data_hub/</code> 留下 <span class="num">{len(dates)}</span> '
        f'份缺口记录文件，日期跨度 <span class="num">{esc(span)}</span>。</p>'
        '<p class="num" style="font-size:var(--text-xs);line-height:1.7">'
        + esc("、".join(dates))
        + "</p>"
        '<p style="font-size:var(--text-xs);color:var(--ink-3);margin-top:var(--space-3)">'
        "本区块只列出文件清单，不解析其中缺口明细，也不补零；缺口语义以文件内容为准。</p>"
    )
    return block, f"gaps_*.json 共 {len(dates)} 份"


def _gates_block(ui: dict[str, Any]) -> str:
    """渲染 02 数据层八项断言：gates_<日期>.json 的逐项状态。

    功能：status 三值着色——PASS 绿、FAIL 红、DEFERRED 灰并标「未复核」
          （DEFERRED 表示该阶段没跑到，不等于失败）；blocks_downstream 显眼展示。
    参数：
        ui: ui_data 字典。
    返回：
        表格 HTML；当日无产物时返回带原因的占位 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    gates = ui.get("gates") or {}
    mapping = {
        "PASS": ("full", "通过"),
        "FAIL": ("fail", "失败"),
        "DEFERRED": ("none", "未复核"),
    }
    rows = []
    for item in gates.get("items") or []:
        kind, text = mapping.get(str(item.get("status")), ("none", str(item.get("status"))))
        downstream = "是" if item.get("blocks_downstream") else "否"
        rows.append(
            "<tr>"
            f'<td class="cell-strong">{esc(item.get("label"))}'
            f'<span class="cell-sub">{esc(item.get("key"))} · {esc(item.get("stage"))}</span></td>'
            f'<td>{_badge(kind, text)}</td>'
            f'<td class="is-num">{downstream}</td>'
            f'<td>{esc(item.get("message"))}</td>'
            "</tr>"
        )
    if not rows:
        return _empty_state(
            "当日门禁明细未落盘",
            esc(gates.get("error") or "当日没有 gates 产物"),
            "gates_<YYYYMMDD>.json → 未生成",
        )
    caption = (
        f"来源：gates_{esc(gates.get('as_of'))}.json · 生于 {esc(gates.get('generated_at'))} · "
        "DEFERRED＝该阶段未跑到，不代表失败"
    )
    return _data_table(caption, ("项", "状态", "阻断下游", "说明"), rows, numeric_cols=(2,))


def _mode_block(ui: dict[str, Any]) -> str:
    """渲染 03 m1_mode 三段划分：full / lite / none 与两个 none 成因。

    功能：数字原样取自 screen 产物，不跨段相加；读不到产物时返回空串。
    参数：
        ui: ui_data 字典。
    返回：
        表格 HTML 或空串。
    异常：无。
    副作用：无（纯函数）。
    """
    screen = ui.get("screen") or {}
    mode = screen.get("m1_mode") or {}
    if not screen.get("ok") or not mode:
        return ""
    labels = (
        ("full", "两源齐备（full）"),
        ("lite", "单源降级（lite）"),
        ("none", "无信号（none）"),
        ("none_no_source", "无数据源"),
        ("none_suspended", "停牌"),
    )
    rows = [
        "<tr>"
        f'<td class="cell-strong">{esc(text)}</td>'
        f'<td class="is-num">{_thousands(mode.get(key))}</td>'
        "</tr>"
        for key, text in labels
    ]
    return _data_table(
        f"来源：screen_{esc(screen.get('as_of'))}.json · m1_mode · 跨段数字不可拼接比较",
        ("段", "只数"),
        rows,
        numeric_cols=(1,),
    )


def _issues_status_blocks(snap: dict[str, Any]) -> tuple[str, str, str]:
    """渲染 01 阻断项 / 02 八项断言 / 03 m1_mode 三段。

    功能：01 只报真实的运行期阻断，没有就明说没有；
          02 读 gates 产物逐项着色（PASS/FAIL/DEFERRED 三值）；
          03 读 screen 产物的 m1_mode 三段只数；两者缺产物时如实写缺什么，不预填空表。
    参数：
        snap: collect_snapshot() 的快照字典。
    返回：
        (阻断项 HTML, 断言 HTML, m1_mode HTML)。
    异常：无。
    副作用：无（纯函数）。
    """
    blockers = []
    if not snap["bar"]["ok"]:
        blockers.append("bar 表读不到")
    if snap["progress"]["state"] == "MALFORMED":
        blockers.append("当日进度文件不可解析")
    if not blockers:
        block_block = _empty("本节无运行期阻断项", "没有 FAIL 态的门禁记录可报。")
    else:
        block_block = (
            '<div class="notice notice--error" role="alert"><span class="notice__tag">阻断</span>'
            f"<span>{esc('；'.join(blockers))}</span></div>"
        )

    ui = _ui_data(snap)
    assert_block = _gates_block(ui)
    mode_block = (
        _mode_block(ui)
        or _empty_state(
            "当日 screen 产物未落盘",
            "三段划分写在 <span class=\"num\">screen_&lt;日期&gt;.json</span> 的 "
            "<span class=\"num\">m1_mode</span> 里；该文件当日读不到，故不列只数。"
            "跨段数字不可拼接比较。",
            "screen_<YYYYMMDD>.json → 未生成",
        )
    )
    return block_block, assert_block, mode_block


def _page_issues(snap: dict[str, Any]) -> str:
    """渲染异常与待办页。

    功能：先阻断项，再数据状态，再口径沿革与断点，再待办。
          口径沿革是本页唯一能读真库的区块（caliber 10 行真实存在）。
    参数：
        snap: collect_snapshot() 的快照字典。
    返回：
        异常与待办页正文 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    block_block, assert_block, mode_block = _issues_status_blocks(snap)
    caliber_block, caliber_note = _caliber_block(snap)
    gap_block, gaps_note = _gaps_block(snap)

    body = (
        '<div class="pagehead">'
        f'<span class="pagehead__kicker">数据日 {esc(snap["as_of"])} · 跑批日 {esc(snap["run_date"])}</span>'
        '<div class="pagehead__row"><h1 class="pagehead__title">数据能不能信 · 还欠什么动作</h1></div>'
        '<p class="pagehead__dek">'
        "先看阻断项与数据断言，再看口径沿革与断点，最后看缺口。"
        "严重度顺序：阻断 → 数据状态 → 口径断点 → 缺口。"
        "</p>"
        "</div>"
        f'<section class="section" aria-labelledby="block">{_section_head("01", "阻断项", "不处理就不出报告")}{block_block}</section>'
        f'<section class="section" aria-labelledby="assert">{_section_head("02", "数据层八项断言", "任一 FAIL 即停，不生成报告")}{assert_block}</section>'
        f'<section class="section" aria-labelledby="mode">{_section_head("03", "m1_mode 三段划分", "跨段数字不可拼接比较")}{mode_block}</section>'
        f'<section class="section" aria-labelledby="tl">{_section_head("04", "口径沿革与断点", caliber_note + " · 红点＝断点两侧禁止互比")}{caliber_block}</section>'
        f'<section class="section" aria-labelledby="gap">{_section_head("05", "数据缺口（gaps）", gaps_note)}{gap_block}</section>'
        + _footline(
            (
                "口径数据源：caliber 表（真实读库）· 缺口语义：gaps 只记录不设上限",
                "跨日比较：口径换血后的数字禁止环比",
            )
        )
    )
    has_break = "tl--break" in caliber_block
    meta_html = (
        f'{_badge("lite", "存在口径断点") if has_break else _badge("none", "无断点")}'
        f'<span class="num">数据日 {esc(snap["as_of"])}</span>'
    )
    return _shell("/issues", "异常与待办", meta_html, body)


# ============ 对外入口 ============


_PAGE_BUILDERS = {
    "/": _page_index,
    "/trading": _page_trading,
    "/issues": _page_issues,
}


def render_page(snapshot: dict[str, Any], route: str) -> str:
    """按路由渲染整页 HTML。

    功能：三页共用一套快照，分派到各自的构建函数。
    参数：
        snapshot: collect_snapshot() 的返回。
        route: "/" 或 "/trading" 或 "/issues"。
    返回：
        整页 HTML 字符串。
    异常：
        KeyError: route 不在三页之内时抛出，由 HTTP 层转 404。
    副作用：无（纯函数）。
    """
    builder = _PAGE_BUILDERS[route]
    return builder(snapshot)


def render_run_status(snapshot: dict[str, Any]) -> str:
    """/api/run-status 的响应体（JSON 文本）。

    功能：把进度快照序列化成前端轮询用的 JSON，字段名与契约一致。
    参数：
        snapshot: collect_snapshot() 的返回。
    返回：
        JSON 字符串。
    异常：无。
    副作用：无（纯函数）。
    """
    prog = snapshot["progress"]
    payload = {
        "as_of": snapshot["as_of"],
        "as_of_compact": snapshot["as_of_compact"],
        "as_of_source": snapshot["as_of_source"],
        "as_of_error": snapshot["as_of_error"],
        "run_date": snapshot["run_date"],
        "run_date_compact": snapshot["run_date_compact"],
        "date": snapshot.get("date", snapshot["run_date"]),
        "date_source": snapshot.get("date_source", "run_date"),
        "overall_status": prog["state"],
        "lock_held": prog["lock_held"],
        "stalled": prog["stalled"],
        "stages": snapshot["stages"],
        "progress": prog["progress"],
        "error": prog["error"],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)
