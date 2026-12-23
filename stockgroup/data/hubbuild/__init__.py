"""派生层生产包：`build-hub` 的落盘、meta 与本地派生实现。

功能：
    本包按 `docs/架构/派生层生产设计_20261223.md` 第一期 W1 的范围提供
    「程序自产派生层」的基础设施：

    - `build`：命令总控（参数守卫、数据集调度、摘要输出）；
    - `writer`：落盘唯一出口（CSV、latest、两份 meta 与 bom_manifest）；
    - `meta`：meta 与 gaps 文件的组装；
    - `derived`：本地派生数据集（可交易池等）；
    - `reports`：与 BOT 同日份逐列对账及目录指纹；
    - `sources`：各数据集的取数与计算子模块（W1 只有 universe 与 price_index）。

    W1 只实现 `universe`、`tradable_pool`、`price_index` 三个数据集；
    其余数据集由后续子任务（W2/W3）接入。

参数：无（包本身只导出函数）。
返回：无。
异常：见各子模块。
副作用：见各子模块；本文件不产生任何副作用。

依据：`docs/架构/派生层生产设计_20261223.md` §1.1、§6 W1 行。
"""

from __future__ import annotations

from stockgroup.data.hubbuild.build import BuildResult, build, run_build

__all__ = ["BuildResult", "build", "run_build"]
