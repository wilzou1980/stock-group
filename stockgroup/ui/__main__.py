"""UI 服务命令行入口：`python -m stockgroup.ui [--port N]`。

功能：不改 `stockgroup/cli/` 下的他人文件，用独立模块入口启动本机看板。
参数：
    --port N: 监听端口，默认 8765；0 表示由系统分配空闲端口。
    --quiet : 关闭逐请求访问日志。
返回：进程退出码（0 正常）。
异常：端口占用时以退出码 2 结束并打印可读原因。
副作用：监听 127.0.0.1 端口，只读磁盘。

依据：`.specify/memory/constitution.md` 第五条 v1.2（只绑回环）；
      `docs/规范/团队协作规范_20261207.md` C-01（只改自己创建的文件）。
"""

from __future__ import annotations

import argparse
import sys

from stockgroup.ui import DEFAULT_PORT
from stockgroup.ui.server import main


def build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器。

    功能：只暴露端口与日志两个开关，其余行为不可配（避免运行期口径分叉）。
    参数：无。
    返回：配置好的 ArgumentParser。
    异常：无。
    副作用：无。
    """
    parser = argparse.ArgumentParser(
        prog="python -m stockgroup.ui",
        description="stockgroup 本机看板（只绑 127.0.0.1，只读）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"监听端口，默认 {DEFAULT_PORT}；0 = 系统分配空闲端口",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="关闭逐请求访问日志",
    )
    return parser


def cli(argv: list[str] | None = None) -> int:
    """解析参数并启动服务。

    功能：把端口占用等 OSError 转成可读提示，不让用户看到裸栈。
    参数：
        argv: 命令行参数列表，None 表示取 sys.argv。
    返回：
        进程退出码；0 正常，2 启动失败。
    异常：无（内部消化）。
    副作用：监听端口直到被中断。
    """
    args = build_parser().parse_args(argv)
    try:
        return main(port=args.port, quiet=args.quiet)
    except OSError as exc:
        sys.stderr.write(f"启动失败：{exc}\n提示：换一个端口试试，如 --port 8766\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(cli())
