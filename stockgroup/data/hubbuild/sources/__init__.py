"""派生层取数子模块：各数据集「纯取数+计算、不落盘」。

功能：
    把 build-hub 每个数据集的数据来源与计算口径分到独立子模块，统一约定
    「输入 `--src` 目录与本仓配置，输出 (行列表, checks 字典, gaps 列表)，
    不写任何文件」——落盘一律交给 `hubbuild.writer`。

    W1 只提供两个子模块：
    - `universe_a`：标的池 `universe`（含 st / delist_phase 按当日简称重算）；
    - `price_index_a`：行情索引 `price_index`（逐只日K末根）。

参数：无。
返回：无。
异常：见各子模块。
副作用：无（只读 `--src` 目录）。

依据：`docs/架构/派生层生产设计_20261223.md` §1.1、§3.1。
"""

from __future__ import annotations
