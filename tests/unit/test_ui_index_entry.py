"""index 入口验收：/index 与 / 同页、index.py 与 index.html 落盘且可用。

功能：起 create_server(port=0) 真实 HTTP 服务，核对 /index 与 / 返回完全一致的
      首页 HTML；核对根目录 index.py 可执行 --help、index.html 指向 /index。
参数：无。
返回：无。
异常：断言失败时 AssertionError。
副作用：起一个回环临时服务，用完即关；不写 data/。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from stockgroup.ui.server import create_server

ROOT = Path(__file__).resolve().parents[2]


def test_index_route_matches_home() -> None:
    """GET /index 与 GET / 必须返回同一份首页 HTML。"""
    import threading
    from urllib.request import urlopen

    httpd = create_server(port=0, quiet=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        port = httpd.server_address[1]
        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
            home = resp.read()
        with urlopen(f"http://127.0.0.1:{port}/index", timeout=5) as resp:
            index = resp.read()
        assert home == index, "/index 与 / 的响应不一致"
        assert b'id="runDialog"' in index, "/index 不是首页"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_root_index_files_present() -> None:
    """根目录 index.py 可执行 --help，index.html 指向 /index。"""
    py = ROOT / "index.py"
    html = ROOT / "index.html"
    assert py.is_file() and html.is_file()
    result = subprocess.run(
        [sys.executable, "-X", "utf8", str(py), "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "--port" in result.stdout
    content = html.read_text(encoding="utf-8")
    assert "http://127.0.0.1:8765/index" in content
