"""流水线编排包：`run` 子命令的阶段驱动、全轮校验与进度文件。

功能：
    承接 `cli-contracts.md` 命令 9（`run`）的三个纯实现面，按职责拆成三篇：

    - `progress.py`：`data/outputs/<YYYYMMDD>/run_progress.json` 的唯一写实现
      （契约 §9.1，UI 判进度的唯一来源）。
    - `gates.py`：阶段 5「全轮校验」的四项独立复算，任一不过即门禁失败。
    - `runner.py`：取锁 → 阶段 1~7 串行推进 → 写 skip flag 的总编排。

    **本包不重复实现任何子命令的业务逻辑**：阶段 1/2/3/6/7 全部转调
    `stockgroup.cli.commands` 里已有的 `cmd_*`（以 `--json` 形态取回机器可读结果），
    阶段 4 转调 `cli/trader_run.py` 已导出的 `build_payload`。这样「`run` 与逐条命令
    跑出来的数一致」是结构上只有一份实现，而不是靠两处代码逐字对齐。

参数：无（本包只有模块与函数）。
返回：无。
异常：无（导入本包不打开连接、不读文件）。
副作用：无（导入时不写任何文件）。

依据：`specs/001-stockgroup-pipeline/contracts/cli-contracts.md` 命令 9 与 §9.1。
"""

from __future__ import annotations

from stockgroup.pipeline.gates import GateItem, GateResult, run_gates

__all__ = ["GateItem", "GateResult", "run_gates"]
