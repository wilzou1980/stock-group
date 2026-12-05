"""数据层包：外部 CSV 读取、SQLite 存取、金额换算与契约校验。

功能：
    只做数据的进出与校验，不含任何策略判定。按 plan.md 的分层硬规则：
    `data/` 不许 import 上层（account / traders / screener / pipeline / report），
    上层通过本包暴露的函数拿数据，数据层不知道谁在用它。
参数：无。
返回：无。
异常：无（本模块只声明包身份，不执行任何逻辑）。
副作用：无。

依据：plan.md「分层硬规则」；data-model.md 全篇。
"""
