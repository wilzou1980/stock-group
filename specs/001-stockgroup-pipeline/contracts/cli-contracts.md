# CLI 契约（可执行验收）

**命令入口**：`python -m stockgroup <子命令> [参数]`
**所有命令**：默认从 `data/stockgroup.db` 读写，`--db <path>` 可覆盖；`--json` 输出机器可读。

**章程约定**：
- 命令章节统一 `## 命令 <序号>. <命令名>`，序号 **1~12 连续、不跳号**。
- 非命令章节集中在文末，统一 `## 附录 A/B/C/D`。
- 各命令末尾的「**退出码**」一行只列该命令可能返回的码；码的含义与触发条件见 **附录 B**。
- 日期一律按**位置参数**传，两种书写格式的归一化规则见 **附录 A**。
- `--json` 的通用形态、字段类型约定与各命令字段表见 **附录 D**。

**命令清单（12 条）**：`init`（命令 1）、`account init`（命令 2）、`ingest`（命令 3）、`ingest-hub`（命令 4）、`check`（命令 5）、`trader`（命令 6）、`screen`（命令 7）、`report`（命令 8）、`run`（命令 9）、`caliber-diff`（命令 10）、`bench`（命令 11）、`collect`（命令 12）。

---

## 命令 1. `init` — 建库建表（新库第一步）

```
python -m stockgroup init [--db PATH]
```

| 参数 | 必填 | 含义 |
|---|---|---|
| `--db PATH` | 否 | 目标库路径，缺省 `data/stockgroup.db`；父目录不存在时创建 |

**行为**：按序执行 `stockgroup/data/migrations/001_建行情表.sql` ~ `006_给成交加清仓原因.sql`（序号连续、不跳号，规范 3.1-5），建 7 张业务表（`bar` / `account` / `trade` / `ratchet` / `stopcount` / `holding` / `caliber`）加 `schema_version` 1 张，**合计 8 张用户表**；写入 `schema_version` 当前版本号。

> ~~原文说「执行 `001` ~ `005`」~~ —— 实测迁移目录有 **6 份**（`001`–`005` 之外还有 `006_给成交加清仓原因.sql`，开发经理 `d5e5196` 2026-12-08 加入）。已由本回执（技术架构师 2026-12-10 W108）提交修正。

**期望输出（首次建库，2026-12-10 实测）**：
```
init db=tmp\w108\t1.db schema_version=6 tables=8
```

**期望输出（重复执行，幂等）**：
```
init db=data\stockgroup.db schema_version=6 (existing, verified)
```

> **`schema_version` 的取值依据（已订正为 6）**：`schema_version` 是**迁移登记表**（`data-model.md:345`：`version INTEGER PRIMARY KEY`、`file_name`、`applied_at`），`init` 按序跑完全部迁移后 `max(version)` 必然等于迁移文件份数，**当前为 6**；输出取 `SELECT coalesce(max(version),0)`（现实现位于 `stockgroup/cli/commands.py` 的 `cmd_init`，原文引的 `stockgroup/cli.py:286` 已随 cli 拆包不存在），不写字面量，加迁移会自动跟上。~~原文说「`001~005` 五份迁移后 `max(version)` 必然 = 5」、期望输出 `schema_version=5`~~ —— 实测输出 `schema_version=6`。旧稿写 1 是错的，已由开发经理 2026-12-05 裁定「契约文本错、代码对」；`5→6` 的过期同样由本回执（技术架构师 2026-12-10 W108）提交修正。

**验收**：
- `SELECT count(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'` = `8`
- **`tables` 这个数不许在代码里写字面量**，必须由上句数出来再打印（`coding-standard-compliance.md` §3.6 判据型数字不许写死）
- 连接建立后 `PRAGMA foreign_keys` 已生效，可直接跑 `PRAGMA foreign_keys;` 返回 `1`
- `sqlite_master` 里 7 张业务表名与 `data-model.md` §2 完全一致，无多余以 `tbl_`/`t_` 为前缀的表
- **幂等**：第二次执行退出码 `0`、输出 `(existing, verified)`、**不 DROP 不重建、表内行数不变**（重复跑 `init` 后 `SELECT COUNT(*) FROM bar` 必须与首次一致）
- 部分表已存在但结构不符（缺列、列类型不符）时**不得静默跳过**，必须退出码 `2` 并指出哪张表哪一列

**退出码**：`0` 成功或幂等命中 / `1` 用法错误（未知参数、`--db` 缺取值）/ `2` 迁移脚本执行失败或既有表结构与契约不符 / `3` 迁移脚本目录不存在或为空。

---

## 命令 2. `account init` — 建三个账户

```
python -m stockgroup account init <YYYY-MM-DD> [--db PATH]
```

| 参数 | 必填 | 含义 |
|---|---|---|
| `<YYYY-MM-DD>` | 是 | 建账日期，也接受紧凑格式 `YYYYMMDD`（内部归一化）；写入 `account.created_at` 时取该日 `00:00:00`（UTC，规范 1.6 要求时间存 TEXT 固定 `YYYY-MM-DD HH:MM:SS`） |
| `--db PATH` | 否 | 目标库路径，缺省 `data/stockgroup.db` |

**行为**：确保 `account` 表存在三行初值——`rightlong`（右侧长期持有交易员）、`leftlong`（左侧长期持有交易员）、`right`（右侧交易员），每个 `principal_cents = 20000000`（＝20 万元，金额存整数分，规范 3.1-6），`cash_cents` 同为 `20000000`。**三行由 002 迁移自带的 `INSERT OR IGNORE` 打底**（`data-model.md:341`、`:144-151`），本命令只是**幂等确保**，不新建、不覆盖已变化的现金。

**期望输出**：
```
account init date=2026-10-19 created=0 (rightlong, leftlong, right) principal=200000
```

> `created=0` 的依据：`init` 跑完时 002 迁移已经把三行 `INSERT OR IGNORE` 灌进去了（`data-model.md:144-148`），所以本命令正常情况下**一行都不新增**。`created` 报的是本次实际新增行数，不是账户总数；只有跳过 `init`、直接对空 `account` 表执行时才可能非 0。旧稿写 3 与「三行已存在」自相矛盾，已由开发经理 2026-12-05 裁定改为 0。

**验收**：
- `SELECT count(*) FROM account` = `3`
- `SELECT sum(cash_cents) FROM account` = `60000000`（三人本金合计 60 万元）
- 三个 `id` 分别为 `rightlong` / `leftlong` / `right`，重复执行**不得**产生第二套账户（走 `INSERT OR IGNORE` 或先查后插），已存在时输出 `created=0` 并退出码 `0`
- `principal_cents` 一律 `20000000` 分（`account` 表列名见 `data-model.md:121-128`：`id` / `trader` / `principal_cents` / `cash_cents` / `created_at` / `updated_at`），**不许出现 `200000` 元的浮点写入**，也不许出现 `_amount` 类 REAL 金额列（规范 1.6）

**退出码**：`0` 成功或已存在 / `1` 用法错误（缺日期、日期格式非法、未知参数）/ `2` `account` 表不存在（未先跑 `init`）/ `3` 数据库文件不存在。

> **为什么补这两条**：`quickstart.md:30-51` 一直在用 `init` 与 `account init`，但本文此前只定义了 9 条命令（ingest / ingest-hub / check / trader / screen / report / run / caliber-diff / bench），这两条属**契约空白**（开发经理 2026-12-05 复核确认，`grep -n "init" cli-contracts.md` 零命中）。本条规格以 `quickstart.md:30-51` 的期望输出为准，未另定格式。补入后本文为 **11 条命令**（`init` 与 `account init` 作为命令 1、2 置前，其余原命令依次顺延为 3~11）；2026-12-06 再补命令 12 `collect` 后**当前共 12 条**。

---

## 命令 3. `ingest` — CSV 灌入 SQLite

```
python -m stockgroup ingest <YYYY-MM-DD> [--full] [--all] [--db PATH]
```

| 参数 | 必填 | 含义 |
|---|---|---|
| `<YYYY-MM-DD>` | 二选一 | 目标交易日；也接受紧凑格式 `YYYYMMDD`（内部归一化） |
| `--all` | 二选一 | 全量历史灌入（`trade_data/daily` + `etf` + `index` 全部文件一次灌完），用户 2026-12-05 拍板采纳 |
| `--full` | 否 | 该日全量重建（默认增量：只 UPSERT 该日及之后的行） |

`<YYYY-MM-DD>` 与 `--all` **互斥**，同时给出退出码 `1`。

**行为**：读 `trade_data/daily/*.csv` → UPSERT 进 `bar` 表；`--all` 时按文件全扫（含 `etf/`、`index/`），`kind` 取目录名。

**期望输出**（2026-12-10 实测基准）：
```
[ingest] full rebuild from 4617 files (daily 4606 / etf 5 / index 6)
[ingest] rows=2907003 inserted, elapsed=82.67s, db=409.3MB
```
**验收**：
- `SELECT COUNT(*) FROM bar` = `2907003`；`WHERE kind='daily'` = `2899963`。**此数每交易日增长（未满 640 根的次新股每日 +3 行），复核时以「落盘文件行数之和 = 表内总数」自证，不背死数**
- `SELECT MIN(trade_date), MAX(trade_date) FROM bar` = **`2023-11-28`** / `2026-12-09`（MIN 来自 002731 停牌股前移窗口，**不是 2024-04-22**）
- **有效截面起点**：`SELECT MIN(trade_date) FROM (SELECT trade_date, COUNT(*) n FROM bar WHERE kind='daily' GROUP BY trade_date HAVING n>=4400)` = `2024-04-22`（**随 640 根窗口滚动**）；`SELECT COUNT(DISTINCT trade_date) FROM bar WHERE kind='daily'` = `735`
- `SELECT COUNT(DISTINCT code) FROM bar WHERE kind='daily'` = `4606`
- 同码不覆盖：取**最新交易日** `2026-12-09`，`kind='index' AND code='000001'` 的 `close_cents` = `363507`（上证指数 3635.07），同码同日 `kind='daily'` = `1208`（平安银行 12.08），两者互不覆盖
- 耗时 `< 180` 秒（12-05 实测 82.67 s 为全量重建；12-10 增量灌 4613 行为 7.00 s）
- 库体积 `< 500 MB`（实测 409.3 MB）
- `bad` 必须为 `0`

> **本轮订正的四处过期值**（原文说 X，实测 Y，已由技术架构师 2026-12-10 W108 提交修正）：`bar` 总数 `2906532` → `2907003`；`daily` `2899492` → `2899963`；`MAX(trade_date)` `2026-12-04` → `2026-12-09`；有效截面起点 `2024-04-17` → `2024-04-22`、`distinct trade_date` `732` → `735`。`同码不覆盖` 那条原文钉在 `2024-04-17`（该日现已滚出窗口、两处均查得 `None`），改钉最新交易日 `2026-12-09`。

**退出码**：`0` 成功 / `3` 源目录为空或文件数为 0 / `2` 解析失败行数 > 0。

---

## 命令 4. `ingest-hub` — data_hub 历史份入档（不重算）

```
python -m stockgroup ingest-hub --from <YYYYMMDD> --to <YYYYMMDD> [--db PATH]
```

**行为**：把 `data_hub/` 下各数据集的历史份**按各自 meta 的 `as_of` 原样入档**，不做任何重算、不回填缺失日；每个缺失的请求日写一条缺口记录（`missing_reason` 取 `no_source` / `not_generated` / `failed`）。

**为什么不复用 `ingest`**：`ingest` 只处理行情（`bar` 表，来路是 `trade_data/daily`）；`data_hub` 的 10 类数据集结构不同、有各自 meta 与 gaps，混在一个命令里会让「缺哪一层」无法定位——12-03 的报告污染就是两层混写造成的。

**期望输出**（区间 20261106~20261204，21 个交易日，实测）：
```
[ingest-hub] universe=21 snapshot=21 moneyflow=21 price_index=21 valuation=19 indicators=19 pct_watchlist=18 pct_local=8 f10=12 lhb=18 policy=6
[ingest-hub] days_all_tables=5 days_core_only=21 gaps_written=47
```
**验收**（实测基准）：
- `valuation_percentile` 的 `SELECT COUNT(DISTINCT as_of)` = **8**（20261123~20261204；缺 20261202、20261203）
- 20261123 之前每个被请求的交易日，缺口表中必须各有一条 `missing_reason='no_source'`
- `days_all_tables` = **5**、`days_core_only` = **21**、`gaps_written` = **47**
- 缺口分布（脚本 `sessions\2026-12-05-0828-全量迁移可行性核查\probe_gaps.py` 实测）：`valuation` 2（20261202/20261203）、`indicators` 2（同两日）、`pct_local` 13、`f10` 9、`pct_watchlist` 3、`lhb` 3、`policy` 15，其余 4 类为 0；合计 **47**
- **`pct_watchlist` 实测 18 天（不是 19）**：缺 20261106、20261109、20261202

**硬约束**：**不许用后一日的分位回填前一日，不许 `fillna(0)`**。这两条不是风格问题，是 12-03「口径换血」事故的同一类错误。

**退出码**：`0` 成功 / `3` 区间内一个数据集文件都没有 / `2` 某数据集 meta 的 `as_of` 与文件名日期不一致。

---

## 命令 5. `check` — 数据层门禁

```
python -m stockgroup check <YYYY-MM-DD> [--json]
```

**行为**：执行现 `check_daily.py`（489 行）全部校验项，输出一行摘要。

**期望输出**（格式沿用现状，`check_daily.py:487`）：
```
SUMMARY as_of=2026-12-04 rows=4606 mismatch=0 gaps=6 FAIL=0
```
> **原写 `gaps=4`，现改为 `gaps=6`，依据**：2026-12-06 在本机实跑现 `check_daily.py`，12-04 得真实输出 `SUMMARY as_of=2026-12-04 rows=4606 mismatch=0 gaps=6 FAIL=0`；同命令跑 12-03 得 `SUMMARY as_of=2026-12-03 rows=4606 mismatch=0 gaps=4 FAIL=20`。FAIL=20 分两类：
> - **16 条是镜像比对**（`latest 已翻到 12-04` 所致，历史复跑必然发生）：6 项 `latest 与当日份不是同一份字节` + 6 项 `meta 不同源`（× 6 个数据集）+ 4 项 `latest md5 不一致`（标的池/收盘快照/资金流/行情索引）。
> - **4 条是真缺档**（与镜像无关）：`indicators_20261203.csv`、`f10_20261203.csv`、`valuation_20261203.csv`、`pct_local_20261203.csv` 在磁盘上**确实不存在**，报 `缺当日份 …（不允许退回 latest）`。这与 `ingest-hub` 实测的 `indicators`/`valuation` 各缺 20261202+20261203、`pct_local` 缺 13 天、`f10` 缺 9 天是同一批缺口，互相印证。
> **结论**：`check` 只能验当日；历史日期复跑必然因镜像 FAIL，且 12-03 另有 4 张表真缺档。**故本契约的期望输出只能以当日实跑为准**（12-03 当日产出时为 `gaps=4 FAIL=0`）。`gaps` 取自 `data_hub/gaps_<d>.json` 的 `count`（`check_daily.py:283-288`），12-04 该文件 `count=6`、`len(gaps)=6`（明细：002731/301139 各 1 条腾讯无该股 + `ALL(4606)` 估值分位 1 条 + Wind 20/60 日 287 只占位 0 共 2 条 + 东财 20/60 日 1 条）。**`gaps` 是当日事实、不参与判定**：判据只有 `FAIL=0` 与 `mismatch=0`（见下「验收」），`gaps` 与 `rows` 一律按当日文件现值，不许当阈值用。
**验收**：`FAIL=0` 且 `mismatch=0`。任一不为 0 → 退出码 `2`。`gaps` 只作记录，**不设上限、不许据此判 FAIL**。

**必须校验的项**（保留全部历史特例，一条不删）：

| 编号 | 项 | 期望 |
|---|---|---|
| 文件存在 | 各数据集当日份存在 | 全部存在（事件/政策可选） |
| 代码不重 | 池内代码唯一 | 重复数 = 0 |
| latest md5 | `_latest` 与当日份 | md5 完全相等 |
| meta as_of | meta 的 as_of | 等于当日 |
| generated_at | meta 生成时间 | 不晚于 CSV mtime |
| 列数契约 | 各表列数 | 等于 `csv-contracts.md` §3.1 所列（**只增不减**，`5.14`） |
| 价对账 | `snapshot.last` vs `price_index.last_close` | 容差 0.5%，**mismatch = 0** |
| 行尾/BOM | 当日份风格一致 | 符合 `bom_manifest.json` |
| gaps 自洽 | meta 自报 vs 文件 | `total_in_file == len(gaps)`（`5.13`） |
| 整列空 | 空列必须在 gaps | 空列未登记即 FAIL（`5.12`） |

**日期参数陷阱**：传紧凑 `20261204` 或带横线 `2026-12-04` 都必须工作。现有脚本 `check_daily.py:17` 只接受紧凑格式，传带横线会被拼成 `2026--1-2-02` 致 FAIL=4 假警报 —— 新 CLI 在入口归一化（规则见**附录 A**），并加一条测试守住。

---

## 命令 6. `trader` — 单个交易员复盘

```
python -m stockgroup trader <trader_id> <YYYY-MM-DD> [--json]
```

| trader_id | 对应 |
|---|---|
| `rightlong` | 右侧长期持有交易员 |
| `leftlong` | 左侧长期持有交易员 |
| `right` | 右侧交易员 |

**行为**：读账户 → 套用止损甲乙丙 → 出复盘四段 → 出次日挂单计划。**不写数据库**（只读复盘），写库需 `--commit`（默认 false，防误操作）。

**期望输出**（JSON 结构，`--json` 时）：

> **⚠ 本节这一块已被实测推翻，暂不作为实现依据（2026-12-10 W108 登记，待拍板）**
>
> 下面这段 JSON 里的金额是**元为单位的浮点小数**（`total_asset: 205173.27`、`profit_cum_pct: 0.025866`），**直接违反附录 D.4「金额必须整数分、严禁浮点」**；且字段名与附录 D.5.2（`total_asset_cents`/`mv_cents`/`pnl_cents`/`pnl_ratio`）、与实现实测（第三套，见下）三者互斥。
>
> 实测 `trader right 2026-12-09 --json` → `exit=0`、stdout 356 B 一行 JSON，键为：
> `trader_id` / `trader` / `as_of` / `total_asset_cents` / `principal_cents` / `profit_cum_cents` / `profit_cum_pct` / `profit_day_cents` / `profit_day_pct` / `cash_cents` / `market_value_cents` / `holdings` / `trades` / `orders` / `candidates` / `candidate_count`
>
> **实现这套（整数分）与 D.4 一致，是三者里唯一合规的**，但比 D.5.2 多出 `trader`/`principal_cents`/`trades`/`candidates`/`candidate_count`、并把 D.5.2 的 `pnl_cents` 拆成 `profit_cum_cents`+`profit_day_cents`、`pnl_ratio` 拆成 `profit_cum_pct`+`profit_day_pct`、`mv_cents` 改名为 `market_value_cents`。
>
> **本架构师不单方择一**（属设计分歧，须开发经理或用户裁定）。裁定前的建议：以实测这套为基准，把本节与 D.5.2 一起改齐。

```json
{
  "trader_id": "rightlong",
  "as_of": "2026-12-04",
  "total_asset": 205173.27,
  "principal": 200000.00,
  "profit_cum": 5173.27,
  "profit_cum_pct": 0.025866,
  "profit_day": -120.00,
  "profit_day_pct": -0.000584,
  "cash": 9265.27,
  "market_value": 195908.00,
  "holdings": [],
  "trades": [],
  "next_plan": []
}
```

**验收（黄金值，2026-12-04 真实；⚠ 无可复现路径，见下方声明，不得作断言）**：

| trader_id | total_asset | cash | profit_cum |
|---|---:|---:|---:|
| `rightlong` | **205173.27** | 9265.27 | 5173.27 |
| `leftlong` | **179620.75** | 811.75 | −20379.25 |
| `right` | **200000.00** | 200000.00 | 0.00 |

> 左长 `profit_cum = −20379.25` 由「已实现 −24257.79 + 浮盈 +3878.54」构成，两个分项都要能单独输出。

> **⚠ 本组黄金值当前无可复现路径，只作为设计稿留存，不得作为任何验收断言（2026-12-10 实测确认）**：仓库内 `data/stockgroup.db` 的 `account` 表只有 3 行空账户（`trader` 列存中文名「右侧长期持有交易员」/「左侧长期持有交易员」/「右侧交易员」，各 `principal_cents=cash_cents=20000000`），`trade` 表 **0 行**、`holding` 表 **0 行**，三个 trader 实跑 `2026-12-09` 全部得 `total_asset_cents=20000000 / profit_cum_cents=0`。上表数字只能核到 `tests/golden/golden_20261204.json` 文件本身（`accounts.rightlong.total_asset_cents=20517327`、`cash_cents=926527`、`profit_cum_cents=517327`、`profit_cum_pct=2.5866`；`leftlong=17962075 / 81175 / −2037925 / −10.1896`；`team.total_asset_cents=58479402`、`cash_cents=21007702`、`market_value_cents=37471700`、`profit_cum_cents=−1520598`、`profit_cum_pct=−2.5343`），**没有任何含交易的库可供重跑复现**。因此：①任何测试或验收不得把这三个数写成断言常量；②要恢复可复现性，必须先补一份含 12-04 成交记录的样本库并随仓库保存。**另注：本表与 §D.5.2 的整数分口径、实现中实际使用的第三套字段口径仍三套并存，本条不择一——待用户拍板，未拍板前以「元/浮点」仅作文档示意，不作判据。**

**二期验收（2026-12-03 选股）**：`rightlong` 候选 **8** 只、`leftlong` **233** 只、`right` 形态池 **1,142**（A0/B13/C890/D239）。

---

## 命令 7. `screen` — 十判据分档

```
python -m stockgroup screen <YYYY-MM-DD> [--json] [--detail-csv PATH]
```

**行为**：两套口径各跑一遍，输出主口径分档 + 对照分档。

**期望输出**：
```
[screen] as_of=2026-12-04 pool=4423
[screen] main  : A=8  B=39  C=40  D=4336  sum=4423 OK
[screen] east  : A=1  B=2   C=3   D=4417  sum=4423 OK
[screen] m1_mode: full=4169 lite=25 none=229
```

**验收**：`A+B+C+D == 可交易池`（`sum` 必须等于 4,423，**不是 4,424**）；两套口径都闭合。

**口径说明（必须打印，不许省）**：主口径 = Wind20 为主 + 东财 20 日兜底 + 停牌 none；对照 = 全东财 20 日。**两套结果不许混用**，跨口径比较必须标「不可比」。

### 7.1 `screen` 落地方案摘要（W64）

> 现状：`stockgroup/screener/` 下只有 `.gitkeep`（实测 `find stockgroup/screener -type f` → 1 个文件、0 行 `.py`），`cmd_screen` 是 `raise NotImplementedError`（`commands.py:362`）。

**实现入口**：`stockgroup/screener/tier.py` 的 `screen(as_of: date, data: DataPort) -> ScreenResult`。`cli/commands.py` 的 `cmd_screen` 只做三件事——取数、调 `screen()`、打印/写 CSV，**不含任何判据算式**（与 `report/` 只吃中间结构同一条分层原则，`plan.md:212`）。

**十判据的分档口径引用**：判据本身逐条照 `spec.md` FR-103 ~ FR-117，分档规则照 FR-114/115/116/117：

- A = `fAll and m_pass == 3 and (P1 or P2)`
- B = `fAll and m_pass >= 2 and pAny`
- C = `fAll and m_pass >= 2`
- D = 其余

`fAll` = F1~F4 全过（FR-103~106）；`m_pass` = M1~M3 过几项（FR-107~110）；`pAny` = P1~P3 任一项（FR-111~113）。**这四条是引用，不是我新定的口径**——原文在 `spec.md:258-261`。

**M1 的三支判定口径引用 Q-05 决议**（`plan.md:335`）：Wind 主 + 东财 20 日兜底 + 停牌 `none`，不加 Wind 当日/5 日列；`caliber` 表基线写 `m1_20d_source = wind_primary_east_fallback`。`m1_mode` 三段（`full`/`lite`/`none`）的计数必须单独打印（本文 `:245`），**且三段不可拼接比较**（跨段数字含义不同，见 `spec.md` NFR 与 12-03 事故）。

**输出落三个文件**：

| 文件 | 内容 | 何时写 |
|---|---|---|
| `data/outputs/<d>/全量明细_<d>.csv` | 十判据逐只明细（每只一行，含 F1~F4/M1~M3/P1~P3 各列与最终档位） | 恒写（`screen` 的一部分，不是 `report` 的附加物） |
| `data/outputs/<d>/screen_<d>.json` | 两套口径的 `{"A","B","C","D","sum"}` + `m1_mode` + `pool` | 恒写（`--json` 与它同源，数值必须一致） |
| `--detail-csv PATH` 指定路径 | 同 `全量明细` 内容的副本 | 仅给了参数时写 |

> **`全量明细_<d>.csv` 归属澄清**：本文命令 8 的 `:260` 把它写进 `report` 的行为里。二者不冲突——**内容由 `screen` 生成并落盘，`report` 只做自证（字节数/行数/md5）不复写**。理由：明细是十判据的产物，`report/` 若自己算一遍就是第二份实现（`plan.md:212` 的禁 import `csv` 硬规则也是这么来的）。`report` 的 `--detail-csv` 语义与本文 `:950` 的 `detail_csv` 字段保持一致。

**预计拆 3 个文件**：

| 文件 | 职责 | 不许做什么 |
|---|---|---|
| `screener/tier.py` | 十判据逐项判定 + 分档 + 两套口径编排（主 / `tier_east`） | 不读 CSV、不写文件（只吃 `DataPort`） |
| `screener/fundamental.py` | F1~F4 四项，含 F2 的 `deduct_q`/`deduct_qoq` 取自 `data_hub/财务/derived`（**不在 `indicators` 的 33 列里**，见 `csv-contracts.md:78` 与 `:87`） | 不判定资金面与技术面 |
| `screener/money_tech.py` | M1~M3（含 `m1_mode` 三支）+ P1~P3 + 涨跌停判定（`Decimal` + `ROUND_HALF_UP`，FR-119） | 不做分档 |

> 拆三个而非一锅的原因：F2 的取数路由（derived 而非 indicators）与 M1 的三支降级是**两个独立易错点**，各自有独立的黄金测试值；混在一个文件里，12-03 那类「口径换血」错误排查时无法一眼定位是基本面错还是资金面错。文件数从 1 变 3 是本次预估，**若实现时发现 `tier.py` 超过 Q-23 的 600 行上限，须先回来改本节再拆**。

---

## 命令 8. `report` — 生成四份产物

```
python -m stockgroup report <YYYY-MM-DD> [--send-mail]
```

**行为**：生成简报 md、微信 txt、邮件 html、全量明细 csv，写入 `data/outputs/<d>/`。

**产物自证**（需求 §5.4）：每个文件输出 `字节数 + 行数 + md5`，且微信 txt 的两处副本 md5 必须一致。

**期望输出**：
```
[report] 复盘简报_20261204.md      50844 B 410 lines md5=xxxxxxxx
[report] 微信待推送_复盘_20261204.txt  xxxx B  xx lines md5=xxxxxxxx
[report] 邮件_20261204.html        xxxxx B xxx lines md5=xxxxxxxx
[report] 全量明细_20261204.csv     xxxxxx B xxxx lines md5=xxxxxxxx
[report] self-check: team-balance=OK funnel=OK copies-md5=OK
```

**验收**：
- 四个文件全部生成，退出码 `0`
- `self-check` 三项全 `OK`
- 简报 md 含十节（`# 一、当日结论` … `## 十、收尾记录与跳过标记`）
- **微信 txt 只含三位交易员每人四项**（资产总额/收益情况/持仓情况/次日交易计划），**不含**九类禁写内容：筛选第一层、七条基本面、指数涨跌、A/B/C/D 分档、十判据、资金面四象限、数据刷新与口径变更、当日逐笔成交明细、相对位置类指标（距 52 周高/低、距颈线、距防线）（用户 2026-12-03 拍板禁写清单）
- **微信 txt 由程序直接出终稿**（用户 2026-12-05 拍板 Q-07，依据 `docs/决策/拍板记录_20261205_需求待确认项.md` §一 Q-07、§三）：`report/wechat.py` 生成的就是最终版，**不再经 IM助理 撰写、Chief 审核，人工传指纹核对一并取消**，改由程序自校验两处副本 md5 一致。**「不做主动推送」继续有效**（用户 2026-11-26 拍板）。

**`--send-mail`**：发信并写 `mail.log`。**发信前必须确认简报已定稿**（`一封定稿` 红线）；发信后在 `mail.log` 记 `时间 / 简报 md5 / html 字节数 / 状态`。

### 8.1 `report` 落地方案摘要（W64）

> 现状：`stockgroup/report/` 下只有 `templates/.gitkeep`（实测 1 个文件、0 行 `.py`），`cmd_report` 是 `raise NotImplementedError`（`commands.py:376`）。

**四份产物、落哪个目录、文件名规则**（目录恒 `data/outputs/<d>/`，`<d>` 为**紧凑** `YYYYMMDD`，与 `data-model.md:15` 一致）：

| # | 产物 | 文件名规则 | 结构契约出处 |
|---|---|---|---|
| 1 | 复盘简报 md | `复盘简报_<YYYYMMDD>.md` | `csv-contracts.md:188`（十节标题逐字） |
| 2 | 微信 txt 终稿 | `微信待推送_复盘_<YYYYMMDD>.txt` | `csv-contracts.md:189`（三交易员每人四项，九类禁写） |
| 3 | 邮件 html | `邮件_<YYYYMMDD>.html` | `csv-contracts.md:190` |
| 4 | 全量明细 csv | `全量明细_<YYYYMMDD>.csv` | `csv-contracts.md:191`；**内容由 `screen` 产出，见 §7.1** |

**文件名里的日期为什么用紧凑格式**：`data-model.md:15` 的目录树与 `csv-contracts.md:193` 引用的实测文件名 `复盘简报_最新.md` 同属一套既有约定（`data/outputs/20261204/复盘简报_20261204.md`）。改成长横线就是与既有产物不同名，`_latest` 镜像与 md5 自证全部对不上。

**`report` 不允许自己算数**：`plan.md:212` 硬规则——`grep -n "import sqlite3\|import csv" stockgroup/report/` 必须为空。四份产物要的数全部由上游（`screen`/`traders`/`account`）算好放进 `report/model.py` 的中间结构，模板只渲染（`plan.md:197`）。

**预计拆 4 个文件 + 1 个模板目录**（沿用 `plan.md:162-167` 已规划的分工，不新增结构）：

| 文件 | 职责 |
|---|---|
| `report/model.py` | 中间结构：报告要的每个数先算在这里，全部整数分/明确类型 |
| `report/brief.py` | 简报 md 十节渲染 |
| `report/wechat.py` | 微信 txt 终稿（字段白名单 = Q-07 代码化：只三交易员四人四项，多一个字算违约） |
| `report/mail.py` | 邮件 html 生成 + `mail.log` |
| `report/templates/` | 只渲染，不含算式、不含常量 |

---

## 命令 9. `run` — 跑完一整天

```
python -m stockgroup run <YYYY-MM-DD> [--send-mail] [--force]
```

> **2026-12-08（W64）本节重写**：原编排里没有 `collect`（实测 `awk 'NR>=284 && NR<=320' contracts/cli-contracts.md | grep -c collect` 改前 = `0`），而用户 2026-12-08 拍板 UI 首页「启动复盘」按钮要「从数据采集开始一次跑完」（宪章 v1.2 第 1 条第 2 款，`.specify/memory/constitution.md:70`）。故本节把 `collect` 编入 `run`，并新增**进度文件契约**（§9.1，UI 唯一进度来源）。

**阶段编排（新，2026-12-08）**：

```
lock → 采集行情(collect) → 数据门禁(check) → 选股(screen)
     → 交易员决策(traders ×3 并行) → 全轮校验(gates) → 报告(report)
     → 邮件(mail，仅 --send-mail) → skip flag
```

**7 个阶段逐项（阶段名逐字照抄，UI 进度条直接用它当步骤名）**：

| # | 阶段名 | 对应能力 | 成功判据 | 失败退出码 |
|---|---|---|---|---|
| 0 | （不是阶段）取锁 | `data/outputs/<d>/.lock`，`O_CREAT\|O_EXCL` | 取到锁 | 取不到 → `2`（见下「取锁失败」） |
| 1 | **采集行情** | 等价命令 12 `collect`（`fetch.collect_all` + `store.ingest_since`） | `fail == 0` 且落盘只数 = 池内只数；`bar` 有该日行 | `1` 参数错 / `2` 抓取有失败 / `3` 源不可用 |
| 2 | **数据门禁** | 等价命令 5 `check`（含原「builder 校验」的 `FAIL == 0` 断言，FR-127） | `FAIL == 0` 且 `mismatch == 0` | `2` 门禁失败 / `3` 数据集缺当日份 |
| 3 | **选股** | 等价命令 7 `screen`（主口径 + `tier_east` 两套） | 两套口径 `A+B+C+D == 可交易池` | `2` 分档不闭合 |
| 4 | **交易员决策** | 等价命令 6 `trader` ×3（`rightlong`/`leftlong`/`right`，并行） | 三份 `trader_<id>_<d>.json` 全部产出且四等式平 | `2` 四等式不平 |
| 5 | **全轮校验** | `pipeline/gates.py`：四式、漏斗闭合、止损计数、禁买期、附件指纹 | 六项全过（FR-155） | `2` 任一不过 |
| 6 | **报告** | 等价命令 8 `report`（不含发信） | 四份产物齐全且 `self-check` 三项 `OK` | `2` self-check 不过 |
| 7 | **邮件** | 命令 8 的 `--send-mail` 段 | 实发成功且 `mail.log` 有记录 | `2` 未实发 |
| — | （不是阶段）写 skip flag | `data/tmp/skip_daily_<d>.flag` | — | 写失败不改退出码，只记 stderr |

> **阶段 7「邮件」在没给 `--send-mail` 时记为 `SKIP`**，不是失败。UI 上这一步显示为灰色「已跳过（未要求发信）」。

**`ingest` 阶段已从 `run` 中删除 —— 明确结论与理由**：

原编排有 `ingest`，新编排**没有**，且这不是漏写：

1. `collect` 契约（命令 12 行为第 6 条，本文 `:412`）自己写死了「直连 SQLite 把刚落的盘灌进 `bar` 表，**不需要再跑第二段 `ingest`**」；实测实现同此——`commands.py` 的 `cmd_collect` 在 `_source_root(out_dir)` 上下文里调 `store.ingest_since(conn, stat.first_day)`（`stockgroup/cli/commands.py:466-467`）。所以 `collect` 成功即 `bar` 已就绪。
2. **保留 `ingest` 会重复灌库**：同一天全池 4,617 文件两遍 UPSERT，按库内实测口径一遍 82.67 s（`ingest`）/ 914.58 s 级（`collect` 含抓数），重复段白占 25 分钟预算的 5% 以上，且 `rows_inserted` 两次都非 0，幂等断言（B-03）失去判别力。
3. **两段灌库之间出错会造混合态**：`collect` 灌的是 `data/collect/`，`ingest` 灌的是 `trade_data/`（两个不同源根，见下一条），两段都写 `bar` 会让「哪只票的行来自哪个源」无法定位——这正是 12-03 两层混写事故的同类风险。
4. **`ingest` 命令本身保留，不删**：`ingest --all`（全量历史回灌）与补灌仍是独立运维入口，只是不进 `run`。

**第二个矛盾（本派工单未提，我实测发现）—— 必须写清，不许含糊**：

`collect` 的落盘根与 `check` 的校验对象**不是同一份数据**：

| 环节 | 数据根 | 证据 |
|---|---|---|
| `collect` 落盘 | 本仓库 `data/collect/`（`--out` 缺省值） | `stockgroup/config.py:64` `COLLECT_OUT_DIR: Path = DATA_DIR / "collect"` |
| `collect` 灌库时的源根 | 同上（临时改写常量） | `commands.py:466` `with _source_root(out_dir):`；`:552` 起 `_source_root` 说明「临时把 K 线源目录指向 root」 |
| `check` 校验对象 | 外部 `D:\AI文档\BOT\groups\股票投资组\` 下的 `trade_data/` 与 `data_hub/` | `stockgroup/config.py:54` `TRADE_DATA_DIR`、`:57` `DATA_HUB_DIR`；`stockgroup/data/csvio.py:83` `return config.TRADE_DATA_DIR / kind` |

**结论（写进编排，不含糊）**：`run` 的 **`bar` 由阶段 1「采集行情」产出**，`run` 的 **`check` 校验的是外部派生层（`trade_data/` + `data_hub/`），不校验阶段 1 刚采的那份**。因此：

- 「启动复盘」按钮覆盖的是**行情层采集 + 全部计算与产出**，**不包含派生层（`data_hub` 十类数据集）的构建**——派生层归数据整理员产出，本程序对 `D:\AI文档\BOT` 一个字节都不写（宪章与 P-01）。
- 若某日 `data_hub` 当日份未由数据整理员产出，`run` 会在阶段 2 以 `3` 退出，`run_progress.json` 的 `error.code` 记 `data_missing`。UI 此时应显示「派生层未就绪，请先让数据整理员出数」，**不得**把它显示成程序故障。

**待经理确认（未编号，编号由经理统一分配；我不自行开号）**：

1. **「从数据采集开始」是否应含派生层**：现结论是「不含，派生层仍靠外部产出」。若要求真一键到底，则必须新增派生层构建能力（`data_hub` 十类数据集的程序化生成），那是全新功能面、远超本契约范围，须用户单独拍板。
2. **是否要 `run` 把 `check` 指向本仓库 `data/collect/`**：技术上可行（`_source_root()` 已是现成机制），但会让「并行期以旧产出为准」（P-03，7 天并行）失效，且在派生层仍是外部产出的前提下毫无意义——因为 `check` 验的是派生层不是行情层。我按「不指向」写，若要改须重新拍板。
3. **按钮触发的 `run` 没有 `--send-mail`，会写 skip flag 吗**：原语义是「全部完成 **且** 邮件实发（若 `--send-mail`）才写」，即未给 `--send-mail` 时只看「全部完成」。按此，按钮跑过一次后当日再点会被跳过标记挡住，UI 需显示「当日已完成」而不是「什么都没发生」。是否要按钮触发的 run 不写 flag，请经理定。

**取锁失败（`lock`）的处置 —— 与进度文件强相关，缺一即错**：

- 取锁失败时**一个字节都不写**：不写 `run_progress.json`、不写 `FAILED.json`。理由：进度文件是**当日唯一**的进度视图，第二个进程若在取锁前先写一版 `RUNNING`，会把正在跑的那份覆盖成「刚启动、零阶段」，UI 上表现为进度条突然归零——比不显示更坏。
- 只在 stderr 打持锁 PID 与取锁时间，退出码 `2`。
- 进度一律以**持锁进程**写的那份为准；UI 判「是否正在运行」用 `.lock` 存在 + 进度文件 `overall_status == "RUNNING"` **两个条件同时成立**，缺一个都不算在跑。

**行为要点（原有四条语义一字不动，只补第 1 条的目录前置）**：
- **先取 `data/outputs/<d>/.lock`**（`O_CREAT|O_EXCL`），已存在则拒绝并报持锁 PID/时间。取锁前须 `mkdir(parents=True, exist_ok=True)` 建出 `data/outputs/<d>/`——否则首个 run 会因目录不存在而取不到锁。
- 任一阶段 `GateFailure` → 立即停，写 `FAILED.json`，**下游一个都不跑**。
- `--force` 只跳过 `skip_daily_<d>.flag` 检查，**不跳过任何门禁**。
- 全部完成且邮件实发（若 `--send-mail`）才写 `tmp/skip_daily_<d>.flag`。

### 9.1 进度文件契约（UI 唯一进度来源）

**落点**：`data/outputs/<YYYYMMDD>/run_progress.json`（`<YYYYMMDD>` 为**紧凑**格式，与 `data-model.md:15` 的 `└── 20261204/` 一致，**不是** `2026-12-04`）。

**为什么是文件而不是 stdout 或接口**：CLI 是单进程、无服务、无端口（`plan.md:46`），stdout 打到管道里 UI 读不到；SQLite 里没有「进度」这种事实（`bar` 行数既不反映阶段也不反映完成度）。一个 JSON 文件是唯一同时满足「CLI 能写、UI 能读、零第三方依赖、可跨进程」的载体。

**三条硬规则**：

1. **UI 只读 `run_progress.json`，不得直接读 SQLite 判断进度**。理由不只是「库里没有进度」——UI 直连库会与 CLI 的写事务互斥（`data/db.py` 统一 `BEGIN IMMEDIATE` + `timeout 5000`），UI 若高频查询会拖慢灌库段甚至撞 `database is locked`。
2. **文件不存在 = 「未运行」**。UI 不得显示为失败、不得凭 SQLite 状态猜测。
3. **原子替换**：写同目录 `run_progress.json.tmp` 全文后 `os.replace()` 覆盖。UTF-8 **无 BOM**，`json.dumps(..., ensure_ascii=False, indent=2)`（这是人读文件、不是管道，可以 pretty print；与附录 D.1「一行 JSON、不 pretty」是**两回事**，D.1 只管 `--json` 的 stdout）。

**字段（下表为必备全集，多给字段不算违约，少一个即违约）**：

| 字段 | 类型 | 含义 |
|---|---|---|
| `as_of` | string | 跑批日，`YYYY-MM-DD` |
| `tz` | string | 恒 `"UTC"`。显式写出来，避免「这到底是本地时间还是 UTC」的猜测 |
| `pid` | int | 写这份文件的进程 PID；配合 `.lock` 判活 |
| `started_at` | string | 本次 run 开始时刻，UTC TEXT `YYYY-MM-DD HH:MM:SS`（规范 1.6 时间口径） |
| `updated_at` | string | 本次写入时刻，同上格式。**每阶段开始时与结束时各更新一次**，其余时刻不变 |
| `finished_at` | string\|null | 全部阶段结束时刻；未结束为 `null` |
| `current_stage` | string\|null | 当正在跑的阶段名（必须是上表 7 个阶段名之一）；未开始或已结束为 `null` |
| `overall_status` | string | 枚举 `NOT_STARTED`/`RUNNING`/`SUCCESS`/`FAILED`，取值见下 |
| `exit_code` | int\|null | 已结束填真实退出码；运行中为 `null` |
| `error` | object\|null | 失败时 `{"stage": "数据门禁", "code": "gate_failure", "message": "FAIL=3 mismatch=0"}`；否则 `null` |
| `stages` | array | **开跑前一次性预置 7 项，全部 `PENDING`**（UI 才能算百分比分母），逐项推进 |
| `stages[].name` | string | 阶段名，逐字取 7 个之中 |
| `stages[].status` | string | 枚举 `PENDING`/`RUNNING`/`OK`/`FAIL`/`SKIP` |
| `stages[].started_at` | string\|null | 该阶段开始时刻，UTC TEXT；未开始 `null` |
| `stages[].finished_at` | string\|null | 该阶段结束时刻；未结束 `null` |
| `stages[].elapsed_sec` | float\|null | 该阶段耗时，1 位小数；未结束 `null` |
| `stages[].message` | string | 该阶段结果摘要。`OK` 填关键计数（如 `stocks=4606 fail=0`），`FAIL` 填失败原因，`SKIP` 填跳过理由，`PENDING`/`RUNNING` 填当前动作（如 `抓全池日K 4606 只`） |

**状态枚举为什么用英文大写、为什么复用 `OK`/`FAIL`/`SKIP`**：本文附录 D.5 命令 9 的 `stages[].status` 早已定为 `"OK"/"FAIL"/"SKIP"`（本文 `:701`），换成中文就是**同一件事两套词汇**，UI 与后端各写一套必然对不上。故沿用三个已有值，只**新增** `PENDING`、`RUNNING` 两个。三个旧值语义不变。

**`overall_status` 判定（一一对应，不许自造组合）**：

| 值 | 何时写 | UI 表现 |
|---|---|---|
| `NOT_STARTED` | **不写**（文件不存在即此态） | 「未运行」 |
| `RUNNING` | 取锁成功后**立刻**写第一版（此时 `current_stage="采集行情"`、该项 `RUNNING`、其余 `PENDING`） | 进度条 + 当前阶段名 + 该阶段 `message` |
| `SUCCESS` | 全部阶段 `OK` 或 `SKIP`，写 `finished_at`/`exit_code=0` | 「已完成 hh:mm:ss」 |
| `FAILED` | 任一阶段 `FAIL`，写 `finished_at`/`exit_code`/`error` | 「失败于「数据门禁」：FAIL=3」+ 重试按钮 |

**第一版必须写在 `collect` 之前**：`collect` 一段实测 514 s ~ 914.58 s（本文 `:434`、`:507`），占 25 分钟窗口的一半以上。若等 `collect` 跑完才第一次写进度，UI 会在这 8~15 分钟里一直显示「未运行」，用户会以为按钮没生效、然后反复点。

**UI 侧的读取规则（写进契约，让 UI 与后端只有一套判据）**：

- 轮询间隔 **1 秒**；只读，不写、不删、不改。
- 「疑似中断」：`overall_status == "RUNNING"` 且 `updated_at` 距今 **> 1800 秒**（30 分钟，大于 25 分钟窗口）→ UI 显示「疑似中断（超 30 分钟无更新）」。此时**不得**把文件改成 `FAILED`、不得删 `.lock`、不得自动重跑，只提示用户去看终端。
- `finished_at` 与 `exit_code` 只信文件，不自行推算。

**完整样例（真实结构，无省略）**：

```json
{
  "as_of": "2026-12-04",
  "tz": "UTC",
  "pid": 12345,
  "started_at": "2026-12-04 11:30:00",
  "updated_at": "2026-12-04 11:47:12",
  "finished_at": "2026-12-04 11:47:12",
  "current_stage": null,
  "overall_status": "SUCCESS",
  "exit_code": 0,
  "error": null,
  "stages": [
    {
      "name": "采集行情",
      "status": "OK",
      "started_at": "2026-12-04 11:30:00",
      "finished_at": "2026-12-04 11:45:15",
      "elapsed_sec": 914.6,
      "message": "stocks=4606 etf=5 index=6 fail=0 rows=2906532"
    },
    {
      "name": "数据门禁",
      "status": "OK",
      "started_at": "2026-12-04 11:45:15",
      "finished_at": "2026-12-04 11:45:38",
      "elapsed_sec": 23.1,
      "message": "rows=4606 mismatch=0 gaps=6 FAIL=0"
    },
    {
      "name": "选股",
      "status": "OK",
      "started_at": "2026-12-04 11:45:38",
      "finished_at": "2026-12-04 11:46:20",
      "elapsed_sec": 42.4,
      "message": "main A=8 B=39 C=40 D=4336 sum=4423 OK; east A=1 B=2 C=3 D=4417 sum=4423 OK"
    },
    {
      "name": "交易员决策",
      "status": "OK",
      "started_at": "2026-12-04 11:46:20",
      "finished_at": "2026-12-04 11:46:52",
      "elapsed_sec": 32.0,
      "message": "rightlong leftlong right all balanced"
    },
    {
      "name": "全轮校验",
      "status": "OK",
      "started_at": "2026-12-04 11:46:52",
      "finished_at": "2026-12-04 11:46:55",
      "elapsed_sec": 3.2,
      "message": "4 equations balanced, funnel closed"
    },
    {
      "name": "报告",
      "status": "OK",
      "started_at": "2026-12-04 11:46:55",
      "finished_at": "2026-12-04 11:47:03",
      "elapsed_sec": 8.4,
      "message": "4 files, self-check team-balance=OK funnel=OK copies-md5=OK"
    },
    {
      "name": "邮件",
      "status": "SKIP",
      "started_at": null,
      "finished_at": null,
      "elapsed_sec": null,
      "message": "未给 --send-mail，跳过发信"
    }
  ]
}
```

**失败样例（`数据门禁` 挂在 stage 2，下游三项记 `PENDING` 而非 `SKIP`）**：

```json
{
  "as_of": "2026-12-04",
  "tz": "UTC",
  "pid": 12345,
  "started_at": "2026-12-04 11:30:00",
  "updated_at": "2026-12-04 11:45:40",
  "finished_at": "2026-12-04 11:45:40",
  "current_stage": null,
  "overall_status": "FAILED",
  "exit_code": 2,
  "error": {
    "stage": "数据门禁",
    "code": "gate_failure",
    "message": "FAIL=3 mismatch=0"
  },
  "stages": [
    {
      "name": "采集行情",
      "status": "OK",
      "started_at": "2026-12-04 11:30:00",
      "finished_at": "2026-12-04 11:45:15",
      "elapsed_sec": 914.6,
      "message": "stocks=4606 etf=5 index=6 fail=0 rows=2906532"
    },
    {
      "name": "数据门禁",
      "status": "FAIL",
      "started_at": "2026-12-04 11:45:15",
      "finished_at": "2026-12-04 11:45:40",
      "elapsed_sec": 24.8,
      "message": "FAIL=3 mismatch=0（下游未跑）"
    },
    {
      "name": "选股",
      "status": "PENDING",
      "started_at": null,
      "finished_at": null,
      "elapsed_sec": null,
      "message": "未开始（上游失败，不跑）"
    },
    {
      "name": "交易员决策",
      "status": "PENDING",
      "started_at": null,
      "finished_at": null,
      "elapsed_sec": null,
      "message": "未开始（上游失败，不跑）"
    },
    {
      "name": "全轮校验",
      "status": "PENDING",
      "started_at": null,
      "finished_at": null,
      "elapsed_sec": null,
      "message": "未开始（上游失败，不跑）"
    },
    {
      "name": "报告",
      "status": "PENDING",
      "started_at": null,
      "finished_at": null,
      "elapsed_sec": null,
      "message": "未开始（上游失败，不跑）"
    },
    {
      "name": "邮件",
      "status": "PENDING",
      "started_at": null,
      "finished_at": null,
      "elapsed_sec": null,
      "message": "未开始（上游失败，不跑）"
    }
  ]
}
```

> **下游为什么记 `PENDING` 而不是 `SKIP`**：`SKIP` 在本契约里只有一个含义——「这一步按参数要求本就不该跑」（如未给 `--send-mail` 的邮件段）。上游失败导致下游不跑不是「本就不该跑」，用 `SKIP` 会让 UI 显示成「正常跳过」，掩盖了失败。**这条不许为了让 UI 好看而改。**

**退出码**：`run` 不新造退出码，一律透传失败阶段的码（`1`/`2`/`3`，语义见附录 B）。全部成功为 `0`。

**期望输出**：
```
[run] 2026-12-04 lock acquired pid=12345
[run] 采集行情     OK  stocks=4606 etf=5 index=6 fail=0
[run] 数据门禁     OK  mismatch=0 FAIL=0
[run] 选股         OK  main A=8 B=39 C=40 D=4336 sum=4423
[run] 交易员决策   OK  rightlong leftlong right
[run] 全轮校验     OK  4 equations balanced, funnel closed
[run] 报告         OK  4 files
[run] 邮件         SKIP（未给 --send-mail）
[run] skip flag written
[run] total elapsed 1032s
```

**验收**：退出码 `0`，`total elapsed < 1500s`（25 分钟，需求 §5.2 窗口）；`data/outputs/<d>/run_progress.json` 存在且 `overall_status == "SUCCESS"`、`stages` 长度为 `7`、`finished_at` 非 `null`。

> 上面成败两个样例里的 `elapsed_sec`（914.6 / 23.1 / 42.4 / …）**是据实测耗量取值的示意数，不是判据**：`collect` 段取自 W35 全量真跑 914.58 s（本文 `:434`），其余各段**尚无实测**（`screen`/`report`/`gates` 均未实现，见 D.7）。判据只有「`total < 1500s`」一条。

---

## 命令 10. `caliber-diff` — 口径对比

```
python -m stockgroup caliber-diff <d1> <d2>
```

**行为**：逐项比对两个日期的 `caliber` 表版本（同日已有多行时按 `effective_date <= 该日` 取每项最新一行），**逐项**判定可比性，任一可比项不一致即整体标 `NOT COMPARABLE`。**不许整日一刀切**——某一项一致不代表全部可比。

**必须比对的六个 `item`**（`data-model.md` §2.7 的六行，`004_建口径表.sql` 以 `INSERT OR IGNORE` 落库）：

| `item` | 首个 `effective_date` | 可比性影响 |
|---|---|---|
| `snapshot_price_cols` | `2026-12-04` | 跨该日**价格列与量能列不可比**（价格来自 Wind、成交额/换手/量比来自腾讯） |
| `leftlong_time_stop` | `2026-12-05` | 跨该日**左长离场判定不可比**，不得据 60 日规则的历史差异判 FAIL |
| `wechat_final_writer` | `2026-12-05` | 只影响产物形态，不影响数值可比性 |
| `pct_watchlist_cap` | `2026-12-05` | 只影响名单断言，不影响数值可比性 |
| `valuation_table_set` | `2026-12-05` | 只影响契约校验范围，不影响数值可比性 |
| `migration_segment_policy` | `2026-12-05` | 只影响回放区间口径 |

**期望输出（20261203 vs 20261204，必测用例——恰在换源当日）**：
```
[caliber-diff] 2026-12-03 vs 2026-12-04
[caliber-diff] items_compared=6 changed=1
[caliber-diff] CHANGED(2026-12-04): snapshot_price_cols 'tencent_all' -> 'wind_first_5cols_tencent_rest'
[caliber-diff] SCOPE: 快照价格列(last/prev_close/open/high/low) 与 amount/turnover_rate/vol_ratio/float_mv/pb 不同源
[caliber-diff] RESULT: NOT COMPARABLE — 仅限价格列与量能列；筛选结论可比但须并列标注「快照已换源」
```
退出码 `2`。

**期望输出（口径不同时）**：
```
[caliber-diff] 2026-11-30 vs 2026-12-01
[caliber-diff] items_compared=6 changed=1
[caliber-diff] CHANGED: m1_20d_source 'east_only' -> 'wind_primary_east_fallback'
[caliber-diff] RESULT: NOT COMPARABLE — 拒绝输出对比表
[caliber-diff] 影响: 12-01 A=18 只中仅 2 只留存, 新进 12 只（需求 §7 实测漂移）
```
退出码 `2`。

> ⚠️ **`m1_20d_source` 是历史漂移行，不在上面六个「2026-12-05 拍板项」里**：它属于需求 §7 表里「已经真实发生过」的四次口径漂移（11-30 `east_full` / 12-01 `east_degraded_1497` / 12-02 `east_degraded_1108` / 12-03 `wind_primary_east_fallback`），`data-model.md` §2.7 已把它列为「另须补的三行历史漂移」。`004_建口径表.sql` 必须把这四行一并 `INSERT OR IGNORE` 落库，否则上面这条示例输出跑不出来。**取值规则**：`caliber-diff d1 d2` 对每个 `item` 取「`effective_date <= 该日` 的最新一行」作为该日有效口径——不许假设表里只有一行。

**期望输出（口径相同时）**：退出码 `0`，输出 A/B/C/D 变化表与标的进出明细。

---

## 命令 11. `bench` — 性能与迁移边界自证

```
python -m stockgroup bench
```

**验收**（上组数字为 2026-12-05 实测基准；**边界数值已随数据增长过期，见下方注**）：

```
[bench] ingest 4617 files (daily 4606 / etf 5 / index 6) 2906532 rows 82.67s db=409.2MB -> PASS (< 180s, < 500MB)
[bench] date_range MIN=2023-11-28 MAX=2026-12-04 effective_section_start=2024-04-17 daily_codes=4606 -> PASS
[bench] sparse_tail days=92 rows=4349 max_codes_per_day=726 full_section days=640 min_codes_per_day=4425 -> PASS（12-04 口径）
[bench] same_code_check kind=index code=000001 close=307138 | kind=daily close=845 -> PASS (未覆盖)
[bench] last_day_close rows=4602 -> PASS
[bench] query bar(kind,code) 250 rows 0.0004s -> PASS
[bench] query cross-section latest 0.0244s -> PASS (< 2s)
[bench] valuation_percentile distinct_as_of=8 -> PASS (20261123..20261204)
```

> **⚠ 上组数字中凡涉及「日期边界与行数」的已过期（2026-12-10 实测，`bench` 本身仍是 `NotImplementedError` 故无法出新的期望输出，只登记不重写）**：现库 `SELECT COUNT(*) FROM bar` = `2907003`（原 `2906532`）、`MAX(trade_date)` = `2026-12-09`（原 `2026-12-04`）、有效截面起点 = `2024-04-22`（原 `2024-04-17`）、`COUNT(DISTINCT trade_date)` = `735`（原 `732`）。同理 `same_code_check` 的 `307138`/`845` 已滚出窗口，最新交易日 `2026-12-09` 的对应值是 `363507`/`1208`。**这些是「数据随时间走」的自然过期，不是 `bench` 实现的 bug**；`bench` 落地时必须改为「从当前库现算再判线」，不许把上组数字写成断言常量。**未实测项：`bench` 的实际输出（命令未实现），故本回执不给出新的期望输出块。**
>
> **`sparse_tail days=92` 与 §D.7 的 `735` 不矛盾，已复算确认（2026-12-10，两个库分别实测）**：两个口径的稀疏段**不相等、不可互替**，必须分列——
>
> | 库 / 口径 | `distinct trade_date` | 密集日（>726） | 稀疏日（≤726） | 稀疏段行和 | 稀疏段 max |
> |---|---:|---|---|---:|---:|
> | `data/w34_full.db`（**12-04 口径**，即上组数字的出处） | `732` | 640 天（min `4425` / max `4603`） | **92 天** | **`4349`** | **`726`** |
> | `data/stockgroup.db`（**现库**，MAX=`2026-12-09`） | `735` | 640 天（min `4425` / max `4603`） | **95 天** | **`4356`** | **`725`** |
> | `data/stockgroup.db` 截到 `≤ 2026-12-04` | `732` | **637 天** | **95 天** | **`4356`** | **`725`** |
>
> （口径：`kind='daily'`、按 `COUNT(*)` 分组。不分 kind 全表统计时密集段是 min `4436` / max `4614`，两套数各差 11 只，来自 `etf 5 + index 6`；`min_codes_per_day` 只能取 daily 口径。）
>
> **`92` 与 `95` 各是各的数**：`92` 是 `w34_full` 的稀疏日数（也恰好等于 `732 − 640`）；`95` 是现库的稀疏日数（也恰好等于 `735 − 640`）。**「两种口径稀疏日都是 95 天」的说法作废**——那是把现库的 `732` 与 12-04 库的 `640` 混算出来的。已在该行行内加「（12-04 口径）」标注。
>
> **最易踩的坑：现库截到 12-04 时 `distinct − 640` 仍是 `92`，但稀疏日仍是 `95` 天**。这不是数据错：现库有 3 天（`2024-04-17` / `2024-04-18` / `2024-04-19`，daily 各 `450` / `570` / `725` 行）是稀疏日，而在 `w34_full` 里这 3 天各 `4447` 行、属密集日——所以现库截到 12-04 的密集日只有 **637** 天，`637 + 95 = 732`，`732 − 640 = 92` 只是算术巧合，**不代表稀疏日是 92**。故 `days` 只能由「该库全量 `distinct − 640`」得出，且必须与该库自己的稀疏日数分别核对，不能跨库互算。本节末尾「早期 92 天」的表述指 `w34_full` 这一列。

任一项超线或边界不符 → 退出码 `2`。

**为什么 `bench` 要连迁移边界一起验**：全量迁移后的边界值（`MIN`=2023-11-28 但只有 1 只、**有效截面起点（随窗口滚动，2026-12-10 为 2024-04-22）**、daily 码数 4606、最新日 4602 行、分位 8 天）是**历史回放的所有日期计算的前提**。只测性能不测边界，就会出现「跑得很快但回放区间是错的」——那比跑得慢危险得多。`same_code_check` 是为了证明 `kind` 列真的生效、指数没被个股覆盖；`sparse_tail` 那一行是为了证明早期 92 天没被当成全池截面。

---

## 命令 12. `collect` — 行情层程序化采集（抓数 + 落盘 + 入库）

```
python -m stockgroup collect <YYYY-MM-DD> [--workers N] [--out DIR] [--db PATH] [--json]
```

| 参数 | 必填 | 含义 |
|---|---|---|
| `<YYYY-MM-DD>` | 是 | **仅回显，不参与取数**（2026-12-10 实测订正，见 D.7）。也接受紧凑格式 `YYYYMMDD`（内部归一化，见附录 A）；非法日期在解析阶段退 `1`，这是该参数唯一的作用。**落盘截面与 `as_of` 恒为接口最新交易日，与命令行给的是哪一天无关**——给过去日期不回补历史，给未来日期不报错也不改截面 |
| `--workers N` | 否 | 并发数，缺省 `16`，允许范围 **2~32**；越界按参数错误处理，退出码 `1`（用户 2026-12-06 拍板 P-04） |
| `--out DIR` | 否 | 落盘根目录，缺省 `data/collect/`；**路径落在只读区 `D:\AI文档\BOT` 之内任何位置时拒绝并退 `1`**（用户 2026-12-06 拍板 P-01：`D:\AI文档\BOT` 整根由数据侧独占写入，不只是 `trade_data/`）。判定见 `_reject_readonly_out`（`stockgroup/cli/commands.py:683`）：两侧 `realpath` + `normcase` 后比「相等或前缀」，故 `D:\AI文档\BOT` 根自身、`…\trade_data`、其任意子目录、`..` 穿越、`.` 混写**一律拒**（2026-12-10 实测六种写法全 `exit=1`） |
| `--db PATH` | 否 | 目标库路径，缺省 `data/stockgroup.db`；库未初始化（缺 `bar` 表）时退 `3` |
| `--json` | 否 | 输出一行 JSON（形态见附录 D） |

**行为**（一段命令跑完原脚本三段取数 + 一段灌库）：

1. 读标的池（universe），落 `universe.csv`；
2. 腾讯 `web.ifzq.gtimg.cn/appstock/app/newfqkline/get` 抓全池前复权日K（qfq、640 根上限），落 `daily/<code>.csv`；
3. 同法抓 ETF 五只 → `etf/`、指数六只 → `index/`；
4. 快照五列纯价格（`last`/`prev_close`/`open`/`high`/`low`）走 Wind 首发，Wind 五列任一为空整只退腾讯 `qt.gtimg.cn`，`name`/`vol`/`amplitude` 三列恒由腾讯承担；合成 `quotes_latest.csv`；
5. 写 `meta.json`（字段与 `trade_data/meta.json` 同形，见 `csv-contracts.md` §3.4），**这是 P-03 新旧对账的落点**（用户 2026-12-06 拍板：并行 7 天，7 天内以旧产出为准，故本命令产出的每个数字都必须能与旧 meta 逐项对账）；
6. 直连 SQLite 把刚落的盘灌进 `bar` 表（`kind` 取目录名），**不需要再跑第二段 `ingest`**；
7. 同码冲突必须靠前缀分开，互不串值。**实测冲突集合**（`stockgroup/data/fetch.py:121` 的 `COLLIDE` 与 `:132` 的 `INDEX_CODES`）：个股侧的 `000001`/`000905`/`000852`/`000688` 四只登记在 `COLLIDE` 走 `sz` 前缀；指数侧六只（`000001`/`000300`/`000852`/`000905`/`399001`/`399006`）走 `INDEX_TX` 前缀（`000001`/`000300`/`000905`/`000852` 为 `sh`，`399001`/`399006` 为 `sz`）。**两侧真正重叠的只有三只**：`000001`、`000905`、`000852`；`000688` 只在个股侧（科创50 不在指数六只里，因复盘与筛选范围不含科创板）。~~原文说「同码四只…与指数同码」~~ —— `000688` 并不在指数清单内，已由本回执（技术架构师 2026-12-10 W108）订正措辞。


**落盘目录结构**（缺省 `data/collect/`）：

```
data/collect/
├── daily/<code>.csv          全池日K（4,606 只）
├── etf/<code>.csv            ETF（5 只）
├── index/<code>.csv          指数（6 只）
├── universe.csv              本次使用的标的池
├── quotes_latest.csv         当日快照九列
└── meta.json                 口径与数字登记（可与 trade_data/meta.json 逐项对账）
```

**K 线 CSV 表头**必须与 `trade_data/daily/*.csv` 完全一致：`date,open,high,low,close,vol`（六列，真值在 `stockgroup/data/csvio.py:53` 的 `KLINE_COLUMNS` 与 `:267` 的表头逐字校验）。~~原文写 `day,open,close,high,low,vol`~~ —— 原文说列名是 `day` 且 `close` 在 `high` 之前，实测 `daily`/`etf`/`index` 三类目录下首行全部是 `date,open,high,low,close,vol`，列名与顺序都不同；且原句自称「必须与 `trade_data/daily/*.csv` 完全一致」，与它自己给的列名自相矛盾。已由本回执（技术架构师 2026-12-10 W108）提交修正。灌库走的正是同一个 `store` 解析器，故表头写错会让解析器直接拒收整份文件。快照表头固定 `code,name,last,prev_close,open,high,low,vol,amplitude`（需求 §3.1 A-05）。

**期望输出（文本模式，取自 2026-12-10 W108 全量真跑，`tmp/w108/run2`）**：

```
[collect] as_of=2026-12-09 stocks=4606 etf=5 index=6 fail=0
[collect] snapshot wind=4602 tencent=4 suspended=4 gaps=0
[collect] rows=2907003 inserted, elapsed=430.59s, db=409.3MB, out=tmp\w108\run2
```

> ~~原期望输出取自 W35（`docs/开发/_回执_20261206_W35.md:26-28`）：`as_of=2026-12-04`、`wind=4152 tencent=454`、`rows=2906532 inserted, elapsed=914.58s`~~ —— 原文说那是 12-04 沪深全量，实测该组数字已有两处过期：①`wind/tencent` 快照分流比例随时段限流变化（12-06 为 `4152/454`，12-10 为 `4602/4`），不是判据 ②`rows` 的 `2906532` 已过期（见 B-01）。已由本回执（技术架构师 2026-12-10 W108）提交修正。
>
> 上例的 `elapsed` / `db` / `out` 是**那一次运行的实测值**，不是判据——耗时随时段与限流波动（同一实现另有一次 452.3s、一次 598s 级、一次 914.58s），库体积随 WAL 状态上下 0.1MB。**只有 `stocks/etf/index/fail/suspended.count/suspended.codes/gaps.count/rows_inserted` 这些计数是判据**，见下表 A-01~B-05；`wind_got`/`tencent_fallback` 只是当日限流分流的记录，**不作判据**（原文 `:769` 把 `wind/tencent` 也列为判据，与它自己「耗时随时段与限流波动」的理由矛盾——分流比例同理）。
>
> 文本模式的三行结果写 **stdout**（与 `init`/`account init`/`ingest` 一致，人读结果就是命令结果）；过程日志、限流重试、失败明细一律写 **stderr**。`--json` 时 stdout **只有一行 JSON**，一个字节的过程日志都不许混进来。~~原文：当前实现把这三行写到了 stderr（`commands.py:490/495/500` 三处 `file=sys.stderr`），与本节不符~~ —— 原文说三行走 stderr，实测三行全在 stdout、stderr `0 B`（含 `--json` 与文本两种模式），这三处 `file=sys.stderr` 已不存在（现为 `stockgroup/cli/commands.py:666/670/674`，均无该参数）。已由 软件开发师 提交 `9d25603`（W103）修正。

**验收**（判据全部可命令复现，对应需求单 §3.1/§3.2/§3.3）：

| 编号 | 判据 | 复核命令 |
|---|---|---|
| A-01 | `stocks=4606`、`etf=5`、`index=6`，退出码 `0` | `python -m stockgroup collect 2026-12-09 --json` |
| A-02 | `fail` 为真实失败数，不许填 0 掩盖；`fail > 0` 时退出码 `2` | 同上，`json.loads(...)["fail"]` |
| A-03 | 同码不串值：`daily/000001.csv` 末根 `close` ≠ `index/000001.csv` 末根 `close`；`000905`、`000852` 的 daily 与 index 同样互不相同 | 读两个 CSV 末行比对 |
| A-04 | 每只 CSV 行数 **≤ 640 且 ≥ 30** | `wc -l data/collect/daily/*.csv` |
| A-05 | `quotes_latest.csv` 表头九列齐全，行数 = 取到的只数 + 1（含表头） | `head -1 data/collect/quotes_latest.csv` |
| B-01 | 只跑 `collect`，`bar` 总行数 = `2907003`。**此数每交易日增长，不是固定常数**，复核时应「落盘文件行数之和 = 表内总数」自证 | `SELECT COUNT(*) FROM bar` |
| B-02 | 分类型：`daily` `2899963` / `etf` `3200` / `index` `3840`；且 `etf=5×640`、`index=6×640` 恒成立（ETF/指数不随日增长） | `SELECT kind,COUNT(*) FROM bar GROUP BY kind` |
| B-03 | 幂等：同一天连跑两次，`bar` 行数不变（`rows_inserted` 可为非 0） | 跑两次后重数 |
| B-04 | 金额整数分：取库内该只最新交易日末根，`close_cents` = CSV `close`×100 取整 | `SELECT close_cents FROM bar WHERE kind='daily' AND code='000001' ORDER BY trade_date DESC LIMIT 1` |
| B-05 | 落盘与入库一致：同一只票 CSV 末根 `close` 换算成分 = 库内 `close_cents` | 两处各取一次 |
| C-01 | `--json` 的 stdout 能被 `json.loads()` 直接解析，不含中文进程日志 | `python -m stockgroup collect 2026-12-09 --json \| python -c "import json,sys;json.load(sys.stdin)"` |

> **A-03 的 `000688` 已从判据里删掉**：原文要求「`000905`/`000852`/`000688` 互不相同」，但 `index/` 目录只有六只（`000001`/`000300`/`000852`/`000905`/`399001`/`399006`），**不含 `000688`**，无从比对；`csv-contracts.md:58` 的指数清单同样不含它。这是原文把「个股与指数同码冲突」的四只（`000001`/`000905`/`000852`/`000688`，见上文行为第 7 条）与「指数六只」混为一谈。已由本回执（技术架构师 2026-12-10 W108）提交修正。
>
> **B-04 原文的黄金值已不可复现，故改写为口径判据**：原文钉死「`000001` 在 `2024-04-17` 的 `close_cents` = `845`」。实测该行已查不到——640 根滚动窗口随取数日整体后移（12-06 落盘首根 `2024-04-17`，12-10 落盘首根 `2024-04-22`），`2024-04-17` 已滚出窗口，`SELECT … WHERE trade_date='2024-04-17'` 返回 `None`。现改为「取最新末根验算」的**口径**判据，不再依赖会滚动的日期。已由本回执（技术架构师 2026-12-10 W108）提交修正。
>
> **B-01/B-02 原文数字已过期**：原文说 `2906532` / `daily 2899492`，实测 `2907003` / `daily 2899963`（差 471 行，来自次新股补齐与新股入池）。已由本回执（技术架构师 2026-12-10 W108）提交修正，并加注「此数随交易日增长、须自证而非背死数」。


> **`rows_inserted` 不等于 `bar` 总行数**：前者是本次实际写入（含 UPSERT 更新）的行数，后者是表内总数。同一天重跑时 `rows_inserted` 可以非 0 而总数不变（B-03 幂等）。

**退出码**：`0` 全部成功 / `1` 参数错（`--workers` 越界、`--out` 落在只读区 `D:\AI文档\BOT` 内任何位置、日期非法）/ `2` 抓取有失败（`fail > 0`）/ `3` 源不可用或目标库未初始化。

> **与附录 B 的关系**：`collect` 的 `2` 是「抓取有失败」、`3` 是「源不可用」，与附录 B 的「数据在但不对 / 数据没到」同构；`collect` 不返回「门禁失败」语义的 `2`——它不做门禁判定，只抓数。

**不做的事**（边界，出自需求单 §4，防止实现膨胀）：

- 不注册定时任务、不写调度器（用户 2026-12-06 拍板 P-05：19:30 仍由 Chief 派发）；
- 不写只读区 `D:\AI文档\BOT` 下任何位置（含 `groups\股票投资组\trade_data\`），一个文件都不写（P-01；`--out` 守卫口径见上文参数表）；
- 不按 `data_hub` 派生层做事（排在灰度第二环）；
- 不换抓数源、不改复权口径、不缩池；
- 不因为 `trade_data` 已有同日数据就跳过——并行期两套各跑各的（`research.md` / 需求单 P-03）。

---

## 附录 A 日期参数统一规则（全命令适用）

**必须同时接受两种格式并在入口归一化**：
- 紧凑 `20261204`
- 带横线 `2026-12-04`

归一化到内部统一的 `date` 对象。**这是硬契约**，因为现有 `check_daily.py` 只认紧凑格式，而人会自然打带横线的，误用会造出 `2026--1-2-02` 这种路径（真实发生过，导致 FAIL=4 假警报）。

**测试**：`tests/unit/test_cli_dates.py` 断言 `parse_date('20261204') == parse_date('2026-12-04')`，且非法输入（`2026-13-01`、`202612`）抛 `UsageError`。

---

## 附录 B 退出码约定（全命令适用）

| 码 | 含义 | 触发 |
|---:|---|---|
| `0` | 成功 | 全部门禁通过 |
| `1` | 用法错误 | 参数非法、日期格式错、未知子命令 |
| `2` | **门禁失败** | 任一断言不过（mismatch≠0、FAIL≠0、四式不平、漏斗不闭合、md5 不等） |
| `3` | 数据缺失 | 所需数据集不存在或 as_of 落后 |

**`2` 与 `3` 必须可区分**：`2` 是「数据在但不对」，`3` 是「数据没到」。混用会让流水线无法判断该重跑抓数还是该报警。

各命令正文的「**退出码**」一行只列该命令实际会返回的子集，语义一律以上表为准。

> **`4` 只在 `--json` 下存在**（附录 D.2）：未预期异常统一为 `internal_error` / 退 `4`。文本模式**不新增 `4`**，保持 `main()` 现有行为（异常冒泡）。要不要文本模式也加 `4` 属新增行为，登记待开发经理裁定。

---

## 附录 C 待确认

> 全局总表见 `../README.md` §3（含「卡住哪个模块 / 是否阻塞开工 / 归属谁定」）。

- `trader` 默认不写库（只读复盘），是否可接受？还是要求复盘即入库？（Q-14）
- `run` 的 25 分钟上限是否需要更严（现 collector 实测 514s 已占 8.6 分钟）？（Q-15）
- ~~`ingest` 需要 `--all` 全量历史灌入与 `ingest-hub` 子命令吗？~~ → **已定**：用户 2026-12-05 拍板「历史数据全量迁移」，两个入口均采纳，见命令 3 与命令 4。
- **`ingest-hub` 与 `ingest` 是否该合并成一个 `ingest --layer bar|hub|all`**：现方案分成两条命令（命令 3、命令 4），理由是两层数据结构与门禁不同（行情 vs 10 类数据集），合并会重演 12-03 两层混写。该决策作出时尚只有 9 条命令，加上后来补入的 `init` 与 `account init`、以及 2026-12-06 补入的 `collect` 后**当前契约共 12 条命令**（见文首命令清单）。（Q-26）
- **文本模式要不要也加退出码 `4`（未预期异常）**：附录 D 已把 `internal_error` / `4` 定义为**仅 `--json` 下**的兜底；文本模式保持现有行为（未捕获异常冒泡打栈）。两条路各有利弊——统一加 `4` 可让 shell 侧也区分「程序崩了」与「数据不对」，但会改现有 `main()` 行为、影响已写的 4 条退出码断言。（Q-34）

---

## 附录 D `--json` 输出契约（全命令适用）

> **本附录的由来**：本文 `:4` 从第一稿就写了「`--json` 输出机器可读」，但 `stockgroup/cli/commands.py` 里 `grep json` 只命中 `import json` 与 `collect` 一处，其余命令的 `--json` 是**空壳**——`parser.py:108` 注册了 `dest=json_output`，却没有命令读取它；`ingest 2026-12-04 --json` 实测仍打两行中文文本（2026-12-06 本机复现，输出 `[ingest] incremental since 2026-12-04, from 4617 files` / `[ingest] rows=4613 inserted, elapsed=3.41s, db=0.7MB`）。用户 2026-12-06 拍板接口形式 B「CLI 子命令 + 真正实现 `--json`」，故补本节把字段名、类型、成功/失败两种形态定下来。**契约承诺了但没兑现，属契约缺陷第 5 条**（测试工程师 W31 审计）。

### D.1 通用形态（四条硬约束）

1. **`--json` 时 stdout 只有一行 JSON**，且整行可被 `json.loads()` 直接解析。除这一行外 stdout 不许有任何输出——中文过程日志、进度行、警告一律改写 **stderr**。理由：调用方（数据收集员、其他 Bot）拿到的是管道，混一行中文就解析失败。
2. **不加 `--json` 时行为不变**：stdout 打人读文本（现有期望输出逐字保留），stderr 打过程日志。**不许因为加 JSON 就改文本模式的格式**，否则现有验收条目全部失效。
3. **一行 JSON，不做 pretty print、不折行**（`json.dumps(payload, ensure_ascii=False)`，无 `indent`）。中文不转义成 `\uXXXX`，保证采集员肉眼可读。
4. **`--json` 不许影响退出码**。加不加 `--json`，同一情形退出码必须相同。

### D.2 成功与失败两种形态

**成功**（退出码 `0`）：

```json
{"ok": true, "as_of": "2026-12-04", "...": "该命令自有的字段，见 D.5"}
```

- `ok`：**必有**，布尔，恒 `true`。
- 其余字段按 D.5 该命令的字段表给出。

**失败**（退出码非 `0`）：

```json
{"ok": false, "code": "data_missing", "message": "行情源目录不存在：D:\\AI文档\\BOT\\groups\\股票投资组\\trade_data", "exit_code": 3}
```

- `ok`：**必有**，布尔，恒 `false`。
- `code`：**必有**，机器可判定的稳定标识，只取下表值（**不许自由发挥**）。
- `message`：**必有**，给人看的中文原因，可直接用现有异常消息原文。
- `exit_code`：**必有**，整数，与进程退出码**逐字相等**（见 D.3 的冗余要求）。
- 失败时**已经算出的事实字段照带**（如 `collect` 抓了一半失败，除四个必备键外仍给 `stocks`/`fail`/`out_dir`），但**不许用默认值伪装成成功**（`fail` 不许填 0 掩盖）。

`code` 全集与退出码的对应（**封闭集合，加值必须改本表**）：

| `code` | 退出码 | 触发 | 对应异常/来源 |
|---|---:|---|---|
| `usage_error` | `1` | 参数非法、日期格式错、未知子命令、`--workers` 越界、`--out` 落在只读区 `D:\AI文档\BOT` 内任何位置 | `UsageError` |
| `not_implemented` | `1` | 子命令尚未实现 | `NotImplementedError` |
| `gate_failure` | `2` | 门禁断言不过（mismatch≠0、FAIL≠0、四式不平、漏斗不闭合、md5 不等） | `GateFailure` |
| `migration_error` | `2` | 迁移脚本执行失败、既有表结构与契约不符 | `db.MigrationError` |
| `fetch_failed` | `2` | **仅 `collect`**：抓取有失败（`fail > 0`） | `collect` 返回 `2` |
| `data_missing` | `3` | 所需数据集不存在、`as_of` 落后、库未初始化 | `DataMissingError` |
| `source_unavailable` | `3` | **仅 `collect`**：源不可用（腾讯整体取不到） | `collect` 返回 `3` |
| `internal_error` | `4` | 未预期异常（兜底） | 任何未捕获异常 |

> **`internal_error` 为什么是 `4` 而不是复用 `2`**：`2` 在附录 B 里的语义是「数据在但不对」，未预期异常不是数据问题，混进 `2` 会让流水线把它当成可重试的数据错误而反复重跑。`4` 在现有 0/1/2/3 之外**新增**，只由 `--json` 的兜底分支使用；**不加 `--json` 时不新增 `4`**（文本模式保持 `main()` 现有行为不变）。
>
> **此条是契约新增，非既有实现**：`stockgroup/cli/__init__.py` 的 `main()` 目前只把 `UsageError`→1、`MigrationError`/`GateFailure`→2、`DataMissingError`→3、`NotImplementedError`→1，未捕获异常直接冒泡。文本模式要不要也加 `4` 不在本附录范围，登记为待裁定项（见附录 C 末条）。

### D.3 退出码与 JSON 的关系

**同一条信息不许只放在一个地方**——机器既可能只读退出码（shell `&&`），也可能只读 stdout（解析 JSON）。因此：

| 规则 | 说明 |
|---|---|
| **JSON 带 `exit_code`** | 失败形态的 `exit_code` 与进程退出码**必须相等**，不等即实现错 |
| **退出码非 0 时必有 JSON** | 只要带了 `--json`，任何退出路径都要输出失败形态 JSON，**不许只退码不打 JSON** |
| **`ok` 与退出码同向** | `ok: true` ⟺ 退出码 `0`；`ok: false` ⟺ 退出码非 `0` |
| **门禁失败也带明细** | `gate_failure` 允许额外带 `details` 数组（每项一条断言失败记录）；字段名 `details` 已定，**元素内部结构待该命令实现时定稿** |

> **argparse 阶段的失败怎么出 JSON**：`--json` 是子命令级选项，参数错（如 `--workers 1`）时 argparse 会先失败、走不到 handler。实现须在解析前预扫 `sys.argv` 有无 `--json`，有则以失败形态输出 JSON 再退 `1`。**这条不许省**——否则 `--json` 最需要它的场景（参数错）恰恰给不出机器可读结果。

### D.4 字段类型约定（全命令通用，违反即实现错）

| 类别 | 约定 | 例 |
|---|---|---|
| 日期 | `YYYY-MM-DD` 字符串，不用 `Date` 对象序列化、不用紧凑 `YYYYMMDD` | `"2026-12-04"` |
| 金额 | **整数分**，字段名以 `_cents` 结尾，类型 `int`；**严禁浮点**（`2051.73` 一律不许出现） | `"principal_cents": 20000000` |
| 时间戳 | 本地时间 ISO 8601 带偏移，形如 `2026-12-06T21:46:18+08:00`（固定 `+08:00`，不用 `Z`） | `"generated_at": "2026-12-06T21:46:18+08:00"` |
| 计数 | 整数，不加千分位、不字符串化 | `"stocks": 4606` |
| 比率/耗时 | 浮点允许，保留 1~4 位小数；**只用于非金额** | `"elapsed_sec": 598.3` |
| 布尔 | `true`/`false`，不用 `"true"`/`"1"`/`1` | `"ok": true` |
| 缺失 | `null`，不用空字符串或 `0` 占位（`0` 是真实数字，与「没有」不可混） | `"detail_csv": null` |
| 路径 | Windows 原生反斜杠字符串，不转正斜杠（下游要直接 `open()`） | `"out_dir": "data\\collect"` |
| 代码列表 | 字符串数组，6 位纯数字字符串，不带交易所前缀 | `["002717", "002731"]` |
| 字段名 | `snake_case` 英文，与现有 `stockgroup` 命名一致，**不加中文键** | `rows_inserted` |

> **时间戳格式与 `meta.json` 的差异是有意为之**：`collect` 落盘的 `meta.json` 里 `generated_at` 保持 `YYYY-MM-DD HH:MM:SS` 老形态，因为 P-03 要求它能与 `trade_data/meta.json` **逐项对账**、采集员 7 项回执也按老形态写熟了；而 JSON stdout 里的 `generated_at` 按本表用 ISO+08:00。**两者不是同一字段的两种写法，是两个不同面的字段**：`meta.json` 是跨系统对账用，JSON 是程序消费用。~~原文：当前实现两处共用 `_now_text()`/`_utc_like_now()` 得同一形态，与本契约不符，须改~~ —— 实测已分开：`meta.generated_at` = `"2026-12-10 06:59:38"`（老形态，正确），JSON `generated_at` = `"2026-12-10T07:01:32+08:00"`（ISO+08:00，正确）。两者不仅是格式不同、**时刻也不同**（JSON 的在灌库后生成，比 meta 晚约 2 分钟），符合「两个不同面的字段」。该差距已由 软件开发师 `9d25603`（W103）消除，本条由本回执（技术架构师 2026-12-10 W108）提交修正。

### D.5 各命令字段表

#### D.5.1 已实现的 5 条（`--json` 开关已注册但 `init`/`account init`/`ingest` 三条尚未生效，下表按现有文本输出逐项映射，**已定稿，可直接实现**）

> 「已实现」的口径是本机实测：`init` / `account init` / `ingest` / `collect` / `trader` 五条有实体代码且能跑通；其余 **7** 条一律 `raise NotImplementedError`（`stockgroup/cli/commands.py:326/340/368/382/396/410/424`，对应 `ingest-hub`/`check`/`screen`/`report`/`run`/`caliber-diff`/`bench`）。~~原文说「其余 8 条一律 NotImplementedError（`commands.py:319/333/…`）」~~ —— 原文说 8 条未实现，实测是 **7** 条（`cmd_trader :343` 转调 `trader_run.run_trader`，已实现）。下表字段**全部来自现有输出与现有 `Stat` 数据类**，没有一个是凭空设计的。已由本回执（技术架构师 2026-12-10 W108）提交修正。

**命令 1 `init`**（现输出 `init db=tmp\w108\t1.db schema_version=6 tables=8`；此数由 `max(version)` 数出，加 006 迁移后自动变 6，不是写字面量。~~原文写 `schema_version=5`「2026-12-07 加 005 迁移后自动变 5」~~ —— 实测 6，已由本回执技术架构师 2026-12-10 W108 提交修正）

| 字段 | 类型 | 含义 | 取值来源 |
|---|---|---|---|
| `db` | string | 库路径（Win 反斜杠） | `--db` 或 `config.DB_PATH` |
| `schema_version` | int | `SELECT coalesce(max(version),0)` | `schema_version` 表 |
| `tables` | int | 用户表数，由 `sqlite_master` 数出，**不写字面量** | `db.count_user_tables()` |
| `existing` | bool | `true` = 幂等命中（现 `(existing, verified)` 分支） | 本次是否实际执行迁移 |

**命令 2 `account init`**（现输出 `account init date=2026-10-19 created=0 (rightlong, leftlong, right) principal=200000`）

| 字段 | 类型 | 含义 | 取值来源 |
|---|---|---|---|
| `date` | string | 建账日期 `YYYY-MM-DD` | 归一化后的位置参数 |
| `created` | int | **本次实际新增**行数（非账户总数） | `INSERT OR IGNORE` 的 `rowcount` 累加 |
| `accounts` | string[] | 三个账户 id | `config.ACCOUNT_IDS` |
| `principal_cents` | int | 每户本金，整数分 | `config.PRINCIPAL_CENTS` |

> 文本模式打 `principal=200000`（元），JSON 给 `principal_cents=20000000`（分）。**不是不一致**：文本给人看，JSON 按 D.4 金额必须整数分。

**命令 3 `ingest`**（现输出 `[ingest] incremental since 2026-12-04, from 4617 files` / `[ingest] rows=4613 inserted, elapsed=3.41s, db=0.7MB`）

| 字段 | 类型 | 含义 | 取值来源 |
|---|---|---|---|
| `mode` | string | `"incremental"` / `"rebuild"` / `"all"` | `--full` / `--all` |
| `as_of` | string\|null | 目标日；`--all` 时为 `null` | 位置参数 |
| `files` | int | 扫描到的 K 线文件总数 | `IngestStat.files` |
| `daily_files` / `etf_files` / `index_files` | int | 分类型文件数 | `IngestStat` 同名字段 |
| `rows` | int | 成功写入（含更新）行数 | `IngestStat.rows` |
| `bad` | int | 解析失败被跳过的行数；`> 0` 时 `ok:false`、退出码 `2` | `IngestStat.bad` |
| `elapsed_sec` | float | 灌库耗时（秒） | `time.monotonic()` 差 |
| `db_size_mb` | float | 库体积 MB，1 位小数 | 库文件字节数 |

#### D.5.2 未实现的 7 条（`(未实现)` —— 以下字段**待该命令实现时定稿**）

> 这 **7** 条（`ingest-hub` / `check` / `screen` / `report` / `run` / `caliber-diff` / `bench`）当前一律 `raise NotImplementedError`。~~原写「8 条」，已实测订正为 7 条——`trader` 已实现，见本小节命令 6~~。下表**只给已能确定的字段名与语义**；标 `(未实现)` 表示字段集可能随实现增补。**凡标注「待实现时定稿」的，实现前必须先回来改本节，不许先写代码再倒填文档。**

**命令 4 `ingest-hub`**（未实现）

| 字段 | 类型 | 含义 |
|---|---|---|
| `date_from` / `date_to` | string | 区间端点 `YYYY-MM-DD` |
| `datasets` | object | 数据集名 → 当日份数（10 类，键名见 `data-model.md` §3） |
| `days_all_tables` | int | 全表齐的日数（实测基准 5） |
| `days_core_only` | int | 仅核心表齐的日数（实测基准 21） |
| `gaps_written` | int | 写入的缺口记录数（实测基准 47） |

> `datasets` 的具体键名与 `gaps` 元素结构**待实现时定稿**（依赖 `data_hub` 十类数据集的最终命名）。

**命令 5 `check`**（未实现）

| 字段 | 类型 | 含义 |
|---|---|---|
| `as_of` | string | 校验日 |
| `rows` | int | 全池只数（`check_daily.py:398` 取 `len(universe)` = 4606） |
| `mismatch` | int | 不一致项数，判据 `= 0` |
| `gaps` | int | 当日缺口数，**不设上限**（当日事实非阈值） |
| `fail` | int | FAIL 项数，判据 `= 0` |
| `details` | array | 每项一条失败/缺口记录（元素结构**待实现时定稿**） |

**命令 6 `trader`**（**已实现** —— 2026-12-10 实测订正，原文标「未实现」）

> **实测字段集与下表不一致，本节待拍板后重写**：`trader right 2026-12-09 --json` 实测输出键为 `trader_id` / `trader` / `as_of` / `total_asset_cents` / `principal_cents` / `profit_cum_cents` / `profit_cum_pct` / `profit_day_cents` / `profit_day_pct` / `cash_cents` / `market_value_cents` / `holdings` / `trades` / `orders` / `candidates` / `candidate_count`。与下表差异：`mv_cents` → `market_value_cents`；`pnl_cents` 拆成 `profit_cum_cents` + `profit_day_cents`；`pnl_ratio` 拆成 `profit_cum_pct` + `profit_day_pct`；新增 `trader`/`principal_cents`/`trades`/`candidates`/`candidate_count`。**必须整数分（D.4）这一点实现是正确的。**

| 字段 | 类型 | 含义 |
|---|---|---|
| `trader_id` | string | `rightlong` / `leftlong` / `right` |
| `as_of` | string | 复盘日 |
| `total_asset_cents` | int | 总资产，整数分 |
| `cash_cents` | int | 可用资金，整数分 |
| `mv_cents` | int | 持仓市值，整数分 |
| `pnl_cents` | int | 累计盈亏，整数分（负数带符号） |
| `pnl_ratio` | float | 收益率（小数，非百分数） |
| `holdings` / `orders` | array | 持仓、次日挂单（元素结构**待实现时定稿**） |

**命令 7 `screen`**（未实现）

| 字段 | 类型 | 含义 |
|---|---|---|
| `as_of` | string | 筛选日 |
| `pool` | int | 可交易池只数（实测基准 4423） |
| `main` / `east` | object | 两套口径各自 `{"A","B","C","D","sum"}`，均为 int |
| `m1_mode` | object | `{"full","lite","none"}`，均为 int |
| `detail_csv` | string\|null | `--detail-csv` 产物路径 |

> 两套口径**不许合并成一个字段**（合并即重演跨口径混用）。`sum` 必须等于 `pool`（4423，不是 4424）。

**命令 8 `report`**（未实现）

| 字段 | 类型 | 含义 |
|---|---|---|
| `as_of` | string | 报告日 |
| `outputs` | array | 每项 `{"name","path","bytes","lines","md5"}`，四份产物 |
| `self_check` | object | `{"team_balance","funnel","copies_md5"}`，取值 `"OK"` 或失败原因 |
| `mail` | object\|null | `{"sent":bool,"log":"mail.log 路径","brief_md5":...}`；未 `--send-mail` 时 `null` |
| `skip_flag` | string\|null | 写了 flag 给路径，未写给 `null`（`skip_flag: NOT WRITTEN (mail pending)` 的机器版） |

**命令 9 `run`**（未实现）

| 字段 | 类型 | 含义 |
|---|---|---|
| `as_of` | string | 跑批日 |
| `stages` | array | 每阶段 `{"name","status","elapsed_sec"[,"detail"]}`，`status` 取 `"OK"`/`"FAIL"`/`"SKIP"`（**与 `run_progress.json` 同一套枚举**，见 §9.1；`PENDING`/`RUNNING` 只出现在进度文件里，不会出现在 `--json` 结果里——`--json` 是跑完之后的一次性结果） |
| `stages[].name` | string | **逐字取 §9.1 的 7 个阶段名**：`采集行情`/`数据门禁`/`选股`/`交易员决策`/`全轮校验`/`报告`/`邮件` |
| `total_elapsed_sec` | float | 总耗时，判据 `< 1500` |
| `failed_json` | string\|null | 失败时 `FAILED.json` 路径 |
| `progress_json` | string | `run_progress.json` 路径（恒非 null，成功后它就在那儿） |

**命令 10 `caliber-diff`**（未实现）

| 字段 | 类型 | 含义 |
|---|---|---|
| `date_left` / `date_right` | string | 两个对比日 |
| `items_compared` | int | 比对项数（现 6） |
| `changed` | int | 有变化的项数 |
| `comparable` | bool | 整体是否可比；`false` ⟺ 退出码 `2` |
| `items` | array | 每项 `{"item","left","right","comparable"}`；元素内部结构**待实现时定稿** |

**命令 11 `bench`**（未实现）

| 字段 | 类型 | 含义 |
|---|---|---|
| `checks` | array | 每项 `{"name","pass":bool,"detail":{...}}`，8 项 |
| `db_size_mb` | float | 库体积 |
| `ingest_sec` | float | 灌库耗时，判据 `< 180` |

> `bench` 的 8 项检查名与阈值**已定**（见命令 11 正文），但 `detail` 的键**待实现时定稿**——`bench` 输出的是多维边界值（`MIN`/`MAX`/`sparse_tail` 五元组等），硬套统一键会把信息压掉。

#### D.5.3 命令 12 `collect`（**已定稿**，软件开发师正按此实现）

成功形态字段（`ok: true` 之外）：

| 字段 | 类型 | 含义 | 与文本输出 / `meta.json` 的对应 |
|---|---|---|---|
| `as_of` | string | **实际落盘截面日**，`YYYY-MM-DD`（**不是**命令行给的日期） | 文本 `as_of=`；meta `as_of` |
| `generated_at` | string | 生成时刻，ISO 8601 带 `+08:00` | meta `generated_at`（**meta 内保持老形态**，见 D.4） |
| `elapsed_sec` | float | 端到端总耗时（**从库校验之后**起算：抓数 + 落盘 + 灌库），1 位小数 | 文本 `elapsed=`；meta **同名但口径不同**（见下条） |
| `fetch_sec` | float | 仅 `fetch.collect_all` 段耗时（**不含灌库，也不含 meta 内 `write_meta_json` 的收尾**），1 位小数 | meta 无 |
| `stocks` | int | 落盘个股只数（期望 `4606`） | 文本 / meta `stocks` |
| `etf` | int | 落盘 ETF 只数（期望 `5`） | 文本 / meta `etf` |
| `index` | int | 落盘指数只数（期望 `6`） | 文本 / meta `index` |
| `fail` | int | 抓取失败只数（个股+ETF+指数合计），**如实上报** | 文本 / meta `fail` |
| `wind_got` | int | 快照走 Wind 五列成功的只数 | 文本 `wind=`；meta `snapshot.wind_got` |
| `tencent_fallback` | int | 快照退腾讯的只数 | 文本 `tencent=`；meta `snapshot.tencent_fallback` |
| `suspended` | object | `{"count": int, "codes": string[]}`，**只数与代码列表两个字段，不混成一个字符串** | 文本 `suspended=`（现打 `len()`）；meta `snapshot.suspended_codes`（只有列表） |
| `gaps` | object | 同形态 `{"count","codes"}`：快照完全取不到的代码 | meta `snapshot.gaps`（只有列表） |
| `rows_inserted` | int | **本次实际写入**（含 UPSERT 更新）行数，**≠ `bar` 总行数** | 文本 `rows=`；meta 无 |
| `bad_rows` | int | 灌库时解析失败被跳过的行数；`> 0` 时 `ok:false`、退出码 `2` | meta 无 |
| `files` | int | 落盘文件总数（`stocks+etf+index`，期望 `4617`） | meta `files` |
| `first_day` / `last_day` | string | 全池最早 / 最新交易日 | meta 同名 |
| `db` | string | 目标库路径 | 文本 `db=` |
| `db_size_mb` | float | 库体积 MB，**1 位小数**（`round(x, 1)`，不是「文本侧 `:.1f` 格式化」） | 文本 `db=...MB`；meta 无 |
| `out_dir` | string | 落盘根目录 | 文本 `out=`；meta 无 |

> **`suspended` 为什么必须是对象**：只数可以从 `codes` 求 `len()`，反过来不行；而采集员回执要同时报「停牌 4 只」和「分别是哪 4 只」（12-04 实为 `002717`/`002731`/`301139`/`603213`）。一个字符串塞不下两种事实，硬塞成 `"4:002717,002731"` 就没人能可靠解析了。
>
> **`rows_inserted` 与 `bar` 总数必须分开两个字段**：B-03 幂等要求同一天连跑两次行数不变，但 `rows_inserted` 两次都非 0（UPSERT 更新也算写入）；只有一个字段会让「幂等」与「真的没写」无法区分。
>
> **`fetch_sec` 与 `elapsed_sec` 都留**：7 天并行期要拿两套采集的耗时逐段对账（P-03），只给总耗时分不清是抓数慢了还是灌库慢了。

**三个耗时口径的边界（2026-12-10 实测同一轮 RUN1，必须写死，否则会被当成矛盾去「修」）**：

| 数 | 起止点 | 含灌库 | 含 meta 收尾 | RUN1 实测 |
|---|---|---|:-:|---:|
| `--json` 的 `elapsed_sec` | `stockgroup/cli/commands.py:588` 起（**库校验之后**）→ `:613` 灌库结束 | 是 | 否 | `452.3` |
| `--json` 的 `fetch_sec` | `:588` – `:590`，仅 `fetch.collect_all` | 否 | 否 | `365.2` |
| `meta.json` 的 `elapsed_sec` | `stockgroup/data/fetch.py:543` 起 → `:587` 传入，仅抓数+落盘 | 否 | 否 | `338.4` |

> **这三个数互不相等是设计如此，不是 bug**：`--json elapsed_sec` 是「库校验之后到灌完库」的端到端墙钟，其中灌库段不在 `fetch_sec` 里，也不在 `meta.elapsed_sec` 里；`meta.elapsed_sec` 又只覆盖 `collect_all` 内部、不含 `write_meta_json`。
>
> **26.8 s 的差额已解释（2026-12-10 实测，原「无法解释」的记录作废）**：`fetch_sec − meta.elapsed_sec = 365.2 − 338.4 = 26.8 s`，而两者之间唯一被 `fetch_sec` 包住、`meta.elapsed_sec` 没包住的可见工作，正是 `write_meta_json` 内的 `compute_validate`（`stockgroup/data/fetch_io.py:367`，由 `:361` 调用）。**它冷跑一次就是 ~27 s，不是 0.5 s**——`0.5–0.6 s` 是**热缓存**读数，早先把热读数当成常态，才误判出「26 s 无法解释」。实测（每次在全新副本上跑，`last_day='2026-12-09'`，4,606 只 / 132.5 MB）：
>
> | 场景 | `compute_validate` 耗时 |
> |---|---:|
> | 冷（首次访问这批文件） | **27.844 / 28.141 / 27.218 s** |
> | 紧接第二次（热，命中 OS 文件缓存） | **0.531 / 0.516 s** |
> | 真实 `collect_all` 流程内打点（冷） | **28.688 s**（同轮 `collect_all 全程 − meta.elapsed_sec = 29.369 s`） |
>
> **机制**：`compute_validate` 逐只 `open()` 4,606 个 CSV。成本几乎全落在 **`open()` 这一步**，不在读多少字节：冷跑「开而不读」= 27.218 s，「只读尾部 8KB」= 27.031 s，「读全文」= 28.297 s，三者同量级；而冷跑全量 `os.stat` 仅 0.109 s。按文件个数线性（同一档内：500 只 2.968 s≈5.94 ms/只、1,500 只 8.766 s≈5.84 ms/只，约 6 ms/只；第二次降到约 0.1 ms/只）。**但单只成本按文件大小分两档，跳变点在 `8192 B`**（2026-12-10 复测，每组 500–600 个全新文件、只 `open` 不读字节、两轮复现）：单文件 **≤ 8192 B** 约 **0.5 ms/只**（`4096 B`=0.66/0.69、`8191 B`=0.50/0.47、`8192 B`=0.50/0.47），**≥ 8193 B** 约 **5 ms/只**（`8193 B`=4.97/5.19、`8300 B`=5.59/5.25、`16384 B`=5.47、`28308 B`=4.95），**跳约 10 倍**；真实 `data/collect` 的 4,619 个 CSV 中位 **30,878 B**、4,545 个 > 16 KB，全落在高档，故 4,606 只合计 ≈27 s 与冷跑 27.2–27.8 s 自洽。**与扩展名无关**：同为 2,550 B 的 600 个文件，`.csv` 0.65 / `.txt` 0.68 / `.dat` 0.65 ms/只。
>
> **⚠「首次 open 0.52–0.56 s / 1,200 只」的适用边界**：该组实验用的是 **2,550 B 的小文件**（本机复现 1,200 只 × 2,550 B = **0.407 s**，与 0.52–0.56 s 同量级），**只用于证明「与扩展名无关」，不可与同段「≈6 ms/只」（~27 KB 真实 640 根 CSV）互相验算**——两者不是同一批文件、不在同一档。上一版把这两个数写进同一句且未标文件规模，被读成「小数点错位、实测 5.19–5.36 s、差 10 倍」，实为**两档混比**：5.19 s 是 > 8 KB 档的读数、0.52 s 是 ≤ 8 KB 档的读数，各自都对。
>
> **这是每次落盘后都要重付的成本，不是一次性开销。** 三个排除实验：①`os.fsync` 逐文件强制落盘（写耗时涨到 106.6 s）后 validate 仍 **26.578 s**；②写完后等 30 s 再验仍 **26.844 s**；③同一目录原地改写（字节不变）后再验，连做两轮都得 **26.765 s / 26.828 s**，而紧接着的第二次又回到 **0.516 / 0.515 s**。反证：重写之后先逐只读 1 字节做预热（26.640 s），validate 立刻降到 **0.687 s**。
>
> **对运行时的含义**：`collect` 每交易日都会重写全池 CSV，因此**这 ~27 s 每个交易日都会付一次**，不是只有装机器那天付。不允许把它写成「一次性冷开销」或「偶发抖动」。

**`collect` 的失败形态**（四种，均带 `ok:false`）：

| 情形 | `code` | 退出码 | 额外字段 |
|---|---|---:|---|
| `--workers` 越界 / `--out` 指向只读区 / 日期非法 | `usage_error` | `1` | 无（参数错，未抓数） |
| 有证券抓取失败（`fail > 0`） | `fetch_failed` | `2` | **仍给全部成功字段**（抓到的照报） |
| universe 源不存在 / 目标库未初始化 | `data_missing` | `3` | `out_dir` / `db`，便于定位 |
| 腾讯整体不可用 | `source_unavailable` | `3` | `fail` 与 `elapsed_sec` |

> **`--out` 守卫的实际范围（2026-12-10 复测确认，正文三处已同步订正）**：实现（`stockgroup/cli/commands.py:683` 的 `_reject_readonly_out`，判 `config.BOT_ROOT` = `D:/AI文档/BOT`）拒的是**整个 `D:\AI文档\BOT` 根及其下任意位置**。四种绕过写法实测全部 `exit=1`、`stdout 0 B`：`D:/AI文档/BOT`（只读区根自身）、`D:/AI文档/BOT/groups/股票投资组/trade_data`（绝对路径直指 trade_data）、`../BOT/groups/股票投资组/trade_data`（相对穿越）、`D:/AI文档/./BOT/x`（`.` 混写）；另 `D:/AI文档/BOT/groups/股票投资组/trade_data/sub`（trade_data 子目录）亦拒。stderr 均为 `[collect] 落盘目录不得指向只读区 D:\AI文档\BOT，请用本仓库 data/ 下的路径；收到 …`。加 `--json` 时该失败形态 → `exit=1`、stdout 一行 `{"ok": false, "code": "usage_error", "message": "落盘目录不得指向只读区…", "exit_code": 1}`、stderr `0 B`（**符合 D.2/D.3**）。实现比旧契约描述更严是好事（`os.path.normcase(os.path.realpath())` 前缀比较，连根本身都拒），故**订正契约描述、不要求实现放宽**。

> **`fetch_failed` 与 `data_missing` 必须能区分**：前者是「抓了但有几只没抓到」（可重跑补）、后者是「根本没得抓」（重跑无用）。混在一码会让调度方无从判断该重试还是该报警——与附录 B「`2`/`3` 必须可区分」是同一条理由。
>
> **`bad_rows > 0` 走哪个 `code`**：走 `gate_failure`（退出码 `2`）。理由：灌库解析失败属于「数据在但不对」，与 `ingest` 的 `bad > 0` 退 `2` 同口径；此时 `fetch_failed` 与 `gate_failure` 可能同时成立，**按先发生者报**（抓数先于灌库，故 `fetch_failed` 优先）。

### D.6 本节的验收（可命令复现）

| 编号 | 判据 | 复核命令 |
|---|---|---|
| J-01 | 12 条命令的签名块都在 | `grep -c "^python -m stockgroup " contracts/cli-contracts.md` = `12` |
| J-02 | 每条命令都能解析 JSON | `python -m stockgroup <cmd> ... --json \| python -c "import json,sys;d=json.load(sys.stdin);assert 'ok' in d"` |
| J-03 | 失败形态字段齐 | `python -m stockgroup collect 2026-12-09 --workers 1 --json` → `ok=false`、`code="usage_error"`、`exit_code=1`，且 stdout 只有一行 |
| J-04 | 退出码与 `exit_code` 相等 | `python -m stockgroup ingest 2026-99-99 --json; echo $?`，与 JSON 的 `exit_code` 比对 |
| J-05 | 未加 `--json` 时文本输出逐字不变 | 跑命令 1~12 各自的期望输出块，逐行比对 |
| J-06 | 金额字段无浮点 | 逐字段核对 `_cents` 结尾者类型为 `int` |

**这六条的实测结果（2026-12-10，技术架构师 W108）：只有 J-01 与 J-03 当前通过，J-02 / J-04 / J-05 / J-06 因命令未实现而无法整体通过。** 逐条：

| 编号 | 实测 | 结论 |
|---|---|---|
| J-01 | `grep -c "^python -m stockgroup "` = **12** | **PASS** |
| J-02 | `init`（50 B）/`account init`（86 B）/`ingest`（110 B）三命令 `--json` 输出均为纯文本、`json.loads` 全失败；`collect`（538 B 一行、22 键）与 `trader`（356 B 一行）可解析 | **部分通过（2/5 已实现命令）**；三条空壳未实现 |
| J-03 | `collect 2026-12-09 --workers 1 --json` → `exit=1`、stdout **109 B 一行** `{"ok": false, "code": "usage_error", "message": "collect 的 --workers 只能是 2~32，收到 1", "exit_code": 1}`、stderr 0 B | **PASS** |
| J-04 | `ingest 2026-99-99 --json` → `exit=1`、stdout **0 B**（无 JSON 可比 `exit_code`） | **FAIL**：J-04 的前提是「有 JSON」，`ingest` 尚无 JSON，`--json` 预扫亦未实现（见 D.3 末注与 §D.7.3 第 2 项）。**该判据在 `--json` 落地前无法执行，不算实现方违规** |
| J-05 | 12 条里 7 条为 `NotImplementedError`，无「期望输出块」可比 | **无法执行**（依赖未实现命令先落地） |
| J-06 | 已实现命令中 `_cents` 字段（`trader` 的 7 个、`collect` 无金额字段）实测类型均为 `int`；`collect` 的 `db_size_mb` 是 float 且 8 位小数（不属 `_cents`，属 D.5.3 的 `db_size_mb` 项） | **已实现部分 PASS**；`db_size_mb` 另计（见 §D.7.3 第 5 项） |

> **J-02 的判据 `grep ... = 12` 与本节命令数一致，已实测确认为 12**（不是先定 12 再凑）。

> **J-01 的 `12` 是判据型数字**：它数的是本文里真实存在的命令签名块。`grep` 数出来是几就写几，**不是**先定 12 再让 grep 去凑。

### D.7 实现现状与本节的差距（**2026-12-10 全量实测重写**，取代 12-06 版）

> **本节上一版（2026-12-06）的 7 行里有 3 行已被实现追平、1 行描述有误**，逐行订正见 §D.7.1；本机实测命令与真实输出见 §D.7.2；仍未追平的差距见 §D.7.3；本轮新发现的其他不符见 §D.7.4。
>
> 实测环境：`D:\AI文档\软件开发`，Python `3.12.14`（`D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe`），样本日 `2026-12-09`，`--workers 16`。所有输出均以「命令原文 + 真实 stdout/stderr 字节数」登记，未执行过的步骤不写。

#### D.7.1 逐条订正（原文说 X → 实测 Y → 已由 Z 提交修正）

| 项 | 原文说（12-06 版） | 实测（12-10） | 订正结论与提交者 |
|---|---|---|---|
| `init --json` | 输出纯文本 `schema_version=5 tables=8`，未实现 | `init --db tmp/w108/t1.db --json` → `exit=0`，stdout 50 B 纯文本 `init db=tmp\w108\t1.db schema_version=6 tables=8`，stderr 0 B。**`--json` 仍未实现**，但 `schema_version` 实测已是 **6**（006 迁移 `d5e5196`，开发经理 2026-12-08） | 差距仍在；数字订正由本回执（技术架构师 W108）提交 |
| `account init --json` | 输出纯文本，未实现 | `account init 2026-12-09 --db tmp/w108/t1.db --json` → `exit=0`，stdout 86 B 纯文本 `account init date=2026-12-09 created=0 (rightlong, leftlong, right) principal=200000`，stderr 0 B | 差距仍在（未实现），无数字订正 |
| `ingest --json` | 输出两行 `[ingest] ...`，未实现 | `ingest 2026-12-09 --db tmp/w108/t1.db --json` → `exit=0`，stdout 110 B **两行**纯文本（`[ingest] incremental since …` / `[ingest] rows=… inserted, elapsed=…`），stderr 0 B | 差距仍在（未实现），无数字订正 |
| `collect --json` | 已实现，但缺 `ok`、`suspended`/`gaps` 是裸数组、`generated_at` 是老形态 | `collect … --json` → `exit=0`，stdout **恰好 1 行 538 B**，`json.loads` 成功、**22 个键**；含 `"ok": true`；`"suspended": {"count": 4, "codes": [...]}`、`"gaps": {"count": 0, "codes": []}` 已是对象；`"generated_at": "2026-12-10T07:01:32+08:00"` 已是 ISO+08:00 | **三条全部追平**，原文三项差距已消失。由 软件开发师 `9d25603`（W103，2026-12-10）提交 |
| `collect` 文本结果行 | 三行都写 stderr（`commands.py:490/495/500` 带 `file=sys.stderr`） | 三行**全在 stdout**（文本模式 201 B / 三行，`--json` 模式 538 B / 一行），stderr 两种模式均 `0 B` | **追平**；原文的行号与结论双双过期（现 `stockgroup/cli/commands.py:666/670/674`，均无 `file=sys.stderr`）。同由 `9d25603` 提交 |
| `collect --out` 守卫 | 无守卫，会直接往 `D:\AI文档\BOT\...\trade_data\` 写盘 | **有守卫**：`stockgroup/cli/commands.py:683` `_reject_readonly_out`，用 `os.path.normcase(os.path.realpath())` 做前缀比较。六种绕过写法实测全部 `exit=1`、stdout 0 B（见 §D.5.3 失败形态注） | **追平**；且比旧契约描述更严（拒整个 `D:\AI文档\BOT` 根及其下任意位置，不只 `trade_data`）。由 软件开发师 `154a0f7`（W36，2026-12-06）提交 |
| 失败形态 | 无任何命令实现，`main()` 只打中文到 stderr | `collect` 的 `usage_error` / `fetch_failed` / `data_missing` / `source_unavailable` **均已实现**且 stdout 出 JSON（见 §D.7.2 第 5–8 条）；但 **`init`/`account init`/`ingest`/`check`/`bench`/`screen`/`report`/`run`/`caliber-diff`/`ingest-hub` 十条的失败形态仍全缺**，`internal_error` 与退出码 `4` **全无实现** | **部分追平**：`collect` 一路已实现，其余十条仍全缺 |
| `meta.json` 与 JSON 的 `generated_at` 形态（D.4 末注） | 实现两处共用同一函数、得同一形态，与本契约不符 | `meta.generated_at` = `"2026-12-10 06:59:38"`（老形态）、JSON `generated_at` = `"2026-12-10T07:01:32+08:00"`（ISO+08:00），**已分开且时刻也不同** | **追平**。由 软件开发师 `9d25603`（W103）提交 |

#### D.7.2 实测命令与真实输出（可逐条复跑）

全部在 `D:\AI文档\软件开发` 下执行，`PY` = `D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe`。

1. **`init --json` 未实现**
   ```
   "$PY" -m stockgroup init --db tmp/w108/t1.db --json
   → exit=0  stdout(50 B): init db=tmp\w108\t1.db schema_version=6 tables=8
              stderr(0 B): (空)
   ```
2. **`account init --json` 未实现**
   ```
   "$PY" -m stockgroup account init 2026-12-09 --db tmp/w108/t1.db --json
   → exit=0  stdout(86 B): account init date=2026-12-09 created=0 (rightlong, leftlong, right) principal=200000
              stderr(0 B)
   ```
3. **`ingest --json` 未实现**（两行纯文本）
   ```
   "$PY" -m stockgroup ingest 2026-12-09 --db tmp/w108/t1.db --json
   → exit=0  stdout(110 B；字节数随 elapsed 位数浮动 110±2，非判据):
              [ingest] incremental since 2026-12-09, from 4617 files
              [ingest] rows=4613 inserted, elapsed=54.86s, db=0.7MB
              stderr(0 B)
   ```
   对已有库再灌同源（幂等复验）：
   ```
   "$PY" -m stockgroup ingest 2026-12-09 --db tmp/w108/run1.db
   → exit=0  [ingest] rows=4613 inserted, elapsed=7.00s, db=409.3MB
   → 灌后 SELECT COUNT(*) FROM bar = 2907003（灌前 2907003，行数不变）
   ```
4. **`collect --json` 已实现，22 字段齐**（一次全量真跑，`--workers 16`）
   ```
   "$PY" -m stockgroup collect 2026-12-04 --workers 16 --out tmp/w108/run1 --db tmp/w108/run1.db --json
   → exit=0  stdout(538 B，恰好 1 行，json.loads 成功，22 键):
     {"ok": true, "exit_code": 0, "as_of": "2026-12-09", "generated_at": "2026-12-10T07:01:32+08:00",
      "elapsed_sec": 452.3, "fetch_sec": 365.2, "stocks": 4606, "etf": 5, "index": 6, "fail": 0,
      "wind_got": 4602, "tencent_fallback": 4,
      "suspended": {"count": 4, "codes": ["002717", "002731", "301139", "603213"]},
      "gaps": {"count": 0, "codes": []},
      "rows_inserted": 2907003, "bad_rows": 0, "files": 4617,
      "first_day": "2023-11-28", "last_day": "2026-12-09",
      "db": "tmp\\w108\\run1.db", "db_size_mb": 409.30859375, "out_dir": "tmp\\w108\\run1"}
              stderr(0 B)
   ```
   **注意命令行给的是 `2026-12-04`，输出 `as_of`/`last_day` 却是 `2026-12-09`** —— 见第 9 条。
5. **`collect` 文本模式三行写 stdout**（另一轮真跑，命令行给未来日 `2026-12-10`）
   ```
   "$PY" -m stockgroup collect 2026-12-10 --workers 16 --out tmp/w108/run2 --db tmp/w108/run2.db
   → exit=0  stdout(201 B，三行):
     [collect] as_of=2026-12-09 stocks=4606 etf=5 index=6 fail=0
     [collect] snapshot wind=4602 tencent=4 suspended=4 gaps=0
     [collect] rows=2907003 inserted, elapsed=430.59s, db=409.3MB, out=tmp\w108\run2
              stderr(0 B)
   ```
 6. **`collect --out` 守卫：六种绕过写法全拒**（`exit=1`、stdout 0 B、stderr 同一句）
    ```
    --out D:/AI文档/BOT                                     （只读区根自身）
    --out D:/AI文档/BOT/                                    （带尾斜杠）
    --out D:/AI文档/BOT/groups/股票投资组/trade_data          （绝对路径直指 trade_data）
    --out D:/AI文档/BOT/groups/股票投资组/trade_data/sub      （trade_data 子目录）
    --out ../BOT/groups/股票投资组/trade_data                （相对穿越）
    --out D:/AI文档/./BOT/x                                 （`.` 混写）
    → 均 exit=1，stdout(0 B)，stderr: [collect] 落盘目录不得指向只读区 D:\AI文档\BOT，请用本仓库 data/ 下的路径；收到 …
    ```
    另测 `d:/ai文档/bot/groups/股票投资组/trade_data`（大小写变体）→ `exit=1`。
    加 `--json` 时该形态（`--out D:/AI文档/BOT`）→ `exit=1`、stdout **156 B**（一行）、stderr(0 B)：`{"ok": false, "code": "usage_error", "message": "落盘目录不得指向只读区 D:\AI文档\BOT，请用本仓库 data/ 下的路径；收到 D:\AI文档\BOT", "exit_code": 1}`
7. **参数阶段失败（`usage_error`）**：全部 `exit=1`、stdout **0 B**、stderr 一句中文
   ```
   collect 2026-13-45 --json        → 用法错误：日期格式非法：'2026-13-45'，只接受 YYYYMMDD 或 YYYY-MM-DD
   collect 2026-12-09 --workers abc --json → 用法错误：argument --workers: invalid int value: 'abc'
   collect --json（缺日期）          → 用法错误：the following arguments are required: <YYYY-MM-DD>
   nosuchcmd --json                 → exit=1，stdout 0 B
   ingest 2026-12-09 --all --json   → exit=1，stdout 0 B
   ```
   **`--json` 预扫未实现**：`grep argv stockgroup/cli/parser.py stockgroup/cli/__init__.py` 无预扫代码（`stockgroup/cli/__init__.py:70` 仅取 `sys.argv[1:]`）。故 D.3 末条「参数阶段失败也要出 JSON」**全缺**。
8. **其它命令的 `--json` 与未实现命令**
   ```
   trader right 2026-12-09 --db tmp/w108/t1.db --json
   → exit=0  stdout(356 B，一行 JSON，已实现)，键：trader_id/trader/as_of/total_asset_cents/
     principal_cents/profit_cum_cents/profit_cum_pct/profit_day_cents/profit_day_pct/
     cash_cents/market_value_cents/holdings/trades/orders/candidates/candidate_count
   check --json / bench --json / screen --json
   → 均 exit=1  stdout(0 B)  stderr: 尚未实现：…
   ```
9. **`as_of` 与命令行日期无关（本节最重要的一条实现事实）**
   - 命令行 `2026-12-04`（过去日）→ `as_of=2026-12-09`；
   - 命令行 `2026-12-10`（未来日）→ `as_of=2026-12-09`，`exit=0`、不报错；
   - 两轮落盘 `meta.json` 的 `as_of` 均为 `2026-12-09`。
   根因：`stockgroup/data/fetch.py:509` 的 `collect_all(out_dir, workers=WORKERS_DEFAULT)` 签名里没有日期参数；`_collect_impl` 全文只在 docstring 与输出里用到 `as_of`，从未把 `args.as_of` 传下去。
   连动事实：640 根滚动窗口随取数日整体后移——12-06 落盘的 `daily/000001.csv` 首根是 `2024-04-17`，12-10 落盘首根是 `2024-04-22`。故 B-04 原黄金值（`000001`@`2024-04-17` 的 `close_cents=845`）**已滚出窗口、不可复现**（该 `trade_date` 现查得 `None`；`close_cents=845` 现只出现在 `2024-09-10` 与 `2024-09-20`），已改写为口径判据（见命令 12 验收表注）。
10. **`db_size_mb` 未按契约取 1 位小数**
    ```
    "db_size_mb": 409.30859375        ← 8 位小数
    ```
    根因 `stockgroup/cli/commands.py:290` 的 `_db_size_mb`，`:312` 的 `return total / (1024 * 1024)` 未 `round(…, 1)`；文本侧靠 `:.1f` 格式化才显示成 `409.3MB`。**`--json` 侧因此违反 D.5.3。**
11. **`internal_error` / 退出码 `4` 全无实现**：`grep -rn internal_error stockgroup/ tests/` **零命中**；`stockgroup/cli/__init__.py:49` 的 `main()` 只翻 `UsageError→1`、`MigrationError→2`、`GateFailure→2`、`DataMissingError→3`、`NotImplementedError→1`，未捕获异常直接冒泡（无 `ok:false` 包裹）。
12. **五种失败形态已实现三种（`data/_w104_verify/failure_forms.py`，3/3 PASS）**
    ```
    "$PY" data/_w104_verify/failure_forms.py
    → [fetch_failed]       退 2，stdout 1 行 JSON
    → [source_unavailable] 退 3，{"ok": false, "code": "source_unavailable", "message": "腾讯行情源整体不可用：stocks=0 fail=4617，一只都没抓到", "exit_code": 3, "fail": 4617, "elapsed_sec": 0.0}
    → [gate_failure]       退 2
    → 汇总 3/3 PASS
    ```
    `usage_error` 与 `data_missing` 用真命令行覆盖（第 6/7 条与下条）：
    ```
    ingest 2026-12-09 --db tmp/w108/nodb.db --json
    → exit=3  stdout 0 B  stderr: 数据缺失：目标库尚未初始化（缺 bar 表）…
    trader right 2026-12-09 --db tmp/w108/nonexist.db --json
    → exit=3  stdout 0 B
    ```
    **两条 `data_missing` 均未出 JSON。** `failure_forms.py` 用 monkeypatch 替换 `fetch.collect_all`/`store.ingest_since` 返回值，但仍走真实 `cmd_collect`→`_collect_impl`→`_emit_collect_failure` 路径（因 universe 源硬编码只读区、断网无法安全制造 `source_unavailable`）。

#### D.7.3 仍未追平的差距（截至 2026-12-10）

| # | 项 | 契约要求 | 实测现状 | 缺口 |
|:-:|---|---|---|---|
| 1 | `init --json` / `account init --json` / `ingest --json` | 一行 JSON | 三条均纯文本（§D.7.2 第 1–3 条） | 全缺 |
| 2 | `--json` 预扫 | 参数阶段失败也出 `ok:false` JSON（D.3 末条） | 参数错时 stdout 恒 `0 B` | 全缺 |
| 3 | `internal_error` + 退出码 `4` | D.2/D.3 定义 | 关键词零命中，`main()` 不兜底 | 全缺 |
| 4 | 其余十条命令的失败形态 | D.2 统一四字段 | 只有 `collect` 与 `trader` 有 JSON 路径 | 缺十条 |
| 5 | `db_size_mb` 1 位小数 | `round(x, 1)` | `409.30859375`（8 位） | 一处 |
| 6 | `collect --json` 的 `as_of` 语义 | 契约已改为「落盘截面日」（D.5.3） | 与命令行日期无关（§D.7.2 第 9 条），**契约已与实现对齐，但 `collect_all` 仍收不到日期** | 实现侧「日期参数完全无效」未修，契约侧已如实登记 |
| 7 | 三个耗时口径差 26.8 s | 除 `collect_all` 与 `compute_validate` 外无已知开销 | **已解释：`compute_validate` 的冷读开销**。冷跑 27.218–28.141 s，热跑 0.531 s；成本在 `open()` 不在读字节；`fsync`/等待/`stat` 预热都消不掉，**每次重写文件后重付** | **已闭合**（原「无法解释」作废），机制与实测见 D.5.3 耗时表注 |
| 8 | `B-04` 黄金值 | 原钉死 `000001`@`2024-04-17` | 已滚出 640 根窗口 | 契约已改写为口径判据；若仍需要固定黄金值，须另存一份不滚动的历史样本库 |

#### D.7.4 本轮新发现、契约其它位置的不符（同一文件，已一并订正或登记）

| # | 位置 | 原文 | 实测 | 处理 |
|:-:|---|---|---|---|
| 1 | `:27` / `:31` / `:36` / `:39`（命令 1 `init`） | `schema_version=5`；「执行 `001_建行情表.sql` ~ `005_给持仓加颈线价.sql`」；「五份迁移后 `max(version)` 必然 = 5」 | 实测 `schema_version=6`；迁移目录有 `001`–`006`（含 `006_给成交加清仓原因.sql`） | **已订正**（本回执，技术架构师 W108）。同错另见 `quickstart.md:36`/`:43`、`README.md:88`/`:104` —— **不属本文件，只登记，待各自作者改** |
| 2 | `:759`（K 线 CSV 表头） | `day,open,close,high,low,vol` | `date,open,high,low,close,vol`（真值 `stockgroup/data/csvio.py:53` `KLINE_COLUMNS`、`:267` 逐字校验） | **已订正**（本回执） |
| 3 | `:200-216`（命令 6 的 `trader` JSON）vs `D.5.2 :997-1004` | 前者给**元为单位的浮点小数**（`total_asset: 205173.27`）；后者给**整数分**（`total_asset_cents`/`mv_cents`/`pnl_cents`/`pnl_ratio`） | 实现在用**第三套**：`total_asset_cents`/`principal_cents`/`profit_cum_cents`/`profit_cum_pct`/`profit_day_cents`/`profit_day_pct`/`cash_cents`/`market_value_cents`/`holdings`/`trades`/`orders`/`candidates`/`candidate_count` | **未订正，需拍板**：契约内部三处互斥，且 `:200-216` 的浮点写法直接违反 D.4「金额严禁浮点」。属设计分歧，不单方择一，已登记进回执待决策 |
| 4 | `D.5.2` 标题与首注 | 「未实现的 8 条」「这 8 条当前一律 `raise NotImplementedError`」 | `trader` 已实现（`cmd_trader :343` 转调 `trader_run.run_trader`），未实现的是 **7 条**（`ingest-hub`/`check`/`screen`/`report`/`run`/`caliber-diff`/`bench`）。**计数口径必须写清**：数的是 `^    raise NotImplementedError` 语句行，不是 `NotImplementedError` 字样 | **已订正**（见下「计数口径」） |
| 5 | `:771`（已随 §D.7.1 处理） | 括注「当前实现把这三行写到了 stderr（`commands.py:490/495/500`）」 | 三行在 stdout，那三处 `file=sys.stderr` 已不存在 | **已订正**（本回执；实现由 `9d25603` 修） |
| 6 | `:39` 等引用 `stockgroup/cli.py:286` | 引用单文件 `cli.py` | 该文件已拆包：`stockgroup/cli/` 目录（`__init__.py`/`commands.py`/`parser.py`/`schema.py`/`trader_run.py`/`trader_view.py`） | **已订正本处引用**；其它同类旧引用登记待清 |
| 7 | 命令 12 参数表 | 「指向 `trade_data` 时拒绝」 | 拒整个 `D:\AI文档\BOT`（`_reject_readonly_out`，`stockgroup/cli/commands.py:683`，判 `config.BOT_ROOT`） | **已订正，正文三处已同步**（2026-12-10：`--out DIR` 参数行 `:755`、退出码说明 `:823`、`usage_error` 触发条件表 `:916`，均改为「只读区 `D:\AI文档\BOT` 内任何位置」。原先只在本表写「已订正」而正文未改，属虚报，已纠正。行号按本次修订后的文本计） |
| 8 | 命令 12 `:769` | 「只有 `stocks/etf/index/fail/wind/tencent/suspended/gaps/rows` 是判据」 | `wind/tencent` 随时段限流波动（12-06 `4152/454`、12-10 `4602/4`），与它自己「耗时随时段波动」的理由同构，**不能作判据** | **已订正**（本回执） |

> **计数口径 —— 本块解释的是上表第 4 条（`D.5.2` 的「未实现 8 条」），不是紧邻的第 8 条**（2026-12-10 实测，`copy` 复跑即可核）：`stockgroup/cli/commands.py` 里 `NotImplementedError` 的**字样**出现 **15** 次（含 docstring 里对函数的说明文字与注释），而**可执行语句** `^    raise NotImplementedError` 只有 **7** 行——`grep -c "NotImplementedError" stockgroup/cli/commands.py` = `15`，`grep -c "^    raise NotImplementedError" stockgroup/cli/commands.py` = `7`。**日常不许写不带行首锚点的 `grep NotImplementedError` 再报 7**，那样读者照抄会得 15。7 行明细：`:326`(`ingest-hub`) / `:340`(`check`) / `:368`(`screen`) / `:382`(`report`) / `:396`(`run`) / `:410`(`caliber-diff`) / `:424`(`bench`)。

> **这是契约与实现的差距表，不是「已实现」的自证**：契约先定，实现按契约补；差距消失前不许在验收回执里写「`--json` 已支持」。
>
> **本节的重写依据**：全部条目均来自 2026-12-10 本机实测（命令与真实输出见 §D.7.2），未按记忆或推断填写；凡未实跑过的项（例如 `init` 重复执行的幂等输出形态）都标注「未实测」，不作结论。



