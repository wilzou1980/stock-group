# CLI 契约（可执行验收）

**命令入口**：`python -m stockgroup <子命令> [参数]`
**所有命令**：默认从 `data/stockgroup.db` 读写，`--db <path>` 可覆盖；`--json` 输出机器可读。

**章程约定**：
- 命令章节统一 `## 命令 <序号>. <命令名>`，序号 **1~11 连续、不跳号**。
- 非命令章节集中在文末，统一 `## 附录 A/B/C`。
- 各命令末尾的「**退出码**」一行只列该命令可能返回的码；码的含义与触发条件见 **附录 B**。
- 日期一律按**位置参数**传，两种书写格式的归一化规则见 **附录 A**。

**命令清单（11 条）**：`init`（命令 1）、`account init`（命令 2）、`ingest`（命令 3）、`ingest-hub`（命令 4）、`check`（命令 5）、`trader`（命令 6）、`screen`（命令 7）、`report`（命令 8）、`run`（命令 9）、`caliber-diff`（命令 10）、`bench`（命令 11）。

---

## 命令 1. `init` — 建库建表（新库第一步）

```
python -m stockgroup init [--db PATH]
```

| 参数 | 必填 | 含义 |
|---|---|---|
| `--db PATH` | 否 | 目标库路径，缺省 `data/stockgroup.db`；父目录不存在时创建 |

**行为**：按序执行 `stockgroup/data/migrations/001_建行情表.sql` ~ `004_建口径表.sql`（序号连续、不跳号，规范 3.1-5），建 7 张业务表（`bar` / `account` / `trade` / `ratchet` / `stopcount` / `holding` / `caliber`）加 `schema_version` 1 张，**合计 8 张用户表**；写入 `schema_version` 当前版本号。

**期望输出（首次建库，2026-12-05 规格）**：
```
init db=data\stockgroup.db schema_version=4 tables=8
```

**期望输出（重复执行，幂等）**：
```
init db=data\stockgroup.db schema_version=4 (existing, verified)
```

> `schema_version=4` 的取值依据：`schema_version` 是**迁移登记表**（`data-model.md:345`：`version INTEGER PRIMARY KEY`、`file_name`、`applied_at`），`init` 按序跑完 001~004 四份迁移后 `max(version)` 必然 = 4；输出取 `SELECT coalesce(max(version),0)`（`stockgroup/cli.py:286`），不写字面量，加迁移会自动跟上。旧稿写 1 是错的，已由开发经理 2026-12-05 裁定「契约文本错、代码对」。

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

> **为什么补这两条**：`quickstart.md:30-51` 一直在用 `init` 与 `account init`，但本文此前只定义了 9 条命令（ingest / ingest-hub / check / trader / screen / report / run / caliber-diff / bench），这两条属**契约空白**（开发经理 2026-12-05 复核确认，`grep -n "init" cli-contracts.md` 零命中）。本条规格以 `quickstart.md:30-51` 的期望输出为准，未另定格式。补入后本文共 **11 条命令**（`init` 与 `account init` 作为命令 1、2 置前，其余原命令依次顺延为 3~11）。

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

**期望输出**（最终版实测基准，2026-12-05 复测）：
```
[ingest] full rebuild from 4617 files (daily 4606 / etf 5 / index 6)
[ingest] rows=2906532 inserted, elapsed=82.67s, db=409.2MB
```
**验收**：
- `SELECT COUNT(*) FROM bar` = `2906532`；`WHERE kind='daily'` = `2899492`
- `SELECT MIN(trade_date), MAX(trade_date) FROM bar` = **`2023-11-28`** / `2026-12-04`（MIN 来自 002731 停牌股前移窗口，**不是 2024-04-17**）
- **有效截面起点**：`SELECT MIN(trade_date) FROM (SELECT trade_date, COUNT(*) n FROM bar WHERE kind='daily' GROUP BY trade_date HAVING n>=4400)` = `2024-04-17`；`SELECT COUNT(DISTINCT trade_date) FROM bar WHERE kind='daily'` = `732`（含 92 天稀疏尾巴）
- `SELECT COUNT(DISTINCT code) FROM bar WHERE kind='daily'` = `4606`
- 同码不覆盖：`kind='index' AND code='000001' AND trade_date='2024-04-17'` 的 `close_cents` = `307138`（上证指数 3071.38），同码同日 `kind='daily'` = `845`（平安银行 8.45）
- 耗时 `< 180` 秒（实测 82.67 s，留 2.2 倍余量：合规版 64.67 s → 加 `kind` 后 82.67 s，体积 372.2 → 409.2 MB，用户 2026-12-05 已接受翻倍）
- 库体积 `< 500 MB`（实测 409.2 MB）
- `bad` 必须为 `0`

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

**验收（黄金值，2026-12-04 真实）**：

| trader_id | total_asset | cash | profit_cum |
|---|---:|---:|---:|
| `rightlong` | **205173.27** | 9265.27 | 5173.27 |
| `leftlong` | **179620.75** | 811.75 | −20379.25 |
| `right` | **200000.00** | 200000.00 | 0.00 |

> 左长 `profit_cum = −20379.25` 由「已实现 −24257.79 + 浮盈 +3878.54」构成，两个分项都要能单独输出。

**二期验收（2026-12-03 选股）**：`rightlong` 候选 **8** 只、`leftlong` **233** 只、`right` 形态池 **1,141**（A0/B13/C889/D239）。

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

---

## 命令 9. `run` — 跑完一整天

```
python -m stockgroup run <YYYY-MM-DD> [--send-mail] [--force]
```

**阶段编排**：
```
lock → check → ingest → builder校验 → screen ┐
                                    → trader(rightlong) ┐
                                    → trader(leftlong)  ├→ gates → report → mail → skip flag
                                    → trader(right)     ┘
```

**行为要点**：
- **先取 `data/outputs/<d>/.lock`**（`O_CREAT|O_EXCL`），已存在则拒绝并报持锁 PID/时间。
- 任一阶段 `GateFailure` → 立即停，写 `FAILED.json`，**下游一个都不跑**。
- `--force` 只跳过 `skip_daily_<d>.flag` 检查，**不跳过任何门禁**。
- 全部完成且邮件实发（若 `--send-mail`）才写 `tmp/skip_daily_<d>.flag`。

**期望输出**：
```
[run] 2026-12-04 lock acquired pid=12345
[run] check    OK  mismatch=0 FAIL=0
[run] ingest   OK  rows=4606 new
[run] screen   OK  A=8 B=39 C=40 D=4336
[run] traders  OK  rightlong leftlong right
[run] gates     OK  4 equations balanced, funnel closed
[run] report   OK  4 files
[run] mail      OK  logged
[run] skip flag written
[run] total elapsed 412s
```
**验收**：退出码 `0`，`total elapsed < 1500s`（25 分钟，需求 §5.2 窗口）。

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

**验收**（最终版实测基准，2026-12-05；用户 2026-12-05 已接受体积与耗时翻倍）：

```
[bench] ingest 4617 files (daily 4606 / etf 5 / index 6) 2906532 rows 82.67s db=409.2MB -> PASS (< 180s, < 500MB)
[bench] date_range MIN=2023-11-28 MAX=2026-12-04 effective_section_start=2024-04-17 daily_codes=4606 -> PASS
[bench] sparse_tail days=92 rows=4349 max_codes_per_day=726 full_section days=640 min_codes_per_day=4425 -> PASS
[bench] same_code_check kind=index code=000001 close=307138 | kind=daily close=845 -> PASS (未覆盖)
[bench] last_day_close rows=4602 -> PASS
[bench] query bar(kind,code) 250 rows 0.0004s -> PASS
[bench] query cross-section latest 0.0244s -> PASS (< 2s)
[bench] valuation_percentile distinct_as_of=8 -> PASS (20261123..20261204)
```

任一项超线或边界不符 → 退出码 `2`。

**为什么 `bench` 要连迁移边界一起验**：全量迁移后的边界值（`MIN`=2023-11-28 但只有 1 只、**有效截面起点 2024-04-17**、daily 码数 4606、最新日 4602 行、分位 8 天）是**历史回放的所有日期计算的前提**。只测性能不测边界，就会出现「跑得很快但回放区间是错的」——那比跑得慢危险得多。`same_code_check` 是为了证明 `kind` 列真的生效、指数没被个股覆盖；`sparse_tail` 那一行是为了证明早期 92 天没被当成全池截面。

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

---

## 附录 C 待确认

> 全局总表见 `../README.md` §3（含「卡住哪个模块 / 是否阻塞开工 / 归属谁定」）。

- `trader` 默认不写库（只读复盘），是否可接受？还是要求复盘即入库？（Q-14）
- `run` 的 25 分钟上限是否需要更严（现 collector 实测 514s 已占 8.6 分钟）？（Q-15）
- ~~`ingest` 需要 `--all` 全量历史灌入与 `ingest-hub` 子命令吗？~~ → **已定**：用户 2026-12-05 拍板「历史数据全量迁移」，两个入口均采纳，见命令 3 与命令 4。
- **`ingest-hub` 与 `ingest` 是否该合并成一个 `ingest --layer bar|hub|all`**：现方案分成两条命令（命令 3、命令 4），理由是两层数据结构与门禁不同（行情 vs 10 类数据集），合并会重演 12-03 两层混写。该决策作出时尚只有 9 条命令，加上后来补入的 `init` 与 `account init` 后**当前契约共 11 条命令**（见文首命令清单）。（Q-26）
