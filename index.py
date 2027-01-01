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
from pathlib import Path

# 允许从任意工作目录执行本脚本：把仓库根放进模块搜索路径首位
_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from stockgroup.ui.__main__ import cli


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
    raise SystemExit(main())
