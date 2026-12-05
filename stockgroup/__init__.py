"""stockgroup 包：股票投资组每日流水线的唯一实现。

功能：
    本包把原先散落的 449 个脚本收敛为一条命令（`python -m stockgroup run <日期>`），
    按 spec.md 的分层落地：数据层（采集校验、SQLite 灌库）、账户层（流水与棘轮）、
    交易员层（三套策略）、筛选层（十判据分档）、流水线层（编排与门禁）、报告层（四件产物）。
参数：无。
返回：无。
异常：无（本模块只声明包身份，不执行任何逻辑）。
副作用：无。

依据：specs/001-stockgroup-pipeline/plan.md「项目结构」；stockgroup/README.md。
"""

# 包版本号：与 specs/001-stockgroup-pipeline/ 的契约版本同号，便于报告里标明实现基线
__version__: str = "0.1.0"
