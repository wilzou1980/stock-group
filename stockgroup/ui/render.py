"""页面渲染：把只读快照渲染成四页 HTML（服务端拼接，无模板引擎）。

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
  · 四个页面的骨架照抄原型 v3.0 的 `.app > .rail + .main` 布局与区块编号。

依据：`docs/设计/UI设计方案_20261205.md`；
      `docs/设计/prototypes/00-首页.html` / `01-交易情况.html` / `02-异常与待办.html`。
"""

from __future__ import annotations

import html
import json
from collections.abc import Sequence
from typing import Any

from stockgroup import config

# 导航四项：顺序按用户 2027-01-02 拍板（首页 / 交易情况 / 选股 / 异常与待办）
NAV_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("01", "/", "首页"),
    ("02", "/trading", "交易情况"),
    ("03", "/screen", "选股"),
    ("04", "/issues", "异常与待办"),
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
    return f'<div class="empty"><strong>{esc(strong)}</strong>\n{body}</div>'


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


def _section_head(num: str, title: str, note: str, anchor: str = "") -> str:
    """渲染区块标题行。

    功能：统一「编号 + 标题 + 右侧说明」三段结构；传 anchor 时给 h2 落 id，
          供外层 section 的 aria-labelledby 指向（不传时输出与旧版一致）。
    参数：
        num: 区块编号，如 "01"。
        title: 区块标题。
        note: 右侧一行说明。
        anchor: 可选的标题元素 id（与 section 的 aria-labelledby 对应）。
    返回：
        区块标题 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    id_attr = f' id="{esc(anchor)}"' if anchor else ""
    return (
        '<div class="section__head">'
        f'<h2 class="section__title"{id_attr}><span class="section__num">{esc(num)}</span>{esc(title)}</h2>'
        f'<span class="section__note">{esc(note)}</span>'
        "</div>"
    )


def _sec_head(title: str, note: str, anchor: str) -> str:
    """渲染不带编号的区块标题行（首页专用）。

    功能：设计规范 §四 要求区块标题只有中文名 + 右侧一行灰注：不带 01/02 编号、
          不带 kicker、不带「来源：」长句；标题带 id 供 `section[aria-labelledby]` 引用。
    参数：
        title: 区块标题（如「持仓情况」）。
        note: 右侧说明（如「收盘价取 2026-12-18」）。
        anchor: 标题元素 id，供 aria-labelledby 指向。
    返回：
        `div.sec-head` 的 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    return (
        '<div class="sec-head">'
        f'<h2 class="sec-head__title" id="{esc(anchor)}">{esc(title)}</h2>'
        f'<p class="sec-head__note">{esc(note)}</p>'
        "</div>"
    )


def _topbar(title: str, tools: str) -> str:
    """渲染顶栏：右侧工具区（导航已改回左侧竖栏 `_rail`）。

    功能：需求单 2026-12-21 §一.1 要求导航从顶栏横排改回页面左侧竖栏，
          顶栏只保留页面标题与工具区（首页是交易日筛选 + 数据日短标签，
          其它页是原状态徽标）。
    参数：
        title: 页面标题（与 `<title>` 同一份，显示在顶栏左侧）。
        tools: 右侧工具区 HTML（首页是日期筛选 + 数据日标签，其它页是状态徽标）。
    返回：
        `header.topbar` 的 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    return (
        '<header class="topbar">'
        f'<span class="topbar__title">{esc(title)}</span>'
        f'<div class="topbar__tools">{tools}</div>'
        "</header>"
    )


def _rail(current: str) -> str:
    """渲染左侧竖栏导航（四页共用）。

    功能：需求单 2026-12-21 §一.1 要求菜单改回左侧列表；需求单 2027-01-02
          把导航扩成四条（首页 / 交易情况 / 选股 / 异常与待办）：
          品牌「stockgroup」、副标题「A 股每日复盘」、当前页
          `aria-current="page"`、底部脚注「本机看板 · 默认只读 / 127.0.0.1」。
          外观直接复用 app.css 的 `.rail*` 规则，不在补丁里重写。
    参数：
        current: 当前路由，决定 `aria-current="page"` 落在哪条链接上。
    返回：
        `<nav class="rail" aria-label="主导航">` 的 HTML。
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


def _run_dialog(as_of: str = "") -> str:
    """渲染「更新数据」弹窗的静态骨架（无数据、无内联脚本）。

    功能：W184 口径——弹窗只留进度条与必要提示，不再放说明段、数据日行与
          阶段明细行（#stepList 为空容器并带 hidden，脚本不再建行）。
          ① 检查态 #runChecking：转圈 + 一句「正在检查今天的数据是否已更新…」；
          ② 完成态 #runDone（W319）：一行「已更新到当前最新」+「确认」按钮，
             标题栏与底部按钮整块隐藏（.modal__head / .modal__foot）；
          ③ 运行态：总体进度 #progressWrap（第 x / 9 阶段 + 百分比）与
             当前步骤进度 #stepProgressWrap 两根进度条；
          ④ 失败只显示一句人话原因，不暴露堆栈与文件名；
          ⑤ 运行中或启动中关闭要二次确认，并另有「终止并回滚」按钮。
          进度与状态全部由 /static/run-panel.js 从 /api/run-status 填，
          这里只写结构与中性文案，不含任何示例数字。
    参数：
        as_of: 数据日；W184 起弹窗不再显示数据日行，保留参数仅为兼容 _shell 调用。
    返回：
        `<dialog>` 的 HTML 片段。
    异常：无。
    副作用：无（纯函数）。
    """
    return (
        '<dialog class="modal" id="runDialog" aria-labelledby="runDlgTitle">\n'
        '  <div class="modal__head" id="runDlgHead">\n'
        '    <h2 class="modal__title" id="runDlgTitle">更新数据 · '
        '<span id="dlgStateLabel">未运行</span></h2>\n'
        '    <button type="button" class="modal__close" aria-label="关闭弹窗" '
        "data-close-dialog>×</button>\n"
        "  </div>\n"
        '  <div class="modal__body">\n'
        '    <div class="run-loading" id="runChecking" role="status" hidden>\n'
        '      <span class="run-loading__spin" aria-hidden="true"></span>\n'
        "      <span>正在检查今天的数据是否已更新…</span>\n"
        "    </div>\n"
        '    <div class="run-notice" id="runDone" role="status" hidden>\n'
        '      <div class="run-notice__title" id="runDoneText"></div>\n'
        "    </div>\n"
        # W184：已更新态给一个明确的「确认」按钮，用户点了才关弹窗（不自动关）
        '    <button type="button" class="btn btn--primary" '
        'id="confirmUpdated" hidden>确认</button>\n'
        '    <div class="run-notice" id="runNotice" role="status" hidden>\n'
        '      <div class="run-notice__title" id="runNoticeTitle"></div>\n'
        '      <div class="run-notice__body" id="runNoticeBody"></div>\n'
        "    </div>\n"
        '    <div class="progress" id="progressWrap" hidden>\n'
        '      <div class="progress__meta">\n'
        "        <span>总体进度</span>\n"
        '        <span id="progressText">第 0 / 9 阶段</span>\n'
        '        <span class="num" id="progressPct">0%</span>\n'
        "      </div>\n"
        '      <div class="progress__track" role="progressbar" id="progressBar" '
        'aria-label="复盘总进度" aria-valuemin="0" aria-valuemax="9" aria-valuenow="0">\n'
        '        <span class="progress__bar" id="progressFill"></span>\n'
        "      </div>\n"
        "    </div>\n"
        '    <div class="progress progress--step" id="stepProgressWrap" hidden>\n'
        '      <div class="progress__meta">\n'
        '        <span>当前步骤进度 · <span id="stepProgressName">—</span></span>\n'
        '        <span class="num" id="stepProgressPct">0%</span>\n'
        "      </div>\n"
        '      <div class="progress__track" role="progressbar" id="stepProgressBar" '
        'aria-label="当前步骤进度" aria-valuemin="0" aria-valuemax="1" aria-valuenow="0">\n'
        '        <span class="progress__bar" id="stepProgressFill"></span>\n'
        "      </div>\n"
        '      <div class="progress__meta progress__meta--count">\n'
        '        <span id="stepProgressCount">已完成 0 / 1</span>\n'
        "      </div>\n"
        "    </div>\n"
        # 状态变化播报（视觉隐藏）：只为读屏软件，不重复朗读阶段列表
        '    <span class="sr-only" id="runAnnounce" role="status" aria-live="polite"></span>\n'
        # W184：阶段明细行不再渲染；空容器保留并 hidden，避免旧样式/旧断言误解析
        '    <div class="steps" id="stepList" role="list" hidden></div>\n'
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
        '  <div class="modal__foot" id="runDlgFoot">\n'
        '    <button type="button" class="btn btn--danger" id="abortBtn" hidden>'
        "终止并回滚</button>\n"
        '    <button type="button" class="btn btn--primary" id="launchInDlg" hidden>'
        "开始更新</button>\n"
        '    <button type="button" class="btn btn--ghost" data-close-dialog>'
        "关闭</button>\n"
        "  </div>\n"
        "</dialog>\n"
    )


def _shell(
    route: str,
    title: str,
    topbar_meta: str,
    body: str,
    as_of: str = "",
) -> str:
    """套上整页骨架（跳过链接 + 左侧竖栏 + 顶栏 + 正文 + 数据更新弹窗）。

    功能：四页共用的外层结构：左侧竖栏（`_rail`）+ 主区（顶栏工具区 +
          正文）。需求单 2026-12-21 §一.1 把导航从顶栏横排改回左侧竖栏。
          弹窗骨架四页都带，供右下角按钮与后续扩展复用。
    参数：
        route: 当前路由，供导航高亮。
        title: 页面标题（用于 <title>）。
        topbar_meta: 顶栏右侧工具区 HTML。
        body: 正文 HTML。
        as_of: 数据日；只在弹窗里写一次（首页正文不写）。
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
        '<script src="/static/portfolio-date.js" defer></script>\n'
        "</head>\n<body>\n"
        '<a class="skip-link" href="#main">跳到主要内容</a>\n'
        '<div class="app">\n'
        f"{_rail(route)}\n"
        '<div class="main">\n'
        f"{_topbar(title, topbar_meta)}\n"
        '<main class="page" id="main">\n'
        f"{body}\n"
        "</main>\n"
        "</div>\n</div>\n"
        f"{_run_dialog(as_of)}"
        "</body>\n</html>\n"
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


_GRID_HEAD: tuple[str, ...] = (
    "代码",
    "名称",
    "股数",
    "成本价",
    "现价",
    "市值",
    "浮盈亏",
)
_GRID_COLS: tuple[str, ...] = (
    "c-code",
    "c-name",
    "c-qty",
    "c-cost",
    "c-last",
    "c-mv",
    "c-pl",
)


def _kpis(total: str, market: str, cash: str) -> str:
    """渲染两段式 KPI：资产总额独占一行，持仓总额与现金并排。

    功能：设计规范 §5.2 —— 三列等分时 28px 的金额会被裁，故用两段式：
          主数字（资产总额）满宽、次数字两列 16px；只写中文标签，不出字段名。
    参数：
        total: 已渲染的资产总额（`_money_cell` 的输出）。
        market: 已渲染的持仓总额。
        cash: 已渲染的现金。
    返回：
        `div.kpis` 的 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    return (
        '<div class="kpis">'
        '<p class="kpi kpi--lead">'
        '<span class="kpi-label">资产总额</span>'
        f'<span class="kpi-lead">{total}</span></p>'
        '<div class="kpi-pair">'
        '<p class="kpi"><span class="kpi-label">持仓总额</span>'
        f'<span class="kpi-small">{market}</span></p>'
        '<p class="kpi"><span class="kpi-label">现金</span>'
        f'<span class="kpi-small">{cash}</span></p>'
        "</div></div>"
    )


def _grid_table(caption: str, body_rows: Sequence[str]) -> str:
    """渲染 7 列持仓明细表（colgroup 定宽、仅横线、空仓只给一行）。

    功能：设计规范 §5.3 的列序与对齐在此一次写死：代码/名称左对齐，其余右对齐
          并走等宽数字；`colgroup` 按 §3 的配比定宽防裁切；空仓时只给一行
          `colspan="7"` 的灰字，且不画表头。
    参数：
        caption: 读屏用的表说明（视觉隐藏）。
        body_rows: 已拼好的 `<tr>` 字符串列表；空列表表示空仓。
    返回：
        `table.grid` 的 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    cols = "".join(f'<col class="{name}">' for name in _GRID_COLS)
    cells = []
    for index, text in enumerate(_GRID_HEAD):
        cls = ' class="is-num"' if index else ""
        cells.append(f'<th scope="col"{cls}>{esc(text)}</th>')
    head = f"<thead><tr>{''.join(cells)}</tr></thead>" if body_rows else ""
    body = (
        f"<tbody>{''.join(body_rows)}</tbody>"
        if body_rows
        else '<tbody><tr><td class="empty" colspan="7">当前空仓</td></tr></tbody>'
    )
    return (
        f'<table class="grid"><caption class="sr-only">{esc(caption)}</caption>'
        f"<colgroup>{cols}</colgroup>{head}{body}</table>"
    )


def _grid_row(row: dict[str, Any]) -> str:
    """拼一行持仓明细（7 列，顺序与 `_GRID_HEAD` 一致）。

    功能：代码走等宽字体；名称带 `title` 全文、超长省略；金额列右对齐。
    参数：
        row: 明细行（code/name/qty/cost_total_cents/last_cents/
             market_value_cents/profit_cents）。
    返回：
        `<tr>` 的 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    name = str(row.get("name") or "—")
    return (
        "<tr>"
        f'<td class="is-mono">{esc(row.get("code"))}</td>'
        f'<td class="cell-name" title="{esc(name)}">{esc(name)}</td>'
        f'<td class="is-num">{_thousands(row.get("qty"))}</td>'
        f'<td class="is-num">{money(_cost_px(row))}</td>'
        f'<td class="is-num">{money(row.get("last_cents"))}</td>'
        f'<td class="is-num">{money(row.get("market_value_cents"))}</td>'
        f"{_cell_num(row.get('profit_cents'), sign_color=True)}"
        "</tr>"
    )


def _card_meta(rows: Sequence[dict[str, Any]]) -> str:
    """生成卡头右侧小字：只数与浮盈亏合计。

    功能：正数带「+」并走 `.up`（红），负数带「−」并走 `.down`（绿），
          0 用正文色——颜色不单独承载信息，符号先说话。
    参数：
        rows: 该账户的明细行。
    返回：
        `span.card__meta-text` 的 HTML（无明细时为「0 只 · 浮盈亏 0.00」）。
    异常：无。
    副作用：无（纯函数）。
    """
    count = len(rows)
    profit = sum(int(row.get("profit_cents") or 0) for row in rows)
    if profit > 0:
        text, cls = f"+{money(profit)}", " up"
    elif profit < 0:
        text, cls = f"−{money(-profit)}", " down"
    else:
        text, cls = money(0), ""
    return (
        f'<span class="card__meta-text">{count} 只 · 浮盈亏 '
        f'<span class="num{cls}">{text}</span></span>'
    )


def _holdings_card(
    *,
    account_id: str,
    title: str,
    badge_html: str,
    meta: str,
    total: str,
    market: str,
    cash: str,
    body_html: str,
    note: str = "",
) -> str:
    """渲染一位交易员的持仓卡片：卡头 + 两段式 KPI + 明细区。

    功能：三张卡共用同一结构；服务端渲染与 /static/portfolio-date.js 的客户端
          重建必须逐字一致，改这里要同步改 JS（切换交易日时整块替换）。
    参数：
        account_id: 账户主键（写成 data-account）。
        title: 交易员显示名。
        badge_html: 来源徽标（快照/重算/不可用）；旧路径可为空串。
        meta: 卡头右侧小字（只数 · 浮盈亏）。
        total/market/cash: 三个 KPI 的已渲染值。
        body_html: 明细区 HTML（7 列表、空仓一行、或「该日数据不可用」）。
        note: 不可用原因等一行提示；空串表示不显示。
    返回：
        `article.trader-block` 的 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    warn = f'<p class="card__warn" role="status">{esc(note)}</p>' if note else ""
    return (
        f'<article class="trader-block" data-account="{esc(account_id)}">'
        '<header class="card__head">'
        f'<h3 class="trader-block__title">{esc(title)}</h3>'
        f'<span class="card__meta">{badge_html}{meta}</span>'
        "</header>" + _kpis(total, market, cash) + warn + body_html + "</article>"
    )


def _launch_dock() -> str:
    """渲染固定在视口右下角的单个「更新数据」按钮（需求 §一②，W137b 定文案）。

    功能：只输出一个按钮 + 定位容器，**不含任何说明文字**：
          用户 2026-12-20 否决了首版的悬浮卡片——容器不再有背景、圆角、边框、
          阴影与内边距，也不再挂「等价命令 / 数据日」两行旁注。定位与尺寸全部
          由 page-fixes.css 的 `.launch-dock`（`position: fixed`，距右/距下 24px）
          与 app.css 的 `.btn`（`min-height: var(--target-min)`，可点目标 ≥44px）承担；
          按钮内不再有 `launch-dock__btn` 这类附加类，外观就是一颗原生的主按钮。
          W137b（用户口径）：文案固定四个字「更新数据」，不写日期、命令与状态小字。
    参数：无。
    返回：
        `div.launch-dock` 包一个 `button#run-launch` 的 HTML（无旁注节点）。
    异常：无。
    副作用：无（纯函数）。
    """
    return (
        '<div class="launch-dock">'
        '<button type="button" class="btn btn--primary" '
        'id="run-launch">更新数据</button>'
        "</div>"
    )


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
    """渲染一位交易员的持仓卡片（无来源标注的旧路径）。

    功能：顶部三数取 account 表现金与持仓明细的市值之和；任一持仓当日无收盘价
          （last_cents 为 None）时，持仓总额与资产总额一律「—」并在卡内注明原因，
          绝不拿 0 或成本价顶替。空仓同样出这一块，明细区写「当前空仓」。
    参数：
        account_id: account 表主键，用于 data-account 标记。
        trader: account.trader 列原值（标题兜底用）。
        cash_cents: 该账户现金（整数分），None 表示读不到。
        rows: 该账户的 holding 明细行。
    返回：
        `article.trader-block` 的 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    title = _trader_title(account_id, trader)
    missing_price = any(row.get("last_cents") is None for row in rows)
    market_sum = sum(int(row.get("market_value_cents") or 0) for row in rows)
    if missing_price or cash_cents is None:
        total_cell = _money_cell(None)
        market_cell = _money_cell(None) if missing_price else _money_cell(market_sum)
    else:
        total_cell = _money_cell(int(cash_cents) + market_sum)
        market_cell = _money_cell(market_sum)
    note = "缺当日收盘价，资产总额与持仓总额暂不计算" if missing_price else ""
    return _holdings_card(
        account_id=account_id,
        title=title,
        badge_html="",
        meta=_card_meta(rows),
        total=total_cell,
        market=market_cell,
        cash=_money_cell(cash_cents),
        body_html=_grid_table(f"{title}持仓明细", [_grid_row(row) for row in rows]),
        note=note,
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
    # W144：有了「按交易日取资产与持仓」的只读报表就优先用它——它自带来源
    # （快照/重算/不可用）与不可用原因，页面要如实标出来源；报表整体不可用
    # （ok=False）才退回下面按 account/holding 两表画的旧路径。
    portfolio = ui.get("portfolio") or {}
    # 三个账户全都不可用（真库当前就是这种状态：净值与成交都还没有行）时，
    # 退回旧分块路径——account 表的现金与 holding 的建仓成本仍是真实数据，
    # 整页只剩三行「该日数据不可用」没有任何信息量。
    portfolio_accounts = portfolio.get("accounts") or []
    if portfolio.get("ok") and any(
        str(row.get("source")) != "unavailable" for row in portfolio_accounts
    ):
        return _portfolio_blocks(portfolio)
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
    return "".join(blocks)


# 来源标记：中文三态，页面上不出现字段名、函数名或英文状态值（W144）
_PORTFOLIO_SOURCE_BADGES: dict[str, tuple[str, str]] = {
    "snapshot": ("ok", "快照"),
    "replay": ("running", "重算"),
    "unavailable": ("fail", "不可用"),
}


def _portfolio_source_badge(source: Any) -> str:
    """渲染「这一个数字是哪来的」短标记：快照 / 重算 / 不可用。

    功能：同一块看板里，当日有净值快照就直接用快照，历史日没有快照则按流水
          重算——两种来源的可信度不同，页面必须让人一眼看出来源；来源值未知
          时不画徽标，绝不猜。标记只写中文。
    参数：
        source: 报表里每个账户的 source 值（snapshot / replay / unavailable）。
    返回：
        `span.badge` 的 HTML；未知来源返回空串。
    异常：无。
    副作用：无（纯函数）。
    """
    kind_text = _PORTFOLIO_SOURCE_BADGES.get(str(source or ""))
    if kind_text is None:
        return ""
    return _badge(kind_text[0], kind_text[1])


def _money_cell(cents: int | None) -> str:
    """把分金额渲染成指标卡里的数值片段（金额走等宽数字样式）。

    功能：None 一律「—」，有值才包 `<span class="num">`——页面不得用 0 冒充缺数。
    参数：
        cents: 整数分金额，None 表示该日算不出。
    返回：
        已渲染的数值 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    text = money(cents)
    return text if text == "—" else f'<span class="num">{text}</span>'


def _cost_px(row: dict[str, Any]) -> int | None:
    """由明细行的成本总额与股数反算每股成本（整数分）。

    功能：报表给的是成本总额，页面 7 列里要「成本价」；用整数除法还原，
          股数为 0 或缺失时返回 None（不让页面出现 0 成本）。
    参数：
        row: 明细行（含 qty 与 cost_total_cents）。
    返回：
        每股成本（整数分）；算不出时 None。
    异常：无（内部消化类型错误，按 None 处理）。
    副作用：无（纯函数）。
    """
    try:
        qty = int(row.get("qty") or 0)
        cost_total = int(row.get("cost_total_cents") or 0)
    except (TypeError, ValueError):
        return None
    if qty <= 0:
        return None
    return cost_total // qty


def _portfolio_trader_block(
    account: dict[str, Any], rows: Sequence[dict[str, Any]]
) -> str:
    """渲染一位交易员的「按交易日」卡片：来源徽标 + 两段式 KPI + 7 列明细。

    功能：数字直接取报表算好的现金/持仓市值/总资产，页面不二次加总，免得两边
          各算一遍；报表判定算不出（source=unavailable）时三个数一律「—」、
          明细区写「该日数据不可用」并在卡内给原因，绝不显示 0。
    参数：
        account: 报表 accounts 里的一项（account_id/trader/cash_cents/
                 market_value_cents/total_asset_cents/source/reason）。
        rows: 该账户的明细行。
    返回：
        `article.trader-block` 的 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    account_id = str(account.get("account_id") or "")
    title = _trader_title(account_id, account.get("trader"))
    source = str(account.get("source") or "")
    usable = source in ("snapshot", "replay")
    if usable:
        total_cell = _money_cell(account.get("total_asset_cents"))
        market_cell = _money_cell(account.get("market_value_cents"))
        cash_cell = _money_cell(account.get("cash_cents"))
        body_html = _grid_table(f"{title}持仓明细", [_grid_row(row) for row in rows])
        meta = _card_meta(rows)
    else:
        total_cell = market_cell = cash_cell = _money_cell(None)
        body_html = '<p class="card__empty">该日数据不可用</p>'
        meta = ""
    return _holdings_card(
        account_id=account_id,
        title=title,
        badge_html=_portfolio_source_badge(source),
        meta=meta,
        total=total_cell,
        market=market_cell,
        cash=cash_cell,
        body_html=body_html,
        note="" if usable else str(account.get("reason") or ""),
    )


def _portfolio_blocks(payload: dict[str, Any]) -> str:
    """把「按交易日报表」渲染成三张交易员卡片。

    功能：以报表 accounts 为卡片清单（三账户就是三张），明细按账户分组；
          报表没给某账户时不画空占位，宁可少一张也不编数据。
          按 account_id 升序出块：与 account 表的 `ORDER BY id` 一致，
          页面块顺序与库内顺序永远对得上（客户端重建也按同一顺序）。
    参数：
        payload: `sources.read_portfolio_on()` 的返回体（ok=True）。
    返回：
        三张 `article.trader-block` 拼接的 HTML；无账户时给区块级空态。
    异常：无。
    副作用：无（纯函数）。
    """
    accounts = sorted(
        (item for item in payload.get("accounts") or [] if isinstance(item, dict)),
        key=lambda item: str(item.get("account_id")),
    )
    if not accounts:
        return _empty_state(
            "数据未接入 · 持仓为空",
            "该交易日的资产与持仓报表没有账户行，按空态呈现，不画示例持仓。",
            "报表账户数 → 0",
        )
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in payload.get("holdings") or []:
        if isinstance(row, dict):
            grouped.setdefault(str(row.get("account_id")), []).append(row)
    return "".join(
        _portfolio_trader_block(
            account, grouped.get(str(account.get("account_id")), [])
        )
        for account in accounts
    )


def _topbar_tools(payload: dict[str, Any], selected: str, data_day: str) -> str:
    """渲染顶栏右侧工具区：交易日下拉 + 数据日短标签 + 读屏状态位。

    功能：下拉选项来自报表的可用日期清单（能出数的日期），倒序、默认选中当前日；
          清单读不到时禁用下拉，不画点不动的假控件。切换只替换持仓三张卡，
          不整页刷新（/static/portfolio-date.js）。
    参数：
        payload: `sources.read_portfolio_on()` 的返回体。
        selected: 当前展示的交易日（YYYY-MM-DD）。
        data_day: 数据日短标签文字（如「12-18」）。
    返回：
        顶栏工具区 HTML（label + select + chip + 状态位）。
    异常：无。
    副作用：无（纯函数）。
    """
    dates = [str(item) for item in payload.get("available_dates") or []]
    dates.sort(reverse=True)
    if not dates:
        options = f'<option value="{esc(selected)}">{esc(selected or "—")}</option>'
        select = f'<select class="select datesel" id="dateFilter" disabled>{options}</select>'
    else:
        options = "".join(
            f'<option value="{esc(day)}"'
            f"{' selected' if day == selected else ''}>{esc(day)}</option>"
            for day in dates
        )
        select = f'<select class="select datesel" id="dateFilter">{options}</select>'
    chip = f'<span class="chip" id="dataChip">数据日 {esc(data_day)}</span>'
    status = (
        '<span class="date-status sr-only" id="dateStatus" '
        'role="status" aria-live="polite"></span>'
    )
    return (
        '<label class="sr-only" for="dateFilter">交易日</label>'
        + select
        + chip
        + status
    )


def _date_filter(payload: dict[str, Any], selected: str, data_day: str = "") -> str:
    """顶栏日期筛选（保留旧名，供既有调用与测试使用）。

    功能：等价于 `_topbar_tools()` 的薄包装——W147 的测试直接调 `_date_filter`，
          W149 把控件搬进顶栏后仍保留这个名字，避免无故改别人的调用点。
    参数：
        payload: `sources.read_portfolio_on()` 的返回体。
        selected: 当前展示的交易日。
        data_day: 数据日短标签文字；省略时取 selected 的 MM-DD。
    返回：
        工具区 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    short = data_day or (selected[5:] if len(selected) >= 10 else selected)
    return _topbar_tools(payload, selected, short)


def _page_index(snap: dict[str, Any]) -> str:
    """渲染首页：持仓情况一块 + 右下角「更新数据」。

    功能：需求单 2026-12-21 §一.2 要求首页去掉「资金曲线」整块（标题、
          图表、数据表全部不出现），只保留持仓情况；三张交易员卡由
          `.cards` 单列样式从上到下排列（样式在 page-fixes.css）。
          视觉上没有大标题（h1 只给读屏），区块标题不带编号、不带 kicker；
          顶栏与左侧竖栏由 `_shell` 统一提供。
          每个数字仍可追溯到 SQLite 或磁盘产物，读不到即空态。
    参数：
        snap: collect_snapshot()+_attach_ui_data() 的快照字典。
    返回：
        首页正文 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    ui = _ui_data(snap)
    # 持仓与资产按交易日取（W144）：交易日、来源标记与数字都来自同一份报表，
    # 切换日期由 /static/portfolio-date.js 走 GET /api/portfolio?date=… 局部替换。
    portfolio = ui.get("portfolio") or {}
    selected = str(portfolio.get("date") or snap.get("as_of") or "")
    short_day = selected[5:] if len(selected) >= 10 else selected
    price_note = f"收盘价取 {selected}" if selected else "收盘价取最新交易日"
    body = (
        '<h1 class="sr-only">投资看板 · 持仓与资金</h1>'
        '<section class="section" aria-labelledby="holdingsTitle">'
        + _sec_head("持仓情况", price_note, "holdingsTitle")
        + '<div class="cards" id="holdingsBody" aria-busy="false">'
        + _holdings_section(snap)
        + "</div></section>"
        + _launch_dock()
        # 浮动按钮是 position:fixed，末尾留一行等高占位，避免压住最后一块内容
        + '<div class="launch-dock__spacer" aria-hidden="true"></div>'
    )
    return _shell(
        "/",
        "首页",
        _topbar_tools(portfolio, selected, short_day),
        body,
        snap["as_of"],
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
        f'<th class="is-num">{esc(text)}</th>'
        if index in nums
        else f"<th>{esc(text)}</th>"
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
    return (
        f'<td class="is-mono">{esc(code)}<span class="cell-sub">{esc(name)}</span></td>'
    )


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
        (
            "账户",
            "标的",
            "数量",
            "成本价",
            "最新价",
            "市值",
            "浮动盈亏",
            "止损价",
            "买入日",
        ),
        rows,
        numeric_cols=(2, 3, 4, 5, 6, 7),
    )


def _curve_block(
    ui: dict[str, Any],
    limit: int | None = None,
    caption: str | None = None,
) -> str:
    """渲染资金曲线区。

    功能：有净值序列才画点；没有就如实空态，绝不画示意曲线。
    参数：
        ui: ui_data 字典。
        limit: 只显示最近几个交易日；None 表示全部。
        caption: 表的说明文字；None 用默认口径（含 equity_curve 表名）。
                 首页不允许出现表名，故由调用方传入中文口径。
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
        table_caption = (
            caption or "来源：equity_curve 表逐日净值 · 分母为三账户本金合计"
        )
        if caption is None and limit is not None and 0 < limit < len(points):
            table_caption = f"最近 {limit} 个交易日 · " + table_caption
        return _data_table(
            table_caption, ("日期", "总资产", "净值%"), rows, numeric_cols=(1, 2)
        )
    reason = equity.get("error") or "净值序列尚未落库"
    return (
        '<div class="curve-empty">'
        '<div class="curve-empty__title">数据未接入 · 曲线为空</div>'
        '<p class="curve-empty__body">'
        f'{esc(reason)}。<span class="num">account</span> 表只有期初本金与当前现金，'
        "没有逐日净值历史；此处空态，不画任何点。"
        "</p>"
        "</div>"
    )


def _curve_note(ui: dict[str, Any]) -> str:
    """生成「资金曲线」右侧一行灰注：三账户合计与较本金涨跌。

    功能：有净值点就写「三账户合计 x · 净值%」，没有就如实写「净值序列尚未落库」；
          不写表名、不写行数。
    参数：
        ui: ui_data 字典。
    返回：
        纯文本说明（不含 HTML）。
    异常：无。
    副作用：无（纯函数）。
    """
    equity = ui.get("equity") or {}
    points = equity.get("points") or []
    if not (equity.get("ok") and points):
        return "净值序列尚未落库"
    last = points[-1]
    return (
        f"三账户合计 {money(last.get('total_asset_cents'))} · "
        f"{last.get('nav_pct') or '—'}"
    )


def _curve_svg(points: Sequence[dict[str, Any]]) -> str:
    """把净值点画成满宽 SVG：3 条水平网格、日期刻度、可聚焦数据点。

    功能：纵轴按数据实际区间铺开（不从 0 起时在轴旁标出区间极值，不静默截断）；
          无图例；每个数据点 `tabindex="0"` 且带 `<title>`，键盘可读；
          纵轴单位写「万元」，横轴最多 3 个日期刻度。
    参数：
        points: 净值点列表（date / total_asset_cents / nav_pct）。
    返回：
        `<svg class="curve-svg">` 的 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    width, height = 1120, 240
    pad_l, pad_r, pad_t, pad_b = 76, 16, 18, 34
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b
    values = [int(point.get("total_asset_cents") or 0) for point in points]
    low, high = min(values), max(values)
    if low == high:
        low, high = low - 1, high + 1
    span = high - low

    def y_of(value: int) -> float:
        return pad_t + plot_h - (value - low) / span * plot_h

    count = len(points)
    step = plot_w / (count - 1) if count > 1 else 0.0
    x_of = [
        pad_l + (plot_w / 2 if count == 1 else step * index) for index in range(count)
    ]

    parts: list[str] = []
    for frac, value in ((0.0, high), (0.5, (high + low) // 2), (1.0, low)):
        gy = y_of(value)
        parts.append(
            f'<line class="curve-grid" x1="{pad_l}" y1="{gy:.1f}" '
            f'x2="{width - pad_r}" y2="{gy:.1f}"></line>'
        )
        parts.append(
            f'<text class="curve-axis" x="{pad_l - 10}" y="{gy + 4:.1f}" '
            f'text-anchor="end">{value / 1_000_000:,.1f}</text>'
        )
    parts.append(
        f'<text class="curve-axis" x="{pad_l - 10}" y="{pad_t - 4}" '
        'text-anchor="end">万元</text>'
    )

    if count > 1:
        line = " ".join(f"{x_of[i]:.1f},{y_of(values[i]):.1f}" for i in range(count))
        area = (
            f"{x_of[0]:.1f},{pad_t + plot_h:.1f} " + line + " "
            f"{x_of[-1]:.1f},{pad_t + plot_h:.1f}"
        )
        parts.append(f'<polygon class="curve-area" points="{area}"></polygon>')
        parts.append(f'<polyline class="curve-line" points="{line}"></polyline>')

    for index, point in enumerate(points):
        cx, cy = x_of[index], y_of(values[index])
        label = f"{point.get('date')} · {money(point.get('total_asset_cents'))}"
        parts.append(
            f'<circle class="curve-dot" cx="{cx:.1f}" cy="{cy:.1f}" r="4" '
            f'tabindex="0" role="img" aria-label="{esc(label)}" '
            f'focusable="true"><title>{esc(label)}</title></circle>'
        )

    ticks = [0] if count == 1 else sorted({0, count // 2, count - 1})
    for index in ticks:
        day = str(points[index].get("date") or "")
        parts.append(
            f'<text class="curve-tick" x="{x_of[index]:.1f}" '
            f'y="{height - 12}" text-anchor="middle">{esc(day[5:] or day)}</text>'
        )
    return (
        f'<svg class="curve-svg" viewBox="0 0 {width} {height}" '
        'role="img" aria-label="三账户合计资金曲线" '
        'preserveAspectRatio="none">' + "".join(parts) + "</svg>"
    )


def _curve_card(ui: dict[str, Any]) -> str:
    """渲染资金曲线卡：SVG + 同数据的读屏兜底表（无数据则空态）。

    功能：有净值点才画；没有就如实空态，绝不画示意曲线。
    参数：
        ui: ui_data 字典。
    返回：
        `div.card.card--chart` 的 HTML，或无数据时的空态 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    equity = ui.get("equity") or {}
    points = equity.get("points") or []
    if not (equity.get("ok") and points):
        return (
            '<div class="curve-empty">'
            '<div class="curve-empty__title">数据未接入 · 曲线为空</div>'
            '<p class="curve-empty__body">'
            f"{esc(equity.get('error') or '净值序列尚未落库')}。"
            "此处空态，不画任何点。</p></div>"
        )
    rows = [
        "<tr>"
        f"<td>{esc(point.get('date'))}</td>"
        f'<td class="is-num">{money(point.get("total_asset_cents"))}</td>'
        f'<td class="is-num">{esc(point.get("nav_pct"))}</td>'
        "</tr>"
        for point in points
    ]
    table = (
        '<table class="sr-only"><caption>资金曲线数据（与上图同源）</caption>'
        '<thead><tr><th scope="col">日期</th><th scope="col">总资产</th>'
        '<th scope="col">净值</th></tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table>"
    )
    return f'<div class="card card--chart">{_curve_svg(points)}{table}</div>'


def _trades_table(
    ui: dict[str, Any],
    caption: str,
    only_as_of: str | None = None,
    only_account: str | None = None,
) -> str:
    """渲染成交流水表（trade 表真实行）。

    功能：逐行给出日期、标的、方向、数量、成交价、净额/成本、费用、操作类型；
          可按交易日筛出「当日成交」、按账户筛出「该交易员的历史成交」。
    参数：
        ui: ui_data 字典。
        caption: 表格说明。
        only_as_of: 只保留该交易日的行；None 表示全部。
        only_account: 只保留该账户的行；None 表示全部。
    返回：
        表格 HTML；无匹配行时返回空串。
    异常：无。
    副作用：无（纯函数）。
    """
    rows = []
    for row in _trade_rows(ui, only_as_of=only_as_of, only_account=only_account):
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
            + f"<td>{esc(row.get('side'))}</td>"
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
        f"来源：trader_<id>_<日期>.json · 三账户合计 · 数据日 {_plans_as_of(ui)}",
        (
            "交易员",
            "总资产",
            "当日盈亏",
            "当日%",
            "累计盈亏",
            "现金",
            "持仓市值",
            "候选数",
        ),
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
    return _data_table(
        caption,
        ("口径", "A", "B", "C", "D", "合计"),
        rows,
        numeric_cols=(1, 2, 3, 4, 5),
    )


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
            '<span class="num">screen_&lt;日期&gt;.json</span> 读不到，故不显示漏斗。'
            "不拿旧日期数字顶替。",
            "数据日 screen_<YYYYMMDD>.json → 未生成",
        )
    layers = screen.get("funnel")
    if not layers:
        return _empty_state(
            "screen 产物不含逐层剔除明细",
            '本日 <span class="num">screen_&lt;日期&gt;.json</span> 没有 '
            '<span class="num">funnel</span> 键，故不显示漏斗；'
            "要出漏斗须先重跑 screen 落盘分层明细。",
            "screen_<YYYYMMDD>.json → 无 funnel 键",
        )
    rows = []
    for layer in layers:
        reasons = layer.get("reasons") or {}
        parts = [
            f'{esc(key)} <span class="num">{_thousands(value)}</span>'
            for key, value in reasons.items()
        ]
        reason_html = "；".join(parts) if parts else "—"
        rows.append(
            "<tr>"
            f"<td>{esc(layer.get('stage') or '—')}</td>"
            f'<td class="is-num">{_thousands(layer.get("in"))}</td>'
            f'<td class="is-num">{_thousands(layer.get("out"))}</td>'
            f'<td class="is-num">{_thousands(layer.get("dropped"))}</td>'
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
            "候选来自三份 trader 产物："
            + "；".join(esc(text) for text in counts)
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
    dates = sorted(
        {str(row.get("trade_date")) for row in trades if row.get("trade_date")}
    )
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
            f"<td>{esc(row.get('close_reason'))}</td>"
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


def _watchlist_parts(
    ui: dict[str, Any],
) -> tuple[str, int, str | None, str | None]:
    """取 08 段观察名单的三态信息（render 只读 ui_data，不再查库）。

    功能：`server._attach_ui_data` 把 sources.read_watchlist_summary() 的结果放在
          ui["watchlist"]（state/rows/as_of/error/footer）；本函数只做取键与兜底，
          未注入时按 missing 处理并给出真实原因串。
    参数：
        ui: server 注入的真实数据块。
    返回：
        (state, rows, as_of, error)：state 为 "ok" | "empty" | "missing"。
    异常：无。
    副作用：无（纯函数）。
    """
    entry = ui.get("watchlist")
    if not isinstance(entry, dict):
        return "missing", 0, None, "server 未注入 watchlist 读取结果"
    state = str(entry.get("state") or "missing")
    rows = int(entry.get("rows") or 0)
    as_of = entry.get("as_of")
    error = entry.get("error")
    return (
        state,
        rows,
        str(as_of) if as_of else None,
        str(error) if error else None,
    )


def _watchlist_block(ui: dict[str, Any]) -> str:
    """渲染 08 段观察名单的三态（§13.14）：ok 摘要 / empty / missing。

    功能：ok 只给「观察名单 N 只 · 最新 as_of 日期」一行摘要，不列逐只明细；
          empty 与 missing 走 `_empty_state`，缺态原因串取自读取器的真实 error。
    参数：
        ui: server 注入的真实数据块。
    返回：
        本段区块内部 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    state, rows, as_of, error = _watchlist_parts(ui)
    if state == "ok":
        # 只给行数与最新 as_of 摘要，逐只明细不在本段数据源内（§13.14）

        as_of_text = as_of or "⏤"
        return (
            '<p>观察名单 <span class="num">'
            f"{rows}</span> 只 · 最新 as_of "
            f'<span class="num">{esc(as_of_text)}</span></p>'
        )
    if state == "empty":
        return _empty_state(
            "观察名单暂无数据",
            "valuation_watchlist 表存在但 0 行（灌库尚未写入）。",
            "valuation_watchlist → 0 行",
        )
    footer = (
        "库不存在"
        if (error or "").startswith("库不存在")
        else "pct_watchlist → 表不存在"
    )
    return _empty_state(
        "观察名单暂无来源",
        '<span class="num">pct_watchlist</span> 依赖估值三套表与分位数据，'
        f"当前库里未建对应表。<br>原因：{esc(error or '读取失败')}",
        footer,
    )


# ============ 选股页 / 交易情况页 ============


def _trade_rows(
    ui: dict[str, Any],
    *,
    only_as_of: str | None = None,
    only_account: str | None = None,
) -> list[dict[str, Any]]:
    """筛出成交流水行（可按交易日、账户过滤）。

    功能：统一 trade 表行过滤口径，供表格渲染与分组计数共用；
          行不是字典时跳过，字段缺失按原值比较，不猜值。
    参数：
        ui: ui_data 字典。
        only_as_of: 只留该交易日；None 表示不过滤。
        only_account: 只留该账户；None 表示不过滤。
    返回：
        命中的成交行列表（保持读取器给的倒序）。
    异常：无。
    副作用：无（纯函数）。
    """
    rows: list[dict[str, Any]] = []
    for row in (ui.get("trades") or {}).get("rows") or []:
        if not isinstance(row, dict):
            continue
        if only_as_of is not None and str(row.get("trade_date")) != only_as_of:
            continue
        if only_account is not None and str(row.get("account_id")) != only_account:
            continue
        rows.append(row)
    return rows


def _trader_group(
    account_id: str,
    title: str,
    meta_html: str,
    body_html: str,
    block: str,
) -> str:
    """渲染某一主区块内的一位交易员分组卡。

    功能：交易情况页三块主内容都按三账户分组，组卡沿用首页 `.trader-block`
          的卡片骨架（卡片头 + 正文），用 data-account / data-block 标明归属。
    参数：
        account_id: 账户主键（rightlong / leftlong / right）。
        title: 交易员中文显示名。
        meta_html: 卡头右侧已渲染的徽标/说明 HTML。
        body_html: 卡内正文 HTML。
        block: 所属主区块键（today / plan / history）。
    返回：
        `article.trader-block` 的 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    return (
        f'<article class="trader-block" data-account="{esc(account_id)}" '
        f'data-block="{esc(block)}">'
        '<header class="card__head">'
        f'<h3 class="trader-block__title">{esc(title)}</h3>'
        f'<span class="card__meta">{meta_html}</span>'
        "</header>"
        f"{body_html}"
        "</article>"
    )


def _portfolio_account_parts(
    portfolio: dict[str, Any], account_id: str
) -> dict[str, Any] | None:
    """从「按交易日资产与持仓报表」里取某账户的资产三数与持仓明细。

    功能：报表有该账户时优先用它（自带来源徽标与不可用原因）；来源可用时
          三个资产数字原样取报表，不二次加总；不可用时三数留「—」并给原因。
    参数：
        portfolio: ui_data["portfolio"] 报表字典。
        account_id: 账户主键。
    返回：
        分组素材字典（usable/badge/meta/kpis/rows/note）；报表没有该账户返回 None。
    异常：无。
    副作用：无（纯函数）。
    """
    for item in portfolio.get("accounts") or []:
        if not isinstance(item, dict) or str(item.get("account_id")) != account_id:
            continue
        source = str(item.get("source") or "")
        badge = _portfolio_source_badge(source)
        if source not in ("snapshot", "replay"):
            reason = str(item.get("reason") or "该日数据不可用")
            return {
                "usable": False,
                "badge": badge,
                "meta": "",
                "kpis": _kpis(_money_cell(None), _money_cell(None), _money_cell(None)),
                "rows": [],
                "note": reason,
            }
        rows = [
            row
            for row in portfolio.get("holdings") or []
            if isinstance(row, dict) and str(row.get("account_id")) == account_id
        ]
        return {
            "usable": True,
            "badge": badge,
            "meta": _card_meta(rows),
            "kpis": _kpis(
                _money_cell(item.get("total_asset_cents")),
                _money_cell(item.get("market_value_cents")),
                _money_cell(item.get("cash_cents")),
            ),
            "rows": rows,
            "note": "",
        }
    return None


def _legacy_account_parts(ui: dict[str, Any], account_id: str) -> dict[str, Any]:
    """报表不可用时，退回 account / holding 两表取某账户的资产三数与明细。

    功能：现金取 account 表；持仓市值按 holding 明细求和，任一持仓缺收盘价
          时资产总额与持仓总额一律「—」并写明原因（与首页旧路径同口径）。
    参数：
        ui: ui_data 字典。
        account_id: 账户主键。
    返回：
        分组素材字典（usable/badge/meta/kpis/rows/note）。
    异常：无。
    副作用：无（纯函数）。
    """
    accounts = (ui.get("accounts") or {}).get("rows") or []
    account = next(
        (
            row
            for row in accounts
            if isinstance(row, dict) and str(row.get("id")) == account_id
        ),
        None,
    )
    if account is None:
        return {
            "usable": False,
            "badge": "",
            "meta": "",
            "kpis": _kpis(_money_cell(None), _money_cell(None), _money_cell(None)),
            "rows": [],
            "note": "account 表无此账户",
        }
    rows = [
        row
        for row in (ui.get("holdings") or {}).get("rows") or []
        if isinstance(row, dict) and str(row.get("account_id")) == account_id
    ]
    cash = account.get("cash_cents")
    missing_price = any(row.get("last_cents") is None for row in rows)
    market_sum = sum(int(row.get("market_value_cents") or 0) for row in rows)
    market_cell = _money_cell(None) if missing_price else _money_cell(market_sum)
    total_cell = (
        _money_cell(None)
        if missing_price or cash is None
        else _money_cell(int(cash) + market_sum)
    )
    note = "缺当日收盘价，资产总额与持仓总额暂不计算" if missing_price else ""
    return {
        "usable": True,
        "badge": "",
        "meta": _card_meta(rows),
        "kpis": _kpis(total_cell, market_cell, _money_cell(cash)),
        "rows": rows,
        "note": note,
    }


def _today_account_parts(ui: dict[str, Any], account_id: str) -> dict[str, Any]:
    """取某账户在「当天交易情况」里要展示的资产三数、来源徽标与持仓明细。

    功能：优先用按交易日资产报表；报表整体不可用或没有该账户时退回
          account / holding 两表旧路径。
    参数：
        ui: ui_data 字典。
        account_id: 账户主键。
    返回：
        分组素材字典（usable/badge/meta/kpis/rows/note）。
    异常：无。
    副作用：无（纯函数）。
    """
    portfolio = ui.get("portfolio")
    if isinstance(portfolio, dict) and portfolio.get("ok"):
        parts = _portfolio_account_parts(portfolio, account_id)
        if parts is not None:
            return parts
    return _legacy_account_parts(ui, account_id)


def _plan_summary(ui: dict[str, Any], account_id: str) -> dict[str, Any] | None:
    """取某账户交易员产物里的摘要（当日/累计盈亏来源）。

    功能：只认读取成功（ok=True）的产物条目；找不到时返回 None，页面据此留空。
    参数：
        ui: ui_data 字典。
        account_id: 账户主键，与 trader_id 对齐。
    返回：
        摘要字典；产物未落盘或读取失败时为 None。
    异常：无。
    副作用：无（纯函数）。
    """
    for trader in (ui.get("plans") or {}).get("traders") or []:
        if not isinstance(trader, dict):
            continue
        if str(trader.get("trader_id")) != account_id or not trader.get("ok"):
            continue
        summary = trader.get("summary")
        return summary if isinstance(summary, dict) else {}
    return None


def _signed_money(cents: Any) -> str:
    """把盈亏金额渲染成带符号与涨跌色的数字片段。

    功能：正数带「+」走 .up，负数带「−」走 .down（A 股红涨绿跌），
          零用正文色，None 显示「—」；不出现 0 冒充缺数。
    参数：
        cents: 整数分金额或 None。
    返回：
        `span.num` 的 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    if cents is None:
        return '<span class="num">—</span>'
    value = int(cents)
    if value > 0:
        return f'<span class="num up">+{money(value)}</span>'
    if value < 0:
        return f'<span class="num down">−{money(-value)}</span>'
    return f'<span class="num">{money(0)}</span>'


def _pnl_meta(ui: dict[str, Any], account_id: str) -> str:
    """渲染卡头里的当日/累计盈亏一行小字。

    功能：盈亏取交易员产物摘要；产物缺失时返回空串（不写示例金额）。
    参数：
        ui: ui_data 字典。
        account_id: 账户主键。
    返回：
        `span.card__meta-text` 的 HTML 或空串。
    异常：无。
    副作用：无（纯函数）。
    """
    summary = _plan_summary(ui, account_id)
    if summary is None:
        return ""
    return (
        '<span class="card__meta-text">'
        f"当日盈亏 {_signed_money(summary.get('profit_day_cents'))} · "
        f"累计盈亏 {_signed_money(summary.get('profit_cum_cents'))}</span>"
    )


def _plan_entry(ui: dict[str, Any], account_id: str) -> dict[str, Any] | None:
    """在交易员计划产物里找某账户的条目。

    功能：按 trader_id 匹配 ui["plans"]["traders"]；找不到返回 None。
    参数：
        ui: ui_data 字典。
        account_id: 账户主键。
    返回：
        该交易员条目字典或 None。
    异常：无。
    副作用：无（纯函数）。
    """
    for trader in (ui.get("plans") or {}).get("traders") or []:
        if isinstance(trader, dict) and str(trader.get("trader_id")) == account_id:
            return trader
    return None


def _plan_order_row(order: dict[str, Any], side: str, kind: str) -> str:
    """拼一条明日计划挂单行（交易员已在分组卡标题上，不再重复列）。

    功能：卖出/买入统一行结构；数量与价格走数字列，说明列给 reason。
    参数：
        order: 单条挂单字典（code/name/qty/price_cents/exec_date/reason）。
        side: "卖出" 或 "买入"。
        kind: 卖出取 op_type + close_reason，买入取 plan（顺延已加注）。
    返回：
        `<tr>` 字符串。
    异常：无。
    副作用：无（纯函数）。
    """
    return (
        "<tr>"
        f"<td>{esc(side)}</td>"
        + _symbol_cell(order.get("code"), order.get("name"))
        + f"<td>{esc(kind)}</td>"
        f'<td class="is-num">{_thousands(order.get("qty"))}</td>'
        f'<td class="is-num">{money(order.get("price_cents"))}</td>'
        f'<td class="is-mono">{esc(order.get("exec_date"))}</td>'
        f"<td>{esc(order.get('reason'))}</td>"
        "</tr>"
    )


def _plan_rows(entry: dict[str, Any]) -> list[str]:
    """把一位交易员的卖出单与买入单拼成表格行列表。

    功能：卖出单标 op_type/close_reason，买入单标 plan；deferred 单加「顺延」。
    参数：
        entry: 交易员条目（含 sell_orders / buy_orders）。
    返回：
        `<tr>` 字符串列表；无挂单时为空列表。
    异常：无。
    副作用：无（纯函数）。
    """
    rows: list[str] = []
    for order in entry.get("sell_orders") or []:
        if not isinstance(order, dict):
            continue
        kind = str(order.get("op_type") or "")
        reason = str(order.get("close_reason") or order.get("reason") or "")
        rows.append(_plan_order_row(order, "卖出", f"{kind} {reason}".strip()))
    for order in entry.get("buy_orders") or []:
        if not isinstance(order, dict):
            continue
        plan = str(order.get("plan") or "")
        if order.get("deferred"):
            plan = f"{plan} · 顺延".strip()
        rows.append(_plan_order_row(order, "买入", plan))
    return rows


def _today_account_card(
    ui: dict[str, Any], as_of: str, account_id: str, title: str
) -> str:
    """渲染「当天交易情况」里的一位交易员分组卡。

    功能：卡内给资产三数、当日成交（按本交易日与该账户过滤）与当前持仓明细；
          当日无成交、该日数据不可用时按空态写明原因，不补示例数字。
    参数：
        ui: ui_data 字典。
        as_of: 数据日（用于筛「当日成交」）。
        account_id: 账户主键。
        title: 交易员中文显示名。
    返回：
        `article.trader-block` 的 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    parts = _today_account_parts(ui, account_id)
    trade_block = ui.get("trades") or {}
    table = _trades_table(
        ui,
        f"trade 表 · {title} · 本交易日 {as_of}",
        only_as_of=as_of,
        only_account=account_id,
    )
    if table:
        trades_html = table
    else:
        reason = str(
            trade_block.get("error") or f"trade 表本交易日（{as_of}）无该账户成交。"
        )
        trades_html = _empty("当日无成交记录", f"原因：{esc(reason)}。")
    if parts["usable"]:
        holdings_html = _grid_table(
            f"{title}持仓明细", [_grid_row(row) for row in parts["rows"]]
        )
    else:
        holdings_html = '<p class="card__empty">该日数据不可用</p>'
    warn = (
        f'<p class="card__warn" role="status">{esc(parts["note"])}</p>'
        if parts["note"]
        else ""
    )
    body = (
        parts["kpis"]
        + warn
        + f'<h4 class="group-label">当日成交</h4>{trades_html}'
        + f'<h4 class="group-label">当前持仓</h4>{holdings_html}'
    )
    meta = parts["badge"] + parts["meta"] + _pnl_meta(ui, account_id)
    return _trader_group(account_id, title, meta, body, "today")


def _plan_account_card(ui: dict[str, Any], account_id: str, title: str) -> str:
    """渲染「明日交易计划」里的一位交易员分组卡。

    功能：只用该账户交易员产物的 sell_orders / buy_orders；产物未落盘、
          读取失败或确实没有挂单时按空态写明原因。
    参数：
        ui: ui_data 字典。
        account_id: 账户主键。
        title: 交易员中文显示名。
    返回：
        `article.trader-block` 的 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    entry = _plan_entry(ui, account_id)
    if entry is None or not entry.get("ok"):
        reason = str((entry or {}).get("error") or "交易员计划产物未落盘")
        body = _empty("明日计划暂无来源", f"原因：{esc(reason)}。")
        return _trader_group(account_id, title, "", body, "plan")
    rows = _plan_rows(entry)
    if rows:
        body = _data_table(
            f"来源：trader_{account_id}_{esc(entry.get('as_of'))}.json 的 orders",
            ("方向", "标的", "类型/计划", "数量", "价格", "执行日", "说明"),
            rows,
            numeric_cols=(3, 4),
        )
    else:
        body = _empty("明日无挂单", "该交易员产物 orders 为空：0 条卖出 / 0 条买入。")
    meta = f'<span class="num">计划日 {esc(entry.get("as_of"))}</span>'
    return _trader_group(account_id, title, meta, body, "plan")


def _history_account_card(ui: dict[str, Any], account_id: str, title: str) -> str:
    """渲染「历史交易数据」里的一位交易员分组卡。

    功能：成交流水按账户过滤、保持读取器给的交易日倒序；无成交或读取失败
          时按空态写明真实原因，不画示例行。
    参数：
        ui: ui_data 字典。
        account_id: 账户主键。
        title: 交易员中文显示名。
    返回：
        `article.trader-block` 的 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    trade_block = ui.get("trades") or {}
    rows = _trade_rows(ui, only_account=account_id)
    table = _trades_table(
        ui, f"trade 表 · {title} · 按交易日倒序", only_account=account_id
    )
    if table:
        body = table
        meta = f'<span class="num">{len(rows)} 笔</span>'
    else:
        reason = str(trade_block.get("error") or "trade 表无该账户成交行")
        body = _empty("暂无成交记录", f"原因：{esc(reason)}。")
        meta = ""
    return _trader_group(account_id, title, meta, body, "history")


def _trading_block(
    ui: dict[str, Any],
    as_of: str,
    *,
    block: str,
    num: str,
    title: str,
    note: str,
) -> str:
    """渲染交易情况页的一个主区块（标题 + 三账户分组卡）。

    功能：三个主区块结构相同，只是标题/说明与取数口径不同；账户顺序固定
          为 config.ACCOUNT_IDS（右长 / 左长 / 右交）。
    参数：
        ui: ui_data 字典。
        as_of: 数据日。
        block: 区块键（today / plan / history）。
        num: 区块编号（01 / 02 / 03）。
        title: 区块标题。
        note: 区块右侧一行说明。
    返回：
        `<section class="section">` 的 HTML。
    异常：
        KeyError: block 不是三个键之一时抛出。
    副作用：无（纯函数）。
    """
    cards = []
    for account_id in config.ACCOUNT_IDS:
        name = _trader_title(account_id, None)
        if block == "today":
            cards.append(_today_account_card(ui, as_of, account_id, name))
        elif block == "plan":
            cards.append(_plan_account_card(ui, account_id, name))
        elif block == "history":
            cards.append(_history_account_card(ui, account_id, name))
        else:
            raise KeyError(block)
    anchor = f"trade-{block}"
    return (
        f'<section class="section" aria-labelledby="{esc(anchor)}">'
        + _section_head(num, title, note, anchor=anchor)
        + f'<div class="cards">{"".join(cards)}</div>'
        + "</section>"
    )


def _screen_sections(ui: dict[str, Any]) -> list[str]:
    """拼选股页四块主内容（分档计数 / 筛选漏斗 / A 档清单 / 观察名单）。

    功能：原交易情况页 05–08 四块原样迁到选股页，数值全部来自 ui_data 的
          screen / plans / watchlist；读不到就按空态写明原因。
    参数：
        ui: ui_data 字典。
    返回：
        四个 `<section>` 字符串的列表。
    异常：无。
    副作用：无（纯函数）。
    """
    return [
        '<section class="section" aria-labelledby="screen-counts">'
        + _section_head(
            "01",
            "选股结果 · 口径选择",
            "切换会改变下方全部数字",
            anchor="screen-counts",
        )
        + (
            _screen_counts(ui)
            or _empty_state(
                "当日 screen 产物未落盘",
                '<span class="num">screen_&lt;日期&gt;.json</span> 读不到，故不显示分档数字。'
                "不拿旧日期数字顶替。",
                "数据日 screen_<YYYYMMDD>.json → 未生成",
            )
        )
        + "</section>",
        '<section class="section" aria-labelledby="screen-funnel">'
        + _section_head(
            "02",
            "筛选取舍漏斗",
            "每一层剔除数量必须闭合到 A+B+C+D",
            anchor="screen-funnel",
        )
        + _funnel_block(ui)
        + "</section>",
        '<section class="section" aria-labelledby="screen-a">'
        + _section_head("03", "A 档清单（可买）", "按资金流强度降序", anchor="screen-a")
        + _screen_candidates(ui)
        + "</section>",
        '<section class="section" aria-labelledby="screen-watchlist">'
        + _section_head(
            "04",
            "pct_watchlist 观察名单",
            "上限 40 为硬阈值",
            anchor="screen-watchlist",
        )
        + _watchlist_block(ui)
        + "</section>",
    ]


def _page_trading(snap: dict[str, Any]) -> str:
    """渲染交易情况页：按交易员分组的当天交易、明日计划、历史成交三块。

    功能：用户 2027-01-02 拍板只留三块主内容（当天交易情况 / 明日交易计划 /
          历史交易数据），每块按三账户分组；选股内容已迁到 /screen。
    参数：
        snap: collect_snapshot()+_attach_ui_data() 的快照字典。
    返回：
        交易情况页整页 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    ui = _ui_data(snap)
    as_of = str(snap["as_of"])
    blocks = (
        ("today", "01", "当天交易情况", "按交易员分组：资产、当日成交与当前持仓"),
        ("plan", "02", "明日交易计划", "按交易员分组：来自三份交易员产物的次日挂单"),
        ("history", "03", "历史交易数据", "按交易员分组：成交流水按交易日倒序"),
    )
    sections = "".join(
        _trading_block(ui, as_of, block=block, num=num, title=title, note=note)
        for block, num, title, note in blocks
    )
    body = (
        '<div class="pagehead">'
        f'<span class="pagehead__kicker">数据日 {esc(as_of)} · 跑批日 {esc(snap["run_date"])}</span>'
        '<div class="pagehead__row"><h1 class="pagehead__title">'
        "当天交易 · 明日计划 · 历史成交</h1></div>"
        '<p class="pagehead__dek">'
        "按交易员分组：当天成交与持仓、明日挂单计划、历史成交流水。"
        "没有来源的账户如实空态，不估算、不补示例。"
        "</p>"
        "</div>"
        + sections
        + _footline(
            (
                "数据来源：持仓快照 · 交易员计划产物 · trade 成交流水",
                "缺失显示「—」；不估算总资产，不拿旧日期顶替",
            )
        )
    )
    has_trades = bool(_trade_rows(ui))
    kind, label = ("full", "有成交数据") if has_trades else ("none", "暂无成交数据")
    meta_html = f'{_badge(kind, label)}<span class="num">数据日 {esc(as_of)}</span>'
    return _shell("/trading", "交易情况", meta_html, body, as_of)


def _page_screen(snap: dict[str, Any]) -> str:
    """渲染选股页：分档计数、筛选漏斗、A 档清单、观察名单四块。

    功能：用户 2027-01-02 拍板把选股内容从交易情况页单列成独立菜单页；
          四块数值与 read_screen(as_of) / read_watchlist_summary() 一致。
    参数：
        snap: collect_snapshot()+_attach_ui_data() 的快照字典。
    返回：
        选股页整页 HTML。
    异常：无。
    副作用：无（纯函数）。
    """
    ui = _ui_data(snap)
    screen = ui.get("screen") or {}
    body = (
        '<div class="pagehead">'
        f'<span class="pagehead__kicker">数据日 {esc(snap["as_of"])} · 跑批日 {esc(snap["run_date"])}</span>'
        '<div class="pagehead__row"><h1 class="pagehead__title">'
        "选股结果 · 筛选漏斗 · 观察名单</h1></div>"
        '<p class="pagehead__dek">'
        "选股分档、逐层剔除、A 档清单与观察名单；数字全部来自当日产物，缺则空态。"
        "</p>"
        "</div>"
        + "".join(_screen_sections(ui))
        + _footline(
            (
                "数据来源：当日选股产物 · 观察名单摘要",
                "两口径并列不可相加；空态不拿旧日期顶替",
            )
        )
    )
    ok = bool(screen.get("ok"))
    meta_html = (
        f"{_badge('full', '选股产物已落盘') if ok else _badge('none', '选股产物未落盘')}"
        f'<span class="num">数据日 {esc(snap["as_of"])}</span>'
    )
    return _shell("/screen", "选股", meta_html, body, snap["as_of"])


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
        return _empty(
            "口径沿革读不到", esc(cal["error"] or "caliber 表 0 行")
        ), "caliber 表无数据"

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
            f"<strong>{esc(row['value'])}</strong>{aff}"
            f"{(' · ' + esc(row['reason'])) if row['reason'] else ''}"
            "</div></div>"
        )
    return (
        f'<div class="timeline">{"".join(tl_items)}</div>',
        f"caliber 表实读 {len(rows)} 行",
    )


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
        return _empty(
            "当前无缺口文件", "data_hub 目录下没有 gaps_*.json。"
        ), "gaps_*.json 0 份"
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
        kind, text = mapping.get(
            str(item.get("status")), ("none", str(item.get("status")))
        )
        downstream = "是" if item.get("blocks_downstream") else "否"
        rows.append(
            "<tr>"
            f'<td class="cell-strong">{esc(item.get("label"))}'
            f'<span class="cell-sub">{esc(item.get("key"))} · {esc(item.get("stage"))}</span></td>'
            f"<td>{_badge(kind, text)}</td>"
            f'<td class="is-num">{downstream}</td>'
            f"<td>{esc(item.get('message'))}</td>"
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
    return _data_table(
        caption, ("项", "状态", "阻断下游", "说明"), rows, numeric_cols=(2,)
    )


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
    mode_block = _mode_block(ui) or _empty_state(
        "当日 screen 产物未落盘",
        '三段划分写在 <span class="num">screen_&lt;日期&gt;.json</span> 的 '
        '<span class="num">m1_mode</span> 里；该文件当日读不到，故不列只数。'
        "跨段数字不可拼接比较。",
        "screen_<YYYYMMDD>.json → 未生成",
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
        f"{_badge('lite', '存在口径断点') if has_break else _badge('none', '无断点')}"
        f'<span class="num">数据日 {esc(snap["as_of"])}</span>'
    )
    return _shell("/issues", "异常与待办", meta_html, body, snap["as_of"])


# ============ 对外入口 ============


_PAGE_BUILDERS = {
    "/": _page_index,
    "/index": _page_index,
    "/trading": _page_trading,
    "/screen": _page_screen,
    "/issues": _page_issues,
}


def render_page(snapshot: dict[str, Any], route: str) -> str:
    """按路由渲染整页 HTML。

    功能：四页共用一套快照，分派到各自的构建函数。
    参数：
        snapshot: collect_snapshot() 的返回。
        route: "/"、"/index"、"/trading"、"/screen" 或 "/issues"。
    返回：
        整页 HTML 字符串。
    异常：
        KeyError: route 不在四页之内时抛出，由 HTTP 层转 404。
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
