"""筛选层包：十判据分档的唯一实现。

功能：
    把 F1~F4（财务）、M1~M3（资金）、P1~P3（技术）十条判据与 A/B/C/D 分档
    收敛到本包，供 `python -m stockgroup screen <日期>` 调用。
    本包只做「算」，不做「说」——打印五行、写 CSV/JSON、决定退出码全部归
    `stockgroup/cli/commands.py` 的 `cmd_screen`，本包内任何模块都不许 print、
    不许打开文件、不许 import csv / sqlite3。

参数：无。
返回：无。
异常：无（本模块只声明包身份）。
副作用：无。

依据：`screen-contracts.md` §一（定位与边界）、§十（拆文件方案）；
      `docs/架构/筛选模块设计_20261210.md` §一。
"""

# 本包对外导出的名字：四个子模块按契约 §十 分工，调用方只经 tier.screen 进入
__all__: list[str] = []
