"""UI 服务骨架：绑定、路由、静态白名单、/api 回环校验、唯一写入口。

功能：把宪章 v1.2 第五条与 `docs/需求/需求_20261208_UI三页重构.md`
      的边界变成可执行断言，实现未落地时立即失败并指名缺哪一条。
参数：无（常量见下方）。
返回：无（pytest 收集）。
异常：任一边界被破坏即 AssertionError，消息给出实际值与期望值。
副作用：每个用例会起/停一个只绑 127.0.0.1 的临时服务（端口 0 由系统分配），
        不触碰数据库、不写 data/ 下任何文件。

依据：`.specify/memory/constitution.md` 第五条（UI 判据）；
      `specs/001-stockgroup-pipeline/contracts/cli-contracts.md` §9.1（进度文件）。
"""

from __future__ import annotations

import ast
import http.client
import json
import re
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

# UI 源码目录：宪章第五条 B-04 的 grep 作用对象
UI_DIR: Path = Path(__file__).resolve().parents[2] / "stockgroup" / "ui"

# 写方法名：宪章要求整个 UI 源码目录里只出现一处，故拼装后再比对，
# 避免本测试文件本身成为被 grep 命中的对象（本文件不在 UI_DIR 下，但仍保持写法一致）
WRITE_METHOD_TOKENS: tuple[str, ...] = (
    "do_" + "POST",
    "do_" + "PUT",
    "do_" + "DELETE",
)

# 原型里凭空编造、库里根本没有的金额：正式页面一个都不许出现，出现即写了假数据。
# 注意 4,606 / 4,424 这类只数不在此列——它们本身就是真实值（meta.stocks=4606、
# 可交易池 4424），页面从真实来源渲染它们是正确的，不算写死假数据。
PROTOTYPE_FAKE_VALUES: tuple[str, ...] = (
    "592,122.02",   # 原型虚构的团队总资产
    "204,254.27",   # 原型虚构的右长总资产
    "187,867.75",   # 原型虚构的左长总资产
    "356,900.00",   # 原型虚构的持仓市值
    "235,222.02",   # 原型虚构的现金
)


def _iter_ui_sources() -> list[Path]:
    """列出 UI 源码目录下全部 .py 文件。

    功能：供写入口唯一性与第三方依赖两条断言共用的文件清单。
    参数：无。
    返回：按路径排序的 .py 文件列表。
    异常：UI_DIR 不存在时抛出 FileNotFoundError（说明骨架未建）。
    副作用：无（只读目录项）。
    """
    if not UI_DIR.is_dir():
        raise FileNotFoundError(f"UI 源码目录不存在：{UI_DIR}")
    return sorted(p for p in UI_DIR.rglob("*.py") if p.is_file())


def _request(
    port: int,
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """向临时服务发一次 HTTP 请求。

    功能：用标准库 http.client 直连 127.0.0.1:<port>，取状态行、响应头与响应体。
    参数：
        port: 临时服务实际监听端口。
        method: HTTP 方法，如 "GET" / "POST"。
        path: 请求路径，原样发送（不做规范化，便于验证路径穿越）。
        headers: 额外请求头。
        body: 请求体字节，None 表示无请求体。
    返回：
        (状态码, 小写化响应头字典, 响应体字节)。
    异常：连接失败时抛出 ConnectionError，提示服务未起来。
    副作用：网络回环一次；连接用完即关。
    """
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        payload = resp.read()
        headers_out = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, headers_out, payload
    except OSError as exc:  # 连不上就是服务没起来，不该当成断言失败悄悄过去
        raise ConnectionError(f"无法连接 127.0.0.1:{port}：{exc}") from exc
    finally:
        conn.close()


@pytest.fixture(scope="module")
def running_server() -> Any:
    """起一个只绑回环的临时 UI 服务，供全模块复用。

    功能：调用 create_server(port=0) 让系统分配空闲端口，后台线程提供服务。
    参数：无。
    返回：生成器，产出 (绑定地址, 端口)。
    异常：端口占用或绑定到非回环地址时由 create_server 自身抛出。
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


# ============ 一、绑定与写入口唯一性（宪章第五条 3③④） ============


def test_server_binds_loopback_only(running_server: tuple[str, int]) -> None:
    """服务只绑 127.0.0.1，出现 0.0.0.0 即失败。"""
    host, _port = running_server
    assert host == "127.0.0.1", f"绑定地址必须为 127.0.0.1，实际 {host!r}"


def test_write_entry_hits_exactly_once() -> None:
    """UI 源码目录里写方法定义必须恰好命中 1 处。"""
    pattern = re.compile("|".join(re.escape(t) for t in WRITE_METHOD_TOKENS))
    hits: list[str] = []
    for path in _iter_ui_sources():
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line):
                hits.append(f"{path.relative_to(UI_DIR)}:{lineno}")
    assert len(hits) == 1, f"写入口必须恰好 1 处，实际 {len(hits)} 处：{hits}"


def test_no_third_party_runtime_imports() -> None:
    """UI 源码只允许标准库与本项目包，不许引前端框架或第三方运行时。"""
    allowed = set(sys.stdlib_module_names) | {"stockgroup"}
    offenders: list[str] = []
    for path in _iter_ui_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level or node.module is None:
                    continue  # 相对导入只会在本项目包内部
                roots = [node.module.split(".")[0]]
            else:
                continue
            for root in roots:
                if root not in allowed:
                    offenders.append(f"{path.name}:{root}")
    assert not offenders, f"出现非标准库依赖：{offenders}"


# ============ 二、/api/* 回环校验（宪章第五条 2） ============


def test_api_rejects_cross_origin(running_server: tuple[str, int]) -> None:
    """非回环来源访问 /api/* 一律 403。"""
    _host, port = running_server
    status, _headers, payload = _request(
        port, "GET", "/api/run-status", headers={"Origin": "http://evil.example"}
    )
    assert status == 403, f"非回环 Origin 必须 403，实际 {status}，响应 {payload!r}"


def test_api_rejects_loopback_origin_on_other_port(running_server: tuple[str, int]) -> None:
    """回环主机但端口不符的 Origin 也要拒，防端口混淆。"""
    _host, port = running_server
    wrong = f"http://127.0.0.1:{port + 1}"
    status, _headers, _payload = _request(
        port, "GET", "/api/run-status", headers={"Origin": wrong}
    )
    assert status == 403, f"端口不符的 Origin 必须 403，实际 {status}"


def test_api_allows_loopback_origin(running_server: tuple[str, int]) -> None:
    """本页自己发起的回环 Origin 必须放行。"""
    _host, port = running_server
    status, _headers, payload = _request(
        port, "GET", "/api/run-status", headers={"Origin": f"http://127.0.0.1:{port}"}
    )
    assert status == 200, f"回环 Origin 必须 200，实际 {status}，响应 {payload!r}"
    data = json.loads(payload.decode("utf-8"))
    assert "overall_status" in data, f"响应缺 overall_status：{data}"


def test_api_unknown_route_is_404(running_server: tuple[str, int]) -> None:
    """未注册的 /api 路径返回 404，不落到静态处理。"""
    _host, port = running_server
    status, _headers, _payload = _request(port, "GET", "/api/not-a-route")
    assert status == 404, f"未知 /api 路由必须 404，实际 {status}"


# ============ 三、唯一写入口 = 后端未实现禁用态 ============


def test_post_run_returns_disabled_state(running_server: tuple[str, int]) -> None:
    """POST /api/run 当前必须返回「后端未实现」禁用态，不许假装能跑。"""
    _host, port = running_server
    status, _headers, payload = _request(port, "POST", "/api/run")
    assert status == 501, f"后端未实现时 POST /api/run 必须 501，实际 {status}"
    data = json.loads(payload.decode("utf-8"))
    assert data["disabled"] is True, f"必须标记 disabled=True，实际 {data}"
    assert data["ok"] is False, f"必须标记 ok=False，实际 {data}"
    assert data.get("reason"), f"必须给出禁用原因，实际 {data}"


def test_post_run_ignores_business_params(running_server: tuple[str, int]) -> None:
    """请求体里的业务参数一律不采纳，日期取服务器当日。"""
    _host, port = running_server
    body = json.dumps({"date": "2020-01-01", "send_mail": True}).encode("utf-8")
    status, _headers, payload = _request(
        port,
        "POST",
        "/api/run",
        headers={"Content-Type": "application/json"},
        body=body,
    )
    data = json.loads(payload.decode("utf-8"))
    assert status == 501, f"后端未实现时仍应 501，实际 {status}"
    assert data["date_source"] == "server", f"日期必须取服务器当日，实际 {data}"
    assert "2020-01-01" not in payload.decode("utf-8"), "请求体日期不得被采纳"


def test_post_unknown_api_is_404(running_server: tuple[str, int]) -> None:
    """未注册的 POST 路径返回 404，不执行任何写入。"""
    _host, port = running_server
    status, _headers, _payload = _request(port, "POST", "/api/anything")
    assert status == 404, f"未知 POST 路由必须 404，实际 {status}"


# ============ 四、三页路由与空态 ============


@pytest.mark.parametrize(
    ("path", "title_fragment"),
    [
        ("/", "首页"),
        ("/trading", "交易情况"),
        ("/issues", "异常与待办"),
    ],
)
def test_pages_render(running_server: tuple[str, int], path: str, title_fragment: str) -> None:
    """三页都能以 text/html 渲染，且页面标题含各自页名。"""
    _host, port = running_server
    status, headers, payload = _request(port, "GET", path)
    assert status == 200, f"{path} 必须 200，实际 {status}"
    assert headers.get("content-type", "").startswith("text/html"), headers.get("content-type")
    text = payload.decode("utf-8")
    assert title_fragment in text, f"{path} 页面应出现「{title_fragment}」"
    assert '<a class="skip-link" href="#main">' in text, f"{path} 缺跳转链接"


def test_pages_carry_no_fabricated_values(running_server: tuple[str, int]) -> None:
    """页面不得出现原型里的排版示例值——没有真数据就只能空态。"""
    _host, port = running_server
    for path in ("/", "/trading", "/issues"):
        _status, _headers, payload = _request(port, "GET", path)
        text = payload.decode("utf-8")
        for fake in PROTOTYPE_FAKE_VALUES:
            assert fake not in text, f"{path} 出现原型示例值 {fake!r}，属于写死假数据"


def test_pages_declare_empty_state(running_server: tuple[str, int]) -> None:
    """当前无真实数据，每页必须有明确空态文案而不是空白。"""
    _host, port = running_server
    for path in ("/", "/trading", "/issues"):
        _status, _headers, payload = _request(port, "GET", path)
        text = payload.decode("utf-8")
        assert ("暂无" in text) or ("空态" in text) or ("未接入" in text), f"{path} 缺空态文案"


def test_nav_marks_current_page(running_server: tuple[str, int]) -> None:
    """导航三项、当前页恰好一个 aria-current。"""
    _host, port = running_server
    for path in ("/", "/trading", "/issues"):
        _status, _headers, payload = _request(port, "GET", path)
        text = payload.decode("utf-8")
        assert text.count('class="rail__link"') == 3, f"{path} 导航必须恰好 3 项"
        assert text.count('aria-current="page"') == 1, f"{path} 当前页标记必须恰好 1 处"


# ============ 五、只读静态（白名单，不可穿越） ============


def test_static_serves_tokens_css(running_server: tuple[str, int]) -> None:
    """设计令牌 CSS 可从 /static/tokens.css 取到。"""
    _host, port = running_server
    status, headers, payload = _request(port, "GET", "/static/tokens.css")
    assert status == 200, f"/static/tokens.css 必须 200，实际 {status}"
    assert headers.get("content-type", "").startswith("text/css"), headers.get("content-type")
    assert b"--primary-600" in payload, "取到的不是 tokens.css"


def test_static_serves_app_css(running_server: tuple[str, int]) -> None:
    """组件样式可从 /static/prototypes/app.css 取到（与原型路径布局一致）。"""
    _host, port = running_server
    status, _headers, payload = _request(port, "GET", "/static/prototypes/app.css")
    assert status == 200, f"/static/prototypes/app.css 必须 200，实际 {status}"
    assert b".rail__link" in payload, "取到的不是 app.css"


def test_static_serves_page_fixes_css(running_server: tuple[str, int]) -> None:
    """视图层兼容补丁可从 /static/page-fixes.css 取到，且只含桌面规则。"""
    _host, port = running_server
    status, headers, payload = _request(port, "GET", "/static/page-fixes.css")
    assert status == 200, f"/static/page-fixes.css 必须 200，实际 {status}"
    assert headers.get("content-type", "").startswith("text/css"), headers.get("content-type")
    text = payload.decode("utf-8")
    assert ".statusrow--triple" in text, "缺三列修饰类，三列真数据表会被四列栅格错排"
    # 用户 2026-12-11 拍板只做电脑桌面，补丁里不得再出现窄屏媒体查询
    # （注释里提到该词是说明，判据只认真正的规则写法 max-width: 与 @media）
    assert "max-width:" not in text, "page-fixes.css 不得含 max-width 窄屏规则（违背桌面-only 拍板）"
    assert "@media" not in text, "page-fixes.css 不得含 @media，补丁只做桌面基础样式"


def test_page_fixes_defines_badge_idle(running_server: tuple[str, int]) -> None:
    """`.badge--idle` 必须由补丁定义，且用中性色令牌而非硬编码色值。

    背景：app.css 定义了 badge--a/b/c/d/full/lite/none/live/exit-*/pending/
    running/ok/fail/skip，**唯独缺 badge--idle**，而原型 00-首页.html 三处
    在用它（用户 2026-12-12 拍板「badge--idle 类由你补丁里补」）。
    """
    _host, port = running_server
    _status, _headers, payload = _request(port, "GET", "/static/page-fixes.css")
    text = payload.decode("utf-8")
    assert ".badge--idle {" in text, "补丁里必须有 .badge--idle 规则"
    # 取该规则块做局部断言，避免整文件里有别的颜色蒙混过关
    block = text.split(".badge--idle {", 1)[1].split("}", 1)[0]
    assert "var(--neutral-700)" in block, "前景必须是 neutral-700（contrast_check.py:113 口径）"
    assert "var(--neutral-100)" in block, "背景必须是 neutral-100（同上）"
    assert "var(--neutral-300)" in block, "边框必须是 neutral-300"
    # 不允许在补丁里出现十六进制硬编码，颜色只能来自 tokens.css
    lowered = block.lower()
    for bad in ("#", "rgb(", "hsl("):
        assert bad not in lowered, f"badge--idle 块内出现硬编码色值 {bad!r}，应只用 tokens 变量"


def test_badges_used_by_pages_are_all_defined(running_server: tuple[str, int]) -> None:
    """页面用到的每个 badge--* 都必须能被某个样式表定义，防止再出现「用了没定义」。

    做法：把三页 HTML 与三张样式表都取下来，抽出页面里出现的 badge--X，
    再检查 X 是否在 app.css 或 page-fixes.css 里有 `.badge--X` 定义。
    """
    _host, port = running_server
    css = ""
    for css_path in ("/static/prototypes/app.css", "/static/page-fixes.css"):
        status, _headers, payload = _request(port, "GET", css_path)
        assert status == 200, f"{css_path} 必须 200，实际 {status}"
        css += payload.decode("utf-8")

    seen: set[str] = set()
    missing: dict[str, str] = {}
    # 判定必须锚到大括号，否则 `.badge--idleX` 会让 `.badge--idle` 子串误命中
    # （实测：改成 .badge--idleX 后，用 `in` 判定的版本仍然绿，是假通过）。
    # 允许种类名与大括号之间任意空白：app.css 里 `.badge--exit-stoploss   {` 是三空格。
    for page in ("/", "/trading", "/issues"):
        status, _headers, payload = _request(port, "GET", page)
        assert status == 200, f"{page} 必须 200，实际 {status}"
        html = payload.decode("utf-8")
        for kind in re.findall(r"badge--([a-z0-9_-]+)", html):
            seen.add(kind)
            if re.search(rf"\.badge--{re.escape(kind)}\s*\{{", css) is None:
                missing.setdefault(kind, page)

    assert seen, "页面里一枚徽标都没抽到，正则或页面结构有问题（断言不能空转）"
    assert not missing, f"这些徽标类没有样式定义：{missing}"


@pytest.mark.parametrize(
    "path",
    [
        "/static/../config.py",
        "/static/../../config.py",
        "/static/%2e%2e/config.py",
        "/static/stockgroup/config.py",
        "/static/tokens.css.bak",
    ],
)
def test_static_rejects_anything_outside_whitelist(
    running_server: tuple[str, int], path: str
) -> None:
    """静态只走白名单，任何穿越或非白名单路径一律 404。"""
    _host, port = running_server
    status, _headers, _payload = _request(port, "GET", path)
    assert status == 404, f"{path} 必须 404，实际 {status}"


# ============ 六、响应安全头 ============


def test_security_headers_present(running_server: tuple[str, int]) -> None:
    """HTML 响应带 nosniff 与同源策略头，防被外部页面套壳取数。"""
    _host, port = running_server
    _status, headers, _payload = _request(port, "GET", "/")
    assert headers.get("x-content-type-options") == "nosniff"
    assert "content-security-policy" in headers
    assert headers.get("referrer-policy") == "same-origin"


# ============ 七、数据日口径（用户 2026-12-12 拍板：默认显示 12-09） ============


def test_as_of_comes_from_bar_not_clock() -> None:
    """数据日必须取库中 bar 最新交易日，不能取服务器当日。

    依据：用户 2026-12-12 拍板「看板默认显示12-09」，而库里 bar 最新交易日
    正是 2026-12-09。若哪天有人把它改回 date.today()，本测试立即红。
    """
    from stockgroup.ui.sources import read_bar_latest_date

    latest = read_bar_latest_date()
    assert latest["ok"] is True, f"读取失败：{latest['error']}"
    assert latest["source"] == "bar", (
        f"数据日来源应为 bar，实际 {latest['source']}（error={latest['error']}）"
    )
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", latest["date"]), f"日期格式不对：{latest['date']}"


def test_as_of_and_run_date_are_separate_fields() -> None:
    """数据日与跑批日必须是两个独立字段，且数据日不等于「今天」。

    数据日回答「数据到哪天」，跑批日回答「哪一天跑批」。
    契约 §9.1 规定进度文件落在 data/outputs/<跑批日>/，两者不同日是常态。
    """
    from stockgroup.ui.sources import collect_snapshot, today_dashed

    snap = collect_snapshot()
    assert snap["as_of"] != snap["run_date"] or snap["as_of_source"] != "bar", (
        f"as_of={snap['as_of']} 与 run_date={snap['run_date']} 相同且来源为 bar，"
        "说明数据日又退回了服务器时钟"
    )
    assert snap["run_date"] == today_dashed(), "跑批日必须是服务器当日"
    # 紧凑形式必须与带横线形式指向同一天，不能各取一次时钟
    assert snap["as_of_compact"] == snap["as_of"].replace("-", "")
    assert snap["run_date_compact"] == snap["run_date"].replace("-", "")


def test_page_marks_data_date_and_run_date(running_server: tuple[str, int]) -> None:
    """页面必须同时标出数据日与跑批日，且不再出现旧文案「as_of <日期>」。"""
    _host, port = running_server
    for path in ("/", "/trading", "/issues"):
        _status, _headers, payload = _request(port, "GET", path)
        text = payload.decode("utf-8")
        assert "数据日" in text, f"{path} 缺「数据日」标注"
        assert "跑批日" in text, f"{path} 缺「跑批日」标注"
        assert "as_of 20" not in text, f"{path} 仍在用旧文案 as_of，应改为「数据日」"


def test_run_status_exposes_both_dates(running_server: tuple[str, int]) -> None:
    """/api/run-status 必须同时给出两组日期，前端轮询才不会把两者混成一天。"""
    _host, port = running_server
    status, _headers, payload = _request(port, "GET", "/api/run-status")
    assert status == 200
    data = json.loads(payload.decode("utf-8"))
    for key in ("as_of", "as_of_compact", "as_of_source", "run_date", "run_date_compact"):
        assert key in data, f"/api/run-status 缺字段 {key}"
    assert data["as_of_compact"] == data["as_of"].replace("-", "")
    assert data["run_date_compact"] == data["run_date"].replace("-", "")


def test_lag_between_meta_and_bar_is_disclosed(running_server: tuple[str, int]) -> None:
    """采集层最新日与库中数据日不一致时，页面必须写明，不许藏起来或顶替。

    现状实测：meta.last_day=2026-12-11，bar 最新交易日 2026-12-09，差 2 天。
    """
    from stockgroup.ui.sources import collect_snapshot

    snap = collect_snapshot()
    meta = snap["trade_meta"]
    if not (meta["ok"] and meta["meta"]):
        pytest.skip("没有 meta.json，本条不适用")
    last_day = meta["meta"].get("last_day")
    _host, port = running_server
    _status, _headers, payload = _request(port, "GET", "/")
    text = payload.decode("utf-8")
    if last_day and last_day != snap["as_of"]:
        assert "日期不一致" in text, (
            f"meta.last_day={last_day} 与数据日 {snap['as_of']} 不同，页面必须提示"
        )
        assert last_day in text, "提示里必须写出采集层那个日期"
    else:
        assert "日期不一致" not in text, "两边同日时不该出现不一致提示"
