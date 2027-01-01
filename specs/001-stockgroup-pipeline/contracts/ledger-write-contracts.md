# 记账落库契约（四表写入口径 + 事务 + 幂等 + L 判据）

**依据**：用户 2026-12-12 20:43 拍板「关卡 7 验收口径选 A —— 账户级 8 字段对账」+ `specs/001-stockgroup-pipeline/data-model.md` §2.3~§2.6（四表 DDL 权威源）+ `stockgroup/data/migrations/003_建成交与持仓表.sql` / `006_给成交加清仓原因.sql`（实际建表脚本）+ `tests/golden/golden_20261204.json`（8 字段黄金值）。
**创建时间**：2026-12-12（本文件此前缺失：`cli-contracts.md:215` 只有一句「写库需 `--commit`」，从未定义 `--commit` 写什么、怎么写）。
**身份**：本文件是**记账落库（trade / holding / ratchet / stopcount / account.cash_cents 写入）的唯一契约**。判据口径以本文件为准；`cli-contracts.md` 命令 6 只管命令行行为与 stdout 形态，两者冲突时以本文件为准并把 `cli-contracts.md` 改过来。

---

## 一、定位与边界

| 项 | 结论 |
|---|---|
| 本契约管什么 | `trader <trader_id> <date> --commit` 一次调用内对五处持久状态的写入：`trade`（成交流水）、`holding`（持仓物化）、`ratchet`（棘轮峰值）、`stopcount`（三线计数）、`account.cash_cents`（现金快照） |
| 本契约不管什么 | 决策怎么算（归 `trader-contracts.md`）、表怎么建（归 `data-model.md` + migrations）、stdout 怎么排版（归 `cli-contracts.md` 命令 6）、复盘四段文本（归 `report/`） |
| 当前实现状态 | **卖出侧已实现，买入侧已实现（2026-12-14 W232 订正：旧句「买入侧零实现」作废）**。卖出：`stockgroup/account/settle.py:364` `INSERT INTO trade`、`:432` `DELETE FROM holding` 已落地，`--commit` 可跑（L-2~L-4 全绿）。买入：`stockgroup/account/settle_buys.py:697 def settle_buys`，四表写入点 `:334 INSERT INTO trade`、`:387 INSERT INTO holding`、`:491 INSERT INTO ratchet`、`:533 INSERT INTO stopcount`；入口 `cli/parser.py:220-244`（已注册子命令 `settle-buys`，`SUBCOMMAND_PURPOSE` 见 `:53`）、`cli/commands.py:597 cmd_settle_buys`、`cli/trader_run.py:196 settle_buys_run`；提交 **`62b726c`**（`feat(settle): 买入落库 settle-buys + 部分卖出 + 上周旧账本重放 golden`）。~~旧句「`INSERT INTO holding`/`ratchet`/`stopcount` 全仓零命中」「顶层 12 个子命令没有任何建仓入口（`settle-buys` -> `invalid choice`）」均已过期~~——现 `python -m stockgroup -h` 列 **14 个子命令**（含 `settle-buys`、`k1`）。真库各行数本轮未复测，不作判据。买入契约见 §2.3 |
| 入口位置（`--commit` 三处 + `settle-buys` 三处） | `stockgroup/cli/parser.py:190-194` 挂 `--commit`；`stockgroup/cli/commands.py:544 cmd_trader` 决定读还是写；`stockgroup/cli/trader_run.py:49 run_trader` 在 `build_payload`（`:417`）之后追加落库段。**买入侧另有三处**：`cli/parser.py:220-244`（子命令注册）、`cli/commands.py:597 cmd_settle_buys`、`cli/trader_run.py:196 settle_buys_run` |
| 分层铁律 | 落库代码**不得** import `csv`、不得写文件、不得重算决策。输入只有两样：`build_payload` 的返回 dict + 调用方给的成交计划 dict（形态即 `plan_buy` 的两处 return，`buy.py:112` / `buy.py:149`） |
| 金额单位 | **一律整数分**。任何金额列都不许出现浮点或 `Decimal`，`Decimal` 只允许出现在取整的那一行（`ROUND_HALF_UP`） |

**为什么必须单独一份契约**：`trader-contracts.md:86` 写「落库由 `account/ledger.py` 在同一事务内执行」——**实测不成立**：`stockgroup/account/ledger.py` 共 241 行、7 个函数（`cents_to_yuan:34` / `cash_after_trades:54` / `cumulative_return_pct:86` / `daily_return_pct:109` / `check_equations:132` / `buy_budget_cents:201` / `sell_income_cents:223`）**全是纯计算，不持连接、无任何 INSERT/UPDATE**。即「落库怎么落」在代码与文档两侧都是空白，不写死本文件，实现方只能猜。

---

## 二、写入触发条件：哪些决策能落库

### 2.1 铁律：没有成交价的决策不得落 trade

`apply_stops`（`traders/base.py:284`）的三类产出，价格与可落库性完全不同：

| 产出源 | `price_cents` | `deferred` | 能否当次落 trade | 依据 |
|---|---|---|---|---|
| **强制清仓**（ST/退市） | 当日收盘价（`forceexit.py:145 price_cents = int(today["close_cents"])`） | `False`（`:155`，注释「强制清仓不延到次日」） | **能** | Q-38「执行价选当日收盘」 |
| **乙-5% 线** | `min(five_line, open_cents)`（`base.py:325`） | `not sellable`（T+1 未到则 True） | 仅 `deferred=False` 时能 | 当日内已成交 |
| **甲-止损价 / 颈线 / 吊灯** | **`None`**（`base.py:352`） | **`True`** | **不能** | 语义是「次日开盘价成交」，价未知 |
| 插件 `should_exit` | 由插件给，可能为 None | 由插件给 | 同甲，看 `deferred` | — |

`orders_payload`（`cli/trader_view.py:146`）把 `price_cents=None` 原样输出，所以**绝不许把 `orders` 整体当成交写 trade**——`trade.price_raw_cents` 是 `NOT NULL`（`003:21`），写 NULL 必撞 `IntegrityError: NOT NULL constraint failed: trade.price_raw_cents`（实测原文）。

### 2.2 落库判据（唯一一条）

对 `orders` 里每一条，满足 **`price_cents is not None and deferred is False`** 才落库；其余进「次日挂单计划」，不写任何表。这条判据必须写成代码里的显式 if，不许用 `try/except IntegrityError` 兜。

> **「次日挂单计划」到底落在哪里——见 §2.4（2026-12-14 W232 新增）**。原句「不写任何表」说的是「本次 `--commit` 不写」，**不是**「全仓没有承接载体」。§2.4 把两类挂单语义分开，并给出承接载体与次日执行判据。
> **判定函数**：`account/settle.py:55 def is_settleable(order)`（`:73 if order.get("price_cents") is None: return False`、`:75 return order.get("deferred") is False`）就是本条判据的唯一实现，重写即违约。

### 2.3 买入侧：契约已定，**已实现**（2026-12-14 W232 订正）

> **本节原状态「实现为零」已作废**。2026-12-14 实测：`stockgroup/account/settle_buys.py:697 def settle_buys` 已落地，四表写入点 `:334 INSERT INTO trade`、`:387 INSERT INTO holding`、`:491 INSERT INTO ratchet`、`:533 INSERT INTO stopcount`；子命令 `settle-buys` 已注册（`cli/parser.py:220-244`，`SUBCOMMAND_PURPOSE` `:53`），入口 `cli/commands.py:597 cmd_settle_buys`、`cli/trader_run.py:196 settle_buys_run`；提交 `62b726c`。**下面 2.3 的探测表是 2026-12-13 的历史基线，只作追溯、不得当现状引用**（其中「零命中」「invalid choice」「12 个顶层子命令」三类结论均已过期）；§2.3.1~§2.3.9 的形态、字段、判据**仍然有效**，是实现方要照的那份契约。

**历史基线（2026-12-13，仅追溯）**：

| 探测命令 | 真实输出 | 含义 |
|---|---|---|
| `grep -rn "INSERT INTO trade" stockgroup/ --include=*.py` | 1 命中：`stockgroup/account/settle.py:364` | 那一条是**卖出专用**硬编码（`cost_total_cents` 写 `None`、`side` 写常量 `SIDE_SELL`、`op_type` 取 `plan["op_type"]`），**买入不能复用** |
| `grep -rn "INSERT INTO holding\|INSERT INTO ratchet\|INSERT INTO stopcount" stockgroup/ --include=*.py` | **零命中** | 买入侧三表无任何写入口 |
| `grep -rn "\.buy(\|buy(trader\|trader\.buy" stockgroup/ tests/ --include=*.py` | **零命中**（只有 `tests/unit/test_add_position.py` 直接调 `plan_buy`） | `TraderBase.buy`（`traders/base.py:420`，`:466-482` 薄委托 `_buy.plan_buy`）已存在但**零调用方** |
| `python -m stockgroup settle-buys -h` | `用法错误：argument <子命令>: invalid choice: 'settle-buys' (choose from init, account, ingest, collect, ingest-hub, check, trader, screen, report, run, caliber-diff, bench)` | **12 个顶层子命令里没有任何建仓入口** |
| `settle_sells` 形参 | `account/settle.py:73 def settle_sells(conn, account, holdings, orders, trader, as_of, as_of_text, now_utc) -> list[dict]` | 入参只有卖出 `orders`，**没有买入计划形参** |
| `grep -rn "FROM ratchet" stockgroup/ --include=*.py` | 1 命中：`stockgroup/traders/rules.py:84` | `ratchet` 有读方（吊灯线），但**无写方**；`RATCHET_UPDATE_SQL`（`account/ratchet.py:31`）**从未被任何代码引用** |

**结论（必须写死）**：`trader --commit` 的写入范围**仅为当日已定价的卖出决策**；买入落库必须由调用方显式传入成交计划 dict（字段 = `buy.py:149` 首批形态 或 `buy.py:112` 加仓形态），且加仓形态必须带 `is_add_position=True`。**禁止**实现成「跑一遍 `buy()` 就自动建仓」——那会把 4,423 只候选池变成不可控的批量建仓，且 `buy()` 的仓位预算依赖 `total_asset_cents`，一旦与落库循环耦合就会出现「用未落库的旧总资产算仓位」的错账。

#### 2.3.1 触发点：新增顶层子命令 `settle-buys`，不塞进 `trader --commit`

**形态**（实现单照此挂，不许自创）：

```
python -m stockgroup settle-buys <trader_id> <YYYY-MM-DD> --plan PATH [--db PATH] [--json] [--commit]
```

- `<trader_id>` 用 `config.ACCOUNT_IDS` 做 `choices`，与 `trader` 子命令一致（`parser.py:201` 同写法）。
- `--plan PATH` **必填**：一个 JSON 文件，内容是买入计划数组（形态见 §2.3.2）。**读文件在 CLI 层做，不进 `account/` 层**——§一「分层铁律」不改，落库函数形参仍是 `list[dict]`。
- `--commit` **缺省 False**，与 `trader` 同语义（不加则只打印「打算写什么」，一行都不写）。
- `--json` 沿用 `_add_common_options`（`parser.py:92`）；输出结构与 `trader --json --commit` 同构：顶层 18 个视图键 + `"committed"` 数组 = 19 键（§5.3 的四键四值；2026-12-15 W242 实测 `trader --json` 18 键、`settle-buys --json` 19 键，原写「顶层 16 键」已过时，W245 订正）。

**为什么是独立子命令，不塞进 `trader --commit`**：

1. **输入源不同**。`trader` 的输入只有 `build_payload` 的返回 dict，而它**只给 `candidates`（code/name/tier/reason/structure_cents，不含 qty 与金额）与 `orders`（只含卖出）**。买入计划必须由 `trader.buy()` 现算，而 `buy()` 需要 `cash_cents` / `total_asset_cents` / `held_codes` 三个**逐笔变化**的入参——塞进 `run_trader` 会让「决策」与「建仓」在同一函数内互相污染。
2. **分层铁律不破**。落库段只收 dict，计划从哪儿来是 CLI 的事。若塞进 `trader --commit`，就得给 `run_trader` 加第二种输入形态，等于把「文件读取」引到 `cli/trader_run.py` 与 `account/settle.py` 之间的边界上。
3. **`commands.py:581` docstring 不需要改**。它现写「`--commit` 时写五处持久状态」，描述的是 **`trader` 卖出侧的五处**（trade/holding/ratchet/stopcount/account.cash_cents），与买入侧不冲突。`trader --commit` 语义**保持「只落卖出」不变**，所以 §十二 不列「改 `cmd_trader`」，只列「新增 `cmd_settle_buys`」。

#### 2.3.2 输入形态：一个 JSON 数组，元素是 `plan_buy` 的原样返回

`--plan` 文件顶层是数组（**不是** `{"plans": [...]}`），每个元素是 `buy.py` 的一处 return，**按原样传入，落库段不得重算、不得补字段**：

| 键 | 首批（`buy.py:149-158`） | 加仓（`buy.py:112-126`） | 缺键处置 |
|---|---|---|---|
| `code` | 必填 | 必填 | `GateFailure` |
| `name` | 必填 | 必填 | `GateFailure` |
| `qty` | 必填（本批股数） | 必填（**本批**股数，非合并后） | `GateFailure` |
| `price_cents` | 必填 | 必填 | `GateFailure` |
| `cost_total_cents` | 必填（**本批**含费总成本） | 必填（**本批**含费总成本） | `GateFailure` |
| `fee_cents` | 必填 | 必填 | `GateFailure` |
| `tax_cents` | 必填（恒 0，`buy.py:119`） | 必填（恒 0） | `GateFailure` |
| `trade_date` | 必填 `'YYYY-MM-DD'` | 必填 | `GateFailure` |
| `is_add_position` | **不得出现**（首批） | 必填 `True` | 分流依据：缺省按首批走 |
| `qty_new` | — | 必填 | 加仓缺则 `GateFailure` |
| `cost_total_new_cents` | — | 必填 | 同上 |
| `cost_px_new_cents` | — | 必填 | 同上 |

**加仓三值必须由 `merge_cost`（`addposition.py:97-135`）产出，不许落库段自己加**：`qty_new = 旧 qty + 本批 qty`；`cost_total_new = 旧 cost_total + 本批 cost_total`；`cost_px_new = ROUND_HALF_UP(cost_total_new / qty_new)`。实测 `addposition.merge_cost` 的 docstring（`:103-105`）写明「`cost_px_new` 必须由 `cost_total_new / qty_new` 反算，绝不用两批单价」。

**计划数组的顺序就是执行顺序**，落库段**不许重排**（按 `code` 排序会改变「谁先占到现金」）。

#### 2.3.3 五表逐列映射（买入侧）

**（1）`trade`（17 列）**——与卖出侧同表，但**必须另写 `_insert_buy_trade`**，因为现成 `settle.py:363-386 _insert_trade` 把 `cost_total_cents` 写死 `None`、`side` 写死 `SIDE_SELL`：

| # | 列 | 买入取什么 | 与卖出侧的差异 |
|---|---|---|---|
| 1 | `account_id` | 命令行的 `<trader_id>` | 同 |
| 2 | `code` | `plan["code"]` | 同 |
| 3 | `name` | `plan["name"]`（`buy.py` 已带） | 卖出侧取 `holding.name`，买入侧有真 name |
| 4 | `side` | 常量 `SIDE_BUY`（`'买入'`） | 卖出写 `SIDE_SELL` |
| 5 | `qty` | `plan["qty"]` | 卖出恒 `holding.qty` |
| 6 | `price_raw_cents` | `plan["price_cents"]`（**计划成交价，未扣费**） | 同语义 |
| 7 | `cost_total_cents` | **`plan["cost_total_cents"]`（必填，非 NULL）** | 卖出侧必须写 NULL |
| 8 | `net_proceeds_cents` | **必须 NULL** | 卖出侧必填 |
| 9 | `fee_cents` | `plan["fee_cents"]` | 同 |
| 10 | `tax_cents` | `plan["tax_cents"]`（恒 0） | 卖出侧可能非 0（印花税） |
| 11 | `trade_date` | `plan["trade_date"]` | 同 |
| 12 | `op_type` | **常量 `'买入'`**（`ck_trade_op_type` 三值之一，`003:43`） | 卖出侧取 `ExitDecision.op_type`（'止盈'/'止损'） |
| 13 | `reason` | **落库段拼**：`f"{trader.display_name} 建仓：{plan['qty']} 股 @{plan['price_cents']} 分"`；加仓加前缀 `加仓第N批` | 卖出侧取 `ExitDecision.reason` |
| 14/15 | `created_at` / `updated_at` | `now_utc_text()`，两列相等 | 同 |
| 16 | `close_reason` | **必须 NULL**（买入不是离场） | 卖出侧取 `ExitDecision.close_reason` |

**`op_type` 不许改三值**：`ck_trade_op_type CHECK (op_type IN ('买入', '止盈', '止损'))`（实测 DDL 原文）。加仓也是 `'买入'`，**不许发明 `'加仓'`**——`ck_trade_op_type` 会直接抛 `IntegrityError`，且 `_sync_cash` 按 `side` 而非 `op_type` 汇总，改 `op_type` 不影响现金但会破坏「甲/乙判定按 op_type 记禁买期」的口径。区分首批与加仓**只靠 `holding` 是否已存在该行**，不靠 `op_type`。

**（2）`holding`（12 列）**——`uk_holding_code_account_id`（`003:87`）是冲突键，首批 INSERT、加仓 UPDATE **同一条行**：

| 列 | 首批（INSERT） | 加仓（UPDATE 原行） |
|---|---|---|
| `code` / `account_id` | 计划 | 不变（WHERE 键） |
| `name` | `plan["name"]` | 不变 |
| `qty` | `plan["qty"]` | **`plan["qty_new"]`**（合并后，不是本批） |
| `cost_total_cents` | `plan["cost_total_cents"]` | **`plan["cost_total_new_cents"]`** |
| `cost_px_cents` | **`ROUND_HALF_UP(cost_total / qty)`**（落库段现算，`buy.py` 首批返回**不带** `cost_px`） | **`plan["cost_px_new_cents"]`**（`addposition.py:127` 已算） |
| `stop_price_cents` | **按账户分流，见 §2.3.3(2a)** | **不动**（`trader-contracts.md:518`「加仓不上调止损」） |
| `buy_date` | `plan["trade_date"]` | **保持首次建仓日**（同上） |
| `neckline_cents` | **按账户分流，见 §2.3.3(2a)** | **不动** |
| `created_at` | `now_utc_text()` | — |
| `updated_at` | `now_utc_text()` | `now_utc_text()` |

**注意：`cost_px_cents` 不是精确量，判据不许断言 `cost_px × qty == cost_total`**。实测：`rightlong` 600036 买 1500 股、`cost_total_cents=6328898` → `ROUND_HALF_UP(6328898/1500) = 4219`，而 `4219 × 1500 = 6328500`，**差 398 分**。`ROUND_HALF_UP(5801240/3500) = 1657` 与 seed `holding.leftlong 002155.cost_px_cents=1657` 全等，属巧合意义上的相等。判据只断言 `cost_px_cents` 的取值等于 `ROUND_HALF_UP(cost_total/qty)`，不断言其与 `cost_total` 的乘积关系。

**（2a）`stop_price_cents` 与 `neckline_cents` 必须按账户分流——这是本契约最容易写错的一处**

`Candidate.structure_cents` 在三个交易员里**装的是三个不同的东西**：

| 账户 | `structure_cents` 实际装什么 | 代码位置 | 落 `stop_price_cents` | 落 `neckline_cents` |
|---|---|---|---|---|
| `right`（右交） | **颈线价** | `traders/right.py:629 neckline_cents = int(row["neckline_cents"])` → `:640 structure_cents=neckline_cents` | **`0`**（手册 `A股筑底突破颈线选股策略.md:115`「**不设**固定目标价、不设 ATR 三线止损、不设回撤百分比止损」→ 右交只有颈线这一条结构线） | **`structure_cents`**（颈线） |
| `rightlong`（右长） | **止损价**（`close − 2×ATR14`） | `traders/rightlong.py:263 atr_cents=_atr14(bars)` → `:266-270 stop_cents=close−2×ATR` → `:288 structure_cents=stop_cents` | **`structure_cents`**（本来就是止损价） | **`Candidate.neckline_cents`** = **MA60 颈线**（2026-12-31 裁定 #4 起：近 60 根收盘均值含当日、ROUND_HALF_UP 到分、不棘轮、独立计数，算法见 `trader-contracts.md` §3.1 补-4）；**由 `settle_buys.py:215-216` 右长分支从 `(structure, 0)` 改为 `(structure, neckline)` 落值**；不足 60 根才落 `0`（不设） |
| `leftlong`（左长） | **初始止损价**（P-5 拍板后新增，算法见 §2.3.3(2a-左长)） | 现状 `traders/leftlong.py:376` 只造 `Candidate(code,name,reason)`，`structure_cents` 未传；P-5 选项 (a) 要求在此处补算 | **`structure_cents`**（初始止损价，与右长同语义） | **`Candidate.neckline_cents`**（颈线，新字段，见 §十二 #19）；**不许**取 `structure_cents` |

**为什么右交的 `stop_price_cents` 必须落 `0`，不能也落颈线**：`_pending_stop_line`（`traders/base.py:371`）对三条线**各自独立计数**，`:401-402` 分别取 `holding.stop_price_cents` / `neckline_cents` / 吊灯线，`:405-407` 对 `limit <= 0` 的线 `continue` 跳过。若两列都填颈线，就等于把「止损价」与「颈线」两个计数器指向同一个值——正是 `base.py:395-397` 注释明令禁止的「会让『止损价破 2 日 + 颈线破 1 日』被误判成已满 3 日」。

**`right.py:649` 的 docstring 与此矛盾，须改**：「右交的颈线止损已经通过 `holding.stop_price_cents` 进入基类的甲规则」——按 2026-12-07 起的分工（迁移 `005` 加 `neckline_cents` 列 + `rules.neckline_cents:26` 读该列），颈线走 `neckline_cents`，`stop_price_cents` 留给止损价。列入 §十二 #14。

**（2a-左长）左长两条线的算法——P-5 拍板 (a) 后写死，落库侧照抄不重算**

用户 2026-12-13 13:25 拍板 P-5 = **选项 (a)**，原话「P-5在 leftlong.py 里算并扩展 Candidate」。故两条线**在 `traders/leftlong.py` 的决策阶段算出**，随 `Candidate` 传出。落库段只取 `plan` 里的值，**不得从 `bar` 现算**（红线 5，`§2.3.8` 第 5 条）。

| 线 | 算法 | 依据 |
|---|---|---|
| **颈线** `neckline_cents` | `int((Decimal(建仓区最低收盘价) × 0.98).quantize(_PRICE_STEP, ROUND_HALF_UP))`，即「建仓区最低收盘价 − 2%」——**先量化到「分」的两位小数刻度再 `int()` 截断小数**，与 `traders/rightlong.py:266-270`、`account/ratchet.py:81` 同款；**不是**整数分上的 HALF_UP | 手册 `左侧A级交易策略手册（重建）.md:104`「**颈线 = 建仓区最低收盘价 −2%**」、`:143` 同款 |
| **结构止损** | `int((Decimal(区间最低价) × 0.99).quantize(_PRICE_STEP, ROUND_HALF_UP))`，即「最近有效低点下方 1%」——**先量化到「分」的两位小数刻度再 `int()` 截断小数**，与 `traders/rightlong.py:266-270`、`account/ratchet.py:81` 同款；**不是**整数分上的 HALF_UP | 手册 `:38`、`:149`、`:117`「结构止损（最近有效低点下方 1%）」 |
| **2×ATR 止损** | `int((Decimal(当日收盘) − Decimal(2) × Decimal(ATR14)).quantize(_PRICE_STEP, ROUND_HALF_UP))`——**先量化到「分」的两位小数刻度再 `int()` 截断小数**，与 `traders/rightlong.py:266-270`、`account/ratchet.py:81` 同款；**不是**整数分上的 HALF_UP | 手册 `:149`「或 2×ATR」；ATR14 口径见下 |
| **初始止损** `stop_price_cents` | 多头取两者中**较高**者：`max(结构止损, 2×ATR止损)` | 手册 `:149`「**取更近（更保守）者**」——对多头而言价高者离现价更近、触发更早，故更保守 |

**建仓区窗口**：`config.LEFTLONG_B5_WINDOW` = **10**（`config.py:217`），取 `bars[-(10+1):-1]`，即**前 10 个交易日、不含当日**。与 `leftlong.py:232-235 _stabilized` 用的是同一窗口口径，但**不许把 `_stabilized` 的返回值当颈线**——它判的是「当日收盘/最低价是否突破区间双低」，返回 `bool`（`leftlong.py:239`），不是价格。

**ATR14 复用方式（已实测可行）**：直接 `from stockgroup.traders.rightlong import _atr14`，不要另写一份。实测 `python -c "from stockgroup.traders.rightlong import _atr14, ATR_BARS"` 成功、无循环导入、`ATR_BARS = 15`；`leftlong.py` 现未 import 过 `rightlong`，加这一行不会成环。`_atr14` 返回整数分，`ROUND_HALF_UP` 已在其内部完成（`rightlong.py:97`），调用方只需再做一次 `_PRICE_STEP` 量化。

**ATR 无值时 fail-closed**：`_atr14` 在 `len(bars) < ATR_BARS(=15)` 或 `len(trs) < 14` 时返回 `0`（`rightlong.py:81-91`）。此时 **2×ATR 那条线不存在，初始止损直接取结构止损**，不许把 `close − 0` 当止损价（那等于止损价 = 收盘价，一有下跌就触发，是最危险的值——同 §2.3.3(3) 吊灯 ATR=0 的处置口径）。结构止损本身也依赖 `bars` 根数 `≥ 11`，不足时该候选**本就不应通过五门**（`leftlong.py:351` 已要求 `len(bars) >= LEFTLONG_SHRINK_BEFORE_TOP*2 = 40`），故落库侧不必再兜底。

**实测样例（真实库 `data/stockgroup.db`，末交易日 2026-12-11，脚本 `tmp/w211_leftlines.py`）**：

| 代码 | 末根收盘 | 区间最低收盘 | 区间最低价 | ATR14 | 颈线 | 结构止损 | 2×ATR止损 | **初始止损** | 取胜者 |
|---|---|---|---|---|---|---|---|---|---|
| `002155` | 1756 | 1725 | 1646 | 86 | **1690** | **1629** | 1584 | **1629** | 结构止损更高 |
| `600362` | 2950 | 2894 | 2777 | 122 | **2836** | **2749** | 2706 | **2749** | 结构止损更高 |
| `603659` | 1759 | 1739 | 1692 | 66 | **1704** | **1675** | 1627 | **1675** | 结构止损更高 |

> **取整口径注（2026-12-13 W214）**：本表数字按上表三格的**「量化到 0.01 分刻度再 `int()` 截断」**口径实跑所得。`002155` 的颈线 **1690** / 结构止损 **1629** 即此口径的结果（`1725 × 0.98 = 1690.50` 截断为 1690、`1646 × 0.99 = 1629.54` 截断为 1629）；**若按整数分上的 HALF_UP，会是 1691 / 1630**，本契约取前者。`600362`（2836 / 2749）与 `603659`（1704 / 1675）两写法同值，故此差异只影响「× 系数后尾数恰为 .50 .54 这类」的边界票，三票中仅 `002155` 命中，差 **1 分**。

**浮点/取整的充分性证明（W220-1，2026-12-13 补）**

上面的取整口径注给出了「同一票两种写法差 1 分」的实例，但只举实例不构成**充分性**：读者无法判断这是 4,606 只里偶然命中三票，还是口径本身在所有输入上都不稳定。本节把该问题收敛成一个可判定的命题，并给出实跑命令与真实输出。

**命题**：对系数 `r ∈ {0.98, 0.99}`，取整数分 `base ∈ [100, 4999]`，令
`raw = Decimal(base) * Decimal(r)`、`body = int(raw.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))`，
则 `raw.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP) == raw` 恒成立——即**量化那一步是恒等变换（no-op）**，`body` 实际等于 `int(raw)` 即向下截断。这正是 §2.3.3(2a) 三格所写的行为。

**证明方式**：不是推导后宣布结论，而是**穷举**。价格落在整数分上（`base` 为整数），系数是两位小数，`base × r` 的精确十进制乘积小数位必 ≤ 2 位（`base/1 × a/100`，分母只含 2 和 5 的因子，十进制可有限表示），因此量化到 0.01 刻度不改变任何一位。穷举只用于**确认「小数位 ≤ 2」这一前提在实现层面真的成立**（`Decimal(str)` 构造而非 `float` 相乘，否则浮点误差会把小数位撑到 15 位以上，结论立刻失效）——这一点本身是契约要求，不能省。

**实跑命令原文**（在仓库根 `D:\AI文档\软件开发` 执行，解释器为项目解释器）：

```
"D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe" -c 'from decimal import Decimal,ROUND_HALF_UP;P=Decimal("0.01");print({r:sum(1 for b in range(100,5000) if (Decimal(b)*Decimal(r)).quantize(P,rounding=ROUND_HALF_UP)!=(Decimal(b)*Decimal(r))) for r in ("0.98","0.99","0.95","0.33","0.995","0.998")})'
```

**真实输出**（2026-12-13 实跑，逐字）：

```
{'0.98': 0, '0.99': 0, '0.95': 0, '0.33': 0, '0.995': 2450, '0.998': 3920}
```

字典值是「量化不是 no-op 的个数」，分母 4,900（`base` 取 100–4999）。`0.98` / `0.99` 命中 **0 / 4900**，即量化在全部 4,900 个整数分上都不改变值。

**⚠️ 边界（必须一并读，单独引用上一句会得出错误结论）**：

1. 该结论**只对两位小数（分母 100）的系数成立**，本轮已验证的是 `0.98` / `0.99`，另有 `0.95` / `0.33` 同样为 `0/4900` 可作旁证。
2. **对其它系数未证明**。反例已在同一输出里：`0.995` 失效 **2,450 / 4900**（50%）、`0.998` 失效 **3,920 / 4900**（80%）——三位小数（分母 1000）时乘积小数位可达 3 位，量化不再恒等，`int()` 截断与「整分 HALF_UP」开始分道扬镳。
3. 因此**日后新增任何系数都须重新跑上述命令验证，不得沿用本节结论**；系数一旦引入三位及以上小数，本节「先量化再截断」的措辞必须重写为显式的「整分 HALF_UP」，且表内样例数字需全部重算。
4. 本节**不证明**「先量化再截断」对业务更正确——只证明在当前系数下两种写法**只在边界票上相差 1 分**（实例见上一条取整口径注的 `002155`：1690 vs 1691、1629 vs 1630）。选用哪种写法是口径决策（已由 W212/W214 定为本节所述写法），不是本节要论证的事。
5. 本结论的前提是**实现用 `Decimal(str(值))` 构造而非 `float` 运算**。若实现里出现 `float` 中间量（如 `close * 0.98` 直接相乘），浮点表示误差会让乘积小数位远超 2 位，本节全部结论作废。契约要求：金额/价格一律走 `Decimal`，与「金额整数分」同一条红线。

**⚠️ 这两条线在本口径下高度共线——必须让实现方知道**。因为 `区间最低价 ≤ 区间最低收盘价` 恒成立，两条线都从同一个 10 日窗口派生，只差 1% 与 2% 两个不同基准。全池实测（`tmp/w211_neck_vs_stop.py`，4,606 只可判、0 只因 bar 不足跳过）：**结构止损 ≥ 颈线 = 506 只（10.99%）**，此时颈线**永远不会**先于止损价被跌破，甲条件里「颈线」这条计数器等于空转；其余 **4,100 只（89.01%）** 颈线才高于止损价。样例（止损≥颈线）：`000012` min_low=300 min_close=303 止损=297 颈线=296；`000027` 596/599→590/587；`000031` 173/175→171/171。**本契约按手册原文写死，不因此改动口径。**用户 2026-12-13 已拍板接受该共线性（§十一 11.1 P-7），实现方不得以「两条线重复」为由自行改造其中任一基准。

**（3）`ratchet`（8 列）**——**首个真正使用该表写方的代码**（现状 `RATCHET_UPDATE_SQL` 从未被引用）：

| 列 | 首次买入（INSERT） | 加仓（已存在该行） |
|---|---|---|
| `code` / `account_id` | 计划 | 不变 |
| `peak_close_cents` | **买入日 `bar.close_cents`**（不是买入价；棘轮跟收盘价） | **不动** |
| `peak_date` | `plan["trade_date"]` | 不动 |
| `chandelier_cents` | **`peak_close − 3×ATR14`**（`account/ratchet.py:60 chandelier_cents()`，`config.CHANDELIER_ATR_MULTIPLE=Decimal(3)`、`ATR_WINDOW=14`） | 不动 |
| `created_at` / `updated_at` | `now_utc_text()`，相等 | 只改 `updated_at` |

**ATR 不足时 fail-closed**：`_atr14`（`rightlong.py:64`）在 `len(bars) < 15`（`ATR_BARS = config.ATR_WINDOW + 1`）或 `len(trs) < 14` 时返回 `0`。`chandelier_cents(peak=5000, atr=0)` 实测返回 `5000`——**ATR=0 时吊灯线等于峰值，是最危险的值**。故：**ATR 算不出来时 `chandelier_cents` 必须落 `0`（表示未生成），不许落 `peak`**。依据 `ratchet.effective_stop_cents:113` 与 `rules.chandelier_line_cents:60` 都把 `<= 0` 当「该线不设」处理。

**（4）`stopcount`（8 列）**——每持仓**固定三行**（`LINE_TYPES`，`account/models.py:43` = `'止损价'/'颈线'/'吊灯'`）：

| 列 | 首次买入 | 加仓 |
|---|---|---|
| `code` / `account_id` / `line_type` | 计划 / 计划 / 三值各一行 | 不变 |
| `below_days` | **`0`** | 不动 |
| `last_date` | `plan["trade_date"]` | 不动 |
| `created_at` / `updated_at` | `now_utc_text()` | 只改 `updated_at` |

**买入必须写 `stopcount`，且三行都要写，即使线价为 0**。理由：`uk_stopcount_code_account_id_line_type` 是唯一约束，「三行齐」是表的结构约定（`003:141`）；且 `below_days=0` 本身就是「买入当日未跌破」的真实语义。`stopcount` 是**只写不读**的簿记表（§3.4 实测：整表删掉不改变 `orders`），所以它写错不会影响当日决策，但会影响复盘与「连续跌破根数」的连续期追溯。

**（5）`account.cash_cents`**——见 §2.3.4。

#### 2.3.4 现金扣减等式（实测自动成立，不需要额外一步）

`_sync_cash`（`account/settle.py:534-579`）按 `trade` **流水重放**现金，不是「旧值 ± 本笔」。实测（`tmp/_buycash.py`，在 `tmp/pnlchk/b.db` 副本上手工插右交一笔买入 `cost_total_cents=6328898` 后调 `settle._sync_cash`）：

```
基线: tables=[24, 6, 6, 18] right.cash=20000000
插1笔买入后: tables=[25, 6, 6, 18] right.cash=13671102
期望 cash = 13671102  实际 = 13671102
```

即 `20000000 − 6328898 = 13671102`，**写 `trade` 一行之后调一次 `_sync_cash` 即可**，落库段不需要自己加减现金。

**写入顺序固定**：`trade`（父） → `holding` → `ratchet` → `stopcount` → `account`。前四表都有 `FK(account_id) → account.id`。

**一个账户一个事务**（同 §4.1），**账户内逐笔买入各一个事务**（P-6 已拍板，见 §十一 11.1）。用户 2026-12-13 13:25 定 **逐笔独立事务**，原话「P-6逐笔独立事务」：**每笔买入 = 一个 `BEGIN IMMEDIATE`**，允许「部分建仓」（前两笔成功、第三笔失败时，库里留下真实成交的两笔）。理由：每一笔买入在业务上就是一次独立成交，整批回滚等于抹掉真实发生过的成交。**整批一事务的方案已作废**，实现单不得改用。「部分建仓」的后续补救（补买或按现有持仓继续持有）**不在本契约射程**，由交易员按手册自主决定。

#### 2.3.5 幂等判重键（七元组加 `side`，但现有实现写死了 `SIDE_SELL`）

判重键同 §5.1：`(account_id, code, trade_date, side, qty, price_raw_cents, op_type)`。买入时 `side='买入'`、`op_type='买入'`。

**现成 `_trade_exists` 不能直接复用**：`settle.py:300-331` 的 SQL 把 `side` 当**常量**传（`:320` 参数表里是 `SIDE_SELL`），签名 `_trade_exists(conn, account_id, plan)` 也没有 `side` 形参。买入侧必须**给 `_trade_exists` 加 `side` 参数**（默认 `SIDE_SELL` 保持卖出侧行为不变）或另写一个函数。**不许**把买入计划伪装成卖出 plan 塞进去——`_plan_key`（`:655`）与 `_insert_result`（`:584`）的文案都写死了「卖出」。

**实测印证：DB 无唯一约束兜底**。`trade` 表零唯一约束（§5.2 实测），同一笔插两次**真的产生两行**（实测 24→25→26，而现金因重放口径不变）。所以判重键是唯一防线。

#### 2.3.6 加仓：改现有行，不新增 `holding` 行（但 `trade` 一定新增行）

| 表 | 加仓行为 |
|---|---|
| `trade` | **新增一行**（加仓本身就是一笔新成交），`op_type='买入'`、`qty=本批股数`、`cost_total_cents=本批含费总成本` |
| `holding` | **UPDATE 原行**（`uk_holding_code_account_id` 命中），`qty=plan["qty_new"]`、`cost_total_cents=plan["cost_total_new_cents"]`、`cost_px_cents=plan["cost_px_new_cents"]`，`buy_date` / `stop_price_cents` / `neckline_cents` **不动** |
| `ratchet` | 行已存在则**不动**（棘轮只随新高上移，买入不是新高） |
| `stopcount` | 行已存在则**不动**（`below_days` 不清零——加仓不改「连续跌破」的连续期） |
| `account.cash_cents` | 重放后回写 |

**`holding` 行数在加仓前后必须不变**——这是 T-4 的核心断言。

#### 2.3.7 四账户能否触发建仓（现状与手册口径）

| 账户 | 首批建仓 | 加仓 | 依据 |
|---|---|---|---|
| `right`（右交） | **能**，但受 `buy.py:92-93` 满仓守卫限制：`len(held_codes) >= 3` 直接 `return None` | **不能**（`buy.py:95` 进已持仓分支 → `addposition.check_add_position` 的 `:417 if trader_id != ADD_POSITION_ACCOUNT: 拒绝`） | 右交手册 `:98` 单笔=总资产×1/3、`:99` 最多 3 只 |
| `rightlong`（右长） | 同上 | **不能** | 右长手册同口径 |
| `leftlong`（左长） | **能**，但首批只投预算 40%：`buy.py:139-140` 对 `trader_id == addposition.ADD_POSITION_ACCOUNT`（`"leftlong"`）调 `first_batch_budget_cents`（`ADD_POSITION_FIRST_RATIO=Decimal("0.40")`） | **能**，走 `addposition.check_add_position` 五条件 | 左长手册 `:149`、Q-35 分批 |

**已登记的实现缺陷（本契约不改 .py，只登记）**：`buy.py:92-93` 的满仓守卫在 `:95 if candidate.code in held_codes:` **之前**，所以**满 3 只时对已持仓票加仓也被拒**。实测：`rightlong held=3`（seed 三只）对已持仓 `600036` 加仓 → `plan_buy` 返回 `None`。这与 `trader-contracts.md:399`「左长计划内分批是唯一例外」冲突——左长满 3 只后 Q-35 的分批**永远不可达**。修法：把 `:92-93` 挪到 `:95` 之后，或改成「`len(held_codes) >= 3 and candidate.code not in held_codes`」。**须另立一单，不在本契约射程。**

#### 2.3.8 不做什么（红线）

1. **不批量建仓**。一次 `settle-buys` 只落 `--plan` 文件里列出的计划，**不许**遍历 `candidates` 自动买入。
2. **不用旧总资产算仓位**。计划阶段用的 `total_asset_cents` / `cash_cents` / `held_codes` 必须逐笔推进（买完一只后重读 `account.cash_cents` 与 `holding`），否则三只会按同一份现金算，必然超买。
3. **不改 `op_type` 三值**。加仓也是 `'买入'`，不许发明 `'加仓'`（`ck_trade_op_type` 会拒）。
4. **不改 `close_reason` 取值**。买入写 NULL。
5. **不重算决策**。落库段只读 `plan` dict，不调 `compute_fees`、不调 `position_limit`、不调 `affordable_qty`。
6. **不复用 `_insert_trade` / `_trade_exists` / `_plan_key` 的卖出硬编码**。要么加 `side` 参数，要么另写。

#### 2.3.9 已实测、可直接用作判据期望值的数字（2026-12-13，`tmp/pnlchk/l.db` = seed 重建）

`plan_buy` 真实返回（`compute_fees` 用真的 `TraderBase.compute_fees`，非桩）：

```
right     held=0 cash=20000000 -> qty=1500 price_cents=4218 cost_total_cents=6328898 fee_cents=1898 tax_cents=0 trade_date='2026-12-04'
rightlong held=1 cash=20000000 -> 同上 1500 / 6328898 / 1898
leftlong  held=0 cash=20000000 -> qty=600  price_cents=4218 cost_total_cents=2531559 fee_cents=759  tax_cents=0
rightlong held=3 cash=926527    -> None（buy.py:92 满仓守卫）
right     cash=196500（1965 元） -> None（一手 421800 分买不起）
```

- 首批返回 **8 键**：`code, cost_total_cents, fee_cents, name, price_cents, qty, tax_cents, trade_date`。
- 加仓返回 **13 键**：以上 8 键 + `is_add_position, qty_new, cost_total_new_cents, cost_px_new_cents`。
- `ratchet.chandelier_cents(peak_close=5000, atr=300) = 4100`；`(5000, 0) = 5000`（ATR 0 的危险值，见 §2.3.3(3)）。
- `addposition.first_batch_budget_cents(6666666) = 2666666`（66666.66 元的 40%）。
- `position.position_limit(Decimal("205173.27")) = 68391.09`。
- **`leftlong` 现金只有 81175 分（811.75 元），买不起任何一手**——加仓判据（T-4）必须自造种子（把 `leftlong` 的 `account.cash_cents` 改成 `20000000` 再用副本库），不许直接用 seed 原样跑。
- seed `bar` 只有 7 行（`000000 2026-12-03 close=0`；`002155/600036/600362/600941/601398/603659` 均为 `2026-12-04`，close 依次 `1725/4218/2896/10351/916/1746`），**不足 15 根，`_atr14` 必返回 0** → 依赖 ATR 的判据（T-6）必须自造 bar。

---

### 2.4 次日挂单计划：两类语义、承接载体与次日执行判据（2026-12-14 W232 新增；**2026-12-15 00:09 五项已拍板，见 §2.4.6**）

> **本节状态**：§2.4.1~§2.4.5 是实现口径（已定稿）；§2.4.6 原为「待拍板」，**用户 2026-12-15 00:09 已对 5 项逐一拍板**，现为拍板记录。实现方不得再以「需求原文未写」为由另立口径。

> **§2.4.7 另定「执行入口与跨日承接」**（2026-12-15 W237 新增）：§2.4.1~§2.4.6 是判据语义（谁该在什么条件下成交、按什么价），§2.4.7 是「**哪个命令执行它、未触及的计划怎么活到下一交易日**」。实现前必须两节一起读——只读上面五小节，会把「次日挂单计划」误当成已有命令承接。

> **为什么新增本节**：§2.2 只写「其余进次日挂单计划，不写任何表」，但全仓**没有任何模块承接这份计划**——`migrations/` 实测 001~014 共 14 个文件，`grep -rlni "pending_order\|order_plan\|CREATE TABLE.*order"` **零命中**，`data-model.md:1500-1509` 只有 §4.2 挂单状态机的文字图；FR-061/FR-062/FR-063（`spec.md:193-195`，原文 `docs/需求/股票投资组程序化_需求文档_v1.md:404-406`）在代码里**无落点**。本节把缺口写成契约，实施时照此做。

#### 2.4.1 先分清两类语义（混为一谈是主要出错源）

| 类 | 来源 | 挂单时 `price_cents` | `deferred` | 次日如何判成交 | 需要的行情列 |
|---|---|---|---|---|---|
| **A 市价（次日开盘价成交）** | 甲三条结构线（止损价 / 颈线 / 吊灯）、右交移动止盈（Q-32）、左长 8.4（`ADR_20261210_左长84离场落点.md`）、插件 `should_exit()` 给出的同类决策 | **`None`**（`traders/types.py:84-85` 逐字「None 表示取次日开盘价」；甲在 `base.py:360 deferred=True`） | `True` | **不需要 high/low**：次日只要该票有 bar，就按**次日 `open_cents`** 成交，无「未触及」概念 | `bar.open_cents`（`kind='daily'`） |
| **B 限价挂单（价已定，按日内 high/low 判触及）** | FR-061 买单 / FR-062 卖单 / FR-063 未触及作废重挂 | **有值**（挂单时已定价） | `False` | 买单：`low_cents <= 挂单价` → 按**挂单价**成交（**开盘已低于挂单价同样按挂单价**，见铁律 2）；卖单：`high_cents >= 挂单价` → 按**挂单价**成交；否则作废、次日重挂（**沿用原挂单价**，见 §2.4.6 #2） | `bar.low_cents`（买）/ `bar.high_cents`（卖） |

**两条铁律（可直接写死，无需拍板）**：

1. **A 类绝不许用 high/low 判**，也绝不许「未触及」；同理 **B 类绝不许用 `open_cents` 成交**（需求原文只认挂单价）。把 A 类当 B 类会出现「次日最低价没碰到开盘价就判未成交」的荒谬结果——A 类根本不存在挂单价。
2. **B 类的成交价恒为挂单价**，不是 `open_cents`、不是 `close_cents`，**无例外**——**买单开盘即低于挂单价时，仍按挂单价成交**（用户 2026-12-15 00:09 拍板，§2.4.6 #3 已关闭；原「需求原文未写、待拍板」表述作废）。**不得**照抄乙的 `min(five_line, open_cents)`——那是乙的口径、不是挂单口径。
3. **判定必须用当日 high/low，不能用 close**（`data-model.md:1509` 已写死，本节引用不重定义）。

#### 2.4.2 承接载体（**已拍板：选路线 ①**，读上一交易日 JSON 的 `orders`；路线 ② 作废）

现状事实（实测，两条路线都成立，差别在可查性与口径风险）：

- **路线 ①（用户 2026-12-15 00:09 拍板选用）**「**读上一交易日 `trader_<id>_<d>.json` 的 `orders`**」：该 JSON 由 `pipeline/runner.py:871 def _write_trader_payload` 写、`:892 target = out_dir / f"trader_{trader_id}_{as_of_compact}.json"`（UTF-8 / `indent=2` / LF），`orders` 数组的元素形状即 `cli/trader_view.py:146 def orders_payload` 的 9 键（`code, side, source, op_type, price_cents, exec_date, deferred, reason, close_reason`）。**不需要新表、不需要新迁移**；缺点是文件不在库里，历史挂单只能靠目录里的产物文件，且 `out_dir` 归档策略会决定可回溯多久。
- **路线 ②（未选，作废）**「**新增挂单表**」：需新迁移（下一可用编号 **`015`**，`001`~`014` 已占用）+ `data-model.md` 补表定义。优点是可在库内按日查询、可写状态机（`[计划]→[挂出]→[成交@挂单价]/[作废]`），缺点是**方案层改动**（新表要过 `data-model.md` 与迁移编号分配）。

**已拍板（用户 2026-12-15 00:09，见 §2.4.6 #1）：选路线 ①，路线 ② 作废**——**不建新表、不改 `data-model.md` 的表清单、不用迁移 `015`**（`015` 仍空闲，留给其它需求；§2.4.4 的路线 ② 判重键问题随之一并不适用）。**且无论走哪条路线「写哪些表」完全相同**——见 §2.4.3：挂单计划本身**不改动 trade/holding/ratchet/stopcount/account 任何一处**，成交才写。

#### 2.4.3 成交后写哪些表（可直接写死，与 §2.3/§三/§四/§五 同源）

挂单计划**本身不落任何业务表**（§2.2「不写任何表」在本节仍成立，指的是挂单动作）。一旦次日判为成交，落库路径与当日成交**完全同一份实现**，不许另写一套：

| 方向 | 落库入口 | 写的表 | 依据 |
|---|---|---|---|
| 卖出成交 | `account/settle.py:78 def settle_sells(...)`（经 `cli/trader_run.py::_commit_sells`，`pipeline/runner.py:808` 复用同一条） | `trade`、`holding`、`account.cash_cents`（+ `ratchet`/`stopcount` 按 §三/§六 的既有规则） | §2.2、§3、§4、§5 |
| 买入成交 | `account/settle_buys.py:697 def settle_buys(...)` | `trade`、`holding`、`ratchet`、`stopcount`、`account.cash_cents` | §2.3、§十四 T-1~T-10 |

**与 `--commit` 的关系（写死）**：**没有 `--commit` 一律零写入**——挂单生成、挂单判定、成交判定全部可以是纯读；只有真正落库那一步必须带 `--commit`（`cli/parser.py:190-194` 挂标志、`cli/commands.py:544 cmd_trader` 分流）。**禁止**做成「判定到成交就顺手写」，那会让一次只读复跑改动账本（T-7 已按此立判据）。

#### 2.4.4 幂等判重（**全部写死**：路线 ② 已作废，原「待拍板部分」不适用）

- **写死**：成交落库的判重键仍是 §5.1 的七元组 `(account_id, code, trade_date, side, qty, price_raw_cents, op_type)`，`action` 取 `skip`、不静默、必打一行 `skipped`（§5.2）。挂单**重挂**不得产生第二行 trade——重挂只是「同一条计划换到下一交易日再判」，不是新的成交意图。
- **不适用（未选路线 ②）**：原「表内判重键取什么」「作废重挂是原地改状态还是新插一行」两个问题随路线 ② 作废（用户 2026-12-15 00:09 拍板，§2.4.6 #5）——**没有新表，就没有表内状态机**：挂单计划只存在于 `trader_<id>_<d>.json` 的 `orders` 里，重挂只是下一交易日的 `orders` 里再出现同一条计划，不产生第二行 `trade`（判重仍按 §5.1 七元组）。

#### 2.4.5 跨日口径纪律（写死，照现有规矩）

- 挂单日与执行日**必须同一前复权基准**（项目统一前复权，见 `plan.md` 技术栈与 `caliber` 表）。执行日已发生口径变更（`caliber` 表在变更日有行）时，**拒绝跨变更日比较**，按 Q-06 的回放纪律处理：变更日之前按旧口径、之后按新口径，**两者不得相减、不得同表比较**。
- 停牌日：该票无 bar（`kind='daily'` 无当日行）时**不得用前一日收盘价凑**（同 Q-38 §4.3 的停牌降级原则）。**执行日停牌时挂单顺延到下一交易日**（不作废、不按前一日收盘凑，视同当日未触及；用户 2026-12-15 00:09 拍板，§2.4.6 #4）。

#### 2.4.6 五项已全部拍板（用户 2026-12-15 00:09；原「待拍板」表转为拍板记录）

> 本节原为「待拍板、本节不代决」。**2026-12-15 00:09 用户已对 5 项逐一拍板**，实现方照下表执行，不得再自行选型、不得再以「需求原文未写」为由另立口径。

| # | 事项 | **拍板结果（用户 2026-12-15 00:09）** | 对实现的约束 |
|---|---|---|---|
| 1 | 承接载体选哪条路线 | **选路线 ①**：读上一交易日 `trader_<id>_<d>.json` 的 `orders`（9 键）。**路线 ②（新表）作废** | **不建新表、不改 `data-model.md` 表清单、不用迁移 `015`**。§2.4.2 路线② 段与 §2.4.4 的「待拍板」问句一并作废 |
| 2 | 未触及重挂的具体行为 | **沿用原挂单价**，**不按新一日重算**；**不设 N 日上限**——每日顺延，直到成交或被新决策覆盖（用户未明示 N 日上限，按契约默认：不设上限、逐日顺延） | FR-063 的「作废、次日重挂」= 当日 `orders` 继续携带**同一条**计划、`price_cents` 不变；禁止按执行日行情重新定价 |
| 3 | B 类买单开盘即低于挂单价时按哪个价成交 | **按挂单价**（「成交价恒为挂单价」升为**无例外**铁律），**不按开盘价** | 落库 `trade.price_raw_cents` 恒等于挂单价；不得出现「开盘价成交」分支。§2.4.1 铁律 2 已据此改写 |
| 4 | 执行日停牌时挂单如何处置 | **顺延**（不作废、不按前一日收盘凑，等同未触及） | 停牌日不动 `orders` 的 `price_cents`、不落库；下一有 bar 交易日继续判。§2.4.5 已据此改写 |
| 5 | 若走路线 ②：表内判重键与「作废重挂」改状态还是插新行 | **不适用**（未选路线 ②，无线表、无表状态机） | 判重仍只有 §5.1 七元组一条；重挂不产生第二行 `trade` |

#### 2.4.7 执行与跨日承接（2026-12-15 W237 新增：入口、判定、承接、幂等、验收）

> **本节补的是 §2.4.1~§2.4.6 之外缺的那一段**：上面五小节定了「语义与判据」，但全仓没有任何命令承接「读上一交易日挂单计划 → 按 A/B 两类判成交 → 输出成交/未触及/顺延」。2026-12-15 实测三条：① `grep -rn "settle-orders\|settle_orders" stockgroup/ specs/ docs/` = **0 命中**；② `python -m stockgroup -h` 列 **14** 个子命令（`init/account/ingest/collect/ingest-hub/check/trader/settle-buys/screen/report/run/caliber-diff/bench/k1`），无一承接挂单执行；③ 实跑 `python -m stockgroup settle-orders right 2026-12-11` → `用法错误：argument <子命令>: invalid choice: 'settle-orders'`。本节把入口、判定、承接、幂等与验收写死。

##### 2.4.7.1 触发入口：新增顶层子命令 `settle-orders`

形态（实现单照此挂，**不许自创别名、不许塞进 `trader --commit`**）：

```
python -m stockgroup settle-orders <trader_id> <YYYY-MM-DD> [--db PATH] [--json] [--commit]
```

| 参数 | 必填 | 含义 |
|---|---|---|
| `<trader_id>` | 是 | `config.ACCOUNT_IDS` 三值之一（`stockgroup/config.py:92` = `("rightlong","leftlong","right")`），写法与 `cli/parser.py:203`、`:224` 一致（`choices=list(config.ACCOUNT_IDS)`） |
| `<YYYY-MM-DD>` | 是 | **执行日**（判成交的那一天），**不是挂单日**；两种书写格式按 `cli-contracts.md` 附录 A 由 `type=parse_date` 归一化 |
| `--db PATH` | 否 | 沿用 `_add_common_options`（`cli/parser.py:109`） |
| `--json` | 否 | 同上（`cli/parser.py:110`） |
| `--commit` | 否 | **缺省 `false`**：只判不写，库与 carry 文件一行都不写（§2.4.3 末段铁律） |

**为什么是独立子命令**（与 §2.3.1 的三条理由同构）：

1. **输入源不同**：`trader` 的输入是当日 `build_payload` 的返回 dict；本命令的输入是**磁盘上上一交易日的两份文件**（`trader_<id>_<prev>.json` 与 `orders_carry_<id>_<*.json>`）。塞进 `trader` 就得给 `run_trader` 加第二种输入形态。
2. **分层铁律不破**：读文件在 CLI 层；落库段（`account/settle.py` / `account/settle_buys.py`）仍只收 `list[dict]`，形参一个不加（§一）。
3. **`run` 不接**：§11.1 **P-2** 已拍板 `run` 不接 `--commit`、`pipeline/runner.py:697` 一行不改。本命令**同样不进 `run` 的八阶段编排**（`cli-contracts.md` 命令 9；2026-12-29 由七阶段增派生层生产/派生层灌库两步、同日 21:33 用户拍板移除邮件阶段，定为八阶段，本裁定不变）——否则等于绕道把落库接进 `run`，P-2 当场作废。

##### 2.4.7.2 上一交易日如何确定（**只许复用一处实现**）

**禁止用「执行日减一天」**——周一减一天是周日，那天没有行情，会把承接文件指向一个不存在的交易日。

**写死：复用 `stockgroup/cli/trader_run.py:663 def prev_trading_day(conn, as_of_text) -> str | None`**，其 SQL 为 `SELECT max(trade_date) FROM bar WHERE kind = 'daily' AND trade_date < ?`（`:685-688`）。**不许另写第二份**——同一语义若有两处实现，两处必然先后漂移（该函数 docstring `:666-673` 已写明「不按 code 过滤」，按 code 过滤会把停牌标的的日历算短）。

实测（2026-12-15，真库 `data/stockgroup.db`）：

```bash
$ python -c "import sqlite3;c=sqlite3.connect('data/stockgroup.db');print(c.execute(\"select max(trade_date) from bar where kind='daily' and trade_date < '2026-12-11'\").fetchone())"
('2026-12-10',)
```

返回 `None`（库里没有更早的行情）→ `DataMissingError`，退出码 **3**。

##### 2.4.7.3 输入：两个来源，缺一不可（但各自缺失的处置不同）

| # | 来源 | 路径 | 缺失时的行为 | 退出码 |
|---|---|---|---|---|
| 1 | 上一交易日的新挂单计划 | `data/outputs/<prev 紧凑>/trader_<trader_id>_<prev 紧凑>.json` 的 `orders` 数组（**10 键**，`cli/trader_view.py:146 def orders_payload` → `:163-177` 字典字面量逐字：`code, side, source, op_type, price_cents, exec_date, deferred, reason, close_reason, qty`；`qty` 为 W233 新增，docstring `:151-152` 原文「不破坏既有 9 键」） | **必须报错**：该日没有产出挂单计划，就没有可执行对象；**不许静默当空集退 0**（那会把「流水线某天没跑」伪装成「那天没有挂单」） | **3**（`data_missing`） |
| 2 | 历史未结的顺延计划 | `data/outputs/<d 紧凑>/orders_carry_<trader_id>_<d 紧凑>.json`，取 **`d <= prev` 中日期最大的一份** | **允许缺失**：视为空集，**但必须在回执里打一行 `carry_from=none`**（不许静默） | 不影响退出码 |

- 路径根一律 `config.OUTPUTS_DIR / <紧凑日期>`（`stockgroup/config.py:46 OUTPUTS_DIR = DATA_DIR / "outputs"`、`:78 DATE_FORMAT_COMPACT = "%Y%m%d"`），与 `pipeline/runner.py:127 out_dir = config.OUTPUTS_DIR / as_of_compact` 同一套。
- **`carry_from` 必须出现在回执里**（文本模式一行、`--json` 一个字段）：它记录实际读的是哪一天的 carry，`none` 表示没读到。**这是唯一能事后判定「顺延链有没有断」的证据**。
- `orders` 为空数组是**正常**：2026-12-15 实测 `data/outputs/20261211/` 三份 `trader_*_20261211.json` 的 `orders` 长度**均为 0**（三账户空仓、无离场决策），此时退 **0** 并打 `orders=0 carried=0`。

##### 2.4.7.4 判定（A/B 两类的唯一分派判据 = 复用 `is_settleable`）

**分派判据不许新写**：`stockgroup/account/settle.py:55 def is_settleable(order) -> bool` 的实现是 `price_cents is not None and deferred is False`（`:73-75`）。它恰好就是 **B 类**判定；其**补集即 A 类**。

| 类 | 判据（`order` 字段） | 执行日成交价 | 需要的行情列 | 停牌处置 |
|---|---|---|---|---|
| **A 市价** | `is_settleable(order) is False`（即 `price_cents is None` **或** `deferred is True`） | **执行日 `open_cents`** | `bar.open_cents` | 顺延 |
| **B 限价** | `is_settleable(order) is True` | **恒等于 `order["price_cents"]`（挂单价，无例外）** | 买：`bar.low_cents`；卖：`bar.high_cents` | 顺延 |

- **B 类买单：`low_cents <= price_cents` → 按挂单价成交**，即使开盘已低于挂单价也不改价（§2.4.6 #3、§2.4.1 铁律 2，**无例外**）。**不得**照抄乙的 `min(five_line, open_cents)`（`stockgroup/traders/base.py:325`）——那是乙的口径。
- **B 类卖单：`high_cents >= price_cents` → 按挂单价成交。**
- **A 类绝不用 high/low 判、绝无「未触及」**；**B 类绝不用 `open_cents` 成交**（§2.4.1 铁律 1，本条不重定义）。
- **停牌识别的具体写法（实现坑，必须照抄）**：`HubDataPort.bars(code, day, 1)`（`stockgroup/data/port_impl.py:373`）的查询条件是 `trade_date <= as_of`，**停牌日会返回更早的一根而不是空列表**（docstring `:378-380` 逐字「停牌日没有 K 线，所以末根的 `trade_date` 可能早于 `as_of`——**不许补空行**」）。所以**判停牌必须比末根的 `trade_date` 是否等于执行日**，不能拿「列表为空」当停牌。
- **停牌 → 顺延**（§2.4.6 #4）：不动 `price_cents`、不落库、不写任何表；该计划进 carry。

##### 2.4.7.5 落库：走既有两份实现，`settle.py` / `settle_buys.py` 一行不改

| 方向 | 落库入口 | 需要的输入形态 | 本命令只做两件事 |
|---|---|---|---|
| **卖出成交** | `stockgroup/account/settle.py:78 def settle_sells(conn, account, holdings, orders, trader, as_of, as_of_text, now_utc)`（经 `cli/trader_run.py:327 _commit_sells`） | `orders` 必须是**已定价**单（`is_settleable` 为真），否则被 `:185` 过滤掉 | ①把 A 类的 `price_cents` 填成执行日 `open_cents`、`deferred` 置 `False`；②其余原样传入 |
| **买入成交** | `stockgroup/account/settle_buys.py:697 def settle_buys(conn, account, plans, display_name, as_of_text, now_utc, quotes, commit)` | `plans` 必须是 `plan_buy` 的原样返回（§2.3.2 的键集 + 加仓四键） | ①按 `low_cents <= price_cents` 判触及；②把 `plan["trade_date"]` 置**执行日**，其余原样 |

**关键契约点（A 类必须先转成已定价单）**：`settle_sells` 的 `:185 if not is_settleable(order): continue` 会把 `price_cents=None` 的 A 类**直接过滤掉**。所以 A 类的「按开盘价成交」**必须在执行层先落成具体价格**再交过去——这一步不改 `settle.py` 一个字符，正是本命令存在的理由。**禁止**改 `is_settleable` 去兼容 A 类——那会同时放开 `trader --commit` 的写入范围，违反 §2.2。

**`trade_date` 取执行日**：`settle_sells` 内部 `trader.sell(...)` 的 `trade_date` 取传入的 `as_of`（`stockgroup/traders/base.py:533 "trade_date": as_of_text`），所以把**执行日**作为 `as_of` 传入，落库日期自然正确；`order["exec_date"]`（首次挂出日）**只作溯源、不参与落库**。

**B 类买单的形态缺口（如实登记，不许实现方自行补算）**：`orders_payload` 产出的 10 键里**没有** `plan_buy` 形态所需的 `name/cost_total_cents/fee_cents/tax_cents`（`qty` 有、但 `order["qty"]` 是离场语义的「卖多少股」，**不是买入股数**，不可挪用），而 `settle_buys` 要求 `plan_buy` 原样形态（§2.3.2 表，缺键即 `GateFailure`）。故写死：

- B 类买单的挂单单据**必须带 `plan` 子对象**（`plan_buy` 原样，含 `code/name/qty/price_cents/cost_total_cents/fee_cents/tax_cents/trade_date`），形态 = `{"code","side":"买入","price_cents","exec_date","deferred":false,"plan":{...}}`。
- `settle-orders` 收到买单 order **缺 `plan` 或 `plan` 缺键** → `GateFailure`（退出码 **2**）。**禁止**执行层按账户预算现算 `qty`、现算费率——那会把「挂单时已定数量与价格」偷换成「执行时按行情现算」，与 §2.4.6 #2「不按新一日重算」直接冲突。
- **现状事实（必须如实登记，不许写成已可用）**：全仓**没有任何代码产出 B 类买单挂单**。2026-12-15 实测 `grep -rn '"side": "买入"' stockgroup/ --include=*.py` = **0 命中**；`cli/trader_view.py` 里 `side` 字面量只有两处——`:133 str(row["side"])`（读历史成交行）与 `:166 "side": "卖出"`（`orders_payload` 写死卖出）。`orders_payload` 的入参是 `trader.apply_stops()` 的离场决策（`cli/trader_run.py:818`），**只产离场、不产买入**。故 **B 类分支当前无输入，属「为未来产出者预留」**；其验收必须自造挂单文件（见 §2.4.7.9 的 O-6/O-10）。

> **历史回填入口（2026-12-17 开发经理 W260 裁定）**：真库 `trade`/`holding`/`ratchet`/`stopcount` 四表从空账本回填到 2026-12-11 状态的唯一实现契约见 `ledger-backfill-contracts.md`（入口 `tools/backfill_ledger.py [--db PATH] [--json]`，一次性脚本、不新增子命令；哈希锁定 seed/golden、两阶段幂等、A-1~A-8 判据）。本文件仍管日常写入口径，不重复回填细节。裁定依据 `docs/决策/裁定_20261217_W260回填四项与条件监控单.md`：回填不落 `close_reason` 历史值（保持 NULL）、`ratchet` 只入 seed 12-04 快照不追 12-11、条件监控卖单不进 `orders`（另放 `monitors`，见 `trader-contracts.md` §2.9）。棘轮每日刷新与 `stopcount` 逐日累加登记为独立后续任务（W265 契约）。

##### 2.4.7.6 跨日承接（本节要补的核心缺口：未触及的计划怎么活到下一交易日）

**载体：独立文件，不与 `trader_<id>_<d>.json` 混写。**

```
data/outputs/<执行日紧凑>/orders_carry_<trader_id>_<执行日紧凑>.json
```

顶层是**对象**（不是数组；`trader_<id>` 的 `orders` 是数组，两者不同，读时别混）：

```json
{
  "trader_id": "right",
  "as_of": "2026-12-11",
  "carry_from": "2026-12-10",
  "orders": []
}
```

| 条目 | 写死的内容 |
|---|---|
| **谁写** | **只有 `settle-orders --commit` 写**。`trader` / `settle-buys` / `run` / `report` **一律不写**这个文件（写者唯一，才能事后判定谁改过） |
| **为什么独立** | `trader_<id>_<d>.json` 由 `pipeline/runner.py:871 def _write_trader_payload` 唯一写（`:892 target = out_dir / f"trader_{trader_id}_{as_of_compact}.json"`，紧随其后 `target.write_text(...)` **整份覆盖**）。若让 `settle-orders` 往里追写顺延单，就变成两个写者写同一文件，且结果取决于「先跑 `trader` 还是先跑 `settle-orders`」——顺序一变结果就变 |
| **`orders` 元素形态** | 与 `trader_<id>` 的 `orders` 元素**逐键同构**（10 键，不增不减）。**`exec_date` 保持首次挂出日不变**（它是溯源键，不是执行日）；重挂**不动 `price_cents`**（§2.4.6 #2，沿用原挂单价、不按新一日重算） |
| **累积还是增量** | **累积**：每次 `--commit` 写出的是「执行日结束后仍未结的全部计划」的完整集合（当日新未触及的 + 历史 carry 里仍未结的），**整份覆盖**；上一个 carry 文件不删（按日归档，历史可回溯） |
| **本日全部结清时** | 写一个 `"orders": []` 的文件（**照写**，不删文件）——「一个空 carry」与「没有 carry」是两件事：前者证明那天跑过并判完，后者只说明没读过 |
| **读取口径** | 下次执行时读 **`d <= prev` 中日期最大的一份**（不是硬编码 prev 当天）。prev 当天没有就往前找，并在回执打印实际取的 `carry_from`；一份都没有 → `carry_from=none` |

**与当日新决策冲突（同 `code` 同 `side`）时谁优先——写死：当日新决策优先，旧计划作废。**

| 情形 | 处置 | 理由 |
|---|---|---|
| 当日新 `orders` 与 carry 里存在**同 `code` 同 `side`** 的两条 | **保留当日新决策**，carry 那条**丢弃**（不判、不落库、不进新 carry），回执打一行 `superseded=<code>/<side>` | 新决策是当日信息作出的；旧计划的价格与理由都是历史值。反过来让旧计划否决新决策，等于「昨天的判断压过今天的判断」，且 §2.4.6 #2 的「不重算」会被误读成「旧计划永远赢」 |
| 同 `code` **不同 `side`** | **不冲突**，各自判各自 | 冲突维度是 `(code, side)`，不是 `code` |
| carry 内部同 `code` 同 `side` 出现**两条** | `GateFailure`（退出码 **2**） | 累积写保证一条计划一行；出现两行说明 carry 被外部改过或写入有 bug，不能替它选一条 |
| 承接计划指向的账户已不允许执行（持仓已不在 / T+1 未到 / 禁买期 / 满仓） | **不另立规则**，按既有校验处理：`sell()` 返回 `None` → `GateFailure`（`account/settle.py:251-254`）；买入由 `settle_buys` 自己的键校验与现金等式判 | §2.3/§五 已定，本命令不新增第二套判据 |

**不设 N 日上限**（§2.4.6 #2）：逐日顺延直到成交或被新决策覆盖。**禁止**实现成「顺延 5 日作废」——用户未给上限，契约默认即不设。

##### 2.4.7.7 幂等与重跑

- 判重仍只有 **§5.1 七元组** `(account_id, code, trade_date, side, qty, price_raw_cents, op_type)` 一条；命中即 `skip`，**打印一行 `skipped`，不许静默**（§5.2）。
- **同日重跑（带 `--commit`）**：已落库的成交被七元组拦下 → `skip`；carry 文件**整份重写为同一内容**（幂等，不追加）。回执里 `carried` 数必须与首次相同。
- **同日重跑（不带 `--commit`）**：零写入，carry 不写。此时回执里的数必须用未来式（`will_carry=`），**不许**用已完成式冒充（同 §2.4.3 末段）。
- 重跑不得产生第二行 `trade`（§2.4.4 已写死，本命令不破例）。

##### 2.4.7.8 跨日口径纪律与事务边界

- **口径变更日拒比**（§2.4.5，照抄不重定义）：`caliber` 表在**挂单日之后、执行日之前**存在任何一行（`effective_date > <prev> AND effective_date <= <执行日>`）→ **拒绝执行判定**，`GateFailure`，退出码 **2**，`message` 逐项点明变更的 `item` 与 `effective_date`。
  实测（2026-12-15，真库）该区间当前为空，故判据可跑：

  ```bash
  $ python -c "import sqlite3;c=sqlite3.connect('data/stockgroup.db');print(c.execute(\"select effective_date,item from caliber where effective_date > '2026-12-10' and effective_date <= '2026-12-11'\").fetchall())"
  []
  ```

- **事务边界**：`--commit` 时**先在一个事务里写库**（卖出走 `settle_sells` 自己的 `BEGIN IMMEDIATE`；买入走 `settle_buys` 的**逐笔独立事务**，P-6），**库提交成功后**再原子写 carry（先写 `*.tmp` 再 `os.replace`）。**carry 写失败不回滚库**：已提交的成交是真实成交，回滚它等于伪造账本；此时退 **2**，`message` 必须写明「库已落库 N 笔、carry 未写，需补写」并给出 carry 目标路径。
- `settle_sells` 一次一个事务（§4.1「一个账户一个事务」），`settle_buys` 逐笔一个事务（P-6）——两者语义不同，**本命令不统一它们**。

##### 2.4.7.9 验收判据 O-1~O-12（可执行命令 + 期望输出）

> 前置：真库副本（**不得**在 `data/stockgroup.db` 上跑 `--commit`；团队规范「测试与验证不得写真实的 `data/outputs/` 或 `data/collect/`」，故 `cp` 到 `tmp/` 再用 `--db` 指过去）。
> 变量：`PY="D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"`、`PYTHONPATH="vendor;."`。

**O-1（现状基线：入口不存在，实现前先跑）**

```bash
grep -rn "settle-orders\|settle_orders" stockgroup/ specs/ docs/ | wc -l   # 期望 0（实现前）
$PY -m stockgroup settle-orders right 2026-12-11                            # 期望「用法错误：…invalid choice: 'settle-orders'」
```

**O-2（命令已注册且 `-h` 可见）**

```bash
$PY -m stockgroup -h | grep -c "^    [a-z]"                   # 期望 17（W238 新增 ui/switches，原「期望 15（现 14，新增本条后 +1）」已过期；2026-12-15 W249 实测 17）
$PY -m stockgroup settle-orders -h | grep -c "commit"         # 期望 ≥ 1
```

**O-3（上一交易日取真交易日，不是减一天）**

```bash
$PY -m stockgroup settle-orders right 2026-12-11 --json | $PY -c "import json,sys;d=json.load(sys.stdin);print(d['prev_trading_day'])"   # 期望 2026-12-10
$PY -m stockgroup settle-orders right 2026-12-07 --json | $PY -c "import json,sys;d=json.load(sys.stdin);print(d['prev_trading_day'])"   # 期望 2026-12-04（周一链路）；自然日减一天会得 2026-12-06（周日、库里无行情），二者必须区分开
```

**O-4（只读模式零写入）**

```bash
cp data/stockgroup.db tmp/w237copy.db
SNAP='import sqlite3,sys;c=sqlite3.connect(sys.argv[1]);print([c.execute("select count(*) from "+t).fetchone()[0] for t in ("trade","holding","ratchet","stopcount")], c.execute("select sum(cash_cents) from account").fetchone()[0])'
$PY -c "$SNAP" tmp/w237copy.db > tmp/w237_before.txt           # 四表行数 + account.cash_cents 合计
$PY -m stockgroup settle-orders right 2026-12-11 --db tmp/w237copy.db
$PY -c "$SNAP" tmp/w237copy.db > tmp/w237_after.txt
diff tmp/w237_before.txt tmp/w237_after.txt && echo OK          # 期望 OK；且 data/outputs/20261211/ 下不新增 orders_carry_*
```

**O-5（A 类按执行日开盘价成交）**

造样本：`tmp/w237_prev.json` 里一条 A 类卖单（`price_cents=null`、`deferred=true`），执行日该票 `open_cents=1234`。
期望：`--commit` 后 `trade` 新增 1 行，`price_raw_cents=1234`、`trade_date=2026-12-11`、`side='卖出'`；`--json` 的 `filled[0].price_cents=1234`。

**O-6（B 类买单：开盘低于挂单价，仍按挂单价成交）**

样本：买单 `price_cents=1000`，执行日该票 `open_cents=950`、`low_cents=940`。
期望：`trade.price_raw_cents == 1000`（**不是 950、不是 940**）、`side='买入'`。

**O-7（B 类卖单：最高价触及即成交，临界两侧各测一次）**

样本：卖单 `price_cents=2000`，执行日 `high_cents=2000` → 期望**成交**；`high_cents=1999` → 期望**不成交**。

**O-8（停牌顺延：不作废、不改价）**

样本：某 code 执行日无 `bar` 行（末根 `trade_date` 早于执行日）。
期望：不落库、退 0；carry 里该条 `price_cents` **与原值逐字相等**；`--json` 的 `deferred` 数组长度为 1（**2026-12-15 开发经理裁定**：原写 `deferred_count=1` 与 `cli-contracts.md` §15.4 的 13 键形态冲突，该键不存在；以 §15.4 的 `deferred` 明细数组为判据面，不另增计数键）。

**O-9（未触及 → 重挂原价，且不设 N 日上限）**

样本：B 类买单 `price_cents=1000`，执行日 `low_cents=1001`（未触及）。
期望：carry 里该条 `price_cents` 仍为 `1000`；连续造 6 个交易日都未触及，第 7 日该条仍在 carry 里（**证明没有 N 日上限**）。

**O-10（B 类买单缺 `plan` 子对象 → 拒，2）**

样本：买单 order **不带** `plan` 键。
期望：退出码 **2**、`--json` 的 `code="gate_failure"`、`message` 点明缺 `plan`。**不许**退 0 静默跳过、**不许**现算 qty。

**O-11（口径变更日拒比 → 2）**

```bash
# 先在副本库里插一行 caliber（effective_date='2026-12-11'），再跑
$PY -m stockgroup settle-orders right 2026-12-11 --db tmp/w237copy.db --json; echo $?   # 期望 2
```
期望：`code="gate_failure"`、`message` 含该 `item` 与 `effective_date`；且**零写入**。

**O-12（换行符自查）**

```bash
grep -c $'\r' specs/001-stockgroup-pipeline/contracts/ledger-write-contracts.md specs/001-stockgroup-pipeline/contracts/cli-contracts.md
```
期望：全部 `0`（无匹配时退出码 1 属正常）。

**O 判据与 L/T 的分界**：O 判据只管「跨日执行与承接」，L-1~L-12（卖出侧、只读行为）与 T-1~T-10（买入侧）**一条都不改**。三者共同前置是建种子库；**L-11（全量 pytest 不退化）仍是总闸**，实现后必须重跑并按团队规范 E-02 同时报基线失败条数。

---

## 三、字段映射表（逐表逐列，来源写死）

### 3.1 `trade` —— 17 列，实测 `PRAGMA table_info` 顺序

| # | 列 | 约束 | 买入取什么 | 卖出取什么 |
|---|---|---|---|---|
| 1 | `account_id` | NOT NULL，FK→`account.id` | 计划 dict 的账户 | 同左 |
| 2 | `code` | NOT NULL | `plan["code"]` | `ExitDecision.code` |
| 3 | `name` | NOT NULL | `plan["name"]`（`buy.py` 已带） | **`ExitDecision` 没有 name** → 取 `holding.name`（`sell()` 返回体的 `name` 来自 `holding.name`） |
| 4 | `side` | NOT NULL，`CHECK IN ('买入','卖出')`（`003:41 ck_trade_side`） | `'买入'` | `'卖出'` |
| 5 | `qty` | NOT NULL，`CHECK (qty > 0)`（`003:45 ck_trade_qty`） | `plan["qty"]` | **恒等于 `holding.qty`（清仓）**。`ExitDecision`（`traders/types.py:60`）无 `qty` 字段 → `_plan_one`（`settle.py:235`）调 `trader.sell()` 不传 `qty`，取默认 `qty=SELL_ALL`（`traders/base.py:491`）→ `traders/base.py:516` `sell_qty = holding.qty if qty == SELL_ALL else min(qty, holding.qty)` 展开成全部持仓。部分卖出分支**当前无调用路径，为预留**，见下方说明 |
| 6 | `price_raw_cents` | NOT NULL | `plan["price_cents"]` | `ExitDecision.price_cents` |
| 7 | `cost_total_cents` | **可空**，买入必填 / 卖出必须 NULL | `plan["cost_total_cents"]` = `price_raw×qty + fee + tax`（`buy.py:154`） | **NULL** |
| 8 | `net_proceeds_cents` | **可空**，卖出必填 / 买入必须 NULL | **NULL** | `price_raw×qty − fee − tax`（`base.py:528`） |
| 9 | `fee_cents` | NOT NULL | `plan["fee_cents"]` | `sell()` 的 `fee_cents` |
| 10 | `tax_cents` | NOT NULL | `plan["tax_cents"]`（恒 0，`buy.py:119`） | `sell()` 的 `tax_cents` |
| 11 | `trade_date` | NOT NULL | `plan["trade_date"]` | `ExitDecision.exec_date` |
| 12 | `op_type` | NOT NULL，`CHECK IN ('买入','止盈','止损')`（`003:43 ck_trade_op_type`） | `'买入'` | `ExitDecision.op_type` |
| 13 | `reason` | NOT NULL，自由中文 | 计划理由 | `ExitDecision.reason`（如 `"止损价 连续 3 个交易日收盘低于线"`） |
| 14 | `created_at` | NOT NULL，UTC TEXT | `now_utc_text()`（`pipeline/progress.py:101`，全仓唯一取时钟处） | 同左 |
| 15 | `updated_at` | NOT NULL | 同上（新建行两列相等） | 同左 |
| 16 | `close_reason` | **可空**，006 加列 | **必须 NULL** | `ExitDecision.close_reason`；真正止盈时该值为 None → 留 NULL |

**`close_reason` 取值**：仅 `'主动止损'` / `'吊灯离场'` / `'ST强制'` / `'退市强制'` / `'逻辑失效'`（`account/models.py:50-59` + 006 的 CHECK）。程序路径**只许产出前两个**（`'逻辑失效'` 仅留人工补录，`data-model.md:206` 与 `trader-contracts.md:578`）。`CHECK` 无名，断言按错误文本 `CHECK constraint failed: close_reason IS NULL OR close_reason IN (...)`，**不许按约束名**。

**部分卖出（`_partial_holding`）当前无调用路径，为预留**：部分卖出的唯一实现是 `_partial_holding`（`account/settle.py:441`），它只在 `_shrink_holding` 里被调（`settle.py:437`），而入参 `sell_qty` 来自 `plan["qty"]`。`plan` 一律由 `trader.sell()` 造（`settle.py:235`），该调用**不传 `qty`**，故 `sell_qty` 恒等于持仓股数，`settle.py:430` 的 `if sell_qty == old_qty` 恒成立、直接走删除行分支并 `return True`。**结论：从 CLI 走不到 `_partial_holding`**（全仓实测见 §5.3 第（3）小节第三行 `delete   holding` 与 `update` 行的对比）。代码保留、`docstring`（`settle.py:457-460`）已注明「本函数在 CLI 上走不到 / 为部分卖出预留」，由 `tests/unit/test_settle_sells.py:407` 直接调函数覆盖。**实现方不得为「让分支可测」而去改 `ExitDecision` 加 `qty` 或改 `sell()` 默认值**——那会改变全仓语义，须先拍板。

### 3.2 `holding` —— 12 列，唯一索引 `uk_holding_code_account_id(code, account_id)`（`003:87`）

| 列 | 首批买入 | 加仓合并 | 卖出未清仓 | 卖出已清仓 |
|---|---|---|---|---|
| `code` / `account_id` | 计划 | 不变（冲突键） | 不变 | — |
| `name` | 计划 | 不变 | 不变 | — |
| `qty` | `plan["qty"]` | `plan["qty_new"]` | `旧 qty − 卖出 qty` | **DELETE 该行** |
| `cost_total_cents` | `plan["cost_total_cents"]` | `plan["cost_total_new_cents"]` | `旧 cost_total − 本次扣减`（部分卖出支） | **扣减 = 剩余 cost_total 全额，成本随行删除归零**（清仓支） |
| `cost_px_cents` | `ROUND_HALF_UP(cost_total/qty)` | `plan["cost_px_new_cents"]`（`addposition.py:127` 已算） | `ROUND_HALF_UP(剩余 cost_total / 剩余 qty)`（`settle.py:484-488`） | — |
| `stop_price_cents` | `买入日 close − 2×ATR14`（`rightlong.py:266`） | **不动**（`trader-contracts.md:518` 加仓不上调止损） | 不动 | — |
| `buy_date` | 买入日 | **保持首次建仓日**（同上） | 不动 | — |
| `neckline_cents` | **按账户分流，不许统一取 `Candidate.structure_cents`**（见 §2.3.3(2a) 的三账户表）：右交 = `structure_cents`（颈线）；右长 = **`Candidate.neckline_cents`（MA60，2026-12-31 裁定 #4）**；左长 = **`Candidate.neckline_cents`**（新字段，算法见 §2.3.3(2a-左长)） | 不动 | 不动 | — |
| `created_at` / `updated_at` | `now_utc_text()` | 只改 `updated_at` | 只改 `updated_at` | — |

**卖出成本扣减分两支（实测钉死；分派点 `settle.py:430` 的 `if sell_qty == old_qty`）**：开关是「卖出股数是否等于全部持仓」，**不是** `plan` 里的某个标志位。`old_qty` 取自 `holding.qty`（`settle.py:421-424`），`sell_qty` 取自 `plan["qty"]`（`settle.py:425`），越界或非正先抛 `GateFailure`（`settle.py:426-429`）。

| 支 | 分派条件 | 扣减额 | `holding` 行去向 | 回执 `action` | 依据 |
|---|---|---|---|---|---|
| **清仓支** | `sell_qty == old_qty` | **`deduct = cost_total_cents`，即该持仓剩余成本全额**；剩余成本随之归零 | `DELETE FROM holding` 整行删除 | `delete` | `settle.py:430-436` |
| **部分卖出支** | `0 < sell_qty < old_qty` | `deduct = ROUND_HALF_UP(cost_px × sell_qty)`，其中 `cost_px` **取已存列 `holding.cost_px_cents`（`settle.py:477-481`），不每次现算**；它与 `ROUND_HALF_UP(cost_total_cents / old_qty)` 相等**靠不变式**（`holding.cost_px_cents ≡ ROUND_HALF_UP(cost_total_cents / qty)`）保证，**实现方不得改成现算**（会与落库列的取整路径叠加成二次取整）。实测 `seed_20261204` 的 6 条 `holding` 全部满足该不变式、**0 条不符** | `UPDATE qty / cost_total_cents / cost_px_cents` | `update` | `settle.py:441-495` |

**清仓支必须全额扣，不许「单价 × 股数」**：清仓走 `DELETE`，持仓行整行消失、剩余成本必然归零，扣减必须与剩余成本等额；若仍按单价乘股数，`cost_px` 的取整残值会蒸发成虚假盈利。实测（`002155` 湖南黄金，`old_qty=3500`、`cost_total_cents=5801240`，见 `tests/fixtures/seed_20261204.sql:117`）：整数分单价 `ROUND_HALF_UP(5801240/3500)=1657`，`1657×3500=5799500`，**1740 分残值被丢掉**，等于凭空多出 17.40 元已实现盈利。

**部分卖出支用「整数分单价再乘股数」，不用比例直算**：`_CENT_STEP = Decimal(1)`（`settle.py:47`）规定单价取整到**整数分**，与 `holding.cost_px_cents` 的存储刻度同精度；比例直算数学上更精确，但与 `settle._partial_holding` 的实际写入**分叉**，会让重放侧（`account/ledger.py:180 replay_realized_cents`）与落库侧（`settle.py:389 _shrink_holding`）在部分卖出后产生永久差额。实测分叉（同一持仓 `cost_total_cents=5801240`、`old_qty=3500`）：

| 卖出股数 | 整数分单价（实现口径） | 比例直算 | 分叉 |
|---|---|---|---|
| 1000 | 1657000 | 1657497 | **−497** |
| 500 | 828500 | 828749 | **−249** |
| 1700 | 2816900 | 2817745 | **−845** |

**全量重放五种写法实测（`seed_20261204` leftlong，截止 2026-12-04）**：

| 写法 | 已实现盈亏（分） | 与 golden `-2425779` | 备注 |
|---|---|---|---|
| 清仓全额扣 + 部分整数分单价（**本契约口径 = 现行实现**） | **−2425779** | **全等** | `ledger.sell_cost_deduction:135` 与 `settle._shrink_holding:389` 同此 |
| 全按比例 `cost_total × sell_qty / held_qty` 直算 | −2425779 | 全等 | **只在「卖出全是清仓」时成立**；该 seed 恰好如此，部分卖出必然分叉（上表） |
| 单价取整到整数分 × 股数（清仓也这么算） | −2425336 | 差 **443** | 残值蒸发 |
| 单价先取整到「两位小数元」再乘股数 —— **四舍五入** | −2425336 | 差 **443** | 与本表第 3 行同值：本 seed 7 笔的元两位四舍五入恰与整数分四舍五入同结果 |
| 单价先取整到「两位小数元」再乘股数 —— **截断（ROUND_DOWN）** | −2414136 | 差 **11643** | 偏差放大。**注意：−2414136 只有截断才复现**，元两位四舍五入得的是 −2425336 |

五法剩余成本同为 `17493046`、浮盈同为 `387854`——**清仓支不参与剩余成本计算，故不影响后两项，只影响已实现盈亏**。这也是「扣减口径必须写死」的原因：改口径只会让已实现盈亏偏移，不会让剩余成本报警。

**判据（W202 可直接跑）**：

```bash
PYTHONPATH="vendor;." "$PY" - <<'PY'
from decimal import Decimal, ROUND_HALF_UP
from stockgroup.account import ledger
assert ledger.sell_cost_deduction(3500, 5801240, 3500) == 5801240, "清仓必须全额扣"
assert ledger.sell_cost_deduction(3500, 5801240, 1000) == 1657000, "部分卖出=整数分单价×股数"
px = (Decimal(5801240) / Decimal(3500)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
assert px == 1657, "单价取整到整数分"
assert 1657 * 3500 == 5799500 and 5801240 - 5799500 == 1740, "清仓误用单价丢 1740 分残值"
ratio = int((Decimal(5801240) * Decimal(1000) / Decimal(3500)).quantize(Decimal(1)))
assert ratio == 1657497 and 1657000 - ratio == -497, "比例直算分叉 -497 分"
print("OK 6 条断言全过")
PY
```

期望输出：`OK 6 条断言全过`，退出码 `0`；任一条为 `AssertionError` 即实现走偏。

> **改一侧必须同时改另一侧**：落库侧 `settle.py:430-436`（清仓）/ `settle.py:441-495`（部分）与重放侧 `account/ledger.py:135 sell_cost_deduction` 是对同一口径的两份实现，任何一支改算法都要两侧同改，否则 L-8 的已实现盈亏会与写入的 `holding.cost_total_cents` 长期不一致。

### 3.3 `ratchet` —— 8 列，唯一索引 `uk_ratchet_code_account_id`（`003:112`）

| 列 | 首次买入（INSERT） | 每日更新（UPDATE） | 清仓 |
|---|---|---|---|
| `code` / `account_id` | 计划 | 匹配键 | **DELETE 该行** |
| `peak_close_cents` | 买入日 `close_cents` | 见 §六 | — |
| `peak_date` | 买入日 | 见 §六 | — |
| `chandelier_cents` | `peak_close − 3×ATR14`（`account/ratchet.py:60`） | 见 §六 | — |
| `created_at` / `updated_at` | `now_utc_text()` | 只改 `updated_at` | — |

### 3.4 `stopcount` —— 8 列，唯一索引 `uk_stopcount_code_account_id_line_type`（`003:141`）

每持仓**固定三行**（`LINE_TYPES`，`account/models.py:43` = `'止损价'/'颈线'/'吊灯'`），`line_type` 有命名 CHECK `ck_stopcount_line_type`（可用名字断言）。

| 列 | 首批买入 | 每日重判 |
|---|---|---|
| `below_days` | 0 | 当日实际连续跌破根数 |
| `last_date` | 买入日 | 判定日 |
| `created_at` / `updated_at` | `now_utc_text()` | 只改 `updated_at` |

**`stopcount` 是只写不读的簿记表（实测，极易写成错判据）**：`_pending_stop_line`（`base.py:371`）从 `reversed(bars)` 现数连续根数、与 `config.STOP_CONFIRM_DAYS`（`config.py:121`，值为 3）比，**唯一数据源是 `bar`**。实测把 seed 的 18 行 `stopcount` **整表 DELETE 后**再跑 `trader rightlong 2026-12-04`，`orders` 仍为 `[]`（前后一致）。故 `below_days` 是判定结果的落库留痕，**不是判定输入**；任何测试都**不得**断言「改 stopcount 会改变离场结论」。

### 3.5 `account.cash_cents`

见 §七。非本契约主表，但因 UI 直读该列（`ui/sources.py:104`、`ui/render.py:575/580`）必须一并交代。

---

## 四、事务边界

### 4.1 一次 `--commit` = 一个 `BEGIN IMMEDIATE`

```python
with db.transaction(conn):    # db.py:108 的 @contextmanager，内部 :127 执行 BEGIN IMMEDIATE
    ...写 trade → holding → ratchet → stopcount → account...
```

- **必须用 `db.transaction(conn)`**，不许写 `conn.transaction()`（`sqlite3.Connection` 没有这方法；本轮实测曾踩 `AttributeError: 'sqlite3.Connection' object has no attribute 'transaction'`）。
- **不许再手写 `BEGIN` / `BEGIN IMMEDIATE`**：`db.connect` 已置 `isolation_level = None`（`db.py:97`），`db.transaction` 独占事务控制权，手写会撞 `cannot start a transaction within a transaction`。
- **写入顺序固定**：`trade`（父） → `holding` → `ratchet` → `stopcount` → `account`。前四表都有 `FK(account_id) → account.id`，账户行在 `002` 迁移里已由 `INSERT OR IGNORE` 建好，无需本契约创建。
- **一个账户一个事务**：三账户必须三个独立事务，不许把三个交易员塞进一个事务——任一账户异常会回滚掉另两个账户的正确写入。

### 4.2 失败即整笔回滚

`db.transaction` 在异常时整体 rollback 并原样抛（`db.py:108` docstring）。落库段**不许**吞异常、不许 `try/except: pass`、不许「部分成功继续」。异常经 `cli.main()`（`cli/__init__.py`）翻成退出码：

| 异常 | 退出码 | 触发场景 |
|---|---|---|
| `GateFailure` | **2** | 主动门禁（如「卖出股数超过持仓」`settle.py:427`、四等式不平），由本模块**显式 raise** |
| `DataMissingError` | **3** | 库文件不存在（`trader_run.py:80`） |
| `UsageError` | **1** | 参数错（含「`--commit` 与只读意图冲突」） |
| `sqlite3.IntegrityError` | **1（未捕获）** | **CHECK / FK / NOT NULL 违反实测落到 1，不是 2**。`IntegrityError` 不继承 `GateFailure`，`cli.main()` 无兜底 `except`，traceback 直接打到 stderr。这是**已知缺口**，见 §十二 与 L-5 |

### 4.3 `PRAGMA foreign_keys = ON` 的位置

**不在事务内设**。`db.connect` 已统一开启（`db.py:100`），且该 PRAGMA **在事务内设置无效**。落库代码不得重复设置，也不得关掉。实测佐证：写入 `account_id` 不存在的账户时，抛 `IntegrityError: FOREIGN KEY constraint failed`（正是该 PRAGMA 生效的证据）。

---

## 五、幂等语义（最易出事）

### 5.1 判重键（写死）

```
(account_id, code, trade_date, side, qty, price_raw_cents, op_type)
```

七元组。**必须含 `qty` 与 `price_raw_cents`**：实测 seed 里 24 行 trade 中，**同日同票同向多笔真实存在**——`rightlong` 的 `600036` 在 `2026-10-20` 有 2 笔买入、`600941` 同日有 2 笔买入。若用 `(account_id, code, trade_date, side)` 判重，会把两笔真实成交并成一笔。

### 5.2 行为：跳过（skip），不是拒绝、不是产生两行

| 方案 | 为什么不选 |
|---|---|
| 拒绝（报错退出） | 重跑一次全流水线就整批失败，且「已落过」与「数据错了」在退出码上无法区分 |
| 产生两行（当前 DB 行为） | 实测 `trade` 表**零唯一约束**（`PRAGMA index_list(trade)` 只有两条 unique=0 的普通索引），同一 SQL commit 两次**真的产生两行**（增量 2）。重复行会让 `cash_as_of`（`trader_run.py:296`）把同一笔买入扣两次现金，8 字段对账立刻崩 |
| **跳过（选定）** | 幂等重跑安全；且必须**打印一行 `skipped`** 留证据，不静默 |

### 5.3 输出形态（回执 4 键 / `action` 4 值，逐字照抄）

回执有两种形态，**同源同构**：同一个 dict 同时供文本打印与 JSON 输出——`line` 供文本模式 `print()`，`table`/`action`/`key` 供 JSON。

**（1）JSON：`"committed"` 数组，每元素固定 4 个键**

`--json --commit` 时，在与 `build_payload` 同级的顶层加 `"committed"` 数组，**不改动已有 16 个键**。每元素：

| 键 | 类型 | 含义 |
|---|---|---|
| `table` | str | 被写的表：`trade` / `holding` / `ratchet` / `stopcount` |
| `action` | str | 动作，**4 个取值**，见下表；不是两值 |
| `key` | str | 人读的键文本，不含动作前缀。`trade` 为 §5.1 七元组的人读式（`rightlong 600036 2026-12-04 卖出 1500 股 @4090`）；`holding`/`ratchet`/`stopcount` 为 `f"{account_id} {code}"` |
| `line` | str | 打印用的一整行中文；文本模式逐条 `print(item["line"])`。**删不掉**——文本回执全靠它 |

**（2）`action` 的 4 个取值与触发条件**

| `action` | 触发条件 | 产出函数 |
|---|---|---|
| `insert` | `trade` 新写一行（七元组未命中） | `_insert_result`（`account/settle.py:584`） |
| `skip` | 七元组命中已存在，本笔不写。两种来源：落库前发现此前已落过（`_settled_plan`，`settle.py:249`）；或事务内 `_trade_exists` 命中 | `_skip_result`（`settle.py:606`） |
| `delete` | **清仓删行**，三处：`holding` 删持仓行（`settle.py:431-435`：`DELETE FROM holding` 语句在 `:431-434`，`action=delete` 的回执由 `:435` 追加）；`ratchet`、`stopcount` 删该票防线行（`_drop_line`，`settle.py:499`）。后两者**只在清仓时调用**——还有余股时这两表的行依然有效 | `_line_result`（`settle.py:628`）/ `_drop_line` |
| `update` | **部分卖出减仓**：改 `holding` 行的 `qty` / `cost_total_cents` / `cost_px_cents`（`_partial_holding` 定义在 `settle.py:441`，回执在 `settle.py:495`） | `_line_result` |

**限定关系**：`trade` 只会产出 `insert` 与 `skip`；`delete` / `update` 只作用于 `holding` / `ratchet` / `stopcount`。

**（3）文本行：四类各一例（本机实测输出，逐字照抄，含中文标点）**

```
inserted  trade  rightlong 600036 2026-12-04 卖出 1500 股 @4090 已写入
skipped  trade  rightlong 600036 2026-12-04 卖出 1500 股 @4090 已存在，未重复写入
delete   holding     rightlong 600036 清仓，删除持仓行
deleted  ratchet     rightlong 600036 清仓行已删除
deleted  stopcount   rightlong 600036 清仓行已删除
update   holding     rightlong 600036 减仓，余 1000 股
```

说明：

- 第一、二行是 `trade`（`_insert_result` / `_skip_result`，文案为字面量，`action` 后 2 空格、`trade` 后 2 空格）。
- 第三行是清仓时 `holding` 的 `delete`；第四、五行是同一笔清仓连带的 `ratchet` / `stopcount` 删除（各一行，`key` 同为 `rightlong 600036`）。
- 第六行是部分卖出的 `update`（**当前无 CLI 调用路径，仅单测可达**，原因为 `ExitDecision` 不带 `qty`，见 §3.1 末段「部分卖出当前无调用路径」）。
- `delete`/`deleted` 两词同时存在不是笔误：`action` 值是 `delete`（压 9 列），`line` 里的动词是 `deleted`，由 `_line_result` 直接铺 `f"{action:<9}{table:<10}  {key} {note}"` 得出。
- **列对齐不统一，不要按列断言**：`_line_result` 的行 `key` 从第 **21** 列起（`action:<9` + `table:<10` + 2 空格）；`trade` 的 `inserted` 行从第 **17** 列起、`skipped` 行从第 **16** 列起（这两句是字面量，没有补空格）。这是实现现状，判据里只断言动作词与 `key` 文本，不断言列位。

### 5.4 已知残余风险（如实登记，不许静默）

七元组判重无法区分「重跑」与「同价同量的两笔真实分笔成交」。当前数据里未出现（seed 24 行重复组 0），但理论上存在（如同一价位分两次 500 股买入）。**处置**：默认按 skip 处理并打印 `skipped`；需要真实重放同价同量时由调用方显式加逃生旗标——**旗标名与是否立项仍待拍板（见 §十一 11.2 P-3）**，本契约不擅自发明 CLI 参数。

---

## 六、ratchet 唯一合法 UPDATE（照抄，不许改写）

```sql
-- 只在创出更高峰时更新；未创新高绝不下移，这是棘轮的定义
UPDATE ratchet
   SET peak_close_cents = :peak_cents,
       chandelier_cents = :chand_cents,
       peak_date        = :peak_date,
       updated_at       = :now_utc
 WHERE code = :code
   AND account_id = :acct
   AND peak_close_cents < :peak_cents;   -- 不加这个条件，棘轮就会被下移，等于没有棘轮
```

该语句在代码里已有唯一副本 `RATCHET_UPDATE_SQL`（`account/ratchet.py:31`），**落库段必须复用该常量，不许再写一份字符串字面量**。

**实测语义（可复现，用 seed 的 `600036`/`rightlong`）**：初值 4400 → 传 5400 更新成功 → 再传 4400 **不变**（仍 5400）。`peak_close_cents < :peak_cents` 条件确实防下移（若去掉该条件，第二步会把峰值压回 4400）。

**不得做的三件事**：①不许用 `MAX(peak_close_cents, :peak)` 改写（SQLite 对 NULL 与类型宽容，且会掩盖并发）；②不许在无新高时也 `UPDATE ... updated_at`（会造成「每天都有更新」的假象）；③不许 `INSERT OR REPLACE`（会重置 `created_at`，且绕开只上不下条件）。

**`live` 判定**（`data-model.md:257`）：`chandelier_cents > cost_px_cents` 才算有效防线。落库段不负责该判定，只负责存值。

---

## 七、`account.cash_cents` 的同步口径

**问题**：生产代码 `grep -rn "UPDATE account" stockgroup/ --include=*.py` **零命中**。现金的唯一计算口径是 `cash_as_of`（`trader_run.py:296`：本金 + Σ`cost_total` − Σ`net_proceeds`），而 `account.cash_cents` 只被 UI 直读（`ui/sources.py:104`、`ui/render.py:575/580`）。

**结论（本契约取甲）**：`--commit` 必须在**同一事务内**用重放结果回写现金：

```sql
UPDATE account
   SET cash_cents = :cash_after,
       updated_at = :now_utc
 WHERE id = :account_id;
```

其中 `:cash_after` 必须由 `ledger.cash_after_trades(principal, buys, sells)` 计算（`account/ledger.py:54`，与 `trader_run.cash_as_of` 同口径），**不许**用「旧 cash_cents ± 本笔」增量算（一旦历史有缺口，增量法会把错累积下去）。

**语义澄清（必须写进实现注释）**：`account.cash_cents` 仍是**派生量**，权威源是 trade 流水；任何人重放任一日都会覆盖它。写它只是为了让 UI（`render.py:601` 与 `:699` 显示该列）与交易员读到的现金一致。

**没取乙方案的原因**：改「account 只读、UI 改走重放」需要改 `ui/sources.py:104` 与 `ui/render.py:575/580` 三处，属另一张单，不在本契约射程内。

---

## 八、`--commit` 的防误语义

| 项 | 规定 |
|---|---|
| 缺省值 | **`False`**。不加 `--commit` 时行为与今天完全一致（`cli-contracts.md:215`「只读复盘」），**一行都不写** |
| 与 `--json` 并存 | 允许。JSON 结构 = 现有 16 键 + `"committed"` 数组（§5.3）。`--commit` 不影响 `--json` 的字段计算，只追加落库回执 |
| 二次确认 | **不做**交互确认。理由：本命令跑在无人值守流水线（`runner.py:697 _stage_traders`），交互确认会让 `run` 阶段阻塞。防误靠「缺省 false」+「只落已定价决策」两条 |
| `--commit` 是否进流水线 | **不进（P-2 已拍板，2026-12-13）**：`run` 阶段不传 `--commit`，卖出与买入落库都只能手动执行。`pipeline/runner.py:697 _stage_traders` 一行不改，见 §十一 11.1 P-2 |
| 只读保证的判据 | 见 L-2 |

---

## 九、可验收判据 L-1 ~ L-12

> 全部命令以 `D:\AI文档\软件开发` 为工作目录。`PY` = `D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe`（3.12）。种子库用 `tests/fixtures/seed_20261204.sql` 重建，重建脚本见 L-0。

**L-0（前置，重建种子库）**

```bash
PY="D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"
"$PY" -c "
import sys, pathlib; sys.path.insert(0,'.')
from stockgroup.data import db; from stockgroup import config
p=pathlib.Path('tmp/ledgerchk/l.db'); p.parent.mkdir(parents=True, exist_ok=True)
if p.exists(): p.unlink()
c=db.connect(str(p)); db.apply_migrations(c, config.MIGRATIONS_DIR)
c.executescript(pathlib.Path('tests/fixtures/seed_20261204.sql').read_text(encoding='utf-8')); c.commit(); c.close()
print('built')"
```

期望：输出 `built`。重建后五表行数实测应为 `account 3 / trade 24 / holding 6 / ratchet 6 / stopcount 18`（`bar` 7）。

**L-1（`--commit` 存在且缺省 false）**

```bash
PYTHONPATH=vendor "$PY" -m stockgroup trader --help
```

期望：usage 行含 `[--commit]`，选项说明含「默认 false」。**2026-12-13 实测已通过**：

```
usage: python -m stockgroup trader [-h] [--commit] [--db PATH] [--json]
                                   <trader_id> <YYYY-MM-DD>
  --commit      把当日已定价的卖出决策落库（写 trade/holding/ratchet/stopcount 与现金）；默认 false
```

`grep -c -- "--commit"` → `2`。**原基线（2026-12-12）**当时无该参数、`grep -c` → `0`，W192 实现后已补齐。

**L-2（不带 `--commit` 时零写入）**

```bash
# 先取四表行数 + 现金基线
"$PY" -c "
import sqlite3
c=sqlite3.connect('tmp/ledgerchk/l.db')
print([c.execute(f'SELECT count(*) FROM {t}').fetchone()[0] for t in ('trade','holding','ratchet','stopcount')],
      c.execute('SELECT cash_cents FROM account WHERE id=\'rightlong\'').fetchone()[0])"
PYTHONPATH=vendor "$PY" -m stockgroup trader rightlong 2026-12-04 --db tmp/ledgerchk/l.db > /dev/null
# 再取一次，必须与基线逐项相等
```

期望：两次输出完全相同，形如 `[24, 6, 6, 18] 926527`。退出码 0。

**L-3（一次卖出落 trade 恰好一行，列映射符合 §3.1）**

构造一条已定价卖出决策（强制清仓或乙线，`deferred=False`），`--commit` 后：

```bash
"$PY" -c "
import sqlite3
c=sqlite3.connect('tmp/ledgerchk/l.db')
r=c.execute('SELECT side,qty,price_raw_cents,cost_total_cents,net_proceeds_cents,fee_cents,tax_cents,op_type,close_reason FROM trade ORDER BY id DESC LIMIT 1').fetchone()
print(r)
print('恒等式', r[2]*r[1]-r[5]-r[6] == r[4])"
```

期望：`side='卖出'`；`cost_total_cents is None`；`net_proceeds_cents == price_raw_cents×qty − fee_cents − tax_cents`，打印 `恒等式 True`。**注意**：该恒等式**只对 `--commit` 新写的行成立**，seed 里 7 笔卖出实测命中 **0/7**（seed 存的是净得单价，见 §十），**不得拿 seed 判 L-3**。

**L-4（幂等：同一计划 commit 两次只落一行）**

⚠️ **原判据写错，已按 2026-12-13 实测更正**：原期望「第二次 stdout 含一行 `skipped`」在两处都不成立——
① 必须先补丁行情才会产生本次卖出决策（种子原样 `orders == []`，见 §5.3 关联说明）；
② 更关键：**清仓后 `holding` 行已被删，`orders` 由 `apply_stops(holdings, ...)`（`trader_run.py:564`）从**在手持仓**产出，持仓没了决策自然消失，第二次 `orders == []`、回执为空**——幂等防线根本没被触发。实测：第二次 `grep -cE "^skipped"` → `0`。

判据须分两段，**分别验「重跑」与「skip 分支」**：

**(a) 重跑一次仍只有一行**（验「不产生第二行」，不验文案）：

```bash
PYTHONPATH=vendor "$PY" -m stockgroup trader rightlong 2026-12-04 --db tmp/ledgerchk/l.db --commit   # 第一次：24→25
PYTHONPATH=vendor "$PY" -m stockgroup trader rightlong 2026-12-04 --db tmp/ledgerchk/l.db --commit   # 第二次
"$PY" -c "import sqlite3;print(sqlite3.connect('tmp/ledgerchk/l.db').execute('SELECT count(*) FROM trade').fetchone()[0])"
```

期望：第一次 stdout 含 `inserted  trade  ...已写入`，`trade` 24→25；第二次**仍 25**（**不要求**出现 `skipped`，原因见上）。两次退出码均 0。

**(b) `skip` 分支可达性**（这才是验 §5.1/§5.2 的那一条）：要让「持仓行还在」且「成交行已存在」同时成立，只能**人工预插一条与将产出计划同七元组的成交行**：

```bash
"$PY" -c "
import sqlite3
c=sqlite3.connect('tmp/ledgerchk/s.db')
c.execute('''INSERT INTO trade(account_id,code,name,side,qty,price_raw_cents,cost_total_cents,
  net_proceeds_cents,fee_cents,tax_cents,trade_date,op_type,reason,created_at,updated_at,close_reason)
  VALUES('rightlong','600036','招商银行','卖出',1500,4090,NULL,6130091,1841,3068,'2026-12-04','止损','人工构造','2026-12-12 00:00:00','2026-12-12 00:00:00','主动止损')''')
c.commit(); print('trade 行数', c.execute('SELECT count(*) FROM trade').fetchone()[0])"
PYTHONPATH=vendor "$PY" -m stockgroup trader rightlong 2026-12-04 --commit --db tmp/ledgerchk/s.db | grep -E "^skipped"
"$PY" -c "import sqlite3;print('trade 行数（应仍 25）', sqlite3.connect('tmp/ledgerchk/s.db').execute('SELECT count(*) FROM trade').fetchone()[0])"
```

期望：预插后 `trade` = **25**；`--commit` 打印 **`skipped  trade  rightlong 600036 2026-12-04 卖出 1500 股 @4090 已存在，未重复写入`**；`trade` 仍 **25**；退出码 0。

**实现方注意**：**不许为了「让第二次 CLI 能打印 skipped」去改 `orders` 的产出源**（例如改成从历史决策重放）。`orders` 只描述**当日在持**的离场计划，清仓后无计划是正确语义；`skip` 的真实价值在于覆盖「上一次提交中途失败/同日另一入口重复提交」这类场景，不靠单纯重跑触发。

**L-5（事务原子：中途违约整笔回滚）**

⚠️ **原判据写错，已按 2026-12-13 实测更正**：原文写「`EXIT=2`；stderr 含 `门禁失败：` 前缀」——**实测不成立**。CHECK / 触发器违约抛的是 `sqlite3.IntegrityError`，它**不是** `stockgroup.errors.GateFailure` 的子类（实测 `issubclass(sqlite3.IntegrityError, GateFailure)` → `False`，MRO 为 `IntegrityError → DatabaseError → Error → Exception`），而 `cli.main()`（`cli/__init__.py:74-102`）只捕获 `UsageError` / `MigrationError` / `GateFailure` / `DataMissingError` / `NotImplementedError`，**没有兜底 `except Exception`**。故真实行为是：**未捕获异常 → 退出码 1 + 完整 traceback 打 stderr**。

下面这版判据是**真跑过**的（用 SQLite 触发器注入，比造非法 `close_reason` 更贴近「写到一半失败」）：

```bash
"$PY" -c "
import sqlite3
c=sqlite3.connect('tmp/ledgerchk/r.db')
c.execute('''CREATE TRIGGER t_fail BEFORE INSERT ON trade
  BEGIN SELECT RAISE(ABORT,'注入违约：强行中断落库'); END''')
c.commit()
print('基线', [c.execute(f'SELECT count(*) FROM {t}').fetchone()[0] for t in ('trade','holding','ratchet','stopcount')],
      c.execute(\"SELECT cash_cents FROM account WHERE id='rightlong'\").fetchone()[0])"
PYTHONPATH=vendor "$PY" -m stockgroup trader rightlong 2026-12-04 --commit --db tmp/ledgerchk/r.db; echo "EXIT=$?"
"$PY" -c "import sqlite3;s=sqlite3.connect('tmp/ledgerchk/r.db');print('回滚后',[s.execute(f'SELECT count(*) FROM {t}').fetchone()[0] for t in ('trade','holding','ratchet','stopcount')], s.execute(\"SELECT cash_cents FROM account WHERE id='rightlong'\").fetchone()[0])"
```

**实测期望**：基线 `[24, 6, 6, 18] 926527` → `EXIT=1`（**不是 2**）→ stderr 末尾 `sqlite3.IntegrityError: 注入违约：强行中断落库` → 回滚后 `[24, 6, 6, 18] 926527`，**与基线逐项相等**。

**两条判据分开看**：

- **回滚（本契约的硬要求，§4.2）**：四表与现金必须与调用前逐项相等 —— 实测**成立**。
- **退出码（`cli-contracts.md` 的射程，不在本契约）**：`IntegrityError` 落到 1 而非 2，属 CLI 退出码映射的缺口（`§十二` 已列）。契约**如实登记为缺口，不写成已满足**。

**实现方注意**：①不许为了让退出码变 2 而在 `settle.py` 里把 `IntegrityError` 包成 `GateFailure`——那样会掩盖真实约束错误；②`tests/unit/test_settle_sells.py:520 test_failure_rolls_back_whole_transaction`（`:539` `with pytest.raises(sqlite3.IntegrityError)`）断言是对的，别改（`:547` 那条 `test_missing_holding_row_raises_gate_failure` 断言的是 `GateFailure`，与退出码无关）。

**L-6（ratchet 只上不下）**

```bash
"$PY" -c "
import sqlite3
c=sqlite3.connect('tmp/ledgerchk/l.db')
SQL=('UPDATE ratchet SET peak_close_cents=:p, peak_date=:d, chandelier_cents=:ch, updated_at=:u '
     'WHERE code=:code AND account_id=:a AND peak_close_cents < :p')
q=lambda: c.execute('SELECT peak_close_cents FROM ratchet WHERE code=\'600036\' AND account_id=\'rightlong\'').fetchone()[0]
before=q(); print('初值', before)
c.execute(SQL, dict(p=before+1000, d='2026-12-10', ch=1, u='2026-12-10 12:00:00', code='600036', a='rightlong')); c.commit()
print('创新高后', q())
c.execute(SQL, dict(p=before, d='2026-12-11', ch=1, u='2026-12-11 12:00:00', code='600036', a='rightlong')); c.commit()
print('传低值后', q())"
```

期望：`创新高后 = 初值+1000`，`传低值后 == 创新高后`（不下移）。

**L-7（`stopcount` 不参与判定：删表不改变结论）**

```bash
PYTHONPATH=vendor "$PY" -m stockgroup trader rightlong 2026-12-04 --json --db tmp/ledgerchk/l.db > tmp/ledgerchk/a.json
"$PY" -c "import sqlite3;c=sqlite3.connect('tmp/ledgerchk/l.db');c.execute('DELETE FROM stopcount');c.commit()"
PYTHONPATH=vendor "$PY" -m stockgroup trader rightlong 2026-12-04 --json --db tmp/ledgerchk/l.db > tmp/ledgerchk/b.json
"$PY" -c "import json;print(json.load(open('tmp/ledgerchk/a.json',encoding='utf-8'))['orders']==json.load(open('tmp/ledgerchk/b.json',encoding='utf-8'))['orders'])"
```

期望：打印 `True`（两者 `orders` 均为 `[]`，本轮已实测）。**此条是「禁止把 stopcount 当判定输入」的反向证明**。

**L-8（8 字段对账，账户级）**

```bash
for a in rightlong leftlong right; do
  PYTHONPATH=vendor "$PY" -m stockgroup trader $a 2026-12-04 --json --db tmp/ledgerchk/l.db
done
```

期望（本轮实测，与 `golden_20261204.json` 逐项比对）：

| 账户 | total_asset | cash | market_value | profit_cum | profit_cum_pct | realized | unrealized |
|---|---|---|---|---|---|---|---|
| rightlong | 20517327 | 926527 | 19590800 | 517327 | 2.5866 | **SKIP（P-1 已拍板：不参与判据）** | **SKIP（同左）** |
| leftlong | 17962075 | 81175 | 17880900 | -2037925 | -10.1896 | **-2425779** | **387854** |
| right | 20000000 | 20000000 | 0 | 0 | 0.0 | **0** | **0** |

前 6 字段本轮**实测全等** golden。**后 2 字段：2026-12-13 复测仍然根本不产出**（`'realized_cents' in d` → `False`；此前用 `d.get(k)` 看到 `None` 是缺键所致，不是「键在值为空」，勿混淆）。`grep -rn "realized_cents\|unrealized_cents" stockgroup/ --include=*.py` 仍只命中 `pipeline/gates.py:304` 的注释与 `account/ledger.py:167-168` 的读取方，`build_payload` 未真正算/写值。——故 L-8 的后 2 字段**仍须实现产出**，且产出后与 golden 的比对有一条冲突：

- leftlong：重算 `-2425779 / 387854`，与 golden **全等**。**注意**：该 seed 的 7 笔卖出**全部是清仓**（`sell_qty == held_qty`），所以「比例直算」与「清仓全额扣」同值——**这不是「比例法可接受」的证据**，部分卖出支下两法必然分叉（§3.2 实测 −497 / −249 / −845 分）。
- right：重算 `0 / 0`，与 golden **全等**。
- rightlong：重算 `0 / 517327`，与 golden 的 **null / null 不等**。golden 对「有卖出但净额为 NULL（作废记录，`seed:11`）」的账户写 null，对「完全没有交易」的账户写 0，本身无统一规则。

**处置（P-1 已拍板，2026-12-13）**：L-8 后 2 字段**只对 `leftlong` 与 `right` 生效判据**（值必须与 golden 全等：`leftlong = -2425779 / 387854`、`right = 0 / 0`，**PASS**）；**`rightlong` 记 SKIP 并打印原因，不许静默**。**golden 的 rightlong 两字段保持 `null`，不改订为 `0 / 517327`**——用户选 (b)，理由是 golden 自述 `realized_note`：该两字段「由 seed 现算…**不构成独立证据源**」（见 §十一 11.1 P-1）。

**L-9（`--json --commit` 并存：结构 = 16 键 + committed 数组）**

```bash
PYTHONPATH=vendor "$PY" -m stockgroup trader right 2026-12-04 --json --commit --db tmp/ledgerchk/l.db | "$PY" -c "
import json,sys; d=json.load(sys.stdin)
print(len([k for k in d if k!='committed']), type(d.get('committed')).__name__)"
```

期望：打印 `16 list`。**2026-12-13 实测**：`16 list 0`（`right` 账户当日无成交，`committed` 为空数组，不是缺键）。键集实测为
`as_of / candidate_count / candidates / cash_cents / holdings / market_value_cents / orders / principal_cents / profit_cum_cents / profit_cum_pct / profit_day_cents / profit_day_pct / total_asset_cents / trader / trader_id / trades`（16 个，无增无改）。

**L-10（不加 `--commit` 时文本模式仍正常出复盘四段）**

```bash
PYTHONPATH=vendor "$PY" -m stockgroup trader rightlong 2026-12-04 --db tmp/ledgerchk/l.db
```

期望：退出码 0，输出含「总资产」段且不抛异常（今日行为）。

**L-11（不改无关行为：全量测试不退化）**

```bash
PYTHONPATH=vendor "$PY" -m pytest tests/ -q
```

期望：失败条数**等于实现前的基线条数**（报「测试通过」时必须同时报基线失败条数，团队规范 E-02）。本轮不预填该数字——实现方必须先跑一次基线并把条数写进回执。

**L-12（换行符自查）**

```bash
grep -c $'\r' <本次改动的每个文件>
```

期望：全部为 `0`（无匹配时退出码 1，属正常）。

---

## 十、seed 的两处「不可作判据」（慎用）

1. **`seed_20261204.sql` 的 `price_raw_cents` 不是原始成交价**。实测买入 13 笔 `ROUND_HALF_UP(cost_total/qty) == price_raw` 命中 **13/13**，而 `price_raw×qty + fee == cost_total` 命中 **0/13**；卖出 7 笔 `ROUND_HALF_UP(net/qty) == price_raw` 命中 **7/7**，`price_raw×qty − fee − tax == net` 命中 **0/7**。seed 存的是含费成本价 / 净得单价，与 `data-model.md:168`「原始成交价，未扣费」字面冲突，seed 头注释 `:13` 自认「按 0 占位」。**结论**：不许用 seed 的 `price_raw_cents` 反推原始成交价，不许写「`price_raw×qty+fee==cost_total`」类断言。
2. **seed 的 `stopcount` 与 `bar` 根数不匹配**。`600036` 的颈线 `below_days=3`，但该票在 seed 里只有 **1 根** `bar` —— 所以原样跑**跑不出甲类触发**。要造甲触发样本必须自己补 2 根低收盘 `bar`（本轮实测补 2 根 + `stop_price_cents=5000` 后得 1 条 `甲-止损价` 决策，`price_cents=null`）。

---

## 十一、已拍板项与待确认项

> 本章 2026-12-13 按开发经理转达的用户拍板改写。**P-1 / P-2 / P-4 / P-5 / P-6 / P-7 已是定论，不再是「待确认」**，不再接受「建议」式表述。只有 P-3 仍待拍板。

### 11.1 已拍板（照此执行，不得再讨论）

> **另有一组不在 P 编号内的拍板**：§2.4.6 的 5 项（次日挂单计划的承接载体与执行判据）已于**用户 2026-12-15 00:09** 全部拍板关闭，编号沿用 §2.4.6 表内 #1~#5，**不另立 P 编号**，故不在本表重复。

| 编号 | 事项 | 拍板结果 | 对本契约的约束 |
|---|---|---|---|
| **P-1** | golden `rightlong` 的 `realized_cents` / `unrealized_cents` 是 `null`，重算得 `0 / 517327` | 用户 2026-12-13 选 **(b)：golden 该两字段不参与判据**，**不改订**为 `0 / 517327` | L-8 后 2 字段：**对 `rightlong` 记 SKIP，并打印原因（不许静默）**；对 `leftlong`（`-2425779 / 387854`）与 `right`（`0 / 0`）**照常判 PASS**，值必须与 golden 全等。(b) **只豁免 `rightlong` 一个账户**，不外扩 |
| **P-2** | `run` 阶段（`pipeline/runner.py:697 _stage_traders`）是否传 `--commit` | 用户 2026-12-13 定：**不接**。`run` 保持不 commit，卖出与买入落库都只能手动执行 | `runner.py:697` **一行不改**。实测 `:730-753` 逐账户 `build_payload`、`:754-759` 只写三份 JSON、docstring `:728`「只读库」——**当前事实已等于拍板结果**，实现方不许「顺手接通」。解禁条件：**另立一单**，本契约不写 |
| **P-4** | 买入落库的调用方是谁（原「须另立一单定义建仓触发」） | 用户 2026-12-13 定：**建仓触发 = §2.3 所定流程**，不再「另立一单」 | **§2.3 全节即 P-4 正文**（触发点 `settle-buys`、输入形态、五表映射、现金等式、判重键、加仓、红线、实测数字）。实现单照 §2.3 + §十四 T 判据施工 |
| **P-5** | 左长的 `stop_price_cents` 与 `neckline_cents` 由谁算 | 用户 2026-12-13 13:25 定 **选项 (a)**，原话「P-5在 **leftlong.py** 里算并扩展 **Candidate**」。选项 (b)（落库侧从 `bar` 现算）与 (c)（两列都落 `0`）**作废**，不再讨论 | **两条线在 `traders/leftlong.py` 的决策阶段算出，随 `Candidate` 传出；落库侧直接取用、不重算**（红线 5 不变）。取值与算法见 §2.3.3(2a-左长)；`Candidate` 需新增 `neckline_cents` 字段，字段定义属 `trader-contracts.md` 射程，见 §十二 #19 |
| **P-6** | 建仓的多笔买入是否同一事务 | 用户 2026-12-13 13:25 定 **逐笔独立事务**，原话「P-6逐笔独立事务」。整批一事务**作废** | **每笔买入 = 一个 `BEGIN IMMEDIATE`**，允许「部分建仓」。§2.3.4 末段已按此改写；§4.1「一个账户一个事务」不变，账户内部再按笔切分 |
| **P-7** | 左长两条线在本口径下高度共线（结构止损 ≥ 颈线 506 只 / 10.99%，这些票颈线永不先破、甲条件的「颈线」计数器空转），且「最近有效低点」手册未量化、手册待核项第 10 条（`左侧A级交易策略手册（重建）.md:651`）与同一手册 `:149` 自相矛盾 | 用户 2026-12-13 14:02 拍板两件事，原话「**①保持不变。②保持现状**」：**① 共线性不改**——接受 10.99% 的票颈线计数器空转，颈线 = 建仓区最低收盘价 − 2%、结构止损 = 区间最低价 − 1% 两个定义**一字不改**，不许为了让两条线分开而改基准或换窗口；**② 取更近者不变**——初始止损继续 `max(结构止损, 2×ATR止损)`（多头取价高者），手册 `:651` 待核项第 10 条「取先触发 / 取更宽者」**不采纳**，也**不需要去改手册**（该手册属股票投资组，不在本工作区射程内） | **§2.3.3(2a-左长) 的四个算法格保持不变，实现方照抄**；实现方不得以「两条线重复」为由自行改造其中任一基准（同见该节 L180 警示段）。附注：「最近有效低点」的落地解释（= 前 10 个交易日、不含当日的最低价）用户本次未单独表态，现按 §2.3.3(2a-左长) 既有标注执行，未被推翻即沿用 |

**P-1 的依据（与 golden 自述自洽）**：`tests/golden/golden_20261204.json` 的 `realized_note` 逐字——「rightlong 的 realized/unrealized 由 seed 现算：realized=0（无已完成买卖配对，两笔作废成交金额列为 NULL 不计）、unrealized=517327（持仓市值 19590800 − 持仓含费成本 19073473）。此二项是 `profit_cum_cents` 的分解，**不构成独立证据源**；左长两分项来自复盘原件，**属独立基准**」。→ (b) 与该注完全一致：不独立的两项不该当判据，独立的两项照常判。

### 11.2 仍待确认（须拍板，本契约不代决）

| 编号 | 事项 | 现状与影响 | 建议 |
|---|---|---|---|
| **P-3** | 七元组判重冲突时是否需要逃生旗标（如 `--allow-duplicate`） | 同价同量真实分笔会被 skip（§5.4） | 本期不做旗标，先按 skip + 打印；出现真实需求再立项 |

---

## 十二、需其他文件配合的改动清单（本契约不改它们）

| # | 文件 | 行 | 改什么 | 建议派给 |
|---|---|---|---|---|
| 1 | `specs/001-stockgroup-pipeline/contracts/cli-contracts.md` | `:215` | 现原文仅一句「**不写数据库**（只读复盘），写库需 `--commit`（默认 false，防误操作）。」→ 补：`--commit` 的写入范围（仅 `price_cents is not None and deferred is False` 的卖出）、五处持久状态、幂等 skip 语义、退出码 2/3，并加一行交叉引用「写入口径见 `ledger-write-contracts.md`」 | `cli-contracts.md` 的创建者 |
| 2 | `specs/001-stockgroup-pipeline/contracts/trader-contracts.md` | `:86` | 现原文「落库由 `account/ledger.py` 在同一事务内执行」**与实现不符**（`ledger.py` 241 行纯计算、无连接、无写入）→ 改为「落库见 `ledger-write-contracts.md`；`account/ledger.py` 只提供纯计算（`cash_after_trades:54` / `check_equations:132` 等）」 | `trader-contracts.md` 的创建者 |
| 3 | `specs/001-stockgroup-pipeline/data-model.md` | `§2.3` trade 列注释 `:168` | 「原始成交价，未扣费」与 seed 实际值冲突 → 加一句「本列存计划成交价，未扣费；`cost_total_cents`/`net_proceeds_cents` 才是含费金额。`tests/fixtures/seed_20261204.sql` 的该列是含费单价占位，**不得作判据**」 | `data-model.md` 的创建者 |
| 4 | `tests/golden/golden_20261204.json` | rightlong 的 `realized_cents` / `unrealized_cents` | 视 P-1 拍板结果订为 `0` / `517327`，或在 note 里声明该两字段不参与判据 | 待 P-1 拍板后派工 |
| 5 | `docs/运维/项目进度_20261212.md` | 关卡 7 行 | 现为「**未实现**」；本契约落盘后应改「契约已出（`ledger-write-contracts.md`），实现未开工」 | 进度文档的创建者 |
| 6 | `stockgroup/cli/parser.py` | `:190-194` | 挂 `--commit`（`action="store_true"`，`default=False`，帮助文案含「默认 false」） | 开发经理按实现单派工 |
| 7 | `stockgroup/cli/commands.py` | `:544 cmd_trader` | docstring `:545`「只读，不落库」与副作用段「不写任何表」在实现 `--commit` 后必然过时，须同步改写 | 同上 |
| 8 | `stockgroup/cli/trader_run.py` | `:49 run_trader` docstring `:71`「不写任何表」 | 同上，须改为「`--commit` 时写五处持久状态」 | 同上 |
| 9 | `stockgroup/account/ratchet.py` | `:31 RATCHET_UPDATE_SQL` | 落库段复用该常量，不得另写字面量（本契约 §六） | 同上 |
| 10 | `stockgroup/traders/rules.py` | `:36` 注释 | 「持仓的读写代码目前尚未实现」在落库实现后要改写 | 同上 |
| 11 | `stockgroup/cli/parser.py` | `:45 SUBCOMMAND_PURPOSE` + 子命令注册 | **新增** `settle-buys` 子命令（`"--plan"` 必填、`"--commit"` 缺省 false、`_add_common_options`）；`SUBCOMMAND_PURPOSE` 加一行键 | 实现单 |
| 12 | `stockgroup/cli/commands.py` | `:580` 之后 | **新增** `cmd_settle_buys`（不改 `cmd_trader`——它的 `:581` docstring 描述的是卖出侧五处，仍正确） | 实现单 |
| 13 | `stockgroup/cli/trader_run.py` | `:56 run_trader` 之后 | **新增** `settle_buys_run`（不改 `run_trader`，它的 `:27` docstring「仅当 `--commit` 为真时写四表」仍正确） | 实现单 |
| 14 | `stockgroup/traders/right.py` | `:649-650` docstring | 「右交的颈线止损已经通过 `holding.stop_price_cents` 进入基类的甲规则」**与 §2.3.3(2a) 矛盾**（右交应落 `neckline_cents`、`stop_price_cents=0`，否则同一颈线被两个计数器各数一遍，违反 `base.py:395-397`）→ 须改写 docstring。**性质：文档过时，非代码缺陷**，判定证据与派工原文见本节末「#14 派工指令」 | **`right.py` 的创建者（软件开发师，`git log --diff-filter=A` 记 2026-12-06）** |
| 15 | `stockgroup/traders/rules.py` | `:35-39` docstring | 「买入口径见 `contracts/ledger-write-contracts.md` §十一 P-4，须另立一单定义建仓触发」→ P-4 已定，改为指向 `§2.3` | 实现单 |
| 16 | `stockgroup/traders/buy.py` | `:92-93` 满仓守卫位置 | `len(held_codes) >= MAX_HOLDINGS` 在「已持仓加仓」分支之前 → 满仓时连对已持仓票加仓也被拒，Q-35 分批在满仓场景不可达（§2.3.7 已实测复现）→ 须挪到 `:95` 之后或加 `and candidate.code not in held_codes` | 另立一单（本契约只登记） |
| 17 | `specs/001-stockgroup-pipeline/README.md` | `:112` | 「全仓没有任何持仓读写代码——`grep "FROM holding"` 0 条…还没有一段代码把 `Candidate.structure_cents` 写进 `holding.neckline_cents`」——`FROM holding` 已由 `cli/trader_run.py:274` 实现，该句已部分过时 | README 的创建者 |
| 18 | `specs/001-stockgroup-pipeline/contracts/trader-contracts.md` | `:873`→**`:898`** | 只写「候选的 `structure_cents` 放**颈线价**（`right.py:621-631`）」，**只覆盖右交**，未说明右长放的是止损价 → 须补 §2.3.3(2a) 的三账户分流表。**✅ 已闭环**：W220-3 已改写为三账户分流 + 指向 §2.3.3(2a)，并新增 §2.0 权威源声明 | **已闭环**（W220-3，见 `docs/架构/回执_20261213_W220_契约取整与字段订正.md`） |
| 19 | `specs/001-stockgroup-pipeline/contracts/trader-contracts.md` | `Candidate` 字段定义（`stockgroup/traders/types.py:36-56` 的契约对应处） | P-5 拍板 (a) 后需给 `Candidate` **新增 `neckline_cents: int \| None = None`**，并把 `structure_cents` 的语义按账户写清：右交 = 颈线（历史遗留）、右长 = 止损价、左长 = 初始止损价。左长的颈线走新字段，**不挤占 `structure_cents`**。**✅ 已闭环**：W220-4 已新增 §2.0 `Candidate` 字段表（`trader-contracts.md` L102–L125） | **已闭环**（W220-4，见 `docs/架构/回执_20261213_W220_契约取整与字段订正.md`） |

#### #14 派工指令（W220-2，2026-12-13 技术架构师写成可执行形式）

**性质判定：`right.py` 的 `should_exit` 代码行为是对的，错的只是 docstring 的一句措辞——属「文档过时」，不是代码缺陷。** 证据链三条（均可复跑）：

1. `should_exit` 方法体**只有 `return None`**（`right.py:645-663`，方法体唯一语句在 `:663`），插件层根本不参与离场判定，所以 docstring 怎么写都不会造成重复判定。
2. 颈线实际走 `holding.neckline_cents`：`traders/rules.py` 的 `neckline_cents()` 直接 `return holding.neckline_cents`，`traders/base.py:341-346` 把它作为 `neckline_cents=` 实参传给 `_pending_stop_line`。
3. `traders/base.py:400-403` 的 `limits` 字典**三条线各取各自列**，代码中不存在「把颈线赋给 `stop_price_cents`」的语句。

实测命令与真实输出（2026-12-13 实跑，逐字）：

```
$ grep -n "stop_price_cents" stockgroup/traders/right.py
649:            右交的颈线止损已经通过 `holding.stop_price_cents` 进入基类的甲规则，
```

**只命中 docstring 这一行，方法体零命中** —— 这一条就是「文档问题而非实现问题」的判定依据。配套核对：

```
$ grep -n "neckline_cents" stockgroup/traders/right.py
240:def _breakout_confirmed(bars: list[dict[str, Any]], end_index: int, neckline_cents: int) -> bool:
253:        neckline_cents: 颈线价（分）。
262:    if neckline_cents <= 0 or end_index - days < 0:
268:    if not all(int(bar["close_cents"]) > neckline_cents for bar in tail):
279:    return min(int(bar["close_cents"]) for bar in tail) > neckline_cents
323:def _grade_at(bars: list[dict[str, Any]], end_index: int, neckline_cents: int, breakout_ok: bool) -> tuple[str, int]:
334:        neckline_cents: 颈线价（分）。
375:    if neckline_cents > 0:
376:        gap = closes[-1] / Decimal(neckline_cents) - _ONE
445:          code/name/close_cents/neckline_cents/grade/hits/breakout。
566:        neckline_cents = shape[0]
568:        breakout_ok = _breakout_confirmed(bars, end_index, neckline_cents)
572:        grade, hits = _grade_at(bars, end_index, neckline_cents, breakout_ok)
581:                "neckline_cents": neckline_cents,
629:            neckline_cents = int(row["neckline_cents"])
631:                f"底座 {int(row['bottom_count'])} 个低点，颈线 {neckline_cents} 分，"
640:                    structure_cents=neckline_cents,
```

**注意 `:634-642` 的真实事实**：右交在选股阶段只填 `structure_cents=neckline_cents`（`:640`），**没有**填 `neckline_cents` 字段（该候选的 `neckline_cents` 保持 `None`）。这是**符合 §2.3.3(2a) 表 L147 的**——右交的颈线走 `structure_cents` 承载，落库段再把 `structure_cents` 写进 `neckline_cents` 列、`stop_price_cents` 落 `0`。所以**不要建议创建者「顺手把 `:640` 改成同时填两列」**：那会让右交也踩上「两列同值」的坑，恰是 `base.py:395-397` 明令禁止的。

**改动内容（给创建者的建议原文，可照抄）**：把 `right.py:649-650` 两行 docstring 由

```
            右交的颈线止损已经通过 `holding.stop_price_cents` 进入基类的甲规则，
            插件层不重复判定，避免同一件事两处口径。
```

改为

```
            右交的颈线止损经由 `holding.neckline_cents` 进入基类甲规则（选股阶段颈线装在
            `Candidate.structure_cents`，落库时写入 `neckline_cents` 列、`stop_price_cents` 落 0），
            插件层不重复判定，避免同一件事两处口径。
```

**验收命令（改完须贴真实输出，不许只写「已改」）**：

```
$ grep -n "holding.neckline_cents" stockgroup/traders/right.py    # 期望命中改后新句（:649）
$ grep -c "stop_price_cents" stockgroup/traders/right.py          # 改前 1、改后仍 1（见下补正）
$ grep -c $'\r' stockgroup/traders/right.py                       # 期望 0（无匹配 rc=1）
$ D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe -m pytest tests/unit/test_right_loss_filter.py tests/unit/test_plugin_boundary.py tests/unit/test_close_reason.py tests/unit/test_trader_contracts.py -q
```

> **验收命令补正（W222 实跑后，2026-12-13）**：
>
> 1. **`tests/test_right.py` 不存在**——本仓库 `tests/` 下只有 `unit/` `integration/` `fixtures/` `golden/`，`ls tests/test_right.py` 报 No such file。上行已改为右交相关的四个真实文件（W222 实跑 **87 passed / 0 failed**）。该行原文属想当然写法，未实测就写了路径。
> 2. **`grep -c "stop_price_cents"` 的「期望 0」与本次改后文案自相矛盾**。建议原文第 3 行自带 `` `stop_price_cents` 落 0 ``，必然命中 1 行；要求 0 只能把这个字段名从说明里删掉，那反而会让「落 0 到哪一列」变得不可读。**判定：改期望值，不改文案**——该命中在注释行（`:650`）不在代码行，「`should_exit` 方法体零命中」才是真正要验的事。

**边界**：只改上述两行注释；**不许动 `should_exit` 的任何语句**（`:663` 的 `return None` 保持原样）；**不许动 `:629`/`:640` 的赋值逻辑**；改完换行符必须仍为 LF。本条不归技术架构师执行——团队规范 C-01 只许改自己创建的文件，`right.py` 创建者是软件开发师。

> 本文件作者不改上述任何文件（团队规范 C-01：只改自己创建的文件）。

---

## 十三、本轮实测记录（2026-12-12 22:12~22:16，`D:\AI文档\软件开发`）

> 目的：把「哪些判据已在本轮真跑过、跑出什么」钉死，供实现方对照。**未跑的不许写成已通过。**

| 判据 | 本轮是否真跑 | 真实输出 | 结论 |
|---|---|---|---|
| L-0 | 是 | `built`；随后 `account/trade/holding/ratchet/stopcount/bar = [3, 24, 6, 6, 18, 7]` | **PASS**，与 §九预期逐项相等 |
| L-1 | 是 | `usage: python -m stockgroup trader [-h] [--db PATH] [--json] <trader_id> <YYYY-MM-DD>`；`grep -c -- "--commit"` → `0` | **FAIL（预期内）**，`--commit` 尚未实现 |
| L-2 | 是 | 跑前 `[24, 6, 6, 18] 926527`；跑 `trader rightlong 2026-12-04` 后 `EXIT=0` 且 `[24, 6, 6, 18] 926527` | **PASS**，零写入 |
| L-6 | 是 | `初值 4400 / 创新高后 5400 / 传低值后 5400` | **PASS**，棘轮不下移 |
| L-7 | 是 | `True` | **PASS**，`stopcount` 整表删除不改变 `orders` |
| L-8（前 6 字段） | 是 | rightlong `20517327 / 926527 / 19590800 / 517327 / 2.5866`；leftlong `17962075 / 81175 / 17880900 / -2037925 / -10.1896`；right `20000000 / 20000000 / 0 / 0 / 0.0` | **PASS**，与 golden 逐项全等 |
| L-8（后 2 字段） | 是（确认不产出） | 三账户均 `'realized_cents' in payload: False`、`'unrealized_cents' in payload: False` | **FAIL（缺口）**，须先实现产出；再按 P-1 处理 rightlong |
| L-9 | 是 | `16 NoneType`（`committed` 键当前不存在） | **部分 PASS**：16 键不变确认；`committed` 待实现 |
| L-10 | 是 | 首行 `=== 右侧长期持有交易员（rightlong）复盘 2026-12-04 ===`，`EXIT=0` | **PASS** |
| L-3 / L-4 / L-5 / L-11 | 否（本轮） | — | **本轮未跑**：依赖 `--commit`，当时未实现。**已于 2026-12-13 补跑，见下方第二节实测记录** |
| L-12 | 是 | `grep -c $'\r'` → `0` | **PASS** |

**L-10 附注（本轮顺带发现的显示异常，不属本契约射程）**：文本模式第二段打印「当日 195908.00 元（2114.4338%）」，当日盈亏率明显失真。原因是 `prev_trading_day`（`trader_run.py:386`）在 seed 里只能取到 `2026-12-03` 的日历行（`close_cents=0`），前一日市值被算成 0。**真实库有完整 bar 不会复现**，故不改；但实现方写 L-10 类判据时**不得断言当日盈亏率的数值**。

---

### 十三·补 2026-12-13 01:00~01:10 复跑记录（W193 修订时实测）

> 环境：`D:\AI文档\软件开发`，解释器 `D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe`，`PYTHONPATH=vendor`，库 `tmp/ledgerchk/l.db`（由 `tests/fixtures/seed_20261204.sql` + 生产迁移建）。**W192 已把 `--commit` 落地，故这批判据可执行了。**

| 判据 | 是否真跑 | 真实输出（原文） | 结论 |
|---|---|---|---|
| L-0 | 是 | `[3, 24, 6, 6, 18, 7]`（account/trade/holding/ratchet/stopcount/bar） | **PASS** |
| L-1 | 是 | `usage: python -m stockgroup trader [-h] [--commit] [--db PATH] [--json] <trader_id> <YYYY-MM-DD>`；`--commit  把当日已定价的卖出决策落库（写 trade/holding/ratchet/stopcount 与现金）；默认 false`；`grep -c -- "--commit"` → `2` | **PASS**（原基线为 0，已补齐） |
| L-2 | 是 | 跑前 `[24, 6, 6, 18] 926527`；`trader rightlong 2026-12-04`（无 `--commit`）`EXIT=0`；跑后 `[24, 6, 6, 18] 926527` | **PASS**，零写入 |
| L-3 | 是 | 先补丁 `600036` 12-04 `low_cents=4000`（原 4143，5% 线 4090）→ `orders` 1 条 `600036 卖出 price=4090 deferred=False`；`--commit` 后末行 `('卖出', 1500, 4090, None, 6130091, 1841, 3068, '止损', '主动止损')`，`恒等式 True` | **PASS** |
| L-4 | 是（**原期望写错，已改**） | 第一次 `trade` 24→25 且打印 `inserted  trade  ...已写入`；第二次 `trade` **仍 25**，但 `grep -cE "^skipped"` → **0**（第二次 `orders == []`） | **PASS（改判据后）**：原期望「第二次必有 skipped」不成立，已拆成 (a) 重跑不增行 + (b) 预插成交行验 skip 两段 |
| L-4(b) | 是 | 预插一条同七元组成交行后 `trade`=25、`holding` 仍在 → `--commit` 打印 `skipped  trade  rightlong 600036 2026-12-04 卖出 1500 股 @4090 已存在，未重复写入`，`trade` 仍 **25**，`EXIT=0` | **PASS**，`skip` 分支可达 |
| L-5 | 是（**原期望写错，已改**） | 用触发器注入 `RAISE(ABORT,'注入违约：强行中断落库')`：基线 `[24, 6, 6, 18] 926527` → `EXIT=1`（**不是 2**）→ stderr 末行 `sqlite3.IntegrityError: 注入违约：强行中断落库` → 回滚后 `[24, 6, 6, 18] 926527` | **回滚 PASS / 退出码 FAIL**：`IntegrityError` 不继承 `GateFailure`，`cli.main()` 无兜底，落 1 并打 traceback |
| L-6 | 是 | `初值 4400 / 创新高后 5400 / 传低值后 5400` | **PASS** |
| L-7 | 是 | 删掉整张 `stopcount` 前后 `orders` 相等 → `True` | **PASS** |
| L-8（前 6 字段） | 是 | rightlong `20517327/926527/19590800/517327/2.5866`；leftlong `17962075/81175/17880900/-2037925/-10.1896`；right `20000000/20000000/0/0/0.0` | **PASS**，与 golden 全等 |
| L-8（后 2 字段） | 是 | 三账户 `'realized_cents' in d` → `False`、`'unrealized_cents' in d` → `False` | **FAIL（缺口）**，仍未产出 |
| L-9 | 是 | `16 list 0`（`right` 当日无成交，`committed` 为空数组） | **PASS**，16 键不变 |
| L-10 | 是 | 首行 `=== 右侧长期持有交易员（rightlong）复盘 2026-12-04 ===`，`EXIT=0` | **PASS** |
| L-11 | 是 | `PYTHONPATH=vendor "$PY" -m pytest tests/ -q` → **`597 passed in 113.86s`**，失败 **0** 条 | **PASS**（基线失败 0，依团队规范 E-02 同时报出） |
| L-12 | 是 | `grep -c $'\r'` → `0` | **PASS** |

**另两处实测（§5.3 的石头）**：

1. **`committed` 元素是 4 键不是 3 键**：`--commit --json` 实测 `sorted(it.keys())` → `['action','key','line','table']`；一笔清仓产出 4 个元素（`insert` ×1 + `delete` ×3），`key` 分别为 `rightlong 600036 2026-12-04 卖出 1500 股 @4090` 与 `rightlong 600036`。
2. **列对齐不统一**：`_line_result` 产出的行 `key` 起于第 21 列，`inserted` 行起于第 17 列、`skipped` 行起于第 16 列（后两者是字面量，不补齐）。判据只断言动作词与 `key` 文本。

**注意**：本补记里 L-3/L-4(b) 都**必须先补丁 `600036` 的 12-04 最低价**——原样种子 `orders == []`，跑 `--commit` 什么都写不出来（实测 `committed 元素数 0`）。

---

## 十四、买入落库判据 T-1 ~ T-10（2026-12-13 新立）

> 与 §九 的 L 判据并列，专管**买入侧**。`F` / `M` / `T` 三前缀此前全空，本契约占用 `T`。全部命令以 `D:\AI文档\软件开发` 为工作目录，`PY` 同 §九。**未跑的不许写成已通过。**

**T-1（建仓子命令存在且 `--plan` 必填）**

```bash
PYTHONPATH="vendor;." "$PY" -m stockgroup settle-buys -h
PYTHONPATH="vendor;." "$PY" -m stockgroup --help | grep -c "settle-buys"
```

期望：第一条退出码 **0**，输出含 `--plan` 与 `--commit`，且 `--commit` 的帮助文案含「默认 false」；第二条输出 **`1`**。**当前基线（2026-12-13 实测）**：第一条输出 `用法错误：argument <子命令>: invalid choice: 'settle-buys' (choose from init, account, ingest, collect, ingest-hub, check, trader, screen, report, run, caliber-diff, bench)`、退出码 **1**（`argparse` 的 `SystemExit(2)` 被 `_ArgumentParser` 改写成 `UsageError`，`cli/__init__.py:202` 再翻成 1，详见 `cli/__init__.py:26` 与 `:184`）；第二条 `grep -c` 输出 **`0`** 且 `grep` 退出码 1。这是本判据的**实现前基线**，实现后必须变成上行期望，不许拿基线当通过。

**T-2（首批买入：五表 + 现金等式）**

用 `right` 账户、`600036` 1500 股 @4218（§2.3.9 实测的 `plan_buy` 原样返回）造 `--plan` 文件，在 `tmp/pnlchk/l.db` 副本上跑 `settle-buys right 2026-12-04 --plan <file> --commit`。

期望（逐项断言）：

| 断言 | 期望值 |
|---|---|
| `trade` 行数 | 基线 + **1** |
| 新行 `side` / `op_type` | `'买入'` / `'买入'` |
| 新行 `qty` / `price_raw_cents` | `1500` / `4218` |
| 新行 `cost_total_cents` / `fee_cents` / `tax_cents` | `6328898` / `1898` / `0` |
| 新行 `net_proceeds_cents` / `close_reason` | `None` / `None` |
| `holding` 行数 | 基线 + **1** |
| 新 `holding` 行 `cost_px_cents` | `4219`（= `ROUND_HALF_UP(6328898/1500)`；**不许断言 `4219×1500==6328898`**） |
| `ratchet` 行数 | 基线 + **1** |
| `stopcount` 行数 | 基线 + **3**（三线各一行，`below_days=0`、`last_date='2026-12-04'`） |
| `account.cash_cents`（right） | **`13671102`**（`20000000 − 6328898`） |
| 现金等式 | `20000000 − Σcost_total + Σnet_proceeds == 13671102` → `True` |

**T-3（幂等：重跑不增行、打印 skipped）**

同一 `--plan` 连跑两次，第二次 `--commit`。

期望：第二次 stdout 含 `skipped`（与卖出侧同文案族，键文本用 `side='买入'`）；五表行数全部不变；`account.cash_cents` 不变（仍 `13671102`）。

**T-4（加仓：改现有行、不新增 `holding` 行）**

**须自造种子**：seed 里 `leftlong` 现金只有 `81175` 分，买不起任何一手（§2.3.9 实测），必须先把副本库里 `leftlong.account.cash_cents` 改成 `20000000`。然后对已持仓 `002155`（seed：`qty=3500 / cost_total=5801240 / cost_px=1657 / stop_price=1610 / buy_date='2026-11-27'`）造加仓计划。

期望：

| 断言 | 期望 |
|---|---|
| `holding` 行数 | **不变**（加仓不改行数） |
| 该行 `qty` | `3500 + 本批 qty`（= `plan["qty_new"]`） |
| 该行 `cost_total_cents` | `5801240 + 本批 cost_total`（= `plan["cost_total_new_cents"]`） |
| 该行 `cost_px_cents` | `ROUND_HALF_UP(cost_total_new / qty_new)`（= `plan["cost_px_new_cents"]`） |
| 该行 `buy_date` / `stop_price_cents` / `neckline_cents` | **一律不变**（`'2026-11-27'` / `1610` / 原值） |
| `trade` 行数 | 基线 + **1**（`op_type='买入'`、`qty=本批`） |
| `ratchet` / `stopcount` 行数 | **不变** |

**T-5（`neckline_cents` / `stop_price_cents` 按账户分流）**

对三个账户各建一笔首批仓（右长需自造 bar 以满足 ATR，见 T-6），断言：

| 账户 | `holding.stop_price_cents` | `holding.neckline_cents` |
|---|---|---|
| `right` | **`0`** | `== plan` 里该候选的 `structure_cents`（颈线） |
| `rightlong` | `== plan` 里该候选的 `structure_cents`（止损价） | **`== plan` 里该候选的 `neckline_cents`（MA60，2026-12-31 裁定 #4）**；`>= 0`（不足 60 根时 `0`）；**不得为 0 当 plan 带 MA60** |
| `leftlong` | `== plan` 里该候选的 `structure_cents`（**初始止损价** = `max(结构止损, 2×ATR止损)`，见 §2.3.3(2a-左长)） | `== plan` 里该候选的 `neckline_cents`（**颈线** = 区间最低收盘 × 0.98，**取整口径见 §2.3.3(2a-左长)**，不得按整数分 HALF_UP 判）；且**必须 ≠ `stop_price_cents`**，两格相等即为实现错误 |

**T-6（`ratchet` 初值，含 ATR fail-closed）**

造 bar：买入日前 15 根日 K，使 `_atr14` 有值。

期望：`peak_close_cents == 买入日 close`、`peak_date == plan["trade_date"]`、`chandelier_cents == close − 3×ATR14`。

**反向（fail-closed）**：把 bar 减到 **14 根**（`ATR_BARS = ATR_WINDOW + 1 = 15`，不足则 `_atr14` 返回 0），期望 `chandelier_cents == 0`，**不是** `peak_close`。依据：`chandelier_cents(peak=5000, atr=0)` 实测返回 `5000`，若直接落该值，吊灯线等于峰值、一有回撤就触发，属危险值（§2.3.3(3)）。

**T-7（不加 `--commit` 时零写入）**

跑 `settle-buys right 2026-12-04 --plan <file>`（**不带** `--commit`）。

期望：退出码 0；五表行数与 `account.cash_cents` 全部不变（与 T-2 跑前的基线逐项相等）。

**T-8（红线：不许批量建仓）**

跑 `settle-buys right 2026-12-04 --plan <空数组 的 JSON 文件> --commit`。

期望：退出码 0、`committed` 为 `[]`、五表零变化。**不允许**实现成「`--plan` 为空时改去遍历 `candidates`」——那会一次建满 3 只。

**T-9（`--json --commit` 结构与卖出侧同构）**

```bash
PYTHONPATH="vendor;." "$PY" -m stockgroup settle-buys right 2026-12-04 --plan <file> --json --commit | "$PY" -c "import json,sys; d=json.load(sys.stdin); print(len([k for k in d if k!='committed']), type(d.get('committed')).__name__, sorted(d['committed'][0].keys()))"
```

期望：`committed` 元素固定 4 键 `['action','key','line','table']`（同 §5.3）；`action` 取值限于 `insert` / `skip`（买入不产生 `delete`；加仓场景可见 `update`）。

**T-10（换行符自查）**

```bash
grep -c $'\r' <本次改动的每个文件>
```

期望：全部 `0`（无匹配时退出码 1 属正常，团队规范已认可）。

**T-判据与 L-判据的分界**：L-1~L-12 全部只管**卖出侧与只读行为**，一条都不改；T-1~T-10 只管**买入侧**。两者共同的前置是 L-0 建种子库。**L-11（全量 pytest 不退化）仍是总闸**——实现买入侧后必须重跑，并按团队规范 E-02 同时报基线失败条数（2026-12-13 基线：`597 passed in 113.86s`，失败 0）。
