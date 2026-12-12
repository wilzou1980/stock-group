"""本机看板 HTTP 服务：只绑回环、只读静态、唯一写入口。

功能：用 Python 标准库 `http.server` 提供三页只读看板与两个只读 `/api` 端点；
      唯一的写入口 POST /api/run 只允许调用 `python -m stockgroup run <当日>`，
      当前后端未实现，故该端点返回 501 禁用态，绝不伪造执行。
参数：create_server(port=0) 的端口；0 表示由系统分配空闲端口。
返回：create_server 返回已绑定但未 serve_forever 的 HTTPServer 实例。
异常：端口被占用时 OSError 由调用方处理；请求解析失败一律转 4xx。
副作用：
    · 监听 127.0.0.1:<port>（绝不绑 0.0.0.0）；
    · 只读磁盘上的设计资产与 data/ 下文件，不写任何文件；
    · 每次请求往 stderr 打一行访问日志（可用 quiet=True 关掉）。

依据：`.specify/memory/constitution.md` 第五条 v1.2；
      `docs/需求/需求_20261208_UI三页重构.md`（B-04/B-05/C-03）。
"""

from __future__ import annotations

import json
import sqlite3
import sys
import traceback
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from stockgroup import config
from stockgroup.ui import DEFAULT_HOST, DEFAULT_PORT
from stockgroup.ui.render import render_page, render_run_status
from stockgroup.ui.sources import collect_snapshot, today_dashed

# ---------- 静态白名单：只有这里列出的路径可被取到，其余一律 404 ----------

_PROTOTYPE_DIR: Path = config.PROJECT_ROOT / "docs" / "设计" / "prototypes"

# UI 自己的静态目录（page-fixes.css 这类「视图层兼容补丁」放这里，
# 不改 docs/设计/ 下的设计稿文件）
_UI_STATIC_DIR: Path = Path(__file__).resolve().parent / "static"

STATIC_WHITELIST: dict[str, Path] = {
    "/static/tokens.css": config.PROJECT_ROOT / "docs" / "设计" / "tokens.css",
    "/static/prototypes/app.css": _PROTOTYPE_DIR / "app.css",
    "/static/page-fixes.css": _UI_STATIC_DIR / "page-fixes.css",
}

# 静态资源的 MIME 类型：只按白名单后缀给，不从请求推断
_STATIC_CONTENT_TYPES: dict[str, str] = {
    ".css": "text/css; charset=utf-8",
}

# 页面路由 → 渲染函数所用的路由键（渲染层内部再分派）
PAGE_ROUTES: frozenset[str] = frozenset({"/", "/trading", "/issues"})

# /api 只读端点
API_STATUS_PATH: str = "/api/run-status"


class _OriginRejected(Exception):
    """来源校验未通过，请求被判定为非回环来源。"""


def _is_loopback_origin(origin: str, port: int) -> bool:
    """判断 Origin 是否为本页自身的回环来源。

    功能：只接受 `http://127.0.0.1:<本服务端口>` 与 `http://localhost:<本服务端口>`，
          端口不符也拒绝，防端口混淆；任何外部域名一律拒绝。
    参数：
        origin: 请求头 Origin 的值。
        port: 本服务实际监听端口。
    返回：
        True 表示放行，False 表示应 403。
    异常：无。
    副作用：无（纯函数）。
    """
    if not origin:
        return False
    parts = urlsplit(origin)
    if parts.scheme not in ("http", "https"):
        return False
    host = (parts.hostname or "").lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        return False
    try:
        origin_port = parts.port
    except ValueError:
        return False
    # 缺省端口（80/443）不是本服务的端口，一律按不符处理
    return origin_port == port


class _BoardHandler(BaseHTTPRequestHandler):
    """本机看板请求处理器。

    功能：按方法分派；GET 走静态白名单与页面渲染，POST 唯一入口为 /api/run。
    参数：由 HTTPServer 构造（socket、地址、server 实例）。
    返回：无。
    异常：内部异常统一转 500 并打日志，不让进程崩。
    副作用：写响应；只读磁盘。
    """

    # 协议版本固定 HTTP/1.1，便于用 keep-alive 降低轮询开销
    protocol_version = "HTTP/1.1"

    # 由 create_server 注入
    quiet: bool = False

    # ---------- 基础设施 ----------

    def log_message(self, format: str, *args: Any) -> None:
        """按 quiet 开关决定是否打访问日志。

        功能：覆盖父类，默认安静；开发时传 quiet=False 可见逐请求日志。
        参数：
            format: 父类传入的日志格式串。
            *args: 格式串参数。
        返回：无。
        异常：无。
        副作用：往 stderr 写一行。
        """
        if not self.quiet:
            sys.stderr.write(
                f"{self.address_string()} - - [{self.log_date_time_string()}] {format % args}\n"
            )

    def _server_port(self) -> int:
        """取本服务实际监听端口。

        功能：供 Origin 端口比对使用。
        参数：无。
        返回：端口整数。
        异常：无。
        副作用：无。
        """
        sock = self.server.server_address  # type: ignore[attr-defined]
        return int(sock[1])

    def _common_headers(self) -> dict[str, str]:
        """给所有响应加安全头。

        功能：防 MIME 嗅探、防被外部页面套壳取数、限制 referrer。
        参数：无。
        返回：头名字典。
        异常：无。
        副作用：无（纯函数）。
        """
        return {
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "same-origin",
            # 只允许同源资源与内联样式（tokens.css/app.css 走同源 /static）。
            # style-src 需允许 inline，因为页面里少量样式属性来自设计资产约定。
            "Content-Security-Policy": (
                "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; script-src 'self'; "
                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
            ),
            "X-Frame-Options": "DENY",
            "Cache-Control": "no-store",
        }

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        payload: bytes,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        """发送一段字节响应。

        功能：统一塞入安全头与 Content-Length，避免分块编码歧义。
        参数：
            status: HTTP 状态码。
            content_type: Content-Type 值。
            payload: 响应体字节。
            extra_headers: 额外响应头。
        返回：无。
        异常：无（发送失败由 http.server 处理）。
        副作用：写 socket。
        """
        self.send_response(status)
        headers = self._common_headers()
        if extra_headers:
            headers.update(extra_headers)
        headers["Content-Type"] = content_type
        headers["Content-Length"] = str(len(payload))
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    def _send_text(self, status: int, body: str, content_type: str = "text/html; charset=utf-8") -> None:
        """发送文本响应。

        功能：UTF-8 编码后走 _send_bytes。
        参数：
            status: HTTP 状态码。
            body: 响应文本。
            content_type: Content-Type 值。
        返回：无。
        异常：无。
        副作用：写 socket。
        """
        self._send_bytes(status, content_type, body.encode("utf-8"))

    def _send_json(self, status: int, body: str) -> None:
        """发送 JSON 响应。

        功能：给 /api 用，Content-Type 固定 application/json。
        参数：
            status: HTTP 状态码。
            body: JSON 文本（调用方保证已序列化）。
        返回：无。
        异常：无。
        副作用：写 socket。
        """
        self._send_text(status, body, "application/json; charset=utf-8")

    def _check_origin(self) -> None:
        """校验 /api/* 的来源。

        功能：Origin 存在且不是本服务回环来源时抛 _OriginRejected；
              无 Origin 头（同源导航、curl、本机直连）放行——服务本身已只绑回环，
              真正的跨站威胁来自带 Origin 的外部页面，故只对它设闸。
        参数：无。
        返回：无。
        异常：
            _OriginRejected: 来源非本服务回环地址时抛出。
        副作用：无。
        """
        origin = self.headers.get("Origin")
        if origin is None:
            return
        if not _is_loopback_origin(origin, self._server_port()):
            raise _OriginRejected(origin)

    # ---------- GET ----------

    def do_GET(self) -> None:
        """处理 GET：静态白名单 → 页面路由 → /api 只读端点。

        功能：按路径分派；路径先去掉查询串与百分号编码，再走精确白名单，
              任何不在白名单里的静态路径直接 404，杜绝路径穿越。
        参数：无（从 self.path 取）。
        返回：无。
        异常：内部异常转 500。
        副作用：写响应；只读磁盘。
        """
        raw_path = urlsplit(self.path).path
        path = unquote(raw_path)

        try:
            # 1) 静态白名单：精确匹配，不做任何目录拼接
            if path in STATIC_WHITELIST:
                self._serve_static(path)
                return
            if path.startswith("/static/"):
                self._send_text(
                    HTTPStatus.NOT_FOUND,
                    "<!doctype html><meta charset=\"utf-8\"><title>404</title>"
                    "<p>静态资源不在白名单内。</p>",
                )
                return

            # 2) /api 只读端点
            if path.startswith("/api/"):
                self._check_origin()
                if path == API_STATUS_PATH:
                    snap = collect_snapshot()
                    self._send_json(HTTPStatus.OK, render_run_status(snap))
                    return
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    '{"ok": false, "error": "unknown api route"}',
                )
                return

            # 3) 页面路由
            if path in PAGE_ROUTES:
                snap = collect_snapshot()
                self._send_text(HTTPStatus.OK, render_page(snap, path))
                return

            # 4) 其余一律 404
            self._send_text(
                HTTPStatus.NOT_FOUND,
                '<!doctype html><meta charset="utf-8"><title>404</title>'
                '<p>没有这个页面。<a href="/">回到首页</a></p>',
            )
        except _OriginRejected:
            self._send_json(
                HTTPStatus.FORBIDDEN,
                '{"ok": false, "error": "origin not allowed: only loopback same-port is accepted"}',
            )
        except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
            # 只吞已知的 I/O、解析、键与数据库错误，且必打完整栈——不静默。
            # 其余异常继续向上冒（http.server 会打栈并断开该连接），不假装正常。
            self.log_message("GET %s 处理失败：%r", self.path, exc)
            traceback.print_exc(file=sys.stderr)
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                '{"ok": false, "error": "internal error"}',
            )

    def _serve_static(self, path: str) -> None:
        """从白名单取文件并发送。

        功能：只读白名单登记的绝对路径；文件缺失时 404 而不是 500。
        参数：
            path: 已解码的请求路径，必须是 STATIC_WHITELIST 的键。
        返回：无。
        异常：无（读失败转 500）。
        副作用：读一个文件、写 socket。
        """
        target = STATIC_WHITELIST[path]
        if not target.is_file():
            self._send_text(
                HTTPStatus.NOT_FOUND,
                '<!doctype html><meta charset="utf-8"><title>404</title>'
                "<p>静态资源文件不存在。</p>",
            )
            return
        content_type = _STATIC_CONTENT_TYPES.get(
            target.suffix.lower(), "application/octet-stream"
        )
        self._send_bytes(HTTPStatus.OK, content_type, target.read_bytes())

    # ---------- POST：唯一写入口 ----------

    def do_POST(self) -> None:
        """处理 POST：唯一受控写入口 /api/run。

        功能：只接受 /api/run；其余路径 404。当前后端
              `stockgroup.pipeline.runner.cmd_run` 仍是 NotImplementedError，
              因此如实返回 501 禁用态，说明「为什么点不了、等什么」。
              请求体里的任何业务参数一律不采纳，日期取服务器当日。
        参数：无（从 self.path 与 self.rfile 取）。
        返回：无。
        异常：内部异常转 500。
        副作用：只读磁盘（判断后端是否实现）；不写库、不写文件、不起子进程。
        """
        raw_path = urlsplit(self.path).path
        path = unquote(raw_path)

        # 请求体一律读完丢弃：本端点不接受业务参数，读完才能保持 keep-alive 正常
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(min(length, 1 << 20))

        try:
            self._check_origin()
        except _OriginRejected:
            self._send_json(
                HTTPStatus.FORBIDDEN,
                '{"ok": false, "error": "origin not allowed: only loopback same-port is accepted"}',
            )
            return

        if path != "/api/run":
            self._send_json(
                HTTPStatus.NOT_FOUND,
                '{"ok": false, "error": "unknown api route"}',
            )
            return

        # 唯一写入口的唯一落点：后端未实现 → 501 禁用态
        payload = json.dumps(
            {
                "ok": False,
                "disabled": True,
                "reason": "后端未实现：cmd_run 仍是 NotImplementedError，进度文件不会产生。",
                "date": today_dashed(),
                "date_source": "server",
                "command": "python -m stockgroup run <当日>",
            },
            ensure_ascii=False,
            indent=2,
        )
        self._send_json(HTTPStatus.NOT_IMPLEMENTED, payload)


def create_server(port: int = DEFAULT_PORT, *, quiet: bool = True) -> ThreadingHTTPServer:
    """创建只绑回环的看板服务（尚未 serve_forever）。

    功能：构造 ThreadingHTTPServer 实例并注入 quiet 开关；地址恒为 127.0.0.1。
    参数：
        port: 监听端口；0 表示由系统分配空闲端口（测试用）。
        quiet: True 时不打逐请求访问日志。
    返回：
        已绑定但未开始服务的 ThreadingHTTPServer。
    异常：
        OSError: 端口被占用或无权限绑定时抛出，由调用方提示用户换端口。
    副作用：占用一个本地回环端口。
    """
    _BoardHandler.quiet = quiet
    httpd = ThreadingHTTPServer((DEFAULT_HOST, port), _BoardHandler)
    httpd.daemon_threads = True
    return httpd


def main(port: int = DEFAULT_PORT, *, quiet: bool = False) -> int:
    """启动看板服务并阻塞，供 CLI 子命令调用。

    功能：创建服务后 serve_forever，Ctrl+C 时干净退出。
    参数：
        port: 监听端口。
        quiet: True 时关闭访问日志。
    返回：
        进程退出码，0 表示正常结束。
    异常：端口占用时抛出 OSError，由 CLI 层转成用户可读错误。
    副作用：监听回环端口直到被中断。
    """
    httpd = create_server(port=port, quiet=quiet)
    host, actual_port = httpd.server_address[0], httpd.server_address[1]
    print(f"stockgroup 看板已启动：http://{host}:{actual_port}/", flush=True)
    print("只绑回环 127.0.0.1，Ctrl+C 结束。", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。", flush=True)
    finally:
        httpd.server_close()
    return 0
