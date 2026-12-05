# [PROJECT NAME] 开发指南

根据全部功能计划自动生成。最后更新时间：[DATE]

## 当前使用技术

[EXTRACTED FROM ALL PLAN.MD FILES]

## 项目结构

```text
[ACTUAL STRUCTURE FROM PLANS]
```

## 常用命令

[ONLY COMMANDS FOR ACTIVE TECHNOLOGIES]

## 代码风格

[LANGUAGE-SPECIFIC, ONLY FOR LANGUAGES IN USE]

## 最近变更

[LAST 3 FEATURES AND WHAT THEY ADDED]

<!-- MANUAL ADDITIONS START -->
<!-- MANUAL ADDITIONS END -->

<!-- SPECKIT:CONTEXT:START -->
<!-- 本区间由 .specify/scripts/powershell/update-agent-context.ps1 自动生成，手改会被覆盖 -->

## 当前使用技术（由 specs/*/plan.md 汇总）

| 项 | 结论 |
|---|---|
| Language/Version | Python **3.12.14**（DSH 运行时；`sqlite3` 模块 3.53.1） |
| Primary Dependencies | **运行时零第三方依赖**；开发期三个工具 **vendor 进仓库目录**（pytest 9.2.0 / ruff 0.17.6 / mypy 2.4.1，共 12 个 wheel） |
| Storage | **SQLite**（全部表按规范 1.6/3.1 建，金额整数分，`bar` 带 `kind`）+ **CSV**（对外交付） |
| Testing | **pytest 9.2.0（vendor）**；文件 `tests/test_<模块名>.py`、函数 `test_<被测行为>` |
| Target Platform | Windows 10 单机，`D:\AI文档\软件开发` 本地目录 |
| Project Type | **CLI 单进程**（`python -m stockgroup`），无服务、无端口 |
| Performance Goals | 单日全流水线 **≤ 25 分钟**（现状 19:30 起跑、20:00 前交付 = 30 分钟窗口）；SQLite 灌库 **< 180 s**、全池查询 **< 2 s**、库 **< 500 MB** |
| Constraints | ①`D:\AI文档\BOT` 只读 ②断言不得注释掉 ③一封定稿禁止重发 ④跨日口径不一致必须拒绝比较 ⑤金额整数分、时间 UTC TEXT、连接必须有 `PRAGMA foreign_keys=ON` |
| Scale/Scope | 全池 4,606 只 / 可交易池 **4,423**（12-04）/ 日 K 2,899,492 行（+etf 3,200 +index 3,840 = 2,906,532）/ 单只 640 根 / 3 账户 |

## 已规划的功能

- `specs/001-stockgroup-pipeline/`
<!-- SPECKIT:CONTEXT:END -->
