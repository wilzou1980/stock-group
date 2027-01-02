"""UI 前端口径：启动复盘前端脚本与弹窗接线（W68）。

功能：验证 `run-panel.js` 可由 /static 白名单取到、三页引用它且带弹窗骨架、
      首页「启动复盘」按钮不再是永久 disabled、脚本不含内联事件或假数字。
参数：无（常量见下方）。
返回：无（pytest 收集）。
异常：任一边界被破坏即 AssertionError，消息给出实际值与期望值。
副作用：起停一个只绑 127.0.0.1 的临时服务（端口 0），只读文件，不写库、不写 data/。
"""

from __future__ import annotations

import http.client
import re
import threading
from pathlib import Path
from typing import Any

import pytest

UI_DIR: Path = Path(__file__).resolve().parents[2] / "stockgroup" / "ui"
JS_PATH: Path = UI_DIR / "static" / "run-panel.js"

# 原型里的写死示例金额：前端脚本里也一个都不许出现
FAKE_VALUES: tuple[str, ...] = (
    "592,122.02",
    "204,254.27",
    "187,867.75",
    "356,900.00",
    "235,222.02",
)


def _request(
    port: int,
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """向临时服务发一次 HTTP 请求。

    功能：用标准库 http.client 直连 127.0.0.1:<port>，返回状态码、响应头、响应体。
    参数：
        port: 临时服务实际监听端口。
        method: HTTP 方法。
        path: 请求路径。
        headers: 额外请求头。
        body: 请求体字节。
    返回：
        (状态码, 小写化响应头字典, 响应体字节)。
    异常：
        ConnectionError: 服务未起来。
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

    功能：调用 create_server(port=0)，后台线程提供服务。
    参数：无。
    返回：生成器，产出 (绑定地址, 端口)。
    异常：绑定失败由 create_server 抛出。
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


def test_static_serves_run_panel_js(running_server: tuple[str, int]) -> None:
    """前端脚本必须从 /static/run-panel.js 取到，且 MIME 是 JavaScript。"""
    _host, port = running_server
    status, headers, payload = _request(port, "GET", "/static/run-panel.js")
    assert status == 200, f"/static/run-panel.js 必须 200，实际 {status}"
    assert headers.get("content-type", "").startswith("text/javascript"), headers.get(
        "content-type"
    )
    text = payload.decode("utf-8")
    assert 'fetch("/api/run"' in text, "脚本必须调用真实写入口 POST /api/run"
    assert "/api/run-status" in text, "脚本必须轮询只读端点 /api/run-status"
    assert 'method: "POST"' in text, "启动请求必须是 POST"


def test_three_pages_include_script_and_dialog(running_server: tuple[str, int]) -> None:
    """四页都要引入外部脚本并带弹窗骨架，且不再出现「尚未引入前端脚本」。"""
    _host, port = running_server
    for path in ("/", "/trading", "/screen", "/issues"):
        status, _headers, payload = _request(port, "GET", path)
        assert status == 200, f"{path} 必须 200，实际 {status}"
        text = payload.decode("utf-8")
        assert '<script src="/static/run-panel.js" defer></script>' in text, (
            f"{path} 缺外部脚本引用"
        )
        assert 'id="runDialog"' in text, f"{path} 缺启动复盘弹窗骨架"
        assert 'id="launchInDlg"' in text, f"{path} 弹窗缺二次启动按钮"
        assert "尚未引入前端脚本" not in text, (
            f"{path} 仍留着旧文案「尚未引入前端脚本」"
        )
        assert "按钮暂不可点" not in text, f"{path} 仍留着旧文案「按钮暂不可点」"


def test_home_launch_button_is_enabled_and_wired(
    running_server: tuple[str, int],
) -> None:
    """首页按钮不再永久 disabled，文案逐字为「更新数据」，且带 id 供脚本绑定。"""
    _host, port = running_server
    status, _headers, payload = _request(port, "GET", "/")
    assert status == 200
    text = payload.decode("utf-8")
    m = re.search(r'<button[^>]*id="run-launch"[^>]*>更新数据</button>', text)
    assert m is not None, "首页缺 id=run-launch 的「更新数据」按钮"
    assert "disabled" not in m.group(0), f"按钮不应默认 disabled：{m.group(0)}"
    assert text.count('id="run-launch"') == 1, "run-launch 必须恰好 1 处"


def test_js_has_no_inline_event_handlers_or_inner_html() -> None:
    """前端脚本不得靠内联 onclick/on* 或 innerHTML 拼 DOM（CSP 与 XSS 口径）。"""
    text = JS_PATH.read_text(encoding="utf-8")
    assert re.search(r"\bon[a-z]+\s*=\s*\"[^\"]*\"", text) is None, (
        "脚本里出现内联事件属性"
    )
    assert "innerHTML" not in text, (
        "脚本不得使用 innerHTML（应用 textContent + DOM API）"
    )
    assert "eval(" not in text, "脚本不得使用 eval"


def test_js_has_no_fake_values_or_emoji() -> None:
    """脚本里不得出现原型假金额、也不得用 emoji 充当图标。"""
    text = JS_PATH.read_text(encoding="utf-8")
    for fake in FAKE_VALUES:
        assert fake not in text, f"脚本出现原型假值 {fake!r}"
    emoji = re.compile("[\U0001f300-\U0001faff\u2600-\u27bf]")
    assert emoji.search(text) is None, "脚本不得含 emoji"


def test_page_fixes_hides_hidden_elements(running_server: tuple[str, int]) -> None:
    """page-fixes.css 必须给出 [hidden] 规则，否则弹窗初始会把内容全露出来。"""
    _host, port = running_server
    _status, _headers, payload = _request(port, "GET", "/static/page-fixes.css")
    text = payload.decode("utf-8")
    assert re.search(r"\[hidden\]\s*\{\s*display:\s*none\s*!important;\s*\}", text), (
        "缺 [hidden] 兜底规则"
    )


def test_csp_still_allows_same_origin_script(running_server: tuple[str, int]) -> None:
    """CSP 仍是 script-src 'self'（外链同源脚本可加载，内联脚本仍被拦）。"""
    _host, port = running_server
    _status, headers, _payload = _request(port, "GET", "/")
    csp = headers.get("content-security-policy", "")
    assert "script-src 'self'" in csp, f"CSP 缺 script-src 'self'：{csp}"
    assert "'unsafe-eval'" not in csp


def test_js_failure_title_uses_exit_code_from_progress() -> None:
    """失败标题的 exit_code 只信进度文件（契约 §9.1），不得自己写死数字。"""
    text = JS_PATH.read_text(encoding="utf-8")
    assert "prog.exit_code" in text, "失败标题必须读进度文件的 exit_code"
    assert 'typeof exitCode === "number"' in text, "exit_code 为 null 时不应括注"
    assert "失败于「" in text, "失败标题须写明失败阶段名（需求 B-06）"
    assert "(prog && prog.error && prog.error.stage)" in text, (
        "失败阶段名取 progress.error.stage"
    )


def test_js_skip_badge_label_and_success_title() -> None:
    """SKIP 徽标逐字取设计方案 §3A；W319 完成态统一为「已更新到当前最新」。"""
    text = JS_PATH.read_text(encoding="utf-8")
    assert 'SKIP: "已跳过（未要求发信）"' in text, "SKIP 徽标文案与设计方案不一致"
    assert "prog.finished_at" not in text, (
        "W319：完成态只留一行文案，不再显示 finished_at 时分秒"
    )
    assert "已更新到当前最新" in text and "已完成「" not in text


def test_dialog_has_sr_announce_node_and_loading_transition(
    running_server: tuple[str, int],
) -> None:
    """弹窗需有读屏状态播报节点；点击后先出「检查中」过渡态，不先冒充「未运行」。"""
    _host, port = running_server
    _status, _headers, payload = _request(port, "GET", "/")
    html = payload.decode("utf-8")
    assert 'id="runAnnounce"' in html and 'aria-live="polite"' in html, (
        "弹窗缺读屏播报节点"
    )
    assert 'id="runChecking"' in html, "弹窗缺「正在检查」过渡态节点"
    js = JS_PATH.read_text(encoding="utf-8")
    assert "function renderChecking()" in js, "点击首页按钮后应有检查中过渡态"
    assert "renderChecking();" in js, "点击首页按钮后须调用 renderChecking()"


def test_js_polls_while_stalled_and_stops_on_terminal_states() -> None:
    """STALLED 期间继续只读轮询（不自动重跑），到 SUCCESS/FAILED 立即停止。"""
    text = JS_PATH.read_text(encoding="utf-8")
    assert 'overall === "RUNNING" || overall === "STALLED"' in text, (
        "STALLED 期间应继续轮询"
    )
    assert 'overall === "NOT_STARTED"' in text
    assert "stopPolling();" in text
    assert 'if (overall === "SUCCESS") { announce("复盘完成"); }' in text, (
        "SUCCESS 时须读屏播报「复盘完成」"
    )


def test_home_has_no_command_or_pipeline_copy(running_server: tuple[str, int]) -> None:
    """首页不再出现命令文本与流程说明（W137b 用户口径：按钮就是「更新数据」）。

    原断言（首页须给出 `python -m stockgroup run <最新交易日> --commit` 且出现
    至少 2 次）已被用户否决的卡片样式一并作废：命令、数据日旁注、流程箭头
    全部不再出现在页面上，改为断言它们**一个都没有**，并保留旧占位符的反向断言。
    """
    _host, port = running_server
    status, _headers, payload = _request(port, "GET", "/")
    assert status == 200
    text = payload.decode("utf-8")
    assert "python -m stockgroup" not in text, "首页不得再出现命令文本"
    assert "--commit" not in text, "首页不得再出现 --commit"
    assert "&lt;当日&gt;" not in text, "首页不得残留旧占位符「<当日>」"
    assert "更新数据" in text, "首页按钮文案须是「更新数据」"
    assert "启动最新交易日复盘" not in text, (
        "首页不得残留旧按钮文案「启动最新交易日复盘」"
    )
    assert "启动复盘" not in text, "首页不得出现「启动复盘」"
    assert "流水线" not in text, "首页不得出现「流水线」"
    assert "完整流水线" not in text, "首页不得出现「完整流水线」"
    assert "采集行情 →" not in text, "首页不得出现流程箭头「采集行情 →」"
    assert "真跑一次" not in text, "首页不得出现「真跑一次」"
    assert "仅限只读" not in text, "首页不得出现「仅限只读」"
    assert "不提交" not in text, "首页不得出现「不提交」"
    assert "启动今日复盘" not in text, "首页不得残留「启动今日复盘」旧标题"
    assert "真跑复盘并落库" not in text, "按钮旁不得再挂「真跑复盘并落库」说明"


def test_js_comment_does_not_claim_no_db_write() -> None:
    """前端脚本头注释不得再写「不写库」这种与 --commit 矛盾的说法。"""
    text = JS_PATH.read_text(encoding="utf-8")
    assert "不直接写库（落库由 CLI 子进程按 --commit 完成）" in text, (
        "脚本头注释须如实说明落库由 CLI 子进程按 --commit 完成"
    )
    assert "不发任何业务参数" in text, "脚本仍须声明不发业务参数"


def test_w184_dialog_html_has_no_stage_list_or_extra_copy(
    running_server: tuple[str, int],
) -> None:
    """W184：弹窗静态骨架不再带说明段、数据日行、阶段列表内容与加载说明。"""
    _host, port = running_server
    status, _headers, payload = _request(port, "GET", "/")
    assert status == 200
    html = payload.decode("utf-8")
    assert "<dialog" in html and 'id="runDialog"' in html, "首页缺更新数据弹窗"
    # 用户口径：窗口里除了进度条什么都不要 —— 说明段与数据日行整段删除
    assert "modal__dek" not in html, "弹窗不应再有说明段 modal__dek"
    assert 'id="runDlgDesc"' not in html, "弹窗不应再有说明段节点 runDlgDesc"
    assert "modal__dateline" not in html, "弹窗不应再有数据日行 modal__dateline"
    assert 'class="modal__dateline"' not in html, (
        '首页 HTML 不得含 class="modal__dateline"（W184 裁定：弹窗不再显示数据日行）'
    )
    assert 'id="runLoading"' not in html, "弹窗不应再有「正在读取复盘进度…」加载块"
    # 已更新态的确认按钮存在且默认隐藏（由脚本在完成态显示）
    assert 'id="confirmUpdated"' in html, "弹窗缺「确认」按钮"
    assert re.search(r'<button[^>]*id="confirmUpdated"[^>]*hidden', html), (
        "确认按钮须默认 hidden，只在已更新态显示"
    )
    # 阶段列表明细行不在静态 HTML 里出现；空容器保留并 hidden（脚本不再建行）
    assert re.search(r'id="stepList"[^>]*hidden', html), "阶段列表容器须 hidden"
    assert "准备快照" not in html, "静态弹窗不得出现阶段名「准备快照」"
    assert "采集行情" not in html, "静态弹窗不得出现阶段名「采集行情」"
    assert "正在跑这一步" not in html, "静态弹窗不得出现阶段说明「正在跑这一步」"
    # 两根进度条仍在（运行态只显示进度条）
    assert 'id="progressWrap"' in html and 'id="progressBar"' in html, (
        "弹窗缺总体进度条"
    )
    assert 'id="stepProgressWrap"' in html and 'id="stepProgressBar"' in html, (
        "弹窗缺步骤进度条"
    )
    # 检查态节点保留
    assert 'id="runChecking"' in html, "弹窗缺检查态节点"
    assert "正在检查今天的数据是否已更新" in html, "检查态提示文案须保留"
    # 四个页面共用同一弹窗骨架
    for path in ("/trading", "/screen", "/issues"):
        s2, _h2, p2 = _request(port, "GET", path)
        assert s2 == 200
        t2 = p2.decode("utf-8")
        assert 'id="confirmUpdated"' in t2 and "modal__dek" not in t2, (
            f"{path} 弹窗未同步 W184"
        )


def test_w184_js_does_not_build_stage_rows_and_completes_with_confirm() -> None:
    """W184：脚本 renderSteps 不建任何阶段行；完成态给确认按钮，确认才关弹窗。"""
    js = JS_PATH.read_text(encoding="utf-8")
    # renderSteps 只剩隐藏并清空容器，不再建 .step 行
    m = re.search(r"function renderSteps\(view\) \{(.*?)\n  \}", js, re.DOTALL)
    assert m is not None, "缺 renderSteps 函数"
    body = m.group(1)
    assert "show(host, false)" in body, "renderSteps 须把阶段容器隐藏"
    assert "createElement" not in body and "STAGES" not in body, (
        "renderSteps 不得再创建阶段行或引用阶段名"
    )
    assert 'byId("confirmUpdated")' in js, "脚本须绑定确认按钮"
    # 阶段名仍保留在 STAGES 里仅用于进度折算与读屏播报，不再以行形式渲染
    assert "desc:" not in js, "脚本不应再保留阶段行描述字段"
    assert "已更新到当前最新" in js and '"已完成 " + day' not in js, (
        "W319：已更新态文案须为「已更新到当前最新」，不再拼日期"
    )
    assert "function renderSuccess" in js and 'text("runNoticeBody", "")' not in js, (
        "W319：运行完成不再走 #runNotice 提示块（正文/meta 一律不放）"
    )


def test_update_check_js_wiring_checks_before_launching() -> None:
    """W-UpdateUI：点「更新数据」只发只读检查，不直接 POST /api/run；按钮由检查结论决定。"""
    js = JS_PATH.read_text(encoding="utf-8")
    assert 'fetch("/api/update-check"' in js, (
        "脚本必须调用只读检查端点 /api/update-check"
    )
    assert "function checkUpdate()" in js, "脚本须有 checkUpdate 函数"
    m = re.search(r"function onLaunchClick\(\) \{(.*?)\n  \}", js, re.DOTALL)
    assert m is not None, "缺 onLaunchClick 函数"
    body = m.group(1)
    assert "checkUpdate();" in body, "点「更新数据」后应先调用 checkUpdate()"
    assert "launch();" not in body, "点「更新数据」不得直接调 launch()（先判定再启动）"
    # 「开始更新」按钮单独绑定 launch()，只有它的点击才 POST /api/run
    assert 'again.addEventListener("click", launch)' in js, (
        "弹窗里的「开始更新」按钮须单独绑定 launch"
    )
    assert "function renderUpdateAvailable()" in js, "缺可更新态渲染函数"
    assert "function renderCheckFailed()" in js, "缺检查失败态渲染函数"
    m2 = re.search(r"function renderUpdateAvailable\(\) \{(.*?)\n  \}", js, re.DOTALL)
    assert m2 is not None and "show(btn, true)" in m2.group(1), (
        "可更新态须显式显示 launchInDlg"
    )
    m3 = re.search(r"function renderCheckFailed\(\) \{(.*?)\n  \}", js, re.DOTALL)
    assert m3 is not None and 'show(byId("launchInDlg"), false)' in m3.group(1), (
        "检查失败态须隐藏 launchInDlg"
    )
