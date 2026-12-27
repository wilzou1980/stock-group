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

## 全组必读：团队协作规范

**动手改任何文件之前，先读 `docs/规范/团队协作规范_20261207.md`（v1.4，25 条）。**

其中与日常最相关、最容易违规的四条：

- **C-01 只改自己创建的文件**。别人创建的文件（含上级创建的）一律不得直接改，只能派回创建者。判定：`git log --diff-filter=A --format='%an' -- <文件>`。上级（Main Bot / 群管理员 / 开发经理）也不例外，其权力是派工与验收，不是替下级动笔。
- **G-01 禁止 `git add -A` / `git add .`**。必须逐个列出本次提交的文件路径，否则会把别人正在改的文件一起扫进提交。
- **E-02 报告「测试通过」必须同时报基线失败的条数**；**E-03 禁止注释断言、删测试、吞异常**。
- **E-05 交付前跑三条门禁并把输出贴进回执**（工作目录本仓，`PYTHONPATH="vendor"`）：`<python> -m mypy` → `Success: no issues found in 209 source files`、`<python> -m ruff format --check stockgroup tests tools` → `209 files already formatted`、`<python> -m ruff check stockgroup tests tools` → `All checks passed!`。**只跑 `ruff check` 不算过格式关**；格式化后必须复跑 mypy（`# type: ignore` 被挤到别行会复现错误）。
- **跑测试与报基线都用项目解释器**：`D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe`（3.12）；裸 `python` 版本不同，会在 `test_plugin_boundary.py` 多出几条解释器假失败。报基线时把解释器路径和命令一起写上。
- **新建/修改的文件一律 LF**：Windows 下脚本 `print` 重定向到 `.txt`/`.md` 会写成 CRLF，生成脚本要显式 `sys.stdout.reconfigure(newline='\n')`（或 `open(..., newline='\n')`）；提交前用 `grep -c $'\r'` 自查，改完用 sha256 自证内容未变。

代码风格另见 `docs/规范/代码编写规范_20261204.md`（v1.1，D-01~D-09 可执行验收命令）。
- **界面只做桌面 Web 端**：以 1440 宽为基准，不写窄屏/移动端适配规则——`app.css` 的窄屏媒体查询已按产品决定移除。页面里的长路径、长文件名要能断行，不得把页面撑宽。
- **测试与验证不得写真实的 `data/outputs/` 或 `data/collect/`**：单测用 `tmp_path`/替身（已有守卫会在写入时红）；确需真跑流水线时，先说明会重写哪些文件，副作用必须如实写进回执。
- **结束回合前先把本单产物落盘**：回执/定稿/报告文件必须写完保存再结束回合，不能只发一句「我先读…」「进度…」就收尾——本季已两次因此 Work 被关、文件未写而整单重派。
- **已知路径的文件自己取，不请用户代劳**：`D:\AI文档\BOT` 只读可直接读取，样本自行复制到工作区（如 `docs\需求\`）再用（用户原话：「你知道路径直接复制处理」）。
- **没有必须拍板的事项就不要停下来等确认**：只有真正需要用户决定的事情才上报，其余按既定口径继续推进（用户原话：「没有必须要我确认的事项就持续推进开发工作」）。
- **派工前先判断能否并行**：能并行的任务（前后端、不同目录）同时下发，不默认串行；但同一目录同时只留一个写任务（用户原话：「以后派任务时首先判断是否可以并行」）。
- **回执发在对应 Work 里才算交付**：以 Work 答复发出、对方收到即结单；只写在本地或群里等于没交，交完顺手确认该 Work 已关——用户已多次追问「通知开发经理了吗？」。
- **不得新增对 `D:\AI文档\BOT` 的运行时依赖**：目标是彻底脱离股票投资组，新代码需要的输入（universe、trade_data、data_hub）先落到本仓库（`data/collect`、`data/hub`）；legacy 分支只保留、不扩张。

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
| Scale/Scope | 全池 4,606 只 / 可交易池 **4,423**（12-04）/ 单只 640 根 / 3 账户。日 K 行数**不写死**：随源数据每交易日增长（已满 640 根的 4,449 只净增 0，未满的 157 只次新股每日 +3 行）；2026-12-09 实测 2,907,003 行（daily 2,899,963 + etf 3,200 + index 3,840），只作记录、不作判据 |

## 已规划的功能

- `specs/001-stockgroup-pipeline/`
<!-- SPECKIT:CONTEXT:END -->
