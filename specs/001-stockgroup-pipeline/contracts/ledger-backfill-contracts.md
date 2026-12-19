# 真库账本回填契约（已有数据 → 代码生成入库）

**依据**：用户 2026-12-16 拍板「真库账本用已有数据由代码生成入库，不手工造数、不直接拷别区文件」（`docs/决策/拍板记录_20261216_序6口径与真库账本.md` 第 4 条）；`docs/运维/替换顺序表_20261208.md:58` 序 7 行。
**创建时间**：2026-12-17（W260，技术架构师新建；本文件是本人新建文件，C-01 下只能由本人改）。
**身份**：本文件是「把 `data/stockgroup.db` 的 `trade`/`holding`/`ratchet`/`stopcount` 四表与 `account.cash_cents` 从空账本回填到 2026-12-11 状态」的唯一实现契约。写入口径仍归 `ledger-write-contracts.md`（四表列语义、七元组判重、事务），本文件**不重复定义**写口径，只定义回填**用什么命令、吃什么输入、写成什么状态、怎么判过**。
**边界**：本文件不改 `cli-contracts.md`、`ledger-write-contracts.md`、`trader-contracts.md`、`tests/fixtures/seed_20261204.sql`（均为开发经理创建的文件）。需要这些文件配合改动的，列在 §七，由开发经理决定。

---

## 一、命令与入口（推荐：一次性脚本，不新增子命令）

**推荐**：新增一次性脚本 `tools/backfill_ledger.py`，不注册为 `stockgroup` 子命令。

```
D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe -X utf8 \
  tools/backfill_ledger.py [--db PATH] [--json]
```

| 项 | 结论 |
|---|---|
| 为何不做子命令 | 实测 `python -m stockgroup -h | grep -c "^    [a-z]"` = **17**，`cli-contracts.md:13-14` 写死「章节序号 = 已注册子命令数 17」。加子命令要同时改 `cli-contracts.md`（开发经理文件）并新增命令 18 章；且回填是**一次性**动作，不进每日流水线（`parser.py` 里 17 个 handler 均属每日/运维入口），没有子命令必要的 `--trader-id` 等面。 |
| 被否的另一方案 | `ledger-backfill` 子命令。理由：只增加 CLI 表面积和契约同步成本，运行次数为 1，收益为零；`settle-buys`/`settle-orders` 已覆盖日常增量落库。 |
| 脚本参数 | `--db PATH` 缺省 `config.DB_PATH`（`data/stockgroup.db`）；`--json` 输出机器可读结果。**不接受** `--force`/`--from`/`--to`/`--seed` 之类开关（硬编码输入源，见 §二）。 |
| 退出码 | **0** 回填完成或已是目标状态（两者都 0，只回执不同）；**2** 前置校验失败/输入哈希不符/目标表状态冲突（fail-closed，四表与现金零写入）。无退出码 1、3。 |
| 测试落点 | `tests/unit/test_backfill_ledger.py`（用 `tmp_path` 建库，不碰真库、不碰 `data/outputs`、`data/collect`）。 |
| 生产代码归属 | `tools/backfill_ledger.py` 新建由后端开发工程师实现；只调用 `stockgroup.data.db`、`stockgroup.account.settle`、`stockgroup.cli.trader_run`、`stockgroup.traders`，**不改** `settle.py`/`settle_buys.py`（`ledger-write-contracts.md:453` 一行不改）。 |

**运行环境**：工作目录 `D:\AI文档\软件开发`；解释器 `D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe`（3.12.14）。

---

## 二、输入源与取值范围（硬编码、按哈希锁定）

脚本只准读下面两个文件（加只读的 `bar` 表），**不许读 BOT md 抓数字、不许新增第三个文件、不许把数字写进脚本字面量**。

| 编号 | 输入 | 用途 | 锁定值（2026-12-17 实测 sha256） | 可追溯性 |
|---|---|---|---|---|
| S-1 | `tests/fixtures/seed_20261204.sql` | 12-04 三账户账本基线：`INSERT INTO trade` 24 条、`INSERT INTO holding` 6 条、`INSERT INTO ratchet` 6 条、`INSERT INTO stopcount` 18 条、`UPDATE account` 3 条，共 **57** 条语句 | `e06eee9e14c192c4896e5ce1d14bd07ba22b0d1a693aeee4ebf906cfeb24f2f5` | 每条 INSERT 上方带 BOT 复盘文件:行号注释（`seed_20261204.sql:3,18,45,...`）；本身由 W163 构造，判据是该日重放 == `tests/golden/golden_20261204.json` |
| S-2 | `tests/golden/golden_week_20261207_11.json` | 12-07~12-11 五交易日；只取 `new_trades_after_1204`（实测长度 **1**，元素 13 键：`id/account_id/code/name/side/qty/price_raw_cents/cost_total_cents/net_proceeds_cents/fee_cents/tax_cents/trade_date/op_type/reason`）中 `side=='卖出'` 的那 1 笔：`rightlong 600036 卖出 1500 @4224 2026-12-07 止损 net 6330931 fee 1901 tax 3168` | `9a0b87dc915fde2cfd2e57fc44d1b5e17327869a0eb163f32497b9f96746f4f0` | `source_lines` 字段给出 BOT 出处（右长 20261207:25,:27），`id=200` 即 W241 验收用的同一笔 |
| S-3 | `data/stockgroup.db` 的 `bar` 表 | **只读**：`trader_run.load_holdings` 与 `settle_sells` 用它算市值与判成交日（`trade_date='2026-12-07'` 当日 bar 存在） | 真库 `a09e4bf754bbb3adc33076df4e0985e54c40b16428704c88e93d1d2eb2f5e743`（430,493,696 B；`bar` 2,916,227 行，max `trade_date`=2026-12-11，12-11 当日 4,611 行；`schema_version` 14；`trade/holding/ratchet/stopcount` 均 0 行） | `bar` 来自 `ingest-hub` 派生层灌库，非手工 |

**不吃的输入**：
- **BOT 三交易员复盘 md**：只读、只作出处核对，脚本**不解析**。理由：账本数字已在 S-1/S-2 里录过并带出处行号，再从 md 解析等于造第二条真相源，两源冲突时无裁决者。
- **`data/outputs/20261211/trader_*.json`**：实测是早年旧产物（mtime 12-12 13:02），`orders` 全 0、`legacy_artifact` 无标记但已不反映 12-11 决策，不得当输入。
- **12-14 右交 600930 买入（BOT 右交 20261214 md:32，15,600 股 @4.2500）**：真库 `bar` max 为 **12-11**，无 12-14 行情；且该买入是 BOT 人工口径（上限 4.2450 触发降股为 15,600），程序无对应产出。**不入库**，回填截止日固定 2026-12-11。

**seed 必须按表过滤（实测，不是偏好）**：对真库副本整份 `executescript(seed_20261204.sql)` 报
`IntegrityError: UNIQUE constraint failed: bar.kind, bar.code, bar.trade_date`（seed 里 7 条 `INSERT INTO bar` 与真库 2,916,227 行重复）；脚本取语句时**只保留**表名属于 `trade/holding/ratchet/stopcount` 的 INSERT 与 `account` 的 UPDATE，并断言条数 == 57。

**fail-closed 规则（违一即退 2，零写入）**：
1. S-1、S-2 的 sha256 与锁定值不等；
2. S-2 的 `new_trades_after_1204` 长度 ≠ 1 或该笔 `side != '卖出'`；
3. 执行前 `trade/holding/ratchet/stopcount` **全部为空**才走阶段 1（seed）；非全空时不重放 seed，改为校验已存在的 `trade` 七元组里包含 seed 的 24 条（`len >= 24` 且七元组集合相等），不等即退 2；
4. 阶段 2 落库后 `trade` 中 `rightlong 600036 2026-12-07 卖出 1500 4224 止损` 七元组必须恰有 **1** 行，且其 `qty/price_raw_cents/net_proceeds_cents/fee_cents/tax_cents/op_type` 与 S-2 逐项相等，否则整体回滚退 2；
5. 现金：seed 之后（阶段 1）三账户须为 `rightlong 926527 / leftlong 81175 / right 20000000`；阶段 2 之后须为 `rightlong 7257458 / leftlong 81175 / right 20000000`。不等即退 2。
6. 不允许 `skip` 静默吞：阶段 2 若 `settle_sells` 回 `skip`（七元组已存在）按「已是目标状态」处理、退 **0** 并打印 `skip` 行；若阶段 2 之前该笔已存在但其余三表不满足 §三.2 的最终行数，退 2。**无「记账式跳过」**：任何不符都是退 2，不存在「记一条日志继续」。

---

## 三、写入流程、幂等、事务与单位

### 3.1 两阶段，都是「调已有实现」而不是重写

**阶段 1（基线）**：空账本时，在一个 `with db.transaction(conn)`（`stockgroup/data/db.py:108`，即 `BEGIN IMMEDIATE`）里逐条执行 S-1 的 57 条语句。现金由 S-1 的 3 条 `UPDATE account` 写入；**实测另一种等价路径**也可行，本契约不要它：删掉 3 条 UPDATE、把账户 `cash_cents` 置 0 后调 `settle._sync_cash(conn, acct, '2026-12-11', now_utc_text())`，得到的三行现金与 seed 三行全等（`leftlong 81175 / right 20000000 / rightlong 926527`），说明 seed 现金列与流水重放一致。**选 seed 的 UPDATE**，少一次重放。

**阶段 2（12-07 卖出）**：把 S-2 那 1 笔交给既有 `settle_sells`（`stockgroup/account/settle.py:78`），不在脚本里拼 SQL：

```
tid   = new_trade["account_id"]            # rightlong
trader = get_trader_class(tid)(); trader.conn = conn
order = {"code": "600036", "side": "卖出", "price_cents": 4224,
         "op_type": "止损", "reason": <S-2 reason>, "qty": 1500,
         "deferred": False, "close_reason": None}
holdings = trader_run.load_holdings(conn, tid, "2026-12-07")
account  = trader_run.load_account(conn, tid)
settle_sells(conn, account, holdings, [order], trader,
             date(2026,12,7), "2026-12-07", "2026-12-07 12:00:00")
```

要点：
- `order` 必须已定价（`is_settleable(order)`：`price_cents is not None and deferred is False`，`settle.py:55`）；价格取 S-2 的 `price_raw_cents`，**不取** 12-07 bar 的开盘价去凑（真库 600036 12-07 开盘 = 4224，两者数值相同只是印证）。
- `now_utc` 传**确定性常量** `'2026-12-07 12:00:00'`，**不传** `now_utc_text()`。理由：重复执行必须写出同一份行，时间戳若取当前钟每次重跑都变，`trade` 无唯一约束时无法用行内容比对幂等。固定值同时与 W241 `w241_fixed.db` 的该行 `created_at/updated_at` 逐字相同。
- `settle_sells` 内部：逐笔七元组判重（`settle.py:311`）、`_insert_trade`（`:346`，`close_reason=None`）、`_shrink_holding` 清仓 → 删 `holding` 行、`_drop_line` 删 `ratchet`/`stopcount` 行（`:510`）、`_sync_cash`（`:545`）按 `trade` 重放写三账户现金。**事务在 `settle_sells` 内部**（一个 `BEGIN IMMEDIATE`），脚本不得再套一层事务（会双重 BEGIN）。
- `close_reason` 固定传 `None`（`ledger-write-contracts.md:125` 规则：卖出侧取 ExitDecision，此笔 12-07 原决策为甲类止损，来源 W241 口径 `close_reason=None`，实测 W241 行也是 NULL）。

### 3.2 目标状态（回填完成 = 下列全等，2026-12-11 收盘态）

| 表 | 行数 | 构成 |
|---|---:|---|
| `trade` | **25** | seed 24（右长 8：5 买 + 3 卖，其中 id 1,2,6,7 为作废对；左长 17：10 买 + 7 卖）+ 12-07 卖出 1（右长 600036，id 由 SQLite `MAX(id)+1` 分配，实测为 **117**，**不可**假定为 200） |
| `holding` | **5** | rightlong：600941×600、601398×7700；leftlong：002155×3500、600362×2100、603659×3300 |
| `ratchet` | **5** | 同上 5 只 |
| `stopcount` | **15** | 同上 5 只 × 三行（`止损价`/`颈线`/`吊灯`），`below_days=0`、`last_date='2026-12-04'`（先 seed 再删招行 3 行） |
| `account.cash_cents` | — | `rightlong 7257458`、`leftlong 81175`、`right 20000000`（分） |
| `account` 其余列 | — | 三账户 `principal_cents=20000000`，不写 |

### 3.3 幂等（重复执行结果不变）

- 第 1 次：阶段 1 写 57 条；阶段 2 `settle_sells` 回 `insert` 一行；终态行数 25/5/5/15、现金 `7257458/81175/20000000`。
- 第 2 次：阶段 1 跳过（账本非空，走 §二.3 前置校验，seed 24 条七元组全在）；阶段 2 `settle_sells` 回 `skip`（`skipped  trade  rightlong 600036 2026-12-07 卖出 1500 股 @4224 已存在，未重复写入`）；行数与现金**逐项不变**；退 0。
- `trade` 表**无唯一约束**（实测 `sqlite_master` 只有 `idx_trade_account_id_trade_date`、`idx_trade_code_trade_date` 两个普通索引），所以七元组判重是唯一防线，幂等靠它；不允许脚本自行 INSERT trade（绕过 `_trade_exists` 会造重复行）。
- 种子重跑不能直接复放：实测把 57 条原样再执行一次，49 条报 `UNIQUE constraint failed: trade.id`（`id` 主键、`holding`/`ratchet`/`stopcount` 唯一索引），行数不变但现金把 `rightlong` 从 7257458 回写成 926527 —— **所以非空状态下必须跳过阶段 1，不许执行 seed 语句**（这会破坏终态）。这条是 fail-closed 规则 §二.3 的来源。

### 3.4 单位与时点

- 金额一律**整数分**，四表与手算数均为分（如 `7257458` = 72,574.58 元）。脚本里无浮点、无 Decimal 截断；不新增列、不改列类型、不改 schema。
- 时点：回填截止 `as_of = 2026-12-11`（真库 bar max）；12-07 是那周首个交易日（12-05/06 周末，与 BOT「12-04 收盘确认 → 12-07 开盘执行」一致）。
- `bar` 只读；脚本不写 `bar`，不写任何其它表。
- **冻结的 `ratchet`/`stopcount` 值不等于 12-11 复盘的当前值**：seed ratchet 是 12-04 收盘值（右长 600941 峰值 10968 吊灯 10220、601398 940/877；左长 600362 3038/2655、002155 1800/1549、603659 1827/1594）。12-11 复盘左长吊灯已是 002155 **16.0151**（12-08 峰值 18.61）、600362 26.5489、603659 15.9359，即 002155 在 12-08 有棘轮上移、程序**无实现路径**：全仓 `RATCHET_UPDATE_SQL`（`stockgroup/account/ratchet.py:30`）只有定义与测试引用，无业务调用；`settle_buys.py:452 _insert_ratchet` 只在首次买入写一行。**结论**：回填的 `ratchet`/`stopcount` 只是「已记录历史状态」快照，**不得**拿 `bar`+ATR14 按程序重算来「修正」（重算 002155@12-08 吊灯 1603 ≠ seed 1549、600362 2654 ≠ 2655、600941 10221 ≠ 10220、603659 1593 ≠ 1594，差 1 分~54 分，四处不同的取整口径）。棘轮刷新缺口登记为独立后续任务（§五.3）。

---

## 四、验收判据（可命令复现；本文件编号 A-* 为回填，B-* 为对账）

**约定**：副本库用 `sqlite3.Connection.backup()` 从真库拷（真库有 `-wal`/`-shm`，不能仅 `cp` 单个文件）；真库本身有 WAL，真库回填后须 `wal_checkpoint(TRUNCATE)` 再核行数。所有命令工作目录 `D:\AI文档\软件开发`，`PY` = `D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe`。`交易员` 验收命令只用 `trader <id> <日期> --json --db <库>`——实测它不写 `data/outputs`（12-11 三个输出文件 mtime 全程 12-12 13:02 未变）。

### 4.1 回填动作判据（A）

| 编号 | 判据 | 命令 / 期望 |
|---|---|---|
| A-1 | 输入源锁定：seed 与 golden 的 sha256 等于 §二 表值 | `sha256sum tests/fixtures/seed_20261204.sql tests/golden/golden_week_20261207_11.json`（或 PowerShell `Get-FileHash -Algorithm SHA256`）→ 两值分别为 `e06eee9e14c192c4896e5ce1d14bd07ba22b0d1a693aeee4ebf906cfeb24f2f5` / `9a0b87dc915fde2cfd2e57fc44d1b5e17327869a0eb163f32497b9f96746f4f0` |
| A-2 | 空账本上首跑退出码 0，打印阶段 1 57 条、阶段 2 `insert` 一行 | `$PY -X utf8 tmp/w260/backfill_proto.py <副本.db>`（W260 参考原型，交付实现前作为行为样张）；期望输出含 `phase1 seed applied: {'trade': 24, 'holding': 6, 'ratchet': 6, 'stopcount': 18}`、`phase2 trade receipts: ['insert']`、`after: {'trade': 25, 'holding': 5, 'ratchet': 5, 'stopcount': 15}` |
| A-3 | 重复执行幂等：第二跑退 0、回 `skip`、行数与现金逐项不变 | 同命令再跑；期望 `phase1 skipped (ledger already populated): {'trade': 25, 'holding': 5, 'ratchet': 5, 'stopcount': 15}`、`phase2 trade receipts: ['skip']`、`after:` 行数同上；`select count(*) from trade where trade_date='2026-12-07'` = 1（实测） |
| A-4 | 终态四表行数 = 25 / 5 / 5 / 15；现金 = 7257458 / 81175 / 20000000 | `$PY -X utf8 -c "..."` 查询（或 `sqlite3 data/stockgroup.db "select ..."`）：`trade|holding|ratchet|stopcount` 行数；`select id,cash_cents from account order by id` |
| A-5 | 无重复成交：`trade` 中七元组 `(account_id,code,trade_date,side,qty,price_raw_cents,op_type)` 无一对重复 | `select account_id,code,trade_date,side,qty,price_raw_cents,op_type,count(*) c from trade group by 1,2,3,4,5,6,7 having c>1` → **0 行**（seed 24 本身无重复，实测 `dup seven-tuple in seed: []`） |
| A-6 | 12-07 那笔的六个业务列与 golden 逐项相等：`qty=1500 price_raw_cents=4224 net_proceeds_cents=6330931 fee_cents=1901 tax_cents=3168 op_type='止损'`；`side='卖出'`、`account_id='rightlong'`、`code='600036'`、`close_reason IS NULL` | `select qty,price_raw_cents,net_proceeds_cents,fee_cents,tax_cents,op_type,side,close_reason from trade where trade_date='2026-12-07'` → `1500|4224|6330931|1901|3168|止损|卖出|`（末列空即 NULL） |
| A-7 | 前置校验 fail-closed：篡改 seed/golden 哈希后运行退 2 且四表零写入 | 在副本目录放改名后的 seed 或用临时改动 golden 副本（测试用 `tmp_path`）→ 退出码 2，行数与运行前相同 |
| A-8 | 真库本身可回填（用户已同意）：先备份真库，再对 `data/stockgroup.db` 跑一次，结果同 A-4；不写 `data/outputs`、`data/collect`、`D:\AI文档\BOT` | 跑前后 `Get-FileHash` BOT 目录关键文件 + `data/outputs` mtime 对比；真库 `PRAGMA wal_checkpoint(TRUNCATE)` 后查行数（本次**不执行**，留给后端实现后由验收执行） |

### 4.2 对账判据（B）

| 编号 | 判据 | 命令 / 期望（实测值） |
|---|---|---|
| B-1 | 三账户 8 字段 + 持仓明细，跑 2026-12-11 与 12-11 复盘逐字段一致 | `$PY -X utf8 -m stockgroup trader rightlong 2026-12-11 --json --db <回填副本.db>`（leftlong / right 同）。实测 top-level：rightlong `total 20454558 cash 7257458 mv 13197100 realized -128506 unrealized 583064 profit_cum 454558 pct 2.2728 profit_day 46100 pct 0.2259`，持仓 `600941×600,601398×7700`；leftlong `total 18226875 cash 81175 mv 18145700 realized -2425779 unrealized 652654 profit_cum -1773125 pct -8.8656 profit_day -330800 pct -1.7826`，持仓 `002155×3500,600362×2100,603659×3300`；right 全 0、`total 20000000`、空仓。退 0、stderr 空。此 24 项即 W241 `回执_20261215_W241.md:17-39` 24 项，逐项 PASS |
| B-2 | 与 W241 副本库 `w241_fixed.db` 逐表比对：`holding`/`ratchet`/`stopcount`/`trade` 内容全等（去 `id` 列） | `$PY -X utf8 tmp/w260/diff_state.py "sessions/2026-12-15-2140-W241序7账本层验收/tmp/w241_fixed.db" <回填副本.db>` → `== holding n_a=5 n_b=5 equal=True`、`ratchet 5/5 True`、`stopcount 15/15 True`、`trade 25/25 True` |
| B-3 | 现金差异的已知解释被写死：与 `w241_fixed.db` 唯一差异是 `rightlong.cash_cents`（W241 为 926527，回填为 7257458） | 上面 diff 的 `== cash` 段 only_a `[('rightlong', 926527)]` only_b `[('rightlong', 7257458)]`。原因：W241 是「手删 holding 行模拟清仓、未跑 settle_sells、现金未重放」；回填走 `settle_sells` → `_sync_cash`，结果 72574.58 与 12-11 复盘 `右侧长期持有_复盘与挂单_20261211.md:16` 一致。**判据取回填值 7257458，不取 W241 值 926527**；不因此改 `w241_fixed.db` 或重做 W241 结论（其 24 项判据不受影响） |
| B-4 | 现金守恒（分）：`cash = 20000000 − Σcost_total_cents(买, 非NULL) + Σnet_proceeds_cents(卖, 非NULL)` | 实测回填副本：rightlong 买 19073473、卖 6330931 → `20000000−19073473+6330931 = 7257458`；leftlong 买 61316089、卖 41397264 → `81175`；right 0/0 → `20000000`。三式全成立 |
| B-5 | 现金重放等价（独立性）：seed 三行现金 == 由流水重放算出的现金 | 实测：空账本只跑阶段 1（不跑 12-07）→ `926527/81175/20000000`；另一路径把 `cash_cents` 置 0 后调 `settle._sync_cash(conn, acct, '2026-12-11', now)` 得 `926527/81175/20000000`，逐项相等 |
| B-6 | `trade` 主键分配已知：12-07 新行 `id=117`（seed max 116 → +1），**不是** W241 的 200 | `select max(id) from trade` → 117；`w241_fixed.db` 的 200 不可由 `settle_sells` 复现（它当时带显式 id 写入）。`id` 是代理键，不入判据 |
| B-7 | 回填后 `orders` 实测（记录现状，不作为回填判据）：12-11 三账户 `orders` 全 0、`candidate_count` rightlong 30 / leftlong 214 / right 1 | 实测 `trader <id> 2026-12-11 --json` 输出：`orders 0` × 3。与 BOT 12-11 右长两行「条件监控」卖单、右交 12-14 买入挂单（600930 15,700 股）不一致 —— 属 §五 生产者缺口，不在本次回填验收面 |

### 4.3 不做的验收（明确边界）

- 不做「四表与旧账本逐笔对账相等」的全量行数判据之外加码（旧账本无 `close_reason` 列、`id` 不同）。
- 不把 12-14 右交 600930 买入纳入验收（无行情、BOT 人工）。
- 不改 W241/W259 已通过的结论；本文件只新增「真库回填」这一实现入口。

---

## 五、B 类买单生产者缺口（登记为独立后续任务，附补齐方案）

**现状（2026-12-17 复核）**：`stockgroup/cli/trader_view.py:146 orders_payload(decisions)` 写死 `"side": "卖出"`（`:166`），只渲染 `apply_stops` 的离场决策；`grep -rn '"side": "买入"' stockgroup --include=*.py` 0 命中；`stockgroup/traders/buy.py:43 plan_buy(...)` 能产出买单计划（首仓 8 键、加仓 12 键，`buy.py:149-158`/`:112-124`），但 `build_payload`（`trader_run.py:775`）只调 `apply_stops` + `scan_candidates`，**没有代码调用 `plan_buy`**（业务调用点 0；仅 `traders/base.py:420 def buy()` 薄委托到 `plan_buy`，而 `base.buy` 也无调用者；其余命中全是测试）。所以：右交 12-14 买入挂单、右长 12-11 两行条件监控卖单都没有程序产出；`settle-orders` 的买入侧因此缺上游。

**归口**：独立后续任务（建议单列派后端开发工程师），**不阻塞**本次账本回填——回填的数据全部来自 seed+golden，不含新挂单。

**补齐方案（本契约只给接口约定，实现另派）**：

| 项 | 约定 |
|---|---|
| 谁产出 | 新增挂在 `trader_run.build_payload` 之后的**买入挂单构造**（建议模块 `stockgroup/cli/buy_orders.py` 或 `trader_view.buy_orders_payload`），由 traders 层计算、CLI 层序列化；**禁止**在 `trader_view.orders_payload` 里内联算仓位/费率（那会越层，违背 `ledger-write-contracts.md` §一 分层铁律） |
| 输入从哪来 | 候选来自 `scan_candidates`（`trader_run.py:883` 已产）；买入判定调 `trader.buy(candidate, as_of, price_cents, cash_cents, total_asset_cents, held_codes, holding=..., bars=..., valuation=..., indicators=...)`（`traders/base.py:420`）→ 其返回即 `plan_buy` 原样（**同一份**计划，不得另算 qty/fee） |
| 挂单形态（B 类买单） | 必须带 `plan` 子对象且形态 = `{"code","side":"买入","price_cents","exec_date","deferred":false,"plan":{...plan_buy 原样...}}`（`ledger-write-contracts.md` §2.4.7.5，`settle_orders_fill.py:217 _buy_plan` 缺 `plan` 即 `GateFailure` 退 2）。`exec_date` = 次一交易日（由 `prev_trading_day` 同源日历取），`deferred=false`（B 类已定价） |
| 哪些账户 | 右长（条件监控卖单非限价、不产生 B 类买单；候选只在有合格标的时出买入 1 笔，12-11 为 0 只）；右交（A 级标的 → 次日开盘市价买入；12-11 的 600930 是首个样本）；左长（分批，走 `plan_buy` 加仓路径） |
| 条件监控卖单（右长 2 行） | 与 B 类买单分开：甲类 `price_cents=None`、`deferred=True` 的监控单**不应**进 `orders` 成交判定（`is_settleable` 为假），也不应混入 `settle-orders` 的 `orders`；由离场决策统一产出，并在报告段体现为「条件监控」两行。**这是新契约项**，需开发经理在 `trader-contracts.md` 定口径后再实现 |
| 验收 | 后续任务自带：`tests/unit/test_buy_orders.py` 至少覆盖 ①右交候选 → 挂单带 `plan`、②`settle-orders` 接收后不报缺 `plan`、③无候选时 0 行 |
| 为什么不放本次 | 回填只消费历史静态数据；生产者是每日新产出链路，需要先定「条件监控单」口径（会改动 `trader-contracts.md`，开发经理文件），口径未定前实现等于编 |

**另两条同类缺口（同属后续任务，登记不实现）**：
1. **棘轮刷新**：`RATCHET_UPDATE_SQL`（`ratchet.py:30`）无业务调用 → 12-04 之后 002155 的 12-08 峰值上移写不进 `ratchet`（见 §3.4）。
2. **`stopcount` 维护**：除 `settle_buys._insert_stopcount`（首次买入写 3 行）与 `settle._drop_line`（清仓删 3 行）外，无逐日累加 `below_days` 的代码 → 回填的 `below_days=0` 是历史快照，12-05~12-11 的计数变化程序不入库（与 BOT「甲计数 0/3」一致在 0 上碰巧不冲突）。

---

## 六、使用范围限制

| 项 | 约定 |
|---|---|
| 读 | 只读：`tests/fixtures/seed_20261204.sql`、`tests/golden/golden_week_20261207_11.json`、`data/stockgroup.db` 的 `bar`/`account`、`D:\AI文档\BOT`（只作出处校验，脚本不解析） |
| 写 | 只写 `data/stockgroup.db` 的 `trade`/`holding`/`ratchet`/`stopcount` 与 `account.cash_cents`（经 `settle_sells`）。**不写** `data/outputs/`、`data/collect/`、`data_hub`、任何 BOT 文件、`switches.json`、schema/迁移 |
| 是否允许动真库 | **允许**（用户 2026-12-16 拍板「真库账本用已有数据由代码生成入库」）。执行步骤：①备份真库（`sqlite3 .backup` 或复制三文件）→ ②在备份上先跑原型/脚本核 A-2~A-6 → ③对真库跑一次 → ④`PRAGMA wal_checkpoint(TRUNCATE)` → ⑤核 A-4。**W260 本次未对真库执行**，真库保持空账本（sha256 `a09e4bf7…`，行数 0）——需后端实现后由验收执行 |
| 开关 | 依赖 `switches.json` `ledger=program`（实测确实为 program）；若为 legacy，`settle_sells` 头一行 `require_ledger_writable()` 抛 `GateFailure`（`ledger.py:37`），脚本应按退 2 报 |
| git | 不提交；脚本与契约文件路径、行号写入回执 |

---

## 七、需要开发经理改的文件（本契约不越权改）

| 文件 | 改动 | 原因 |
|---|---|---|
| `specs/001-stockgroup-pipeline/contracts/cli-contracts.md:13-14,20` | 只在新增 `ledger-backfill` 子命令时才需改（本次推荐脚本，**不必改**）；若要改，需把「17 章 = 17 子命令」同步为 18 并把脚本入口写入「非命令章节/附录」或给命令 19 章 | 该文件为开发经理创建，C-01 |
| `specs/001-stockgroup-pipeline/contracts/ledger-write-contracts.md:464-468` | 补一句「历史回填入口见 ledger-backfill-contracts.md」，或把 §五.3 棘轮刷新登记到「未决/缺口」清单 | 该文件为开发经理创建，C-01；B 类买单现状已在 `:464-468` 写清，无需重写 |
| `specs/001-stockgroup-pipeline/contracts/trader-contracts.md` | 定「右长条件监控卖单是否进 `orders`」口径（影响后续任务，不影响回填） | 开发经理文件 |
| `docs/运维/替换顺序表_20261208.md:58` | 追加「真库回填入口 = ledger-backfill-contracts.md、真库尚空账本、待实现执行」 | 开发经理文件 |

---

## 八、本契约依据的实测记录（W260，2026-12-17，全部在副本库上跑，真库零改动）

| 实测项 | 命令/方式 | 结果 |
|---|---|---|
| 真库状态 | 查询 `data/stockgroup.db` | 430,493,696 B；`trade/holding/ratchet/stopcount` 均 0；`bar` 2,916,227、max 12-11、12-11 当日 4,611；`schema_version` 14；sha256 `a09e4bf7…`；有 `-wal`/`-shm` |
| 整份 seed 到副本 | `executescript(seed)` | `IntegrityError: UNIQUE constraint failed: bar.kind, bar.code, bar.trade_date`；账本 4 表仍 0（bar 已先撞库，账本全未执行） |
| seed 按表过滤 57 条 | 见 `tmp/w260/backfill_proto.py` | 成功；行数 24/6/6/18；现金 926527/81175/20000000；seed 中七元组无重复 |
| 阶段 2 `settle_sells` | `tmp/w260/backfill_proto.py <副本>` 首跑 | 退出 0；`inserted trade rightlong 600036 2026-12-07 卖出 1500 股 @4224`；终态 25/5/5/15；现金 7257458/81175/20000000；12-07 行 1500/4224/6330931/1901/3168/止损/close_reason NULL |
| 重复执行 | 同命令第二跑 | 退出 0；`phase1 skipped`、`phase2 ['skip']`；行数/现金不变 |
| 直接重放 seed 57 条到非空账本（反证） | 对已回填副本复放 | 49 条 `UNIQUE constraint failed: trade.id`；行数不变但现金 `rightlong` 回写 926527 → 故非空必跳过阶段 1 |
| 与 W241 副本 diff | `tmp/w260/diff_state.py w241_fixed.db <回填副本>` | holding/ratchet/stopcount/trade 均 `equal=True`；仅 cash rightlong 926527 vs 7257458 |
| 三账户重放 12-11 | `trader <id> 2026-12-11 --json --db <回填副本>` | 三账户 8 字段与 12-11 复盘一致（数字见 B-1）；orders 全 0、candidate 30/214/1；`data/outputs/20261211/trader_*.json` mtime 未变（12-12 13:02） |
| 现金重放等价 | 只跑阶段 1 + `_sync_cash(cash=0, as_of 12-11)` | 结果三账户 926527/81175/20000000，与 seed UPDATE 全等 |
| 当前 12-11 `orders` 全 0、`orders_payload` 写死卖出 | 实跑 + 读 `trader_view.py:146-177` | 确认 §五 现状 |

> 原型脚本位置（gitignored，仅作行为样张，不是交付实现）：`tmp/w260/backfill_proto.py`（两阶段+幂等+三条哈希断言）、`tmp/w260/diff_state.py`（五表 diff）。副本库：`tmp/w260_p.db`（回填终态，sha256 `d50ccd1a…`）、`tmp/w260_b.db`（仅阶段 1）、`tmp/w260_c.db`/`tmp/w260_d.db`（早期原型）。

---

## 九、待确认（不自行拍板，逐条列出）

1. **是否接受「一次性脚本、不加子命令」**：若要求走 CLI 子命令（`ledger-backfill`），则 `cli-contracts.md` 需由开发经理新增命令 18 章（文件归属开发经理），本契约 §一/§七 相应改写。
2. **回填是否要落 `close_reason` 的历史值**：本契约按 W241 口径传 `None`（seed 值也是 NULL，该列是 006 迁移后加列）；若用户要求每笔都有 `close_reason`，需给 12-07 之前 24 笔的来源与取值规则（现有 seed 与 W241 都是 NULL）。
3. **`ratchet` 是否要追到 12-11 的 BOT 当前值**（002155 16.0151 等）：本契约只入 seed 的 12-04 快照，不重算；若要追平，是「棘轮刷新」实现任务而非回填任务，需另派。
4. **右长「条件监控卖单」是否进 `orders`**：影响 B 类买单生产者任务的口径，需开发经理在 `trader-contracts.md` 裁定。
