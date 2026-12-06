# 001 股票投资组程序化 — 方案索引与全局待确认总表

本目录是「股票投资组程序化」的技术架构方案套件。本文件是**入口**兼**全局待确认事项的唯一总表**。

- 全局编号的**权威登记处**仍是 `research.md` §待确认清单（新增问题一律从 **Q-34** 起编号；Q-32、Q-33 已于 2026-12-06 由 W23 占用）。
- 本文件是**收敛视图**：把散落在 `plan.md`、`data-model.md`、`quickstart.md`、`contracts/` 四份文件里的待确认项合成一张表，标清「卡住谁、是否阻塞开工、归谁定」。
- 两处冲突时以 `research.md` 的编号登记为准；本文件的「状态」列更新更快。

## 一、文件清单

| 文件 | 行数级别 | 作用 |
|---|---|---|
| `spec.md` | 约 470 行 | 需求转录（需求方提供，`docs/需求/` 放入后由本方案转录） |
| `plan.md` | 约 340 行 | 实施计划：技术上下文、项目结构、分期验收、历史迁移章 |
| `research.md` | 约 460 行 | 研究决策 R-01~R-16（每条 Decision / Rationale / Alternatives） |
| `data-model.md` | 约 600 行 | 七张业务表 DDL、迁移脚本、容量与迁移边界 |
| `quickstart.md` | 约 545 行 | 从零到跑通的操作手册 + 故障表 |
| `contracts/cli-contracts.md` | 798 行 | 12 条命令的入参、期望输出、退出码；附录 D 为 `--json` 字段契约 |
| `contracts/csv-contracts.md` | 约 200 行 | CSV 数据集契约、BOM、混源与口径陷阱 |
| `contracts/trader-contracts.md` | 578 行 | 交易员基类接口、插件边界、三个策略参数 |
| `contracts/coding-standard-compliance.md` | 约 440 行 | v1.1 编码规范逐条映射、D-07/D-08/D-09 自检 |

## 二、状态口径

| 状态 | 含义 |
|---|---|
| **已定** | 已有结论（用户拍板或开发经理裁定），文档已改，带依据与日期 |
| **开放** | 尚无结论，本表「归属谁定」列指明该由谁决定 |
| **已关闭** | 问题因实现变更而自然消失（如编码方式改了，编号不再有意义） |

> **纪律**：本目录内**不许出现无编号的「待确认」**。任何待确认项必须带 Q 编号并在本表出现；编号作废也占位，不复用。

## 三、全局待确认总表

### 3.1 仍开放（共 18 条：Q-10~Q-16、Q-19、Q-20、Q-26~Q-34）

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
| **Q-27** | ST/退市强制清仓、逻辑失效清仓应记为哪个 `op_type`？ | `traders/base.py` 丙禁买期判定、`trade` 表 CHECK | **是**（卡 FR-040、FR-057：记错会让该代码 5 个交易日内可否买回出错） | 需求方 / 用户 |
| **Q-28** | `trade_data` 文件总数：需求写「约 4,600」，另一处写 4,624，实测 4,617 | SC-010 自证基线、`bench` 输出 | 否（已统一按 4,617 = daily 4,606 + etf 5 + index 6） | 需求编写者订正 |
| **Q-29** | 邮件发信凭据放哪、日志如何避免回显？ | `report` 发信模块、`NFR-008`/`FR-149` | 否（方案已定：环境变量或密钥卡，源码零凭据，日志只记时间与 md5） | 用户（确认方案即可） |
| **Q-30** | 「一份逻辑只有一个实现」如何判定？ | UD-001 验收、`grep` 计数 + 插件禁覆盖名单 | 否（方案已定判定方式） | 开发经理 |
| **Q-31** | 「程序应能自动给出这种反证」中的反证指什么形态？ | UD-004、FR-158 的可验收形态 | 否（方案已定：并列打印两侧原始值） | 需求方 |
| **Q-32** | 右交移动止盈的「持仓期间最高价」取**盘中最高价**还是**收盘价**？ | `traders/right.py` 的 `should_exit()` | 否（右交 10-19~12-04 从未建仓、0 笔成交，两种取法无差异可验） | **用户**（策略口径） |
| **Q-33** | 左长「计划内分批建仓」现行有效还是已废止？手册两处结论相反 | `traders/leftlong.py` 建仓分支、`base.py:434-436` 是否对左长开口子 | 否（左长实盘加仓笔数 = 0，两种口径历史结果相同） | **用户** |
| **Q-34** | 文本模式要不要也加退出码 `4`（未预期异常）？ | `stockgroup/cli/__init__.py` 的 `main()`、现有 4 条退出码断言 | 否（附录 D 已把 `4` 限定为仅 `--json`，文本模式行为未改） | 开发经理 |

### 3.2 本轮已定（原标「待确认」，现关闭）

| 编号 | 结论 | 依据 | 落点 |
|---|---|---|---|
| **Q-23** | Python 单文件上限 **600 行** | 开发经理 2026-12-05 裁定沿用本方案推荐值，原话「Q-23 单文件 600 行、Q-24 mypy 默认基线：我裁了沿用你文档里的推荐，不必改」 | `contracts/coding-standard-compliance.md` §3.5、§五第 3 行、§七 |
| **Q-24** | mypy 用**默认基线**，不启 `--strict` | 同上裁定（`--strict` 对 `sqlite3.Row` 的 `Any` 会大量误报） | 同上 |
| **Q-17** | 右交常量**改用语义名**（原 `POOL_MAX`/`BOT_DEV`/`MIN_GAP`/`MIN_REB` 缩写违反规范 1.1） | 派工第 2 项对照实现发现：`config.py:162-171` 已改为 `RIGHT_POOL_MAX`/`RIGHT_BOT_DEV`/`RIGHT_MIN_GAP`/`RIGHT_MIN_REB`/`RIGHT_BREAK_DAYS`，各带中文注释 | 已实现，无文档需改 |

> **Q-17 的连带发现（如实登记，未改代码）**：原 `scan_core.py:7` 的 `POOL_MAX = 0.15` 在 `:193` 用于 `if closes[t] > lo52 * (1 + POOL_MAX)`，语义是「距 52 周低点涨幅上限 15%」的**过滤阈值**；而 `config.py:162` 把它实现成 `RIGHT_POOL_MAX: int = 260` 并注释「候选池上限」，且 `traders/right.py` 内**没有任何地方使用 0.15 / 52 周低点**。这是**语义错置**，不是命名问题。按派工「不许改代码迁就文档」，此处只登记，交开发经理定。

### 3.3 已拍板（供查，不再列开放项）

Q-01 `.specify` 已补齐、Q-02 技术栈、Q-03 代码目录与 git 归属、Q-04 全量迁移、Q-05 Wind 主源维持现状、Q-06 以手册 8.4 为准、Q-07 程序直接出微信终稿、Q-08 `pct_watchlist` 上限 40、Q-09 估值三套表全纳入、Q-18（同 Q-08）、Q-21 体积与耗时翻倍已接受、Q-22 vendor 算工具链、Q-25 全量迁按 A/B/C/C− 四段。

依据 `docs/决策/拍板记录_20261205_需求待确认项.md`（提交 `7304bee`）与用户 2026-12-05 原话。

## 四、文档与磁盘一致性核对（2026-12-06 实测）

| 核对项 | 文档写的 | 磁盘实测的 | 结论 |
|---|---|---|---|
| 用户表数 | `tables=8` | `init --db <tmp>` → `schema_version=4 tables=8`；另 `data/w34_full.db` 实查 `PRAGMA table_info` 亦 8 张用户表 | **一致** |
| 七张业务表字段 | `data-model.md` 各表列 | `PRAGMA table_info` 逐表比对：`bar` 11 / `account` 6 / `trade` 16 / `ratchet` 8 / `stopcount` 8 / `holding` 11 / `caliber` 8 | **完全一致，无缺列、无多列** |
| 迁移脚本条目 | `data-model.md:303` 说 004 末尾 10 行（6 拍板 + 4 历史漂移） | `grep -c "^INSERT OR IGNORE INTO caliber" 004_建口径表.sql` = **10**（行号 34/42/50/58/66/74/86/94/102/110）；文件内**无** `schema_version` 字样 | **一致**。**原此处写「共 11 条 `INSERT OR IGNORE`，caliber 10 条 + schema_version 1 条」是错误表述**：`grep -c "INSERT OR IGNORE"` 得 11 是因为 `:5` 有一行注释也命中；`schema_version` 登记行由 `stockgroup/data/db.py:200` 的 `apply_migrations` 每跑一个迁移文件时另写 `INSERT INTO schema_version (version, file_name, applied_at)`，不在 004 文件里，两者不能相加。 |
| `check` 的行数 | `rows=4606` | `check_daily.py:398` 取 `len(universe)`，全池 4,606 | **一致** |
| `check` 的 gaps | 原写 `gaps=4` | 12-04 实跑 `gaps=6 FAIL=0`；同日跑 12-03 得 `gaps=4 FAIL=20` | **原文档错，已改**（`cli-contracts.md` 命令 5、`quickstart.md:155`）。**另发现**：任何历史日期复跑 `check_daily.py` 必然 FAIL——`_latest` 已翻到最新日，`latest 与当日份不是同一份字节`(6)、`meta 不同源`(6)、`latest md5 不一致`(4) 共 **16 条**镜像比对必然落空。12-03 复跑 FAIL=20，另 **4 条是真缺档**（`indicators_20261203.csv`/`f10_20261203.csv`/`valuation_20261203.csv`/`pct_local_20261203.csv` 磁盘上不存在），与 `ingest-hub` 的缺口统计互相印证。**故：`check` 只能验当日；历史回放走 `ingest-hub` 的 gap 记录，不用当日门禁命令。** |
| Python 单文件行数 | 上限 600 行 | `stockgroup/cli.py` **701 行**（超出 101 行） | **不一致，见下** |
| 右交 `POOL_MAX` | 契约写 `0.15` 波幅/偏离语义 | 实现 `RIGHT_POOL_MAX: int = 260`，且 `right.py` 未使用 0.15 | **不一致，见 3.2 注** |

> **`cli.py` 701 行超限的处理**：按派工「不许改代码迁就文档」，本方案只如实登记，**未改代码**。两条出路交开发经理定：①按 600 行上限拆模块（建议拆出 `cli/` 包：`init`/`ingest`/`report` 三组命令各一文件）；②把上限调整为 700 或按文件角色分级。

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
