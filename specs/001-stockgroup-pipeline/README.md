# 001 股票投资组程序化 — 方案索引与全局待确认总表

本目录是「股票投资组程序化」的技术架构方案套件。本文件是**入口**兼**全局待确认事项的唯一总表**。

- 全局编号的**权威登记处**仍是 `research.md` §待确认清单（新增问题一律从 **Q-40** 起编号；Q-32、Q-33 已于 2026-12-06 由 W23 占用；Q-39 于 2026-12-14 由 W232 占用，并已由用户 2026-12-14 拍板「本轮不做」关闭）。
- 本文件是**收敛视图**：把散落在 `plan.md`、`data-model.md`、`quickstart.md`、`contracts/` 四份文件里的待确认项合成一张表，标清「卡住谁、是否阻塞开工、归谁定」。
- 两处冲突时以 `research.md` 的编号登记为准；本文件的「状态」列更新更快。

## 一、文件清单

| 文件 | 行数级别 | 作用 |
|---|---|---|
| `spec.md` | 约 470 行 | 需求转录（需求方提供，`docs/需求/` 放入后由本方案转录） |
| `plan.md` | 约 340 行 | 实施计划：技术上下文、项目结构、分期验收、历史迁移章 |
| `research.md` | 约 460 行 | 研究决策 R-01~R-16（每条 Decision / Rationale / Alternatives） |
| `data-model.md` | **1,682 行（2026-12-12 实测）** | 七张业务表 DDL、迁移脚本、容量与迁移边界 |
| `quickstart.md` | 约 545 行 | 从零到跑通的操作手册 + 故障表 |
| `contracts/cli-contracts.md` | **1845 行 / 13 条命令（2026-12-12 实测）** | 13 条命令的入参、期望输出、退出码；附录 D 为 `--json` 字段契约。**命令 9 `run` 含 7 阶段编排与 §9.1 进度文件契约**；命令 10 caliber-diff / 11 bench 已按库内实测重写示例；命令 7/8 另有 §7.1/§8.1 落地方案摘要 |
| `contracts/csv-contracts.md` | 约 200 行 | CSV 数据集契约、BOM、混源与口径陷阱 |
| `contracts/trader-contracts.md` | **1,016 行（2026-12-12 实测）** | 交易员基类接口、插件边界、三个策略参数 |
| `contracts/coding-standard-compliance.md` | 约 440 行 | v1.1 编码规范逐条映射、D-07/D-08/D-09 自检 |

## 二、状态口径

| 状态 | 含义 |
|---|---|
| **已定** | 已有结论（用户拍板或开发经理裁定），文档已改，带依据与日期 |
| **开放** | 尚无结论，本表「归属谁定」列指明该由谁决定 |
| **已关闭** | 问题因实现变更而自然消失（如编码方式改了，编号不再有意义） |

> **纪律**：本目录内**不许出现无编号的「待确认」**。任何待确认项必须带 Q 编号并在本表出现；编号作废也占位，不复用。

## 三、全局待确认总表

### 3.1 仍开放（共 16 条：Q-10~Q-16、Q-19、Q-20、Q-26、Q-28~Q-32、Q-34）

> **2026-12-14 变动（W232 新增 Q-39；同日 W234 关闭，最晚）**：新增 **Q-39**（右长 ②「趋势透支降档」缺「浮盈巨大」与「顶部结构」数值定义），编号由开发经理 2026-12-14 分配，开放条数 16 → 17。**同日用户 2026-12-14 22:54 拍板选 C「本轮不做」**，Q-39 即由用户拍板关闭，**开放条数回落 17 → 16**，该行已移入 §3.2 已关闭表；该道止盈不实现、阈值与形态定义整体作废、只留手工处理（依据 `contracts/trader-contracts.md` §2.8 / §五 Q-39）。
>
> **2026-12-07 变动（W53，最晚）**：**Q-35**（左长分批批次参数）与 **Q-38**（强制清仓触发条件 + 执行价）已由用户拍板，从本节移出、转入 §3.2。开放条数 **18 → 16**。依据 `docs/决策/拍板记录_20261207_Q35.md`、`docs/决策/拍板记录_20261207_Q38.md`。**清仓功能自此不再阻塞**——Q-27 定「记哪个值」、Q-36 定「记哪里」、Q-38 定「何时判 + 按什么价成交」，三块齐了。
>
> **2026-12-07 变动（晚）**：**Q-36**（`trade` 加 `close_reason` 受约束枚举列）与 **Q-37**（吊灯止盈进禁买期，落库记 `'止损'`）已由用户拍板，从本节移出、转入 §3.2。开放条数 **20 → 18**。依据 `docs/决策/拍板记录_20261207_Q36_Q37.md`。（该条当时所写的「Q-38 仍开放且仍阻塞」已随本次 W53 拍板作废。）
>
> **2026-12-07 变动（更早）**：Q-27、Q-33 已由用户拍板转「已定」（见 §3.2），从本节移出；同日 Q-33 拍板带出 **Q-35**（分批批次参数），Q-27 拍板带出 **Q-36**（清仓原因字段）。当晚补入 **Q-38**（强制清仓触发条件，原「未登记缺口」由开发经理编号）。**原「唯一阻塞开工的是 Q-27」的说法作废；当前无阻塞开工项。**

| 编号 | 一句话 | 卡住哪个模块 | 是否阻塞开工 | 归属谁定 |
|---|---|---|---|---|
| **Q-10** | `moneyflow` 的 `main_net_status` 允许取值全集？实测只出现 `real`/`missing`，`check_daily.py:113` 注释写三值含 `zero_unverified` | `data/contracts.py` 的枚举校验、`check` 门禁 | 否（实现按 `real`/`missing` 两值走，第三值出现即 FAIL） | 数据收集员（源侧）+ 开发经理裁定 |
| **Q-11** | `trade_data/universe.csv` 是否扩到 6 列（加 `delist_phase`）？ | `data/hub.py` 列契约、`data/contracts.py:111`/`:127` 两套常量 | 否（已双轨：`UNIVERSE_COLUMNS` 5 列、`UNIVERSE_DAILY_COLUMNS` 6 列） | 数据整理员（源侧）+ 开发经理裁定 |
| **Q-12** | `valuation_*.csv` 的 `pe_pct` 整列空是永久不取还是后续补？ | 估值类判据、`gaps` 登记口径（规范 5.12） | 否（已按「整列空必进 gaps」实现，禁 `fillna(0)`） | 数据收集员（源侧，Wind 单批 ≤6 只不可行） |
| **Q-13** | 事件/政策数据集最新日停在 20261201，是否确认为**可选**、不参与当日完整性门禁？ | `check` 门禁的可选集判断 | 否（`check_daily.py:150-155` 已按可选处理） | 数据整理员（源侧） |
| **Q-14** | `trader` 子命令默认**不写库**（只读复盘）是否可接受？还是复盘即入库？ | `account/ledger.py` 写库时机、`trader` 契约 | 否（现实现只读，产物走 JSON） | 开发经理 |
| **Q-15** | `run` 的 25 分钟上限是否要更严（现 collector 实测 514 s 已占 8.6 分钟）？ | `pipeline` 超时阈值、`config.py` | 否（当前按 25 分钟实现） | 用户 + 开发经理 |
| **Q-16** | 左长 ④ 缩量门的「当前侧」取法：月日均 / 近 20 日均 / 当日单日 | `traders/leftlong.py` 门 ④（`s4a`/`s4b`） | **定案受阻，开工不受阻**（代码现用近 20 日均，`leftlong.py:165-166`） | **用户**（长期记忆记「用户尚未拍板」） |
| **Q-19** | 交易日字段（`trade_date` 等）是否按规范 1.6 加 `_at` 后缀？ | `data-model.md` 全部日期列、迁移脚本 | 否（已豁免并写明理由：日期不是时刻，避免误判 UTC 时区） | 规范负责人 / 开发经理 |
| **Q-20** | `account.id` 用可读标识（`rightlong`/`leftlong`/`right`）还是 UUID？ | `account` 表主键、产物文件名对应关系 | 否（已用可读标识，产物 `trader_rightlong_<d>.json` 能对上） | 开发经理 |
| **Q-26** | `ingest`（行情）与 `ingest-hub`（data_hub 十类）是否合并成一条？ | 命令契约（命令 3、命令 4）、`pipeline` 编排 | 否（已分两条，理由是两层数据结构与门禁不同，合并会重演 12-03 两层混写） | 开发经理 |
| **Q-28** | `trade_data` 文件总数：需求写「约 4,600」，另一处写 4,624，实测 4,617 | SC-010 自证基线、`bench` 输出 | 否（已统一按 4,617 = daily 4,606 + etf 5 + index 6） | 需求编写者订正 |
| **Q-29** | 邮件发信凭据放哪、日志如何避免回显？ | `report` 发信模块、`NFR-008`/`FR-149` | 否（方案已定：环境变量或密钥卡，源码零凭据，日志只记时间与 md5） | 用户（确认方案即可） |
| **Q-30** | 「一份逻辑只有一个实现」如何判定？ | UD-001 验收、`grep` 计数 + 插件禁覆盖名单 | 否（方案已定判定方式） | 开发经理 |
| **Q-31** | 「程序应能自动给出这种反证」中的反证指什么形态？ | UD-004、FR-158 的可验收形态 | 否（方案已定：并列打印两侧原始值） | 需求方 |
| **Q-32** | 右交移动止盈的「持仓期间最高价」取**盘中最高价**还是**收盘价**？ | `traders/right.py` 的 `should_exit()` | 否（右交 10-19~12-04 从未建仓、0 笔成交，两种取法无差异可验） | **用户**（策略口径） |
| **Q-34** | 文本模式要不要也加退出码 `4`（未预期异常）？ | `stockgroup/cli/__init__.py` 的 `main()`、现有 4 条退出码断言 | 否（附录 D 已把 `4` 限定为仅 `--json`，文本模式行为未改） | 开发经理 |

### 3.2 本轮已定（原标「待确认」，现关闭）

| 编号 | 结论 | 依据 | 落点 |
|---|---|---|---|
| **Q-23** | Python 单文件上限 **600 行** | **2026-12-12 修订：降为建议值（软指标），超限登记留档即可、不阻断交付；硬约束改锚单函数 ≤60 行。原 12-05 裁定「沿用本方案推荐值 600 行」作废** | `contracts/coding-standard-compliance.md` §3.5（含「超限登记」表）、§五第 3 行、§七 |
| **Q-24** | mypy 用**默认基线**，不启 `--strict` | 同上裁定（`--strict` 对 `sqlite3.Row` 的 `Any` 会大量误报） | 同上 |
| **Q-17** | 右交常量**改用语义名**（原 `POOL_MAX`/`BOT_DEV`/`MIN_GAP`/`MIN_REB` 缩写违反规范 1.1） | 派工第 2 项对照实现发现：`config.py:162-171` 已改为 `RIGHT_POOL_MAX`/`RIGHT_BOT_DEV`/`RIGHT_MIN_GAP`/`RIGHT_MIN_REB`/`RIGHT_BREAK_DAYS`，各带中文注释 | 已实现，无文档需改 |
| **Q-27** | ST/退市强制清仓、逻辑失效清仓，`op_type` 一律记 **`'止损'`** | 用户 2026-12-07 拍板（`docs/决策/拍板记录_20261207_Q27_Q33.md` §一、§三）。**三值不变、不加第四值**；四类离场（含 Q-37 吊灯离场）都进 5 个交易日禁买期；**`op_type` 反推不出清仓原因**——**Q-36 拍板后原因改由 `trade.close_reason` 5 项枚举承载，信息损失已消除**；自由文本 `reason` 仍可写人读理由但不得用于判定。**触发条件（何时判 ST/退市/逻辑失效）本轮未定**，`should_exit()` 钩子虽有（`base.py:165` 定义、`base.py:352` 调用）但三个插件全是 `return None`（`leftlong.py:362`、`rightlong.py:295`、`right.py:519`），实现前需另行定案（Q-38） | `data-model.md:173`/`:175`/`:200-214`；`contracts/trader-contracts.md` §2.4（`:188-196`）、§五 Q-27 说明；`spec.md:166`（FR-040 补注）、`:189`（FR-057 补注）、Q-27 行、冲突-3 |
| **Q-33** | 左长「计划内分批建仓」**在程序里启用** | 用户 2026-12-07 拍板（同上文件 §二、§三）。五条件以 `contracts/trader-contracts.md` §2.7② 为唯一依据，一个不加一个不减，末段两条禁止项照执行；**只有左长开放**，右长/右交维持硬禁止；批次参数待 Q-35。**历史无需重算**（左长实盘加仓笔数 = 0） | `contracts/trader-contracts.md` §2.7 结论句 / §2.7④ / §五 Q-33；`spec.md` Q-33 行 |
| **Q-36** | 强制清仓加**受约束的枚举原因字段** `trade.close_reason` | 用户 2026-12-07 拍板（`docs/决策/拍板记录_20261207_Q36_Q37.md` §三）。`close_reason TEXT`，卖出填、买入 NULL；CHECK 5 项 `('主动止损','吊灯离场','ST强制','退市强制','逻辑失效')`；**迁移编号 `006`**，一条 `ALTER TABLE ADD COLUMN` 即可（SQLite 3.53.1 实测带 CHECK 真实生效，不重建表）。`op_type` 三值不变、**丙禁买期代码一行不改**（仍只认 `op_type='止损'`）。**⚠️ 第 5 项「吊灯离场」待用户确认**——原型只 4 项，若只要 4 项并回 `主动止损`。**`006` 与写库代码均未实现** | `data-model.md` §2.3 DDL、§2.8 迁移表；`contracts/trader-contracts.md` §2.4 / §2.8⑤ / §2.8⑥ / §五 Q-36；`spec.md` FR-040 / FR-057 / Q-36 行 |
| **Q-37** | **吊灯线止盈进 5 个交易日禁买期**，落库 `op_type` 记 `'止损'` | 用户 2026-12-07 拍板（同上文件 §二）。手册自身矛盾（7.4 标题与 7.3.8:201 括号举例说止盈 vs 第八章「被动止损必须全清」），**用户按第八章定性，第八章分类优先于 7.3.8:201**。手写复盘仍可说「吊灯止盈」，但**落库必须是 `'止损'`；日后不得按 7.3.8 改成 `'止盈'`**。`OP_TYPE_TAKE_PROFIT` 仍只用于真正的止盈（右长估值兑现/趋势透支降档、右交移动止盈），那些不进禁买期。**无需改代码**（`base.py:344` 已固定写 `OP_TYPE_STOP_LOSS`） | `contracts/trader-contracts.md` §2.4 / §2.8⑥ / §五 Q-37；`spec.md` FR-057 / Q-37 行；`data-model.md` §2.3 |
| **Q-35** | 左长分批建仓的**批次参数**：首批 **该标的预算的 40%**；其后每批 **≤ 前一批实际成交金额的 80%**；**批数不设硬上限**（由合计 ≤ 预算自然收敛，手册 v1.2「3~4 批」是参考值）；批间距 ≥5 交易日、合计 ≤总资产 1/3 均不变；条件④「每批 ≤ 预算 1/3」**只约束第 2 批及以后**，首批按 40% 不受其限制 | 用户 2026-12-07 拍板（`docs/决策/拍板记录_20261207_Q35.md`）。**基数替换必须写明**：手册 `左侧交易原则与纪律（重建）.md:89` 的 40% 以 **60,000 元**为基数（旧「单票 ≤ 总仓位 30%」），已被 2026-10-24「每次开仓 = 总资产 1/3」覆盖，**手册 `:91` 的 24,000/18,000/12,000/6,000 是历史值不落地**；20 万实算 = 预算 66,666.66 / 首批 26,666.66 / 其后 21,333.33(32.00%) / 17,066.66(25.60%) / 13,653.33(20.48%)。**40% 只约束「分批建仓（备选路径）」**：手册标准路径（站上 MA60+金叉+量能+连续 3 日，一次性买入）日后实现时走 100% 预算一次到位；**右长/右交首仓完全不受影响**（右交 `A股筑底突破颈线选股策略_定稿v1.0_20261107.md:110`「建仓为一次性全仓」）。**程序只走备选路径**（`grep -n "备选\|标准路径\|path" stockgroup/traders/leftlong.py` 零命中）。⚠️ 两处仍待用户最终确认：§3.2 与 §3.3 的 40% 是否取交集、§3.5.4 标准路径是否也压 40%——开发经理按「条件④只约束第 2 批起」+「只压备选路径」定 | `contracts/trader-contracts.md` §2.7② 条件④、§2.7②-补、§2.7④、§五 Q-35；`spec.md` Q-35 行。**未实现**：`config.py:129` 只有 `ADD_POSITION_BATCH_DIVISOR`，无 `ADD_POSITION_FIRST_RATIO`/`ADD_POSITION_DECAY_RATIO` |
| **Q-38** | **强制清仓的触发条件 + 执行价**：**每交易日扫全部持仓**，数据源 `universe_<d>.csv` 的 `st`/`delist_phase`，`st==1` 或 `delist_phase==1` 即触发（`delist_phase` 判真空值须 `str(...).strip() not in ("", "0")`，**不能直接判真值**——字符串 `'0'` 在 Python 里是真值）；**确认 0 日**当日清仓；**执行价 = 触发当日收盘价**；**逻辑失效本轮不做**（`close_reason` 的 `'逻辑失效'` 只留人工补录，程序不产） | 用户 2026-12-07 拍板（`docs/决策/拍板记录_20261207_Q38.md`）。**执行价是全手册唯一的「当日成交」口径**（乙/甲/吊灯全是次日开盘或盘中触及），三条配套约束缺一不可：①显式标为例外防日后被当 bug 改掉；②**仅模拟盘成立**（20:30 才拿到当日池，实测 `universe_20261207.meta.json` `generated_at = 2026-12-07T18:43:12+08:00`，实盘不可能按 15:00 收盘价成交，接实盘须重新拍板）；③**触发日停牌不得用前一日收盘凑**，降级「复牌后首个交易日收盘价」并在 `reason` 写明。**只在「买入时正常、持有期间戴帽」生效**（选股阶段已剔 ST：`leftlong.py:321`、`right.py:404`、`rightlong.py:233`）。**挂基类 `apply_stops()` 排乙之前**（三账户共通风控），取数走 `data.pool(as_of)`（`ports.py:71`），不许自己读 CSV | `contracts/trader-contracts.md` §2.5 第 0 步 + §2.5.0 三条约束 + §2.8④ + §五 Q-38；`data-model.md` §2.3；`spec.md` Q-38 行。落库 `op_type='止损'`(Q-27) + `close_reason='ST强制'/'退市强制'`(Q-36) + 禁买期 5 日。**未实现**：三处 `should_exit()` 全 `return None`（`leftlong.py:362`、`rightlong.py:295`、`right.py:519`），`apply_stops()` 无第 0 步分支 |
| **Q-39** | 右长 ②「趋势透支降档」**本轮不做** | 用户 2026-12-14 22:54 拍板（选 C）：「浮盈巨大」阈值与「顶部结构」四形态判定式**整体作废**，不再等手册补定义；该道只留**手工处理**，程序不产出对应 `ExitDecision`，`rightlong.py:295 should_exit()` 第 ② 道维持不实现（已定不做） | `contracts/trader-contracts.md` §2.8 ② 行 / §五 Q-39；`spec.md` Q-39 行 |

> **Q-17 的连带发现（如实登记，未改代码）**：原 `scan_core.py:7` 的 `POOL_MAX = 0.15` 在 `:193` 用于 `if closes[t] > lo52 * (1 + POOL_MAX)`，语义是「距 52 周低点涨幅上限 15%」的**过滤阈值**；而 `config.py:162` 把它实现成 `RIGHT_POOL_MAX: int = 260` 并注释「候选池上限」，且 `traders/right.py` 内**没有任何地方使用 0.15 / 52 周低点**。这是**语义错置**，不是命名问题。按派工「不许改代码迁就文档」，此处只登记，交开发经理定。

### 3.3 已拍板（供查，不再列开放项）

Q-01 `.specify` 已补齐、Q-02 技术栈、Q-03 代码目录与 git 归属、Q-04 全量迁移、Q-05 Wind 主源维持现状、Q-06 以手册 8.4 为准、Q-07 程序直接出微信终稿、Q-08 `pct_watchlist` 上限 40、Q-09 估值三套表全纳入、Q-18（同 Q-08）、Q-21 体积与耗时翻倍已接受、Q-22 vendor 算工具链、Q-25 全量迁按 A/B/C/C− 四段。

依据 `docs/决策/拍板记录_20261205_需求待确认项.md`（提交 `7304bee`）与用户 2026-12-05 原话。

## 四、文档与磁盘一致性核对（2026-12-06 实测）

| 核对项 | 文档写的 | 磁盘实测的 | 结论 |
|---|---|---|---|
| 用户表数 | `tables=8` | `init --db <tmp>` → `schema_version=6 tables=8`（2026-12-10 实测：首次 `init db=… schema_version=6 tables=8`，重复执行 `schema_version=6 (existing, verified)`）；另 `data/w34_full.db` 实查 `PRAGMA table_info` 亦 8 张用户表 | **一致**（`schema_version` 已由 005 的 **5** 再升到 **6**（`006_给成交加清仓原因.sql`），见下「12-07 订正」与「12-10 订正」——表数仍 8，005/006 都只加列不建表） |
| 七张业务表字段 | `data-model.md` 各表列 | `PRAGMA table_info` 逐表比对：`bar` 11 / `account` 6 / `trade` **17** / `ratchet` 8 / `stopcount` 8 / `holding` **12** / `caliber` 8（2026-12-10 实测） | **当时一致**；`holding` 已于 2026-12-07 由 005 加列变 **12** 列、`trade` 已由 006 加列变 **17** 列（末列 `close_reason`），见下「12-07 订正」「12-10 订正」 |
| 迁移脚本条目 | `data-model.md:303` 说 004 末尾 10 行（6 拍板 + 4 历史漂移） | `grep -c "^INSERT OR IGNORE INTO caliber" 004_建口径表.sql` = **10**（行号 34/42/50/58/66/74/86/94/102/110）；文件内**无** `schema_version` 字样 | **一致**。**原此处写「共 11 条 `INSERT OR IGNORE`，caliber 10 条 + schema_version 1 条」是错误表述**：`grep -c "INSERT OR IGNORE"` 得 11 是因为 `:5` 有一行注释也命中；`schema_version` 登记行由 `stockgroup/data/db.py:200` 的 `apply_migrations` 每跑一个迁移文件时另写 `INSERT INTO schema_version (version, file_name, applied_at)`，不在 004 文件里，两者不能相加。 |
| `check` 的行数 | `rows=4606` | `check_daily.py:398` 取 `len(universe)`，全池 4,606 | **一致** |
| `check` 的 gaps | 原写 `gaps=4` | 12-04 实跑 `gaps=6 FAIL=0`；同日跑 12-03 得 `gaps=4 FAIL=20` | **原文档错，已改**（`cli-contracts.md` 命令 5、`quickstart.md:155`）。**另发现**：任何历史日期复跑 `check_daily.py` 必然 FAIL——`_latest` 已翻到最新日，`latest 与当日份不是同一份字节`(6)、`meta 不同源`(6)、`latest md5 不一致`(4) 共 **16 条**镜像比对必然落空。12-03 复跑 FAIL=20，另 **4 条是真缺档**（`indicators_20261203.csv`/`f10_20261203.csv`/`valuation_20261203.csv`/`pct_local_20261203.csv` 磁盘上不存在），与 `ingest-hub` 的缺口统计互相印证。**故：`check` 只能验当日；历史回放走 `ingest-hub` 的 gap 记录，不用当日门禁命令。** |
| Python 单文件行数 | 上限 600 行 | `stockgroup/cli.py` **701 行**（超出 101 行） | **不一致，见下** |
| 右交 `POOL_MAX` | 契约写 `0.15` 波幅/偏离语义 | 实现 `RIGHT_POOL_MAX: int = 260`，且 `right.py` 未使用 0.15 | **不一致，见 3.2 注** |

> **`cli.py` 701 行超限的处理**：按派工「不许改代码迁就文档」，本方案只如实登记，**未改代码**。两条出路交开发经理定：①按 600 行上限拆模块（建议拆出 `cli/` 包：`init`/`ingest`/`report` 三组命令各一文件）；②把上限调整为 700 或按文件角色分级。

### 12-07 订正（W44：`holding` 加颈线价）

2026-12-07 新增迁移 `005_给持仓加颈线价.sql`，只给 `holding` 加一列 `neckline_cents INTEGER NOT NULL DEFAULT 0`，**不建新表、不改任何已有列**。对上表两行的影响：

| 核对项 | 改前 | 改后（本机实跑） |
|---|---|---|
| `schema_version` | 4 | **5**（`python -m stockgroup init --db data/tmp/w44/w44.db` → `init db=data\tmp\w44\w44.db schema_version=5 tables=8`）。**注：2026-12-10 再升到 6，见下「12-10 订正」，本行保留 12-07 当时值** |
| `holding` 列数 | 11 | **12**（`pragma_table_info('holding')` 末行 `(11, 'neckline_cents', 'INTEGER', 1, '0')`） |
| 用户表数 | 8 | **8**（不变，005 不建表） |

**物理列序在末列不是 Bug**：SQLite 的 `ALTER TABLE ... ADD COLUMN` 只能追加到末尾，所以 `neckline_cents` 的 `cid=11` 排在 `updated_at` 之后；`data-model.md` §2.6 的 DDL 里把它排在 `stop_price_cents` 之后只是**逻辑顺序，便于阅读**。全仓无 `SELECT * FROM holding`（`grep "FROM holding"` 无结果），`cli/schema.py:_verify_schema()` 只做「期望列是否缺失」的成员判断、不比顺序、也不因多列报错——**因此物理末列不影响任何代码**。

**为什么它必须落库、不算派生量**：派生量指能由已有列算出的量（`cost_px_cents = cost_total_cents / qty`、`hard_stop_line_cents()`），重算一遍即可，不落库才不会出现两份真相；而颈线价由**选股阶段**算出（`traders/right.py:514` 把 `structure_cents=neckline_cents` 塞进 `Candidate`），买入落库后**无法从 `holding` 任何一列反推**，不存就永久丢失。这直接决定甲判定的第二条线能不能独立计数——此前 `traders/rules.py:neckline_cents()` 恒返回 `0`，`base.py` 的 `if limit <= 0: continue` 据此跳过该线。

> **本轮只补到「取价链路」，没补到「写入链路」**：`Holding.neckline_cents` 与 `holding.neckline_cents` 已就位，`rules.neckline_cents()` 现在读的是真字段；但**全仓没有任何持仓读写代码**——`grep "FROM holding"` 0 条、`INSERT INTO holding` 0 条（`bar`/`account`/`trade`/`ratchet` 都有 SQL，唯 `holding`/`stopcount`/`caliber` 无），也就是说**目前还没有一段代码把 `Candidate.structure_cents` 写进 `holding.neckline_cents`**。要让颈线真正参与甲判定，还必须在实现持仓落库时把这一列一起写进去；本方案不把没写的事说成已写。

**005 不是幂等脚本**：001~004 都用 `CREATE TABLE IF NOT EXISTS` / `INSERT OR IGNORE`，重跑无害；`ALTER TABLE ADD COLUMN` 在 SQLite 没有 `IF NOT EXISTS` 语法，重跑必报 `duplicate column name`。它靠**现有执行器**保证只跑一次——`stockgroup/data/db.py:227` 起按文件名排序遍历、`:233-237` 先查 `schema_version` 有无该 `version`，有则 `continue` 跳过整个文件。执行逻辑一行未改。

### 12-10 订正（W110：`schema_version` 5 → 6，`trade` 16 → 17 列）

2026-12-10 实测：迁移目录现有 **6** 份脚本，末份为 `006_给成交加清仓原因.sql`（给 `trade` 加 `close_reason TEXT`，CHECK 5 项）。本机复跑：

```
<py312> -m stockgroup init --db tmp/w110/readme2.db
→ 首次：init db=tmp\w110\readme2.db schema_version=6 tables=8          (exit=0)
→ 重复：init db=tmp\w110\readme2.db schema_version=6 (existing, verified)  (exit=0)
```

对本文上表的影响：

| 核对项 | 12-07 时的值 | 现值（2026-12-10 实测） |
|---|---|---|
| `schema_version` | 5 | **6**（`schema_version` 表实有 6 行：1/2/3/4/5/6） |
| 用户表数 | 8 | **8**（不变，006 只加列不建表） |
| `trade` 列数 | 16 | **17**（末列 `close_reason`，与 005 的 `holding.neckline_cents` 同理只能追加到末尾） |

**`006` 与 `005` 一样不是幂等脚本**：`ALTER TABLE ADD COLUMN` 无 `IF NOT EXISTS`，重跑必报 `duplicate column name`；靠 `stockgroup/data/db.py` 按 `schema_version` 跳过已执行的 version 来保证只跑一次。

### 12-08 订正（W64：`run` 纳入 collect + 新增进度接口）

2026-12-08 用户拍板 UI 首页「启动复盘」按钮「从数据采集开始一次跑完」，宪章升 v1.2（`.specify/memory/constitution.md:70`）。动的是 `contracts/cli-contracts.md` 的**命令 9 `run`**，其余 11 条命令一行未动：

| 项 | 改前 | 改后 |
|---|---|---|
| `run` 阶段编排 | `lock → check → ingest → builder校验 → screen → trader×3 → gates → report → mail → skip flag`（**无 collect**，实际是 9 个动作挤在一行） | **7 个具名阶段**：`采集行情 → 数据门禁 → 选股 → 交易员决策 → 全轮校验 → 报告 → 邮件`，`ingest` 段删除（理由见正文「`ingest` 阶段已从 `run` 中删除」四条） |
| 进度接口 | 无（stdout 打 `[run] check OK …`，UI 拿不到结构化进度） | `data/outputs/<YYYYMMDD>/run_progress.json`，字段/枚举/原子写/UI 读取规则全在 §9.1；UI **只读此文件**，不得读 SQLite 判进度 |
| `--json` 命令 9 字段 | 4 个字段，`stages[].status` 取 `OK/FAIL/SKIP` | 增 `stages[].name`（逐字取 7 个阶段名）、`progress_json`；`status` 枚举与进度文件统一（新增 `PENDING`/`RUNNING` 只在进度文件出现） |
| `screen` / `report` | 只有行为与期望输出，无落地方案 | 新增 §7.1 / §8.1：实现入口、引用的既有分档口径、输出文件、预计拆几个文件 |

> **本表只记「改了哪些契约」，不代表已实现**：`stockgroup/pipeline/`、`stockgroup/report/`、`stockgroup/screener/` 三目录实测各只有 1 个 `.gitkeep`、0 行 `.py`；`cmd_run`/`cmd_screen`/`cmd_report` 三处仍是 `raise NotImplementedError`（`commands.py:390`/`:362`/`:376`）。`stockgroup/` 全仓 `grep -rn "raise NotImplementedError" --include=*.py` 命中 **10** 处（含 `traders/base.py:165` 的抽象方法本身）。

**W64 发现的两处契约矛盾（都已写进正文，不含糊）**：

1. **`collect` 已直连灌库，`run` 里再留 `ingest` 就是重复灌库**。处置：删 `ingest` 阶段，`ingest` 命令本身保留作出独立运维入口。
2. **派工单未提、我实测发现**：`collect` 落盘到本仓库 `data/collect/`（`config.py:64`），而 `check` 校验的是外部 `trade_data/` + `data_hub/`（`config.py:54`/`:57`）——两者不是同一份数据。故「启动复盘」按钮覆盖的是**行情层采集 + 全部计算与产出**，**不含派生层（`data_hub`）构建**；派生层未就绪时 `run` 在阶段 2 以 `3` 退出，UI 须显示「派生层未就绪」而非「程序故障」。

**仍待经理确认三条**（未编号，编号由经理分配，我不自行开号）：①「从数据采集开始」是否应含派生层构建；②`run` 是否把 `check` 指向本仓库 `data/collect/`；③按钮触发的 `run`（无 `--send-mail`）跑完后是否写 skip flag（现语义会写，再点即被跳过）。


## 五、方案自检命令

```bash
# 文档与磁盘的表数一致性
<py312> -m stockgroup init --db data/stockgroup.db

# 编码规范三项门禁
<py312> tools/check_docstrings.py stockgroup tools
<py312> tools/check_py_lint.py stockgroup tools
<py312> tools/check_sql.py .
./vendor/bin/ruff.exe check stockgroup tools
PYTHONPATH=./vendor <py312> -m mypy stockgroup
```
