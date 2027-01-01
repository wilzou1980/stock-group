"""程序 Web 入口：`python index.py` 一条命令启动本机看板。

功能：薄封装 `stockgroup.ui.__main__.cli`，在仓库根目录直接运行即可启动
      http://127.0.0.1:8765/ 的只读看板（只绑回环、只读磁盘）。
参数：命令行透传 `--port N`（默认 8765，0 = 系统分配空闲端口）与 `--quiet`。
返回：进程退出码，0 正常，2 启动失败（端口占用等）。
异常：无（端口类 OSError 由被调模块转成可读提示并以退出码 2 结束）。
副作用：监听 127.0.0.1 端口直到被 Ctrl+C 中断；不写磁盘。
"""

from __future__ import annotations

import sys
import webbrowser
from pathlib import Path

from stockgroup.ui import DEFAULT_HOST, DEFAULT_PORT

# 允许从任意工作目录执行本脚本：把仓库根放进模块搜索路径首位
_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from stockgroup.ui.__main__ import cli


def _open_browser(argv: list[str]) -> None:
    """启动前试探默认浏览器，找不到也不影响服务启动。

    功能：遇到 `--port` 时取对应端口，否则用默认端口 8765，
          尝试打开浏览器到看板首页；本机无图形浏览器时静默跳过。
    参数：
        argv: 命令行参数列表（含程序名）。
    返回：无。
    异常：无（只捕获 webbrowser 打开失败，不吞用户参数错误）。
    副作用：可能唤起本机默认浏览器。
    """
    port = DEFAULT_PORT
    for idx, arg in enumerate(argv[1:], start=1):
        if arg == "--port" and idx + 1 < len(argv):
            try:
                port = int(argv[idx + 1])
            except ValueError:
                port = DEFAULT_PORT
            break
        if arg.startswith("--port="):
            try:
                port = int(arg.split("=", 1)[1])
            except ValueError:
                port = DEFAULT_PORT
            break
    if port <= 0:
        return
    url = f"http://{DEFAULT_HOST}:{port}/"
    try:
        webbrowser.open(url)
    except (OSError, RuntimeError) as exc:
        # 无图形浏览器时只提示，不阻断服务启动，也不静默吞异常
        print(f"未打开浏览器（{exc}），请手动访问 {url}", flush=True)


def main() -> int:
    """启动看板服务。

    功能：把命令行参数原样交给 `stockgroup.ui` 的入口解析器并阻塞运行。
    参数：无（参数取自 sys.argv）。
    返回：进程退出码，0 正常，2 启动失败。
    异常：无（被调模块内部消化 OSError）。
    副作用：监听 127.0.0.1 端口直到被中断。
    """
    return cli()


if __name__ == "__main__":
    _open_browser(sys.argv)
    raise SystemExit(main())
