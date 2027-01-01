"""首页「右下角单按钮」口径守卫（W137，用户否决首版悬浮卡片后定稿）。

功能：
    用户 2026-12-20 否决首版「悬浮卡片 + 等价命令 + 数据日旁注」的样式，要求
    右下角只留**一个纯按钮**，文案固定为「启动最新交易日复盘」，页面上不再出现
    命令、`--commit`、流程箭头、守则类说明。本模块把这三条钉成回归：
      ① 首页只出现一个 `#run-launch` 按钮，可见文案逐字等于「启动最新交易日复盘」；
      ② 首页 HTML 不含任何一条被禁文案（含 `python -m stockgroup`、`--commit`、
         `仅限只读`、`不提交`、`完整流水线`、`采集行情 →`、`→ 数据门禁`、
         `真跑一次`、`流水线`）；
      ③ 按钮容器里没有任何说明节点（`launch-dock__note` / `launch-dock__row` /
         `launchNote` / `launchDate` / `<p class="launch-dock…`），且 CSS 的
         `.launch-dock` 不再画卡片外观（背景/边框/圆角/阴影/内边距）。

边界：
    - 只读 HTTP 响应与静态文件，不写库、不写 `data/`；
    - 起停一个只绑 127.0.0.1 的临时服务（`port=0`），不占固定端口；
    - 断言写成「有这条文本就红」的形态：文案一旦被加回来，用例立刻失败，
      不会因为构件改名而静默通过。

异常：
    任一口径被破坏即 AssertionError，消息里给出实际文本片段与被禁串。
副作用：
    起停一次本机回环 HTTP 服务；只读文件。
"""

from __future__ import annotations

import http.client
import re
import threading
from pathlib import Path
from typing import Any

import pytest

UI_DIR: Path = Path(__file__).resolve().parents[2] / "stockgroup" / "ui"
CSS_PATH: Path = UI_DIR / "static" / "page-fixes.css"
JS_PATH: Path = UI_DIR / "static" / "run-panel.js"

# 按钮文案（W137b 用户口径：就叫「更新数据」，不加日期、命令与状态小字）
BUTTON_LABEL: str = "更新数据"

# 首页不得出现的文案：一条都不许有
FORBIDDEN_SNIPPETS: tuple[str, ...] = (
    "python -m stockgroup",
    "--commit",
    "仅限只读",
    "不提交",
    "完整流水线",
    "采集行情 →",
    "→ 数据门禁",
    "真跑一次",
    "流水线",
    "启动复盘",
    "启动最新交易日复盘",
)

# 卡片式说明节点：容器里出现任何一个都算回到被否决的样式
CARD_NODE_MARKERS: tuple[str, ...] = (
    "launch-dock__note",
    "launch-dock__row",
    "launch-dock__date",
    "launchNote",
    "launchDate",
    '<p class="launch-dock',
)


def _request(
    port: int,
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """向临时服务发一次 HTTP 请求。

    功能：用标准库 `http.client` 直连 127.0.0.1:<port>。
    参数：
        port: 临时服务实际监听端口。
        method: HTTP 方法。
        path: 请求路径。
        headers: 额外请求头。
        body: 请求体字节。
    返回：(状态码, 小写化响应头字典, 响应体字节)。
    异常：连不上时抛 ConnectionError。
    副作用：回环网络一次；连接用完即关。
    """
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        payload = resp.read()
        headers_out = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, headers_out, payload
    except OSError as exc:
        raise ConnectionError(f"无法连接 127.0.0.1:{port}：{exc}") from exc
    finally:
        conn.close()


@pytest.fixture(scope="module")
def running_server() -> Any:
    """起一个只绑回环的临时 UI 服务供本模块复用。

    功能：调用 `create_server(port=0)` 让系统分配空闲端口，后台线程提供服务。
    参数：无。
    返回：生成器，产出 (绑定地址, 端口)。
    异常：绑定失败由 `create_server` 抛出。
    副作用：启动并关闭一次 HTTP 服务；仅监听 127.0.0.1。
    """
    from stockgroup.ui.server import create_server

    server = create_server(port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[0], server.server_address[1]
    try:
        yield host, port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _home_html(port: int) -> str:
    """取首页 HTML 文本。

    功能：给三条用例一个统一的取数口，顺带断言状态码与 UTF-8 可解。
    参数：
        port: 临时服务端口。
    返回：首页 HTML 文本。
    异常：非 200 或解码失败时 AssertionError。
    副作用：回环网络一次。
    """
    status, _headers, payload = _request(port, "GET", "/")
    assert status == 200, f"首页应 200，实际 {status}"
    return payload.decode("utf-8")


def test_home_has_exactly_one_run_launch_button(
    running_server: tuple[str, int],
) -> None:
    """首页只出现一个 `#run-launch`，按钮可见文案逐字等于「更新数据」。

    三条断言都对着「用户看到的那个按钮」：
      ① `id="run-launch"` 在整页恰好 1 处（多一个就红）；
      ② 该按钮开标签里不带 `disabled`（默认可点）；
      ③ 开标签与闭标签之间的可见文本 strip 后**逐字等于**固定文案。
    """
    _host, port = running_server
    text = _home_html(port)

    assert text.count('id="run-launch"') == 1, f"首页必须恰好有 1 个 #run-launch，实际 {
        text.count('id="run-launch"')
    } 个"
    match = re.search(
        r'<button[^>]*id="run-launch"[^>]*>(.*?)</button>', text, re.DOTALL
    )
    assert match is not None, "首页缺少 #run-launch 按钮"
    assert "disabled" not in match.group(0).split(">")[0], (
        f"按钮不应默认 disabled：{match.group(0)}"
    )
    assert match.group(1).strip() == BUTTON_LABEL, (
        f"按钮可见文案必须逐字等于「{BUTTON_LABEL}」，实际「{match.group(1).strip()}」"
    )


def test_home_contains_no_forbidden_copy(running_server: tuple[str, int]) -> None:
    """首页 HTML 不得出现任何一条被禁文案（命令、--commit、流程说明、守则类）。"""
    _host, port = running_server
    text = _home_html(port)

    hits = [snippet for snippet in FORBIDDEN_SNIPPETS if snippet in text]
    assert hits == [], f"首页仍出现被禁文案：{hits}"

    # 反向锚：旧占位符与旧标题也不许回来
    for legacy in ("&lt;当日&gt;", "启动今日复盘", "真跑复盘并落库"):
        assert legacy not in text, f"首页残留旧文案「{legacy}」"


def test_launch_dock_renders_no_card_notes(running_server: tuple[str, int]) -> None:
    """按钮容器里没有说明节点——回到「容器 + 旁注」的卡片形态就会红。

    判据不是「某个 class 不存在」这一类空断言，而是逐条扫被否决的节点特征：
    说明行（`launch-dock__note`）、日期行（`launch-dock__date`）、
    横排容器（`launch-dock__row`）、脚本引用的 id（`launchNote`/`launchDate`）、
    以及任何 `<p class="launch-dock…` 段落。文案一旦被加回来，这些特征会同步出现。
    """
    _host, port = running_server
    text = _home_html(port)

    hits = [marker for marker in CARD_NODE_MARKERS if marker in text]
    assert hits == [], f"按钮容器里仍渲染说明节点：{hits}"

    # 容器内除了那一个按钮，不该再有别的元素
    dock = re.search(r'<div class="launch-dock"[^>]*>(.*?)</div>', text, re.DOTALL)
    assert dock is not None, "首页缺少 div.launch-dock 容器"
    inner = dock.group(1)
    assert inner.count("<button") == 1, f"容器内必须只有一个按钮，实际 {inner}"
    assert "<span" not in inner and "<p" not in inner, f"容器内不得有文字节点：{inner}"


def test_launch_dock_css_has_no_card_chrome() -> None:
    """CSS 的 `.launch-dock` 只负责定位：不得再有背景/边框/圆角/阴影/内边距。

    用户否决的是「悬浮**卡片**」，若样式层仍留着 `background`/`box-shadow`/
    `padding`，页面看起来还是卡片——故这条与 HTML 侧的口径成对守住。
    """
    css = CSS_PATH.read_text(encoding="utf-8")
    block = re.search(r"\.launch-dock\s*\{(.*?)\}", css, re.DOTALL)
    assert block is not None, "page-fixes.css 缺少 .launch-dock 规则"
    body = block.group(1)

    # 允许显式「清零」式写法（background: none / border: 0 / padding: 0 …），
    # 因为那正是「把卡片外观去掉」的写法；不允许的是任何**非中性**取值。
    neutral = {
        "background": {"none", "transparent", "unset", "initial"},
        "border": {"0", "none", "unset", "initial"},
        "border-radius": {"0", "unset", "initial"},
        "box-shadow": {"none", "unset", "initial"},
        "padding": {"0", "unset", "initial"},
    }
    for prop, allowed in neutral.items():
        for found in re.finditer(rf"(?m)^\s*{prop}\s*:\s*([^;]+);", body):
            value = found.group(1).strip()
            assert value in allowed, (
                f".launch-dock 仍保留卡片外观：{prop}: {value}（只允许 "
                f"{sorted(allowed)}）：{body}"
            )
    assert re.search(r"(?m)^\s*position\s*:\s*fixed\s*;", body), "容器必须固定在视口"
    assert "right: var(--space-6)" in body, "按钮容器距右 24px（--space-6）"
    assert "bottom: var(--space-6)" in body, "按钮容器距下 24px（--space-6）"


# ============ W139b：首页删「行情层交付」与「近 5 日净值」两块 ============

# 首页正文（<main> 内）不得出现的词：过程数据与表名一律不许露在页面上
BODY_FORBIDDEN_WORDS: tuple[str, ...] = (
    "bar",
    "tradable_pool",
    "equity_curve",
    "日 K 行数",
    "全池标的",
    "可交易池",
    "近 5 个交易日",
    "近5个交易日",
)

# W149 起「数据日」短标签与 `.card__meta` 小字是设计稿 §4 规定的骨架一部分，
# 不再是「过程数据残留」，因此从正文禁用词里移出；改由下面两条用例精确定位它们出现的位置。


def _main_body(text: str) -> str:
    """从整页 HTML 里取出 <main> 正文段。

    功能：把「正文」与页面骨架（顶栏、弹窗、脚本）分开——W139b 的禁用词
          只约束正文，弹窗里允许出现一次「数据日」。
    参数：
        text: 整页 HTML 文本。
    返回：<main class="page" id="main"> 与 </main> 之间的内容。
    异常：找不到正文容器时 AssertionError。
    副作用：无。
    """
    match = re.search(r'<main class="page" id="main">(.*?)</main>', text, re.DOTALL)
    assert match is not None, '首页缺少 <main class="page" id="main"> 容器'
    return match.group(1)


def test_home_body_has_no_process_words(running_server: tuple[str, int]) -> None:
    """首页正文对「行情层交付」「近 5 日净值」两块留下的词零命中。

    判据是逐个词计数为 0：删块时漏掉一句小字、一个表名，这条立刻红。
    """
    _host, port = running_server
    body = _main_body(_home_html(port))

    counts = {word: body.count(word) for word in BODY_FORBIDDEN_WORDS}
    hit = {word: n for word, n in counts.items() if n}
    assert hit == {}, f"首页正文仍残留被删块的词：{hit}"


def test_home_keeps_only_holdings(running_server: tuple[str, int]) -> None:
    """W301 改判（需求单 2026-12-21 §一.2 / A-02）：
    首页去掉「资金曲线」整块后只保留「持仓情况」——旧标题一个都不许回来，
    资金曲线的标题、锚点、SVG 也不许出现；三块持仓与明细表仍在，不是把整页删空。
    """
    _host, port = running_server
    body = _main_body(_home_html(port))

    assert "持仓情况" in body, "首页缺「持仓情况」板块"
    assert "资金曲线" not in body, "首页不应再有「资金曲线」板块"
    assert "curveTitle" not in body, "首页不应再有资金曲线的锚点"
    assert 'class="curve-svg"' not in body, "首页不应再有资金曲线 SVG"
    for gone in ("最新行情层交付", "近 5 个交易日净值"):
        assert gone not in body, f"首页仍保留旧板块「{gone}」"
    # 持仓三块与明细表都还在，不是把整页删空
    assert body.count('data-account="') == 3, "持仓应按三位交易员分三块"
    assert body.count("<table") >= 1, "删块后仍应至少保留持仓明细表"


def test_data_day_chip_lives_in_topbar_not_body(
    running_server: tuple[str, int],
) -> None:
    """W149+W184：数据日短标签只因在顶栏骨架，正文与弹窗里一处都不许出现。

    判据分四层：①顶栏有 `#dataChip` 且写着「数据日 MM-DD」且仅 1 个；
    ②整页「数据日」恰好 1 处（只剩顶栏 chip）；③正文零命中；
    ④弹窗数据日行（.modal__dateline）已按经理 21:14 裁定删除，整页不得再出现。
    """
    _host, port = running_server
    text = _home_html(port)

    chip = re.search(
        r'<span class="chip" id="dataChip">数据日 ([0-9]{2}-[0-9]{2})</span>', text
    )
    assert chip is not None, "顶栏缺数据日短标签（#dataChip）"
    chip_count = text.count('id="dataChip"')
    assert chip_count == 1, (
        f"顶栏数据日短标签 #dataChip 应有且仅有 1 个，实际 {chip_count} 个"
    )
    assert text.count("数据日") == 1, (
        f"「数据日」应只在顶栏 chip 出现 1 处，实际 {text.count('数据日')} 处"
    )
    assert "数据日" not in _main_body(text), "「数据日」不应出现在正文"
    assert "modal__dateline" not in text, (
        "弹窗数据日行（.modal__dateline）已删除，整页不应再出现（W184，经理 21:14 裁定）"
    )


def test_dialog_completed_state_shows_one_line_and_close_only(
    running_server: tuple[str, int],
) -> None:
    """已完成数据更新时（W319 极简）：弹窗只留一行「已更新到当前最新」+ 一个「确认」按钮。

    判据分三层：
      ① 骨架里有 `#runDone` / `#runDoneText` 两个节点（没有这两行就红）；
      ② 脚本走 `completed === true` 分支，写固定文案「已更新到当前最新」，
         并隐藏二次启动（`launchInDlg`）与终止（`abortBtn`）两个按钮；
      ③ 脚本任何位置都不出现 `--force` 与 `body.reason`——后端 reason 里带着
         `run … --force` 的命令原文，回显就等于把命令行贴给用户。
    """
    _host, port = running_server
    html = _home_html(port)
    js = JS_PATH.read_text(encoding="utf-8")

    assert 'id="runDone"' in html, "弹窗缺完成态容器 #runDone"
    assert 'id="runDoneText"' in html, "弹窗缺完成态文案节点 #runDoneText"
    assert "completed === true" in js, "脚本必须区分 completed=true 的完成态回包"
    assert 'var COMPLETE_LINE = "已更新到当前最新"' in js, (
        "W319：完成态文案须逐字为「已更新到当前最新」"
    )
    assert '"已完成 " + day' not in js, "W319：完成态不再按日期拼文案"
    assert 'show(byId("launchInDlg"), false)' in js, "完成态必须隐藏二次启动按钮"
    assert 'show(byId("abortBtn"), false)' in js, "完成态必须隐藏终止按钮"
    assert 'show(byId("runDlgHead"), !complete)' in js, (
        "W319：完成态标题栏须整块隐藏（showCompleteChrome）"
    )
    assert 'show(byId("runDlgFoot"), !complete)' in js, (
        "W319：完成态底部按钮须整块隐藏（showCompleteChrome）"
    )
    assert "--force" not in js, "脚本不得回显后端 reason 里的 --force 命令原文"
    assert "body.reason" not in js, "脚本不得把后端 reason 原文写进页面"


def test_dialog_running_state_keeps_stage_list(running_server: tuple[str, int]) -> None:
    """真开跑（202）时仍走「总体进度 + 9 个分项阶段」那套，不许被完成态吞掉。"""
    _host, port = running_server
    html = _home_html(port)
    js = JS_PATH.read_text(encoding="utf-8")

    assert 'id="stepList"' in html, "弹窗缺阶段列表容器 #stepList"
    assert 'id="progressWrap"' in html, "弹窗缺总体进度容器 #progressWrap"
    assert 'aria-valuemax="9"' in html, "总体进度必须是 9 个阶段"
    assert "renderChecking();" in js, "点击后先出「检查中」态"
    assert "renderSteps(view);" in js, "开跑后必须按进度渲染阶段列表"
    assert "startPolling();" in js, "开跑后必须开始轮询"


def test_dialog_failure_copy_has_no_stack(running_server: tuple[str, int]) -> None:
    """失败态只说「更新失败」+ 一行可读原因，不贴 traceback 与文件路径。"""
    js = JS_PATH.read_text(encoding="utf-8")

    assert '"更新失败"' in js, "失败标题须逐字为「更新失败」"
    for leak in ("Traceback", "stack", ".py", "\\", "/data/"):
        assert leak not in js, f"失败文案不得含 {leak!r} 这类技术细节"
