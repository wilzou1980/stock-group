# 实现计划：股票投资组程序化流水线

**Branch**: `001-stockgroup-pipeline` | **Date**: 2026-12-04 | **Spec**: `D:\AI文档\BOT\sessions\2026-12-03-2000-股票投资组程序化需求\股票投资组程序化_需求文档_v1.md`（627 行，v1）
**输入**: 需求文档 v1 + 2026-12-04 真实数据与环境的实测复核结果
**部署形态**: 单机本地运行（用户 2026-12-04 指定），不联网、不服务化

> **本文档的每一条事实都标注了来源**：【实测】= 我在本机执行命令得到的真实输出；【需求】= 需求文档原文；【待确认】= 无证据、需用户拍板。凡标【实测】的都在 `research.md` 有命令原文与输出。**没有一条是推测出来的数值。**

---

## 摘要

把现有 **449 个不同逻辑的脚本 / 860 个文件**（去掉日期副本后）收敛成一个 **Python 包**，用一条命令跑完一个交易日：

```
python -m stockgroup run 2026-12-04
```

技术路线四句话：

1. **存储分两层**——A股行情明细进 **SQLite**（最终版实测 2,906,532 行灌库 82.67 秒、库 409.2 MB、全池最新日查询 0.0244 秒），交付物仍出 **CSV**（下游兼容现有 `load.py` 与全部历史口径）。`bar` 表带 `kind` 列区分 daily/etf/index，因为三个目录**存在同码不同物**（`000001` 在 `daily/` 是平安银行、在 `index/` 是上证指数）。
2. **账户用四张表 + 持久化棘轮**——替代现在「每天复制一份 `acct_<日期>.py` 把持仓写死在源码里」。
3. **三位交易员共享一个基类 + 三个策略插件**——止损（甲/乙/丙）、费用、T+1、仓位、报账只在基类实现一次。
4. **所有断言内建成 FAIL 门禁**——四式对账、漏斗闭合、latest==当日份、mismatch==0、口径跨日可比性；任一不过就停，不产出「看起来正常」的报告。

**两个最关键的决定，都不是偏好而是本机约束推出来的**：

- **运行时零第三方依赖**：【实测】现有 449 个脚本**没有任何一个 import pandas**，只用 `csv/json/re/glob/urllib/sqlite3` 等标准库；本机 python 3.15.2 与 3.10.11 都没装 pandas，且 `pip install` 在本机**整体不可用**（PyPI 证书握手超时）。所以新项目运行时只用标准库 + `sqlite3`，装完 Python 就能跑。
- **开发期三个工具靠 vendor 目录而非 pip**：规范 v1.1 强制 pytest（3.2-12）与 ruff/mypy（3.2-2），而 pip 装不上任何包。实测可行路径是把 wheel 抓到本地 `vendor/` 解压后加 `PYTHONPATH`，已跑通 `pytest 9.2.0` / `ruff 0.17.6` / `mypy 2.4.1`（共 12 个 wheel，缺一不可）。这是唯一能同时满足规范与本机离线现状的做法，代价与替代方案见 `research.md` R-04 与 Q-22。

**金额一律整数分**（规范 1.6/3.2-11）：全池 11,597,968 个价格单元格的第 3、4 位小数实测**恒为 0**，压成分无损；`dist<-3%` 阈值判定翻转实测 0/0。代价是库增大到 409.2 MB、灌库 82.67 秒，换来的是四等式**精确相等**而不是「容差内相等」。PE/PB/换手率等比率字段保留 REAL——实测 `pe_ttm` 有 4,126 只带 4 位小数，压成分会真丢精度。

---

## 技术上下文

**依据**：`docs/规范/代码编写规范_20261204.md` **v1.1**（705 行，2026-12-04 21:18 更新）第 1.6 节（SQLite 命名）、1.7 节（Python 命名）、3.1 节（SQLite 硬规则）、3.2 节（Python 硬规则）、第 4 节（验收命令 D-07/D-08/D-09）。用户 m00323 已确认「本方案采用 SQLite 和 Python」。

| 项 | 结论 | 依据 |
|---|---|---|
| **Language/Version** | Python **3.12.14**（DSH 运行时；`sqlite3` 模块 3.53.1） | 【实测】`D:\deepseek\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe -V` → `Python 3.12.14`；规范 v1.1 L6 要求 Python 3.11+，满足 |
| **Primary Dependencies** | **运行时零第三方依赖**；开发期三个工具 **vendor 进仓库目录**（pytest 9.2.0 / ruff 0.17.6 / mypy 2.4.1，共 12 个 wheel） | 【实测】现有 449 个脚本无一 import pandas；三个 Python 都无 pytest/ruff/mypy；`pip` 与 `python -m venv` **均不可用**，改用 urllib 抓 wheel + 解压到 `vendor/`（见 `research.md` R-04） |
| **Storage** | **SQLite**（全部表按规范 1.6/3.1 建，金额整数分，`bar` 带 `kind`）+ **CSV**（对外交付） | 【实测】最终版：2,906,532 行灌库 **82.67 s**、库 **409.2 MB**、全池最新日查询 **0.0244 s** |
| **Testing** | **pytest 9.2.0（vendor）**；文件 `tests/test_<模块名>.py`、函数 `test_<被测行为>` | 规范 3.2-12 强制 pytest，禁 `pytest.skip` 掉失败用例；vendor 模式已实测 `pytest 9.2.0` 可跑 |
| **Target Platform** | Windows 10 单机，`D:\AI文档\软件开发` 本地目录 | 用户 2026-12-04「本地运行即可」 |
| **Project Type** | **CLI 单进程**（`python -m stockgroup`）跑业务流水线；**另有 UI 层**：本机桌面看板，标准库 `http.server` 托管、只绑 `127.0.0.1`、零第三方依赖（用户 2026-12-05 拍板 B、2026-12-07 确认「本项目需要 UI」）。业务侧无服务，UI 侧有本地端口 | 需求 §1.6 原「无 Web」句已于 2026-12-07 由用户推翻，见 `docs/需求/需求_20261206_web端与灰度替换.md` §五 |
| **Performance Goals** | 单日全流水线 **≤ 25 分钟**（现状 19:30 起跑、20:00 前交付 = 30 分钟窗口）；SQLite 灌库 **< 180 s**、全池查询 **< 2 s**、库 **< 500 MB** | 【实测】collector 全池 514.1 s；最终版灌库 82.67 s、库 409.2 MB、查询 0.0244 s |
| **Constraints** | ①`D:\AI文档\BOT` 只读 ②断言不得注释掉 ③一封定稿禁止重发 ④跨日口径不一致必须拒绝比较 ⑤金额整数分、时间 UTC TEXT、连接必须有 `PRAGMA foreign_keys=ON` | 需求 §5.3 红线 5 条；规范 3.1-1/6 |
| **Scale/Scope** | 全池 4,606 只 / 可交易池 **4,423**（12-04）/ 日 K 2,899,492 行（+etf 3,200 +index 3,840 = 2,906,532）/ 单只 640 根 / 3 账户 | 【实测】`可交易池_20261204.csv` 4,423 行；`bench_kind.py` 4,617 文件 2,906,532 行 |

**本次修订（v1.1 规范落地）改了什么——六处，每处都有实测代价**：

| # | 修订项 | 修订前 | 修订后 | 代价 / 影响 |
|---|---|---|---|---|
| 1 | 金额类型 | `REAL` 存元 | **`INTEGER` 存分，字段 `_cents`** | 价格的第 3、4 位小数实测恒为 0，压成分无损；四等式从「容差内相等」变成**精确相等**；PE/PB 等比率字段保留 REAL（实测真有 4 位小数） |
| 2 | 主键与必备字段 | `PRIMARY KEY(code,date) WITHOUT ROWID` | **`id INTEGER PRIMARY KEY` + `created_at`/`updated_at`** | 库 193.2 MB → **372.2 MB**（+93%）；灌库 19.18 s → **64.67 s**（+3.4 倍）；查询反而更快（全池最新日 0.683 s → 0.041 s） |
| 3 | 同码不同物 | 按目录区分（`load.py:78-86` 的 `daily→etf→index` 顺序） | **`bar` 加 `kind` 列 + 三列唯一键** | 库 372.2 → **409.2 MB**、灌库 64.67 → **82.67 s**；不加会致 `000001`/`000852`/`000905` 三个代码的股票与指数互相覆盖 |
| 4 | 测试框架 | unittest | **pytest 9.2.0（vendor）** | 需 vendor 12 个 wheel（pytest 5 + ruff 1 + mypy 及依赖 6），已实测跑通 |
| 5 | 连接与事务 | 未规定 | **`PRAGMA foreign_keys=ON` + `BEGIN IMMEDIATE` + `timeout 5000` + WAL** | 集中在 `data/db.py` 一处；WAL 文件加进 `.gitignore` |
| 6 | 注释与类型 | 部分函数无 docstring | **每个 `def` 五项 docstring + 全量类型标注** | 自检命令 D-07 期望「缺 docstring 的函数数=0」、D-08 期望「问题数=0」 |

**⚠️ 与实际数据的偏差（方案以实测为准，不硬编码需求里的旧数）**

| 需求文档写的 | 2026-12-04 实测 | 处理 |
|---|---|---|
| 可交易池 4,424 | **4,423**（ST 181 只、退市整理 2 只，4,606−181−2） | 池表读取，不硬编码 |
| 名单 pct_watchlist 32 只、上限 40 | **35 只** | 读 meta，超上限由断言拦 |
| `check_daily.py` 约 250 行 | **489 行** | 按 489 行拆模块 |
| `trade_data/load.py` 26 行 | **137 行** | 按其 13 个函数的真实签名建模 |
| 日 K 每只 640 根 | 全量实测 min **32** / median 640 / **<130 根 23 只** | 保留「<130 根即剔」断言，不假设都满 |
| §2.6 源只讲日 K/资金/估值 | 12-04 起**快照是 Wind 首发价格 + 腾讯兜底其余列**（meta: `wind_got 4602 / tencent_fallback 4`） | 增加「列级混源」断言 |
| 估值只写 pct_watchlist | 实有三套：`valuation_`(11 列) / `pct_local_`(9 列) / `pct_watchlist_`(15 列) | 分开建模，三套各自断言 |
| 财务目录一层 | `财务/` 下还有 `indicators/ statements/ derived/` 三层 | 契约按真实层级写 |

**⚠️ 规范 v1.1 与需求文档的冲突（3 处，全部已按规范解决，无需用户再拍板）**

| # | 冲突点 | 需求文档原话 | 规范 v1.1 | 本方案取法 |
|---|---|---|---|---|
| 1 | 账户/交易表金额类型 | 用例给的是元（`205,173.27`） | 3.1-6 金额只整数分 | **库里存分，报告渲染时还原为元**；验收仍比 `205173.27` 元，转换在 `money.py` 一处 |
| 2 | 止损价「四舍五入到分」 | `round(last - 2*ATR, 2)` | 3.2-11 禁内置 `round()` | 改 `Decimal.quantize(0.01, ROUND_HALF_UP)`；对正值两法结果相同，但对我这个只有正值的场景应选合规写法 |
| 3 | 主键形态 | 未规定（可交易池/流水按 code+date 定位） | 1.6 必须 `INTEGER PRIMARY KEY` 或 `TEXT PRIMARY KEY` | 加自增 `id`，`code+date` 降为**唯一索引**——语义不变，定位能力保留 |

---

## 宪章检查

**门禁来源**：`.specify/memory/constitution.md` v1.0（生效 2026-12-05，共七条）。2026-12-05 由开发经理补齐，同日又把 `spec.md` 缺失从告警升为**硬门禁**。实测两态（2026-12-05 10:14 复跑）：
- 默认（`spec.md` 缺失）：输出 `"GATE":"blocked"`、`BRANCH=main`、`FEATURE_DIR=...\specs\001-stockgroup-pipeline`、`WARNINGS=["FEATURE_SPEC 不存在：...\spec.md"]`，**exit=2**，stderr `门禁未通过：... 补 spec.md，或加 -AllowMissingSpec 显式放行。`
- 加 `-AllowMissingSpec`：`"GATE":"pass"`、exit=0，`WARNINGS` 里多一条「门禁已显式放行……下游报告必须转述本条」。

**当前本方案处于 blocked 状态**，这是如实结果：`spec.md` 我不代写，等需求方补。

逐条对照七条（非模板默认五条）：

| 宪章条款 | 状态 | 本方案如何体现 | 可执行判据 |
|---|---|---|---|
| **第一条 TDD Flow** | ✅ 通过 | 三个策略模块先写「已知输入的期望输出」测试再写实现：`tests/golden/` 存 2026-12-03 与 12-04 的真实期望值（右长 8 只 / 左长 233 只 / 右交形态池 1,142 / 筛选 A14 B33 C11 D4,366），实现必须复原这些数 | `PYTHONPATH=./vendor <python> -m pytest tests -q` 全绿，回执贴命令原文 + 通过/失败计数 |
| **第二条 依赖倒置与解耦** | ✅ 通过 | 策略层只依赖 `DataPort` 接口，不直接读 CSV/SQLite；换源不改核心逻辑；路径阈值走配置不硬编码 | `traders/base.py` 不 import `csv`/`sqlite3`；`tests/unit/test_trader_base.py` 用内存夹具驱动 |
| **第三条 覆盖率 > 90%** | ⚠️ 降级（已登记） | 核心逻辑不用覆盖率工具衡量，改用「关键数黄金测试 + 四式断言」：账户四等式、止损甲乙丙、费用、棘轮、十判据。宪章第 3 条判定方式已给出替代路径（「无覆盖率工具的场合，改按『核心函数逐个有对应用例』清单核对，清单须写进回执」），本方案依此执行 | 每个核心模块在 `tests/` 有对应 `test_*.py`；回执附「核心函数 ↔ 用例」对照清单；`research.md` R-05 记录为何不用 coverage.py |
| **第四条 Mock 边界** | ✅ 通过 | 只 mock 两处边界：邮件 SMTP（`tests/integration/test_mail.py` 桩替换 `smtplib.SMTP_SSL`）与行情抓取（collector 用 `fixtures/`）。核心实体（策略类、账户、对账器、K 线）不 mock。时间可注入：`as_of` 一路传参，策略内不读系统时钟 | `tests/` 里 `mock`/`patch` 只出现在 `test_mail.py` 与 `test_collector.py`；`grep -rn "datetime.now\|date.today" stockgroup/traders/` 必须为 0 命中 |
| **第五条 性能与 UI** | ✅ 通过（v1.1 重写） | **本项目有 UI 层**（用户 2026-12-05 拍板 B = 桌面看板、2026-12-07 再次确认「本项目需要 UI」）：标准库 `http.server` 托管、只绑 `127.0.0.1`、零第三方依赖、不引前端框架；UI 只是视图层，只读 SQLite 与已生成产物，业务写入仍在 CLI。UI 验收不用交互式自动化，改三条可跑命令：①`docs/设计/contrast_check.py` 35 组对比度全过；②`docs/设计/shoot_screenshots.sh` 四断点截图非空；③`netstat -ano \| findstr :<端口>` 只出现 `127.0.0.1`，出现 `0.0.0.0` 即 FAIL。性能可测：`python -m stockgroup bench` 打印灌库秒数与全池查询秒数，验收线 **灌库 < 180 s、查询 < 2 s、库 < 500 MB**（最终版实测 82.67 s / 0.0244 s / 409.2 MB，留 2.2 倍、82 倍余量）。验收线已写定，实测超线即 FAIL，不调阈值 | 三条 UI 命令的真实输出 + `bench` 数字，超线即 FAIL |
| **第六条 数据与口径红线** | ✅ 通过 | ①金额 `INTEGER` 分（`_cents`）、比率保留 `REAL`，禁 float、禁内置 `round()`，见 `data/money.py`；②每连接 `PRAGMA foreign_keys=ON`、写事务 `BEGIN IMMEDIATE`、WAL、`-wal`/`-shm` 不入库；③时间存 UTC TEXT；④跨日口径不一致拒绝比较（`caliber-diff` 退出 2 并标 NOT COMPARABLE）；⑤`D:\AI文档\BOT` 只读 | 规范 v1.1 D-07/D-08/D-09 三条命令；`check_sql.py` 三项须全 0 |
| **第七条 注释与命名** | ✅ 通过 | 全量执行规范 v1.1，R-01~R-04 不可豁免。已建成 `contracts/coding-standard-compliance.md`（388 行）逐条映射 | D-01~D-09。2026-12-05 09:56 对 `tools/` 4 个文件复跑：D-07 `共检查 4 个文件 / 缺 docstring 的函数数=0`、D-08 `问题数=0`、`ruff check stockgroup tools` → `All checks passed!`。**D-09 现为 `SQL 注释缺项=0 PRAGMA foreign_keys 命中=0 WAL 残留=0` 且 exit=1**——`stockgroup/` 只有 `.gitkeep`、`data/migrations/` 下无 `.sql`，检查器如实报「data/migrations 目录不存在」，不假装通过；实现落地后必须复测到 `PRAGMA foreign_keys 命中>=1` 且 exit=0 |

**条款来源须如实标注**：宪章七条中，**第一条、第五条、第六条、第七条标 `[用户已定]`**；**第二条、第三条、第四条标 `[经理代拟]`** —— 这三条（依赖倒置、覆盖率、Mock 边界）是为让门禁可执行而由开发经理起草的，**用户尚未逐条确认**。若用户否决其中任一条，上表对应行需重写，但不影响其余条款的通过状态。

**尚欠项**：`specs/001-stockgroup-pipeline/spec.md` 仍不存在（需求来源是外部文档 `D:\AI文档\BOT\sessions\2026-12-03-2000-股票投资组程序化需求\股票投资组程序化_需求文档_v1.md`，627 行 / 32,667 B / md5 `678ddfb8167ef6e3f5a7d3a95aaf17e3`，不在本工作区）。开发经理 2026-12-05 已把缺 spec 升为硬门禁，`setup-plan.ps1` **会 exit 2 阻断**，不再是只告警。补 `spec.md` 需先把需求文档放进本工作区 `docs\需求\`（取件由用户完成，我不跨工作区引用），再由我按 `.specify/templates/spec-template.md` 的五条铁律转录（开发经理已授权，条件是逐条标 `[来源：…]`、不代做需求判断、不可判定项直接标出）。

---

## 项目结构

### 文档结构（本功能）

```text
specs/001-stockgroup-pipeline/
├── plan.md          # 本文件
├── research.md      # Phase 0：16 条技术决策（R-01~R-16），每条 Decision/Rationale/Alternatives
├── data-model.md    # Phase 1：SQLite 表结构 + CSV 契约 + 状态机
├── quickstart.md    # Phase 1：从零到跑通一天的可执行步骤
├── contracts/       # Phase 1
│   ├── csv-contracts.md              # trade_data 6 类 + data_hub 15 类的真实表头与断言
│   ├── cli-contracts.md              # 12 条命令的入参/退出码/输出/`--json` 字段
│   ├── trader-contracts.md           # 共享基类接口 + 三个策略插件必须实现的方法
│   └── coding-standard-compliance.md # v1.1 规范逐条映射 + D-07/D-08/D-09 实测
├── spec.md          # 缺（需需求方补，见「尚欠项」）
└── tasks.md         # 待 Phase 2 生成（不在本次交付，实现归开发 Bot）
```

### 源码结构（仓库根）

```text
stockgroup/                      # 主包，运行时零第三方依赖
├── __init__.py
├── __main__.py                  # python -m stockgroup 入口
├── cli.py                       # argparse 子命令分发
├── config.py                    # 口径版本、路径、阈值常量（魔法值集中地）
├── errors.py                    # StockgroupError 项目异常基类 + GateFailure 等子类
├── data/                        # 数据层
│   ├── db.py                    # 唯一 connect()：foreign_keys=ON / BEGIN IMMEDIATE / timeout 5000 / WAL
│   ├── migrations/              # 001_建行情表.sql … 004_建口径表.sql + run.py
│   ├── money.py                 # 元 ↔ 分 唯一换算层（Decimal + ROUND_HALF_UP）
│   ├── csvio.py                 # BOM/行尾/编码安全的 CSV 读写（统一 utf-8-sig）
│   ├── store.py                 # UPSERT、按日/按码查询
│   ├── contracts.py             # 列契约定义 + 逐数据集校验器
│   ├── check.py                 # 数据层门禁（对应现 check_daily.py 489 行的 5.x 各项）
│   └── ingest.py                # CSV → SQLite 增量灌库（单事务，注释预期条数）
├── account/                     # 账户层
│   ├── models.py                # account/trade/ratchet/stopcount/holding dataclass
│   ├── ledger.py                # 买入/卖出/费用/四等式（全部整数分运算）
│   └── ratchet.py               # 吊灯线棘轮（只上不下）
├── traders/                     # 策略层
│   ├── base.py                  # TraderBase：止损甲乙丙、T+1、仓位、报账（唯一实现）
│   ├── rightlong.py             # R_S 插件
│   ├── leftlong.py              # L_S 插件
│   └── right.py                 # 筑底突破颈线插件
├── screener/                    # 十判据
│   ├── tier.py                  # 分档 + 两套口径编排（主 + tier_east）
│   ├── fundamental.py           # F1~F4（F2 取 derived 的 deduct_q/deduct_qoq）
│   └── money_tech.py            # M1~M3（含 m1_mode 三支）+ P1~P3 + 涨跌停
├── pipeline/                    # 流水线层
│   ├── runner.py                # 阶段编排（7 阶段，含采集行情）、锁、skip flag
│   ├── progress.py              # 进度文件写者：每阶段两次原子写 data/outputs/<d>/run_progress.json（UI 唯一进度来源，契约见 cli-contracts.md §9.1）
│   └── gates.py                 # 跨阶段门禁与漏斗闭合
└── report/                      # 报告层
    ├── model.py                 # 中间结构：报告要的数先算在这里
    ├── brief.py                 # 复盘简报 md（十节）
    ├── wechat.py                # 微信 txt 终稿（三交易员每人四项；Q-07 程序直接出终稿）
    ├── mail.py                  # 邮件 html + 发信日志
    └── templates/               # 只渲染，不含算式、不含常量

tests/                           # pytest；文件 test_<模块名>.py，函数 test_<被测行为>
├── unit/                        # 无 mock
├── golden/                      # 真实期望值比对
├── integration/                 # 邮件桩、collector 录制回放
└── fixtures/                    # 2026-12-03/12-04 快照切片

vendor/                          # 开发期工具 wheel 解压结果（不进 git，见 quickstart）
├── iniconfig/ packaging/ pluggy/ pygments/ pytest/     # pytest 9.2.0 依赖闭包（5 个）
├── ruff/                        # ruff 0.17.6（win_amd64）
├── bin/ruff.exe                 # wheel 把 exe 放在 <pkg>.data/scripts/，引导脚本搬到 bin/
└── mypy/ + typing_extensions/ mypy_extensions/ pathspec/ librt/ ast_serialize/
                                 # mypy 2.4.1 及其 5 个运行期依赖

data/                            # 运行期产物（不进 git）
├── stockgroup.db                # SQLite 主库（含 -wal / -shm，均不进 git）
├── collect/                     # collect 落盘根（P-01：只写本仓库）daily/ etf/ index/ + universe.csv + quotes_latest.csv + meta.json
├── tmp/                         # skip_daily_<d>.flag 等临时标记
└── outputs/<YYYYMMDD>/          # 当日产物：四份交付件 + 3 份 trader json + run_progress.json（UI 进度唯一来源）+ FAILED.json

docs/
├── 需求/                        # 需求单
├── 规范/代码编写规范_20261204.md  # 已有 v1.1，含 1.6 SQLite / 1.7 Python 章节与 D-07~D-09
└── 方案/
```

**结构决策**（为什么这样分）：

- **`trader/base.py` 与三个插件平级**，不搞 `trader/strategies/` 再嵌一层——需求硬要求「一个共享基类 + 三个插件」，两层目录会让「基类是否被绕过」这件事变难查；平级 + 一把 `grep -L "from .base import" traders/*.py` 就能证明没有绕过【需求 §1.1】。
- **`screener/` 独立于 `traders/`**：十判据是筛选员的职责，与三位交易员的选股逻辑无共享代码，硬合会造出假耦合。
- **`data/check.py` 单独存在而非塞进 `contracts.py`**：现 `check_daily.py` 489 行里有大量**历史事故换来的特例**（BOM 清单、列数只增不减、gaps 自洽、meta 指向自身 gaps 文件），这些是「防回归」而不是「描述契约」，混写会让契约文件变成事故备忘录。
- **`report/model.py` 与 `templates/` 分离**：需求 §8 明确「报告生成器先把数算进中间结构，模板只渲染，不许在模板里写算式或常量」，这是被 `build_report3` 硬编码 12-02 标的坑出来的【需求 §8】。

---

## 分层与依赖方向（不可反向）

```
cli → pipeline → {data.check, account, traders, screener, report}
                   ↓            ↓         ↓          ↓
                data.store ← 只被 account/traders/screener 读，谁都不写它
report.model ← 只接收上游算好的 dict/dataclass，不自己查库
```

三条硬规则：

1. **`report/` 不许 import `sqlite3` 或 `csv`**——报告只吃中间结构。用 `grep -n "import sqlite3\|import csv" stockgroup/report/` 期望为空来验证。
2. **`traders/` 不许写 `data/`**——策略只读数据，写账户走 `account.ledger`。
3. **`data/` 不许 import 上层**——数据层是被依赖方，反向依赖即架构破坏。

---

## 复杂度跟踪

| Violation | Why Needed | Simpler Alternative Rejected Because |
|---|---|---|
| 不用覆盖率工具（规范第 6 节 Q4 提到「注释覆盖率是否改 1.2」，本质是覆盖率门禁问题） | 本机 `pip install` **不可用**（PyPI 证书握手超时，实测），coverage.py 装不上；且需求明确「不为跑通加装」 | 装 coverage.py 需要一个能联网且证书正常的 pip 环境，本机不具备；改用黄金测试锁定关键数，判据更硬（数值必须逐项相等，而不是「跑过就算」）。代价是「未被执行的分支」不被统计——这条风险我登记在 R-09，不假装已覆盖 |
| **vendor 三个开发工具进仓库（pytest/ruff/mypy）而不是 pip 安装** | 规范 3.2-2 要求过 ruff 与 mypy 基线、3.2-12 要求用 pytest，而本机 `pip` 与 `python -m venv` 都不可用 | 改用 unittest + 手写 lint 会直接违反规范 3.2-2/3.2-12；而 pip 的失败已实测到底（`Could not find a version that satisfies the requirement pytest (from versions: none)`），不是配置问题。vendor 是唯一能同时满足「规范要求」与「本机无网」的路；实测 12 个 wheel 已跑通三工具 |
| CSV 与 SQLite 双写（同一份行情存两处） | CSV 是对外交付契约（下游 `load.py`、历史口径、简报附件都要查 CSV）；SQLite 是查询加速层 | 只留 SQLite 会打断所有历史比对与现有 `load.py` 消费方；只留 CSV 则每次全池扫描 4,606 个文件，实测纯解析就要 19 s 以上，反复扫会到分钟级 |
| 保留 `check.py` 里大量「只增不减」的历史特例 | 这些特例每一条都对应一次真实事故（BOM 混用致 `\ufeffcode` KeyError、latest 被文本重写折行、meta 自报 gaps 条数与文件不符、列数静默减少） | 简化成「统一 UTF-8 无 BOM、统一 LF」会与磁盘上 16 个数据集的历史份冲突（实测 12-04 有数据集带 BOM、有不带），要么重写全部历史份（破坏 as_of 分文件的规矩），要么放过真实缺陷 |
| **金额全改整数分导致库体积 +93%、灌库 +3.4 倍** | 规范 1.6 与 3.2-11 强制；且用整数做四等式是精确相等 | 用 REAL 存元加容差比较，会让「总资产 = 现金 + 市值」这条红线依赖一个我拍的数字（容差 0.01？0.05？），任何一次对不平都能被容差吞掉——这正是 12-03 事故的形态。整数分的代价是磁盘与 45 秒，换的是「对不平就一定是真错」 |

---

## 实施分期与验收（对齐需求 §9.1）

| 期 | 范围 | 验收（每条都要能执行） | 基准值来源 |
|---|---|---|---|
| **一期** 数据层 + 账户层 | `data/`、`account/`、SQLite 灌库 + 历史全量迁移 | ①`python -m stockgroup ingest --all` 后 `SELECT COUNT(*) FROM bar` = **2,906,532**（`WHERE kind='daily'` = **2,899,492**）、`MIN/MAX(trade_date)` = **2023-11-28 / 2026-12-04**、**有效截面起点** = **2024-04-17**、daily 码数 **4,606** ②`ingest-hub` 后 `days_all_tables=5`、`days_core_only=21`、分位 `distinct_as_of=8` ③**逐笔可复算区间 2026-11-23~2026-12-04** 重放，三账户总资产复现：右长 **205,173.27** / 左长 **179,620.75** / 右交 **200,000.00**（12-04 值）④**结果可比区间 2026-10-21~2026-11-20** 只比简报总资产与持仓，不要求逐笔 ⑤四式余额为 0 | 【实测】`复盘简报_最新.md` 12-04 + 迁移边界探查 + `bench_kind.sqlite` |
| **二期** 三策略 + 十判据 | `traders/`、`screener/` | 用 2026-12-03 数据跑：右长候选 **8** 只、左长 **233** 只、右交形态池 **1,142**（A0/B13/C890/D239）、筛选主口径 **A14/B33/C11/D4,366** 与对照 **A8/B31/C9/D4,376** 逐项相等 | 【需求 §9.2】+ 附录 A |
| **三期** 流水线 + 四报告 | `pipeline/`、`report/` | `python -m stockgroup run 2026-12-03` 一条命令产出四份文件，退出码 0，且简报 md 的 md5 与当期交付物可比 | 【需求 §9.3】 |
| **四期** 口径版本 + 历史回放 | `config.py` 口径表、`show-caliber-diff` | `python -m stockgroup caliber-diff 2026-12-02 2026-12-03` 能列出「12-02 A16 只中仅 2 只留存、新进 12 只」，并标「不可比」；历史回放在 **A 段（2026-11-23~2026-12-04）** 能全指标跑通，B 段（2026-11-06~2026-11-20）跑日K类策略并对无源判据打印「无源」而非 0 | 【需求 §7】漂移表 + 迁移分段 |

**分期不许跳**：一期验收不过就做二期，等于在错的账上叠策略，12-03 的事故就是这类叠加（445 行旧 + 446~720 行新拼接成一份报告）。

---

## 历史数据全量迁移（用户 2026-12-05 拍板：全量迁）

**结论先写清：能迁的都迁，但「全量」不等于「所有数据都从 2023-11-28 起齐」——磁盘上的数据本身不是齐的，这点必须先说。行情 `MIN(trade_date)` 确实是 2023-11-28，但那天只有 1 只股票（002731 停牌使 640 根窗口整体前移）；真正能当全市场截面的起点是 2024-04-17。**

### 实测边界（脚本 `sessions\2026-12-05-0828-全量迁移可行性核查\probe_migration_boundary.py`）

| 数据集 | 有日期份数 | 区间 | 迁移处理 |
|---|---:|---|---|
| `trade_data/daily`（日K） | 4,606 只 | **2023-11-28 ~ 2026-12-04**（MIN 是 002731 停牌股前移窗口），有效截面起点 **2024-04-17**，共 **2,899,492 行** | **全量迁**（含 92 天稀疏尾巴，留证不参与截面）；与 etf/index 合计 4,617 文件 2,906,532 行，一次灌库 **82.67 s / 409.2 MB** |
| `trade_data/etf` + `index` | 5 + 6 只 | 同窗口 | 全量迁（量小）；**与 daily 存在同码不同物**（`000001`/`000852`/`000905`），靠 `bar.kind` 区分 |
| 标的池/universe | 21 | 20261106 ~ 20261204 | 全量迁 |
| 收盘快照/snapshot | 21 | 20261106 ~ 20261204 | 全量迁 |
| 资金流/moneyflow | 21 | 20261106 ~ 20261204 | 全量迁（含两源列，绝不拼接） |
| 行情索引/price_index | 21 | 20261106 ~ 20261204 | 全量迁 |
| 估值/valuation | 19 | 20261106 ~ 20261204 | 全量迁；`pe_pct` 整列为空，登记 gaps |
| 财务/indicators | 19 | 20261106 ~ 20261204 | 全量迁 |
| 基础资料/f10 | 12 | 20261106 ~ 20261204 | 全量迁，缺的日子标「无源」 |
| 名单请求/pct_watchlist | 18 | 20261108 ~ 20261204 | 全量迁（缺 20261106/20261109/20261202） |
| 事件/lhb | 18 | 20261106 ~ 20261201 | 全量迁（可选集，不进门禁） |
| 政策/policy | **6** | 20261106 ~ 20261201 | 全量迁（可选集，不进门禁）；目录有 8 个日期，其中 20261108 周日、20261121 周六不在交易日历 |
| 估值/pct_local（PE 分位） | **8** | **20261123 ~ 20261204** | 只有这 8 天有源（缺 20261202/20261203），**更早无解**；缺口合计 **47 条** |

三条必须记住的边界：

1. **日K 是 640 根滚动窗口，有效覆盖起点是 2024-04-17，但 MIN(trade_date) 是 2023-11-28**。`tools/build_trade_data.py:286` 与 `:433` 都是 `raw_kline(pc, 640)`，腾讯接口上限 640 根；每只股票的窗口各自以**它自己的最后一个交易日**为右端向前取 640 根，所以停牌股会把窗口整体前移。实测：
   - `MIN(trade_date)` = **2023-11-28**，但那天只有 **1 只**（002731，2026-11-12 起停牌，640 根窗口从 2023-11-28 拉到 2026-11-12）；
   - 2024-04-17 之前共 **92 个交易日、合计只有 4,349 行**，单日最多 726 只（2024-04-16），**不是全池截面**；
   - 2024-04-17 当天 **4,447 只**，此后 640 个交易日**单日最少也有 4,425 只**；
   - 起始日分布：`<2024-04-17` **727 只**（新上市 + 停牌前移）、`=2024-04-17` **3,722 只**、`>2024-04-17` **157 只**（次新股）；满 640 根 **4,449 只**，不足 640 根 **157 只**（最少 32 根）。
   - **结论：2024-04-17 是全池截面回放的可信起点；2023-11-28 ~ 2024-04-16 这 92 天只能当个别股票的稀疏样本，不能当全市场截面用。** 更早（2023-11-28 之前）确实磁盘上没有、接口也拉不回。
2. **`pct_local` 只有 8 个日期（20261123 起）**，比原判断的「12-01 起」更窄。PE 分位在更早的日子**没有任何源**（`valuation_*.csv` 的 `pe_pct` 整列为空，`pct_coverage 0`）。所以回放若依赖 PE 分位，起点只能到 **2026-11-23**。
3. **10 张表全部齐全的日子只有 5 天**，实测交集为 `20261124 / 20261125 / 20261127 / 20261130 / 20261201`（脚本 `probe_ten_tables.py`）；把两张本就稀疏的可选表（`事件/lhb` 18 天、`政策/policy` 6 天）排除后是 **11 天**：`20261112 / 20261117 / 20261120 / 20261123 / 20261124 / 20261125 / 20261126 / 20261127 / 20261130 / 20261201 / 20261204`；**4 张核心表（universe/snapshot/moneyflow/price_index）齐全的日子有 21 天**（20261106~20261204）。→ 所以「A 段」实际是**全层齐全 8 天**（8 表交集再与 `pct_local` 取交），不是区间内全部 10 个交易日；21 个交易日内的缺口记录合计 **47 条**。

### 迁移策略（按数据可信度分四段，不是一刀切）

| 段 | 区间 | 有哪几层 | 用途 | 门禁 |
|---|---|---|---|---|
| **A 段 完整层** | 2026-11-23 ~ 2026-12-04（区间内 10 个交易日，**全层齐全的只有 8 天**：缺 20261202、20261203 的 `pct_local`） | 日K + 4 核心表 + 估值 + 财务 + 分位 + 名单 | 可跑**全部**策略与十判据，可作为验收基准日 | 全门禁；无分位的 2 天按 B 段口径跑 |
| **B 段 核心层** | 2026-11-06 ~ 2026-11-20（11 个交易日） | 日K + 4 核心表（+ 部分估值/财务） | 可跑 R_S / 左长五门 / 右交形态（这三者只用日K），**十判据的 M1 与 P3 受限**（无分位） | 只跑日K类策略，跳过依赖分位的判据并标「无源」 |
| **C 段 纯行情层** | 2024-04-17 ~ 2026-11-05（619 个交易日） | 只有日K，但**是全池截面**（单日 ≥4,425 只） | 只能做**技术面**回放（ATR、颈线、形态、止损线位置） | 不跑十判据、不出简报，只供策略参数校验 |
| **C− 段 稀疏尾巴** | 2023-11-28 ~ 2024-04-16（92 个交易日，合计 4,349 行） | 只有个别股票的日K（单日最多 726 只，多数日子几十只） | **不做回放**，仅入库留证 | 任何截面统计都必须 `WHERE trade_date >= '2024-04-17'`，否则分母错 |

### 账本重放的真实起点

需求 §9.1 要求「重放历史交易，三账户总资产与现报告逐分对上」。实测账本真相：

- **历史简报只有 32 份，20261021 ~ 20261204**（在 `D:\AI文档\BOT\groups\股票投资组\Chief\output\`），其中 **11 天（20261021~20261104）连 4 张核心表都不全**——那 11 天只有简报、没有对应行情 CSV，**账本可对但交易不可复算**。
- `右侧长期持有交易员\data\` 有 `acct_*.py` 10 个（20261123~20261204）；左长与右交**一个都没有**，其账本散在 `_calc_*`/`_gen_*`/`_agg_*` 日期脚本里。
- **所以账本重放的可靠起点是 2026-11-23**（A 段起点），不是 2026-10-21。10-21~11-20 那段只能用简报里的总资产数字做「结果比对」，无法逐笔复算。

### 迁移命令与验收

```bash
# 1. 建库
<python> -m stockgroup init

# 2. 迁全部行情（daily+etf+index 共 4,617 文件 2,906,532 行，实测 82.67 s / 409.2 MB）
<python> -m stockgroup ingest --all

# 3. 迁 data_hub 全部历史份（按 as_of 原样入档，不重算）
<python> -m stockgroup ingest-hub --from 20261106 --to 20261204

# 4. 验收：行数与日期边界
<python> -m stockgroup bench
```

验收条目（可判定）：

- `SELECT COUNT(*) FROM bar` = **2,906,532**；`WHERE kind='daily'` = **2,899,492**
- `SELECT MIN(trade_date), MAX(trade_date) FROM bar` = **`2023-11-28`** / `2026-12-04`（MIN 来自 002731 停牌股前移窗口，**不是 2024-04-17**）
- **有效截面起点**：`SELECT MIN(trade_date) FROM (SELECT trade_date FROM bar WHERE kind='daily' GROUP BY trade_date HAVING COUNT(*) >= 4400)` = **`2024-04-17`**（该日 4,447 只；此前 92 个交易日合计只有 4,349 行、单日最多 726 只，属早期稀疏尾巴）
- `SELECT COUNT(DISTINCT trade_date) FROM bar WHERE kind='daily'` = **732**（92 天稀疏尾巴 + 640 天全截面）；其中 ≥2024-04-17 的 **640 个**交易日单日均 ≥4,425 只
- `SELECT COUNT(DISTINCT code) FROM bar WHERE kind='daily'` = **4,606**；`SELECT COUNT(DISTINCT code) FROM bar` = **4,617**
- 全池最新一日收盘价查询 = **4,602 行**
- 同码不覆盖检查：`SELECT close_cents FROM bar WHERE kind='index' AND code='000001' AND trade_date='2024-04-17'` = **307138**（上证指数 3071.38 元），同码同日 `kind='daily'` 应为 **845**（平安银行 8.45 元）
- 分位表 `SELECT COUNT(DISTINCT as_of) FROM pct_local` = **8**（20261123~20261204）
- 缺源登记表里，`pct_local` 在 20261123 之前的每个请求日都必须有一条 `missing_reason='no_source'`，**不许留空当 0**

**禁止事项**：不许为了让回放「看起来完整」而用后一日分位回填前一日、不许用 `fillna(0)` 补 PE 分位、不许把 2024-04-17 之前的行情当成「没取到」去补拉（接口上限 640 根，拉不到）。

---

## 待确认事项（不替用户决定）

完整清单见 `research.md` §待确认。**v1.1 规范落地后，原先的 Q-02（技术栈冲突）已由用户 m00323 拍板解除**；**Q-21（体积/耗时翻倍）与 Q-04（历史数据全量迁移）已由用户 2026-12-05 拍板接受/全量迁**。原列七条中，**Q-01、Q-03 已由开发经理于 2026-12-05 解除**（见下）；**Q-05 / Q-06 / Q-07 / Q-08 / Q-09 / Q-22 / Q-25 七条已由用户 2026-12-05 拍板**（见下）；**Q-27、Q-33 已由用户 2026-12-07 拍板**（Q-27 归 `'止损'`、Q-33 启用计划内分批，依据 `docs/决策/拍板记录_20261207_Q27_Q33.md`）；**Q-36、Q-37 已由用户 2026-12-07 拍板**（Q-36 加 `trade.close_reason` 受约束枚举列、迁移 `006`；Q-37 吊灯止盈进禁买期、落库记 `'止损'`，依据 `docs/决策/拍板记录_20261207_Q36_Q37.md`）；**Q-35、Q-38 已由用户 2026-12-07 拍板**（Q-35 首批 = 该标的预算 40%、其后每批 ≤ 前一批实际成交金额 80%、批数无硬上限、条件④只约束第 2 批及以后、基数由 60,000 换为总资产 1/3、40% 只约束备选路径；Q-38 每交易日扫全持仓、0 确认日、执行价 = 触发当日收盘价（全手册唯一当日成交口径，三条配套约束）、逻辑失效本轮不做，依据 `docs/决策/拍板记录_20261207_Q35.md`、`docs/决策/拍板记录_20261207_Q38.md`）。**当前仍开放 16 条**：Q-10 / Q-11 / Q-12 / Q-13 / Q-14 / Q-15 / Q-16 / Q-19 / Q-20 / Q-26 / Q-28 / Q-29 / Q-30 / Q-31 / Q-32 / Q-34（Q-23、Q-24 已由开发经理 2026-12-05 裁定为已定，Q-17 因实现已改语义名而关闭；Q-32/Q-33 是 W23 补契约时新登记的两条策略口径，Q-34 是 W36 补 `--json` 契约时新增，Q-35/Q-36 由 2026-12-07 两条拍板带出，Q-37（吊灯止盈是否进禁买期）、Q-38（强制清仓触发条件与执行价）当晚补入，Q-35/Q-36/Q-37/Q-38 当晚又已拍板关闭；全局总表见 `README.md` §3，**条数以 `README.md` §3.1 现场 `grep -c` 为准**）。**当前无阻塞开工项**——原「唯一阻塞开工的是 Q-27」已随该条拍板作废；**Q-38 拍板前它阻塞清仓功能开工，现已解除**：Q-27 定「记哪个 `op_type`」、Q-36 定「记哪个 `close_reason`」、Q-38 定「什么时候判 + 按什么价成交」，清仓功能三块齐备。**但清仓逻辑本身仍未实现**——`traders/` 下 `should_exit()` 钩子已有（`base.py:165` 定义、`base.py:352` 调用）但三个插件全是 `return None`（`leftlong.py:362`、`rightlong.py:295`、`right.py:519`），`apply_stops()` 里也没有第 0 步强制清仓分支，需按 §2.5 第 0 步与 §2.5.0 三条约束新写。

- ~~**Q-01**：要不要先补 `.specify/`（`setup-plan.ps1`、`constitution.md`）让 speckit 门禁真能跑？~~ → **已由开发经理解除（2026-12-05）**：`.specify/` 已建成，含 `memory/constitution.md`（七条宪章 v1.0）、`scripts/powershell/setup-plan.ps1`、`update-agent-context.ps1`、`templates/plan-template.md`、`templates/agent-file-template.md`、`templates/spec-template.md`（140 行，2026-12-05 补）。实测：`setup-plan.ps1 -Json` 因缺 `spec.md` 输出 `"GATE":"blocked"` 且 **exit=2**，加 `-AllowMissingSpec` 才 `"GATE":"pass"` exit=0；`update-agent-context.ps1 -AgentType agy` 退出码 0，写 AGENTS.md 9 个技术项 / 1 个功能。**宪章七条中 4 条标 `[用户已定]`（第一、五、六、七条）、3 条标 `[经理代拟]`（第二 依赖倒置、第三 覆盖率、第四 Mock 边界），逐条标了来源，三条代拟条款仍待用户确认**。注意：`spec.md` 仍缺，故本方案在当前状态下**过不了门禁**，属如实状态。
- ~~**Q-02**：规范技术栈写 Java/PostgreSQL 与本需求 Python/SQLite 冲突~~ → **已解除**：用户 2026-12-04 22:xx 更新规范到 v1.1，第 6 行基线已含 `SQLite（嵌入式/本地库）` 与 `Python 3.11+`；用户原话「已更新编码规范，本方案采用 SQLite 和 Python」。方案按 Python + SQLite 继续，无需重写。
- ~~**Q-03**：新代码放哪个目录？归属哪个 git 仓库~~ → **已由开发经理拍板（2026-12-05）**：代码放 `D:\AI文档\软件开发\stockgroup\`，测试放 `tests/`，两者归属**工作区根的新 git 仓库**（已在 `D:\AI文档\软件开发` 执行 `git init -b main`，首个提交 `54ec624`，40 个跟踪文件）。`output/` 继续是独立的文档交付仓库（远端 `wilzou1980/software-dev`），**不放代码**，并已写入根 `.gitignore` 排除，避免嵌套仓库。`vendor/`、`wheels/`、`data/`、`sessions/`、`.devssh/` 同样不进 git。目录骨架已按本文「源码结构」建好（各子目录含 `.gitkeep`），尚无实现代码。
- ~~**Q-21**：`bar` 表体积 193.2→372.2 MB、灌库 19.18→64.67 s 是否接受~~ → **已接受**（用户 2026-12-05 原话「体积与灌库耗时翻倍接受，历史数据全量迁移」）。最终形态（合规版 + `kind` 列）= **409.2 MB / 82.67 s**，验收线灌库 < 180 s、库 < 500 MB。
- ~~**Q-04**：历史数据是否全量迁移~~ → **已定：全量迁**。但实测有硬边界，见上文「历史数据全量迁移」章：行情是 640 根滚动窗口的逐股快照（`MIN(trade_date)`=2023-11-28 但只有 1 只，**有效截面起点 2024-04-17**）、`pct_local` 只有 8 个日期（20261123 起）、10 表全齐只有 5 天、账本可靠重放起点是 2026-11-23。
- ~~**Q-05 / Q-06 / Q-07 / Q-08 / Q-09 / Q-22 / Q-25**~~ → **用户 2026-12-05 全部拍板**，权威结论见 `docs/决策/拍板记录_20261205_需求待确认项.md`（提交 `7304bee`）。落到实现的要点：
  - **Q-05 维持现状**：M1 的 20 日主源 = Wind 主 + 东财 20 日兜底 + 停牌 `none`，不加 Wind 当日/5 日列。→ `screener/tier.py` 的 M1 三支判定按此实现，`caliber` 表基线写 `m1_20d_source = wind_primary_east_fallback`。**本条不覆盖快照五列换源**（那是 `spec.md` 冲突-1，按下面的「12-04 实测即事实」处理）。
  - **Q-06 以手册 8.4 为准**：左长离场只保留 12 个月亏损减半 / 15 个月清仓两档，**60 日时间止损整条删除**。→ `traders/leftlong.py` 不实现 60 日分支；`reason` 枚举里保留 `60日时间止损` 仅为读取历史记录用，新交易不再产生。**回放纪律**：变更日 2026-12-05 之前的历史按当时口径判、之后按新口径判，**跨变更日不做比较，不得据 60 日规则的历史差异判 FAIL**（`caliber` 表登记见下）。
  - **Q-07 程序直接出终稿**：`report/wechat.py` 生成**最终版** `微信待推送_复盘_<d>.txt`，不再经 IM助理 撰写、Chief 审核；人工传指纹核对取消，改由程序自校验两处副本 md5 一致。**需求 §6.2 约束继续有效**（三交易员每人四项、九类禁写清单含相对位置类指标、两处副本 md5 一致、不主动推送）——`report/wechat.py` 的字段白名单就是这几项的代码化，多写一个字都算违约。
  - **Q-08 上限 40 为硬阈值**：`pct_watchlist` 断言写「实际只数 ≤ 40」，只数从 meta 读并记入简报，**不硬编码 32**。→ `data/hub.py` 的断言与 `config.py` 阈值常量。
  - **Q-09 三套估值表全纳入契约校验**：`valuation_`(11 列) / `pct_local_`(9 列) / `pct_watchlist_`(15 列) 各写一条断言，整列为空按规范 5.12 强制进 gaps，禁 `fillna(0)`。
  - **Q-22 vendor 算工具链不算运行时依赖**：运行时零第三方的前提不变，`vendor/` 不进 git、由 `tools/vendor_bootstrap.py` 首次抓取。
  - **Q-25 按 A/B/C/C− 四段口径**：截面统计强制 `trade_date >= '2024-04-17'`，无分位日按 B 段口径跑并标「无源」。
