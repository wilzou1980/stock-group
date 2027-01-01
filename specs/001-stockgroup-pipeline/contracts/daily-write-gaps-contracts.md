# 每日写库缺口契约（daily-write-gaps-contracts）

- 文件：`specs/001-stockgroup-pipeline/contracts/daily-write-gaps-contracts.md`
- 出具：技术架构师，2026-12-18（W265 / Work #W78）
- 依据：`docs/决策/裁定_20261217_W260回填四项与条件监控单.md`（§二 `monitors` 口径、§三.2 派工 W265、§四 #1 B-4 笔误）；`specs/001-stockgroup-pipeline/contracts/trader-contracts.md` §2.9（L641-675）；`ledger-backfill-contracts.md` §五（L150-172）。
- 范围：只出**接口与验收契约**，不写业务代码、不改任何 `stockgroup/` 文件。所有行号、行数值均为 2026-12-18 实测（只读 `tmp/w265/probe.db`，即真库 12-18 18:34 副本，与 `data/stockgroup.db` 内容相同：trade 25 / holding 5 / ratchet 5 / stopcount 15，bar max `2026-12-11`）。

---

## 零、缺口总览（四块缺口 = 四件事，各自独立）

| 编号 | 缺口 | 现状（实测） | 谁补 | 阻塞序 6 通过？ |
|---|---|---|---|---|
| G-1 | 买入挂单生产者 | `build_payload`（`trader_run.py:775`）只调 `apply_stops`(:869) + `scan_candidates`(:870)，**零处调 `plan_buy`/`trader.buy`**；`orders_payload`（`trader_view.py:146`）写死 `"side":"卖出"`；`grep '"side": "买入"' stockgroup --include=*.py` = 0 命中；`settle-orders` 买入侧（`settle_orders_fill.py:47 judge_orders` → `:417 _commit_buys` → `settle_buys`）**已实现**，缺的是上游生产者 | G-1 | **是**（右交 12-11 md 1 笔买入挂单，现 program orders=0） |
| G-2 | `monitors` 条件监控 | payload 无 `monitors` 键；`account.models` 无 `LINE_TYPES` 之外的线名函数；报告 `AccountSummary` 无 monitors 字段、`_render_account` 第四段后无条件监控段 | G-2 | **是**（右长 12-11 md 两行条件监控，现 program 无此段） |
| G-3 | 棘轮每日刷新 | `RATCHET_UPDATE_SQL`（`ratchet.py:30-34`）全仓 grep **命中 1 次（仅定义处，零业务调用）**；`ratchet` 表只有买入首仓 `settle_buys.py:492 _insert_ratchet` 写入 | G-3（独立接口，可随后） | 否（序 6 判据是 `trader <id> --json` 的 payload：`candidates` / `orders` / `monitors`；ratchet 不改 payload，只改表。但**成对**：G-3 不改，`monitors.line_cents` 用的吊灯线停在 seed 12-04 快照值——见 §三注） |
| G-4 | `stopcount` 逐日累加 | 仅 `settle_buys._insert_stopcount:512`（首仓插 3 行 below_days=0）与 `settle._drop_line:138-140`（清仓删 3 行）；`_pending_stop_line`（`base.py:371-418`）从 bars 现数**不读表**；全仓无 `UPDATE stopcount` | G-4 | 否（判定现算；但表 frozen 在 12-04） |

**四块的共同硬约束（照抄不重定义）**：
- 命令行 **17 个子命令不扩**（`cli-contracts.md:13-14` 写死 17 章 = 17 子命令；实测 `python -m stockgroup -h | grep -c "^    [a-z]"` = 17）。本契约不给新子命令。
- `run` 不接 `--commit` 的新语义以外不改：P-2（`ledger-write-contracts.md` §11.1）「不加 `--commit` 一行都不写」。所有写库动作只在 `--commit` 为真时发生；缺省只读。
- `settle.py` / `settle_buys.py` **一行不改**（`ledger-write-contracts.md:453` 硬约束）。本契约所有改动落在新函数/新模块与 `trader_run` / `trader_view` / `report/*` / `report/model*`。
- 测试与验证不得写 `data/outputs/` 或 `data/collect/`；单测用 `tmp_path` 与替身；真库只读。
- 文件一律 LF；解释器 `D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe`（3.12.14）；`PYTHONPATH="."`（不设时 `import stockgroup` 失败，实测 `ModuleNotFoundError: No module named 'stockgroup'`）。

---

## 一、G-1 买入挂单生产者（`trader_run` 产出 `orders` 的买入侧）

### 1.1 现状（实测行号）

| 点 | 实测 |
|---|---|
| 载荷装配 | `stockgroup/cli/trader_run.py:775 def build_payload(...)`，返回 dict 在 `:884-893`：`"holdings"` (:887) / `"trades"` (:888) / `"orders": trader_view.orders_payload(decisions)` (:889) / `"candidates"` (:890) / `"candidate_count": len(candidates)` (:891)。**无 monitors、无 buy_orders** |
| 两个调用 | `:869 decisions = trader.apply_stops(holdings, as_of, port)`；`:870 candidates = trader.scan_candidates(as_of, port)` |
| 买入计划入口 | `stockgroup/traders/buy.py:43 def plan_buy(trader, candidate, as_of, price_cents, cash_cents, total_asset_cents, held_codes, holding=None, bars=None, valuation=None, indicators=None) -> dict ｜ None`（`base.py:420 def buy(...)` 薄委托到它，**无调用者**） |
| 满仓守卫 | `buy.py:92-93 if len(held_codes) >= config.MAX_HOLDINGS_PER_ACCOUNT: return None`（在 `:95` 已持仓分支**之前** → 满 3 只时连「已持仓加仓」也被拒，属已有缺陷，**本契约不改**，见 §八 Q-9） |
| 首仓返回 8 键 | `buy.py:149-158`：`{code, name, qty, price_cents, cost_total_cents, fee_cents, tax_cents, trade_date}` |
| 加仓返回 12 键 | `buy.py:112-125`：另含 `is_add_position=True, qty_new, cost_total_new_cents, cost_px_new_cents` |
| 参数合法性 | `account/settle_buys.py:117 def validate_plan(plan, index)` 只校验「键在不在 + qty 为正 + 加仓三键」，**不校验算术**（`:121-123` 明令禁止校验 `cost_px × qty == cost_total`） |
| 买单判成交 | `stockgroup/cli/settle_orders_fill.py:47 judge_orders(port, orders, as_of_text)`：买单先 `plan = _buy_plan(order)` (:82) → `validate_plan(plan, buy_index)` (:83)；`_judge_one` (:108) 读 `port.bars(code, as_of_text, 1)`，`if not bars or str(bars[-1]["trade_date"]) != as_of_text: return "deferred"` (:135-136 停牌顺延) |
| B 类 vs A 类判定 | `is_settleable(order)`（`account/settle.py:55`）= `price_cents is not None and deferred is False`。`_judge_one`:139-141 `if not is_settleable(order): open_cents=int(bar["open_cents"]); plan_price = open_cents if side == SIDE_BUY else None; return _judge_filled(..., open_cents, as_of_text, plan_price)`；:143-158 B 类：`touched = low_cents <= price_cents if side==买入 else high_cents >= price_cents`，未触及 → `"untouched"`，触及 → `_judge_filled(order, plan, code, side, price_cents, as_of_text, None)` |
| 执行日计划改写 | `_plan_for_day(plan, as_of_text, price_cents)` (:246-273)：`copy.deepcopy` → `day_plan["trade_date"]=as_of_text`（:270）→ `if price_cents is not None: day_plan["price_cents"]=price_cents`（:271-272）。**不重算 `cost_total_cents` / `fee_cents` / `tax_cents`**（docstring :259-260 明说） |
| 买入落库 | `_commit_buys` (:417-474) → `settle_buys(conn, account, plans, display_name, as_of_text, now_utc, quotes, commit)`（`settle_buys.py:697`），逐笔事务，`trade_date` 必须 == `as_of_text` 否则 `GateFailure` |
| 买单执行日 `trade_date` | `settle_buys` 要求 `plan["trade_date"] == as_of_text`；`_plan_for_day` 已改写为执行日 → **A 类买入成交时 fee/tax/cost_total_cents 仍是挂单日按参考价算的旧值**（见 §1.5 修法） |

### 1.2 接线点（写死，实现方不得另选）

在 `stockgroup/cli/trader_run.py::build_payload` 的 `:870 candidates = trader.scan_candidates(as_of, port)` 之后、`:884 return` 之前，调用**新模块** `stockgroup/cli/buy_orders.py`（本契约定名，实现方不得改名）：

```
stockgroup/cli/buy_orders.py
def build_buy_orders(
    trader: Any,                 # 策略实例（TraderBase 子类），提供 .buy(...)
    candidates: list[Candidate], # scan_candidates 的返回（已按策略排序）
    *,
    as_of: date,
    as_of_text: str,             # 'YYYY-MM-DD'
    cash_cents: int,             # build_payload 已算的当日可用现金（分）
    total_asset_cents: int,      # build_payload 已算的当日总资产（分）
    holdings: list[Holding],     # build_payload 的 load_holdings 返回
    port: HubDataPort,           # 只读行情端口（取收盘价、日K、估值、财务指标）
    next_date_text: str,         # 次一交易日 'YYYY-MM-DD'（见 §1.3）
    conn: Any,                   # 只读连接（plan_buy 加仓路径要读估值/指标）
) -> list[dict[str, Any]]:
```

职责边界：
1. 逐只候选调 `trader.buy(candidate, as_of, price_cents, cash_cents, total_asset_cents, held_codes, holding=..., bars=..., valuation=..., indicators=...)`，**返回的计划原样**放进 order 的 `plan` 子对象（不另算 qty/费、不重算、不改一个键）。`trader.buy` 返回 `None` → 该候选不挂单（不是错误）。
   - `price_cents`：候选的参考价 = `last_close_cents(port, candidate.code, as_of_text)`（`trader_run.py:646`），为 `None` 则该候选跳过（缺收盘价不得编价）。左长/右长有 `structure_cents` 的仍用收盘价作参考价（B 类挂单价 = 参考价，见 §1.4 与 §八 Q-2）。
   - `held_codes`：`[h.code for h in holdings]`；`holding=` 取 `holdings` 里同 code 的行（没有则 None）；`bars=` 取 `port.bars(code, as_of_text, config.LEFTLONG_MIN_BARS)`（加仓路径用，见 `buy.py:128-144`）；`valuation=` / `indicators=` 从 `port.valuation(code, as_of_text)` / `port.indicators(code, as_of_text)` 取（`port_impl.py` 已有方法）。
   - 现金/总资产在**每只挂单之间不递减**：挂单是计划，成交由 `settle-orders` 决定；同账户可能多只候选同时挂出（但满 3 只守卫会让第 2 只起 `plan_buy` 返回 None；见 §八 Q-9）。
2. 返回的每条 order 形态（**11 键，多出的 `plan` 是必须键**）：

```
{"code": str, "name": str, "side": "买入", "source": str, "op_type": str,
 "price_cents": int|None, "exec_date": str, "deferred": False, "reason": str,
 "close_reason": "", "qty": int, "plan": {...plan_buy 原样...}}
```
   键义对齐 `orders_payload`（`trader_view.py:146-176`）的 10 键，另加 `plan`。`qty` = `plan["qty"]`（买入股数，不是卖出语义）。`source` / `op_type` / `reason` 的填法：`source` = 策略标识（右交 `"右交-A"`、左长 `"左长-首仓"`/`"左长-加仓"`、右长 `"右长-候选"`，实现方按 `trader.trader_id` 与 `plan.get("is_add_position")` 填），`op_type` = `"买入"`，`reason` = `candidate.reason`，`close_reason` = `""`。
3. `deferred` 写死 `False`（B 类已定价：`price_cents` 非空 → `is_settleable` 真；A 类 `price_cents=None` → `is_settleable` 假，走开盘市价分支）。**A/B 之分不是独立字段**，就是 `price_cents` 空不空（`settle.py:55` 唯一判据，不得新写分派）。
4. `exec_date` = 次一交易日文本（`next_date_text`，见 §1.3）。
5. `build_payload` 返回 dict 新增 `"buy_orders"`? **不**。写死：`orders` 数组 = `orders_payload(decisions) + buy_orders`（卖出执行单在前、买入在后），键名仍 `"orders"`，**不新增顶层键**（`trader-contracts.md` §2.9：orders 只放次日会成交的挂单；`build_payload` 的顶层键是 cli-contracts 钉死的，不得扩）。
6. 禁止在 `trader_view.orders_payload` 内联算仓位/费率（`ledger-backfill-contracts.md` §五 分层铁律）；禁止在 `build_payload` 里写买单一套仓算。

### 1.3 `next_trading_day` 取法（待开发经理拍板，见 §八 Q-1）

系统只有 `prev_trading_day(conn, as_of_text)`（`trader_run.py:702`，SQL `SELECT max(trade_date) FROM bar WHERE kind='daily' AND trade_date < ?`），**没有** next 函数。建议新增（放 `trader_run.py`，与 `prev_trading_day` 同处）：

```
def next_trading_day(conn: Any, as_of_text: str) -> str | None:
    """SELECT min(trade_date) FROM bar WHERE kind='daily' AND trade_date > ?"""
```

返回 `None`（当日是库里最后一根 bar、无次日行情）时：`exec_date` 写 `""`（空串），order 照出。理由：挂单是「次日计划」，次日未入库时不知道日期，不编；`settle-orders` 判成交用 `--as-of` 位置参数（执行日），不读 `exec_date`（`settle_orders.py:163 _settle_step` 用 `as_of` 而非 order 的 exec_date），所以空串不影响执行链。**若开发经理裁定「必须用自然日推算（周一到周五→下一个工作日）」，则改法写进 `trader-contracts.md`，本契约不自行采用**（自然日推算在节假日会错，库里有 `bar` 日历可用，建议用上 SQL）。

### 1.4 B 类 vs A 类：哪些账户出哪种（写死，实现方不得自选）

| 账户 | 策略现行买入判据 | 挂单类别 | 样本（12-11） |
|---|---|---|---|
| `right`（右侧交易员） | `scan_candidates`（`right.py:614`）只返 A 级（六条全过）；挂单 = 次日开盘市价买入 | **A 类**：`price_cents=None`、`deferred=False`、`plan.price_cents=参考价`（12-11 收盘 4.24 → 424） | md `右侧交易员_复盘与挂单_20261211.md:49-53`：600930 华电新能 15,700 股、开盘价市价买入、参考价 4.24、含费 66,587.97、单笔上限 66,666.67 |
| `rightlong`（右侧长期持有） | `scan_candidates`（`rightlong.py:255`）产候选，但**无「满 3 只不进」以外的过滤**；`buy.py` 守卫满 3 只返回 None | B 类（`price_cents=参考价`，非空） | 12-11 md 挂单表两行是「条件监控」卖出（不进 orders，进 monitors，见 §二）；**candidate 30 只但 `plan_buy` 返回 0（持仓满 3/3，`buy.py:92-93`）** → 12-11 orders 买入侧 0 行 |
| `leftlong`（左侧长期持有） | `scan_candidates`（`leftlong.py:508`）；分批首仓 40%（`buy.py:137-139`，Q-35），加仓走 `addposition.check_add_position`（`buy.py:96-110`） | B 类（`price_cents=参考价`） | 12-11 md 写「无挂单」= orders 空（持仓满 3/3，候选 214 只全被 `:92-93` 拦）→ 与 program 一致 |

**A 类的 `plan.price_cents` 与 `order.price_cents` 的关系（写死）**：A 类 order 的 `price_cents=None`（`is_settleable` 假 → `_judge_one` 走开盘价分支），`order.plan.price_cents` = 挂单日参考价（收盘价），`order.plan` 的 `qty/cost_total_cents/fee_cents/tax_cents` 按参考价算（= md 的 15,700 股 / 66,587.97 含费）。执行日 `_plan_for_day` 只换 `price_cents` 为 `open_cents`（:271-272）——**此时 `cost_total_cents/fee_cents/tax_cents` 仍是参考价口径的旧值**，这是 §1.5 要修的缺口。

### 1.5 `settle_orders_fill.py` 需补的一处（A 类开盘价变化后费用重算）

**缺口（实测）**：`_plan_for_day`（:246-273）明说「A 类买单只换 `price_cents`，不重算 `cost_total_cents / fee_cents / tax_cents`」（:259-260 docstring）。12-11 样本：参考价 4.24 → qty 15,700、fee 1,997 分、cost_total 6,658,797 分；若 12-14 开盘 4.2450（md 的调整规则是「数量降为 15,600」，但程序不看 md；程序按 `plan.price_cents` 改价 → `cost_total_cents` 仍旧值）。买入落库 `_insert_buy_trade` 用 `plan["cost_total_cents"]`（`settle_buys.py:298` 区），现金 `_sync_cash` 也按 trade 表重放 → **成交价与含费金额、佣金不一致**。

**修法（写死，实现方按此，不许自行发明费率）**：在 `_plan_for_day` 的 `if price_cents is not None:` 分支（:271-272）之后，A 类（`order["deferred"] is False and order["price_cents"] is None`）必须重算：
```
amount_cents = price_cents * qty                       # 整数分
fee_cents    = ROUND_HALF_UP(amount_cents * config.FEE_RATE, 1分)   # FEE_RATE=0.0003
tax_cents    = 0                                       # 买入无印花税（卖出才 0.05%，config.FEE_RATE 是佣金率）
day_plan["cost_total_cents"] = amount_cents + fee_cents + tax_cents
day_plan["fee_cents"] = fee_cents
day_plan["tax_cents"] = tax_cents
```
与 `plan_buy`（`buy.py:149-158`）完全同式：`fee, tax = trader.compute_fees(SIDE_BUY, amount)`（`bp`/`account/fees.py` 的 `compute_fees`）→ `fee_cents = int((fee * 100).quantize(Decimal(1), ROUND_HALF_UP))`。实现方必须**调 `compute_fees` 而不是写 `× 0.0003`**（费率唯一出处是 `account/fees.py` + `config.FEE_RATE`）；`_plan_for_day` 已是 `cli/settle_orders_fill.py` 内函数，它没有 `trader` 对象——修法二选一：(a) 把 `trader` 传入 `_plan_for_day`（改签名，`_judge_filled` 与 `commit_fills` 已持 `account`/`trader_id`，可现造 trader），或 (b) 用 `config.FEE_RATE` 纯算（与 `compute_fees(SIDE_BUY)` 同值，但违背「费率唯一出处」铁律）。**本契约推荐 (a)**；若选 (b) 须在回执写明「费率取值唯一出处是 `config.FEE_RATE`，买入佣金 = `amount × FEE_RATE` 四舍五入到分」。此改动只动 `settle_orders_fill.py`（本契约允许改，见 §五），不动 `settle.py` / `settle_buys.py`。**这条修法是否接受，待开发经理拍板（§八 Q-2）**——若拒绝，则 A 类成交的 cost_total_cents 维持挂单日参考价口径，须在契约里把「不一致」写成已知缺陷。

### 1.6 G-1 验收判据（D-1..D-6，命令 + 期望）

前置：`$PY="D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"`；`PYTHONPATH="vendor;."`；副本 `tmp/w265/probe.db`（不写真库）。

| 编号 | 判据 | 命令 / 期望 |
|---|---|---|
| D-1 | `buy_orders` 模块存在且只被 `trader_run.build_payload` 调 | `grep -rn "build_buy_orders" stockgroup/ --include=*.py` → 命中 ≥ 2（定义 + `trader_run.py` 调用）；`grep -rn "plan_buy(" stockgroup/ --include=*.py \| grep -v "def plan_buy\|buy.py"` → 命中 0（`plan_buy` 只由 `traders/buy.py` 内 `base.buy` 调） |
| D-2 | 右交 12-11 样本：orders 1 行 600930，A 类 | `$PY -m stockgroup trader right 2026-12-11 --json --db tmp/w265/probe.db \| $PY -c "import json,sys;d=json.load(sys.stdin);o=[x for x in d['orders'] if x['side']=='买入'];print(len(o), o[0]['code'] if o else None, o[0]['price_cents'] if o else None, o[0]['plan']['qty'] if o else None, o[0]['plan']['cost_total_cents'] if o else None)"` → 期望 `1 600930 None 15700 6658797`（**实测已得** plan：`{'code':'600930','name':'华电新能','qty':15700,'price_cents':424,'cost_total_cents':6658797,'fee_cents':1997,'tax_cents':0,'trade_date':'2026-12-11'}`，见 `tmp/w265/calc_buy.py` 对 probe 副本的运行结果；与 md 66,587.97 一致） |
| D-3 | 右长 12-11：orders 买入侧 29 行（**2026-12-19 开发经理裁定订正**：probe 副本实测 rightlong 只持 600941/601398 两只、未满 3/3；30 只候选中 29 只经 `plan_buy` 产 B 类买单，仅 600519 贵州茅台一手超 1/3 上限不出单。原写「满仓 3/3 → 0 行」与实测持仓不符，作废）| `$PY -m stockgroup trader rightlong 2026-12-11 --json --db tmp/w265/probe.db \| $PY -c "import json,sys;d=json.load(sys.stdin);print(len([x for x in d['orders'] if x['side']=='买入']))"` → 期望 `29` |
| D-4 | 左长 12-11：orders 空（满仓 3/3 → `plan_buy` None）| 同上换 `leftlong` → 期望 `0` |
| D-5 | `orders` 键集合不变（无新顶层键）| `$PY -m stockgroup trader right 2026-12-11 --json --db tmp/w265/probe.db \| $PY -c "import json,sys;print(sorted(json.load(sys.stdin).keys()))"` → 与改前逐键相同（无 `buy_orders` / `monitors` 之外的新键；`monitors` 是 §二 新增键，改动后清单必含 `monitors`，不含 `buy_orders`） |
| D-6 | `settle-orders` 接到程序产出的买单不报缺 `plan` | 取 D-2 的 `orders` 写入副本 `tmp/.../20261211/trader_right_20261211.json`（`tmp_path` 替身，不写真 outputs）→ `$PY -m stockgroup settle-orders right 2026-12-14 --json --db tmp/w265/probe.db`（执行日若是 12-14 需要 bar 有 12-14；probe 副本 bar max 12-11 → 会 deferred 而非报缺 plan；**合法验收形态**：`filled`/`untouched`/`deferred` 任一出现 600930 且 `stderr` 无 `缺 plan 子对象`，退 0） |

---

## 二、G-2 `monitors` 条件监控与报告「条件监控」段

### 2.1 口径（照 `trader-contracts.md` §2.9 与裁定 §二，不重定义）

> **2026-12-31 开发经理裁定 #4 起：逐线分行**（覆盖本节原「每持仓一行、8 键、`line_cents` = 三条线的 max」口径，见 `trader-contracts.md` §2.9 口径变更段）。每持仓 **0–4 行**、固定顺序 `止损价 → 颈线 → 吊灯 → 5%线`、**9 键**：
> `{"code": str, "name": str, "side": "卖出", "line_cents": int, "line_type": str, "five_line_cents": int, "qty": int, "trigger_rule": str, "trigger_status": str}`
> - `line_cents` = **本行的线价**（止损价 = `holding.stop_price_cents`；颈线 = `holding.neckline_cents`；吊灯 = `rules.chandelier_line_cents(holding, conn)`；5% 线 = `holding.hard_stop_line_cents()`）；**线价 ≤ 0 的行不出**。原「`line_cents` = 三线 max、`line_type` = max 来源、三线全 0 该行不出」的写法**作废**（`rules.effective_stop_line` 仍用于 `apply_stops`，不再供 `monitors` 用）。
> - `line_type` = 本行线名，四值：`止损价` / `颈线` / `吊灯` / `5%线`（`5%线` 为新增第四值，只用于 monitors 载荷，**不落 `stopcount` 表**——该表检查约束仍只允许三值）。
> - `trigger_status` = `已触发` / `未触发`：前三线按甲规则（连续 `config.STOP_CONFIRM_DAYS` 日收盘低于该线，与 `base._pending_stop_line` 同一算法）；`5%线` 按乙规则（当日 `low_cents <= five_line_cents`）。**只作展示**，不改 `orders` 的去留。
> - `five_line_cents` / `qty` / `trigger_rule` 三键每行同值（`trigger_rule` 逐字不变）；`line_type == "5%线"` 的行 `line_cents == five_line_cents`（自检式）。

**以下为 2026-12-17 口径（已被上面覆盖，历史记录，不再作为验收依据）**：每持仓一行、8 键：`{"code": str, "name": str, "side": "卖出", "line_cents": int, "line_type": str, "five_line_cents": int, "qty": int, "trigger_rule": str}`。
- `line_cents` = `ratchet.effective_stop_cents(holding.stop_price_cents, holding.neckline_cents, rules.chandelier_line_cents(holding, conn), holding.cost_px_cents)`（`ratchet.py:87-115`；`rules.py:55`）。三线全 0 → 该行不出（`effective_stop_cents` 返回 0 = 不设线）。
- `line_type` = `line_cents` 来自哪条线：**取 `LINE_TYPES` 顺序（止损价 → 颈线 → 吊灯，`models.py:43`）中第一条「有效且值 == line_cents」者**；吊灯有效条件 = `chandelier > 0 且 > holding.cost_px_cents`（`effective_stop_cents` :113-114 的唯一门槛）。`effective_stop_cents` 只返回数值不返回线名 → **必须新增一个返回线名的函数**（见 §2.2），不得在调用方复算一套 max（会出现两套口径）。
- ↑ 旧口径结束。**实测（2026-12-31）**：`stockgroup/traders/rules.py:103 effective_stop_line` 全仓只有 `stockgroup/cli/monitors.py:60` 一个调用方；`stockgroup/traders/base.py:346-347` 的甲规则判定是**逐线独立**（`rules.neckline_cents(holding)` + `rules.chandelier_line_cents(holding, self.conn)` 传进 `_pending_stop_line`），**不经过** `effective_stop_line`。故 2026-12-31 起 `monitors_payload` 改用逐线取价后，`effective_stop_line` 将**零调用方**；是否保留/删除由后端在改 `monitors.py` 时一并决定（保留亦无害，但不得在 `monitors_payload` 里再调它）。
- `five_line_cents` = `Holding.hard_stop_line_cents()`（`models.py:153-176`，`ROUND_HALF_UP(cost_px × 0.95)`）。
- `qty` = `holding.qty`（全仓监控）。
- `trigger_rule` 字符串**逐字固定**：`"甲：连续 3 日收盘低于线→次日开盘卖；乙：盘中触及 5% 线按该价卖（跳空按开盘价）"`（全角冒号；`trader-contracts.md` §2.9 表）。
- `monitors` 不参与 `settle-orders` 成交判定、不写 carry、不进结算（裁定 §二）。
- `monitors` 为空必须如实为空（`[]`），不许占位行（§2.9）。
- legacy 产物不变（`cli/legacy_trader.py` 仍把条件监控行放 `orders`，A-16 期望 rightlong orders 2 / right 1 不变）。

### 2.2 产出函数（写死位置与签名）

放 `stockgroup/traders/rules.py`（已有 `chandelier_line_cents`、`neckline_cents` 两个「取线」函数，**不新增文件**）：

```
def effective_stop_line(
    holding: Holding, conn: Any,
    stop_price_cents: int | None = None,
    neckline_cents: int | None = None,
    chandelier_cents: int | None = None,
) -> tuple[int, str]:
    """返回 (line_cents, line_type)；线名取 LINE_TYPES 顺序第一条「有效且 == line_cents」者。
       三线全 0 返回 (0, "")。"""
```
> 实现方可把参数收成 `(holding, conn)` 两参、内部调 `chandelier_line_cents` / `effective_stop_cents`；签名核心是**返回 `(int, str)`**，且 `line_type` 的判定顺序 = `models.LINE_TYPES`。三线全 0 时返回 `(0, "")`，调用方据此不出行。

放 `stockgroup/cli/monitors.py`（新模块，避免 `trader_view.py` 超 600 行软指标；`trader_view.py` 当前约 320 行，也可放那里——**本契约推荐新模块**，因要 import `rules`/`models`/`ratchet`，`trader_view` 定位是纯序列化）：

```
def monitors_payload(holdings: list[Holding], conn: Any | None, bars_of: Callable[[str], list[dict[str, Any]]] | None = None,
                     low_of: Callable[[str], int | None] | None = None) -> list[dict[str, Any]]:
    """2026-12-31 起：每持仓最多 4 行（止损价 → 颈线 → 吊灯 → 5%线），每行 9 键（+trigger_status）。
       线价 ≤ 0 的行不出；conn 为 None 时吊灯线按 0；bars_of / low_of 供 trigger_status 判定。
       顺序 = holdings 原顺序。"""
```

> **2026-12-31 补注（trigger_status 的数据依赖）**：甲规则判定要日 K（`base._pending_stop_line` 从 bars 现算 streak），乙规则要当日 `low_cents`。故 `monitors_payload` **必须新增取数参数**（或改成接收 `port` 与 `as_of_text`）；实现不得把「拿不到 bars」当「未触发」静默（fail-closed：拿不到 → 抛/记 gap，不许写假状态）。`build_payload` 在 `:1010` 的调用点同步传参（`stockgroup/cli/trader_run.py:874 build_payload` 已有 `port` 与 `as_of` 可传）。

`build_payload` 在 `:887 holdings=...` 之后加 `"monitors": monitors_payload(holdings, conn, ...)`。`conn` 参数：`build_payload(conn, port, account, as_of, as_of_text)` 已有 `conn`（第一个参数），`port` 只读端口里有 `db_path` 但**不要走 port**，直接用 `conn`（`build_payload` 头 docstring 说明 conn 是只读连接）。

### 2.3 样本期望（12-11，对 `tmp/w265/probe.db` 实测，`tmp/w265/calc_monitors.py` 输出原文）

```
leftlong  002155 湖南黄金 qty 3500 line 1610 line_type '止损价' five 1574 raw {'止损价': 1610, '颈线': 1593, '吊灯': 0}
leftlong  600362 江西铜业 qty 2100 line 2731 line_type '止损价' five 2647 raw {'止损价': 2731, '颈线': 2713, '吊灯': 0}
leftlong  603659 璞泰来   qty 3300 line 1676 line_type '颈线'   five 1681 raw {'止损价': 1674, '颈线': 1676, '吊灯': 0}
rightlong 600941 中国移动 qty 600  line 10220 line_type '吊灯'  five 9692 raw {'止损价': 9780, '颈线': 10028, '吊灯': 10220}
rightlong 601398 工商银行 qty 7700 line 877  line_type '吊灯'  five 800  raw {'止损价': 815, '颈线': 849, '吊灯': 877}
```
**与 md 的已知差异**：md 12-11 写 600941 监控价 102.2054 元、601398 8.7660 元；program 对 seed 12-04 快照（`ratchet` chandelier 102200 / 87700 分）算得 102.20 / 8.77 元（分到分：md 的 .2054 是 BOT 精算到 4 位小数，program 是整数分，**口径差异不是 bug**，见 §八 Q-3）。**禁止**为了对 md 把 102.20 改成 102.2054。

### 2.4 报告侧（三处，写死改法）

1. `stockgroup/report/model.py`：`MonitorLine` dataclass（frozen, slots=True，现有 8 字段 `code,name,side,line_cents,line_type,five_line_cents,qty,trigger_rule`，`stockgroup/report/model.py:146-175`）**新增第 9 字段 `trigger_status: str`**（2026-12-31 裁定 #4）；`AccountSummary`（:231/:253）的 `monitors: tuple[MonitorLine, ...]` 类型不变（仍可为空元组），语义由「每持仓一行」改为「逐线分行」。
2. `stockgroup/report/model_build.py::build_account`（:48）：从 `payload["monitors"]` 装配 `monitors=tuple(MonitorLine(...) for item in payload["monitors"])`。**缺 `monitors` 键的旧 payload**：`payload.get("monitors", [])`（向后兼容；新 payload 必有该键）。
3. `stockgroup/report/brief.py::_render_account`（:193-238）：**在第四段 `_orders_table(account)` 之后**追加子段（不是新开第五段，十节标题 `BRIEF_SECTION_TITLES` `model.py:43-53` 写死不许动）：
   ```
   **第四段 · 次日交易计划（{model.as_of} 之后首个交易日）**
   ...
   _orders_table(account)
   ""
   "**条件监控（次日）**"
   ""
   _monitors_table(account)     # 空 → 返回 "无"
   ```
   `_monitors_table(account)`：`if not account.monitors: return "无"`（**只写「无」二字**，不写「无挂单」占位——§2.9「两段都为空必须如实为空」）；有行时表头 **新增「触发状态」列**：`| 代码 | 名称 | 监控线 | 线型 | 5% 线 | 数量 | 触发状态 | 触发规则 |`（逐线分行后每行是一条线，列名可由实现方按此调整，但「触发状态」列必须渲染；**空写无**与**渲染在第四段内**两条仍为硬判据）。`line_cents`/`five_line_cents` 用 `price_text`（分→元 2 位），`qty` 千分位，`trigger_status` 原样打印（`已触发` / `未触发`）。
4. **`wechat.py` 是否同步条件监控 → 待开发经理拍板（§八 Q-4）**。本契约推荐**不同步**：用户 12-11 拍板（团队记忆 cdf1）「微信推送只写各交易员总盈亏情况与明日操作计划两块……持仓表一律不写」——条件监控是持仓管理的派生，可归「明日操作计划」也可不归；若裁定同步，则在 `_render_account`（`wechat.py:73`）`_orders_block(account)` 之后加 `_monitors_block(account)`（空 → `"条件监控：无"`，与 `_orders_block` 的 `"次日交易计划：无挂单"` 措辞风格一致）。**本契约默认不改 `wechat.py`**。
5. **`BRIEF_SECTION_TITLES`（:43-53 十节）不动**：条件监控不是第 11 节（`brief.py:5` 注释「十节顺序固定」；加节等于改十节契约，须开发经理改 `trader-contracts.md`/报告契约）。

### 2.5 G-2 验收判据（D-7..D-11）

| 编号 | 判据 | 命令 / 期望 |
|---|---|---|
| D-7 | `build_payload` 返回含 `monitors` 键，**2026-12-31 起逐线分行**：每持仓 0–4 行、固定顺序 `止损价 → 颈线 → 吊灯 → 5%线`、线价 ≤ 0 的行不出；`monitors` 按 `(code, line_type)` 去重计行，每持仓不得出现同一 `line_type` 两行 | `$PY -m stockgroup trader rightlong 2026-12-11 --json --db tmp/w265/probe.db \| $PY -c "import json,sys;d=json.load(sys.stdin);print([(m['code'],m['line_type'],m['line_cents'],m['trigger_status']) for m in d['monitors']])"` → 期望（**按新口径复跑后的实测待确认，下列只给应成立的结构**）：① 每行 `line_type in {'止损价','颈线','吊灯','5%线'}`；② 5% 线行必有且 `line_cents == five_line_cents`；③ 右长 12-11 的 600941 三线 `trigger_status` 各自算（§2.3 旧值 9780/10028/10220 是 **seed 12-04 快照**，**MA60 颈线须按 12-11 bars 现算、值不在本契约预判**）；④ `right` 账户 0 行；⑤ 每持仓行按 `LINE_TYPES + ('5%线',)` 顺序排列。**原 2/3/0（每持仓一行）是旧口径，已作废**（见 `trader-contracts.md` §2.9 口径变更）|
| D-7b | 12-30 实跑复现（需求 A-04）| 600941 四行：止损价 9780 / 颈线 10325（MA60）/ 吊灯 10220 / 5% 线 9692，各自 `trigger_status` 独立；`line_type == "5%线"` 行 `line_cents == five_line_cents` |
| D-7c | `stopcount` 表 `line_type` 检查约束**未被扩成四值** | `grep -n "ck_stopcount_line_type" specs/001-stockgroup-pipeline/data-model.md` → 仍 `IN ('止损价', '颈线', '吊灯')`（5% 线不落 stopcount）|
| D-8 | monitors **9 键**逐字、trigger_rule 固定文本、trigger_status 两值 | `$PY -c "...print(sorted(d['monitors'][0].keys()))"` → `['code','five_line_cents','line_cents','line_type','name','qty','side','trigger_rule','trigger_status']`（2026-12-31 加第 9 键）；`trigger_rule == "甲：连续 3 日收盘低于线→次日开盘卖；乙：盘中触及 5% 线按该价卖（跳空按开盘价）"`；`trigger_status in {'已触发','未触发'}` |
| D-9 | `settle-orders` 不消费 monitors | `grep -rn "monitors" stockgroup/cli/settle_orders*.py` → 0 命中（若实现方在 `_load_prev_orders` 里误把 monitors 当 orders 读即红） |
| D-10 | brief 第四段内出现「条件监控」且空账户写「无」 | 单测：造 payload 无 monitors / 有 2 行，调 `render_brief(model)` → `"**条件监控（次日）**"` 出现于该账户第四段；空时该段后紧跟 `"无"`；**十节标题 `BRIEF_SECTION_TITLES` 逐字不变**（既有测试 `tests/unit/test_brief.py` 若逐字比对十节，必须仍过） |
| D-11 | 既有 10 节订单/持仓/微信测试不回归；`BRIEF_SECTION_TITLES` 长度仍 10 | `PYTHONPATH="vendor;." $PY -m pytest tests/unit/test_brief.py tests/unit/test_report_model.py tests/unit/test_wechat.py -q` → 0 failed（基线：全部 passed；实现前先跑一次记基线） |

---

## 三、G-3 棘轮每日刷新（`RATCHET_UPDATE_SQL` 接入）

### 3.1 现状（实测）

- `stockgroup/account/ratchet.py:30-34`：`RATCHET_UPDATE_SQL = "UPDATE ratchet SET peak_close_cents = :peak_cents, peak_date = :peak_date, chandelier_cents = :chandelier_cents, updated_at = :updated_at WHERE code = :code AND account_id = :account_id AND peak_close_cents < :peak_cents"`。**全仓 grep 命中 1 次（仅定义处，零业务调用）**。
- 已有纯函数：`is_new_peak(new_close_cents, peak_close_cents)`（:37-43，`new > peak + PEAK_EPSILON`，`PEAK_EPSILON` 在 :26 定义）；`chandelier_cents(peak_close_cents, atr_cents)`（:60-80，`peak − 3×ATR`，`ROUND_HALF_UP` 到分，≤0 返回 0）。
- 写入方仅两处：`settle_buys._insert_ratchet`（:460-500，首仓买入日 `peak=买入日收盘价`、`chandelier = chandelier_cents(peak, atr)`）；`settle._drop_line("ratchet", ...)`（:140 清仓删行）。**无每日刷新**。
- 真库 ratchet 5 行（seed 12-04 快照）：leftlong 002155 peak 1800 @12-03 ch 1549；600362 3038 @12-03 2655；603659 1827 @12-01 1594；rightlong 600941 10968 @11-26 10220；601398 940 @11-20 877。
- 12-11 实测（`tmp/w265/calc_atr.py` 对 probe 副本，ATR14 Wilder 用 `n=250` 根）：002155 atr 86 last 1756（< peak 1800）；600362 atr 122 last 2950（< 3038）；603659 atr 66 last 1759（< 1827）；600941 atr 236 last 10535（< 10968）；601398 atr 22 last 893（< 940）→ **12-11 全部未创新高 → 刷新不改任何行**（正确行为：不写 `updated_at`）。

### 3.2 函数与放置（写死）

新模块 `stockgroup/account/ratchet_refresh.py`（不动 `ratchet.py` 的纯函数；`ratchet.py` 现有 115 行，也可把 `refresh_ratchet` 追加到 `ratchet.py`——**本契约推荐新模块**，理由：`refresh_ratchet` 要 `conn` + 行情端口，属「写路径」，与纯计算 `ratchet.py` 分层）：

```
from stockgroup.account.ratchet import RATCHET_UPDATE_SQL, is_new_peak, chandelier_cents, PEAK_EPSILON

def refresh_ratchet(
    conn: Any,           # 已打开连接（PRAGMA foreign_keys=ON 由 db.connect 置）
    account_id: str,
    holdings: list[Holding],   # 该账户在手持仓（load_holdings）
    port: Any,          # 行情端口（取 close 与 ATR14）
    as_of_text: str,    # 'YYYY-MM-DD'（当日）
    now_utc: str,       # 'YYYY-MM-DD HH:MM:SS'
) -> list[dict[str, Any]]:
    """对每持仓：close = port.bars(code, as_of_text, 1)[-1].close_cents（须 trade_date==as_of_text，停牌跳过）；
       读 ratchet 行（无行 → skip，不得新建）；is_new_peak(close, peak) 为真 → atr14 = _atr14(bars) →
       chandelier = chandelier_cents(close, atr14) → conn.execute(RATCHET_UPDATE_SQL, {...}) 一行；
       否则不写（不碰 updated_at）。返回 new_peak 的 receipts（旧峰值、新峰值、新吊灯、日期）。"""
```

规则（写死，实现方不得自选）：
1. **只上不下**：`peak_close_cents` 只能由 `RATCHET_UPDATE_SQL` 的 `WHERE peak_close_cents < :peak_cents` 保证单调；`is_new_peak` 先判再写（两道保险）。
2. `peak_date` = `as_of_text`；`chandelier_cents` = `chandelier_cents(new_peak, atr14)`（`ratchet.py:60`，`peak − 3×ATR`，`config.CHANDELIER_ATR_MULTIPLE=3`）；`updated_at` = `now_utc`。
3. **未创新高不写**（包括不更新 `updated_at`）：否则「刷新」会变成每天改 `updated_at`，把「哪天真正刷新过」抹掉。
4. **ATR 取法（待开发经理拍板，§八 Q-5）**：`_atr14` 需要至少 `config.ATR_WINDOW+1 = 15` 根（`rightlong.py:38 ATR_BARS=15`）；`buy_quotes`（`trader_run.py:198-232`）取 `bars(code, as_of, ATR_BARS)`（截至买入日，`as_of` = 买入日）做初值。刷新日用 `port.bars(code, as_of_text, config.ATR_WINDOW + 1)`（15 根）；**禁止**用 250 根重算（与初值口径不一致）。实测 15 根 vs 250 根 ATR 可能差 1~2 分，会反映到 chandelier 上——实现方须在回执写明所用根数与初值一致。
5. 停牌（末根 `trade_date != as_of_text`）：跳过，不写（不推进 peak_date）。
6. `ratchet` 行缺失（无行）：跳过，**不新建**（新建只在 `settle_buys._insert_ratchet` 首仓时做）。
7. **触发入口（待开发经理拍板，§八 Q-6）**：本契约推荐在 `trader --commit` 的落库段**之后**（`trader_run.run_trader` 的 `if args.commit:` 块里、`_commit_sells` 之后）调用 `refresh_ratchet`；`run --commit` 经 `_do_one_trader` → `_commit_one_trader` 走同一路径（`runner.py:799-834` 转调 `trader_run._commit_sells`；刷新调用须同步加到 `_commit_one_trader` 或抽成 `trader_run.commit_one(...)` 供两处共用——**不得两处各写一份刷新**）。**不加 `--commit` 时一行不写**（P-2）。`settle-orders --commit` 不改（`settle_orders.py` 的 `_settle_step` 已有 `commit` 分支，但刷新应在日终 `trader --commit` 做，不在成交判定里做；理由：刷新是「收盘后按当日收盘价看是否新高」，与成交无关）。

### 3.3 G-3 验收判据（D-12..D-15）

| 编号 | 判据 | 命令 / 期望 |
|---|---|---|
| D-12 | `refresh_ratchet` 只在创新高时写 | 单测（`tmp_path` 副本库）：造 holding + ratchet peak=1000 的两只票，当日 close 一只 1100（新高）一只 900（未新高）→ 跑 `refresh_ratchet` → `SELECT peak_close_cents, peak_date, chandelier_cents, updated_at FROM ratchet WHERE code=?`：新高行 peak=1100、peak_date=当日、chandelier=1100−3×atr；未新高行四列**完全不变**（含 `updated_at`） |
| D-13 | 12-11 真库副本上刷新不改任何行（全部未新高） | 对 `tmp/w265/probe.db` 跑 12-11 的刷新（原型或实现后的函数）→ `SELECT count(*) FROM ratchet WHERE updated_at > '2026-12-11'` = 0；ratchet 5 行内容与刷新前逐列相等 |
| D-14 | 强制停牌日不写 | 造一只末根 `trade_date != as_of` 的持仓 → 跑刷新 → 该行不变、无异常 |
| D-15 | 只上不下（跑两次幂等） | 第一次写完后 `updated_at` 设 T1 → 第二次同参数跑 → 行内容不变（`peak_close_cents < :peak_cents` 拦下） |

---

## 四、G-4 `stopcount` 逐日累加（甲类三线各自计数的持久化）

### 4.1 现状（实测）

- 表结构（`data-model.md:259-280`）：`stopcount(id, code, account_id, line_type, below_days, last_date, created_at, updated_at)`；`line_type ∈ ('止损价','颈线','吊灯')`；`below_days >= 0`；唯一索引 `(code, account_id, line_type)`；**每持仓固定 3 行**（买入时 `settle_buys._insert_stopcount:512-545` 一次插 3 行 `below_days=0, last_date=买入日`）；清仓 `settle._drop_line("stopcount", ...)`（:141）删 3 行；**加仓不碰 stopcount**（`settle_buys.write_one_plan` 加仓路径不调 `_insert_stopcount`）。
- 判定侧 `_pending_stop_line`（`base.py:371-418`）**不读 stopcount 表**，从 `bars = data.bars(code, as_of_text, config.STOP_CONFIRM_DAYS)`（`base.py:316`，只取 3 根）倒推连续 `close < limit` 的根数（:400-409），≥ 3 → 触发（:359-367 回报 `deferred=True, price_cents=None` 的次日开盘卖）。`limit <= 0` 的线跳过（:398-399）；三线独立（:391-396）。
- 12-11 真库 stopcount 15 行（5 持仓×3 线）全 `below_days=0, last_date='2026-12-04'`（seed 12-04 快照）。
- 12-05~12-11 五只持仓三线 `below_days` 全 0（12-11 收盘价 vs 各线：002155 1756 vs 1610/1593；600362 2950 vs 2731/2713；603659 1759 vs 1674/1676；600941 10535 vs 9780/10028/10220；601398 893 vs 815/849/877——全部高于各线 → 连续跌破 0 日，与现状 0 一致在 0 上碰巧不冲突）。
- 全仓无 `UPDATE stopcount` 语句（grep 仅 `settle_buys.py:534 INSERT INTO stopcount` 与 `settle.py` 的 `_drop_line` `DELETE FROM stopcount`）。

### 4.2 函数与规则（写死）

新模块 `stockgroup/account/stopcount.py`（或放进 `ratchet_refresh.py` 同文件；**本契约推荐并入 `ratchet_refresh.py` 一文件两个函数**，因为它们同属「收盘后日终写」；若实现方要分开也接受，但验收按函数名 `refresh_stopcount` 判）：

```
def refresh_stopcount(
    conn: Any,
    account_id: str,
    holdings: list[Holding],
    port: Any,
    as_of_text: str,
    now_utc: str,
) -> list[dict[str, Any]]:
```

规则（写死）：
1. 对每持仓，三线值：`止损价=holding.stop_price_cents`、`颈线=holding.neckline_cents`、`吊灯=rules.chandelier_line_cents(holding, conn)`（**注**：这里用 `rules.chandelier_line_cents` 的「> 含费成本才 live」口径；与 `_pending_stop_line` 的 `chandelier_line_cents` 入参同源——`base.py:316` 区由 `rules.chandelier_line_cents(holding, conn)` 传入）。`limit <= 0` 的线：该行 `below_days` 保持、`last_date` 也不动（**「该线不设」不是「收盘站回线上」；实现方不得把「线为 0」当「收回归零」**）。
2. 当日 close：`bars = port.bars(code, as_of_text, 1)`，`bars[-1]["trade_date"] == as_of_text` 才计；停牌 → 跳过（不更新 `below_days`、不更新 `last_date`；**是否推进 `last_date` 待拍板 §八 Q-7**，本契约建议不推进——「最后一次判定日」只记有行情的交易日）。
3. 计数：`close < limit` → `new_below = old_below_days + 1` 且 `last_date = as_of_text`；`close >= limit` → `new_below = 0` 且 `last_date = as_of_text`（**收回即归零**，`data-model.md:262,269`）。写 `UPDATE stopcount SET below_days=?, last_date=?, updated_at=? WHERE code=? AND account_id=? AND line_type=?`。
4. 与 `_pending_stop_line` 的关系：**不动 `_pending_stop_line`**（判定仍从 3 根 bars 现算，保证 `trader --json` 只读不依赖表状态；`ledger-write-contracts` §3.4 注「判定侧从 bar 现算」）。刷新只维护表，两个路径的计数必须在同一日对同一持仓给出同一结果（实现方须写一条测试：造 bars 连续 2 日破线 → 表 `below_days=2`；造 3 日 → 表 3 且 `apply_stops` 返回甲类 `deferred=True` 决策）。
5. 行缺失（持仓从 seed 来但表无行，比如 12-05~12-11 的回填种子之前）：**跳过不新建**（新建只归 `_insert_stopcount`）；跳过并记 receipt `"missing"`，不抛（`ratchet_refresh` 同款）。
6. **是否补跑 12-05~12-11**：待开发经理拍板（§八 Q-8）。本契约默认**不补跑**（历史区间由 seed 12-04 快照覆盖，12-05~12-11 都是 0 日 → 补跑无值差；但 12-08 的棘轮峰值若真新高会被补写——实测 12-11 未新高、12-05~12-11 期间 002155 峰值在 BOT 12-08 上移过（见 W260 契约 §3.4 记载「12-08 峰值上移写不进」），**补跑需逐日重放到 12-11，判定哪几日真新高**——不在本契约范围，属可选的回填修正）。
7. 触发入口同 §3.2 第 7 条（与 `refresh_ratchet` 同块调用）。

### 4.3 G-4 验收判据（D-16..D-19）

| 编号 | 判据 | 命令 / 期望 |
|---|---|---|
| D-16 | 连续跌破累加、收回归零 | 单测（`tmp_path` 副本库）：holding 3 线值 1000/1100/1200 + 当日 close 900 → 跑 `refresh_stopcount` → 三行 `below_days=1, last_date=当日`；再跑 close 1200 → 三行 `below_days=0` |
| D-17 | 三线各自计数不串 | holding 止损价 1100、颈线 1000，close 1050 → 止损价行 `1`、颈线行 `0`（若实现把三线合并成「有效防线一个计数」即红）。**2026-12-19 开发经理裁定订正**：原写「止损价 1000、颈线 1100 → 止损价 1、颈线 0」与 §4.2 规则 3「close < limit 累加」相反，按规则 3 应为止损价 0、颈线 1；经线值对调后括号核心意图不变 |
| D-18 | 与 `_pending_stop_line` 同日同结果 | 造连续 3 日 close 低于止损价 → 表 `below_days=3`；`trader.apply_stops(holdings, as_of, port)` 返回该票 `deferred=True, price_cents=None` 的甲类决策（指令名含「甲-止损价」）|
| D-19 | 12-11 真库副本跑刷新：`below_days` 全 0、有行情日 `last_date` 推进到 2026-12-11 | 同 D-13 形态：`SELECT count(*) FROM stopcount WHERE below_days <> 0` 跑前 0、跑后 0；`SELECT count(*) FROM stopcount WHERE last_date = '2026-12-11'` 跑后 = **12**（15 行 − 左长 3 行吊灯线未生效，`chandelier_line_cents` ≤ 含费成本，按 §4.2 规则 2「线为 0 不动」，`last_date` 留 2026-12-04）；**2026-12-19 开发经理裁定订正**：原写「跑后 `last_date <> '2026-12-04'` 为 0」与 §4.2 规则 3「有行情日 close >= limit → below_days=0 且 last_date=当日」矛盾；Q-7 只定停牌日不推进，有行情日站回线上应推进 `last_date`）|

---

## 五、实现前置依赖 / 归属文件 / 是否阻塞序 6 通过

| 缺口 | 实现前置依赖 | 归属文件（改动范围） | 阻塞序 6 通过 |
|---|---|---|---|
| G-1 | ① D-1 前 grep 基线；② `next_trading_day` 取法拍板（§八 Q-1）；③ A 类费用重算拍板（Q-2）| 新建 `stockgroup/cli/buy_orders.py`；改 `stockgroup/cli/trader_run.py`（`build_payload` `:884-893` 区加 `"orders"` 拼接、新增 `next_trading_day` 函数区 `:702` 旁）；改 `stockgroup/cli/settle_orders_fill.py`（`_plan_for_day` 及调用链，A 类重算）；新增测试 `tests/unit/test_buy_orders.py`；扩 `tests/unit/test_settle_orders.py`（A 类费用重算用例）| **是** |
| G-2 | ① ~~`effective_stop_line` 返回 `(int, str)`~~ → **2026-12-31 裁定 #4 改为逐线分行 9 键**（`line_type` 四值含 `5%线`、新增 `trigger_status`）；② 样本期望按新口径（D-7/D-7b）；③ wechat 拍板（Q-4）；④ brief 新段落点（子段）+ 触发状态列 | 改 `stockgroup/traders/rules.py`（新增 `effective_stop_line`）；新建 `stockgroup/cli/monitors.py`（`monitors_payload`）；改 `stockgroup/cli/trader_run.py`（`build_payload` 加 `"monitors"`）；改 `stockgroup/report/model.py`（`MonitorLine` + `AccountSummary.monitors`）；改 `stockgroup/report/model_build.py`（`build_account` 装配）；改 `stockgroup/report/brief.py`（`_render_account` 第四段追加 `_monitors_table`）；可选改 `stockgroup/report/wechat.py`（Q-4 拍板后再动）；新增/扩测试 `tests/unit/test_monitors.py`、`test_brief.py`、`test_report_model.py` | **是** |
| G-3 | ① ATR 根数拍板（Q-5）；② 触发入口拍板（Q-6）；③ `chandelier_cents` 函数复用（不改 `ratchet.py`）| 新建 `stockgroup/account/ratchet_refresh.py`（`refresh_ratchet`）；改 `stockgroup/cli/trader_run.py`（`run_trader` 的 `--commit` 块调用）；改 `stockgroup/pipeline/runner.py`（`_commit_one_trader` 或抽共用函数同步调用）；新增测试 `tests/unit/test_ratchet_refresh.py` | **否**（不改 payload；但影响 §2.3 的吊灯线值，见注） |
| G-4 | ① 停牌日 `last_date` 拍板（Q-7）；② 是否补跑（Q-8）；③ 入口同 G-3 | 新建 `stockgroup/account/stopcount.py` 或并入 `ratchet_refresh.py`（`refresh_stopcount`）；改 `trader_run.py` / `runner.py`（同 G-3 调用点）；新增测试 `tests/unit/test_stopcount_refresh.py` | **否**（`_pending_stop_line` 现算）|

**注（G-3 与 G-2 的耦合）**：`monitors.line_cents` 的吊灯线取 `ratchet.chandelier_cents`，若 G-3 未上线，该值停在 seed 12-04 快照（`600941` 10220 / `601398` 877 分），与 12-11 实际应得值（若 12-05~12-11 期间有新高则不同；实测 12-11 未新高 → 12-11 当日值相同）。**实现顺序建议：G-1、G-2 先（序 6 门禁），G-3、G-4 随后**。G-3/G-4 落地后再复跑（若期间有新高的交易日，`monitors` 值会变）。

**另需开发经理改的文件（本契约不碰）**：
- `specs/001-stockgroup-pipeline/contracts/trader-contracts.md` §2.9（L675「实现归属」写「由后续契约（W265）定接口后实现」→ 应改为「接口见 `daily-write-gaps-contracts.md` §一~§四」）；若 Q-1/Q-5/Q-6 拍板落在 `trader-contracts.md` 也由开发经理改。
- `specs/001-stockgroup-pipeline/contracts/cli-contracts.md`（若 Q-1 改为自然日推算或命令 6 `trader` 的 `--json` 增加 `monitors` 键需补字段表——**本契约按「`--json` 是 `build_payload` 整包输出、新增 `monitors` 键即自动出现在 `--json` 里」处理，`cli-contracts.md` 命令 6 的字段表需补一行 `monitors`，由开发经理改**）。
- `docs/运维/替换顺序表_20261208.md:57`（序 6 状态注记可补「W265 契约已出；G-1/G-2 派工后」）。

---

## 六、实现任务拆分建议（供开发经理派工）

按「一次派工一个可独立验收的单元」拆：

| 建议任务 | 范围 | 验收 | 依赖 |
|---|---|---|---|
| T-1（G-2 监控函数 + payload）| 2026-12-31 起改为：`cli/monitors.py::monitors_payload` **逐线分行 9 键**（止损价/颈线/吊灯/5%线，含 `trigger_status`；`effective_stop_line` 不再调用）+ `build_payload` 加 `"monitors"` 并给 `monitors_payload` 传 bars/low 取数参数 + 报告侧 `MonitorLine` 加 `trigger_status` 字段 | D-7、D-7b、D-7c、D-8 | 无（只读）|
| T-2（G-2 报告段）| `report/model.py` `MonitorLine` 加 `trigger_status`；`model_build.build_account` 传该字段；`brief._render_account` 的 `_monitors_table` 加「触发状态」列；wechat 按 Q-4 不动 | D-10、D-11 | T-1（字段来源）|
| T-3（G-1 买入挂单生产者）| `cli/buy_orders.py::build_buy_orders` + `trader_run.build_payload` 拼 `orders` + `next_trading_day`（按 Q-1）| D-1、D-2、D-3、D-4、D-5、D-6 | 无（`trader.buy` 已有）|
| T-4（G-1 A 类费用重算）| `settle_orders_fill._plan_for_day` 及调用链（按 Q-2 裁定）| 扩 `test_settle_orders.py`：A 类开盘价 4.2450 → fee/cost_total 按 `compute_fees` 重算 | T-3（要程序产出的 A 类样本）|
| T-5（G-3 棘轮刷新）| `account/ratchet_refresh.py::refresh_ratchet` + `trader_run` / `runner` 调用点（按 Q-5/Q-6）| D-12~D-15 | T-1 不需要；与 T-3/T-4 独立 |
| T-6（G-4 stopcount 累加）| `account/stopcount.py`（或同文件）`refresh_stopcount` + 调用点（按 Q-7/Q-8）| D-16~D-19 | T-5 同调用点，建议同派或紧随 |

**谁做**：技术架构师只出本契约；实现由后端开发工程师（T-1~T-6），测试由测试工程师独立验收；**本契约不改 `stockgroup/` 任何文件**。

---

## 七、对 `ledger-backfill-contracts.md` §4.2 B-4 的笔误修正（已在本 W265 落改）

原 `ledger-backfill-contracts.md:137`：
> `cash = 20000000 + Σcost_total_cents(买, 非NULL) − Σnet_proceeds_cents(卖, 非NULL)`；实测例 `20000000+19073473−6330931 = 7257458`

按裁定 §四 #1 改为：
> `cash = 20000000 − Σcost_total_cents(买, 非NULL) + Σnet_proceeds_cents(卖, 非NULL)`；实测例 `20000000−19073473+6330931 = 7257458`（三式：rightlong `20000000−19073473+6330931 = 7257458`；leftlong `20000000−61316089+41397264 = 81175`；right `20000000−0+0 = 20000000`）

已在本 W265 一并修改 `specs/001-stockgroup-pipeline/contracts/ledger-backfill-contracts.md:137` 正文（不只是本契约记录），修改后行内容含 `20000000 − Σcost_total_cents(买, 非NULL) + Σnet_proceeds_cents(卖, 非NULL)`。

---

## 八、需拍板项（不自行决定；每条给建议默认）

| # | 问题 | 建议默认 | 影响面 |
|---|---|---|---|
| Q-1 | `next_trading_day` 取法：`SELECT min(trade_date) FROM bar WHERE kind='daily' AND trade_date > ?`，无次日 → `exec_date=""`；还是自然日推算工作日 | 用 SQL 取 bar 日历；无次日写 `""` | G-1 `exec_date` |
| Q-2 | A 类买单执行日 `_plan_for_day` 是否重算 `fee/tax/cost_total_cents`（用 `compute_fees` 还是 `config.FEE_RATE`）| 重算，调 `compute_fees(SIDE_BUY, amount)`（改 `_plan_for_day` 签名传入 trader 或改调用链） | G-1 成交金额一致性 |
| Q-3 | md 12-11 的 102.2054 / 8.7660（4 位小数）vs program 102.20 / 8.77（整数分）差异是否接受为「口径差异」| 接受，判据取 program 整数分（`probe.db` 实测）| 序 6 比对 monitors 的容差 |
| Q-4 | `wechat.py` 是否同步条件监控（用户 12-11 拍板微信只写总盈亏 + 明日操作计划）| 不同步（默认不改 `wechat.py`）| G-2 报告侧 |
| Q-5 | 棘轮刷新 ATR 根数：15 根（`ATR_WINDOW+1`）还是 250 根 | 15 根（与 `buy_quotes` 初值同口径） | G-3 吊灯线 |
| Q-6 | 棘轮/stopcount 刷新触发入口：`trader --commit` + `run --commit` 落库段之后（同块调用）；还是 `settle-orders --commit` | `trader --commit`/`run --commit` 的落库段之后；不加 `--commit` 不写 | G-3/G-4 写入口 |
| Q-7 | 停牌日 `stopcount.last_date` 是否推进 | 不推进（无行情不判定） | G-4 |
| Q-8 | 是否补跑 12-05~12-11 的棘轮/stopcount（12-08 002155 峰值上移是否要程序补写）| 不补跑（W260 裁定回填只入 12-04 快照）| 历史表值 |
| Q-9 | 满仓 3 只时 `plan_buy` 把「已持仓加仓」也拒（`buy.py:92-93` 在已持仓分支之前）——是否属缺陷必修 | 登记为既有缺陷，本契约不改；另派或并入 T-3 | 左长加仓能力（现状满仓即无法加仓） |

---

## 九、验证记录（本次 W265 实际执行过的命令与输出）

| 命令 | 输出要点（原文） |
|---|---|
| `PYTHONPATH="." $PY -X utf8 tmp/w265/calc_monitors.py`（对 `tmp/w265/probe.db`）| 5 行，见 §2.3 原文（leftlong 3 行、rightlong 2 行）|
| `$PY -X utf8 tmp/w265/calc_atr.py`（`PYTHONPATH="."`）| 5 仓 atr14/last：002155 86/1756、600362 122/2950、603659 66/1759、600941 236/10535、601398 22/893；均未新高 |
| 真库只读 SQL | trade 25 / holding 5 / ratchet 5 / stopcount 15；bar max 2026-12-11；account cash rightlong 7257458、leftlong 81175、right 20000000 |
| `PYTHONPATH="." $PY -m stockgroup -h \| grep -c "^    [a-z]"` | 17 |
| `$PY -X utf8 tmp/w265/calc_buy.py`（对 probe 副本）| 右交 600930 plan：qty 15700、price_cents 424、cost_total 6658797、fee 1997、tax 0、trade_date 2026-12-11；右长/左长 plan 0（满仓）|
| `grep -rn "RATCHET_UPDATE_SQL" stockgroup/` | 1 命中（仅 `ratchet.py:30` 定义）|
| `grep -rn '"side": "买入"' stockgroup/ --include=*.py` | 0 命中 |
| `grep -rn "INSERT INTO stopcount\|UPDATE stopcount" stockgroup/` | `settle_buys.py:534` INSERT；`settle._drop_line` DELETE；0 UPDATE |

（未执行：T-1~T-6 的实现与验收命令——属实现派工后；12-11 的 `settle-orders` 对程序产出买单、`run --commit` 刷新——**未实测**，已在 D-6 标注为「合法验收形态」而非已通过。）

---

## 十、本契约明确不做的事

1. 不改 `stockgroup/` 任何业务代码（本 W265 只写契约文档与回执）。
2. 不改 `settle.py` / `settle_buys.py`（`ledger-write-contracts.md:453`）。
3. 不加子命令（17 章不变）、不改 `run` 的阶段数（七阶段）。
4. 不改 `BRIEF_SECTION_TITLES` 十节标题与顺序。
5. 不改 `trader-contracts.md` / `cli-contracts.md` / `替换顺序表`（开发经理文件，仅在 §五 列需改清单）。
6. 不补跑历史（12-05~12-11）、不重做 W241/W259/W260/W263 已通过的结论。
7. 不碰真库 `data/stockgroup.db`（全部实测在 `tmp/w265/probe.db` 副本上只读）；不写 `data/outputs/`、`data/collect/`、`D:\AI文档\BOT`。
