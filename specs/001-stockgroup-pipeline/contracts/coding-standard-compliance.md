# 编码规范 v1.1 符合性契约

**规范源**：`docs//规范/代码编写规范_20261204.md`（705 行，**v1.1**，mtime 2026-12-04 21:18:51）
**适用范围**：`stockgroup/`、`tests/`、`tools/`、`stockgroup/data/migrations/` 全部文件

> **路径写法约定**：本文里的 `data/db.py`、`data/money.py`、`data/migrations/` 等，一律指**包内**路径即 `stockgroup/data/...`。仓库根另有一个 `data/`（运行期产物：`stockgroup.db`、`outputs/`，不进 git），两者同名不同物，看路径时务必带 `stockgroup/` 前缀。
**性质**：这是**验收契约**，不是建议。每条给「规范原文位置 → 本方案落点 → 可执行判据」三段，判据必须是能跑的命令。

---

## 一、为什么单独立一份

规范 v1.1 的验收命令 D-01 ~ D-09 里，**D-07 / D-08 / D-09 三条是 Python 与 SQLite 专用**（v1.1 新增），而 D-01/D-02 是 Java 专用（本项目不适用）。这意味着：

- 如果只写「本方案遵守规范」，评审无法验证；
- 如果散在各文档里，评审要翻 7 份文件才知道一条规则落在哪。

所以这份文件做一件事：**把规范里每一条对 Python/SQLite 有效的规则，逐条映射到本方案的某个文件、某个函数、某条命令**。

**已失效的旧冲突**：规范 v1.0（427 行）第 6 行技术栈基线只写 `Java 17 + Spring Boot 3 + PostgreSQL 16`，与需求「Python + SQLite」直接冲突。**v1.1 已加入 `SQLite（嵌入式/本地库）` 与 `Python 3.11+`**，冲突解除（用户 m00323 原话：「已更新编码规范，本方案采用 SQLite 和 Python」）。原 Q-02 关闭。

---

## 二、四条铁律（规范 L12-20）

| 条款 | 原文要点 | 本方案落点 | 可执行判据 |
|---|---|---|---|
| **R-01** 不留未注释变量 | 类字段、常量、枚举项、配置项、DTO 字段全部必须注释（规范 L324-327） | 全部 `dataclass` 字段、`config.py` 常量、`line_type`/`op_type` 枚举值、SQL 列注释 | 见 D-01-EXT（下方 §三）与 D-09（SQL 列注释） |
| **R-02** 不留无功能说明的函数 | 每个 `def` 五项：功能/参数/返回/异常/副作用（规范 L239-300） | `stockgroup/` 下每个模块每个 `def` | **D-07** `缺 docstring 的函数数=0` |
| **R-03** 注释一律简体中文 | 禁英文 docstring / 英文行内注释 | 全部 docstring 与 `--` / `#` 注释中文 | **D-08** 第 ① 项 `英文 docstring 问题数=0` |
| **R-04** 命名一律英文禁拼音 | 表名/字段/变量/函数/类全英文；禁拼音 | `bar/account/trade/ratchet/stopcount/holding/caliber`；`code/trade_date/peak_close_cents` | 人工评审 + `tools/check_naming.py`（禁拼音词典：`maigu/zhangting/dieting/xiadan` 等） |

**⚠️ 一处必须注意的豁免**：规范 L195-207 明写「Python 用模块级 docstring 而非 `#` 注释」，同时 L207 写「**禁止在 docstring 里写 `@author`/`@since`**（PEP 257 不认这两个标签），作者与日期写进版本库提交记录」。所以本方案**所有模块 docstring 都不带 `@author`/`@since`**，改为文件头注释写「创建/更新时间」。这点与 D-02（Java 的 Javadoc 计数）不同，不要照搬。

---

## 三、逐条映射表

### 3.1 Python 命名（规范 L135-154）

| 规范要求 | 本方案实例 | 判据 |
|---|---|---|
| 模块全小写蛇形 | `csvio.py`、`money.py`、`rightlong.py` | `find stockgroup -name "*.py" \| grep -vE "^[a-z0-9_]+\.py$"` 空 |
| 类大驼峰 | `TraderBase`、`GateFailure`、`BarRow` | `grep -rnE "^class [a-z]"` 空 |
| 异常类大驼峰 + `Error`/`Exception` 后缀 | `StockgroupError`（基类）、`GateFailure`、`MigrationError`、`ContractViolationError` | `errors.py` 内所有类名匹配 `(Error\|Exception)$` |
| 函数全小写蛇形、动词开头 | `yuan_to_cents`、`scan_candidates`、`should_exit`、`apply_stops` | `grep -rnE "^def [A-Z]"` 空 |
| 变量小写蛇形 | `peak_close_cents`、`below_days` | 人工评审 |
| 常量全大写蛇形 | `CENTS_PER_YUAN`、`BREAK_DAYS`、`MIN_GAP` | `grep -rnE "^[A-Z_]+ = "` 全大写 |
| 私有单下划线 | `_connect_once`、`_normalize_date` | — |
| 类型别名大驼峰 + `TypeAlias` | `CentsAmount: TypeAlias = int` | — |
| 测试函数 `test_` + 蛇形描述被测行为 | `test_atr14_uses_wilder_seed`、`test_ratchet_never_moves_down` | **D-08 附带**：`grep -rnE "^def test_[a-z0-9_]+" tests/` 全命中 |
| 布尔 `is_`/`has_`/`can_` 前缀 | `is_suspended`、`is_deleted`、`has_wind_20d`、`can_sell` | 人工评审 |

**⚠️ 命名长度硬约束**（规范 L28-34）：**变量名 3–30 字符，类名 3–40 字符**。本方案有两处踩线，必须留意：

| 名字 | 长度 | 状态 |
|---|---:|---|
| `id` | 2 | **规范允许的例外清单含 `id`**（L28 原文列了 `id/url/http/api/dto/json/sql/ip`） |
| `qty` | 3 | 恰好 3，合规 |
| `vol` | 3 | 恰好 3，合规 |
| `bar` | 3 | 恰好 3，合规 |
| `d1_tx` / `d5_tx` | 5 | 是**外部 CSV 列名**，不是我们命名的变量；按原样保留 |
| `st` | 2 | **外部 CSV 列名**，保留；但我们的代码里读它时赋给 `is_st` |
| `pe_pct_5y` | 10 | 外部列名，保留 |

**`pct_watchlist` / `moneyflow` 等外部列名不重命名**：规范 R-04 要求英文命名，这些本来就是英文；重命名会破坏与磁盘 16 个数据集的契约。契约文件 `csv-contracts.md` 已逐字锁定列名，**改列名等于改数据源**。

### 3.2 SQLite 命名与字段（规范 L115-133）

| 规范要求 | 本方案落点 | 判据 |
|---|---|---|
| 表名小写蛇形**单数**、禁 `tbl_`/`t_` 前缀 | `bar` `account` `trade` `ratchet` `stopcount` `holding` `caliber` `schema_version` | `grep -rnE "CREATE TABLE (tbl_\|t_)"` 空 |
| 字段小写蛇形 | 全部 | — |
| 主键必须显式 `INTEGER PRIMARY KEY` 或 `TEXT PRIMARY KEY` | 七张表全部显式声明（见 `data-model.md` §2.1~2.7） | `grep -c "PRIMARY KEY"` 与表数一致 |
| 布尔存 `INTEGER` 0/1 且 `is_` 前缀 | `is_suspended`（外部列）、`is_deleted`（本方案新增的软删标记，当前无表使用） | — |
| 时间存 `TEXT` 固定 `YYYY-MM-DD HH:MM:SS`（UTC），字段 `_at` 后缀 | `created_at`、`updated_at` | **D-09 附带** `grep -rnE "_at +(TEXT\|INTEGER)"` 全为 TEXT |
| 金额存 `INTEGER`（分），字段带 `_cents` | `principal_cents`、`cash_cents`、`open_cents` 等 | **`grep -rnE "(amount\|price\|cost\|net\|fee\|tax\|cash\|principal)\w* +(REAL\|FLOAT\|DOUBLE)"` 必须为空** |
| 索引显式命名 `idx_<表>_<字段>` | `idx_bar_trade_date`、`idx_trade_account_id_trade_date`、`idx_trade_code_trade_date`、`idx_bar_code_trade_date`（唯一） | `grep -rn "CREATE INDEX"` 全部匹配 `idx_` |
| 唯一约束 `uk_<表>_<字段>` | `uk_bar_code_trade_date`、`uk_ratchet_code_account_id`、`uk_holding_code_account_id`、`uk_stopcount_code_account_id_line_type`、`uk_caliber_effective_date_item` | 同上，全部 `uk_` 前缀 |
| 必备字段 `id` / `created_at` / `updated_at` | 七张业务表全有 | `grep -c "created_at"` ≥ 7 |
| 软删除表加 `is_deleted INTEGER NOT NULL DEFAULT 0` | **本方案无软删表**（流水只追加、持仓靠成交推导），故不设该列 | 无需 |

**一个必须解释的偏差**：规范 L132 要求「必备字段 `id`、`created_at`、`updated_at`」，我给了全部七张表。但 `ratchet` 的业务主键是 `(code, account_id)`，加自增 `id` 后必须同时建 `uk_ratchet_code_account_id` 才能保住「一个账户一只票一条棘轮」，否则 UPSERT 会插重复行。这条在 `data-model.md` §2.4 已写明，**评审时要看那个唯一索引在不在**。

### 3.3 Python 硬规则（规范 L510-523）

| # | 规范要求 | 本方案落点 | 判据 |
|---:|---|---|---|
| ① | 所有参数与返回值必须有类型标注，复杂结构用 `TypedDict`/`dataclass` | 全 `stockgroup/` | `mypy`（vendor）基线；`grep -rnE "^def \w+\([^)]*\) *:"`（无 `->`）应为空 |
| ② | 必须过 `ruff` 与 `mypy` 基线检查 | `vendor/ruff`、`vendor/mypy` | `<python> -m ruff check stockgroup` → `All checks passed!` |
| ③ | 禁 `except:` 裸捕获与 `except Exception: pass` | — | **D-08 第 ② 项**，用 AST 判定，`问题数=0` |
| ④ | 禁可变对象作默认参数 | — | `grep -rnE "def \w+\([^)]*=\s*(\[\]\|\{\})"` 空 |
| ⑤ | 异常必须自定义继承项目基类 `StockgroupError`，禁 `raise Exception(...)`，异常类必须有 docstring 说明触发条件 | `errors.py` | `grep -rn "raise Exception("` 空；`errors.py` 每个类有 docstring（D-07 覆盖） |
| ⑥ | 日志用 `logging`，禁 `print()` 出现在业务代码；**脚本工具的最终输出可用 print 但需注释说明这是工具输出而非日志** | `stockgroup/**` 用 `logging`；`tools/**` 用 `print` 且每个 print 上方注释「工具输出，非日志」 | `grep -rn "print(" stockgroup/` 空；`grep -rn "print(" tools/` 每处上方 3 行内有「工具输出」字样 |
| ⑦ | 路径用 `pathlib.Path`，禁字符串拼 `/`；读写显式 `encoding="utf-8"` | `data/csvio.py`、`config.py` | `grep -rnE "open\(.*'w'\)"` 空（缺 encoding） |
| ⑧ | `open()` 必须用 `with` | — | `grep -rnE "= *open\("` 空 |
| ⑨ | 依赖固定版本写 `requirements.txt`（禁 `>=`），禁提交 venv | **本方案运行时零依赖，故不设 `requirements.txt`**；开发工具版本锁定在 `tools/vendor_bootstrap.py` 的常量里（`PYTEST_VERSION = "9.2.0"` 等） | `ls requirements.txt` 不存在（预期）；`grep -n "VERSION = " tools/vendor_bootstrap.py` 全为 `==` 语义的精确版本号 |
| ⑩ | 禁 `import *`；禁函数内重量级 import 不注释 | — | **D-08 第 ③ 项** `import *` 空 |
| ⑪ | **金额/涨跌停必须 `decimal.Decimal` 禁 float，禁内置 `round()`** | `data/money.py`、`screener/tier.py` 的涨跌停、`account/ledger.py` 的费用 | `grep -rnE "round\(" stockgroup/` 仅允许出现在带「工具输出格式化」注释处；涨跌停只用 `quantize` |
| ⑫ | 测试用 `pytest`，文件 `tests/test_<模块名>.py`，函数 `test_<被测行为>`，禁 `pytest.skip` 掉失败用例 | 见 `quickstart.md` §七 | `PYTHONPATH=./vendor <python> -m pytest tests -q` → `87 passed`；`grep -rn "pytest.skip" tests/` 空 |

### 3.4 SQLite 硬规则（规范 L499-508）

| # | 规范要求 | 本方案落点 | 判据 |
|---:|---|---|---|
| ① | 每连接必须 `PRAGMA foreign_keys = ON;` 并注释原因 | `data/db.py` 的 `connect()` **唯一入口** | **D-09 第 ② 项** `grep -rn "PRAGMA foreign_keys"` 至少命中 1 处 |
| ② | 写事务用 `BEGIN IMMEDIATE` 不用默认 `BEGIN`，连接设 `timeout`（建议 5000ms） | `data/db.py`、`data/ingest.py`、`data/migrations/run.py` | `grep -rn "BEGIN IMMEDIATE"` ≥ 3；`grep -rn "timeout=5000"` ≥ 1 |
| ③ | 多读单写必须 `PRAGMA journal_mode = WAL;` 并注释为何不选 DELETE；**WAL 文件不得提交版本库** | `data/db.py` 设 WAL；`.gitignore` 加 `data/*.db-wal`、`data/*.db-shm` | **D-09 第 ③ 项** `find . -name "*-wal" -o -name "*-shm"` 期望无（仅指仓库内，`data/` 已被忽略） |
| ④ | 禁拼接 SQL，只参数化 `?`/`:name` | 全 `data/store.py`、`account/` | `grep -rnE "execute\(f\""` 空；`grep -rnE "execute\(.*%s"` 空 |
| ⑤ | 每个 DDL/DML 必须带中文注释；迁移脚本名 `<序号>_<中文短名>.sql`，序号连续不跳号 | 包内 `stockgroup/data/migrations/001_建行情表.sql` ~ `004_建口径表.sql` | **D-09 第 ① 项**：CREATE TABLE 字段行上一行必须 `--` 注释 |
| ⑥ | 金额只整数分、时间只 TEXT UTC | 见 §3.2 | 同上 |
| ⑦ | 批量写入必须包在单个事务并注释预期条数，禁逐条 execute 十万级 | `data/ingest.py` 单事务，注释「预期 2,906,532 行（daily 2,899,492 + etf 3,200 + index 3,840）」 | 代码评审 + `bench` 实测 82.67 s（禁逐条的理由：290 万行逐条 execute 会到 20 分钟以上） |
| ⑧ | `sqlite3` 命令行不得改生产数据，只读查询，结构变更走迁移脚本 | 本方案**不使用 sqlite3 命令行**做任何写入；所有结构变更走 `data/migrations/` | 代码评审 |

### 3.5 长度上限（规范 L493-497）

规范给的是「单方法 ≤60 行、嵌套 ≤3 层、Java 类 ≤500 行、Vue ≤400 行」，**未给 Python 文件行数上限**。本方案自定两条并说明来源：

| 约束 | 本方案取值 | 依据 |
|---|---|---|
| 单函数 ≤60 行 | 沿用 | 规范 L493 |
| 嵌套 ≤3 层 | 沿用 | 规范 L493 |
| Python 单文件 ≤600 行 | **改为建议值（软指标），不再是硬门禁——开发经理 2026-12-12 修订** | **2026-12-12 用户拍板选项 2**：600 行降为建议，超限不阻断交付，但须在回执与本节「超限登记」里写明理由。原裁定（2026-12-05 沿用本方案推荐值 600 行）作废的依据是：AST 实测全仓 7 个超限文件，**超限几乎全是「函数多」而非「函数长」**（`data/ingest_hub.py` 2214 行 = 38 个顶层函数、平均 58 行、最长 67 行），拆文件只是搬边界、不降复杂度，且 W173 拆 `brief.py` 已实证会引入新耦合（`SECTION_PREFIX` 循环导入）。**硬约束改锚在单函数长度上**（见上行「单函数 ≤60 行」）。历史事实保留：`stockgroup/traders/base.py` 初版 729 行曾拆出 `types.py`（93 行）+ `ports.py`（174 行）落到 535 行（`docs/开发/_回执_20261206.md:25`） |
| 单类 ≤500 行 | 沿用 | `TraderBase` 是唯一可能超的类，见下 |

**超限登记（2026-12-12 实测，`wc -l` 与原文件 AST 解析，超 600 行共 7 个）**：以下文件**登记留档、本批不动**，等有明确收益（职责混装造成修改冲突、或其中出现超长函数）时再拆。

| 行数 | 文件 | 顶层函数数 | 最长单函数 |
|---:|---|---:|---|
| 2,214 | `stockgroup/data/ingest_hub.py` | 38 | 67（`_ingest_trading_dataset`） |
| 1,363 | `stockgroup/data/check.py` | 26 | 91（`_check_meta_gaps_total`） |
| 1,163 | `stockgroup/cli/commands.py` | 23 | 136（`cmd_screen`） |
| 903 | `stockgroup/ui/render.py` | 19 | 171（`_page_index`） |
| 744 | `stockgroup/data/port_impl.py` | 2 | 52（`pool`） |
| 663 | `stockgroup/traders/right.py` | 10 | 164（`scan_shape_pool`） |
| 650 | `stockgroup/traders/addposition.py` | 12 | 170（`check_add_position`） |

**`TraderBase` 行数风险（必须提前管）**：基类要装「止损甲乙丙 + 费用 + T+1 + 禁买期 + 仓位 + 报账四等式」，按现有 `acct_20261204.py` 的密度估算约 380~450 行。若超 500 行，**拆成 `traders/base.py`（方法契约与状态机）+ `traders/rules.py`（纯计算：费用、ATR、5% 线、防线取 max）**，基类只保留「调 rules + 落库」。这个拆分方案现在写清楚，是为了避免实现时「为了不超行数把逻辑塞进插件」——那会直接破坏「共享基类」这条硬要求。

#### 3.5.1 单函数超 60 行登记（硬约束，2026-12-13 全面 AST 实测）

**背景（如实登记，不粉饰）**：单函数 ≤60 行是**硬约束**，但 2026-12-13 前**从未做过全仓核查**，也没建过登记表。2026-12-13 00:26 首次全仓 AST 实测（`ast.FunctionDef.end_lineno - lineno + 1`）发现：**生产代码（`stockgroup/` + `tools/`）共 57 个函数超 60 行**，最大的 171 行。这不是新引入的，是长期无人核对的既有存量。

登记口径：只登**生产代码**；`data/_w*_verify/`、`sessions/`、`tests/` 下的脚本不登（一次性核查脚本，不属交付物）。

| 行数 | 位置 | 函数 |
|---:|---|---|
| 171 | `stockgroup/ui/render.py:306` | `_page_index` |
| 170 | `stockgroup/traders/addposition.py:369` | `check_add_position` |
| 164 | `stockgroup/traders/right.py:425` | `scan_shape_pool` |
| 158 | `stockgroup/ui/render.py:551` | `_page_trading` |
| 158 | `stockgroup/cli/report_run.py:114` | `run_report` |
| 158 | `stockgroup/cli/parser.py:111` | `build_parser` |
| 140 | `tools/fix_bot_permission.py:92` | `main` |
| 138 | `stockgroup/screener/tier.py:123` | `screen` |
| 136 | `stockgroup/cli/commands.py:597` | `cmd_screen` |
| 134 | `stockgroup/ui/render.py:714` | `_page_issues` |
| 132 | `stockgroup/cli/commands.py:1008` | `_collect_impl` |
| 116 | `stockgroup/traders/buy.py:43` | `plan_buy` |
| 101 | `stockgroup/data/wind.py:357` | `fetch_wind_quotes` |
| 106 | `stockgroup/cli/trader_run.py:526` | `build_payload`（2026-12-13 W202 加 `realized_cents`/`unrealized_cents` 后由 101 增至 106 行；超限属 ADR-112 存量，本批只加 5 行不改结构，登记留档） |
| 100 | `stockgroup/screener/tier.py:263` | `self_check` |
| 93 | `stockgroup/report/brief.py:341` | `_section_team` |
| 91 | `stockgroup/report/model_build.py:48` | `build_account` |
| 91 | `stockgroup/data/check.py:1049` | `_check_meta_gaps_total` |
| 90 | `stockgroup/data/fetch_quote.py:114` | `merge_snapshot` |
| 86 | `stockgroup/traders/base.py:284` | `apply_stops` |
| 86 | `stockgroup/cli/commands.py:175` | `cmd_ingest` |
| 86 | `stockgroup/cli/commands.py:492` | `cmd_check` |
| 85 | `stockgroup/traders/rightlong.py:209` | `scan_candidates` |
| 84 | `stockgroup/data/check.py:1142` | `_check_meta_same_source` |
| 83 | `stockgroup/traders/forceexit.py:76` | `check_force_exit` |
| 83 | `stockgroup/data/fetch.py:509` | `collect_all` |
| 82 | `stockgroup/pipeline/runner.py:98` | `run_pipeline` |
| 78 | `stockgroup/pipeline/runner.py:617` | `_stage_screen` |
| 78 | `stockgroup/data/fetch_io.py:367` | `compute_validate` |
| 78 | `tools/check_sql.py:285` | `main` |
| 75 | `stockgroup/cli/report_mail.py:46` | `deliver_mail` |
| 74 | `stockgroup/traders/right.py:164` | `_shape_at` |
| 74 | `stockgroup/data/fetch_io.py:291` | `write_meta_json` |
| 73 | `stockgroup/ui/sources.py:291` | `read_run_progress` |
| 73 | `stockgroup/pipeline/gates.py:426` | `_gate_ten_criteria` |
| 72 | `stockgroup/report/mail.py:95` | `brief_to_html` |
| 70 | `stockgroup/screener/fundamental.py:28` | `judge_fundamental` |
| 70 | `stockgroup/pipeline/runner.py:697` | `_stage_traders` |
| 70 | `stockgroup/cli/trader_run.py:56` | `run_trader` **← W189 新增（47→70）** |
| 70 | `stockgroup/cli/commands.py:323` | `cmd_ingest_hub` **← W188 新增（68→70）** |
| 69 | `tools/check_field_comments.py:223` | `main` |
| 67 | `stockgroup/data/ingest_hub.py:1979` | `_ingest_trading_dataset` |
| 67 | `stockgroup/account/ledger.py:132` | `check_equations` |
| 66 | `stockgroup/pipeline/gates.py:501` | `_gate_attachment_md5` |
| 65 | `stockgroup/ui/server.py:241` | `do_GET` |
| 65 | `stockgroup/data/check.py:1299` | `run_check` |
| 64 | `stockgroup/traders/leftlong.py:315` | `scan_candidates` |
| 63 | `stockgroup/traders/base.py:420` | `buy` |
| 63 | `stockgroup/data/ingest_hub.py:1629` | `_build_f10` |
| 63 | `stockgroup/data/check.py:517` | `_check_dataset` |
| 62 | `stockgroup/data/ingest_hub.py:1565` | `_build_snapshot` |
| 62 | `stockgroup/cli/commands.py:111` | `cmd_account_init` |
| 61 | `stockgroup/pipeline/runner.py:455` | `_stage_collect` |
| 61 | `stockgroup/pipeline/runner.py:236` | `_drive` |
| 61 | `stockgroup/data/store.py:312` | `_ingest_kinds` |
| 61 | `stockgroup/data/ingest_hub.py:2154` | `ingest_range` |
| 61 | `stockgroup/cli/commands.py:429` | `_require_hub_tables` |

**处置原则**：

1. **新代码一律不得新增超 60 行函数**。改动既有超限函数时（如 W188 的 +2、W189 的 +23），**不得让它继续变长**——要么把新增逻辑提到独立小函数，要么把该函数拆开。新派工一律按此把关。
2. **上表存量**：登记留档、本批不动。拆一个 170 行的函数风险高于收益，且当前无修改需求驱动。
3. **超过 100 行的 14 个**（`_page_index` … `fetch_wind_quotes`/`build_payload`）是拆分优先队列，等有明确修改需求时顺手拆。
4. 本表由 `ast` 实测生成，不是估算；重跑口径见本节末。
5. **注意**：`run_trader`（W189）与 `cmd_ingest_hub`（W188）标注了来源，是为区分「新增违规」与「存量」。W189 那次 47→70 属新增违规，已列返工建议。

### 3.6 数字写入约定：判据阈值 vs 实测记录（开发经理 2026-12-05 裁定）

文档、契约、注释里出现数字时，**先判断它会不会被拿去当 PASS/FAIL 的判据**，两类处理不同：

| 类别 | 含义 | 能不能写死 | 必须带什么 |
|---|---|---:|---|
| **判据型** | 验收时会被逐字比对、不符就判失败的数（期望输出里的 `A档: 14 -> 8`、`comparable: YES`、`rows=2899492`…） | **不许写死** | 改成「从当日 meta 读」的占位形式，或写成对来源的引用 |
| **实测记录型** | 只是「我哪天跑出什么」给人对照的现场记录（`# 2. 行情全量灌库（4,617 文件 2,906,532 行；实测 82.67 s / 409.2 MB）`） | 可以写 | **必须带日期 + 「实测」二字**，且不得被任何断言引用 |

**判断口诀**：这句话是拿来判对错的，还是拿来给人看「上次跑出来长这样」的？前者不许写死，后者必须标明出处与时间。

**为什么立这条**：2026-12-05 返工时发现 `quickstart.md:209` 的 `A档: 14 -> 8` 一边违反刚立的「不许硬编码」规矩、一边又紧跟在那句话下面。根因不是不知道规矩，而是**没分清「判据」和「记录」**——照前者处理后者会失去可读性，照后者处理前者就会制造 12-03 那种「报告数字与明细算不出」的事故。

**已知合规实例**（保留，勿改）：`quickstart.md:501` 的 `# 2. 行情全量灌库（4,617 文件 2,906,532 行；实测 82.67 s / 409.2 MB）`——带「实测」、不入断言，属记录型。**已知不合规实例**（已改）：同文件 209 行的 `A档: 14 -> 8` 属判据型却写死，已改为 `tier_summary: 从当日 meta 读`。

**第三种情况：钉死日期的黄金值（也允许写死，但只能出现在一处）**
`--date 2026-12-04` 这类带明确日期的验收（`A=8 B=39 C=40 D=4336 sum=4423`、三账户 `205173.27 / 179620.75 / 200000.00`）**必须写死**——它们就是 `spec.md` §9.2 规定的验收目标本身，不写死就没法判先后实现是否等价。约束是：
1. 黄金值只准出现在 **`tests/golden/` 的测试数据** 与 **验收清单里带日期的条目**，**不准出现在实现代码、配置常量、报告模板**；
2. 每条必须带日期，不许出现「当前 A 档 8 只」这种无日期的说法；
3. 判据是「该日重跑输出 == 黄金值」，**不是**「今天的 A 档 == 8 只」。
这与上表的「不许写死」不矛盾：禁的是**把某天的结果当成通用阈值**，不是禁止记录某天的正确结果。

---

## 四、验收命令（已实现，附真实输出）

规范第 4 节的 D-07/D-08/D-09 三条是 Python/SQLite 专用。本方案已把它们落成三个真实脚本，**全部只用标准库**（`ast`、`pathlib`、`sys`），因此**不需要 vendor**，任何环境都能跑。

三个脚本位于 `tools/`，实测行数：`check_docstrings.py` 142 行、`check_py_lint.py` 289 行、`check_sql.py` 366 行（另加 `vendor_bootstrap.py` 528 行，共 4 个被检查文件）。

统一用 DSH 运行时 python 执行（`D:\deepseek\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe`，3.12.14 / sqlite3 3.53.1）。

### D-07 缺 docstring 的函数数=0

命令：

```bash
<python> tools/check_docstrings.py tools stockgroup
```

**真实输出（2026-12-04 22:09 实测，第四轮修复后）**：

```
D-07 共检查 4 个文件
D-07 缺 docstring 的函数数=0
exit=0
```

**为什么必须用 AST 而不是 grep**：规范 L617-649 明确记了教训——grep 版会误伤 `except ValueError as err:`，改成 `grep -E 'except\s*:'` 又漏检换行写法。**docstring 检测同理**：装饰器、多行签名、`async def` 都会让 grep 计数错。所以必须 `ast.walk` + `ast.get_docstring(node) is None`。

### D-08 问题数=0（三项）

命令：

```bash
<python> tools/check_py_lint.py tools stockgroup
```

**真实输出（2026-12-04 22:09 实测，第四轮修复后）**：

```
D-08 共检查 4 个文件
D-08 问题数=0
exit=0
```

三项判定方式：

| 项 | 检测方式 | 期望 |
|---|---|---|
| ① 英文 docstring | AST 取 docstring → **两层判据**（见下方修正说明） | `0` |
| ② 裸 except / except...pass | **AST**：`ast.ExceptHandler` 且 `type is None`；或 handler body 只有 `ast.Pass` | `0` |
| ③ 星号导入 | AST：`ast.ImportFrom` 且 `alias.name == "*"` | `0` |

**⚠️ ① 的判据在实测中被证伪并修正，这条必须记住**：

我最初写的判据是「汉字占比 < 30% 判英文」。实测对 `tools/` 跑出 **2 例误报**（`check_docstrings.py:64 is_definition`、`check_py_lint.py:87 is_english_docstring`），两者都是完全合规的中文 docstring。原因：规范 2.4 的正例**本身就要求 `Args:` / `Returns:` / `Raises:` 这些英文小标题**，一段 10 行中文 docstring 里这些英文小标题与参数名占了不少字符，比例判据必然误伤。

修正后的判据是两层，缺一即判英文：
1. 整段汉字数 ≥ 8；
2. **摘要行（第一行非空内容）汉字数 ≥ 4**。

摘要行判据是关键——docstring 的摘要行按 PEP 257 必须是一句话说明功能，中文 docstring 的摘要行必然是中文。英文小标题都在正文段，不参与摘要行判定。修正后 `tools/` 三个文件 `问题数=0`。

**这条修正的教训要写进实现纪律**：「按字符比例判中文」在含英文小标题的规范下不成立；判语言要看摘要行，不要看全文比例。

### D-09 SQL 三项

命令：

```bash
<python> tools/check_sql.py
# 或用 --root 指定其他仓库根（**只认 --root，不认位置参数**）
<python> tools/check_sql.py --root <路径>
```

**参数只认 `--root <路径>`，位置参数会报错退出 2（2026-12-05 修）**：原实现把未知参数**静默忽略**——传一个样本目录进去，脚本照旧只扫当前目录并返回 0，看起来像「通过」，实则样本根本没被检查。这比路径错位更容易误导验收，已改为遇到无法识别的参数即打用法错误、`exit=2`；`--root` 缺取值同样 `exit=2`。三种情形实测：
```
$ <python> tools/check_sql.py <某样本目录>
D-09 用法错误：无法识别的参数 …。本脚本只接受 `--root <路径>`；要检查某个样本目录请写成 `--root <该目录>`，位置参数不会被当成目录。
EXIT=2

$ <python> tools/check_sql.py --root
D-09 用法错误：--root 缺少取值
EXIT=2

$ <python> tools/check_sql.py
D-09 SQL 注释缺项=0  PRAGMA foreign_keys 命中=0  WAL 残留=0
EXIT=1
```
配套改了 `stderr` 的 UTF-8 重配置（`sys.stderr.reconfigure(encoding="utf-8")`）：错误信息走 stderr，Windows 控制台默认 GBK 会把中文变成一串问号，等于没报。

三项判定方式：

| 项 | 检测方式 | 期望 |
|---|---|---|
| ① CREATE TABLE 字段行上一行必须是 `--` 注释（或该行带行内 `--` 注释） | 逐行扫**包内** `stockgroup/data/migrations/*.sql`（兼容根 `data/migrations/`），识别 CREATE TABLE 块内的字段行 | `SQL 注释缺项=0` |
| ② 真正执行 `PRAGMA foreign_keys` 的地方至少一处 | 扫 `stockgroup/` `tools/` `data/` 的 `.py`，**排除注释行与检查器自身** | `命中>=1` |
| ③ 无 `*-wal` / `*-shm` 残留 | 递归扫仓库 | `WAL 残留=0` |

**当前真实输出（2026-12-05 09:59 实测，仓库根）**：

```
D-09 SQL 注释缺项=0  PRAGMA foreign_keys 命中=0  WAL 残留=0
exit=1
```

**`命中=0` 且 `exit=1` 是当前的正确结果，不是检查器坏了**：`stockgroup/` 只有 `.gitkeep`，仓库里还没有任何真实执行 `PRAGMA foreign_keys` 的代码。契约要求的是**实现阶段 `stockgroup/data/db.py` 落地后命中 ≥ 1**，届时该条自然转绿。此处刻意不写「期望命中=1」当成现在能过的条件，避免自欺。

**路径已修正（2026-12-05 09:59）**：原检查器只扫仓库根 `data/migrations`，而方案把迁移脚本放在**包内** `stockgroup/data/migrations`，两者不是同一目录——那样即使实现写对了，D-09 也永远看不到脚本、永远 `命中=0`。已改为默认扫包内路径并兼容根路径（`MIGRATIONS_DIR="stockgroup/data/migrations"`、`MIGRATIONS_DIR_FALLBACK="data/migrations"`）。用 `--root` 指向构造样本双向验证过：
- 违规样本（2 个字段无注释）→ `999_反例.sql:5 demo 字段行缺注释: code TEXT NOT NULL,`、`:8 created_at ...`，`SQL 注释缺项=2`，`exit=1`；
- 合规样本（字段全注释 + `PRAGMA foreign_keys = ON`）→ `PRAGMA foreign_keys 命中于: stockgroup\data\db.py`、`SQL 注释缺项=0 命中=1 WAL 残留=0`，`exit=0`。

**② 的假阳性已修正，这条也要记住**：最初版本按「文件文本包含该串」计数，结果**检查器自己的 docstring 里提到 `PRAGMA foreign_keys`，被算成 1 次命中**，在仓库里没有任何真实实现时就报「命中=1」——这正是需求文档 §8 说的「反完美结果」陷阱：数字恰好达标，其实是自我复制。修正为：跳过注释行、排除文件名以 `check_` 开头的检查器自身，并打印命中文件路径供人工核对。

### 检查器自测（证明它真能抓到问题，而不只是看起来很合规）

只跑出「问题数=0」不能证明检查器有效——可能是判据太松。所以造了故意违规的样本验证。

**样本 A** `sessions/2026-12-04-2059-股票投资组程序化架构方案/bad_sample.py`，含四处违规：

真实输出（2026-12-04 21:58 实测）：

```
$ <python> tools/check_docstrings.py sessions/.../bad_sample.py
sessions\...\bad_sample.py:9 missing_docstring
D-07 共检查 1 个文件
D-07 缺 docstring 的函数数=1
exit=1

$ <python> tools/check_py_lint.py sessions/.../bad_sample.py
sessions\...\bad_sample.py:1 英文docstring <module>
sessions\...\bad_sample.py:30 裸except
sessions\...\bad_sample.py:52 except…pass 空吞异常
sessions\...\bad_sample.py:5 星号导入
D-08 共检查 1 个文件
D-08 问题数=4
exit=1
```

四处违规全部命中：模块英文 docstring / 缺 docstring 的函数 / 裸 except / except...pass / 星号导入。

**样本 B** `sessions/.../bad_sql/data/migrations/999_反例.sql`，6 个字段行里 3 个无注释、2 个有注释、1 个是主键：

真实输出（2026-12-04 21:59 实测）：

```
$ <python> tools/check_sql.py --root sessions/.../bad_sql
999_反例.sql:3 bad_table 字段行缺注释: id INTEGER PRIMARY KEY,
999_反例.sql:6 bad_table 字段行缺注释: bad_field INTEGER NOT NULL,
999_反例.sql:9 bad_table 字段行缺注释: third_bad INTEGER
D-09 SQL 注释缺项=3  PRAGMA foreign_keys 命中=0  WAL 残留=0
exit=1
```

精确抓出 3 处缺注释（第 3、6、9 行），放过带注释的第 5、8 行——**说明注释判定不是「一律报错」也不是「一律放过」**。

### D-01-EXT（本方案补充，覆盖 R-01 变量注释）

规范 D-01 是 Java 的 awk 版字段注释检查，Python 无对应项。本方案补一条 `tools/check_field_comments.py`（**尚未实现，实现阶段随 `stockgroup/config.py` 一起交付**）：

```bash
# 检查 dataclass 每个字段是否带 # 注释（同类字段对齐注释）
<python> tools/check_field_comments.py
```

**期望输出**：

```
D-01-EXT 缺注释的 dataclass 字段数=0
```

**状态如实标注：D-07/D-08/D-09 已实现并实测；D-01-EXT 只在契约里定义，脚本未写。**

### 附：ruff / mypy 走 vendor 而非 pip（已跑通）

规范 3.2-2 要求 `ruff check` 0 error、要求过 `mypy` 基线；但本机 **pip 与 venv 都不可用**（pip 报 `ERROR: Could not find a version that satisfies the requirement X (from versions: none)`，venv 的 `ensurepip` 报 `PermissionError: [WinError 5]`）。替代路径是 `tools/vendor_bootstrap.py`：用标准库 `urllib.request` 抓 wheel、`zipfile` 解压到 `vendor/`，再靠 `PYTHONPATH` 与 `vendor/bin/` 使用。

**真实输出（2026-12-04 22:0x，清空 `vendor/` 与 `wheels/` 后全量重跑）**：

```
vendor: iniconfig 2.3.1 OK  (7552 bytes)
vendor: packaging 26.4 OK  (140049 bytes)
vendor: pluggy 1.7.0 OK  (27082 bytes)
vendor: pygments 2.21.0 OK  (1250147 bytes)
vendor: pytest 9.2.0 OK  (411776 bytes)
vendor: ruff 0.17.6 OK  (10365847 bytes)
vendor: typing_extensions 4.16.0 OK  (45571 bytes)
vendor: mypy_extensions 1.2.0 OK  (5114 bytes)
vendor: pathspec 1.1.1 OK  (57328 bytes)
vendor: librt 0.17.0 OK  (139474 bytes)
vendor: ast_serialize 0.13.1 OK  (1171153 bytes)
vendor: mypy 2.4.1 OK  (11383067 bytes)
vendor: 可执行文件已集中 ruff.exe
vendor: pytest 版本 pytest 9.2.0
vendor: mypy 版本 mypy 2.4.1 (compiled: yes)
vendor: ruff 版本 ruff 0.17.6
vendor 已解压 12 个包，验证通过 3/3
vendor 就绪；测试需带 PYTHONPATH=./vendor
ruff 可执行文件: D:\AI文档\软件开发\vendor\bin\ruff.exe
exit=0
```

**12 个包缺一不可**，其中五个是踩出来的：
- `pygments`（1.25 MB）：pytest 9 的 `_pytest/_io/terminalwriter.py:13 import pygments`，缺它报 `ModuleNotFoundError: No module named 'pygments'`；
- `typing_extensions` / `mypy_extensions` / `pathspec` / `librt` / `ast_serialize`：mypy 2.4.1 的 `METADATA` 里 `Requires-Dist` 列明，缺 `librt` 报 `ModuleNotFoundError: No module named 'librt'`；
- `ruff.exe` 在 wheel 里的位置是 `ruff-0.17.6.data/scripts/`，`ruff/_find_ruff.py` 只查 `sysconfig` 的 scripts 路径，因此引导脚本必须把它搬到 `vendor/bin/`。

**引导脚本自身踩过五个坑，实现阶段不要重犯**：
1. 按完整 URL 字符串排序会挑错版本（链接含哈希分片目录 `packages/ab/cd/…`）→ 必须只按版本元组排序；
2. 验证只看「有输出」会把 traceback 当版本号打印（实测输出过 `vendor: pytest 版本 Traceback (most recent call last):`）→ 必须同时判「退出码 0 + 输出非空 + 不含 `Traceback`」；
3. `python -m ruff --version` 找不到 exe → 必须搬 `vendor/bin/` 后直接跑 exe；
4. 按 `py3-none-any` 优先过滤会把 `ast-serialize` 挑成 0.0.1（该包新版是编译扩展），而 mypy 要求 `>=0.12.1` → 平台偏好只能表「兼容性」，版本一律交给版本号排序；
5. 预发布版会被选中（`typing_extensions 4.16.0rc2` 抽数字得 `(4,16,2)` > 稳定版 `(4,16,0)`）→ 必须先剥 `rc/a/b/dev` 后缀再取数字。

---

## 五、规范第 6 节待拍板的 9 条，与本方案的关系

规范 L686-696 列了 9 条待用户拍板。逐条表态：

| # | 规范待拍板项 | 本方案是否需要它 | 我的取法（非决定） |
|---:|---|---|---|
| 1 | Javadoc 作者写 Bot 名还是真人 | **不适用**（无 Java） | — |
| 2 | 前端是否强制 TS | **不适用**（无前端） | — |
| 3 | 60/500 行阈值 | 适用单函数 60 行 | 沿用；Python 单文件上限 600 行**已降为建议值（2026-12-12 修订，见上表「超限登记」）** |
| 4 | 注释覆盖率是否改 1.2 | 部分适用 | 本方案不设注释覆盖率数字，只要求「每个 def 有 docstring」这一绝对条件（D-07） |
| 5 | 是否引 spotless/eslint | **不适用** | — |
| 6 | 表名单复数 | 适用 | 全复数语义（`bar` 是集合名，`trade` 是集合名），已统一 |
| **7** | **Python 是否统一用 `ruff`+`mypy` 作强制门禁（是否允许引入）** | **适用，且是硬前提** | 引入，但走 `vendor/` 不装系统（Q-22）；**已实测可用：ruff 0.17.6 / mypy 2.4.1，12 个包全就绪** |
| **8** | **SQLite 用在哪一层（决定 3.1 严格程度）** | **适用，关键** | 用作**明细 + 账户主存储**（不只是缓存），故 3.1 全部八条严格执行，含 WAL 与迁移脚本 |
| 9 | Python 类型标注是否强制 `mypy --strict` | 适用 | 用 `mypy` 默认基线而非 `--strict`（**已定，开发经理 2026-12-05 裁定沿用本方案推荐，原 Q-24 关闭**）。实测依据：`PYTHONPATH=./vendor <py312> -m mypy stockgroup` → `Success: no issues found in 22 source files`，默认基线即可过；`--strict` 对 `sqlite3.Row` 返回 `Any` 会逼出大量 `cast`，反而降低可读性 |

**第 8 条要特别说明**：规范把「SQLite 用在哪一层」列为待拍板，是因为它决定 3.1 的严格程度。本方案把 SQLite 用作**主存储**（行情明细 289.9 万行 + 账户/交易/棘轮/计数），不是临时缓存，所以：
- 必须 WAL（多读单写，`ingest` 写的同时 `trader` 可能读）；
- 必须迁移脚本（结构会演进，历史数据不能重建）；
- 必须 `foreign_keys=ON`（`trade.account_id`、`ratchet.account_id` 等外键是真约束，不是装饰）；
- 金额必须整数分（账户余额要精确对平）。

如果改用「SQLite 只当缓存、随时可删」，上面四条可放宽——但本方案不这么用，因为账户与成交流水**不可重建**（历史成交记录只此一份）。

---

## 六、本契约的验收方式

评审时按顺序跑，全绿才算符合：

```bash
# 1. 规范三大命令（不需 vendor）
<python> tools/check_docstrings.py tools stockgroup   # D-07 → 缺 docstring 的函数数=0
<python> tools/check_py_lint.py tools stockgroup      # D-08 → 问题数=0
<python> tools/check_sql.py                           # D-09 → 注释缺项=0 / foreign_keys 命中>=1 / WAL 残留=0
                                                      #        （实现阶段才可能命中>=1；当前 0 是如实结果）

# 2. 变量注释补充检查
<python> tools/check_field_comments.py  # D-01-EXT → 缺注释的 dataclass 字段数=0

# 3. ruff / mypy 基线（需先 vendor）
<python> tools/vendor_bootstrap.py
./vendor/bin/ruff.exe check stockgroup tools
PYTHONPATH=./vendor <python> -m mypy stockgroup tools

# 4. 测试
PYTHONPATH=./vendor <python> -m pytest tests -q   # → 87 passed
```

**扫描范围必须同时给 `tools` 与 `stockgroup`**：只给 `tools` 时新增的实现代码不进入检查，D-07/D-08 会显示「共检查 4 个文件」而实际漏检。

**`<python>` 必须是 3.12 运行时**：`D:\deepseek\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe`。系统 `python` 是 3.15.2，而 `vendor/` 里全是 cp312 轮子，实测会报 `No module named ruff` 与 `ModuleNotFoundError: No module named 'librt.internal'. … found for a different Python version (internal.cp312-win_amd64.pyd)`；换成 3.12 后两条同样命令分别为 `All checks passed!` 与 `Success: no issues found in 4 source files`。**ruff 走 `vendor/bin/ruff.exe` 独立 exe，mypy/pytest 必须由 3.12 驱动。**这是解释器版本问题，不是代码问题，别重装 vendor。

**四条都过 = 符合规范 v1.1**。任一条不过，方案不得进入实现阶段。

**已实测到的当前状态（2026-12-05 09:59 复跑）**：第 1 条 D-07/D-08 双绿（`D-07 共检查 4 个文件 / 缺 docstring 的函数数=0`、`D-08 共检查 4 个文件 / 问题数=0`），D-09 如实为 `SQL 注释缺项=0 PRAGMA foreign_keys 命中=0 WAL 残留=0 exit=1`（`stockgroup/` 与 `stockgroup/data/migrations/` 目前只有 `.gitkeep`，不假装通过；路径已修正为扫包内目录，见 §四）；第 3 条在 `tools/` 上双绿（`ruff check stockgroup tools` → `All checks passed!, ruff_exit=0`；`mypy stockgroup tools` → `There are no .py[i] files in directory 'stockgroup'`，即只检到 `tools/` 的 4 个文件，`mypy tools` → `Success: no issues found in 4 source files`）；第 2、4 条未实现（`check_field_comments.py` 与 `tests/` 都还没有）。

**扫描范围注意**：`stockgroup/` 现在只有 `.gitkeep`，所以 D-07/D-08 的实际检查范围是 `tools/` 的 4 个文件。骨架里一旦写入 `.py`，命令必须带上 `stockgroup`：`<python> tools/check_docstrings.py tools stockgroup`、`<python> tools/check_py_lint.py tools stockgroup`。只跑 `tools` 会让新增实现代码逃过检查。

---

## 七、待确认（本契约引出的新问题）

> 全局总表见 `../README.md` §3（含「卡住哪个模块 / 是否阻塞开工 / 归属谁定」）。本章 Q-23、Q-24 已由开发经理 2026-12-05 裁定为**已定**，Q-22、Q-25 已由用户拍板，Q-17 因实现已改语义名而关闭；本章实际仅剩 Q-19、Q-20、Q-26。

| ID | 问题 | 影响 |
|---|---|---|
| **Q-19** | 日期字段（`trade_date`/`peak_date`/`buy_date`/`effective_date`/`last_date`）是否要加 `_at` 后缀？规范说「时间统一 TEXT 且 `_at` 后缀」，但这些是日期不是时刻 | 改名影响三处字段 + 两个索引名；不改可能被判违规 |
| **Q-20** | `account.id` 用可读标识 `'rightlong'` 还是 UUID？规范允许 `TEXT PRIMARY KEY` 存 UUID，未禁止业务键 | 改 UUID 后产物文件名 `trader_rightlong_*.json` 与账户失去可读对应 |
| ~~**Q-21**~~ | ~~`bar` 表合规后体积 193.2→**372.2 MB**、灌库 19.18→**64.67 s**，是否接受？~~ | **已接受**（用户 2026-12-05 原话「体积与灌库耗时翻倍接受，历史数据全量迁移」）。再加上 `kind` 列的最终值：**409.2 MB / 82.67 s** |
| **Q-22** | vendor 三个工具（pytest/ruff/mypy）算不算「加装依赖」？规范 3.2-2/3.2-12 明文要求，需求文档说「不为跑通加装」 | 若不允许，退回 unittest + 只跑 D-07/D-08/D-09（这三条不需 vendor） |
| ~~**Q-23**~~ | ~~Python 单文件行数上限取 600 行是否合适？规范只给了 Java 500 / Vue 400，未给 Python~~ | **已改为建议值（2026-12-12 用户拍板选项 2 修订，原 12-05「已定 600 行」作废）**：超 600 行不阻断交付，但须登记理由（见本节「超限登记」表，现有 7 个文件已登记留档）。硬约束改锚在单函数 ≤60 行。依据：AST 实测 7 个超限文件均为「函数多」而非「函数长」，拆文件不降复杂度且会引入循环导入类新耦合（W173 的 `SECTION_PREFIX` 实证） |
| ~~**Q-24**~~ | ~~`mypy` 用默认基线还是 `--strict`？~~ | **已定（开发经理 2026-12-05 裁定用默认基线）**。实测 `mypy stockgroup` 默认基线 `Success: no issues found in 22 source files`；`--strict` 对 `sqlite3.Row` 的 `Any` 返回会大量误报、逼出 `cast` |
| **Q-25** | 「全量迁」的实际边界（`MIN`=2023-11-28 但只 1 只、有效截面 2024-04-17、`pct_local` 8 天且缺 20261202/03、10 表全齐 5 天、缺口 47 条、账本逐笔起点 2026-11-23）是否即预期 | 不确认则回放一跑就被当成「迁移漏数据」反复追查 |
| **Q-26** | `ingest` 与 `ingest-hub` 是否分两条命令 | 分两条避免重演 12-03 两层混写，但命令数 8→9（该决策作出时尚未纳入 `init` 与 `account init`，加上 2026-12-06 补入的 `collect` 后当前契约共 **12 条命令**，见 `cli-contracts.md` 文首命令清单） |
