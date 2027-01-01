# CLI 契约（可执行验收）

> **角色名注记（2026-12-11）**：用户 2026-12-11 把「软件开发师」改名为**后端开发工程师**。本文件里出现的「软件开发师」有两种含义，读时须区分：
> - 出现在**提交记录、回执署名**（如「由 软件开发师 `9d25603`（W103）提交」）里 —— 是历史事实，指提交身份 `软件开发师 <dev@local>`，**不改**，它和变更过的代码行号一一对应。
> - 出现在**现行状态描述**（如「软件开发师正按此实现」）里 —— 指现在的后端开发工程师，已就地改为现名。
>
> 不要因为名字对不上就认为存在一个叫「软件开发师」的现役成员。

**命令入口**：`python -m stockgroup <子命令> [参数]`
**所有命令**：默认从 `data/stockgroup.db` 读写，`--db <path>` 可覆盖；`--json` 输出机器可读。

**章程约定**：
- 命令章节统一 `## 命令 <序号>. <命令名>`，序号 **1~18 连续、不跳号**（2026-12-14 W232 新增命令 14 `switches`；2026-12-15 W237 新增命令 15 `settle-orders`；2026-12-15 W242 补命令 16 `settle-buys`、命令 17 `k1` 专章；2026-12-24 W195 新增命令 18 `build-hub` 专章）。
- **章节序号 = 已注册子命令数（2026-12-24 W195 补命令 18 后差异清零）**：本文有专章 **18** 条，实测 `python -m stockgroup -h | grep -c "^    [a-z]"` = **18**（2026-12-24 开发经理实跑；子命令在 W242 的 17 条基础上新增 `build-hub`，见命令 18）。`settle-buys`、`k1` 已于 **2026-12-15 W242 补专章**（见命令 16 / 17 状态注记）；`ui`、`switches`、`settle-orders` 已分别于 2026-12-15 W238/W239 注册并实现（见命令 13 / 14 / 15 状态注记）；`build-hub` 已于 2026-12-24 W191 注册并实现一期 W1 三类，见命令 18 状态注记。不得据此推断「有章节即已实现」。
- 非命令章节集中在文末，统一 `## 附录 A/B/C/D`。
- 各命令末尾的「**退出码**」一行只列该命令可能返回的码；码的含义与触发条件见 **附录 B**。
- 日期一律按**位置参数**传，两种书写格式的归一化规则见 **附录 A**。
- `--json` 的通用形态、字段类型约定与各命令字段表见 **附录 D**。
- 门禁明细 `gates_<YYYYMMDD>.json` 的结构与 UI 只读读取器（`stockgroup/ui/sources.py`）的字段契约，权威定义见 `specs/001-stockgroup-pipeline/data-model.md` §8（权威 data-model 在 `specs/001-stockgroup-pipeline/data-model.md`，非 `contracts/` 下）。

**命令清单（本文 18 章 = 实测已注册 18 个子命令，差异已清零，见上条）**：`init`（命令 1）、`account init`（命令 2）、`ingest`（命令 3）、`ingest-hub`（命令 4）、`check`（命令 5）、`trader`（命令 6）、`screen`（命令 7）、`report`（命令 8）、`run`（命令 9）、`caliber-diff`（命令 10）、`bench`（命令 11）、`collect`（命令 12）、`ui`（命令 13，**2026-12-15 W238 已注册**，见该节状态注记）、`switches`（命令 14，**2026-12-15 W238 已实现**，见该节状态注记）、`settle-orders`（命令 15，**2026-12-15 W239 已实现**，见该节状态注记）、`settle-buys`（命令 16，**2026-12-15 W242 补专章**，实现早于本章，见该节状态注记）、`k1`（命令 17，**2026-12-15 W242 补专章**，实现早于本章，见该节状态注记）、`build-hub`（命令 18，**2026-12-24 W195 补专章，W191 已注册并实现一期 W1**，见该节状态注记）。

> **已补（2026-12-15 W242）**：原先登记的「已注册但本文尚无专章的两条」`settle-buys`、`k1` 已分别补为**命令 16**（§16）与**命令 17**（§17）；缺口清零，`-h` 实测 17 条子命令与本文 17 章一一对应。当时登记（2026-12-14 实跑 `-h` 列出、grep 全文零命中）的两条帮助原文「`settle-buys` 把买入成交计划落库（写 trade/holding/ratchet/stopcount 与现金）」「`k1` 跑关卡 1 的八条数据入库判据（K1-1~K1-8）」保留为追溯记录。原先「参数、输出、退出码、幂等口径均未在本文定义」的状态已由 §16/§17 解除；章节安全阀说明见 §16/§17 状态注记。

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

> **为什么补这两条**：`quickstart.md:30-51` 一直在用 `init` 与 `account init`，但本文此前只定义了 9 条命令（ingest / ingest-hub / check / trader / screen / report / run / caliber-diff / bench），这两条属**契约空白**（开发经理 2026-12-05 复核确认，`grep -n "init" cli-contracts.md` 零命中）。本条规格以 `quickstart.md:30-51` 的期望输出为准，未另定格式。补入后本文为 **11 条命令**（`init` 与 `account init` 作为命令 1、2 置前，其余原命令依次顺延为 3~11）；2026-12-06 再补命令 12 `collect`、2026-12-11 补命令 13 `ui`（UI 启动）、2026-12-14 W232 补命令 14 `switches`（模块开关出口）、2026-12-15 W237 补命令 15 `settle-orders` 、2026-12-15 W242 补命令 16 `settle-buys` 与命令 17 `k1` 后**本文共 17 章**；与实跑 `-h` 的 **17** 个已注册子命令**已为同一集合**（W242 实跑 `grep -c "^    [a-z]"` = 17；`settle-buys`/`k1` 补章后清零，`settle-orders`/`ui`/`switches` 均已注册），详见文首章程条。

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
- 库体积 **`< 800 MB`**（行情层库；判据 2026-12-12 由 `< 500 MB` 放宽，见 §命令 11「双库前提」；实测行情层 409.6 MB、派生层另库 320.8 MB）
- `bad` 必须为 `0`

> **本轮订正的四处过期值**（原文说 X，实测 Y，已由技术架构师 2026-12-10 W108 提交修正）：`bar` 总数 `2906532` → `2907003`；`daily` `2899492` → `2899963`；`MAX(trade_date)` `2026-12-04` → `2026-12-09`；有效截面起点 `2024-04-17` → `2024-04-22`、`distinct trade_date` `732` → `735`。`同码不覆盖` 那条原文钉在 `2024-04-17`（该日现已滚出窗口、两处均查得 `None`），改钉最新交易日 `2026-12-09`。

**退出码**：`0` 成功 / `3` 源目录为空或文件数为 0 / `2` 解析失败行数 > 0。

---

## 命令 4. `ingest-hub` — data_hub 历史份入档（不重算）

```
python -m stockgroup ingest-hub --from <YYYYMMDD> --to <YYYYMMDD> [--db PATH]
```

**行为**：把 `data_hub/` 下各数据集的历史份**按各自 meta 的 `as_of` 原样入档**，不做任何重算、不回填缺失日；每个缺失的请求日写一条缺口记录（`missing_reason` 取 `no_source` / `not_generated` / `failed`）。

**为什么不复用 `ingest`**：`ingest` 只处理行情（`bar` 表，来路是 `trade_data/daily`）；`data_hub` 的 11 类数据集（见下方键名表）结构不同、有各自 meta 与 gaps，混在一个命令里会让「缺哪一层」无法定位——12-03 的报告污染就是两层混写造成的。

**期望输出**（区间 20261106~20261204，21 个交易日，实测；2026-12-11 W157 后台开发工程师改输出措辞后复跑）：
```
[ingest-hub] universe=21 snapshot=21 moneyflow=21 price_index=21 valuation=19 indicators=19 pct_watchlist=18 pct_local=8 f10=12 lhb=18 policy=6
[ingest-hub] days_all_tables=5 days_core_only=21 gaps_written=47
[ingest-hub] scanned=381 ingested=307 rows=887009 gaps_total=60 elapsed=32.42s db=245.8MB
```
> **第三行两栏口径（2026-12-11 用户拍板新增，取代原单一 `files=`）**：
> - **`scanned`** = 全盘扫描到的份数（= 原 `files`，逐字未变，仍为 `stat.files`）。区间 20261106~20261204 时为 **381**，其中**含 74 份区间外的份**（`20261207`–`20261211` 五个交易日 13/13/13/13/16 共 68 份、`20261108` 周日 5 份、`20261121` 周六 1 份）。
> - **`ingested`** = 区间内**实际入档**的份数，同一区间为 **307**。`381 − 307 = 74`，与上面 74 份逐一对应。
> - 两栏差额不是丢数据：`scanned` 在 `_build_calendar` **之前**统计（`ingest_hub.py:2183`），`ingested` 只累加落在交易日历内的份（`ingest_hub.py:2045`/`:2123` 的 `stat.ingested += len(present)`）。
> - **验收以 `rows` / `days_all_tables` / `gaps_written` 为准，不以份数为判据**；改名前 `files=381` 与改名后 `scanned=381` 实测逐字相等，`rows=887009`、`gaps_total=60` 亦不变，可证这次只改了输出措辞、未动入档逻辑。
**验收**（实测基准）：
- `valuation_percentile` 的 `SELECT COUNT(DISTINCT as_of)` = **8**（20261123~20261204；缺 20261202、20261203）
- 20261123 之前每个被请求的交易日，缺口表中必须各有一条 `missing_reason='no_source'`
- `days_all_tables` = **5**、`days_core_only` = **21**、`gaps_written` = **47**
- 缺口分布（脚本 `sessions\2026-12-05-0828-全量迁移可行性核查\probe_gaps.py` 实测）：`valuation` 2（20261202/20261203）、`indicators` 2（同两日）、`pct_local` 13、`f10` 9、`pct_watchlist` 3、`lhb` 3、`policy` 15，其余 4 类为 0；合计 **47**
- **`pct_watchlist` 实测 18 天（不是 19）**：缺 20261106、20261109、20261202

**硬约束**：**不许用后一日的分位回填前一日，不许 `fillna(0)`**。这两条不是风格问题，是 12-03「口径换血」事故的同一类错误。

**退出码**：`0` 成功 / `1` 参数非法（如 `--from` 晚于 `--to`，属用法错误，须打用法提示后退出，不得静默返回 0）/ `3` 区间内一个数据集文件都没有 / `2` 某数据集 meta 的 `as_of` 与文件名日期不一致。

> **订正记录（2026-12-11，开发经理自订）**：原文只写 `0/3/2` 三档，漏了 `1`。实测 `python -m stockgroup ingest-hub --from 2026-12-04 --to 2026-12-01` 退出码为 **1**（`stockgroup/cli/commands.py:344-345` 的 `if args.date_from > args.date_to:` 分支，注释已写明「参数写反，属用法错误，退出码 1」），实现是对的、契约漏登记，已补。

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

`--commit` 的写入口径见 `ledger-write-contracts.md`（本节只列边界，细节以该文件为准）：

- **写入范围**：仅当日**已定价的卖出决策**，判据为 `price_cents is not None and deferred is False`。`price_cents is None` 的甲-止损价/颈线/吊灯决策语义是「次日开盘价成交」，价未知，**不得落 trade**（`trade.price_raw_cents` 为 `NOT NULL`，写 NULL 必撞 `IntegrityError`）。
- **买入不落库**：`buy()` 当前零生产调用方，`candidates` 不含 qty 与金额。买入落库须由调用方显式传入成交计划 dict，**禁止**实现成「跑一遍 `buy()` 自动建仓」。
- **五处持久状态**：`trade` / `holding` / `ratchet` / `stopcount` 四表 + `account.cash_cents` 同步。
- **事务**：一次 `--commit` = 一个 `BEGIN IMMEDIATE`，失败整笔回滚。
- **幂等**：七元组判重，重复者 **skip**（静默跳过并打印），不拒绝、不产生两行。
- **本命令只产计划、不执行计划**：`orders`（次日挂单计划）由本命令**产出到 json**，但「上一交易日的计划在执行日怎么判成交、未触及的怎么重挂」**不归本命令**——归命令 15 `settle-orders` 与 `ledger-write-contracts.md` §2.4.7。**禁止**把执行逻辑塞进 `trader --commit`（理由见 §2.4.7.1 三条）。
- **退出码**：0 = 成功或全部 skip；1 = `UsageError`（参数错）；2 = `GateFailure`（CHECK/FK/NOT NULL 违反、四等式不平）；3 = `DataMissingError`（库文件不存在）。失败一律整笔回滚。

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

> ⚠️ **上块示例是 2026-12-04 旧三支口径的历史记录**（`lite=25`、`main=A8/B39/C40/D4336`、`east=A1/B2/C3/D4417`），**不得再作为验收样本**。2026-12-31 起 `m1_mode` 只 `full`/`none`（无 `lite`），且 Wind 缺失期：`main` 口径 = Wind 缺失期口径（M1 记不通过、M2/M3 照算、不判 A、B/C 照常分档，见 `screen-contracts.md` §五 补-2），对照口径 `east` = 全东财 20 日。**期望输出三行格式不变**，只 `m1_mode` 行改为 `full=<n> none=<n>`（两值，且 `full+none==pool`），`east` 行在 Wind 缺失期按口径 B 退化（M1 对 `east` 口径同为不可判，见 `screen-contracts.md` §六 末）。现行验收数按 12-30 实测：`A=0 B=47 C=46 D=4328 sum=4421`（需求单 A-02）。

**口径说明（必须打印，不许省）**：主口径 = Wind20 为主 + 东财 20 日兜底 + `none`（停牌 ∪ 两源20日皆空）；对照 = 全东财 20 日（东财 20 空则整只落 D）。**两套结果不许混用**，跨口径比较必须标「不可比」。**判据与分档的完整口径见 `screen-contracts.md` §四~§七，本节不重复。**（**2026-12-31 补注**：本句的「东财 20 日兜底」只在 **Wind 有值的常规期** 适用；Wind 缺失期按 `csv-contracts.md` §3.5 与 `screen-contracts.md` §4.2 现行两支口径——不取东财、不回放，六列留空；恢复日另行裁定，本次不预埋开关。）

### 7.1 `screen` 落地方案摘要（W64，2026-12-10 改为引用独立契约）

> **2026-12-10 变更（开发经理）**：筛选模块的描述此前**只**存在于本节，没有独立契约、没有 `ScreenResult` 定义——四模块架构确认时判定「股票筛选架构不成立」。现已补 **`screen-contracts.md`**（独立文件，含 `ScreenResult`/`TierCount`/`StockJudgement` 三个 dataclass 的字段表、十判据逐条口径、涨跌停板块幅度、两套口径硬约束、S-1~S-10 可验收项、四文件拆分方案）。
>
> **本节与它的分工**：**本节只管命令行行为与 stdout 格式**；判据口径、字段名、验收项**一律以 `screen-contracts.md` 为准**。两者冲突时以 `screen-contracts.md` 为准，并把本节改过来。原 7.1 里关于十判据分档、`m1_mode`、拆三文件的描述已移入独立契约，**不再在此重复**（重复即第二份真相）。

**实现入口**：`stockgroup/screener/tier.py` 的 `screen(as_of: date, data: DataPort) -> ScreenResult`。`cli/commands.py` 的 `cmd_screen` 只做三件事——取数、调 `screen()`、打印/写 CSV，**不含任何判据算式**（与 `report/` 只吃中间结构同一条分层原则，`plan.md:212`）。

**两套口径的行数口径引用**：判据本身逐条照 `spec.md` FR-103 ~ FR-121，分档规则照 FR-114/115/116/117，**原文与可执行形态见 `screen-contracts.md` §四、§五**。

**输出落三个文件**：

| 文件 | 内容 | 何时写 |
|---|---|---|
| `data/outputs/<d>/全量明细_<d>.csv` | 十判据逐只明细（每只一行，含 F1~F4/M1~M3/P1~P3 各列与最终档位） | 恒写（`screen` 的一部分，不是 `report` 的附加物） |
| `data/outputs/<d>/screen_<d>.json` | 两套口径的 `{"A","B","C","D","sum"}` + `m1_mode` + `pool` + `board_other` | 恒写（`--json` 与它同源，数值必须一致） |
| `--detail-csv PATH` 指定路径 | 同 `全量明细` 内容的副本 | 仅给了参数时写 |

> **`全量明细_<d>.csv` 归属澄清**：本文命令 8 的 `:260` 把它写进 `report` 的行为里。二者不冲突——**内容由 `screen` 生成并落盘，`report` 只做自证（字节数/行数/md5）不复写**。理由：明细是十判据的产物，`report/` 若自己算一遍就是第二份实现（`plan.md:212` 的禁 import `csv` 硬规则也是这么来的）。`report` 的 `--detail-csv` 语义与本文 `:950` 的 `detail_csv` 字段保持一致。

**拆四个文件（不是三个，2026-12-10 调整）**：

| 文件 | 职责 | 不许做什么 |
|---|---|---|
| `screener/types.py` | `ScreenResult` / `TierCount` / `StockJudgement` 三个 dataclass | 不含任何判断 |
| `screener/tier.py` | 编排：遍历池、调三个判据组、分档、算两套口径 | 不含判据算式本身 |
| `screener/fundamental.py` | F1~F4 四项，含 F2 的 `deduct_q`/`deduct_qoq` 取自 `data_hub/财务/derived`（**不在 `indicators` 的 33 列里**，见 `csv-contracts.md:78` 与 `:87`） | 不判定资金面与技术面 |
| `screener/money_tech.py` | M1~M3（含 `m1_mode` 三支）+ P1~P3 + 涨跌停判定（`Decimal` + `ROUND_HALF_UP`，FR-119） | 不做分档 |

> 拆四个而非一锅的原因：F2 的取数路由（derived 而非 `indicators`）与 M1 的三支降级是**两个独立易错点**，各有独立的黄金值；混在一个文件里，12-03 那类「口径换血」错误排查时无法一眼定位。**数据结构单独一文件**是照 `traders/types.py` 的既有先例（那份 93 行）。**若实现时任一文件超 600 行，不必回来改本节——600 行自 2026-12-12 起是建议值不是门禁（见 `coding-standard-compliance.md` 「超限登记」），但新超限文件须在该表登记；单函数仍受 ≤60 行硬约束。**（原先的「须先回来改本节再拆」规则同日作废。）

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

**拆分方案（2026-12-12 订正：4 个 `.py` → 6 个 `.py` + 1 个模板目录）**

> **订正依据与过程**：W169 实现 `report/model.py` 实测 **932 行**，超 Q-23 的 600 行上限（`coding-standard-compliance.md:123`、`:373`）。按当时（2026-12-08）本文 `:313` 的规则「若实现时任一文件超 Q-23 的 600 行上限，**须先回来改本节再拆，不许就地塞**」改写本节。**该规则已于 2026-12-12 作废**：600 行自当日起是建议值不是门禁，超限只需在 `coding-standard-compliance.md` 的「超限登记」表登记，不强制拆文件（硬约束仍是单函数 ≤60 行）。**本次拆分不因规则作废而回退**——拆开的 6 个文件已在 W169 交付并测试通过，为拆而拆地合回去是白做工；该规则只约束「今后新增超限文件」。**超限成因不是实现臃肿**：932 行里约 210 行是 9 个 dataclass 的类 docstring、约 230 行是各 `def` 的 docstring，两者均为 `docs/规范/代码编写规范_20261204.md` §2.3/§2.4 与 D-07/D-08 的强制内容，压缩即判不合规。故只能拆文件，不能压实现。

| 文件 | 职责 | 不许做什么 |
|---|---|---|
| `report/model.py` | 九个 dataclass 结构 + 三个取数原语 `_ratio`/`_as_int`/`_as_decimal` | 不装配、不渲染 |
| `report/model_build.py` | `build_account`/`build_team`/`build_screen`/`build_funnel` 四个装配 + `check_team_balance`/`check_funnel`/`self_check_text` 三个自检 | 不做文本格式化 |
| `report/text.py` | 三个格式化原语 `yuan_text`/`ratio_text`/`price_text`（被 brief/wechat/mail 共用，故不放在 model 层） | 不含算式、不取数 |
| `report/brief.py` | 简报 md 第一~五节渲染 + 十节编排（`render_brief`）；并 re-export `SECTION_PREFIX` 供本文件与 `brief_sections.py` 共用（**实测 526 行**） | 不算数 |
| `report/brief_sections.py` | 简报 md 第六~十节渲染（`_section_data` 起至 `_section_closing`），并定义 `SECTION_PREFIX = "## "`（**实测 211 行**）；2026-12-12 由 W173 创建 | 不算数 |
| `report/wechat.py` | 微信 txt 终稿（字段白名单 = Q-07 代码化：只三交易员四人四项，多一个字算违约） | 不算数 |
| `report/mail.py` | 邮件 html 生成 + `mail.log` | 不算数 |
| `report/templates/` | 只渲染，不含算式、不含常量；**允许只留 `.gitkeep`**——渲染用内联格式化不强制建模板文件 | — |

> **与 `plan.md:162-167` 的关系**：原规划是「model 一文件」，本次把 model 层按「结构 / 装配 / 文本」三段内拆，未新增抽象层；三个渲染出口与 `templates/` 维持原样。据此 `report/` 由 4 个 `.py` 变 **8 个（全部已建）**，**这是本节授权的结果，不是实现自选**。
>
> **2026-12-12 二次订正记录（已执行完毕）**：`brief.py` 首版 700 行仍超 Q-23，按同一规则再拆出 `report/brief_sections.py`（第六~十节），`brief.py` 保留第一~五节与 `render_brief` 编排。**本节于 05:02 授权拆分，后端开发工程师 W173 于 05:12 执行完成**：`brief.py` **700 → 526 行**、`brief_sections.py` **211 行**，两者均 ≤600。搬移的 176 行（原 `:517-692`）逐字未变。两次订正合计把 `report/` 从 4 个 `.py` 扩到 **8 个 `.py`（全部已建）**。
>
> **`SECTION_PREFIX` 归属（执行时发现的结构约束）**：该常量被前五节用 6 次、后五节用 5 次。若留在 `brief.py` 而 `brief.py` 又从 `brief_sections` 导入函数，会形成循环导入。故 **`SECTION_PREFIX` 随搬走块落到 `brief_sections.py:33` 定义，由 `brief.py:29` 反向导入**——这是单向依赖，非随意摆放；日后重构不得把该常量挪回 `brief.py`。
>
> **2026-12-12 产物可复现性裁定**：`data/outputs/<d>/复盘简报_<d>.md` 第 3 行与第十节含**生成时刻（含秒）**，导致同日重跑 md5 必变（实测两跑 diff 仅 2 行、全为时间戳）。契约 `csv-contracts.md:188` 与需求 §5.4 均**未要求**简报逐字节可复现，只要求「自证字节数 + 行数 + md5」且与 `_最新` 副本一致（需求 §5.3 末条），故**保持现状不改**。这意味着：`复盘简报` 与 `邮件 html` 的 md5 只在同一次运行内自洽（产物 ↔ `_最新` 镜像 ↔ `mail.log` 取同一次运行的值），**跨次运行不可比**；微信 txt 无时间戳、md5 稳定可比（实测连续两次均 `ba8f370a…`）。
>
> **既有超限文件不在本次处置范围**（实测 `ingest_hub.py` 2214、`check.py` 1363、`cli/commands.py` 1159、`ui/render.py` 903、`data/port_impl.py` 744、`traders/right.py` 663、`traders/addposition.py` 650）：这些是已交付成果，按 C-01 归属各自创建者，另行排期，不得借本次订正回头大改。

---

## 命令 9. `run` — 跑完一整天

```
python -m stockgroup run <YYYY-MM-DD> [--send-mail] [--force]
```

> **2026-12-08（W64）本节重写**：原编排里没有 `collect`（实测 `awk 'NR>=284 && NR<=320' contracts/cli-contracts.md | grep -c collect` 改前 = `0`），而用户 2026-12-08 拍板 UI 首页「启动复盘」按钮要「从数据采集开始一次跑完」（宪章 v1.2 第 1 条第 2 款，`.specify/memory/constitution.md:70`）。故本节把 `collect` 编入 `run`，并新增**进度文件契约**（§9.1，UI 唯一进度来源）。

**阶段编排（2026-12-29 21:33 改：8 阶段；新增派生层两步；邮件阶段已按用户拍板从 run 编排移除）**：

```
lock → 采集行情(collect) → 派生层生产(build-hub) → 派生层灌库(ingest-hub)
     → 数据门禁(check) → 选股(screen) → 交易员决策(traders ×3 并行)
     → 全轮校验(gates) → 报告(report) → skip flag
```

**8 个阶段逐项（阶段名逐字照抄，UI 进度条直接用它当步骤名）**：

> **2026-12-29 21:33 用户拍板**：`run` 不再含「邮件」阶段（原 9 阶段的第 9 阶段）。`--send-mail` 参数与 `report/mail.py` 邮件模块**保留、不删不改**，只是不再由 `run` 调度（`_stage_mail` 不再出现在 `STAGE_NAMES` 与编排中；单独调命令 8 `report --send-mail` 或邮件模块仍可用）。旧口径「9 阶段含邮件」已被推翻，见 `docs/决策/裁定_20261229_去掉邮件阶段.md`。

| # | 阶段名 | 对应能力 | 成功判据 | 失败退出码 |
|---|---|---|---|---|
| 0 | （不是阶段）取锁 | `data/outputs/<d>/.lock`，`O_CREAT\|O_EXCL` | 取到锁 | 取不到 → `2`（见下「取锁失败」） |
| 1 | **采集行情** | 等价命令 12 `collect`（`fetch.collect_all` + `store.ingest_since`） | `fail == 0` 且落盘只数 = 池内只数；`bar` 有该日行 | `1` 参数错 / `2` 抓取有失败 / `3` 源不可用 |
| 2 | **派生层生产** | 等价命令 18 `build-hub <目标日> --only <全 N 键> --out data/hub --src data/collect`（`hubbuild/build.py`；N = `len(DATASETS)` **现算**，2026-12-31 起 14 键 = `universe,tradable_pool,price_index,snapshot,snapshot_etf,indicators,valuation,pct_local,moneyflow,f10,lhb,block,pct_watchlist,audit`） | 命令返回 0；`--json` 的 `datasets` 键集 == `DATASETS`（**现算比较，不得在 runner 写死 12**）且 `as_of` == 目标日；每份当日 `<subdir>/<prefix>_<compact>.meta.json` 的 `as_of` == 目标日 | `1` 用法 / `2` 门禁与契约（含产出校验不过）/ `3` 输入缺失（`data_missing`） |
| 3 | **派生层灌库** | 等价命令 4 `ingest-hub --from <目标日> --to <目标日> --hub-db data/stockgroup_hub.db` | 命令返回 0；stdout 两行 `[ingest-hub]` 摘要可被捕获；目标库为 `config.HUB_DB_PATH`（不是 `--db`） | `1`/`2`/`3` 同上 |
| 4 | **数据门禁** | 等价命令 5 `check`（program 下校验 `config.hub_root()`＝阶段 2 刚产出的 `data/hub`；legacy 下仍校验外部只读根，见下「数据根」） | `FAIL == 0` 且 `mismatch == 0` | `2` 门禁失败 / `3` 数据集缺当日份 |
| 5 | **选股** | 等价命令 7 `screen`（主口径 + `tier_east` 两套） | 两套口径 `A+B+C+D == 可交易池` | `2` 分档不闭合 |
| 6 | **交易员决策** | 等价命令 6 `trader` ×3（`rightlong`/`leftlong`/`right`，并行） | 三份 `trader_<id>_<d>.json` 全部产出且四等式平 | `2` 四等式不平 |
| 7 | **全轮校验** | `pipeline/gates.py`：四式、漏斗闭合、止损计数、禁买期、附件指纹 | 六项全过（FR-155） | `2` 任一不过 |

> **「止损计数」口径（2026-12-19 裁定 R-2/R-3，`docs/决策/裁定_20261219_W273止损计数门禁与买入挂单.md`）**：W268 起 `orders` 是**卖出在前、买入在后**的混装数组（`cli/trader_run.py:994`，下游 `settle-orders` 买入侧按此消费，不得拆开）。故本项只统计 `side == "卖出"` 的离场单，校「卖出挂单数 == `op_type` 为止损数 == `close_reason` 非空数」；`side == "买入"` 的单**不参与**该三数，改校 `op_type == "买入"` 且 `close_reason` 为空串；`side` 缺失或为其它值一律 FAIL「未知方向」，不静默忽略。
| 8 | **报告** | 等价命令 8 `report`（不含发信） | 四份产物齐全且 `self-check` 三项 `OK` | `2` self-check 不过 |
| — | （不是阶段）写 skip flag | `data/tmp/skip_daily_<d>.flag` | — | 写失败不改退出码，只记 stderr |

> **邮件阶段已移出 run（2026-12-29 21:33 用户拍板）**：编排不再有「邮件」这一行，`STAGE_NAMES` 8 项不含「邮件」；`--send-mail` 参数与 `report/mail.py` 模块保留、不删不改，只是不再由 `run` 调度。UI 上不再出现「已跳过（未要求发信）」这一步。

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

**结论（2026-12-29 按用户需求改写；原「不含派生层」结论见下 Q-43 表其推翻注）**：`run` 的 **`bar` 由阶段 1「采集行情」产出**；`run` 的 **`check`（阶段 4）在 `hub=program` 下校验的是阶段 2 刚产出的 `data/hub`（`config.hub_root()`），在 `hub=legacy` 下仍校验外部只读派生层（`data_hub/`）**。因此：

- 「启动复盘」按钮覆盖的是**行情层采集 + 派生层生产（build-hub，数据集数 = `len(DATASETS)` 现算，2026-12-31 起 14）+ 派生层灌库（ingest-hub）+ 全部计算与产出**。派生层写的是本仓库自产目录 `data/hub`（`config.DATA_HUB_BUILT_DIR`）与自有库 `data/stockgroup_hub.db`（`config.HUB_DB_PATH`），**本程序对 `D:\AI文档\BOT` 一个字节都不写**（宪章与 P-01）。
- `hub=legacy` 时，阶段 2「派生层生产」与阶段 3「派生层灌库」记 `SKIP`（2026-12-29 开发经理拍板 Q-2：`config.source_of("hub") != "program"` 时不调 build-hub/ingest-hub、不写 `data/hub`，legacy 以外部只读 `data_hub` 为准），阶段 4 的 `check` 仍校验外部只读根。
- 若 `hub=program` 且采集落盘的 `data/collect/meta.json` 的 `as_of` ≠ 目标日（非交易日或源尚未出当日数据），阶段 2 的 `build-hub` 会在 `_validate_src` 以 `3` 退出，`run_progress.json` 的 `error.code` 记 `data_missing`、`stage="派生层生产"`，下游保持 `PENDING`、不回落 legacy。UI 此时显示「派生层未就绪…」，**不得**把它显示成程序故障。

**开发经理裁定（2026-12-12，三条全部已定，编号 Q-43/Q-44/Q-45；不再是待确认项）**：

| 编号 | 问题 | 裁定 | 理由 |
|---|---|---|---|
| **Q-43** | 「从数据采集开始」是否应含派生层（`data_hub` 构建） | ~~**不含**。`run` 覆盖行情层采集 + 全部计算与产出，派生层仍由外部（数据整理员）产出~~ → **已被用户 2026-12-29 需求推翻**（`docs/需求/需求_20261229_按钮链路接入派生层.md`，用户原话「把 collect→build-hub→ingest-hub 一并接进按钮链路」）：`run` 现含派生层生产与派生层灌库两步（阶段 2、3，8 阶段编排序见上表；2026-12-29 21:33 起邮件阶段已移出 run）；派生层写本仓自产目录 `data/hub` 与 `data/stockgroup_hub.db`，仍不写 `D:\AI文档\BOT` | 用户 2026-12-29 19:21 新需求取代原裁定；设计见 `docs/架构/设计_20261229_按钮链路接入派生层.md` |
| **Q-44** | 是否让 `run` 把 `check` 指向本仓库 `data/collect/` | **不指向**，维持现状 | `check` 验的是派生层不是行情层，指向 `data/collect/` 在本前提下毫无意义，且会破坏 P-03 七天并行期「以旧产出为准」的前提 |
| **Q-45** | UI 按钮触发（无 `--send-mail`）的 `run` 是否写 skip flag | **写**。语义按原契约不变：全部阶段 `OK`/`SKIP` 即写 `skip_daily_<d>.flag`；2026-12-29 21:33 起 run 不再含邮件阶段，`--send-mail` 的「邮件实发」附加条件不再适用 | 同一日数据不变，重跑无产出差异；挡住重复跑是正确行为。UI 须把该状态显示为「当日已完成」并给「强制重跑」入口（即 `--force`），不许显示「什么都没发生」 |

以上三条不再需要用户拍板——都是工程内部边界，与用户可感知行为无关。**若日后用户要求「按钮一键到底含派生层」，那是新需求，走需求单，不许在本契约内扩范围。** → **2026-12-29 用户已提该需求**（`docs/需求/需求_20261229_按钮链路接入派生层.md`）：Q-43 已推翻，派生层生产/灌库两步已纳入 `run`（8 阶段，2026-12-29 21:33 去邮件阶段）；Q-44、Q-45（`--send-mail` 条件随邮件阶段移出 run 而不再适用）见上表。

**取锁失败（`lock`）的处置 —— 与进度文件强相关，缺一即错**：

- 取锁失败时**一个字节都不写**：不写 `run_progress.json`、不写 `FAILED.json`。理由：进度文件是**当日唯一**的进度视图，第二个进程若在取锁前先写一版 `RUNNING`，会把正在跑的那份覆盖成「刚启动、零阶段」，UI 上表现为进度条突然归零——比不显示更坏。
- 只在 stderr 打持锁 PID 与取锁时间，退出码 `2`。
- 进度一律以**持锁进程**写的那份为准；UI 判「是否正在运行」用 `.lock` 存在 + 进度文件 `overall_status == "RUNNING"` **两个条件同时成立**，缺一个都不算在跑。

**行为要点（原有四条语义一字不动，只补第 1 条的目录前置）**：
- **先取 `data/outputs/<d>/.lock`**（`O_CREAT|O_EXCL`），已存在则拒绝并报持锁 PID/时间。取锁前须 `mkdir(parents=True, exist_ok=True)` 建出 `data/outputs/<d>/`——否则首个 run 会因目录不存在而取不到锁。
- 任一阶段 `GateFailure` → 立即停，写 `FAILED.json`，**下游一个都不跑**。
- `--force` 只跳过 `skip_daily_<d>.flag` 检查，**不跳过任何门禁**。
- 全部阶段 `OK`/`SKIP` 即写 `tmp/skip_daily_<d>.flag`（2026-12-29 21:33 起 run 不再含邮件阶段，不再有「邮件实发」条件；`--send-mail` 参数保留但 run 不调度邮件，见命令 9 阶段表）。

#### 9.0.1 陈锁（stale lock）处置

**背景（2026-12-12 开发经理实测复现）**：`run` 被强杀（如 `timeout` 到期、Ctrl-C 后进程死亡、断电）会留下 `data/outputs/<d>/.lock` 里的 `pid=<N>`。此后每次重跑都被挡在「当日已有进程在跑」，而该 PID 早已不存在——**用户被自己的残留锁永久锁死当日复盘**，只能手动删文件才能恢复，且没有任何提示告诉他该删哪个文件。

**判定规则（三条，全部满足任一即为陈锁）**：

| # | 条件 | 实现要点 |
|---|---|---|
| S-1 | **PID 不存在** | 运行时不存在该 PID 的进程。Windows 可用 `ctypes` 调 `OpenProcess`（`PROCESS_QUERY_LIMITED_INFORMATION`）判 `INVALID_HANDLE_VALUE`；**不许引第三方依赖**（`psutil` 不在 vendor 里） |
| S-2 | **PID 被复用** | 该 PID 存在，但其进程创建时间**晚于**锁文件记录的 `at=` 时间——说明是另一个进程碰巧占了这个号，不是原持锁者 |
| S-3 | **锁文件内容不可解析** | 读不出 `pid=` 或 `at=`（半截写入、非法字符） |

**陈锁时的行为（三条硬约束）**：

1. **不自动删锁、不自动接管**。理由：两个进程同跑会互相覆盖 `run_progress.json`，UI 上进度条会来回跳，比停下来更坏；自动删锁还有「误删活进程锁」的风险。此口径与 `:517` 的 UI 侧「只提示、不删锁、不自动重跑」一致。
2. **message 必须明确告知怎么修**，不能只说「已有进程在跑」。固定形态：
   ```
   [run] 取锁失败：持锁进程 pid=20300 已不存在（陈锁），可删除 data/outputs/20261211/.lock 后重跑
   ```
   陈锁要说出「陈锁」二字与「可删除 <完整相对路径> 后重跑」；**非陈锁**（PID 存活）则输出 `[run] 当日已有进程在跑，取锁失败：pid=<N> at=<时间>`，不带「陈锁」也不给删除建议。
3. **退出码仍为 `2`**，且仍然**一个字节都不写**（S-1~S-3 只影响 message，不影响「取锁失败不写进度文件」那条）。

**为什么不做「自动接管」**：判定「上一个进程真死了」与「进程正卡在长 IO 里」在操作系统层面无法可靠区分（PID 存活但无响应的情况常见于等网络）。宁可让用户手动删一次，也不要冒两个进程同时写进度文件的风险。

#### 9.0.2 `--commit`：run 是否把卖出决策落库

用法：`python -m stockgroup run <YYYY-MM-DD> [--send-mail] [--force] [--commit]`

语义：缺省 `false`。不加时与实现前逐字节一致（不开额外连接、不取快照、不写任何表）。加 `--commit` 时，阶段 6「交易员决策」（2026-12-29 8 阶段编排：阶段 6 不变，去邮件后编号 1~8；原 9 阶段排 6、再原七阶段排 4）在产出三份载荷之后，把当日**已定价的卖出决策**落库；写入范围 / 判据（`price_cents is not None and deferred is False`）/ 事务 / 幂等与命令 6 `trader --commit` 完全相同，实现在 `stockgroup/cli/trader_run.py::_commit_sells`，`pipeline/runner.py` 只转调不重写（分层铁律）。

与 `trader --commit` 的关系：同一份落库实现、同一条判据、同样的 `BEGIN IMMEDIATE`（契约 `ledger-write-contracts.md` §4.1）。区别只在入口——`trader --commit` 一账户一次；`run --commit` 一轮覆盖 rightlong/leftlong/right 三账户，每账户各自独立事务，一个账户失败不影响另两个已提交的部分（与 §2.3.4 P-6「逐笔独立事务」同口径）。幂等：重跑同日 + `--commit` 不产生第二行（七元组判重），回执如实报 skip 数。

退出码：落库失败（`GateFailure` 持仓行缺失/超卖/账户行缺失，或 `sqlite3.IntegrityError`）→ 阶段 6 记 `FAIL`、`error.code = gate_failure`、退出码 `2`，下游一个都不跑。落库成功或全 skip → 阶段 6 仍 `OK`，退出码不变。

可观测：① 阶段 6（交易员决策）的 message（落在 `run_progress.json` 的 `stages[].message`、`--json` 的 `stages[].detail`）在 `--commit` 时追加 `commit trade=<带符号增量> holding=<带符号增量> ratchet=<带符号增量> stopcount=<带符号增量> cash=<三账户现金合计带符号增量分>`（例：`commit trade=+1 holding=-1 ratchet=-1 stopcount=-3 cash=+6130091`；清仓会减 `holding` 行并删 `ratchet`/`stopcount` 行，故增量可为负）；② `--json` 顶层多 `commit` 对象 `{"enabled":true,"tables":{...},"cash_cents":<int>,"receipts":{"insert":N,"skip":N}}`，关闭时 `{"enabled":false}`；`cash_cents` 为**三账户现金合计增量（整数分）**，实测 `pipeline/runner.py:1088` 给 int（2026-12-19 裁定 R-3 订正：原写 `{...}` 字典，与实现不符，按实现改正文）；③ 不加 `--commit` 时四表与 `account.cash_cents` 逐项不变（回归用例断言六项全等）。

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
| `current_stage` | string\|null | 当正在跑的阶段名（必须是上表 8 个阶段名之一）；未开始或已结束为 `null` |
| `overall_status` | string | 枚举 `NOT_STARTED`/`RUNNING`/`SUCCESS`/`FAILED`，取值见下 |
| `exit_code` | int\|null | 已结束填真实退出码；运行中为 `null` |
| `error` | object\|null | 失败时 `{"stage": "数据门禁", "code": "gate_failure", "message": "FAIL=3 mismatch=0"}`；否则 `null` |
| `stages` | array | **开跑前一次性预置 8 项，全部 `PENDING`**（UI 才能算百分比分母），逐项推进 |
| `stages[].name` | string | 阶段名，逐字取 8 个之中 |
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
      "name": "派生层生产",
      "status": "OK",
      "started_at": "2026-12-04 11:45:15",
      "finished_at": "2026-12-04 11:52:22",
      "elapsed_sec": 426.6,
      "message": "12 datasets, gaps=7"
    },
    {
      "name": "派生层灌库",
      "status": "OK",
      "started_at": "2026-12-04 11:52:22",
      "finished_at": "2026-12-04 11:52:44",
      "elapsed_sec": 21.5,
      "message": "写入 1 个交易日"
    },
    {
      "name": "数据门禁",
      "status": "OK",
      "started_at": "2026-12-04 11:52:44",
      "finished_at": "2026-12-04 11:53:07",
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
    }
  ]
}
```

**失败样例（`数据门禁` 挂在阶段 4，下游阶段保持 `PENDING` 而非 `SKIP`；序列含 8 阶段，阶段 2/3 为 2026-12-29 新增，2026-12-29 21:33 起不含邮件阶段）**：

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
      "name": "派生层生产",
      "status": "OK",
      "started_at": "2026-12-04 11:45:15",
      "finished_at": "2026-12-04 11:52:22",
      "elapsed_sec": 426.6,
      "message": "12 datasets, gaps=7"
    },
    {
      "name": "派生层灌库",
      "status": "OK",
      "started_at": "2026-12-04 11:52:22",
      "finished_at": "2026-12-04 11:52:44",
      "elapsed_sec": 21.5,
      "message": "写入 1 个交易日"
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
    }
  ]
}
```

> **下游为什么记 `PENDING` 而不是 `SKIP`**：`SKIP` 在本契约里只有一个含义——「这一步按参数要求本就不该跑」（如 `hub=legacy` 时派生层生产/灌库两阶段记 `SKIP`；2026-12-29 21:33 起邮件阶段已移出 run，不再有「未给 `--send-mail` 的邮件段」这一 `SKIP` 来源）。上游失败导致下游不跑不是「本就不该跑」，用 `SKIP` 会让 UI 显示成「正常跳过」，掩盖了失败。**这条不许为了让 UI 好看而改。**

**退出码**：`run` 不新造退出码，一律透传失败阶段的码（`1`/`2`/`3`，语义见附录 B）。全部成功为 `0`。

**期望输出**：
```
[run] 2026-12-04 lock acquired pid=12345
[run] 采集行情     OK  stocks=4606 etf=5 index=6 fail=0
[run] 派生层生产   OK  12 datasets, gaps=7
[run] 派生层灌库   OK  写入 1 个交易日
[run] 数据门禁     OK  mismatch=0 FAIL=0
[run] 选股         OK  main A=8 B=39 C=40 D=4336 sum=4423
[run] 交易员决策   OK  rightlong leftlong right
[run] 全轮校验     OK  4 equations balanced, funnel closed
[run] 报告         OK  4 files
[run] skip flag written
[run] total elapsed 1032s
```

**验收**：退出码 `0`，`total elapsed < 1500s`（25 分钟，需求 §5.2 窗口）；`data/outputs/<d>/run_progress.json` 存在且 `overall_status == "SUCCESS"`、`stages` 长度为 `8`（含 `派生层生产`、`派生层灌库`；2026-12-29 21:33 起不含邮件阶段）、`finished_at` 非 `null`。

> **风险注记（2026-12-29，开发经理 Q-1 拍板）**：性能预算保持 **25 分钟不变**、不改性能目标；常态实测 352.5 s（采集 263.9 s）+ build-hub 426.6 s + ingest-hub 21.5 s ≈ **800.6 s ≈ 13.3 分钟**，作为验收口径；最坏组合（采集 910 s + build-hub 675 s + 其余 ≈90 s ≈ **28.3 分钟**）可能超预算，列为已知风险项、**不写成已通过**（依据见 `docs/架构/设计_20261229_按钮链路接入派生层.md` §八）。

> 上面成败两个样例里的 `elapsed_sec`（914.6 / 23.1 / 42.4 / …）**是据实测耗量取值的示意数，不是判据**：`collect` 段取自 W35 全量真跑 914.58 s（本文 `:434`），其余各段**尚无实测**（`screen`/`report`/`gates` 均未实现，见 D.7）。判据只有「`total < 1500s`」一条。

---

## 命令 10. `caliber-diff` — 口径对比

```
python -m stockgroup caliber-diff <d1> <d2>
```

**行为**：逐项比对两个日期的 `caliber` 表版本（同日已有多行时按 `effective_date <= 该日` 取每项最新一行），**逐项**判定可比性，任一可比项不一致即整体标 `NOT COMPARABLE`。**不许整日一刀切**——某一项一致不代表全部可比。

**要比对的 `item` 集合必须现查，不许写死**：`SELECT DISTINCT item FROM caliber`。`004_建口径表.sql` 落库后为 7 个 `item`（下表 6 个 2026-12-05 拍板项 + 1 个历史漂移项 `m1_20d_source`），但**数量会随拍板增长**，实现里不得出现任何 `item` 名常量或 `range(6)`。

| `item` | 首个 `effective_date` | 可比性影响 |
|---|---|---|
| `snapshot_price_cols` | `2026-12-04` | 跨该日**价格列与量能列不可比**（价格来自 Wind、成交额/换手/量比来自腾讯） |
| `leftlong_time_stop` | `2026-12-05` | 跨该日**左长离场判定不可比**，不得据 60 日规则的历史差异判 FAIL |
| `wechat_final_writer` | `2026-12-05` | 只影响产物形态，不影响数值可比性 |
| `pct_watchlist_cap` | `2026-12-05` | 只影响名单断言，不影响数值可比性 |
| `valuation_table_set` | `2026-12-05` | 只影响契约校验范围，不影响数值可比性 |
| `migration_segment_policy` | `2026-12-05` | 只影响回放区间口径 |
| `m1_20d_source` | `2026-11-30` | 四次历史漂移，四天四口径，任意两天不可互比 |

**逐项判定算法（五类，逐字照此实现，不许另创口径）**：对上面现查出的每个 `item`，分别取两日的有效行（`effective_date <= 该日` 的最新一行），按状态归类：

| 两日状态 | 分类 | 计入字段 | 是否判不可比 |
|---|---|---|---|
| 两日**都无**有效行 | `ABSENT` | 只计入 `items_absent` | 否 |
| 两日都有，`value` 相同 | `SAME` | 计入 `items_compared` | 否 |
| 两日都有，`value` 不同 | `CHANGED` | 计入 `items_compared` 与 `changed` | **是** |
| 左日无有效行、右日有 | `APPEARED` | 计入 `changed`（**不计入** `items_compared`） | **是** |
| 左日有、右日无 | `DISAPPEARED` | 计入 `changed`（**不计入** `items_compared`） | **是** |

字段定义：`items_total` = `SELECT COUNT(DISTINCT item) FROM caliber`；`items_compared` = `SAME` + `CHANGED`；`changed` = `CHANGED` + `APPEARED` + `DISAPPEARED`；`items_absent` = `ABSENT`。

**自检用五类分区式（2026-12-12 第二次订正，唯一正确的恒等式）**：

```
SAME + CHANGED + ABSENT + APPEARED + DISAPPEARED == items_total
```

**不成立即实现 bug，按 `GateFailure`（退出码 2）报，不许静默通过。**

> ⚠️ **原式 `items_compared + items_absent == items_total` 是错的，已作废，任何人不得再照它实现**。原因：`items_compared` 只含 `SAME + CHANGED`，而 `APPEARED`/`DISAPPEARED` 按上表**只计入 `changed`、不计入 `items_compared`**，却同样占着 `items_total` 一格。于是只要出现一项 `APPEARED` 或 `DISAPPEARED`，原式必然不等。现库数据可反向证明：`2026-12-03 vs 2026-12-04` 实测 `compared=1 absent=5`，`1+5=6≠7`，差的正是 `snapshot_price_cols` 那一项 `APPEARED`。**同一天比对时（无 APPEARED/DISAPPEARED）原式恰好成立**（`12-04 vs 12-04` 实测 `compared=2 absent=5`，`2+5=7` ✓）——所以这个错只会在跨换源日/跨首次生效日才暴露，属于「平时看不出来、一到关键用例就误报」的类型。
>
> 若要保留原来那个更直观的写法，只能用**限定制**：`APPEARED + DISAPPEARED == 0` 时，`items_compared + items_absent == items_total` 成立；一旦出现这两类，必须改用上面的五类分区式。实现里可以两条都写（先无条件查五类分区，再在无 APPEARED/DISAPPEARED 时顺带查原式），但**不许只写原式**。

> **本节 2026-12-12 订正理由（原示例与库内真实数据不符，照原示例实现必然跑不通）**：①原写「必须比对的六个 item」，实际库内 `COUNT(DISTINCT item)` = **7**；②原示例 `items_compared=6`，而实测 `2026-12-03` 当日只有 **1** 个 item 有生效行（`m1_20d_source`），其余 6 项要到 `2026-12-04`/`12-05` 才首次生效，根本进不了「两日都有」的口径；③原示例 `'tencent_all' -> 'wind_first_5cols_tencent_rest'` 左值在表里**不存在**（12-03 无 `snapshot_price_cols` 行），实为「右日首次出现」即 `APPEARED`；④原示例 `m1_20d_source 'east_only' -> 'wind_primary_east_fallback'` 两个值都不对，`2026-11-30` 实为 `east_full`、`2026-12-01` 实为 `east_degraded_1497`；⑤原「影响: 12-01 A=18 只中仅 2 只留存, 新进 12 只」是 12-02→12-03 的漂移，被错贴到 11-30 vs 12-01 的输出里。以上五处均按 2026-12-12 库内实测订正，下表三个示例的计数可用附注命令逐条复算。

**示例的复算命令**（任何人对本节数字有疑，跑这段即可，不必信本文）：

```bash
python -c "
import sqlite3; c=sqlite3.connect('data/stockgroup.db')
rows=list(c.execute('select effective_date,item,value from caliber order by effective_date,id'))
def eff(d):
    out={}
    for ed,i,v in rows:
        if ed<=d: out[i]=v
    return out
for d in ('2026-10-19','2026-11-30','2026-12-01','2026-12-03','2026-12-04','2026-12-05'):
    e=eff(d); print(d, len(e), sorted(e.items()))
"
```

**期望输出（2026-12-03 vs 2026-12-04，必测用例——恰在换源前一日 vs 换源当日）**：
```
[caliber-diff] 2026-12-03 vs 2026-12-04
[caliber-diff] items_total=7 compared=1 changed=1 absent=5
[caliber-diff] APPEARED(2026-12-04): snapshot_price_cols '-' -> 'wind_first_5cols_tencent_rest'
[caliber-diff] RESULT: NOT COMPARABLE — 1 项口径在 2026-12-03 与 2026-12-04 之间不同，拒绝输出对比表
```
退出码 `2`。计数来源：`compared=1` 是 `m1_20d_source`（两日同为 `wind_primary_east_fallback`）；`changed=1` 是 `snapshot_price_cols` 属 `APPEARED`；`absent=5` 是另外五项要到 12-05 才生效。**上面这五行是 2026-12-12 W176 实现的真实输出，已逐字核对**。

> ⚠️ **2026-12-12 第二次订正：删掉原示例的 `SCOPE:` 行，统一走「拒绝输出对比表」**。原此处写 `SCOPE: 快照价格列(...) 与 amount/turnover_rate/... 不同源` + `RESULT: NOT COMPARABLE — 仅限价格列与量能列；筛选结论可比但须并列标注「快照已换源」`，而 `2026-11-30 vs 2026-12-01` 那段写 `RESULT: NOT COMPARABLE — 拒绝输出对比表`——**同一场景两种后缀，实现无法同时满足**。取「拒绝输出对比表」的理由：①`SCOPE:` 那行要说出「哪几列不同源」，必须硬编码 `snapshot_price_cols` 这个 item 名与它的列清单，而本节开头明令「实现里不得出现任何 item 名常量」，两条自相矛盾；②「筛选结论可比但须标注」是**业务判断**，程序没有依据替人下这个结论——它只知道口径变了，不知道变了之后结论还算不算数。业务侧的「快照已换源须并列标注」仍由 `screen` 产物与报告层承担，不在 `caliber-diff` 的职责里。`snapshot_price_cols` 的影响面另在本节上方表格与 `data-model.md` §2.7 有完整记载，没有信息丢失。

**期望输出（口径不同时）**：
```
[caliber-diff] 2026-11-30 vs 2026-12-01
[caliber-diff] items_total=7 compared=1 changed=1 absent=6
[caliber-diff] CHANGED: m1_20d_source 'east_full' -> 'east_degraded_1497'
[caliber-diff] RESULT: NOT COMPARABLE — 1 项口径在 2026-11-30 与 2026-12-01 之间不同，拒绝输出对比表
```
退出码 `2`。计数来源：两日只有 `m1_20d_source` 有生效行且值不同，其余六项两日都无。五类分区式核对：`SAME 0 + CHANGED 1 + ABSENT 6 + APPEARED 0 + DISAPPEARED 0 = 7` ✓。**注意 `compared` 与 `CHANGED` 不是两拨数**——`compared = SAME + CHANGED`，本例 `SAME=0`，所以 `compared=1` 指的就是那一项 `CHANGED` 本身，两者不能相加。**这四行是 W176 真实输出，逐字核对**。

**期望输出（口径相同时，以 2026-12-04 vs 2026-12-04 为例——W176 真实输出，逐字核对）**：
```
[caliber-diff] 2026-12-04 vs 2026-12-04
[caliber-diff] items_total=7 compared=2 changed=0 absent=5
[caliber-diff] RESULT: IDENTICAL — 口径逐项一致，可跨日比较
[caliber-diff] main: A 8 -> 8  B 39 -> 39  C 40 -> 40  D 4336 -> 4336  sum 4423 -> 4423
[caliber-diff] east: A 1 -> 1  B 2 -> 2  C 3 -> 3  D 4417 -> 4417  sum 4423 -> 4423
[caliber-diff] 标的进出（main 档）: A 档新增 0 只 / 移出 0 只；全部档位变化 0 只
[caliber-diff] note: 逐只明细只列 A 档进出，B/C/D 档位变化只计只数
```
退出码 `0`。计数来源：12-04 当日有生效行的是 `m1_20d_source`（`wind_primary_east_fallback`）与 `snapshot_price_cols`（`wind_first_5cols_tencent_rest`）两项，同日比对必为 `SAME`，故 `compared=2`；其余五项到 12-05 才生效，`absent=5`；`2+0+0+5+0=7` ✓ 五类分区式成立。**`RESULT: IDENTICAL` 在第 3 行不是首行**（第 2 行是计数行）——上面这七行是实际形态。

数据来源固定为 `data/outputs/<YYYYMMDD>/screen_<YYYYMMDD>.json`（两日的 `main`/`east` 分档数）与 `全量明细_<YYYYMMDD>.csv`（逐只进出）——**不许重新跑一遍 `screen`**。任一天的上述产物缺失 → 退出码 `3`（数据没到），不许输出空表冒充「无变化」。

**同日（d1 == d2）**：按上表全部落 `SAME`/`ABSENT`，必为 `IDENTICAL`、退出码 `0`。同日也要正常打印 `items_total` 与 `compared`，不许特判成「直接返回 0」——那会让「表被清空」与「口径未变」看起来一样。

> ⚠️ **`m1_20d_source` 是历史漂移行，不在六个「2026-12-05 拍板项」里**：它属于需求 §7 表里「已经真实发生过」的四次口径漂移（11-30 `east_full` / 12-01 `east_degraded_1497` / 12-02 `east_degraded_1108` / 12-03 `wind_primary_east_fallback`），`data-model.md` §2.7 已把它列为「另须补的四行历史漂移」。`004_建口径表.sql` 已把这四行一并 `INSERT OR IGNORE` 落库（实测 `caliber` 表 10 行 / 7 个 `item`）。**取值规则**：`caliber-diff d1 d2` 对每个 `item` 取「`effective_date <= 该日` 的最新一行」作为该日有效口径——不许假设表里只有一行。

---

## 命令 11. `bench` — 性能与迁移边界自证

```
python -m stockgroup bench [--with-ingest] [--db <行情层库>] [--hub-db <派生层库>] [--json]
```

**双库前提（用户 2026-12-12 拍板「拆两个库，各判各的，同时单库判据放宽到 800 MB」）**：

| 库 | 缺省路径 | 装什么 | 谁写 |
|---|---|---|---|
| **行情层库** | `data/stockgroup.db`（`config.DB_PATH`） | `bar` / `account` / `trade` / `holding` / `ratchet` / `stopcount` / `caliber` | `collect` / `ingest` / `trader` |
| **派生层库** | `data/stockgroup_hub.db`（`config.HUB_DB_PATH`） | `universe` / `tradable_pool` / `snapshot` / `snapshot_etf` / `valuation` / `valuation_percentile` / `valuation_watchlist` / `moneyflow` / `price_index` / `f10` / `f10_board` / `financial_*` / `event_*` / `policy` / `ingest_gap` | `ingest-hub` |

**为什么拆**：①两层混写会让「缺哪一层」无法定位，12-03 那次「口径换血」事故就是这么来的；②体积互不挤占——行情层实测 409.6 MB、派生层实测 320.8 MB，混成一个库实测 730.1 MB，早超原 500 MB 线。**两个库都要先跑 `init`**（同一个 `init` 建全部 33 表，两库结构一致，只是各自往里灌不同层的行）。

**`--db` 与 `--hub-db` 都可单独指定**；只给 `--db` 时 `--hub-db` 仍取缺省 `data/stockgroup_hub.db`。派生层库不存在时，B-8 与任何依赖派生层的判据记 `SKIP`（不是 `FAIL`），message 须写明「派生层库不存在，先跑 `init --db <hub_db>` 再 `ingest-hub`」。

**共同前提（2026-12-12 立，三条，缺一即实现错误）**：

1. **所有判据必须从目标库现算再判线**，实现里不得出现任何具体日期、行数、码数常量。下面「实测基线」只是给人对照用的记录，**不是断言预期**。
2. **`bench` 默认全程只读**（连接用 `mode=ro` 或至少不开写事务）。`bench` 不进 `run`，也不会被 UI 定时调，没有理由让它写库。唯一例外见下条。
3. **灌库耗时与库体积项**：库体积可只读量（`os.path.getsize`）；**灌库耗时默认记 `SKIP`**（理由：跑一遍全量灌库要 82 s 以上且会写库，把只读的自证命令变成写库命令，副作用与收益不成比例）。要真测得显式给 `--with-ingest`，此时**必须**在临时库上跑（`--db tmp/bench_<pid>.db`），跑完删除，**绝不在生产库上重灌**。未给 `--with-ingest` 时该行固定输出 `ingest SKIP (未给 --with-ingest；库体积另由 db_size_mb 现量)`。

**九项判据（逐项，`PASS`/`FAIL`/`SKIP` 三态，任一 `FAIL` → 退出码 `2`；全部 `PASS` 或 `SKIP` → `0`）**：

| # | 判据 | 判线 | 说明 |
|---|---|---|---|
| B-1a | `db_size_mb`（**行情层库**） | `< 800 MB` | 现量 `--db` 指向的库：**主库 + `-wal`，不含 `-shm`**，`round(x, 1)` |
| B-1b | `hub_db_size_mb`（**派生层库**） | `< 800 MB` | 现量 `--hub-db` 指向的库，口径同 B-1a；**库不存在记 `SKIP`** |
| B-2 | `ingest_elapsed_sec` | `< 180 s` | 默认 `SKIP`；`--with-ingest` 才在临时库真测 |
| B-3 | `date_range` | `MIN` 早于有效截面起点、`MAX` 等于库内最新交易日、`daily_codes` = `COUNT(DISTINCT code) WHERE kind='daily'` | 三个值全须现算；**查行情层库** |
| B-4 | `sparse_tail` | `days` = `distinct_trade_date − 640`；`rows` = 稀疏日行和；`max_codes_per_day` = 稀疏日最大码数 | **口径固定 `kind='daily'`**，不许混 `etf`/`index`；**查行情层库** |
| B-5 | `same_code_check` | `index` 与 `daily` 同码在最新交易日收盘价**不相等** | 相等即说明 `kind` 没生效、指数被个股覆盖；**查行情层库** |
| B-6 | `last_day_close` | 最新交易日 `kind='daily'` 行数 > 0，且 `<` 全池 daily 码数（差额即停牌，允许为 0） | 现算，不写死；**查行情层库** |
| B-7 | `query` | 单只 250 根 `< 1 s`；全池截面前 `cross-section latest` `< 2 s` | 现测 `time.perf_counter()`；**查行情层库** |
| B-8 | `valuation_percentile distinct_as_of` | 表存在则要求 `> 0` 天；**表不存在或派生层库不存在记 `SKIP`** 并在 message 里点名缺哪几条迁移 | **查派生层库** `--hub-db` |

**为什么判线从 500 MB 放宽到 800 MB**：用户 2026-12-12 明令。依据是实测——行情层 409.6 MB（其中 `bar` 表 248.5 MB + 索引 `uk_bar_kind_code_trade_date` 101.5 MB + `idx_bar_trade_date` 59.3 MB）、派生层 320.8 MB，单库混装 730.1 MB。800 MB 让两库各自都有余量。**`plan.md:43`/`:47` 的「< 500 MB」须同步改为 `< 800 MB`（双库各判）**。

**开发经理裁定（2026-12-12，两条，W177 提出，均已定）**：

| # | 问题 | 裁定 | 理由 |
|---|---|---|---|
| **库体积口径** | B-1 是否把 `-shm` 算进体积 | **不算**。只算主库 + `-wal` | `-shm` 是 SQLite 的共享内存页索引缓存，**每次打开库重建**、大小与本机页配置绑定（本机恒 32768 B），与库数据量无关。把它算进体积会让同一库在「刚打开」与「刚关闭」时给出不同数字，判据失去意义。`-wal` 要算，因为它是真实未合并数据 |
| **只读自证口径** | 验收用什么证明「bench 没写库」 | **以「主库 + `-wal` 的字节数与 mtime 前后完全不变」为准**；`-shm` 的 mtime 变化**不算违约** | `mode=ro` 无法阻止 SQLite 触碰 `-shm`（打开库就要建/读页索引）。只有 `immutable=1` 能不碰，但那会在别的进程正写库时读到脏数据——为了一个 mtime 换来正确性风险，不划算。故验收命令必须**显式只比主库与 `-wal`** |

**2026-12-12 实测基线（双库，只作对照记录，不是断言）**：

```
【行情层库 data/stockgroup.db】db_size_mb=409.6  schema_version=14 表=33
bar 总行数=2907316  distinct_trade_date=737  MIN=2023-11-28  MAX=2026-12-11
daily 码数=4606  etf 码数=5  index 码数=6
最新交易日 2026-12-11：daily 4600 行（停牌 6）/ etf 5 / index 6
稀疏日 97 天（distinct 737 − 640），行和 4358 / max_codes_per_day 723
有效截面起点 = 2024-04-24（随窗口滚动）
same_code_check：index 000001=362910 vs daily 000001=1210（不相等 → PASS）

【派生层库 data/stockgroup_hub.db】hub_db_size_mb=320.8  schema_version=14 表=33
universe=119756  tradable_pool=110572  snapshot=119756  valuation=110544
valuation_percentile=59878 行 / 13 个 distinct as_of  moneyflow=119756  price_index=119756
ingest_gap=77 条（区间 20261106~20261211）
```

**为什么行情层库体积从 409.3 涨到 409.6、行数从 2907003 涨到 2907316**：2026-12-12 开发经理核对命令可用性时误跑了一次 `init` + `ingest`（未加 `--db` 防护），把该库从 `schema_version` 6 升到 14、表 8 张变 33 张、`bar` 补入 12-10/12-11 两日。**数据未损坏**（`ingest` 是幂等增量），派生层 007~014 只是建了空表。此事件已如实登记，不影响判据设计。

**已知缺口（必须如实记 `SKIP`，不许假装 PASS）**：**派生层库不存在时**，B-8 记 `SKIP` 并点名「先跑 `init --db data/stockgroup_hub.db` 再 `ingest-hub`」。若派生层库存在但 `valuation_percentile` 表为空（`distinct_as_of=0`），B-8 记 `FAIL`——这与「表都没建」性质不同：表建了却没灌数，说明 `ingest-hub` 没跑或跑失败，属数据问题。`bench` 不得把「库/表不存在」判成 `FAIL`，那会让「迁移没跑」看起来像「性能不达标」，两者处置完全不同。

> **上一版（2026-12-05 的八行示例）作废**，原因逐条登记：①它把 `2906532` 行、`82.67 s`、`409.2 MB`、`2026-12-04`、`2024-04-17`、`92` 天、`307138`/`845` 全写成了断言常量，而这些都会随交易日滚动（2026-12-10 已实测漂到 `2907003`/`735`/`2026-12-09`/`2024-04-22`/`95` 天/`363507`/`1208`）；②它没有 `SKIP` 态，导致「表没建」只能被误判成 `FAIL`；③它默认会真跑一遍全量灌库，违背只读原则。**本节的 `days` 与 §D.7 的 `735` 不矛盾**：`days` 是「稀疏日数」= `distinct − 640`，`735` 是 `distinct trade_date` 本身，两者相差恒为 640。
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

**为什么 `bench` 要连迁移边界一起验**：全量迁移后的边界值（`MIN`=2023-11-28 但只有 1 只、**有效截面起点（随窗口滚动，2026-12-12 实测为 2024-04-22）**、daily 码数 4606、最新日 4602 行、分位 8 天）是**历史回放的所有日期计算的前提**。只测性能不测边界，就会出现「跑得很快但回放区间是错的」——那比跑得慢危险得多。`same_code_check` 是为了证明 `kind` 列真的生效、指数没被个股覆盖；`sparse_tail` 那一行是为了证明早期 95 天稀疏段没被当成全池截面（这 95 天里 `2023-11-28`~`2024-04-16` 只有 1 只、`2024-04-17/18/19` 分别是 450/570/725 只，全都不是全池）。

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

## 命令 13. `ui` — 起本机看板服务（只绑回环）

> **当前实现状态（2026-12-15 W238 实测重校，如实标注，勿当成已有功能）**：
> - **`python -m stockgroup ui` 已注册**（2026-12-15 W238）：`cli/parser.py:332-351` 的 `ui` 子命令只挂 `--port`（int，default `ui.DEFAULT_PORT`=8765）与 `--quiet`，内部转调 `stockgroup.ui.server.main`，**不另写启动逻辑**。实跑 `ui --port 0 --quiet` → 打两行 `stockgroup 看板已启动：http://127.0.0.1:<系统分配端口>/` 与 `只绑回环 127.0.0.1，Ctrl+C 结束。`，退出码 0（用 `timeout` 截停验证过）。
> - **参数非法退出码是 1，不是 argparse 默认的 2**（W238 偏差，已实测）：`ui --port abc`、`ui --port 70000`、`ui --host 0.0.0.0` 三条实测都退 **1**——本仓 `_ArgumentParser.error()` 把解析期错误统一转 `UsageError` → 退 1（见 `cli/__init__.py:199-244`）；`--port 70000` 实跑还会打 `OverflowError: bind(): port must be 0-65535.` 的栈（`cmd_ui` 只捕获 `OSError`，`OverflowError` 不在内，见 W238 偏差 5）。
> - **能用的是独立模块入口 `python -m stockgroup.ui`**（既有，仍可用），且该目录**已入库、已跟踪**：2026-12-14 实测 `git ls-files stockgroup/ui/` 命中 6 个文件。行数亦已增长——`ui/__init__.py` 20 行、`ui/__main__.py` 71 行、`ui/server.py` **786 行**、`ui/sources.py` **488 行**、`ui/render.py` **1105 行**（旧稿记 425/369/839，均已过期）。下文凡引具体行号处，**以符号为准，行号漂移不构成契约变更**。
> - 测试已有：`tests/unit/test_ui_server.py`、`tests/unit/test_switches.py`（其中 `ui` 4 条）。本节写的是**目标契约**。凡标 **[现状]** 的段落是已实现事实，标 **[待接]** 的是按本节还需补的部分。本节一律不把目标写成已有。

### 13.1 命令形式

```
python -m stockgroup ui [--port <N>] [--quiet]
```

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `--port` | int | `8765` | 监听端口；`0` 表示由系统分配空闲端口（测试用，实际端口见启动 stdout） |
| `--quiet` | flag | 关 | 关闭逐请求访问日志 |

**[现状]** 独立入口 `python -m stockgroup.ui` 已支持上述两个参数（`ui/__main__.py:24-48`）；**[待接]** `stockgroup ui` 子命令需在 `cli/parser.py` 加一条，内部转调 `stockgroup.ui.server.main(port=..., quiet=...)`，**不得另写一套启动逻辑**。

**硬性设计约束（宪章 v1.2 第五条）**：该子命令只允许暴露 `--port` 与 `--quiet`。**不许加 `--host`、`--bind`、`--allow-remote` 或任何能改变绑定地址的开关**——一旦可配，宪章「只绑 127.0.0.1」就从代码保证退化成文档约定。端口是用户唯一可调项。

### 13.2 默认端口与占用行为

- 默认端口 **8765**（`ui/__init__.py:20` `DEFAULT_PORT: int = 8765`）。
- **端口被占用的行为：[现状] 不自动改端口、不静默重试，以退出码 `2` 结束并打印一行可读原因**。
  - 实测代码路径：`ui/__main__.py:63-67` 捕获 `OSError` → `stderr.write(f"启动失败：{exc}\n提示：换一个端口试试，如 --port 8766\n")` → `return 2`。
  - 理由（写进契约以免后人“优化”掉）：自动换端口会让用户以为服务在 8765，实际在 8766，书签与 `netstat` 验证对不上；且宪章的 `netstat -ano | findstr :<端口>` 验收需要一个**确定**的端口。
- **[待接]** `stockgroup ui` 子命令必须保留同一退出码 `2` 语义，并在附录 B 中登记。

### 13.3 启动后的 stdout

必须是下面**两行逐字**，才能让人知道访问哪个地址（**[现状]** `ui/server.py:417-418`）：

```
stockgroup 看板已启动：http://127.0.0.1:8765/
只绑回环 127.0.0.1，Ctrl+C 结束。
```

- 第一行的 `{host}` 取 `httpd.server_address[0]`、`{port}` 取 `httpd.server_address[1]`，**不从常量拼**——用 `--port 0` 时才能打出系统实际分配的端口（实测 `--port 0` → `http://127.0.0.1:49827/`）。
- 两行都要 `flush=True`：否则重定向到管道时用户看不见地址。

### 13.4 只绑 127.0.0.1 的**代码级**强制方式

这不是文档要求，是三条代码事实，缺一条就退化成约定：

1. **地址常量写死，无可配参数**：`ui/__init__.py:17` `DEFAULT_HOST: str = "127.0.0.1"`；`ui/server.py:398` `ThreadingHTTPServer((DEFAULT_HOST, port), _BoardHandler)` —— 元组第一位直接引用该常量，**没有 `host` 形参可以从外部传进来**。`create_server()` 签名只有 `(port, *, quiet)`。
2. **命令行没有退路**：`--host` 类参数不存在（见 §13.1）；`argparse` 未开 `parse_known_args`，未知参数直接报错退出，不会把 `--host 0.0.0.0` 吞掉。
3. **验证命令**（宪章第五条列的就是这条）：
   ```
   netstat -ano | findstr :<端口>
   ```
   期望：**「本地地址」列只出现 `127.0.0.1:<端口>`**，不得出现 `0.0.0.0:<端口>` 或 `[::]:<端口>`。

   ✅ **本条已实跑（2026-12-11，`create_server(port=0)` 起服务 + `netstat -ano` 子进程抓取）**：
   ```
   PORT=55817
   LOCAL_ADDR= 127.0.0.1:55817   FOREIGN_ADDR= 0.0.0.0:0   STATE= LISTENING
   本地地址不是 127.0.0.1 的行数 = 0
   本地地址被绑成 0.0.0.0/[::] 的行数 = 0
   ```
   ⚠️ **判读陷阱（务必写进契约，否则后人会误判为失败）**：`netstat` 那行里**必然会看到一次 `0.0.0.0`**，但那在**「外部地址」列**（`0.0.0.0:0`），是监听套接字的正常占位，**不是绑定地址**。判断只看「本地地址」列。用 `grep 0.0.0.0` 一刀切会得到假阳性。

### 13.5 `/api/*` 的来源校验规则

**[现状]** 实现在 `ui/server.py:65-91` `_is_loopback_origin()` 与 `:221-237` `_check_origin()`：

| 情形 | 判定 | 结果 |
|---|---|---|
| **无 `Origin` 头** | 放行 | 同源导航、`curl`、本机直连都不带 Origin，拒掉会误伤正常用法 |
| `Origin` = `http://127.0.0.1:<本服务端口>` | 放行 | — |
| `Origin` = `http://localhost:<本服务端口>` | 放行 | 同一回环别名 |
| `Origin` = `http://[::1]:<本服务端口>` | 放行 | IPv6 回环 |
| `Origin` 主机是回环但**端口不等于本服务端口** | **403** | 防端口混淆：同机另一个服务（如 50502 的 DSH Web GUI）拿浏览器去打 8765 必须被拒 |
| `Origin` 主机非回环（任何外部域名/公网 IP） | **403** | 宪章第五条「非回环一律 403」 |

- **403 响应体**（逐字，`ui/server.py:357`）：`{"ok": false, "error": "origin not allowed: only loopback same-port is accepted"}`
- 校验**只对 `/api/*` 生效**，页面与静态资源不做来源校验（它们本来就被绑在回环上，且不带凭证）。
- **[待接]** 若将来加 `/api/` 下的新路径，必须在 `_check_origin()` 生效范围内，不许开旁路。

### 13.6 退出方式与退出码

| 触发 | 行为 | 退出码 |
|---|---|---|
| `Ctrl+C`（`KeyboardInterrupt`） | 打印 `已停止。` 后 `server_close()` 释放端口 | **`0`** |
| 端口被占用 / 无权限绑定（`OSError`） | stderr 打印原因 + 换端口提示 | **`2`** |
| 参数非法（如 `--port abc`、`--port 70000`） | `_ArgumentParser.error()` 转 `UsageError`，打 `用法错误：…` | **`1`**（**实测 2026-12-15 W238**：本仓统一把解析期错误转为用法错误退 1，不是 argparse 默认的 2；`--port 70000` 实跑还会打出 `OverflowError: bind(): port must be 0-65535.` 的栈，`cmd_ui` 只捕获 `OSError`，待定是否补 `OverflowError` 到 `except` 或把端口范围校验放进 parser） |

**[现状]** `ui/server.py:419-424` `try: serve_forever() except KeyboardInterrupt: print("\n已停止。") finally: server_close()`，`return 0`。

### 13.7 与宪章第五条的对应（四条可跑验收）

| # | 宪章要求 | 命令 | 当前结果 |
|---|---|---|---|
| 1 | 对比度全过 | `python docs/设计/contrast_check.py` | **已过**：实跑「共 61 组，通过 61 组，失败 0 组」，退出码 0。⚠️ 宪章 `:77` 正文写「当前 43 组」、需求单 W-06 写「35 组」，**两处都与实测 61 不符**，属宪章/需求单需订正，不影响通过与否 |
| 2 | 响应式断点截图非空 | `bash docs/设计/shoot_screenshots.sh` | **口径已变**：脚本头部（2026-12-11 改）写明「用户 2026-12-11 拍板：只做电脑桌面，不做移动/平板，截图不含 820/390 断点」。故「四断点」不再成立，现 `screenshots/` 共 23 张。**新下限须用户重新拍板** |
| 3 | 只绑回环 | `netstat -ano \| findstr :<端口>` | **已过**：实测本地地址 `127.0.0.1:55817`，非回环本地地址 0 行（见 §13.4 第 3 条；注意「外部地址」列的 `0.0.0.0:0` 是正常占位，不是绑定地址） |
| 4 | 唯一写入口 | `grep -rn "do_POST\|do_PUT\|do_DELETE" stockgroup/ui/ --exclude-dir=__pycache__` | **已过**：命中 **1**（仅 `ui/server.py:332 def do_POST`）。**`--exclude-dir=__pycache__` 必须带**——跑过 pytest 后 `ui/__pycache__/server.cpython-312.pyc` 会被 grep 当二进制命中，命中数变 2，是假失败 |

### 13.8 写入口的当前行为：**501，不伪造执行**

`POST /api/run` 当前**不是「什么都不做」也不是「假装成功」**，而是如实返回 501（`ui/server.py:369-381`，实测）：

```json
{
  "ok": false,
  "disabled": true,
  "reason": "后端未实现：cmd_run 仍是 NotImplementedError，进度文件不会产生。",
  "date": "2026-12-11",
  "date_source": "server",
  "command": "python -m stockgroup run <当日>"
}
```

配套三条已实现事实：
- **请求体一律读完丢弃**（`ui/server.py:347-350`）：本端点不接受任何业务参数，`date` 取服务器当日（`date_source: "server"` 即此意），与宪章「不得接受请求体里的业务参数」一致。
- **首页按钮当前 `disabled`**，禁用原因文案写死「后端未实现：`stockgroup.pipeline.runner` 的 `cmd_run` 仍是 NotImplementedError，进度文件不会产生。按钮保持禁用，不会伪造运行。」（`ui/render.py:283-286`）
- **后端未实现的根因**：`stockgroup/cli/commands.py:503` `def cmd_run(args)` 仍抛 `NotImplementedError`。

**[待接] 后端实现后本端点必须改成**：`subprocess` 调用 `python -m stockgroup run <当日>`（宪章「只允许调用该 CLI 命令本身，不得在 HTTP 处理器里直接写库、直接改表、直接调交易员函数」），且**同一时刻只允许一个复盘在跑**——并发第二个请求必须被拒（返回 409 或等效语义），不得排队也不得并发。当前 `disabled` 状态**不能**当作「并发已防」的证据。

### 13.9 路由与静态白名单（实现事实）

| 路径 | 行为 | 代码位置 |
|---|---|---|
| `/`、`/trading`、`/issues` | 三页 HTML，各 200 | `ui/server.py:55` `PAGE_ROUTES` |
| `/api/run-status` | 进度快照 JSON | `ui/server.py:58` `API_STATUS_PATH` |
| `POST /api/run` | 唯一写入口（现 501） | `ui/server.py:332` |
| `/static/tokens.css` → `docs/设计/tokens.css` | 200 | `ui/server.py:43-47` `STATIC_WHITELIST` |
| `/static/prototypes/app.css` → `docs/设计/prototypes/app.css` | 200 | 同上 |
| `/static/page-fixes.css` → `stockgroup/ui/static/page-fixes.css` | 200 | 同上 |
| `/static/` 下其余一切 | **404** | 精确白名单，非前缀匹配——这是路径穿越的唯一防线 |
| 其他任意路径 | 404 | 实测 `/nope` → 404 |

**实测五条**（`create_server(port=0)` + `urllib`）：
```
/                    200 len=6475      /api/run-status      200 len=315
/trading             200 len=11545     /static/tokens.css   200 len=10495
/issues              200 len=7553      /nope                404
```

**响应安全头**（`ui/server.py:140-161` `_common_headers()`，每页与非静态响应都带）：`X-Content-Type-Options: nosniff`、`Referrer-Policy: same-origin`、`Content-Security-Policy: default-src 'self'`、`X-Frame-Options: DENY`、`Cache-Control: no-store`。

### 13.10 读路径：直连 SQLite 只读，不走任何抽象层

**决策：`ui/sources.py` 用 `sqlite3` URI `mode=ro` 直接只读库；不引入 `DataPort` 之类的抽象。**

**取舍（两方案对比）**：

| 方案 | 优点 | 缺点 | 结论 |
|---|---|---|---|
| **A. 直连只读 SQLite（选）** | 零第三方依赖、零抽象层代码；`mode=ro` 是 SQLite 内建只读语义，**不取写锁、不会与正在跑的 `run` 争锁**；SQL 直接写、想查什么就查什么，加一个区块只需加一条 SELECT | SQL 分散在 `sources.py` 却集中成单一文件，仍可验；与业务层的 `data.store` 各写各的 SQL，有重复 | **采用** |
| B. 走 `data.store` 的 Python API | 复用既有查询函数、口径统一 | `data.store` 的连接是**可写**连接（默认 `PRAGMA foreign_keys=ON` 且非 ro），UI 复用它等于把写能力带进视图层；且 `data.store` 是业务层，`ui` 依赖它会让「UI 是单向出口」这条变模糊 | 否决 |

**代码级保证**（契约要求，已实现）：
- **全包只有一处 `sqlite3.connect`**：`ui/sources.py:84` `sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=3.0)`。
  - 验证命令：`grep -rn "sqlite3.connect" stockgroup/ui/` → 期望命中数 **1**（实测 1）。
  - 注：`ui/server.py:21` 有 `import sqlite3`，但只用于 `except sqlite3.Error` 捕获异常，**不建连接**，不算违反。
- `mode=ro` 下任何写尝试都会被 SQLite 拒绝（`attempt to write a readonly database`），**不需要靠人自觉**。
- `timeout=3.0`：拿不到锁 3 秒即失败返回，不把 UI 卡死。
- **所有读取函数返回 `{"ok": bool, ..., "error": str|None}`**，异常内部消化，不向 HTTP 层抛——库文件缺失/损坏时页面显示空态而不是 500 栈。

### 13.11 写路径：唯一入口只调 CLI 命令

见 §13.8。**关键取舍**：用 `subprocess` 起 `python -m stockgroup run`，**不在 HTTP 线程内 `import` 并直调 `runner.run()`**。

理由（宪章第五条明写「只允许调用该 CLI 命令本身，不得在 HTTP 处理器里直接写库、直接改表、直接调交易员函数」）：

| 方案 | 优点 | 缺点 | 结论 |
|---|---|---|---|
| **A. `subprocess` 调 CLI（须采用）** | 与手动跑命令**完全等价**，一条命令一条路径；CLI 的退出码/日志/锁全复用；UI 进程不持有 DB 写连接，崩溃不污染库 | 需处理子进程生命周期与并发锁；拿不到中间对象只能读进度文件 | **契约指定** |
| B. 线程内直调 `runner.run()` | 能拿返回值、能共享日志 | 绕开 CLI 层，等于在 HTTP 处理器里直接驱动写库流程；**直接违反宪章第五条**；并发与锁要靠自己再写一遍 | 否决（禁） |

**并发控制**：同一时刻只允许一个复盘在跑。当前实现的锁文件是 `data/outputs/<当日>/.lock`（`O_CREAT|O_EXCL`，见命令 9 阶段 0），UI 侧**必须复用这把锁**而不是自建一套——自建两套锁必然出现「UI 认为在跑、CLI 认为没在跑」。

### 13.12 校验命令（可复现）

```bash
# 1. 三页可达
python -m stockgroup.ui --port 0   # 记下 stdout 打印的实际端口，浏览器打开三页

# 2. 全包唯一写入口
grep -rn "do_POST\|do_PUT\|do_DELETE" stockgroup/ui/ --exclude-dir=__pycache__   # 期望 1

# 3. 全包唯一 DB 连接
grep -rn "sqlite3.connect" stockgroup/ui/ --exclude-dir=__pycache__              # 期望 1

# 4. 不反向依赖（业务层不许 import UI）
grep -rn "from stockgroup.ui\|import stockgroup.ui" stockgroup/ --exclude-dir=__pycache__ | grep -v "^stockgroup/ui/"   # 期望 0

# 5. 只绑回环
netstat -ano | findstr :8765                             # 期望「本地地址」列只见 127.0.0.1:8765（外部地址列的 0.0.0.0:0 是正常占位）

# 6. 单元测试
PYTHONPATH=./vendor python -m pytest tests/unit/test_ui_server.py -q   # 期望 24 passed
```

> ⚠️ **`--exclude-dir=__pycache__` 不许省**（2026-12-11 实测踩到）：跑过 pytest 后 `stockgroup/ui/__pycache__/server.cpython-312.pyc` 是二进制文件，`grep` 会报 `binary file matches` 并让命中数从 1 变成 2，第 2/3 条命令就会假失败。这不是代码问题，是命令没排除缓存。

**退出码**：`0` 正常（Ctrl+C 停止）/ `2` 端口占用或参数非法。

### 13.13 读路径数据源对照表（每页区块 → 数据源，含「无数据源」的诚实标注）

**本表的用途**：前端开发工程师按此表取数，不许自己发明字段；缺源的区块一律显示空态，**不许用「看起来合理」的常数占位**。

**当前库状态（2026-12-11 实测，只读探测）**：`data/stockgroup.db` **429,191,168 字节**，用户表只有 **8 张**——

| 表 | 行数 | 说明 |
|---|---:|---|
| `account` | 3 | 三账户，principal/cash 均 20000000 分（20 万元，无持仓） |
| `bar` | 2,907,003 | daily 2,899,963（2023-11-28~2026-12-09）/ etf 3,200 / index 3,840 |
| `caliber` | 10 | 口径沿革 |
| `holding` | **0** | 零行 |
| `trade` | **0** | 零行 |
| `ratchet` | **0** | 零行 |
| `stopcount` | **0** | 零行 |
| `schema_version` | 6 | 只执行到迁移 006 |

**`universe` / `tradable_pool` / `snapshot` / `moneyflow` / `price_index` / `valuation` / `valuation_percentile` / `valuation_watchlist` / `financial_indicator` / `event_lhb` 十张表库内根本不存在**（迁移 007~014 的 DDL 文件已写好，但库只跑到 006）。任何依赖这十张表的区块**当前无数据源**。

#### 首页（`/`）

| 区块 | 数据源 | 字段 | 现状 |
|---|---|---|---|
| 启动复盘按钮 | `POST /api/run` | — | **后端未实现，恒 `disabled`**（§13.8） |
| A 复盘进度 | `data/outputs/<YYYYMMDD>/run_progress.json` | `overall_status`、`stages[]`、`updated_at`、`failed_stage` | **文件不存在**（`data/outputs/` 只有 `.gitkeep`）→ 空态 `NOT_STARTED` |
| A 进度·锁状态 | `data/outputs/<YYYYMMDD>/.lock` | 文件存在与否 | **不存在** → 未在跑 |
| B 行情覆盖 | **`bar` 表** | `SELECT kind, COUNT(*), MIN(trade_date), MAX(trade_date) FROM bar GROUP BY kind` | **有源，真实读库** |
| C 行情层交付 | `D:\AI文档\BOT\groups\股票投资组\trade_data\meta.json`（只读外部） | `generated_at`、`stocks`、`etf`、`index`、`fail`、`last_day`、`elapsed_sec`、`snapshot.*`、`validate.*` | **有源**：实测 `stocks=4606 / etf=5 / index=6 / fail=0 / last_day=2026-12-11 / validate.mismatch=0` |
| D 持仓情况与资金曲线 | `holding` + 净值序列 | — | `holding` **0 行**；**净值序列无表**（任何 schema 里都没有），故资金曲线「待接入」 |

#### 交易情况（`/trading`）

| # | 区块 | 数据源 | 现状 |
|---|---|---|---|
| 01 | 当日结论 | `data/outputs/<d>/复盘简报_<d>.md` 或 `trader_<id>_<d>.json` | **无源**：`data/outputs/` 为空，且 `report` 未实现 |
| 02 | 分账户明细 | **`account` 表** 3 行 | **有源**（`id`/`trader`/`principal_cents`/`cash_cents`）；**持仓市值无源**（`holding` 0 行）→ 显示「⏤ 缺持仓市值，不合并估算」 |
| 03 | 当日操作 | **`trade` 表** | **0 行** → 空态「当日无成交记录」 |
| 04 | 次日挂单计划 | `trader_<id>_<d>.json` 的 `orders` **+ 顺延 carry** `orders_carry_<id>_<d>.json` 的 `orders`（见 `ledger-write-contracts.md` §2.4.7.6；两者同形态，页面按「当日新计划 / 历史顺延」两段显示） | **无源**（真库 `data/outputs/` 下仅 20261211 三份 trader json 且 `orders` 均为 0 条；carry 文件全仓 0 个） |
| 05 | 选股结果·口径选择 | `tradable_pool` + `snapshot` + `valuation*` | **无数据源（表不存在）** |
| 06 | 筛选取舍漏斗 | 同上 + `screen` 产物 | **无数据源（分档未实现）** |
| 07 | A 档清单 | `screen` 产物 | **无数据源** |
| 08 | pct_watchlist 观察名单 | **派生层库** `data/stockgroup_hub.db`（`config.HUB_DB_PATH`）的 `valuation_watchlist` 表（2026-12-31 W308 改；原写「`stockgroup.db` 表不存在」作废）：`COUNT(*)` 与 `MAX(as_of)` | **有源**（2026-12-31 实测：`stockgroup_hub.db` 1101 行、as_of 2026-11-10~2026-12-24；`stockgroup.db` 该表 0 行）。**按库现数渲染、三态分支**见 §13.14；上限 40 为硬阈值 |
| 09 | 当前持仓·离场线分组 | **`holding` + `ratchet`** | 两表均 **0 行** |
| 10 | 禁买期（丙） | `trade`（离场记录）+ `stopcount` | 两表均 **0 行** |
| 11 | 交易流水·清仓原因 | **`trade`** 的 `op_type` / `close_reason` | **0 行** |
| 12 | 计划内分批（仅 leftlong） | `trade` 分批行 | **0 行** |
| 13 | 空态说明 | 静态文案（`counts` 六表行数） | **有源** |

#### 异常与待办（`/issues`）

| # | 区块 | 数据源 | 现状 |
|---|---|---|---|
| 01 | 阻断项 | 门禁 FAIL 记录（`run_progress.json` 的 `failed_stage`） | **无源** → 空态「本节无运行期阻断项」 |
| 02 | 数据层八项断言 | `run_progress.json` stages + `check` 结果 | **无源**（`check` 未产出） |
| 03 | m1_mode 三段划分 | `caliber` 表 `m1_20d_source` 项 | **有源**（`caliber` 10 行） |
| 04 | 口径沿革与断点 | **`caliber` 表** | **有源**：按 `effective_date` 升序求同一 `item` 上次值，变化即断点 |
| 05 | 数据缺口（gaps） | `data_hub/gaps_<YYYYMMDD>.json`（只读外部） | **有源**：实测 **27 个** `gaps_*.json`（20261106~20261211）；另有 7 个 `gaps_financial_*.json` 已被正则排除 |

#### 特别说明：`run_progress.json` 的空态行为

`cli-contracts.md` §9.1 把该文件定为「UI 唯一进度来源」。**当前 `data/outputs/` 目录下不存在任何 `run_progress.json`**（全仓 `find data -name run_progress.json` 无结果，该目录只有 0 字节的 `.gitkeep`）。

因此 UI 的行为**必须是空态而不是报错**，已实现为：

> **先说清一个易混淆点**：下表第一列是 **UI 侧派生的 `state`**，取自 `ui/sources.py:249-250` 的六个值。其中 **`STALLED` 与 `MALFORMED` 是 UI 自己推出的，文件里永远不会写这两个值**——文件里的 `overall_status` 只有 §9.1 规定的四个（`NOT_STARTED`/`RUNNING`/`SUCCESS`/`FAILED`）。写这两态的理由：契约 §9.1 明确要求「`RUNNING` 超 1800 秒 → UI 显示疑似中断，不得改文件」，那 UI 就必须有一个内部态承载它；JSON 损坏同理。

| 条件 | UI `state` | 页面表现 |
|---|---|---|
| 文件不存在 | `NOT_STARTED` | 「今日尚未启动复盘」+ 按钮（禁用并写明原因） |
| 文件不是合法 JSON | `MALFORMED`（UI 派生） | 异常页「进度文件损坏」提示 |
| `overall_status=="RUNNING"` 且 `updated_at` 距今 ≤ 1800 s | `RUNNING` | 显示阶段与当前阶段名 |
| `overall_status=="RUNNING"` 但距今 > 1800 s | `STALLED`（UI 派生） | 「疑似卡住」+ 最后更新时间 |
| `overall_status=="SUCCESS"` | `SUCCESS` | 显示完成时间 |
| `overall_status=="FAILED"` | `FAILED` | 显示失败阶段与原因 |

⚠️ **`STALLED` 时绝不做三件事**（契约 §9.1 明写）：不改文件为 `FAILED`、不删 `.lock`、不自动重跑。

**1800 秒阈值**在代码里是常量 `ui/sources.py:29 PROGRESS_STALL_SECONDS: int = 1800`，**不许从配置或请求参数覆盖**——改阈值等于改判定口径，须走宪章流程。

**八阶段名逐字固定**（`ui/sources.py:37-48`；2026-12-29 21:33 用户拍板从 run 移除「邮件」阶段，由 9 阶段改 8 阶段；2026-12-29 起增「派生层生产」「派生层灌库」，改前七名为 `:38-46`，后端改后以实测行号为准；照抄 §9.1）：`采集行情` / `派生层生产` / `派生层灌库` / `数据门禁` / `选股` / `交易员决策` / `全轮校验` / `报告`。UI 只显示这八个名字，**不许自行改名或增删阶段**（进度条总步数 = 1 步「准备快照」+ 8 阶段 = **9 步**）。

### 13.14 第 08 段「pct_watchlist 观察名单」按库现数渲染（2026-12-31 W308；需求 `docs/需求/需求_20261231_pct_watchlist与审计意见.md` A-08）

**现状（实测，2026-12-31）**：`stockgroup/ui/render.py:1841-1853 _trading_sections_book` 第 08 段**无条件**调 `_empty_state("观察名单暂无来源", '<span class="num">pct_watchlist</span> 依赖估值三套表与分位数据，当前库里未建对应表。', "pct_watchlist → 表不存在")` —— 这句「当前库里未建对应表」**不实**（`stockgroup_hub.db` 的 `valuation_watchlist` 现 1101 行，见 §13.13 第 08 行），契约改为按库现数渲染。

**数据源（只读）**：派生层库 `config.HUB_DB_PATH`（`data/stockgroup_hub.db`）的 `valuation_watchlist` 表，一条 SQL：
`SELECT COUNT(*), MAX(as_of) FROM valuation_watchlist`（**不得**读 `config.DB_PATH`——实测 12-31 该库该表 0 行；**不得**用 `trade_data/` 或 `data_hub/` 的 CSV 冒充）。
新增只读读取器（名字实现方定，落在 `stockgroup/ui/sources.py`，仿 `:630-684 read_pool_counts` 的 `_open_readonly(config.HUB_DB_PATH)` + `sqlite3.Error` 内部消化、`ok/error` 形态），并在 `collect_snapshot()` 的返回 dict 加一个键（如 `watchlist`），由 `_ui_data(snap)` 透传给 render。**不改 §13.10 读路径直连原则**，不新增 WAL/写。

**三态分支（状态函数返回 `(state, rows, as_of, error)`，render 只按状态渲染，不得自己再查库）**：

| 状态 | 判定 | 页面渲染 | 必含/必不含 |
|---|---|---|---|
| `ok` | 库可开 + 表存在 + `COUNT(*) > 0` | 标题下给摘要：观察名单 `<rows>` 只 · 最新 `as_of` `<as_of>`（`as_of` 空写 `⏤`）；受「按库现数、不画示例行」约束，**不**渲染逐只行情行（列表明细不在本段数据源内） | 必含行数、最新 as_of 两个数；**不得**出现「未建对应表」「表不存在」 |
| `empty` | 库可开 + 表存在 + `COUNT(*) == 0` | `_empty_state("观察名单暂无数据", "valuation_watchlist 表存在但 0 行（灌库尚未写入）。", "valuation_watchlist → 0 行")` | footer 写明「0 行」；**不得**写「未建对应表」（表是存在的） |
| `missing` | 库文件不存在 / 表不存在 / `sqlite3.Error` | `_empty_state("观察名单暂无来源", <原因取自 state.error>, "valuation_watchlist → 表不存在" 或 "库不存在")` | 既有文案只在此态保留；原因必须来自真实 error 串，不得硬编码 |

**必须自证的验收（A-08）**：
```bash
PY="D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"
# 1) 空态与非空态各一例单测：用 tmp 库造 valuation_watchlist 0 行 / 1101 行，断言渲染串
PYTHONPATH="vendor;." "$PY" -m pytest -q tests/ -k "watchlist and (08 or watchlist)" ; echo $?
# 2) 真库现数：读 HUB_DB_PATH 打印（应为 1101/2026-12-24 附近的 MAX(as_of)）
PYTHONPATH="vendor;." "$PY" -c "import sqlite3; from stockgroup import config; c=sqlite3.connect(config.HUB_DB_PATH); print(c.execute('SELECT COUNT(*), MAX(as_of) FROM valuation_watchlist').fetchone())"
# 3) 旧无条件文案不得再出现在 render.py 的 08 段（只能出现在 missing 分支）
grep -n "当前库里未建对应表" stockgroup/ui/render.py   # 期望：仅 1 处，且位于 missing 分支
```
**不做**：本段不渲染名单逐只明细（无对应数据源字段）；不读 `data/hub/估值/pct_watchlist_*.csv`（§13.10 只走 SQLite）；不改 `stockgroup.db`；不引入新依赖；**不改 12-31 裁定（左长①缺失期不可判、禁用 pct_watchlist 旧表兜底）**——本段只是把「观察名单有没有数」如实显示出来，不参与选股判定。

---

## 命令 14. `switches` — 模块开关状态出口（**2026-12-15 W238 已实现**）

> **当前实现状态（2026-12-15 W238 实测重校）**：
> - **`python -m stockgroup switches` 已注册并可用**（`cli/parser.py:353-362`、`cli/commands.py:930-943`、`cli/switches.py` 130 行）。项目根 `switches.json` 九个模块初始全 `legacy`（接入接线后的初始取值见 §14.9.1；文件现值未改）；`config.py:292-467` 新增 `SWITCHES_FILE/SWITCH_MODULES/SWITCH_KINDS/SWITCH_VALUES/_load_switch_config/source_of/_validate_module_keys/switch_report`。
> - 实跑 §14.8 六条验收（2026-12-15）：`switches | wc -l` = **9**、第二列 `legacy`、第三列 `⊂ {artifact, dead-key, module}`、正常退 **0**、`--set gate legacy` 退 **1**、坏配置（`{"modules":{"scren":"legacy"}}` 或未知键 `bogus`）退 **2**（临时改 `switches.json` 后已用备份还原并 `cmp` 校验）。
> - 测试：`tests/unit/test_switches.py` **43 条全过**（1.25s）。W238 回执报全量 **759 passed in 183.62s**（基线 716 + 43，0 failed）。
> - 未提交 git（派工要求）。W238 五条偏差见 `docs/开发/回执_20261215_W238.md` 第五节：`ui` 参数非法退 1 非 2；`switches`/`ui` 不挂公共选项；`config.py` 两行导入；`source_of` 返回注记为 `str` 非 ADR §3.2 的 `Literal`；`OverflowError` 未捕获、文本列宽待拍板。
> - 本节是**按 `docs/决策/ADR_20261210_模块开关G-03.md` §五 逐字落地的目标契约**，与 ADR 冲突时以 ADR 为准并回头改本节。ADR 自身状态：已拍板（九模块粒度 + 采集类 N=5）。
> - **接线状态（2026-12-16 W251 实测）**：`source_of` 仍无任何生产调用方（`grep -rn "source_of(" stockgroup --include=*.py | grep -v "def source_of"` → 0 行）；上方「已实现」只指命令出口。逐模块接线点、Q-3/Q-4 裁定与行为断言见 §14.9~§14.12；**接线与 `switches.json` 初始取值尚未落地**。
> - §14.1~§14.8 定 CLI 出口形态；§14.9~§14.12（W251）补接线点与初始取值裁定；`switches.json` 的配置形态、`config.py` 两个函数仍归 ADR §三。

### 14.1 命令形式

```
python -m stockgroup switches [--json]
```

| 参数 | 必填 | 含义 |
|---|---|---|
| `--json` | 否 | 输出机器可读形态（字段见 §14.3）；缺省输出下表九行文本 |

**只接受这一个参数。** 不许加 `--set` / `--write` / `--module` / `--force` 之类开关——本命令是**只读状态出口**，改配置只能改 `switches.json` 文件本身（ADR §一.3「开关是一处配置，不是九处布尔」）。一旦允许命令行写，就绕过了「切回旧只需改一处配置」的可回退验收口径。

### 14.2 输出：九行文本，**顺序与列值都固定**

```
ingest   program  module       # 序1 采集入库
collect  program  module       # 序2 真采集
hub      legacy   module       # 序3 派生层
gate     program  module       # 序4 门禁
screen   legacy   artifact     # 序5 选股
trader   legacy   artifact     # 序6 交易员
ledger   legacy   module       # 序7 记账
report   legacy   module       # 序8 报告
run      legacy   module       # 序9 编排
```

**硬约束（逐条可判）**：

| # | 约束 | 判据 |
|---|---|---|
| 1 | **九行齐全、一行不多一行不少** | 行数 = 9；键集合 = `{ingest,collect,hub,gate,screen,trader,ledger,report,run}` |
| 2 | **顺序固定 = 替换顺序表序 1~9** | 首行键必须是 `ingest`、末行必须是 `run`；**序 1 是 `ingest`、序 2 是 `collect`，不是反的**（ADR §一.1） |
| 3 | 第二列**只能**是 `legacy` / `program` | 正则 `^(legacy|program)$`；其它值 = 违反 ADR §5.4，须抛 `ContractError` 而不是打一行怪值 |
| 4 | 第三列**只能**是 `module` / `artifact` / `dead-key` | 同上门禁；三值语义见 §14.4 |
| 5 | 退出码 `0` | 见 §14.6 |

> **第三列是「该键的开关性质」，不是当前值**：它是**常量表**，不随 `switches.json` 变化。切 `default`/某模块取值只动第二列，第三列永远不动。这样「切到 legacy 后死键仍显示 dead-key」才对——死键根本没有可回退路径，切它不改行为（§14.4）。

### 14.3 `--json` 形态

```json
{
  "switches": {
    "ingest":  {"source": "program", "kind": "module"},
    "collect": {"source": "program", "kind": "module"},
    "hub":     {"source": "legacy",  "kind": "module"},
    "gate":    {"source": "program", "kind": "module"},
    "screen":  {"source": "legacy",  "kind": "artifact"},
    "trader":  {"source": "legacy",  "kind": "artifact"},
    "ledger":  {"source": "legacy",  "kind": "module"},
    "report":  {"source": "legacy",  "kind": "module"},
    "run":     {"source": "legacy",  "kind": "module"}
  },
  "default_missing": false,
  "switches_file": "switches.json"
}
```

| 字段 | 类型 | 含义 |
|---|---|---|
| `switches` | object | 九个键，**顺序同 §14.2**；每项 `source`（`legacy`/`program`）+ `kind`（`module`/`artifact`/`dead-key`） |
| `default_missing` | bool | `switches.json` 缺 `default` 键时为 `true`（ADR §5.4：用 `program` 兜底，但**必须标注**） |
| `switches_file` | string | 实际读取的配置文件名，恒为项目根 `switches.json` |

`--json` 与文本输出**必须来自同一次 `switch_report()` 读取**，不许两条路径各读一次文件——否则并发改文件时会打出互相矛盾的两份状态。

### 14.4 第三列三值语义（不许混用，混用等于骗人）

| 值 | 含义 | 属于哪些键 | 切 `legacy` 后**实际**发生什么 |
|---|---|---|---|
| `module` | 真开关：换的是「程序做 / 旧做法不做」 | `ingest`、`collect`、`gate`、`ledger`、`report`、`run` | 走另一条真实代码路径，行为不同、可断言（ADR §5.2） |
| `artifact` | **产物切换**：换的是「读程序产物 / 读 Bot 产物」，**不是模块回退** | `screen`、`trader` | 读 `legacy` 指定目录的 Bot 产物，程序不重算 |
| `dead-key` | **死键**：不存在可回退路径，切它**不改变任何行为** | 现无（`hub` 已于 2026-12-24 按设计 D-03 由 `dead-key` 改 `module`，见下） | 无变化 |

**`hub` 的归属变更（2026-12-24，设计 `docs/架构/派生层生产设计_20261223.md` D-03）**：`hub` 由死键改为**真开关 `module`**，`source_of("hub")` 生效——`hub=program` 读 `DATA_HUB_BUILT_DIR`（`data/hub`），`hub=legacy` 读 `DATA_HUB_DIR`（BOT `data_hub`），两路经唯一裁决点 `config.hub_root()` 取根。**接线落地在 W4**；W4 落地前 `config.SWITCH_KINDS["hub"]` 仍是 `dead-key`，本节按目标契约写，实现方须在 W4 同步改 `config.py` 与 `tests/unit/test_switches.py:69`。

**`ingest` 的归属已裁定（开发经理 2026-12-14，W234）：按真开关处理，第三列 `ingest = module`。** 原 ADR §一.4 与 §四序 1 判「死键」，与 §5.1 样例、§5.2 双侧断言自相矛盾；裁定取后者——`program` 源目录 = `COLLECT_OUT_DIR`、`legacy` 源目录 = `TRADE_DATA_DIR`，两条都是真实可走路径，§5.2 断言表照此。ADR §一.4 / §四序 1 / §5.1 已同步改。**残留事实（不影响裁定）**：`ingest` 的 `legacy` 侧与 `collect` 的 `legacy` 侧同指 `TRADE_DATA_DIR`，但 `collect` legacy 额外要求「不抓数」，两条键行为仍可区分。

### 14.5 键名与取值校验（ADR §5.4 逐条落地）

| 情形 | 必须行为 |
|---|---|
| `switches.json` 出现九模块以外的键（拼错，如 `scren`） | 抛 `ContractError`，**不许静默忽略**——静默忽略会让拼错的键看起来"生效了" |
| 某模块取值不是 `legacy`/`program`（如 `Program`、`true`、`1`） | 抛 `ContractError`；**大小写敏感**，不做归一化 |
| `default` 缺失 | 用 `program`，**不报错**，但 `switches` 输出必须体现（文本态：末尾加一行说明；JSON 态：`default_missing=true`） |
| `switches.json` 整个文件不存在 | 同「`default` 缺失」处理（全 `program` + 标注 default 缺省）。**这是唯一允许的缺省路径**，与 §14.6 的「禁止隐式回退」不冲突：缺文件=未开始灰度，不是"配了 legacy 但数据没到" |
| 文件存在但不是合法 JSON | 抛 `ContractError`，**不许**当"文件不存在"降级成全 `program`——那会掩盖配置损坏 |

**与 ADR §5.3「禁止隐式回退」的分界（必须写清，否则实现方极易做成"没数据就默默用程序数据"）**：本命令**只报状态、不读旧数据**，故 §5.3 的"旧数据不存在必须非 0 退出"**不在 `switches` 命令内判**，而由各模块自己的构造点判（ADR §3.3）。`switches` 的退出码语义见 §14.6。

### 14.6 退出码

| 码 | 触发 |
|---:|---|
| `0` | 九行正常打出（含 `default` 缺省、文件不存在两种降级路径） |
| `1` | 用法错误：未知参数（如 `--set`）、`--json` 之外的参数 |
| `2` | **配置非法**：九模块外的键名、取值非 `legacy`/`program`、JSON 损坏 |

> **本命令不返回 `3`（数据缺失）**：它不读行情/账本数据，无数据可缺。把 §14.5 的配置非法归到 `2`（附录 B 的「门禁失败」）而不是 `1`（用法错误），理由：命令行用法是对的，坏的是**配置内容**，与「参数非法」不是一类；若归 `1`，CI 里 `1` 既可能是"打错参数"也可能是"配置坏"，无法区分。

### 14.7 待拍板（不许实现方自行决定）

- ~~**`switches.json` 初始取值（ADR Q-3）**~~ → **已裁定（W251，2026-12-16）**：逐键按现行为等价取——`ingest=legacy`、`hub=legacy`（死键）、其余七键 `program`；`default` 保留 `legacy`。见 §14.9.1。
- ~~**序 5 / 序 6 legacy 目录路径与文件名（ADR Q-4）**~~ → **已裁定（W251）**：见 §14.9.2；内容字段映射已定稿（W256，见 §14.13）。
- ~~**`ingest` 的真开关/死键归属**~~ → **已裁定（开发经理 2026-12-14，W234）：按真开关（`module`）处理**，第三列 `ingest = module`；`legacy` = `TRADE_DATA_DIR`、`program` = `COLLECT_OUT_DIR`，§5.2 断言表照此执行。
- ~~**`ingest` 若为真开关，`legacy` 侧读哪个目录**~~ → 同上已定；两条键 legacy 同指 `TRADE_DATA_DIR` 的事实已在 §14.4 脚注留档，不另设「第三列再区分」。
- **文本输出的对齐宽度与 `#` 注释是否保留**：§14.2 样例含行尾 `#序N` 注释，但注释是否属于契约（下游会 grep 解析）未定。**建议实现为「grep 只解析前三列、注释属展示」**，但需拍板后才写进契约。
- **`switches` 是否会成为 `run` 的强前置**：ADR 未说 `run` 起跑前是否必须先打一次 `switches` 做自检。若要求，须同步改命令 9 `run` 的契约，**本轮不动命令 9**。

### 14.8 验收（实现后可直接跑）

```bash
# 1) 九行齐全、首尾正确
PYTHONPATH=./vendor python -m stockgroup switches | wc -l        # 期望 9
PYTHONPATH=./vendor python -m stockgroup switches | head -1      # 期望以 ingest 开头
PYTHONPATH=./vendor python -m stockgroup switches | tail -1      # 期望以 run 开头

# 2) 第二列取值合法（只允许 legacy/program）
PYTHONPATH=./vendor python -m stockgroup switches | awk '{print $2}' | sort -u   # 期望 ⊂ {legacy,program}

# 3) 第三列取值合法（只允许 module/artifact/dead-key）
PYTHONPATH=./vendor python -m stockgroup switches | awk '{print $3}' | sort -u   # 期望 ⊂ {module,artifact,dead-key}

# 4) 退出码 0
PYTHONPATH=./vendor python -m stockgroup switches > /dev/null; echo $?           # 期望 0

# 5) 未知参数被拒（期望退出码 1）
PYTHONPATH=./vendor python -m stockgroup switches --set gate legacy; echo $?     # 期望 1

# 6) 坏配置被拒（临时造一份，期望退出码 2，测完删掉）
#    switches.json 写 {"modules": {"scren": "legacy"}} → 期望 ContractError + 退出码 2
```

**约束 2/3/4/5 是 ADR §5.1 的原判据；6 是 §5.4 的落地**。全部通过才可宣称「`switches` 命令已实现」——**只测 `program` 侧不算测过**（ADR §5.2 标题原话）。

### 14.9 接线定稿与 ADR Q-3 / Q-4 裁定（**2026-12-16 W251**）

> 本节与 §14.10~§14.12 由技术架构师 W251 写入，把 ADR §3.3 / §八 的「设计」落成可实现的接线与判据；**接线尚未实现**（实测 `source_of` 无生产调用方）。完整依据见 `docs/架构/G-03模块开关接线定稿_20261216.md`。本节所有行号实测于当前工作树（HEAD `0da383f`；含未提交的 `pipeline/runner.py`、`pipeline/progress.py` 小改），以符号为准。

#### 14.9.1 Q-3：初始取值逐键按「现行为等价」

实测：`switches.json` 现为 `default="legacy"` + 九键全 `legacy`，但 `source_of()` 无任何生产调用方（`grep -rn "source_of(" stockgroup --include=*.py | grep -v "def source_of"` → 0 行），故文件现值不决定行为；每键真正跑的是代码里写死的那条路径。

| 键 | 现码实际行为（锚点） | 等价取值 | 接线后初始值 |
|---|---|---|---|
| `ingest` | `commands.py:217` 恒 `TRADE_DATA_DIR` | `legacy` | **`legacy`** |
| `collect` | `commands.py:1157` 恒 `fetch.collect_all(out_dir)` 写 `COLLECT_OUT_DIR` | `program` | **`program`** |
| `hub` | `commands.py:361` / `:522` 恒 `DATA_HUB_DIR`（死键） | 两值等价 | **`legacy`** |
| `gate` | `commands.py:526` 恒 `check.run_check` | `program` | **`program`** |
| `screen` | `commands.py:694` 恒程序 `screener.tier.screen` | `program` | **`program`** |
| `trader` | `trader_run.py:736 build_payload` 恒程序算法 | `program` | **`program`** |
| `ledger` | `--commit` 恒写四表（`settle.py:78` / `settle_buys.py:697`） | `program` | **`program`** |
| `report` | `report_run.py:114 run_report` 恒写四产物 | `program` | **`program`** |
| `run` | `runner.py:102 run_pipeline` 恒八阶段（2026-12-29 21:33 去邮件阶段） | `program` | **`program`** |

- **裁定**：接入接线后 `switches.json` 应写成 `default="legacy"`，`modules` = `{"ingest":"legacy","collect":"program","hub":"legacy","gate":"program","screen":"program","trader":"program","ledger":"program","report":"program","run":"program"}`。`default` 保留 `legacy`（九键全部显式写出，`default` 只作缺键兜底；缺键兜底到旧路是 fail-closed 偏保守）。
- **ADR 原文「全 legacy（等价于当前行为）」不成立**：实测 9 键中 7 键现行为已是 `program`（第 2 列）。
- 逐键核对：**没有任何键在两种取值下都改变现网行为**——每键恰有一侧等于现行为（上表）。

#### 14.9.2 Q-4：序 5 / 序 6 legacy 目录与文件名

前缀 `D:\AI文档\BOT\groups\股票投资组\`（只读；路径/命名取自工作区文档，W251 未在 BOT 实测）。

| 键 | legacy 目录（具体） | 文件名（`<YYYYMMDD>` 紧凑日） |
|---|---|---|
| `screen` | `股票筛选员\data\` | `tiered_<YYYYMMDD>.json` |
| `trader` | `右侧长期持有交易员\output\`（`rightlong`）<br>`左侧长期持有交易员\output\`（`leftlong`）<br>`右侧交易员\output\`（`right`） | `右侧长期持有_复盘与挂单_<YYYYMMDD>.md`<br>`左侧长期持有_复盘_<YYYYMMDD>.md`<br>`右侧交易员_复盘与挂单_<YYYYMMDD>.md` |

**内容映射已定稿（N-1，2026-12-16 W256，样本 20261211 实测）**：

- `tiered_*.json` → 程序 `screen_<d>.json`（`ScreenResult`）/ `全量明细_<d>.csv` 与三份 md → trader payload（含 `legacy_artifact: true`）的字段级映射见 **§14.13** 及 `docs/架构/legacy产物字段映射定稿_20261216.md`；原「待确认（内容映射，不猜）」三项作废。
- `screen=legacy` / `trader=legacy`：**缺件仍退 3（`DataMissingError`）**；有件按映射适配、退 0；解析失败 / 必需字段缺失 / 一致性校验不过 / 样本未覆盖的真实成交行 → **退 2（`GateFailure`）**；不得回落 `program`、不得写半成品。A-13 / A-16 正向断言生效（见 §14.11）。

#### 14.9.3 旧行号对照（ADR §3.3 2026-12-10 表 → 现码锚点）

| ADR 旧锚点 | 现码锚点（2026-12-16 工作树） |
|---|---|
| `commands.py:574` `out_dir`（collect） | `commands.py:1142`（在 `_collect_impl` `:1117`） |
| `commands.py:209` `source_root`（ingest） | `commands.py:217`（在 `cmd_ingest` `:175`） |
| `commands.py:315` `cmd_ingest_hub` | `commands.py:323`；读点 `:361` |
| `commands.py:329` `cmd_check` | `commands.py:492`；读点 `:522` |
| `commands.py:357` `cmd_screen` | `commands.py:644`；`:686 out_dir`、`:694 port` |
| `cli/trader_run.py:83` `HubDataPort(db_path)` | 裁决点改为 `cli/trader_run.py:736 build_payload`（端口构造仍约 `:83`，只作端口不做裁决） |
| `commands.py:371` `cmd_report` | `cli/report_run.py:114 run_report`（`cmd_report` 在 `commands.py:838` 仅转调） |
| `commands.py:385` `cmd_run` | `pipeline/runner.py:102 run_pipeline`（`cmd_run` 在 `commands.py:856` 仅转调） |
| `account/` 写入链路（当时「新写」） | 已存在：`account/settle.py:78 settle_sells`、`account/settle_buys.py:697 settle_buys`；新增 `account/ledger.py:require_ledger_writable()` |

ADR 文件正文未改（非本人创建，遵守 C-01），以本节与定稿文档为准；回写 ADR 由创建者执行（§14.12 N-4）。

### 14.10 逐模块唯一接线点（重写 ADR §3.3 的契约版）

**总原则**：每个键**只在一处**读 `config.source_of("<键>")`（下表「唯一裁决点」列）；其余代码只消费裁决结果（路径/分支/异常），不得再读 `source_of`。~~`hub` 是死键：**不读 `source_of("hub")`**，`switch_report` 仍报 `dead-key`。~~ → **2026-12-24 更新**：`hub` 改为真开关，唯一裁决点 `config.hub_root()`（内部读 `source_of("hub")`），见下表。

| 键 | 唯一裁决点（全仓唯一读 `source_of` 处） | `program` 侧行为 | `legacy` 侧行为 |
|---|---|---|---|
| `ingest` | `cli/commands.py:175 cmd_ingest`，读点 `:217 source_root` | `source_root = config.COLLECT_OUT_DIR`，store 调用必须包 `with _source_root(source_root):`（`csvio.dataset_dir` 读 `config.TRADE_DATA_DIR`，只改局部变量无效） | `source_root = config.TRADE_DATA_DIR`（现状） |
| `collect` | `cli/commands.py:1117 _collect_impl`，分支在 `:1142` 取 `out_dir` 之前 | 现状：`:1157 fetch.collect_all(out_dir)` → `:1177 with _source_root(out_dir): store.ingest_since(...)` | 不调 `fetch.collect_all`、不写 `COLLECT_OUT_DIR`；`with _source_root(config.TRADE_DATA_DIR): store.ingest_all(conn)`；`--out` 不生效 |
| `hub` | 新增 `config.hub_root()`（唯一读 `source_of("hub")`；消费点 `commands.py:409/:589/:751-752`、`ingest_hub.py:2189`、`port_impl.py:258`、`report_run.py:442`、`ui/sources.py:510`） | `hub_root() = config.DATA_HUB_BUILT_DIR`（`data/hub`）；缺目录由各消费点现有 `DataMissingError` 报出，不回落 legacy | `hub_root() = config.DATA_HUB_DIR`（BOT `data_hub`，现状） |
| `gate` | 新增 `data/check.py:gate_enabled()`（紧邻 `:1299 run_check` 之前；唯一读 `source_of("gate")`）。调用点：`commands.py:492 cmd_check`（`:526` 调 `run_check` 前）、`pipeline/runner.py:548 _stage_check`（`:577` 调 `cmd_check` 前）、`:1126 _stage_gates`、`:1239 _stage_gates_recheck`（经 `:1297 _call_gates`） | 现状：四处照跑 `run_check` / `run_gates` | 四处全跳过、阶段记 OK；`_stage_check` 不调 `cmd_check`；`_stage_gates` / `_stage_gates_recheck` 不调 `run_gates` |
| `screen` | `cli/commands.py:644 cmd_screen`，分支在 `:650` 打开库之前 | 现状：`:694` 端口 → `screener.tier.screen`（`:123`）→ `self_check` → 写 `screen_<d>.json` + `全量明细_<d>.csv` | 读 legacy `tiered_<d>.json` → 适配器转同形 → 写同名一对产物；**不调** `screener.tier.screen`；缺件退 3、不可适配退 2；不回落 |
| `trader` | `cli/trader_run.py:736 build_payload`（首行读 `source_of("trader")`） | 现状程序算法；消费方 `trader_run.py:99/:274`、`runner.py:937`、`report_run.py:311` 不改 | 读 legacy 三份 md → 同形 payload 并附 `"legacy_artifact": true`；缺件退 3、不可适配退 2；不回落 |
| `ledger` | 新增 `account/ledger.py:require_ledger_writable()`（唯一读 `source_of("ledger")`）。调用点：`account/settle.py:78 settle_sells` 入口第一行、`account/settle_buys.py:697 settle_buys` 入口第一行 | 现状：`--commit` 写四表 + `account.cash_cents` | 抛 `GateFailure` 退 2；四表与 `account.cash_cents` 零写入；不加 `--commit` 的预览照常退 0 |
| `report` | `cli/report_run.py:114 run_report`（首行分支） | 现状四产物 + 两镜像 + 自检（`:142` 起） | 立即退 0、不读输入、零文件；文本 `[report] report=legacy：跳过程序报告（不产出文件）`；JSON 单行 `{"ok": true, "exit_code": 0, "legacy": true, "skipped": true, "skip_reason": "report=legacy"}` |
| `run` | `pipeline/runner.py:102 run_pipeline`（开头、取锁之前） | 现状八阶段（2026-12-29 21:33 去邮件阶段） | `raise GateFailure("run=legacy：程序编排已停用；请把 switches.json 的 run 改回 program，或按模块分步执行")` → 退 **2**；不取锁、不写进度/flag、不调任何阶段 |

**legacy 侧补充输出规格（可判）**：

| 键 | 补充规格 |
|---|---|
| `collect=legacy` | JSON 同 D.5.3 键集并加 `"legacy": true`：`stocks=etf=index=fail=wind_got=tencent_fallback=files=0`、`fetch_sec=0.0`、`suspended/gaps` 为 `{"count":0,"codes":[]}`、`rows_inserted/bad_rows` 取自 `IngestStat`（`data/store.py:88`）、`first_day=last_day=""`、`out_dir=str(config.TRADE_DATA_DIR)`；`as_of` 为 args.as_of 文本，run 阶段传 None 时 `null`。文本三行：`[collect] legacy as_of=<args.as_of 或 ->` / `[collect] snapshot skipped source=<TRADE_DATA_DIR>` / `[collect] rows=<N> inserted, elapsed=<x.xx>s, db=<x.x>MB` |
| `gate=legacy` | `cmd_check` 文本一行 `[check] gate=legacy：跳过程序门禁（check.run_check 未调用）`；`--json` 单行 `{"ok": true, "exit_code": 0, "as_of": "<date>", "skipped": true, "skip_reason": "gate=legacy"}`；不读 `DATA_HUB_DIR`、缺目录不报 3 |
| `trader=legacy` | payload 多一键 `"legacy_artifact": true`（`program` 侧没有此键）。`trader_run.run_trader`、`runner._run_one_trader`（`commit` 为真且标记为真）→ `GateFailure("trader=legacy：旧 Bot 交易员产物不得落程序账本（--commit 被拒绝）")`；`settle-orders` 读到前日 `trader_<id>_<d>.json` 含该标记（含只预览）→ `GateFailure("trader=legacy：旧 Bot 产物不进入程序执行链")` |
| `ledger=legacy` | `require_ledger_writable()` 为 `settle_sells` / `settle_buys` 入口第一行调用；`trader` / `settle-orders` / `settle-buys` / `run` 任何 `--commit` 走到写函数均 `GateFailure` 退 2、零写入 |
| `report=legacy` 在 run | 阶段 8 `_stage_report` 认 stdout `skipped` 记 OK「report=legacy，跳过报告」；阶段 8 之后 `_stage_gates_recheck` 整段跳过记 OK「report=legacy，跳过报告补算与复检」（不是独立阶段）。（原阶段 9 `_stage_mail` 已按 2026-12-29 21:33 用户拍板从 run 移除，不再由 run 调度；邮件模块保留。） |
| `run=legacy` | 拒绝发生在 `run_pipeline` 取锁之前；`--json` 走 R-1 失败形态（单行四字段 `ok=false, code=gate_failure, message, exit_code=2`） |

**落地时序约束**：`switches.json` 现值九键全 `legacy`（未改）。接线实现后、`switches.json` 按 §14.9.1 改前，只要实现里 `program` 成为生效值，行为即改变（如 collect 会去抓数）——**接线与 §14.9.1 初始取值必须同一次提交/同一批交付一起落地**，等价性才成立。

### 14.11 验收断言（27 条；命令 + 期望输出）

**命令**（项目解释器 + vendor；测试文件 `tests/integration/test_switch_wiring.py` 由实现方新增）：

```bash
PY="D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"
PYTHONPATH=./vendor "$PY" -m pytest tests/integration/test_switch_wiring.py -q
# 期望输出末行：27 passed（0 failed）；每条测试名带下表断言 ID（如 test_a01_collect_program）
```

**测试约定（硬约束）**：全部用 `tmp_path` 沙箱 + `monkeypatch` 改 `config.SWITCHES_FILE` / `TRADE_DATA_DIR` / `COLLECT_OUT_DIR` / `DATA_HUB_DIR` / `OUTPUTS_DIR` / `DB_PATH`；**不得写真实 `data/outputs/`、`data/collect/` 或 `D:\AI文档\BOT`**；不得为迁就测试改生产代码。所有非 0 的 `--json` 断言额外要求：stdout 单行四字段 `{"ok": false, "code": ..., "message": ..., "exit_code": <进程码>}`（R-1 / D.3），stderr 0 字节（形态以 `tests/unit/test_cli_json_failure.py` 为准）。

**计数口径**：A-13、A-16 自 2026-12-16 W256（N-1 映射定稿，样本 20261211 实测）起按上表正向描述断言；测试条数不变（仍 **27 passed**）。

| ID | 键 / 取值 | 断言（操作 → 期望输出） |
|---|---|---|
| A-01 | collect=program | `cmd_collect` → `fetch.collect_all` 被调 1 次且 `out_dir == config.COLLECT_OUT_DIR`；退出 0 |
| A-02 | collect=legacy | `fetch.collect_all` 0 次；`COLLECT_OUT_DIR` 无新增文件；`store.ingest_all` 调用期间未换源；退出 0；`--json` 含 `"legacy": true`、`"fetch_sec": 0.0`、`"stocks": 0` |
| A-03 | collect=legacy 缺源 | fixture `TRADE_DATA_DIR` 缺 `daily/` → 退出 3（`data_missing`），`fetch.collect_all` 0 次，不读/不写 `COLLECT_OUT_DIR` |
| A-04 | ingest=program | `store.ingest_all` 调用期间 `config.TRADE_DATA_DIR` 指向 fixture `COLLECT_OUT_DIR`（`_source_root` 生效）且行数来自该 fixture |
| A-05 | ingest=legacy | `store.ingest_all` 调用期间 `config.TRADE_DATA_DIR` 指向 fixture legacy 目录；退出 0 |
| A-06 | ingest=program 缺数据 | fixture `COLLECT_OUT_DIR` 无 K 线 CSV 而 legacy 目录有 → 退出 3（`data_missing`），`store.ingest_*` 0 次（不回落 legacy） |
| A-07 | hub（2026-12-24 改真开关） | `grep -rn 'source_of("hub")' stockgroup --include=*.py` → 只允许 `config.py` 的 `hub_root()` 一处；`switches` 输出 hub 第三列恒 `module`；`hub=program` 时 `cmd_ingest_hub` 源目录为 `config.DATA_HUB_BUILT_DIR`、`hub=legacy` 为 `config.DATA_HUB_DIR` |
| A-08 | gate=program | `cmd_check` 调 `check.run_check` 1 次；按可控 `CheckResult` 桩退 0 或 2 |
| A-09 | gate=legacy | `cmd_check` 退 0、`check.run_check` 0 次；stdout 文本含 `gate=legacy`；`--json` 为 `{"ok": true, "exit_code": 0, "as_of": "...", "skipped": true, "skip_reason": "gate=legacy"}`；缺 `DATA_HUB_DIR` 也退 0 |
| A-10 | gate=legacy 在 run | `_stage_check` 不调 `cmd_check`；`_stage_gates` / `_stage_gates_recheck` 不调 `run_gates`；两阶段状态 OK、message 含 `gate=legacy` |
| A-11 | screen=program | `screener.tier.screen` 1 次；`OUTPUTS_DIR/<d>/` 生成 `screen_<d>.json` 与 `全量明细_<d>.csv`；退 0 |
| A-12 | screen=legacy 缺件 | legacy `tiered_<d>.json` 不存在 → 退 3（`data_missing`），message 含 `screen=legacy` 与该路径；`screener.tier.screen` 0 次；产物零写入（不回落 program） |
| A-13 | screen=legacy 有件（N-1 已定稿） | fixture `tiered_20261211.json`（样本副本）经适配器 → 退 0；`screener.tier.screen` 0 次；`OUTPUTS_DIR/20261211/screen_20261211.json`：`pool=4422`、`main={35,87,22,4278,sum 4422}`、`east={4,28,10,4380,sum 4422}`、`m1_mode={full 3965,lite 455,none 2,none_suspended 2,none_no_source 0}`、`board_other=0`；`全量明细_20261211.csv` 23 列、4,422 数据行、`is_limit_up=1` 56 行、`is_limit_down=1` 6 行、`missing` 列全空 |
| A-14 | trader=program | `build_payload` 返回程序载荷；顶层**不含** `legacy_artifact` 键 |
| A-15 | trader=legacy 缺件 | 对应 md 不存在 → `build_payload` 抛 `DataMissingError`（CLI 退 3）；程序策略类实例化 0 次；不回落 |
| A-16 | trader=legacy 有件（N-1 已定稿） | 三份 fixture md 经适配器 → payload 含 `"legacy_artifact": true` 与同形键；程序策略计算 0 次；退 0。逐项期望：`rightlong` total 20454558 / cash 7257458 / mv 13197100 / holdings 2 / orders 2 / trades 0 / candidates 0、count 0；`leftlong` total 18226875 / cash 81175 / mv 18145700 / holdings 3 / orders 0 / trades 0 / candidates 16、count 214；`right` total 20000000 / cash 20000000 / mv 0 / holdings 0 / orders 1 / trades 0 / candidates 1、count 1（600930 tier A structure_cents 414） |
| A-17 | trader=legacy + `--commit` | `trader <id> <d> --commit` → 退 2（`gate_failure`，message 含 `trader=legacy`）；四表与 `account.cash_cents` 零变化 |
| A-18 | settle-orders 遇 legacy 产物 | 上一交易日 `trader_<id>_<prev>.json` 含 `"legacy_artifact": true`（含只预览、不带 `--commit`）→ 退 2，message 含 `trader=legacy`；四表零变化 |
| A-19 | ledger=program | tmp 库 `settle-buys right <d> --plan ... --commit` → 退 0；`trade/holding/ratchet/stopcount` 行数增加、`account.cash_cents` 更新（与 W242 实测 `[1,1,1,3]` 同形） |
| A-20 | ledger=legacy | 同一命令 `--commit` → 退 2（`gate_failure`，message 含 `ledger=legacy`）；四表与 `account.cash_cents` 零变化 |
| A-21 | ledger=legacy 预览 | 同命令不加 `--commit` → 退 0、零写入；回执与 ledger=program 预览**逐行相同** |
| A-22 | report=program | fixture 输入齐备的 tmp `OUTPUTS_DIR` → `run_report` 退 0；四产物 + 两镜像存在、自检通过 |
| A-23 | report=legacy | `run_report` 退 0；`OUTPUTS_DIR` 零新增文件；文本含 `report=legacy`；`--json` 为 `{"ok": true, "exit_code": 0, "legacy": true, "skipped": true, "skip_reason": "report=legacy"}` |
| A-24 | report=legacy 在 run | 阶段 8（报告）状态 OK、message 含 `report=legacy`；阶段 8 后复核不调 `run_gates`；阶段 1~8 全部经桩调用（2026-12-29 起桩清单含 `_stage_hubbuild`/`_stage_ingest_hub`，8 阶段不含邮件桩）；均记 OK |
| A-25 | run=program | 基线：其余键全 program、`run_pipeline` 八阶段全部经桩调用（含 `_stage_hubbuild`、`_stage_ingest_hub`；8 阶段不含邮件阶段）、退 0；进度末态正常 |
| A-26 | run=legacy | `run <d> --force --json` → 退 2（`gate_failure`，message 含 `run=legacy`）；取锁 0 次、进度/flag 文件零写入、各阶段 0 次调用 |
| A-27 | 出口不被接线改变 | 接线后 `-m stockgroup switches --json` 退 0；九键齐全、`kind` 与 §14.4 常量一致；`source` 随 `switches.json` 变化（`collect` 一次 legacy、一次 program 各验一次）；`default_missing` 与 `switches_file` 照旧 |

**与 ADR §5.2 九键双侧断言对照**：collect A-01/A-02；ingest A-04/A-05；gate A-08/A-09（+A-10）；ledger A-19/A-20（+A-21）；report A-22/A-23（+A-24）；run A-25/A-26；hub A-07；screen A-11/A-12（+A-13）；trader A-14/A-15（+A-16）。**ADR §5.3 禁止隐式回退**：A-03、A-06、A-12、A-15 是四组「缺数据必须非 0、不得拿另一侧顶替」的判据。

### 14.12 未决问题与组合约束（2026-12-16 W251）

**组合约束（实现判据）**：

1. **`run=legacy` 一票否决**：不论其它八键取值，退 2、不取锁、不写任何文件、不调任何阶段（A-26）。
2. **`report=legacy` 且 `run=program`**：阶段 8 跳过记 OK；阶段 8 后复核跳过记 OK（§14.10 末表）。阶段 9 发信已按 2026-12-29 21:33 用户拍板移出 run，不再有该阶段。`run --json` 的阶段 message 必须如实写「report=legacy，跳过…」，不得写「4 份产物已落盘」「已发信」。
3. **`ledger=legacy`**：任何命令的 `--commit` 走到 `settle_sells`/`settle_buys` 即退 2、零写入（含 `account.cash_cents`）；只读预览（不带 `--commit`）照常可跑且回执与 program 侧一致（A-21）。
4. **`trader=legacy` 的产物不得进入程序执行链**：`trader --commit` 与 `settle-orders`（任何形态）遇 `legacy_artifact: true` 一律退 2（A-17、A-18）。
5. **`trader=legacy` 且 `gate=program`**（`run=program` 时）：阶段 7 门禁会对适配载荷照常跑等式/停损等判据，载荷缺键或不满足等式时按门禁 FAIL 非 0 退出——预期 fail-closed；该组合是否允许（或规定灰度时 trader 与 gate 必须同侧）**待开发经理拍板**（N-3）。
6. **`screen=legacy` 且 `trader=program`**：`trader` / `report` 读的必是 `data/outputs/<d>/screen_<d>.json`（适配器写出的同名同形产物）；该文件缺失/格式坏由下游按既有数据缺失/门禁失败口径退出，不隐式找回 `program` 结果。反之 `screen=program` 也不读 Bot 产物。

**未决 / 新增问题清单**：

| # | 问题 | 证据缺口 / 现状 | 需要谁定 |
|---|---|---|---|
| N-1 | `screen` / `trader` 的 legacy 内容字段映射（`tiered_*.json` / 三份 md → 程序产物） | **N-1 已定稿（2026-12-16 W256，样本 20261211 实测）**：逐字段映射见 §14.13 与 `docs/架构/legacy产物字段映射定稿_20261216.md`；A-13 / A-16 正向断言生效；真实成交行/右长通过名单等样本未覆盖项仍 fail-closed 退 2 | **已完成（技术架构师 W256，样本由开发经理复制到 `docs/需求/legacy样本/20261211/`；原「待用户复制后再定」阻塞解除）** |
| N-2 | `gate=legacy` 在 `run` 中跳过阶段 4/7（2026-12-29 21:33 去邮件阶段后为 8 阶段，原 9 阶段写 4/7/9；再原七阶段为 2/5/7）是否批准 | ADR §5.2 只写「`cmd_check` 一次都没被调用」；本定稿扩展为 run 内三处全跳过（否则门禁只关一半是假开关）。另：2026-12-29 新增 `hub=legacy` 时跳过阶段 2「派生层生产」与阶段 3「派生层灌库」（记 `SKIP`，开发经理 Q-2 拍板，见命令 9 Q-43 行与设计文档 `docs/架构/设计_20261229_按钮链路接入派生层.md`） | **已批准（开发经理 2026-12-16）：四处全跳过、各记 OK，阶段 message 含 `gate=legacy`；2026-12-29 起 hub=legacy 两阶段记 SKIP（Q-2）** |
| N-3 | `trader=legacy` + `gate=program` 组合是否允许 | 组合下阶段 7 门禁可能对适配载荷 FAIL；允许并接受 FAIL，或禁止组合，都需拍板 | **已裁定（开发经理 2026-12-16）：允许组合、不禁止；门禁照常对适配载荷计算，FAIL 即预期 fail-closed、不加特殊处理** |
| N-4 | 回写 `ADR_20261210_模块开关G-03.md` §3.3 与 §八 Q-3/Q-4 | ADR 非本人创建（C-01 不直接改）；定稿在本文 §14.9~§14.12 与 `docs/架构/G-03模块开关接线定稿_20261216.md` | **已完成（开发经理 2026-12-16 回写 ADR §3.3 与 §八 Q-3/Q-4）** |
| N-5 | §14.9.1 初始取值的落地时机与执行人 | `switches.json` 现值九键全 `legacy`（未改）；接线与取值必须同批落地，否则等价性不成立（§14.10 末） | **已落地（开发经理 2026-12-16 改 `switches.json` 为 Q-3 取值：ingest/hub=legacy，其余七键 program；已用 `switches --json` 实测退 0）** |
| N-6 | `switches.json` 缺 `default` 时兜底 `program` 与「缺键偏保守用 legacy」并存 | 实现未改（仍按 §14.5 回退 `program`）；本定稿只要求九个键显式写出，不改缺省语义 | 无需拍板，记录口径 |

### 14.13 legacy 产物字段映射定稿（N-1，**2026-12-16 W256，样本 20261211 实测**）

> 完整定稿：`docs/架构/legacy产物字段映射定稿_20261216.md`（含 148 字段实测统计、原文片段、正则、逐项期望）。样本 `docs/需求/legacy样本/20261211/` 四文件只读未改。**A-13 / A-16 自本节起按正向断言执行**。

**screen：`tiered_<YYYYMMDD>.json`（裸数组，4,422 条 × 148 键）→ `screen_<d>.json` + `全量明细_<d>.csv`**

| 程序产物字段 | 映射 |
|---|---|
| `as_of` | 命令日期；文件名日期必须等于 as_of |
| `pool` | `len(records)`=4422（= `main.sum` = `east.sum`；不使用 DB `tradable_pool`） |
| `main` / `east` | 逐条 `tier` / `tier_east` 计数：main A35/B87/C22/D4278，east A4/B28/C10/D4380（已用程序 `grade()` 复算 0 不一致） |
| `m1_mode` | 逐条 `m1_mode`：full3965/lite455/none2（none 且 is_suspended=1.0 → none_suspended=2，none_no_source=0） |
| `board_other` | `board` ∉ {沪主板,深主板,创业板} → 0（用规范化 `board`，302132 的 board_raw=其他 不算） |
| `detail_csv` | 同 program（给定 --detail-csv 则填显示路径，否则 null） |
| CSV 23 列 | `code,name,board`；`close_cents`=close×100；`m1_known`=`M1 is not None`；`f1..f4`=F 的 bool→1/0；`m1..m3`=true→1/false→0/None→空串；`p1..p3`；`m_pass`=`int(M1 is True)+int(M2)+int(M3)`；`p_any`；`tier_main/tier_east`；`is_limit_up/down` 用 `contracts.limit_prices()`+`board_price_limit_pct()` 复算（涨停 56 / 跌停 6，与 legacy md 一致）；`missing` **无法重建 → 空串** |

**trader：三份 md → payload（program 18 键 + `legacy_artifact: true`）**

| 程序 payload 字段 | 映射（右长/左长/右交） |
|---|---|
| `trader_id` / `trader` / `as_of` / `principal_cents` | 命令参数 / DB `account.trader` / 命令日期（须等于 md 第一行标题日期）/ DB `account.principal_cents` |
| `cash_cents` / `market_value_cents` / `total_asset_cents` / `profit_cum_cents` / `profit_cum_pct` / `profit_day_cents` / `profit_day_pct` / `realized_cents` / `unrealized_cents` | 从总结区取（右交在文首引用块+第一段）：`可用资金`（右交 `现金`）、`持仓金额`（右交 `持仓市值`）、`总资产`、`总盈亏`+百分比、`当日盈亏`分+百分比、`累计已实现/已实现`、`持仓浮盈/浮盈亏`；金额×100 精确整分；百分数取字面值；右交无百分比且当日盈亏=0 → 0.0；右交已实现/浮盈仅 0 成交且空仓 → 0，否则退 2 |
| `holdings` | 右长/左长：「持有」行，`名称(代码)` 拆 code/name，`数量`→qty，`买入单价`→`cost_px_cents`（×100 ROUND_HALF_UP），`持仓金额`→`market_value_cents`（精确），`last_cents`=市值÷qty 四舍五入，`stop_price_cents`=`止损或止盈价格` 格第一个数值×100 ROUND_HALF_UP，`buy_date=null`；右交按表头列 `买入日期/买入价（含费）/收盘价/市值/止损价（5%线）` 取，占位行→`[]` |
| `trades` | 三份样本均无成交 → `[]`；**任一份出现真实成交行 → 退 2**（字段不可完整映射、样本未覆盖） |
| `orders` | 次日计划表 `买入/卖出` 行（跳过 `代码=—`/`名称含无挂单` 占位行）：`code/name/side/qty`；`price_cents`=`挂单价`（右交 `参考价` 去尾部括号）×100 ROUND_HALF_UP；`exec_date`=章节标题的下个交易日（右长 `12-14` 补年、左长/右交 `2026-12-14`），必须 > as_of；`deferred=false`；`reason`=`触发条件`（右交 `触发依据`）；`source`=`依据`（右交买入 `挂单方式`）；`close_reason=""`；`op_type`：买入→`买入`，卖出按行文含 `止盈` 且不含止损关键词→`止盈`，否则 `止损`；`name` 为 legacy 扩展键 |
| `candidates` / `candidate_count` | 右长：`通过 0` → `[]`/0（`通过 N>0` → 退 2）；左长：候选池表 16 行 → `candidates`（`tier=""`、`reason` 行文本机械重渲染、`structure_cents` 仅 3 只备选取「采用止损」×100，其余 null），`candidate_count`=标题 `共 214 只`；右交：`今日 A 级（1 只）` 的 `**代码 名称**｜` 粗体行 → 1 个（`tier="A"`、`structure_cents`=颈线×100），`candidate_count`=标题数字。`len(candidates)` 可 < `candidate_count`（左长 16<214），消费方以 `candidate_count` 为准 |

**不可适配 → 退 2（`GateFailure`，message 含 `trader=legacy`/`screen=legacy`，产物零写入、不回落）**：标量正则未命中、金额非整分、标题日期 ≠ as_of、章节/表头缺失、`名称(代码)` 不匹配、真实成交行、右长 `通过 N>0`、左长 `共 N 只` 与 `仅列前 M` 行数不等、右交 A 级标题 N ≠ 粗体行数、一致性校验不过（`cash+market_value==total`、`realized+unrealized==profit_cum`、`Σholdings.market_value==market_value`）。**缺件仍退 3（`DataMissingError`）**。**程序策略计算 0 次。**

**样本 20261211 正向期望（A-13 / A-16 断言值）**：
- screen：`main 35/87/22/4278`、`east 4/28/10/4380`、`m1_mode 3965/455/2(none_suspended 2)`、`board_other 0`、CSV 4,422 数据行、涨停 56 / 跌停 6、`missing` 全空、退 0。
- trader：`rightlong` total 20454558、cash 7257458、mv 13197100、holdings 2、orders 2、trades 0、candidates 0/count 0；`leftlong` total 18226875、cash 81175、mv 18145700、holdings 3、orders 0、trades 0、candidates 16/count 214；`right` total 20000000、cash 20000000、mv 0、holdings 0、orders 1、trades 0、candidates 1/count 1（600930 tier A structure_cents 414）；三份均 `legacy_artifact: true`、退 0。

---

## 命令 15. `settle-orders` — 执行上一交易日挂单计划（**2026-12-15 W239 已实现**）

> **当前实现状态（2026-12-15 W239 实测重校）**：
> - **`python -m stockgroup settle-orders` 已注册并实现**：`cli/parser.py:364-381` 注册（`trader_id` choices=三账户、`as_of` type=parse_date、`--commit` default False、`--db`/`--json`）；`cli/commands.py:616-640` 转调 `cli/settle_orders.py`（643 行）与 `cli/settle_orders_fill.py`（526 行）；测试 `tests/unit/test_settle_orders.py`（1159 行，19 条，全过）。
> - W239 回执报基线 759 → 全量 **778 passed**（0 failed），ruff 全过，mypy 84 源文件无问题。**开发经理独立复跑**：`pytest tests/unit/test_settle_orders.py -q` → `19 passed in 30.69s`；副本库只读 `settle-orders right 2026-12-11 --json` → `data_missing`（缺 `20261210` 的 trader 文件）退 3，快照前后 diff → `OK`（`[0,0,0,0] 60000000` 不变）；`-h` 子命令数实测 **17**。
> - 本节**只定 CLI 出口形态**（命令名、参数、stdout/JSON、退出码、幂等口径）。**判定语义、承接载体、冲突优先级、事务边界一律归 `ledger-write-contracts.md` §2.4.7**，本文不重复定义，只引口径；两者冲突以 §2.4.7 为准并回头改本节。
> - 之所以单列一条命令而不是塞进 `trader --commit`：三条理由（输入源不同 / 分层铁律 / `run` 不接 `--commit`）写在 §2.4.7.1，本文不重述。
> - **已知未决（W239 回执第五节）**：B 类买单仍无产出方；A 类买单口径由实现自定；carry 元素含 `plan` 子对象时非严格 10 键；`settle_orders.py` 643 行超 600 行软指标；文本措辞为自定。

### 15.1 命令形式

```
python -m stockgroup settle-orders <trader_id> <YYYY-MM-DD> [--db PATH] [--json] [--commit]
```

| 参数 | 必填 | 含义 |
|---|---|---|
| `<trader_id>` | 是 | `config.ACCOUNT_IDS`（`stockgroup/config.py:92` = `rightlong` / `leftlong` / `right`），注册时用 `choices=list(config.ACCOUNT_IDS)`，与命令 6 `trader`（§六入口）、`settle-buys`（`:224`）同一写法 |
| `<YYYY-MM-DD>` | 是 | **执行日**（判成交那一天），**不是挂单日**；两种书写格式按**附录 A** 由 `type=parse_date` 归一化 |
| `--db PATH` | 否 | 通用选项（`cli/parser.py:109 _add_common_options`） |
| `--json` | 否 | 通用选项（`cli/parser.py:110`），形态见 §15.4 |
| `--commit` | 否 | **缺省 `false`**。不加＝只判不写：库零写入、carry 文件也不写（与命令 6 `--commit`、`settle-buys --commit` 同语义） |

**只接受这五个位置/选项。** 不许加 `--force` / `--allow-duplicate` / `--max-days` / `--price` 之类开关：N 日上限已被 §2.4.6 #2 拍板为「不设」，价格已被 §2.4.6 #2 拍板为「沿用原挂单价」——给它俩开口子等于用命令行绕开拍板。

### 15.2 行为（逐条，语义见 §2.4.7）

1. 取**上一交易日**：复用 `cli/trader_run.py:663 prev_trading_day`，**不许按自然日减一天**（§2.4.7.2）；取不到 → `data_missing`，退出码 3。
2. 读上一交易日 `data/outputs/<prev 紧凑>/trader_<id>_<prev 紧凑>.json` 的 `orders`（**10 键**，`cli/trader_view.py:146` → `:163-177`）；**文件或 `orders` 键缺失 → `data_missing`，退出码 3**，不许当空集退 0（§2.4.7.3）。
3. 读历史未结 carry：`data/outputs/<d 紧凑>/orders_carry_<id>_<d 紧凑>.json`，取 `d <= prev` 中最大一份；**允许缺失**，但回执必须打 `carry_from=none`（§2.4.7.3）。
4. 与当日新 `orders` 同 `(code, side)` 的 carry 条目**作废**，回执打 `superseded=<code>/<side>`（§2.4.7.6）。
5. 口径变更日拒比（§2.4.5 / §2.4.7.8）→ `gate_failure`，退出码 2，零写入。
6. 逐条按 A/B 两类判成交：A 类（`is_settleable` 为假）按执行日 `open_cents`；B 类（`is_settleable` 为真）按 `low_cents`（买）/`high_cents`（卖）判触及、成交价恒为挂单价（§2.4.7.4）。停牌（末根 `trade_date` 不等于执行日）→ 顺延。
7. `--commit` 时先落库（卖走 `settle_sells`、买走 `settle_buys`，两份实现一行不改），库提交成功后再原子写当日 carry（§2.4.7.5、§2.4.7.8）。
8. 打印回执（文本一行摘要 + 逐条明细；`--json` 见 §15.4）。**不加 `--commit` 时，回执里的 carry 数必须用未来式 `will_carry=`**，不许写 `carried=` 冒充已完成（§2.4.7.7）。

### 15.3 幂等

- **判重仍只有 `ledger-write-contracts.md` §5.1 七元组** `(account_id, code, trade_date, side, qty, price_raw_cents, op_type)` 一条；命中 → `skip` 并**打印一行 `skipped`**，不许静默。
- 同日重复 `--commit`：已落库的成交被七元组拦下；carry **整份重写为同一内容**，`carried` 数与首次相等。
- 命令自身**不新增任何表、不新增迁移**（§2.4.6 #5：承接载体＝读文件，不建表）。

### 15.4 `--json` 形态

```json
{
  "ok": true,
  "trader_id": "right",
  "as_of": "2026-12-11",
  "committed": false,
  "prev_trading_day": "2026-12-10",
  "carry_from": "none",
  "orders": 0,
  "filled": [],
  "untouched": [],
  "deferred": [],
  "superseded": [],
  "will_carry": 0,
  "skipped": []
}
```

| 字段 | 类型 | 含义 |
|---|---|---|
| `committed` | bool | 是否真写库（`--commit`） |
| `prev_trading_day` | string | 上一交易日 `YYYY-MM-DD`（判据 O-3 直接读它） |
| `carry_from` | string | 实际读的 carry 所属日期；没读过为 `"none"` |
| `orders` | int | 本次参与判定的挂单条数（上一交易日 orders + carry，去掉被 superseded 的） |
| `filled` / `untouched` / `deferred` / `superseded` / `skipped` | array | 各自明细；`untouched` 与 `deferred` 的区别：前者是 B 类当日未触及、后者是停牌或 A 类待执行 |
| `will_carry` | int | 本次结束后仍将顺延的条数。**`committed=false` 时它是「将会」；`committed=true` 时与当日 carry 文件里的 `orders` 长度必须相等** |

- **`ok: false` 时**按**附录 D.2** 出失败形态，`code` 取**附录 D.2 的封闭集合**（本节用 `usage_error`→1 / `gate_failure`→2 / `data_missing`→3），**不新增码值**。
- 金额字段一律整数分、字段名以 `_cents` 结尾（附录 D.4）；本节的计数类字段（`orders`/`will_carry`）是整数，不加千分位。

### 15.5 退出码

| 退出码 | 条件 |
|---|---|
| `0` | 判定完成（含「无可执行挂单」「全部未触及」「全部停牌顺延」三种正常收尾，且 `--commit` 时 carry 已写） |
| `1` | 参数错误（`conditions: usage_error`）：`trader_id` 不在三值、日期格式非法、未知选项 |
| `2` | `gate_failure`：口径变更日拒比、carry 内部同 `(code, side)` 重复、买单缺 `plan` 子对象、`sell()` 判不可卖、库已落库但 carry 写失败（`message` 必须写明已落库笔数与 carry 目标路径） |
| `3` | `data_missing`：库不存在、取不到上一交易日、上一交易日 `trader_<id>_<prev>.json` 缺文件或缺 `orders` 键 |

> **本节没有任何一条返回 `4`**：`internal_error` 是未捕获异常的兜底（附录 D.2 末注），不属于本命令的契约行为。**也不返回 `not_implemented`**——本节是「实现为零」的目标契约，实现前的真实表现是 argparse 的 `invalid choice`，退 `1`（短语属 `usage_error`），与本表不冲突。

### 15.6 验收（实现后可直接跑；完整判据 O-1~O-12 在 `ledger-write-contracts.md` §2.4.7.9）

```bash
export PYTHONPATH="vendor;."
PY="D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"

# 1) 已注册且在 -h 可见（2026-12-15 W242 实测 17：W239 时为 17 = 原 16 + 本条；W242 补 settle-buys/k1 两章不新增注册，仍 17）
$PY -m stockgroup -h | grep -c "^    [a-z]"
# W242 实测输出：17

# 2) 只读模式零写入（在副本库上跑，勿对真库 --commit）
cp data/stockgroup.db tmp/w237copy.db
SNAP='import sqlite3,sys;c=sqlite3.connect(sys.argv[1]);print([c.execute("select count(*) from "+t).fetchone()[0] for t in ("trade","holding","ratchet","stopcount")], c.execute("select sum(cash_cents) from account").fetchone()[0])'
$PY -c "$SNAP" tmp/w237copy.db > tmp/w237_before.txt
$PY -m stockgroup settle-orders right 2026-12-11 --db tmp/w237copy.db
$PY -c "$SNAP" tmp/w237copy.db > tmp/w237_after.txt
diff tmp/w237_before.txt tmp/w237_after.txt && echo OK      # 期望 OK
# ⚠️ 2026-12-15 W242 实测受阻：本机 data/outputs/ 只有 20261204/20261207/20261209/20261211，无 20261210 目录；上两条命令现退 3（stderr：数据缺失：缺上一交易日挂单计划：data/outputs/20261210/trader_right_20261210.json，请先跑对应子命令），拿不到「期望 OK」。须补齐 20261210 的 trader 产物后重跑；在此之前本条记「实测受阻」，不得写成已通过。

# 3) 上一交易日是真交易日（期望 2026-12-10；周一场景用 2026-12-07 → 期望 2026-12-04）
$PY -m stockgroup settle-orders right 2026-12-11 --json | $PY -c "import json,sys;print(json.load(sys.stdin)['prev_trading_day'])"
# ⚠️ 2026-12-15 W242 实测受阻：退出码 3、stdout 181 B 为失败形态 {"ok": false, "code": "data_missing", "message": "缺上一交易日挂单计划：data/outputs/20261210/trader_right_20261210.json，请先跑对应子命令", "exit_code": 3}，无 prev_trading_day 键；同上，须补齐 20261210 产物后重跑。

# 4) 上一交易日无挂单产出时必须是 data_missing（期望退出码 3，不是 0）
$PY -m stockgroup settle-orders right 2026-12-04 --db tmp/w237copy.db; echo $?
# W242 实测：3（stderr：数据缺失：缺上一交易日挂单计划：data/outputs/20261203/trader_right_20261203.json，请先跑对应子命令）
```

**上面 4 条全部通过才可宣称「命令 15 已实现」**；只跑通第 1 条不算（那是 argparse 的事，与判定无关）。完整 12 条见 §2.4.7.9。

### 15.7 待确认（不许实现方自行决定）

- **`untouched` 与 `deferred` 的划分是否够用**：本节把「B 类当日未触及」与「停牌或 A 类待执行」分开列。若实现方认为还需要「已作废待覆盖」单独一档，须先回头改本节，不许在代码里加第五个键再倒填。
- **回执行数形态**：文本模式目前只定「一行摘要 + 逐条明细」，**具体措辞未写死**（JSON 才是判据面）。若要像 `check` 那样逐行定文案，须另立一节。
- **该命令是否要进 `run`**：**已由 §11.1 P-2 与本节 §15.1 定死「不进」**（settle-orders / settle-buys 落库命令本身仍不进 run，P-2「run 不传 `--commit`」未被推翻）。若将来要接，必须先改 `plan.md` 的性能预算与 `cli-contracts.md` 命令 9 的阶段表（2026-12-29 21:33 起为八阶段表，邮件阶段已移除）。**注意**：§11.1 P-2 是对 `--commit` 的裁定，与 2026-12-29 Q-43 推翻「派生层不进 run」是两件事；本命令不进 run 的结论不变。

---

## 命令 16. `settle-buys` — 买入成交计划落库（**2026-12-15 W242 补专章；实现早于本章，见下**）

> **当前实现状态（2026-12-15 W242 实测重校）**：
> - **`python -m stockgroup settle-buys` 已注册并实现**：`cli/parser.py:221-245` 注册（`trader_id` choices=`config.ACCOUNT_IDS`、`as_of` type=`parse_date`、`--plan` required、`--commit` default `False`、`--db`/`--json`）；`cli/commands.py:597-613` 转调 `cli/trader_run.py:196 settle_buys_run`；落库逻辑在 `account/settle_buys.py:697 settle_buys`（775 行）。测试 `tests/unit/test_settle_buys.py`（21 条 `def test_`，**W242 未跑，不宣称通过**）。
> - 本节**只定 CLI 出口形态**（命令名、参数、stdout/JSON、退出码、幂等口径）。**字段映射、现金等式、判重键、加仓规则、红线、判据 T-1~T-10 一律归 `ledger-write-contracts.md` §2.3（`:46-321`）与 §十四（`:1296`）**，本文不重复定义，只引口径；两者冲突以 §2.3 为准并回头改本节。
> - 之所以单列一条命令而不是塞进 `trader --commit`：见 `ledger-write-contracts.md` §2.3.1（`:63`）。

### 16.1 命令形式

```
python -m stockgroup settle-buys <trader_id> <YYYY-MM-DD> --plan PATH [--commit] [--db PATH] [--json]
```

（`cli/parser.py:221-245` 实测 `-h` 用法行为 `usage: python -m stockgroup settle-buys [-h] --plan PATH [--commit] [--db PATH] [--json] <trader_id> <YYYY-MM-DD>`；位置参数顺序 `trader_id` 在 `as_of` 前，选项以 argparse 任意顺序挂）

| 参数 | 必填 | 含义 |
|---|---|---|
| `<trader_id>` | 是 | 账户标识，`choices=list(config.ACCOUNT_IDS)`（`rightlong` / `leftlong` / `right`，`parser.py:224`）；非法值走 argparse `invalid choice`，退 `1` |
| `<YYYY-MM-DD>` | 是 | 结算日，`type=parse_date`（`parser.py:227`，两种书写格式见附录 A）；也是现金重放的基准日与 `trade_date` 校验基准 |
| `--plan PATH` | **是** | 买入计划 JSON 文件（`parser.py:228-236`，`metavar PATH`、`required=True`）。**顶层必须是数组**，元素为 `plan_buy` 的原样返回（形态见 §2.3.2、`ledger-write-contracts.md:82`）；空数组 `[]` 合法。缺本参数时 argparse 报 `the following arguments are required: --plan`，退 `1` |
| `--commit` | 否 | `action="store_true"`，**缺省 `false`**（`parser.py:237-242`）。不加＝只判不写：库零写入（文本预览，JSON 的 `committed` 为 `action=insert` 的预览项，行尾带「拟写入（未加 --commit）」） |
| `--db PATH` | 否 | 库文件路径，缺省 `config.DB_PATH`（`data/stockgroup.db`）；文件不存在 → `DataMissingError`，退 `3` |
| `--json` | 否 | 输出机器可读 JSON（形态见 §16.4） |

### 16.2 行为（逐条，语义见 `ledger-write-contracts.md` §2.3）

1. 读 `--plan` 文件（`trader_run.py:121 load_plan_file`）：不存在 / 读不了 / 非合法 JSON / 顶层非数组 → `UsageError`（退 `1`）。空数组 → 返回 `[]`，后续零笔，`--commit` 时也不写库、退 `0`。
2. 逐笔 `validate_plan(plan, index)`（`account/settle_buys.py:116`）：元素非对象 / 缺 8 个必填键（`REQUIRED_PLAN_KEYS`：`code,name,qty,price_cents,cost_total_cents,fee_cents,tax_cents,trade_date`）/ 加仓（`is_add_position` 真）缺 3 个合并键（`ADD_POSITION_KEYS`：`qty_new,cost_total_new_cents,cost_px_new_cents`）/ `qty <= 0` → `GateFailure`（退 `2`）。**不校验金额算术**（由生产方 `plan_buy` 保证）。
3. 结算日校验：`str(plan["trade_date"]) != as_of_text` → `GateFailure`，文案「--plan 第 {i} 个元素 trade_date=… 与命令结算日 … 不一致，拒绝落库（现金按结算日重放）」。
4. 幂等判重：`buy_trade_exists`（`settle_buys.py:211`）按七元组 `(account_id, code, trade_date, side='买入', qty, price_raw_cents, op_type='买入')` 查 `trade`；命中即跳过该笔（`skip_receipt`，`committed` 项 `action="skip"`），**不校验 `--commit`**（预览模式也报 skip）。
5. 不加 `--commit`：只调 `plan_receipts(..., applied=False)` 生成预览回执，**不调写库、不查行情**（`_settle_buys_in_db` 只在 `commit` 为真时调 `buy_quotes`），库零写入。
6. 加 `--commit`：每笔一个 `with db.transaction(conn)`（`BEGIN IMMEDIATE`，`write_one_plan`，`settle_buys.py:637`），按以下顺序落五处（`ledger-write-contracts.md` §2.3.3 `:105`、§2.3.4 `:246`）：
   - `trade` 插 1 行（`_insert_buy_trade`，`:297`）；
   - 首批：`holding` 插 1 行（`_insert_holding`，`:359`）；加仓：`holding` 改现有行（`_update_holding`，`:406`），**不新增 `holding` 行**；首批遇已有持仓行 / 加仓无持仓行 → `GateFailure`；
   - `ratchet` 插 1 行（`_insert_ratchet`，`:451`；买入日收盘价 `<= 0` → `GateFailure`「…没有有效收盘价，棘轮初值无从建立」；ATR14 无值 → `chandelier_cents` 落 `0` fail-closed）；
   - `stopcount` 插 3 行（`_insert_stopcount`，`:506`；`line_type` = `止损价` / `颈线` / `吊灯`，计数 `0`）；
   - 最后由 `settle._sync_cash` 按流水重放 `account.cash_cents`（`settle_buys.py:694`；实测 20000000 → 13671102 = 20000000 − 6328898，**现金重放允许为负，不抛异常**）。
7. 两条结构线按账户分流（`stop_and_neckline`，`settle_buys.py:173-208`）：`right` → `(stop_price_cents=0, neckline_cents=structure_cents)`；`rightlong` → `(structure_cents, 0)`；`leftlong` → `(structure_cents, plan["neckline_cents"])`。键缺失按 `0`（「该线不设」）。
8. 文本回执：逐条打印 `item["line"]`；未加 `--commit` 时末尾再打「（未加 --commit，以上为预览，未写库）」（`trader_run.py:296-325`）。

### 16.3 幂等

- 判重键 = 七元组（§2.3.5 `:262`）。**对同一计划重复加 `--commit`**：第一次写 1 笔、第二次只回 `skipped  trade  right 600036 2026-12-04 买入 1500 股 @4218 已存在，未重复写入`，五处行数/现金均不变（见 §16.6 第 4 条）。
- **不加 `--commit` 的预览可任意重跑**：库零写入。
- `trade` 表零唯一约束，判重键是唯一防线（§2.3.5）；不得以 `INSERT OR IGNORE` 之类替代判重。

### 16.4 `--json` 形态（**与附录 D.2 的差异如实登记，见 §16.7 与附录 D.8**）

- 成功（退 `0`）：stdout **一行 JSON**，`json.dumps(payload, ensure_ascii=False)`。W242 实测顶层 **19 键**，**无 `ok` 键**：
  `as_of`, `candidate_count`, `candidates`, `cash_cents`, `committed`, `holdings`, `market_value_cents`, `orders`, `principal_cents`, `profit_cum_cents`, `profit_cum_pct`, `profit_day_cents`, `profit_day_pct`, `realized_cents`, `total_asset_cents`, `trader`, `trader_id`, `trades`, `unrealized_cents`。
  前 18 键与命令 6 `trader --json` 同构（`trader right 2026-12-04 --db <副本库> --json` 实测 18 键）；本命令追加 `committed` 数组。
- `committed`：数组，元素 4 键 `{"table","action","key","line"}`。`table` ∈ `trade` / `holding` / `ratchet` / `stopcount`；`action` 实测取值集合 `insert` / `update` / `skip`（W242 实跑只见到 `insert` 与 `skip`；`update` 仅在源码 `plan_receipts` 的加仓分支存在、**本机未实跑**，标未实测。预览时 `action` 仍为 `insert`，是否写入由 `line` 末尾「拟写入（未加 --commit）」区分——`action="pending"` 源码与实跑都不存在；**W245 裁定：预览 `action` 不新增 `pending`，属既定口径**（见 §16.7 第 3 条））；`key`：`trade` 为「`{account_id} {code} {trade_date} 买入 {qty} 股 @{price_cents}`」，其余表为 `{account_id} {code}`；`line` 为文本行原文。
- 首批 4 项（trade/holding/ratchet/stopcount 各 1）、加仓 2 项（trade insert + holding update，**加仓分支本机未实跑**，仅据 `plan_receipts` 源码）、skip 1 项。W242 实测预览 4 项、落库 4 项、重复落库 1 项（skip）。
- 实测样例（预览，退 `0`，截取 `committed` 首元素）：
  `{"table": "trade", "action": "insert", "key": "right 600036 2026-12-04 买入 1500 股 @4218", "line": "pending   trade  right 600036 2026-12-04 买入 1500 股 @4218 拟写入（未加 --commit）"}`
- 实测样例（落库后，退 `0`）：`committed` 为 1 项 `{"table": "trade", "action": "skip", "key": "right 600036 2026-12-04 买入 1500 股 @4218", "line": "skipped  trade  right 600036 2026-12-04 买入 1500 股 @4218 已存在，未重复写入"}`。
- 失败（退 `2`/`3`，且异常在 handler 内抛出）：**stdout 0 字节**、stderr 打中文原文（如 `门禁失败：--plan 第 1 个元素缺必填键 ['fee_cents']（契约 §2.3.2）`、`数据缺失：数据库文件不存在：…，请先执行 init`），与附录 D.3「带 `--json` 任何退出路径都要出失败 JSON」不一致——见 §16.7 第 2 条与附录 D.8 返工项 R-1。
- 失败（退 `1`，argparse 阶段，如缺 `--plan`）：stdout 一行四字段 JSON，如 `{"ok": false, "code": "usage_error", "message": "用法错误：the following arguments are required: --plan（用法见 python -m stockgroup --help）", "exit_code": 1}`。

### 16.5 退出码

**退出码**：`0` 成功（含空数组、全部 skip、预览）/ `1` 用法错误（argparse 错、计划文件不存在/读不了/非法 JSON/顶层非数组）/ `2` 门禁失败（`validate_plan` 不过、`trade_date` 与结算日不一致、`--commit` 时持仓行冲突、`trade`/`holding`/`ratchet`/`stopcount`/`account` 表缺或账户行缺、买入日无有效收盘价）/ `3` 数据缺失（库文件不存在）。`4`（`internal_error`）不是本命令的契约行为。

> 退出码与 JSON 的对应关系见附录 D.3；`--json` 与退出码互不影响（附录 D.1 第 4 条）。

### 16.6 验收（**全部在副本库上跑**；真库 `data/stockgroup.db` 不跑 `--commit`）

```bash
export PYTHONPATH="vendor;."
PY="D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"
E=tmp/w242ev && mkdir -p $E
cp data/stockgroup.db $E/copy.db
SNAP='import sqlite3,sys;c=sqlite3.connect(sys.argv[1]);print([c.execute("select count(*) from "+t).fetchone()[0] for t in ("trade","holding","ratchet","stopcount")], c.execute("select cash_cents from account where id=?",(sys.argv[2],)).fetchone()[0])'
"$PY" -c "$SNAP" $E/copy.db right

# 1) 预览（不加 --commit）：退 0，文本四行 + 末行，库零写入
"$PY" -m stockgroup settle-buys right 2026-12-04 --plan tmp/w242_plan.json --db $E/copy.db
"$PY" -c "$SNAP" $E/copy.db right        # 期望仍 [0, 0, 0, 0] 20000000

# 2) 预览 --json：退 0，顶层 19 键且无 ok；committed 4 项 action 全 insert
"$PY" -m stockgroup settle-buys right 2026-12-04 --plan tmp/w242_plan.json --db $E/copy.db --json \
  | "$PY" -c "import json,sys;d=json.load(sys.stdin);print(len(d),'ok' in d,[x['action'] for x in d['committed']])"
# 期望 19 False ['insert', 'insert', 'insert', 'insert']

# 3) 落库 --commit：退 0，快照变 [1, 1, 1, 3] 13671102
"$PY" -m stockgroup settle-buys right 2026-12-04 --plan tmp/w242_plan.json --db $E/copy.db --commit
"$PY" -c "$SNAP" $E/copy.db right        # 期望 [1, 1, 1, 3] 13671102

# 4) 幂等：再次 --commit，退 0，仅一行 skip，快照不变
"$PY" -m stockgroup settle-buys right 2026-12-04 --plan tmp/w242_plan.json --db $E/copy.db --commit
"$PY" -c "$SNAP" $E/copy.db right        # 期望仍 [1, 1, 1, 3] 13671102

# 5) 空数组 --commit --json：退 0，committed 为 []
"$PY" -m stockgroup settle-buys right 2026-12-04 --plan tmp/w242_plan_empty.json --db $E/copy.db --commit --json \
  | "$PY" -c "import json,sys;d=json.load(sys.stdin);print(d['committed'],d['cash_cents'])"
# 期望 [] 13671102

# 6) 缺键计划 --commit --json：退 2，stdout 0 字节，stderr 打门禁失败原文
"$PY" -m stockgroup settle-buys right 2026-12-04 --plan tmp/w242_plan_bad.json --db $E/copy.db --commit --json > $E/p6.out; echo $?
# 期望 2、$E/p6.out 为 0 字节、stderr：门禁失败：--plan 第 1 个元素缺必填键 ['fee_cents']（契约 §2.3.2）

# 7) 计划文件不存在：退 1，stderr：用法错误：--plan 文件不存在：<路径>
"$PY" -m stockgroup settle-buys right 2026-12-04 --plan tmp/w242_no_such.json --db $E/copy.db; echo $?

# 8) 库不存在 --json：退 3，stdout 0 字节，stderr：数据缺失：数据库文件不存在：<路径>，请先执行 init
"$PY" -m stockgroup settle-buys right 2026-12-04 --plan tmp/w242_plan.json --db tmp/w242_no_such.db --json; echo $?

# 9) 缺 --plan 带 --json（argparse 阶段）：退 1，stdout 一行四字段 JSON
"$PY" -m stockgroup settle-buys right 2026-12-04 --db $E/copy.db --json; echo $?

# 10) 非法 trader_id：退 1，stderr：用法错误：argument <trader_id>: invalid choice: 'nobody' (choose from rightlong, leftlong, right)（用法见 python -m stockgroup --help）
"$PY" -m stockgroup settle-buys nobody 2026-12-04 --plan tmp/w242_plan.json --db $E/copy.db; echo $?

# 11) trade_date 与结算日不一致（--commit）：退 2，stderr：门禁失败：--plan 第 1 个元素 trade_date=2026-12-03 与命令结算日 2026-12-04 不一致，拒绝落库（现金按结算日重放）
"$PY" -m stockgroup settle-buys right 2026-12-04 --plan tmp/w242_plan_datebad.json --db $E/copy.db --commit; echo $?

# 12) 已落库后再 --json --commit：退 0，committed 1 项 action=skip
"$PY" -m stockgroup settle-buys right 2026-12-04 --plan tmp/w242_plan.json --db $E/copy.db --commit --json \
  | "$PY" -c "import json,sys;d=json.load(sys.stdin);print([x['action'] for x in d['committed']])"
# 期望 ['skip']
```

**上面 12 条全部与期望一致才可宣称「命令 16 的 CLI 出口与契约一致」**；其中第 6/8 条记录的是**当前实现的偏差表现**（stdlib 0 字节），不是期望值（期望见 D.3）。W242 实际执行的输出见 `docs/开发/回执_20261215_W242.md`。

### 16.7 已裁定与待确认（W245 裁定落点，2026-12-15）

- **`--json` 成功形态无 `ok` 键 — 已裁定（W245，2026-12-15 开发经理）**：附录 D.2「成功必有 `ok: true`」保留为**目标契约**，不许改成「契约要求无 ok」；现状（`trader` 18 键、`settle-buys` 19 键均无 `ok`）登记在附录 D.8 第 1 项「现状差异登记」；修实现补 `ok` 属后续统一改造、不在本轮；**§16.4 已验证的 19 键清单不改**。
- **handler 内异常时 `--json` 不出失败 JSON — 已裁定（W245）**：判为**真实现偏差，返工项 R-1**（附录 D.8 第 2 项）；影响**所有子命令**、不限于 16/17；本轮不进、不改代码，由后端开发工程师另单做。
- **预览项的 `action` 字段 — 已裁定（W245）：不改契约、不改代码**：`action` 按落库真实性定义（`insert`/`update`/`skip`），预览沿用 `insert` 是现状；**预览 `action` 不新增 `pending`，属既定口径**；写入与否由 `line` 末尾「拟写入（未加 --commit）」体现。
- **`committed` 的 `key` 对 `holding`/`ratchet`/`stopcount` 只用 `{account_id} {code}`**：对加仓的 `holding update` 与首批 `holding insert` 的 `key` 同形；是否需要 `trade_date` 或批次号区分，待确认。
- **`validate_plan` 不校验金额算术**（如 `cost_total_cents` 是否等于 `price_cents*qty + fee + tax`）：现由生产方 `plan_buy` 保证；是否在此命令加算术门禁待确认（加了会影响既有 T 判据数字）。
- **§15.x 与 §16 的已知未决照旧**：本节未改 `§2.3` 红线（不批量建仓、不自动触发建仓等，`ledger-write-contracts.md:292`）。

---

## 命令 17. `k1` — 关卡 1 的八条数据入库判据（**2026-12-15 W242 补专章；实现早于本章，见下**）

> **当前实现状态（2026-12-15 W242 实测重校）**：
> - **`python -m stockgroup k1` 已注册并实现**：`cli/parser.py:309-329` 注册（`--src PATH`、`--no-ingest`、`--db`/`--json`，**无位置参数**）；`cli/commands.py:933 cmd_k1` 转调 `cli/k1.py:88 run_k1`；判据实现在 `cli/k1_checks.py`（796 行，八条 `check_*`），源扫描 `cli/k1_source.py`（301 行），灌库实测 `cli/k1_ingest.py`（236 行），库访问 `cli/k1_db.py`（184 行）。测试 `tests/unit/test_k1_criteria.py`（13 条 `def test_`，**W242 未跑，不宣称通过**）。
> - 本节**只定 CLI 出口形态**；**判据语义的权威来源是 `docs/运维/替换顺序表_20261208.md` §二序 1（`:52`）与 §三.1（`:81-92`）**，本文只引并转述，不改判据；冲突以替换顺序表为准并回头改本节。
> - 该命令**取代**原「`python -m stockgroup ingest --all` 后人工比对」的验收动作（替换顺序表序 1，`:52`）：`k1` 只读库与源，**从不写目标库**（灌库实测在临时库上做，见 §17.2 第 5 条）。

### 17.1 命令形式

```
python -m stockgroup k1 [--src PATH] [--no-ingest] [--db PATH] [--json]
```

（`cli/parser.py:309-329` 实测 `-h` 用法行为 `usage: python -m stockgroup k1 [-h] [--src PATH] [--no-ingest] [--db PATH] [--json]`）

| 参数 | 必填 | 含义 |
|---|---|---|
| `--src PATH` | 否 | 行情源目录，缺省 `config.TRADE_DATA_DIR`（`= BOT_READONLY_ROOT / "trade_data"`，`config.py:63`）；**只读，不会写入**（`parser.py:312-319`）。非缺省 `--src` 时不实测灌库（见 §17.2 第 5 条） |
| `--no-ingest` | 否 | `action="store_true"`，缺省 `false`（`parser.py:321-327`）。跳过 K1-5/K1-7 的灌库实测——这两条改记 `WARN` 并写明未测原因 |
| `--db PATH` | 否 | 库文件路径，缺省 `config.DB_PATH`（`data/stockgroup.db`）。文件不存在 → `DataMissingError`，退 `3` |
| `--json` | 否 | stdout 一行 JSON（§17.4）；八条判据行与 `SUMMARY` 改写 stderr |

**位置参数**：无（`cli/parser.py:309-329` 只挂三个选项）。

### 17.2 行为（逐条）

1. 解析库路径与源目录（`k1.py:114 _db_path`、`:133 _src_path`）；源目录不是目录 → `DataMissingError`「行情源目录不存在：…」；库不是文件 → `DataMissingError`「数据库文件不存在：…，请先执行 init」（`k1.py:152-210 _run_all`）。
2. 扫描源目录（`k1_source.scan_source`）；`index.files == 0` → `DataMissingError`「源目录里没有任何 K 线 CSV：…」。
3. 只读打开库（`open_readonly`）+ `require_bar_table`（`k1_db.py:96-119`）；`bar` 表不存在 → `DataMissingError`「库内没有 bar 表：…，请先执行 init 并灌入行情」，退 `3`。
4. 依次跑 8 条判据（`k1_checks.py`）：K1-1 `check_per_code`（`:223`）、K1-2 `check_total_rows`（`:277`）、K1-3 `check_unique`（`:305`）、K1-4 `check_day_coverage`（`:345`）、K1-5 `check_idempotent`（`:702`，经 `_run_probe`） 、K1-6 `check_anchor`（`:380`）、K1-7 `check_performance`（`:750`）、K1-8 `check_sample_values`（`:569`）。判据常量：`ANCHOR_DAY="2026-12-04"`（`:53`）、`ANCHOR_ROWS=4602`（`:54`）、`ANCHOR_CAPACITY=636`（`:55`）、`ANCHOR_WARN_MARGIN=60`（`:56`）、`SAMPLE_SEED=20261209`（`:59`）、`SAMPLE_SIZE=20`（`:60`）、`SAMPLE_FORCED=("002731",)`（`:61`）、`SAMPLE_EXCEPTIONS=("002717","301139","603213","603778")`（`:62`）、`MAX_INGEST_SEC=180.0`（`:49`）、`MAX_DB_MB=500.0`（`:50`）。
5. K1-5/K1-7 的灌库实测（`k1.py:213-247 _run_probe`）：给了 `--no-ingest` → `(None, "给了 --no-ingest，跳过灌库实测")`；`--src` 非默认 → `(None, "store.ingest_all 只读缺省源目录、不支持按 --src 换源，对当前 --src 无法实测")`；否则调 `k1_ingest.probe_ingest()` 在 `tmp/` 建临时库连灌两遍后删除，**不碰目标库**。
6. 排序输出（`CRITERION_LABELS`，`k1.py:51`）：8 行 `[k1] {label} {name}: {state} — {message}` + 末行 `SUMMARY k1_pass={pass} fail={fail} warn={warn}`（`k1.py:250 _render_lines`）。三态 `PASS`/`WARN`/`FAIL`（`k1_checks.py:43-45`）；WARN **不**令本命令失败（`_payload` 只看 `has_fail`）。

### 17.3 八条判据与退出码

| 编号 | 文本 `name`（实测） | 判据（引替换顺序表 §3.1 `:85-92`） | 判 `FAIL` 的条件 |
|---|---|---|---|
| K1-1 | `per_code_rows_and_days` | 逐只双向：每个源 CSV 数据行数 = 库中该 `(code,kind)` 行数；`trade_date` 集合双向相等 | 行数不等、源独有日期、库独有日期任一非零 |
| K1-2 | `total_rows` | `SELECT COUNT(*) FROM bar` = Σ(各 CSV 数据行数) | 差 ≠ 0 |
| K1-3 | `unique_key` | `(code, kind, trade_date)` 重复组数 = 0 | 重复组 > 0 |
| K1-4 | `day_coverage` | `DISTINCT trade_date` 集合 == 源 CSV 全部日期集合（双向） | 缺失 > 0 或 多余 > 0 |
| K1-5 | `idempotent` | 同一源连灌两次 `ingest --all`，两次 `COUNT(*)` 相同、重复组仍 0 | 实测不幂等（`--no-ingest`/非默认 `--src` 记 `WARN`，不 FAIL） |
| K1-6 | `history_anchor` | 锚点 `kind='daily' AND trade_date='2026-12-04'` = **4,602**；余量 = 636 −（源中晚于锚点日的交易日数） | 锚点 ≠ 4602 或 余量 ≤ 0；余量 ∈ (0,60] → `WARN`「锚点即将失效」 |
| K1-7 | `performance` | 耗时 < 180 s、库 < 500 MB | 耗时 ≥ 180 s 或 库 ≥ 500 MB（`--no-ingest` 且体积 ≤ 500 MB 记 `WARN`；体积 > 500 MB 仍 `FAIL`） |
| K1-8 | `sample_values` | 固定种子抽 20+1 停牌+4 例外共 25 只，逐根比 `close_cents`/`open_cents`/`high_cents`/`low_cents`/`vol` 五列；全库四哨兵（`high<low`、`close<=0`、`high<max(open,close)`、`low>min(open,close)`） | 不一致根数 > 0 或 哨兵违规行 > 0 |

**退出码**：`0` 八条无 `FAIL`（允许 `WARN`，如 `--no-ingest`、余量告警）/ `1` 用法错误（未知参数、缺少值的选项）/ `2` 任一判据 `FAIL`（`gate_failure`）/ `3` 数据缺失（库文件不存在、无 `bar` 表、源目录不存在、源目录无 CSV）。`4`（`internal_error`）不是本命令的契约行为。

> **`WARN` 不挡过关、也不改退出码**：W242 实测 `--no-ingest` 情况下 K1-5、K1-7 为 `WARN`，退出码只由 FAIL 决定（K1-1/K1-2 FAIL → 退 2）。
> **真库现状（替换顺序表 `:123-125`，2026-12-14 实测）**：冻结源 `data/collect` 对真库跑 `k1 --src data/collect --no-ingest` → `K1-1 FAIL / K1-2 FAIL / K1-5 WARN / K1-7 WARN / 余下 PASS`（`k1_pass=4 fail=2 warn=2`），根因是库里多出滚出 640 根窗口的旧行；**用户 12-14 20:16 定真库停在 12-11，12-15 00:18 定不再重建、序 1 按现有冻结库跑一次记档**（`:118-119`）。W242 在副本库上复现了同一组结果（§17.6 第 1 条），属已知基线，不算实现缺陷。

### 17.4 `--json` 形态

- 文本模式下八条判据行与 `SUMMARY` 写 **stdout**；`--json` 模式下它们改写 **stderr**（`k1.py:341-365 _print_result`），**stdout 只有一行 JSON**（附录 D.1 第 1 条）。
- 顶层键（`k1.py:301-337 _payload` 实测）：`ok`（bool）、`exit_code`（int，与进程退出码相等）、`summary`（`{"pass":N,"fail":N,"warn":N,"total":8}`）、`checks`（数组，8 项，按 `CRITERION_LABELS` 序）。**有 `FAIL` 时**追加 `code="gate_failure"`、`message="以下判据 FAIL：…"`（顿号连接编号，如「K1-1、K1-2」）；**全无 FAIL 时无 `code`/`message` 键**。
- `checks[]` 元素固定 5 键：`label`（`K1-1`…）、`name`（§17.3 表内文本名）、`state`（`PASS`/`WARN`/`FAIL`，不折成布尔）、`message`、`detail`（自由字典，逐条结构不同；W242 未逐键定义，标「待确认」）。
- W242 实测（冻结源、副本库、`--no-ingest`，退 `2`、stdout 4,292 B 一行）：顶层键 `['checks','code','exit_code','message','ok','summary']`，`ok=False`、`code="gate_failure"`、`exit_code=2`、`message="以下判据 FAIL：K1-1、K1-2"`、`summary={'pass': 4, 'fail': 2, 'warn': 2, 'total': 8}`；状态：K1-1 FAIL、K1-2 FAIL、K1-3 PASS、K1-4 PASS、K1-5 WARN、K1-6 PASS、K1-7 WARN、K1-8 PASS。
- 失败（退 `3`，handler 内异常、带 `--json`）：**stdout 0 字节**、stderr 打中文原文（与 §16.4 同一实现偏差，见附录 D.8 返工项 R-1）。
- 失败（退 `1`，argparse 阶段，带 `--json`）：stdout 一行四字段 JSON，如 `{"ok": false, "code": "usage_error", "message": "用法错误：unrecognized arguments: --bogus（用法见 python -m stockgroup --help）", "exit_code": 1}`。

### 17.5 验收（**在副本库上跑**；`k1` 本身不写目标库）

```bash
export PYTHONPATH="vendor;."
PY="D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"
E=tmp/w242ev && mkdir -p $E
cp data/stockgroup.db $E/copy.db

# 1) 文本模式（冻结源、副本库、--no-ingest）：退 2（因真库含窗口外旧行的已知基线，替换顺序表 :123-125）
"$PY" -m stockgroup k1 --db $E/copy.db --src data/collect --no-ingest; echo $?
# 期望（2026-12-15 W242 实测，截 3 行）：
# [k1] K1-1 per_code_rows_and_days: FAIL — 不一致 4456 只 = 0（行数不等 4456 只、源独有日期 0 只、库独有日期 4456 只）；例：daily/000001(源640库642，库独有2024-04-22,2024-04-23)、… 等 4456 处
# [k1] K1-2 total_rows: FAIL — 库 2916227 - 源 2907316 = 8911，差值 = 0
# SUMMARY k1_pass=4 fail=2 warn=2

# 2) --json 形态：退 2，stdout 一行，6 顶层键，summary.total=8，8 个 checks 各 5 键
"$PY" -m stockgroup k1 --db $E/copy.db --src data/collect --no-ingest --json > $E/k1.json; echo $?
"$PY" -c "import json,sys;d=json.load(open(sys.argv[1],encoding='utf-8'));print(sorted(d),d['ok'],d['code'],d['summary']);print([(c['label'],c['state']) for c in d['checks']])" $E/k1.json
# 期望 ['checks', 'code', 'exit_code', 'message', 'ok', 'summary'] False gate_failure {'pass': 4, 'fail': 2, 'warn': 2, 'total': 8}
# 期望 [('K1-1', 'FAIL'), ('K1-2', 'FAIL'), ('K1-3', 'PASS'), ('K1-4', 'PASS'), ('K1-5', 'WARN'), ('K1-6', 'PASS'), ('K1-7', 'WARN'), ('K1-8', 'PASS')]

# 3) 库不存在 --json：退 3，stdout 0 字节，stderr：数据缺失：数据库文件不存在：tmp/w242_no_such.db，请先执行 init
"$PY" -m stockgroup k1 --db tmp/w242_no_such.db --src data/collect --no-ingest --json > $E/k1m.out; echo $?

# 4) 源不存在：退 3，stderr：数据缺失：行情源目录不存在：tmp/w242_no_src
"$PY" -m stockgroup k1 --db $E/copy.db --src tmp/w242_no_src --no-ingest; echo $?

# 5) 未知参数带 --json（argparse 阶段）：退 1，stdout 一行四字段 JSON
"$PY" -m stockgroup k1 --bogus --json; echo $?
```

**上面 5 条与期望一致才可宣称「命令 17 的 CLI 出口与契约一致」**；第 3 条记录的是当前实现的偏差表现（stdout 0 字节），不是期望值。W242 实际执行的输出见 `docs/开发/回执_20261215_W242.md`。

### 17.6 待确认（不许实现方自行决定）

- **`detail` 元素的键结构 — 已收口（W245 裁定，2026-12-15）**：**不定稿，保持自由字典**（`K1Result` docstring 明说「硬套统一键会把信息压掉」，`k1_checks.py:96-97`）。**下游只按 `label`/`state`/`message` 做机器判据，`detail` 仅供人读、不作机器判据**；若未来要按 `detail` 做机器判据，再单独立项定义键。
- **`--src` 非默认时不实测灌库**：`store.ingest_all` 只读缺省源目录，故 `k1 --src <非默认>` 的 K1-5/K1-7 恒 `WARN`（`k1.py:213-247`）。要否扩展 `ingest_all` 支持换源，属实现行为变更，须开发经理定。
- **`--no-ingest` 下 K1-7 的「体积不过则 FAIL」**：`check_performance` 在 `probe is None` 时仍查库体积（实测 `k1_checks.py:750` 语义），即 `--no-ingest` 不豁免体积判据。是否与「`--no-ingest` 只跳过灌库实测」的直觉一致，待确认。
- **`k1_pass=4 fail=2 warn=2` 的真库基线与 §17.3 注脚**：替换顺序表 `:123-125` 已记档为「库待重建/已知基线」；要不要在 `k1` 退出码里区分「已知基线 FAIL」，属判据改动，不在本节范围。
- **`--json` 的 handler 内异常不出失败 JSON**（同 §16.7 第 2 条）：已登记为附录 D.8 返工项 R-1，影响所有子命令、本轮不改代码。
- **成功形态（无 FAIL）未实跑**：`k1.py:301-337 _payload` 源码恒写 `"ok": not has_fail`（成功即 `true`，且无 `code`/`message`）；W242 只实跑了有 FAIL 的退 2 形态，全 PASS 形态的字段与退 0 未实跑，标「待确认」。另：`settle-buys`/`trader` 成功形态无 `ok`（见 §16.7 第 1 条），与本命令不同。

---

## 命令 18. `build-hub` — 自产派生层（**2026-12-24 W195 补专章；W191 已注册并实现一期 W1 三类**）

> **当前实现状态（2026-12-25 W224 订正；原注记为 2026-12-24 开发经理实测 HEAD `dff14cc`）**：
> - 已注册 `build-hub`（`python -m stockgroup -h | grep -c "^    [a-z]"` 实测 **18**），命令文本 `自产派生层数据（build-hub 自产）`。
> - ~~一期目前只实现了 **W1 的三类**~~ → **W1~W4 已全部落地**（HEAD `f4acff3`）：`DATASETS` 十二键齐（`stockgroup/data/hubbuild/build.py:60-81`，W1 三键 + W2 五键 + W3 四键）。**2026-12-31 W308 起（需求 `docs/需求/需求_20261231_pct_watchlist与审计意见.md` A-01）扩为十四键**：在 W3 之后追加 `pct_watchlist`、`audit`（见 §18.9），`--only` 合法键集合 = `DATASETS` 全部十四键，取数一律 `len(DATASETS)`/`','.join(DATASETS)` 现算，**不得写死十二**；不带 `--only` 时缺省集合仍是 W1 三键（`build.py:86 DEFAULT_DATASETS`，W2/W3 全部依赖外网，默认跑会变成长网络任务）。2026-12-25 实跑 `--only snapshot` 退 0、4606 行。
> - 本节按 `docs/架构/派生层生产设计_20261223.md` §1.2 逐字落地；与设计冲突时以设计为准并回头改本节。`--workers` 只收下并校验为正，W1 三类串行，不并发。
> - 实现：`stockgroup/data/hubbuild/{build,writer,meta,derived,reports}.py` 与 `sources/{universe_a,price_index_a}.py`（W1，后端开发工程师）。

### 18.1 命令形式

```
python -m stockgroup build-hub <YYYYMMDD> [--out DIR] [--src DIR] [--only a,b] [--skip a,b] [--workers N] [--json]
```

| 参数 | 必填 | 含义 |
|---|---|---|
| `<YYYYMMDD>` | 是 | 目标交易日；也接受 `YYYY-MM-DD`（附录 A）；非法 → 退 1 |
| `--out DIR` | 否 | 输出根；缺省 `config.DATA_HUB_BUILT_DIR`（`data/hub`）；命中 `D:\AI文档\BOT` 或其子目录 / 落在 `--src` 之内 → 退 1，消息含被拒路径 |
| `--src DIR` | 否 | 行情层输入根（`universe.csv`、`daily/`、`etf/`、`index/`、`quotes_latest.csv`、`meta.json` 所在目录）；缺省 `config.COLLECT_OUT_DIR`（`data/collect`）；必须是 `<src>/meta.json` 的 `as_of` == 目标日，不符 → 退 3，消息含两份日期；命中 BOT 只读区 → 退 1；**只读不写** |
| `--only a,b` / `--skip a,b` | 否 | 逗号分隔数据集键；键必须在 `DATASETS` 内（**2026-12-31 起 14 键**，含 `pct_watchlist`、`audit`，见 §18.9）；未知键、范围外键、同键同时出现 → 退 1；不传时缺省仍是 `DEFAULT_DATASETS`（W1 三键），不变 |
| `--workers N` | 否 | 并发数，缺省 16；≤0 → 退 1；数据集串行，不并发 |
| `--json` | 否 | stdout 单行 JSON；见 §18.4 |

### 18.2 输出（文本模式）

```
[build-hub] universe rows=4606 elapsed=12ms
[build-hub] tradable_pool rows=4422 elapsed=3ms
[build-hub] price_index rows=4606 elapsed=18ms
[build-hub] SUMMARY datasets=3 rows_total=13634 gaps=0 elapsed=3.27s out=<dir>
```

- 每个数据集一行 `[build-hub] <key> rows=<n> elapsed=<ms>ms`，按规范序输出（`--only` 过滤后保持固定序）。
- 末行 `[build-hub] SUMMARY datasets=<k> rows_total=<n> gaps=<g> elapsed=<s> out=<dir>`。

### 18.3 退出码（附录 B 的子集）

| 码 | 触发 |
|---:|---|
| `0` | 本次请求的全部数据集落盘成功 |
| `1` | 用法/参数/守卫错误：日期非法、`--out`/`--src` 指 BOT 只读区或 `--out` 落在 `--src` 内、`--only`/`--skip` 未知键或范围外键或同键、`--workers` ≤0 |
| `2` | 有数据集取数失败或校验不通过（缺列、行数对不上），已在 stdout 指明键 |
| `3` | 上游输入缺失：`<src>` 目录不存在、`<src>/meta.json` 不存在、或 `--src` 的 `meta.json` `as_of` 与目标日不等（消息含两份日期） |

### 18.4 `--json` 形态

单行 JSON，`json.loads()` 可直接解析：

```json
{"ok": true, "exit_code": 0, "as_of": "2026-12-22", "datasets": [{"key": "universe", "rows": 4606, "elapsed_ms": 12, "gaps": 0}], "gaps_total": 0, "out": "data/_w1"}
```

| 字段 | 类型 | 含义 |
|---|---|---|
| `ok` | bool | 成功为 `true` |
| `exit_code` | int | 退出码（0/1/2/3），与进程码一致 |
| `as_of` | string | `YYYY-MM-DD`（带横线）|
| `datasets` | array | 每项 `{key, rows, elapsed_ms, gaps}` |
| `gaps_total` | int | 本次 gaps 合计条数 |
| `out` | string | 输出根字符串路径 |

### 18.5 幂等与副作用

- **幂等**：同日同 `--src` 连跑两次，所有 `<数据集>_<d>.csv` 与 `_latest.csv` 的 md5 逐个相同；`gaps_<d>.json` md5 相同；`bom_manifest.json` 第二次起内容不变；meta 除 `generated_at` 与耗时类字段外相同（排序固定 code 升序或源序）。
- **副作用**：只写 `--out` 指向的目录；不写 `data/outputs`、`data/collect`、`D:\AI文档\BOT`；`--src` 只读；`--out` 与 `--src` 外的文件一律不动。
- **不做的事**：一期不改 `check.py` 十项断言、不改 `ingest_hub.py` 灌库逻辑、不改 `contracts.py` 既有列元组（仅新增三组，见 `dff14cc`）。

### 18.6 数据集级口径（`snapshot` 两级取数，2026-12-25 W224 补）

`snapshot` 的自产口径自 W4-b（`af7473f`）起由「Wind 首发 5 列 + 腾讯回源」改为**两级**，完整契约见 [`hubbuild_snapshot.md`](hubbuild_snapshot.md)（本节的摘要与之冲突时以该文件为准）：

1. **一级 `--src` 当日归档**：`<src>/quotes_latest.csv` 存在且含该 `code` 时，`name/last/prev_close/open/high/low/vol/amplitude` **八列**取归档（`vol` 单位手 → 写入 ×100 换成股）；表头不符 `QUOTES_LATEST_COLUMNS` 抛 `ContractError`，不静默跳过。
2. **二级回源**：无归档文件或归档缺该代码时，按原口径 Wind 五列纯价格首发、逐列退腾讯。
3. **meta.checks 三字段**：`archive_used`（归档供价只数）、`archive_missing`（归档无该代码只数）、`archive_conflict`（归档与实时 `last` 相对差 > 0.5 百分点只数，只计不阻断）；不变式 `archive_used + archive_missing = 当日快照行数`（12-25 实测 `4606 + 0 = 4606`）。
4. **历史回放**：回放历史日必须给指向含当日 `quotes_latest.csv` 的 `--src`，否则快照为实时行情、不得与该日 `price_index` 互证。

### 18.7 验收（W1 已实跑；W2~W4 落地后补）

```bash
PY="D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"
# 1) 历史日指定 --src：退 0，三行 + SUMMARY，rows 4606/4422/4606
PYTHONPATH="vendor;." "$PY" -m stockgroup build-hub 20261222 --src data/tmp/w167/collect --out data/_w1 --only universe,tradable_pool,price_index
# 2) 当日直跑（data/collect meta.json as_of=2026-12-23）：退 0
PYTHONPATH="vendor;." "$PY" -m stockgroup build-hub 20261223 --out data/_w1_1223 --only universe,tradable_pool,price_index
# 3) 不给 --src（默认 data/collect as_of=2026-12-23 ≠ 20261222）：退 3，消息含两份日期
PYTHONPATH="vendor;." "$PY" -m stockgroup build-hub 20261222 --out data/_x --only universe,tradable_pool,price_index; echo $?
# 4) --src 指 BOT 只读区：退 1，消息含被拒路径
PYTHONPATH="vendor;." "$PY" -m stockgroup build-hub 20261222 --src "D:/AI文档/BOT/groups/股票投资组/data_hub" --out data/_x --only universe; echo $?
```

W1 实跑结果（2026-12-24 开发经理复核，回执 `docs/开发/_回执_20261224_W2_后端开发工程师.md` 不提交）：条 1 退 0、rows 4606/4422/4606、`gaps=0`；条 2 退 0；条 3 退 3；条 4 退 1。`tests/unit/test_hubbuild_w1.py` 13 passed；`tests/unit/test_check.py` 25 passed；`tests/unit/test_field_comments.py` + `test_contract_surface.py` + `test_hubbuild_w1.py` + `test_check.py` 76 passed（2026-12-24 复跑）。

> 命令 18 的 W2~W4 验收（snapshot/snapshot_etf/valuation/pct_local/moneyflow、f10/indicators/lhb/block 行数 4606/5/4606/4606/4606 与 4606/4606/77/123、compare 12 类、hub 开关接线）按设计 §5.2 与 §6 执行，待各段落地后在本节补实测数字。

### 18.8 gaps（数据缺口）口径 — 2026-12-31 Wind 缺失期（需求单 `docs/需求/需求_20261231_Wind缺失期口径对齐.md` A-06；裁定 #1/#5）

根文件形状**不变**：`data/hub/gaps_<YYYYMMDD>.json` = `{"as_of":"YYYY-MM-DD","count":<int>,"gaps":[{code,field,error}]}`，`count == len(gaps)` 现算（设计 §四.3）。**条数不设阈值、不参与判定**（`check` 只判 `FAIL=0` 与 `mismatch=0`，见 §18 开头「gaps 是当日事实」）；**不与股票投资组的 gaps 条数硬比**（裁定 #5：`pct_watchlist`、审计意见不在我方 12 个数据集内，不扩 ingest）。

**Wind 缺失期（`wind_` 六列全空）必须存在的条，逐条点名**：

| # | `code` | `field` | `error` 必须写明 | 判据 |
|---|---|---|---|---|
| 1 | `ALL(<全池只数>)` | `main_net_20d/main_net_20d_pct/days_20d/main_net_60d/main_net_60d_pct/days_60d`（= `moneyflow_a.py:186-193` 的 `REPLAY_SIX_COLUMNS` 用 `"/"` 拼接，逐字同现 `_collect_replay` 的 `field`） | 20/60 日固定只走 Wind；**不调东财 fflow、不回放 moneyflow 缓存**，六列整列留空（不填 0、不用前一日值、不跨源填充） | **不得**再出现「改回放 <日期> 的 moneyflow 缓存…非实时值」话术（A-06 第二条） |
| 2 | `ALL(<全池只数>)` | `wind_main_net_20d/wind_main_net_20d_pct/wind_days_20d/wind_main_net_60d/wind_main_net_60d_pct/wind_days_60d`（= `moneyflow_a.py:122-128` 的 `WIND_COLUMNS` 拼接） | Wind 六列失败批数与首例原文（现 `_append_wind_gaps` :1190-1199 已有，照旧） | A-01 两条一起看：Wind 空 → 全池 `m1_mode=none` |
| 3 | `002717` / `002731` / `301139` **各 1 条** | `main_net/main_net_5d` | 腾讯排行榜 `getBoardRankList` 未返回该代码（长期停牌/退市整理不在排行榜），`moneyflow_<d>.csv` 该行 `main_net`、`main_net_5d` 为空、`*_status=missing`，当日 `is_suspended=1`；不估算、不用旧值顶 | **A-06 第一条**：gaps 中出现这 3 只的 main_net 缺失条。**老实现没有这条**（实测 `gaps_20261230.json` 7 条里没有 `main_net`，`zljlr/d5_net` 那种逐只条是 12-04 旧仓号的，`field` 不是它） |

**测得事实（2026-12-31，供实现方对表）**：`data/hub/资金流/moneyflow_20261230.csv` 4606 行中 `main_net`/`main_net_5d` 为空恰好 **3 行** = 002717（`*ST岭南`，`flow_last_date=2026-10-12`）/ 002731（`萃华退`，`2026-11-12`）/ 301139（`元道退`，`2026-10-27`），三行 `*_status=missing`；`data/hub/收盘快照/snapshot_20261230.csv` 三只 `is_suspended=1`；`moneyflow_20261230.meta.json` 的 `fallback_used=true`、`fallback_source_date=20261229`（**这是旧口径留下的**，2026-12-31 起不再写回放标记，`fallback_used` 恒 false / 或其契约位由后端随分支删除一并收口，不得再为 true）。**2026-12-30 现存 `gaps_20261230.json` 的 7 条**含第 1 条的旧话术（「改回放 2026-12-29 的 moneyflow 缓存…六列至少一列非空 3042 只」）与第 2 条，**不是** 12-31 后的产出，不得当验收样本。

**实现落点（后端）**：
- `stockgroup/data/hubbuild/sources/moneyflow_a.py:1044-1099 _collect_replay`（:1088-1098 写「改回放…缓存」条）→ 在缺失期分支**不再调用**（或整函加缺失期守卫），第 1 条的文案改由缺失期分支直接 append；
- `:1360-1462 _collect_sources` 的 `:1417-1443` 三个分支（`not em_ok` / `tripped` / `degraded`）是仅有的两处**写回放条**的入口，**改这三支**即可，别处不动；
- `:188-193` `REPLAY_SIX_COLUMNS` 与 `:122-128` `WIND_COLUMNS` 是唯一列名来源，**不得在别处手写列名串**（自检：grep `改回放` 在 `moneyflow_a.py` 全仓 0 命中，且输出 `gaps_<d>.json` 无该字样）；
- 第 3 条：`load_moneyflow`（`:1511-1558`）在 `_assemble_rows`（`:1553`）之后按行扫 `main_net == ""` 或 `main_net_5d == ""` **逐只 append**（`code=row["code"]`、`field="main_net/main_net_5d"`），与 `_append_wind_gaps`（`:1556`）同一批；**不得**写成一条 `ALL(n)` 汇总（A-06 要逐只点名）；
- Wind 停/缺失期的 `_collect_sources` 三个分支：`em_ok` 为 false 时（东财不可达）不得再试回放，直接六列留空 + 第 1 条；`em_ok` 为 true 且东财实时值可用时，**也只有 Wind 有值才填**（`m1_mode` 只 `full`/`none`，见 `csv-contracts.md` §3.5 与 `screen-contracts.md` §4.2）。

**验收（A-06，命令 + 期望）**：
```bash
PY="D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"
PYTHONPATH="vendor;." "$PY" -c "import json;d=json.load(open('data/hub/gaps_20261230.json',encoding='utf-8'));print(d['count'],[(g['code'],g['field']) for g in d['gaps']])"
```
期望：`count == len(gaps)`；含 3 条 `code` 分别为 `002717/002731/301139` 且 `field == 'main_net/main_net_5d'` 的记录；全文无 `改回放` 字样；`ALL` 条 `field` 为 `REPLAY_SIX_COLUMNS` 拼接的六列**或** `WIND_COLUMNS` 拼接的六列**二选一各自合法**（两者 `field` 不同列名，不得混写）。
```bash
PYTHONPATH="vendor;." "$PY" -m pytest -q -k "moneyflow and gap"
```
期望：上述两条断言有对应单测（至少 1 条覆盖「东财不可达 → 六列留空 + 第 1 条」、1 条覆盖「三只 main_net 空 → 逐只 gap」），`passed` 全绿，基线失败数照 AGENTS.md E-02 并列。

**不做（边界，需求 §四）**：不扩 ingest 到 `pct_watchlist` / `policy` / `audit`；不改 `check.py` 的 gaps 自洽断言；不把 gaps 条数做阈值；**Wind 恢复日是否恢复东财兜底与旧三支口径由用户在恢复日另行裁定，本次不预埋开关**。
> **注（2026-12-31 W308 追加）**：上行「不扩 ingest 到 pct_watchlist / audit」只指 W297 的 `moneyflow` 缺失期单。W308 需求 `docs/需求/需求_20261231_pct_watchlist与审计意见.md` A-07 明确这两数据集已有 `ingest_hub.py` 的 `HubDatasetSpec`（`pct_watchlist`→`valuation_watchlist`、`audit`→`event_audit`，两者 12-31 实测分别 1101/880 行），**入库照旧、不改表、不扩别的**；生产侧新增见 §18.9 与 `csv-contracts.md` §3.6。

### 18.9 `DATASETS` 12 → 14 键（`pct_watchlist`、`audit`）与 runner 现算（2026-12-31 W308；需求 A-01 / A-07）

**集合**：`stockgroup/data/hubbuild/build.py:60-101 DATASETS` 由 12 键扩为 **14 键**，固定规范序在原 12 键之后追加：
`pct_watchlist`（落 `估值/pct_watchlist_<d>.csv`，subdir `估值`，15 列，BOM）、`audit`（落 `事件/audit_<d>.csv`，subdir `事件`，5 列，BOM）。
- `DEFAULT_DATASETS` **不变**（仍 `W1_DATASETS` 三键）；不传 `--only` 时默认集合不变（A-01 第三句）。
- `--only` / `--skip` 合法键集合 **== DATASETS 全部 14 键**（实现上取 `','.join(DATASETS)`，不许写死）；未知键仍退 1（A-01）；`build-hub 20261231 --only pct_watchlist,audit` 退 0，stdout 有这两行 + SUMMARY。

**文本 / JSON 形态不变**（§18.2 / §18.4）：每数据集一行 `[build-hub] <key> rows=<n> elapsed=<ms>ms`、`--json` 的 `datasets` 每项 `{key, rows, elapsed_ms, gaps}`；SUMMARY 的 `datasets=<k>` 是本次选中个数（现算）。

**微分语义（必须写进实现，不得靠 day 判断）**：
- `pct_watchlist` 与 `audit` 的输入是**名单请求文件**（`<out>/名单请求/pct_watchlist_<YYYYMMDD>.txt`，只读），**不读 `--src` 的行情文件**（与 W1/W2 不同）；名单缺失不触发 `--src` 的 `data_missing` 退 3——**按 0 行落盘 + gaps 退 0**（`csv-contracts.md` §3.6.4）。
- 两键与 `--src` 守卫的关系：**不豁免**——`--src` 的 `meta.json` `as_of != 目标日` 仍是命令级退 3（§18.3；`build.py:393-422 _validate_src`），`--only pct_watchlist,audit` 也照走该守卫，实现方不得为两键另开后门；若确要豁免须开发经理另批。
  ⚠️ 实测（2026-12-31）：`data/collect/meta.json` 的 `as_of="2026-12-30"`，所以 A-01 命令 `build-hub 20261231 --only pct_watchlist,audit` 若不给 `--src` 指向 as_of=12-31 的源，会先撞 `--src` 守卫退 3——这不是两数据集失败；验收须给 `--src` 指向当日源（或采到 12-31 数据后再跑），实现方不得为此改守卫。
- 两数据集**写 `bom_manifest.json`**：首次出现自动登记（`pct_watchlist`→`"BOM"`、`audit`→`"BOM"`，实测历史份都带 BOM）；此后改动即 FAIL。

**runner（阶段 2「派生层生产」`stockgroup/pipeline/runner.py`）**：
- 成功判据（§9 阶段表已改）：`--json` 的 `datasets` 键集 == `DATASETS` **现算**（`sorted(keys) != sorted(DATASETS) or len(keys) != len(DATASETS)` 即失败），**不得写死 12**；`runner.py:806` 注释、`:837` 报错文案「派生层生产的数据集不是全 12 个（实际 {len(keys)} 个）」、`:861` 摘要「派生层生产完成，12 个数据集」、`:876` 文档串「--only 全 12 数据集键」、`pipeline/progress.py:44` 注释「12 数据集」**五处一律改为 f-string 取 `len(DATASETS)`**（报错文案形如 `派生层生产的数据集不是全部 {len(DATASETS)} 个（实际 {len(keys)} 个）`、摘要 `派生层生产完成，{len(DATASETS)} 个数据集`）；自检：`grep -rn "12 个数据集\|全 12\|十二" stockgroup/` 零命中（`build.py:335/369/566` 三处文档串同步改）。
- `_stage_hubbuild` 的 `only=",".join(DATASETS)`（`runner.py:897` 附近，现状已是现算，保持）；`hub=legacy` 两阶段仍记 `SKIP`（不改）。
- 新增两键进入 `run` 的 `hub=program` 路径后，阶段 2 的 meta 存在性循环（`:846` 起）按 `DATASET_SPECS` 逐键查 `<subdir>/<prefix>_<compact>.meta.json`，两键须在 `DATASET_SPECS` 内有 spec 条目（prefix `pct_watchlist` / `audit`，subdir `估值` / `事件`），否则该循环 `spec is None` 会记「meta 缺失」失败。
- `_hubbuild_summary` 的 `summary` 前缀与 `gaps_total` 拼法不变。

**验收（A-01 / A-07）**：
```bash
PY="D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"
PYTHONPATH="vendor;." "$PY" -m stockgroup build-hub 20261231 --only pct_watchlist,audit; echo $?        # 期望 0 + 两行 + SUMMARY
PYTHONPATH="vendor;." "$PY" -m stockgroup build-hub 20261231 --only nope; echo $?                        # 期望 1（未知键）
PYTHONPATH="vendor;." "$PY" -c "from stockgroup.data.hubbuild.build import DATASETS; print(len(DATASETS), DATASETS[-2:])"  # 期望 14 ('pct_watchlist','audit')
grep -rn "12 个数据集\|全 12\|十二" stockgroup/ --include=*.py   # 期望无输出
```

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
| `3` | 数据缺失 | 所需数据集不存在或 as_of 落后；**2026-12-24 补**：上游输入根缺失或 `--src` 的 `meta.json` `as_of` ≠ 目标日（`build-hub`，见命令 18 §18.3） |

**`2` 与 `3` 必须可区分**：`2` 是「数据在但不对」，`3` 是「数据没到」。混用会让流水线无法判断该重跑抓数还是该报警。

各命令正文的「**退出码**」一行只列该命令实际会返回的子集，语义一律以上表为准。

> **`4` 只在 `--json` 下存在**（附录 D.2）：未预期异常统一为 `internal_error` / 退 `4`。文本模式**不新增 `4`**，保持 `main()` 现有行为（异常冒泡）。要不要文本模式也加 `4` 属新增行为，登记待开发经理裁定。

---

## 附录 C 待确认

> 全局总表见 `../README.md` §3（含「卡住哪个模块 / 是否阻塞开工 / 归属谁定」）。

- `trader` 默认不写库（只读复盘），是否可接受？还是要求复盘即入库？（Q-14）
- `run` 的 25 分钟上限是否需要更严（现 collector 实测 514s 已占 8.6 分钟）？（Q-15）
- ~~`ingest` 需要 `--all` 全量历史灌入与 `ingest-hub` 子命令吗？~~ → **已定**：用户 2026-12-05 拍板「历史数据全量迁移」，两个入口均采纳，见命令 3 与命令 4。
- **`ingest-hub` 与 `ingest` 是否该合并成一个 `ingest --layer bar|hub|all`**：现方案分成两条命令（命令 3、命令 4），理由是两层数据结构与门禁不同（行情 vs 11 类数据集），合并会重演 12-03 两层混写。该决策作出时尚只有 9 条命令，加上后来补入的 `init` 与 `account init`、2026-12-06 补入的 `collect`、2026-12-11 补入的 `ui`、2026-12-14 补入的 `switches`、2026-12-15 补入的 `settle-orders`/`settle-buys`/`k1`、2026-12-24 补入的 `build-hub` 后**当前契约共 18 章**（见文首命令清单）。（Q-26）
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

> **进度（2026-12-10）**：命令 4 `ingest-hub` 与命令 5 `check` 的字段**已定稿**（W139），不再标「待定稿」；其余 5 条（`screen`/`report`/`run`/`caliber-diff`/`bench`）仍待定稿。

> 这 **7** 条（`ingest-hub` / `check` / `screen` / `report` / `run` / `caliber-diff` / `bench`）当前一律 `raise NotImplementedError`。**命令 15 `settle-orders` 不在本小节的 7 条里，也不在 D.5 任何字段表中**——它的 `--json` 字段表直接写在命令 15 §15.4（2026-12-15 W237 定稿，**2026-12-15 W239 已实现**），其字段也不进本节的「待实现时定稿」清单，避免两处各写一套。**命令 16 `settle-buys` 与命令 17 `k1` 同样不进 D.5**（2026-12-15 W242 补专章）：它们的 `--json` 形态分别写在 §16.4 与 §17.4（实测值），字段也不在 D.5 的 7 条里。~~原写「8 条」，已实测订正为 7 条——`trader` 已实现，见本小节命令 6~~。下表**只给已能确定的字段名与语义**；标 `(未实现)` 表示字段集可能随实现增补。**凡标注「待实现时定稿」的，实现前必须先回来改本节，不许先写代码再倒填文档。**

**命令 4 `ingest-hub`**（**字段已定稿**，W139 于 2026-12-10；实现仍未写）

> 本节原标「`datasets` 键名与 `gaps` 元素结构待实现时定稿」，现按 `data-model.md` §2.9（同次 W139 定稿）补齐。**`datasets` 的键取短名**（与下方实测 stdout 输出行逐字一致），**入库表名是另一套名字**（见 `data-model.md` §2.9.1），两者有 4 处不同：`indicators`→`financial_indicator`、`pct_local`→`valuation_percentile`、`pct_watchlist`→`valuation_watchlist`、`lhb`→`event_lhb`。

| 字段 | 类型 | 含义 |
|---|---|---|
| `date_from` / `date_to` | string | 区间端点 `YYYY-MM-DD`（交易日，闭区间） |
| `datasets` | object | 数据集名 → 当日份数（**11 类**，键名见下表；原写「10 类」是笔误——`命令 4` 正文的实测输出行本身就有 11 个键。另 6 类照入库但不进本对象，见 `data-model.md` §2.9.12） |
| `days_all_tables` | int | 全表齐的日数（实测基准 **5**，11 类口径） |
| `days_core_only` | int | 仅核心表齐的日数（实测基准 **21**） |
| `gaps_written` | int | 写入的缺口记录数（实测基准 **47**，11 类口径） |
| `scanned` | int | **全盘扫描**到的份数（含区间外与区间内），实测基准 **381**。2026-12-11 前该栏名叫 `files`，改名后取值逐字未变 |
| `ingested` | int | **区间内实际入档**的份数，实测基准 **307**；`scanned − ingested` = 74（区间外 68 + 非交易日 6） |

**`datasets` 的 11 个键名（逐个写死，顺序固定便于 diff）**：

> **键名口径（W139 定，2026-12-10）**：`datasets` 的键取**短名**，与 `命令 4` 正文实测输出行（`universe=21 … policy=6`）逐字一致；**表名另有一列**，两者不是一回事。不要拿 `data-model.md` §2.9.1 的英文表名当 `datasets` 的键——那样会让已有的 stdout 样例与 `quickstart.md:106` 同时失效。

| # | `datasets` 键（stdout 用） | 入库表名（`data-model.md` §2.9.1） | 磁盘来源（`data_hub/` 下） | 区间基准份数 |
|---:|---|---|---|---:|
| 1 | `universe` | `universe` | `标的池/universe_<d>.csv` | 21 |
| 2 | `snapshot` | `snapshot` | `收盘快照/snapshot_<d>.csv` | 21 |
| 3 | `moneyflow` | `moneyflow` | `资金流/moneyflow_<d>.csv` | 21 |
| 4 | `price_index` | `price_index` | `行情索引/price_index_<d>.csv` | 21 |
| 5 | `valuation` | `valuation` | `估值/valuation_<d>.csv` | 19 |
| 6 | `indicators` | `financial_indicator` | `财务/indicators/indicators_<d>.csv` | 19 |
| 7 | `pct_watchlist` | `valuation_watchlist` | `估值/pct_watchlist_<d>.csv` | 18 |
| 8 | `pct_local` | `valuation_percentile` | `估值/pct_local_<d>.csv` | 8 |
| 9 | `f10` | `f10`（+ `f10_board`） | `基础资料/f10_<d>.csv` | 12 |
| 10 | `lhb` | `event_lhb` | `事件/lhb_<d>.csv` | 18 |
| 11 | `policy` | `policy` | `政策/policy_<d>.csv` | 6 |

> **`datasets` 的值口径**：该数据集在 `[date_from, date_to]` 区间内**磁盘实有份数**，不是「成功入库份数」。份数 < 基准即存在缺口，逐条写 `ingest_gap`（`ingest_gap.dataset` 存**短名**，与 `datasets` 的键同域，便于两处对账）。

**`gaps_written` 写出的 `ingest_gap` 元素结构（即 `data-model.md` §2.9.8 的表行）**：

| 列 | 类型 | 含义 |
|---|---|---|
| `as_of` | string | 缺数据的交易日 `YYYY-MM-DD` |
| `dataset` | string | 上表 11 个短名之一（与 `datasets` 的键同域） |
| `missing_reason` | string | **三值**：`no_source` / `not_generated` / `failed`，由 `CHECK` 约束锁定 |
| `detail` | string \| null | 补充说明，如「该数据集自 20261123 才开始生成」 |
| `detected_by` | string \| null | `hub_file`（磁盘无该日文件）/ `meta_as_of`（meta 与文件名不符） |

**三值判定边界（不许有第四种值，不许用空串冒充）**：

| 值 | 判定条件 |
|---|---|
| `no_source` | 该数据集在磁盘上**从未有过** `as_of` 当日或之前的任何一份文件 |
| `not_generated` | 该数据集此前有过份，但 `as_of` 当日没有生成 |
| `failed` | 当日份存在，但 meta 的 `as_of` 与文件名日期不一致，或 meta 自报采集失败 |

> ⚠️ **`valuation_percentile` 的行内 `as_of_date` 不触发 `failed`**：实测 `pct_local_20261208/09/10.csv` 三份的行内 `as_of_date` 全是 `2026-11-23`，但三份的 **meta `as_of` 与文件名一致**（`2026-12-08/09/10`），不满足上表 `failed` 的触发条件。分区键一律取**文件名日期**，行内列原样存 `as_of_date` 只作数据源标注（依据见 `data-model.md` §2.9.9；与 `stockgroup/data/port_impl.py:626-680` 既有实现一致）。若判成 `failed`，`gaps_written` 会从 47 变成 50 并撞 `plan.md:239` 锚点 —— 取舍见回执未决项 ②。

**命令 5 `check`**（**字段已定稿**，W139 于 2026-12-10；实现仍未写）

| 字段 | 类型 | 含义 |
|---|---|---|
| `as_of` | string | 校验日 |
| `rows` | int | 全池只数（`check_daily.py:398` 取 `len(universe)` = 4606） |
| `mismatch` | int | 不一致项数，判据 `= 0` |
| `gaps` | int | 当日缺口数，**不设上限**（当日事实非阈值） |
| `fail` | int | FAIL 项数，判据 `= 0` |
| `details` | array | 每项一条失败/缺口记录，元素结构见下 |

**`details` 元素结构（两个变体，靠 `kind` 区分）**：

| 字段 | 类型 | `kind="mismatch"` | `kind="gap"` |
|---|---|---|---|
| `kind` | string | `"mismatch"` | `"gap"` |
| `dataset` | string | 数据集名（同上 11 键） | 数据集名 |
| `code` | string \| null | 股票代码 | `null`（缺口是数据集级，不是个股级） |
| `field` | string \| null | 不一致的字段名 | `null` |
| `expected` | string \| null | 期望值（字符串化） | `null` |
| `actual` | string \| null | 实际值（字符串化） | `null` |
| `missing_reason` | string \| null | `null` | 三值之一，同上 |
| `message` | string | 人读一句话，含 `check_daily.py` 的规则号（如 `5.12`） | 同左 |

> **`details` 为什么不分两个数组**：`fail` 与 `gaps` 是两个独立计数（前者判据 `=0`，后者不设上限），但两者的明细都要落盘给人看。用 `kind` 单字段区分，保证 `len(details) == fail + gaps` 恒成立，可用一条断言验收。**`len(details) == fail + gaps` 是硬判据**，实现时必须断言。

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
| `monitors` | array | 条件监控（W265 契约 `daily-write-gaps-contracts.md` §2 定接口；**2026-12-31 裁定 #4 起逐线分行**：每持仓 0–4 行、固定序 止损价→颈线→吊灯→5%线，9 键 `code/name/side/line_cents/line_type/five_line_cents/qty/trigger_rule/trigger_status`；旧 8 键每持仓一行口径作废，只进 `trader --json`，不进 `wechat.py`） |

**命令 7 `screen`**（未实现）

| 字段 | 类型 | 含义 |
|---|---|---|
| `as_of` | string | 筛选日 |
| `pool` | int | 可交易池只数（实测基准 4423） |
| `main` / `east` | object | 两套口径各自 `{"A","B","C","D","sum"}`，均为 int |
| `m1_mode` | object | 2026-12-31 起 `{"full","none"}`，均为 int（`lite` 不再产生；`full + none == pool`。旧 `{"full","lite","none"}` 为 12-11 三支口径的历史记录，见 `csv-contracts.md` §3.5） |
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

**命令 9 `run`**（**已实现**，W178 交付、W184 独立验收；下表为实测字段，2026-12-12 定稿）

| 字段 | 类型 | 含义 |
|---|---|---|
| `ok` | bool | `exit_code == 0` 的机器可判形态 |
| `exit_code` | int | 透传失败阶段码 `1`/`2`/`3`，全成功 `0` |
| `as_of` | string | 跑批日 |
| `stages` | array | 每阶段 `{"name","status","elapsed_sec"[,"detail"]}`，`status` 取 `"OK"`/`"FAIL"`/`"SKIP"`（**与 `run_progress.json` 同一套枚举**，见 §9.1；`PENDING`/`RUNNING` 只出现在进度文件里，**不会**出现在 `--json` 结果里——`--json` 是跑完之后的一次性结果，未跑到的下游阶段必须在此**剔掉**而不是原样照搬） |
| `stages[].name` | string | **逐字取 §9.1 的 8 个阶段名**：`采集行情`/`派生层生产`/`派生层灌库`/`数据门禁`/`选股`/`交易员决策`/`全轮校验`/`报告`（2026-12-29 21:33 起不含`邮件`） |
| `stages[].detail` | string | 仅 `status` 为 `OK`/`FAIL` 时出现，取该阶段的 `message` 原文；`SKIP` 不带 |
| `total_elapsed_sec` | float | 总耗时，判据 `< 1500` |
| `failed_json` | string\|null | 失败时 `FAILED.json` 路径；成功为 `null` |
| `progress_json` | string | `run_progress.json` 路径（恒非 null，成功后它就在那儿） |
| `code` / `message` | string | **仅失败时出现**：`failed_code`（如 `data_missing`/`gate_failure`）与 `failed_message` |
| `error` | object | **仅失败时出现**：透传进度文件里的 `error` 对象 |

#### D.5.2a `FAILED.json` 字段表（2026-12-12 定稿，实测 8 字段）

**落点**：`data/outputs/<YYYYMMDD>/FAILED.json`。与 `run_progress.json` 同一目录、同样 `ensure_ascii=False` + `indent=2` + UTF-8 无 BOM + `\n` 结尾，**但不是原子替换**（失败是终态，没有第二个写者会覆盖它）。

| 字段 | 类型 | 含义 |
|---|---|---|
| `as_of` | string | 跑批日（`YYYY-MM-DD`） |
| `tz` | string | 恒 `"UTC"`（与进度文件同口径） |
| `stage` | string | 失败阶段名，逐字取 §9.1 的 8 个名字（2026-12-29 21:33 起不含`邮件`） |
| `code` | string | 失败码：`data_missing` / `gate_failure` / `fetch_failed` / `usage_error` |
| `message` | string | 失败原因原文 |
| `exit_code` | int | 该阶段应透传的退出码 `1`/`2`/`3` |
| `failed_at` | string | 失败时间（取进度文件 `finished_at`，UTC） |
| `stages` | array | 每项 `{"name","status","message"}` 三字段（**比进度文件少** `started_at`/`finished_at`/`elapsed_sec`——失败时那三个对下游阶段无意义） |

**为什么 `stages` 只留三字段**：`FAILED.json` 是给人看「哪一步挂了、下游为什么没跑」的，不是进度视图；进度细节已在 `run_progress.json` 里完整保留。两处冗余同一份时间戳会带来「两个文件的 `elapsed_sec` 不一致该信谁」的问题，故明确分工。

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

#### D.5.3 命令 12 `collect`（**已定稿**，后端开发工程师正按此实现）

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
| J-01 | **18** 条命令的签名块都在（2026-12-15 W242 补命令 16 `settle-buys`、17 `k1`；2026-12-24 开发经理补命令 18 `build-hub` 后实测 `grep -c "^python -m stockgroup "` = `18`） | `grep -c "^python -m stockgroup " contracts/cli-contracts.md` = `18` |
| J-02 | 每条命令都能解析 JSON | `python -m stockgroup <cmd> ... --json \| python -c "import json,sys;d=json.load(sys.stdin);assert 'ok' in d"` |
| J-03 | 失败形态字段齐 | `python -m stockgroup collect 2026-12-09 --workers 1 --json` → `ok=false`、`code="usage_error"`、`exit_code=1`，且 stdout 只有一行 |
| J-04 | 退出码与 `exit_code` 相等 | `python -m stockgroup ingest 2026-99-99 --json; echo $?`，与 JSON 的 `exit_code` 比对 |
| J-05 | 未加 `--json` 时文本输出逐字不变 | 跑命令 1~17 各自的期望输出块，逐行比对（命令 14 `switches` 已于 2026-12-15 W238 实现，命令 15 `settle-orders` 已于 2026-12-15 W239 实现，命令 16 `settle-buys` 与命令 17 `k1` 已于 2026-12-15 W242 补专章与验收，分别按 §14.7 / §15.7 / §16.6 / §17.5 处理） |
| J-06 | 金额字段无浮点 | 逐字段核对 `_cents` 结尾者类型为 `int` |

**这六条的实测结果（2026-12-10，技术架构师 W108）：只有 J-01 与 J-03 当前通过，J-02 / J-04 / J-05 / J-06 因命令未实现而无法整体通过。** 逐条：

| 编号 | 实测 | 结论 |
|---|---|---|
| J-01 | `grep -c "^python -m stockgroup "` = **18**（2026-12-24 开发经理补命令 18 `build-hub` 后重测；2026-12-15 W242 补命令 16 `settle-buys`、17 `k1` 后为 17；此前 12-15 W237 为 15、12-14 W232 为 14、12-11 为 13） | **PASS** |
| J-02 | `init`（50 B）/`account init`（86 B）/`ingest`（110 B）三命令 `--json` 输出均为纯文本、`json.loads` 全失败；`collect`（538 B 一行、22 键）与 `trader`（356 B 一行）可解析 | **部分通过（2/5 已实现命令）**；三条空壳未实现 |
| J-03 | `collect 2026-12-09 --workers 1 --json` → `exit=1`、stdout **109 B 一行** `{"ok": false, "code": "usage_error", "message": "collect 的 --workers 只能是 2~32，收到 1", "exit_code": 1}`、stderr 0 B | **PASS** |
| J-04 | `ingest 2026-99-99 --json` → `exit=1`、stdout **0 B**（无 JSON 可比 `exit_code`） | **FAIL**：J-04 的前提是「有 JSON」，`ingest` 尚无 JSON，`--json` 预扫亦未实现（见 D.3 末注与 §D.7.3 第 2 项）。**该判据在 `--json` 落地前无法执行，不算实现方违规** |
| J-05 | 17 条里多条为 `NotImplementedError` 或未注册（`ui`、`switches`、`settle-orders`；原文写于命令 14/15 实现前），无「期望输出块」可比 | **无法执行**（依赖未实现命令先落地；2026-12-15 W242 重测：命令 14/15/16/17 已补专章，该行结论为 12-10 历史实测，条数已由 15 改 17） |
| J-06 | 已实现命令中 `_cents` 字段（`trader` 的 7 个、`collect` 无金额字段）实测类型均为 `int`；`collect` 的 `db_size_mb` 是 float 且 8 位小数（不属 `_cents`，属 D.5.3 的 `db_size_mb` 项） | **已实现部分 PASS**；`db_size_mb` 另计（见 §D.7.3 第 5 项） |

> **J-02 的判据 `grep ... = 12` 是 2026-12-10 时点的数字**（当时本节命令数即 12）；2026-12-15 W237 实测签名块已 **15** 条（12-14 W232 为 14、12-11 为 13），该判据数字不再是本文命令数，**以 J-01 行的 15 为准**。

> **J-01 的 `14` 是判据型数字**：它数的是本文里真实存在的命令签名块。`grep` 数出来是几就写几，**不是**先定数字再让 grep 去凑。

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

---

### D.8 现状差异登记与返工项（**2026-12-15 开发经理裁定 W245**）

> 本节登记「附录 D 目标契约」与「当前实现」的已知差异；**D.2/D.3 的契约口径不改**，差异按裁定逐条列处理方式。

| # | 差异 | 目标契约（不改） | 实测现状（2026-12-15 W242） | 裁定与处理 |
|:-:|---|---|---|---|
| 1 | `--json` 成功形态缺 `ok` 键 | D.2「成功（退出码 0）必有 `"ok": true`」 | `trader right 2026-12-04 --json` 顶层 **18 键无 `ok`**（键集：`as_of candidate_count candidates cash_cents holdings market_value_cents orders principal_cents profit_cum_cents profit_cum_pct profit_day_cents profit_day_pct realized_cents total_asset_cents trader trader_id trades unrealized_cents`）；`settle-buys --json` 顶层 **19 键无 `ok`**（同 18 键 + `committed`）；`report 2026-12-04 --json` 实测**有** `ok: true`（含 `exit_code: 0`） | **W245 裁定**：D.2 保留为**目标契约**，不许改成「契约要求无 ok」；现状差异在本节登记即可；**修实现补 `ok` 属后续统一改造，不在本轮**；§16.4 已验证的 19 键清单不改。返工建议：由后端开发工程师在统一 `--json` 出口时补 `ok: true`（本轮不改代码） |
| 2 | handler 内异常带 `--json` 不出失败 JSON | D.3「只要带了 `--json`，任何退出路径都要输出失败形态 JSON」 | `UsageError`/`GateFailure`/`DataMissingError` 在 handler 内抛出时 `cli/__init__.py` 只打 stderr、stdout 0 字节（带 `--json` 亦然）；仅 argparse 阶段出四字段 JSON（如 `trader --db 不存在 --json` 实测 stdout 0 B） | **判为真实现偏差 → 返工项 R-1**：影响**所有子命令**，不限于命令 16/17；**本轮不进、不改代码**，由后端开发工程师另单做。<br>**实现已交付（W247），待独立验证**（`stockgroup/cli/__init__.py:117-154` 新增 `_report_known_failure`，`:298-336` 六类异常改走它；`tests/unit/test_cli_json_failure.py` 8 条；W247 自报全量 786 passed / 0 failed，见 `docs/开发/回执_20261215_W247.md`；本架构师未复跑 pytest，D.8 条目保留、未写成已验收）<br>**独立验收通过（W250，2026-12-16）**：J-1~J-7 全满足——六类异常 `--json` 均出单行四字段失败 JSON（键序 `ok/code/message/exit_code`、stderr 0 字节、`exit_code` 与进程码及文本模式一致）、文本模式零回归、反证 A 6/6 转红+反证 B 转红、基线 786 passed / 0 failed，见 `docs/测试/回执_20261216_W250.md` |
| 3 | 预览时 `committed[].action` 为 `insert` 而非 `pending` | —（契约无 pending 要求） | 预览 `action` 沿用 `insert`；写入与否由 `line` 末尾「拟写入（未加 --commit）」体现 | **W245 裁定：不改契约、不改代码**。`action` 按落库真实性定义（`insert`/`update`/`skip`），**不新增 `pending`，属既定口径**（见 §16.4 与 §16.7 第 3 条） |
| 4 | `k1` 的 `checks[].detail` 键结构未定义 | —（D.2 只要求 `details` 元素内部结构待该命令定稿） | 自由字典，逐条判据结构不同 | **W245 裁定：不定稿，保持自由字典**；下游只按 `label`/`state`/`message` 做机器判据，`detail` 仅供人读、**不作机器判据**；未来要机器判据再单独立项定义键（见 §17.6） |

**与 `ledger-write-contracts.md` 的同步（W245）**：该文件 `:74` 的「顶层 16 键 + `"committed"` 数组」已订正为「顶层 18 个视图键 + `"committed"` 数组 = 19 键（W242 实测）」。
