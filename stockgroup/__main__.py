"""`python -m stockgroup` 的模块入口。

功能：
    只做一件事：把 `cli.main()` 的返回值交给 `sys.exit()`。之所以单独一层，
    是因为 `python -m <包>` 要求包内有 `__main__.py`，而把退出码逻辑写在
    `cli.py` 里会让它既当库又被当脚本，测试时无法安全地 import。

    退出码来源全在 `cli.main()`：0 成功 / 1 用法错误 / 2 数据在但不对 /
    3 数据没到（`cli-contracts.md:10-17`）。本模块不加工、不改写。

参数：无。
返回：无。
异常：无（所有项目异常已由 `cli.main()` 转成退出码）。
副作用：
    以 `cli.main()` 的返回值作为进程退出码，影响调用方的 `$?` 与流水线判断。

依据：`contracts/cli-contracts.md` 第 3 行「命令入口 `python -m stockgroup`」。
"""

from __future__ import annotations

import sys

from stockgroup.cli import main

if __name__ == "__main__":
    # 退出码直接透传：0/1/2/3 的语义差异是契约的一部分，不许在这里归一化
    sys.exit(main())
