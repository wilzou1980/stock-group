# 交易员契约（共享基类 + 三个策略插件）

**依据**：需求 §1.1 原文「三位交易员共享一套止损/报账/仓位逻辑，必须是一个共享基类 + 三个策略插件，不能各写一遍」。

---

## 一、分层原则

| 层 | 文件 | 谁能改 |
|---|---|---|
| 共享基类 | `traders/base.py` | **只有架构层改**；任何判据/阈值改动必须走口径版本表 |
| 三个插件 | `traders/rightlong.py`、`leftlong.py`、`right.py` | 各策略负责人改，**只能实现 `scan_candidates` 与 `should_exit`** |
| 账户与账务 | `account/ledger.py`、`account/ratchet.py` | 架构层；插件不得 import |

**插件禁止覆盖的基类方法**（违反即架构破坏，由测试拦）：

```
apply_stops / calc_position_size / buy / sell / report / compute_fees / check_t_plus_1 / check_ban_period
```

**验证命令**（期望为空输出）：
```bash
python -c "
import inspect
from stockgroup.traders import rightlong, leftlong, right
allowed = {'scan_candidates', 'should_exit'}
for mod in (rightlong, leftlong, right):
    for name, obj in vars(mod).items():
        if inspect.isclass(obj) and issubclass(obj, TraderBase) and obj is not TraderBase:
            extra = set(vars(obj)) - allowed - {'__module__','__qualname__','__doc__','_plugin_name'}
            assert not extra, f'{obj.__name__} 越权覆盖: {extra}'
print('插件覆盖检查通过')
"
```

---

## 二、基类接口（`traders/base.py`）

```python
class TraderBase(ABC):
    """交易员基类。止损甲乙丙、费用、T+1、仓位、报账在此实现，三个插件不得重写。"""

    # 插件必须声明的类属性
    trader_id: ClassVar[str]       # 'rightlong' / 'leftlong' / 'right'
    display_name: ClassVar[str]    # 中文名，进报告

    # 数据库连接：由调用方在构造后赋值（看 §2.4 ①），基类不自己连库、不设默认值
    conn: sqlite3.Connection

    @abstractmethod
    def scan_candidates(self, as_of: date, data: DataPort) -> list[Candidate]:
        """选出当日候选。只读数据，不碰账户。"""

    def should_exit(self, holding: Holding, as_of: date, data: DataPort) -> ExitDecision | None:
        """策略特有的离场判断。默认返回 None（全部交给基类止损）。"""
        return None

    # ---- 以下基类实现，插件不许覆盖 ----

    def compute_fees(self, side: str, amount: Decimal) -> tuple[Decimal, Decimal]: ...
    def calc_position_size(self, total_asset: Decimal) -> Decimal: ...
    def check_t_plus_1(self, buy_date: str, as_of: str) -> bool: ...
    def check_ban_period(self, code: str, as_of: date) -> bool: ...
    def apply_stops(self, holdings: list[Holding], as_of: date, data: DataPort) -> list[ExitDecision]: ...
    def buy(self, candidate: Candidate, as_of: date, price_cents: int, cash_cents: int, total_asset_cents: int, held_codes: list[str]) -> dict[str, Any] | None: ...
    def sell(self, holding: Holding, as_of: date, price_cents: int, op_type: str, reason: str, qty: int = SELL_ALL) -> dict[str, Any] | None: ...
    def report(self, payload: dict[str, Any]) -> dict[str, Any]: ...
```

> **签名订正（2026-12-06，W23）**：本块原写「`float` 入参、`float` 出参、`buy(code, as_of, reason)`、`sell(code, as_of, op_type, reason)`、`check_t_plus_1(holding, as_of)`」，**现改为上表的实签名**，依据三条：
> ① 规范 3.2-⑪「金额必须用 `decimal.Decimal` 禁 float」，`float` 签名本身就不合规；
> ② 实现 `stockgroup/traders/base.py:186`/`:208`/`:227`/`:407`/`:465`/`:517` 与测试 `tests/unit/test_fees.py:65`、`tests/unit/test_trader_contracts.py:284`/`:306` 全部按新签名写且已通过；
> ③ `buy`/`sell` 返回 `dict` 而非 `Trade`，是因为它们**只算不写库**——落库由 `account/ledger.py` 在同一事务内执行（与 §2.5 同一口径：判定与落库分离）。
> **`check_t_plus_1` 取 `buy_date: str` 而非 `holding`**：只需要买入日与判定日两个字符串，传整个 `Holding` 会把账户模型耦合进纯日历判定；实现 `:227-241` 一行 `return as_of > buy_date` 即完成。

### 2.1 `compute_fees`

```python
def compute_fees(self, side: str, amount: Decimal) -> tuple[Decimal, Decimal]:
    """
    计算手续费与印花税。
    参数 side: '买入' 或 '卖出'
    参数 amount: 成交金额（qty × price），单位元，Decimal
    返回 (fee, tax)，均为已入分（quantize 到 0.01）的 Decimal
    买入: fee = amount * 0.0003, tax = 0
    卖出: fee = amount * 0.0003, tax = amount * 0.0005
    """
```

**契约**：费率 `0.0003`（万三，双边）与 `0.0005`（0.05%，卖出单边）必须是 `config.py` 的常量，不许写死在函数体里。

**验收**：需求 §4.4 两条公式必须逐字实现：
- 买：`cost_total = 成交额 × (1 + 0.0003)`
- 卖：`net_proceeds = 成交额 × (1 - 0.0003 - 0.0005)`

#### 2.1.1 过户费（结论：**不收取，费率 0**）

**定义**：`fee = 成交额 × 0.0003`，`tax = 成交额 × 0.0005`（仅卖出），**除此之外不扣任何名目的费用**；过户费不参与计算，`fee_cents` 里也不含它。

**依据（三条，逐字）**：
- 现行手册 `右侧交易原则与纪律（重建）.md:321-325`「### 5.1 交易成本【确】：印花税：**卖出单边 0.05%**（万五）。佣金：**买卖双边各 0.03%**（万三）。计算成交金额、可用资金、持仓盈亏与总资产时，必须扣除上述税费。」——**只列两项**。
- 四个 AGENTS.md 逐字同句（`Chief/AGENTS.md:84`、`右侧交易员/AGENTS.md:53`、`右侧长期持有交易员/AGENTS.md:51`、`左侧长期持有交易员/AGENTS.md:51`）：「净得＝成交价 × 数量 ×（1 − 万三佣金 − 0.05% 印花税）」。
- 全 `D:\AI文档\BOT` 内「过户费」**只在已归档旧版** `archive/历史档案_20261107/旧目录/规则手册/右侧交易原则_v2.md:667` 出现：「买入：佣金 0.025%（最低 5 元）+ 过户费 0.001%；卖出：佣金 0.025% + 印花税 0.05% + 过户费 0.001%」。该版佣金是万二五且带最低 5 元，与现行手册（万三、免五、无过户费）**整条冲突，已被 v1.5 取代，不得作为判据**。

**为什么不分沪市/深市、不按股数**：过户费原本是登记结算按成交面额（股数）单向收取的项目，现行口径已把它并入券商佣金（万三全包），所以既不按金额也不按股数、不分市场。**属"不存在的项"，不是"忘了写"。**

**数值样本**（可直接写成断言；**以下是 2026-12-06 用实现 `stockgroup/account/fees.py` 实跑的原值**，不是推算）：

| 输入 | 实跑输出 |
|---|---|
| `compute_fees('买入', Decimal('66666.67'))` | `20.00`, `0.00` → `fee_cents=2000`、`tax_cents=0`；`buy_cost_total = 66686.67`（**不含过户费**） |
| `compute_fees('卖出', Decimal('68888.00'))` | `20.67`, `34.44` → `fee_cents=2067`、`tax_cents=3444`；`sell_net_proceeds = 68832.89` |
| `compute_fees('买入', Decimal('3000.00'))` | `0.90`, `0.00` → `fee_cents=90` |
| `compute_fees('卖出', Decimal('1000.00'))` | `0.30`, `0.50` → `fee_cents=30`、`tax_cents=50` |
| `compute_fees('买入', Decimal('0.00'))` | `0.00`, `0.00`（零成交额不产生最低费） |
| 任一方向、成交额 1,000,000 | 买入 `fee=300.00`、`tax=0.00`；卖出 `fee=300.00`、`tax=500.00` |

> **注意精度**：`compute_fees` 返回时**已 quantize 到分**（`Decimal('0.01')`），所以卖出 68888 得到的是 `20.67` 而不是算术上的 `20.6664`；断言必须按**已入分**的值写（`fee_cents=2067`），若按未入分值断言会差 1 分。这条是实跑纠正——文档初稿曾写 `fee=20.6664 / tax=34.444`，与实现不符，已按实跑改。

> **若将来口径要加过户费**：因 `trade` 表只有 `fee_cents`/`tax_cents` 两列（`data-model.md:170-171`，明确「拆两列而不是一列总费用」），过户费**只能并入 `fee_cents`**，不得新增列；同时必须在 `caliber` 表登记一条口径变更（改哪条/为什么/影响只数），否则跨日不可比。**这是约束，不是建议。**

#### 2.1.2 最低佣金（结论：**不设最低，免五**）

**定义**：`fee = 成交额 × 0.0003`，**没有最低金额、没有「不足 X 元按 X 元收」的下限**。小额成交按算出的实数收（进到分）。

**依据**：
- `右侧交易员/output/右侧交易员_建仓计划_20261109.md:85` 逐字：「佣金 = 成交金额 × 0.03%，**最低按券商实际（本账户统一按 0.03% 计，不设最低 5 元）**」。
- 现行手册 `:321-325` 只写「买卖双边各 0.03%」，无最低项。
- 唯一「最低 5 元」出处仍是已归档旧版 `右侧交易原则_v2.md:667`（同 §2.1.1）。
- 三个账户共用同一套费率，**不存在按账户区分的例外**（`config.py:86-89` 只有 `FEE_RATE`/`TAX_RATE` 两个常量，无 `MIN_FEE`）。

**数值样本**：

| 输入 | 期望输出 | 说明 |
|---|---|---|
| `compute_fees('买入', 3000.00)` | `(0.90, 0)` → `fee_cents=90` | 若按最低 5 元应为 500，**必须得 90** |
| `compute_fees('卖出', 1000.00)` | `(0.30, 0.50)` → `fee_cents=30`、`tax_cents=50` | 不得凑成 500 |
| `compute_fees('买入', 0.00)` | `(0, 0)` | 零成交额不产生最低费 |

**判据**：`grep -n "MIN_FEE\|最低佣金\|5 元" stockgroup/config.py stockgroup/account/fees.py` 期望**为空**；若实现里出现「不足五元按五元」，即为违约。

**验收**：`tests/unit/test_fees.py` 必须有一条小额用例，证明 `3000 元买入的 fee_cents == 90` 而不是 500。

### 2.2 `calc_position_size`

```python
def calc_position_size(self, total_asset: Decimal) -> Decimal:
    """
    计算单只开仓金额上限。
    返回 单笔上限 = total_asset / 3
    """
```

**契约（极易搞错，必须写进注释）**：这是**金额上限**，不是现金门槛。「现金不足 1/3 不能开仓」是错的——判断依据是「本笔金额 ≤ 总资产的 1/3」且「现金足够支付本笔」。用户 2026-10-24 拍板原文：每次开仓新股 = 当时总资产 1/3（约 6.67 万/笔），不叠加 R 制风险上限。**入参/出参类型为 `Decimal`**（规范 3.2-⑪禁 float；签名订正见 §二末）。

**验收**：`tests/unit/test_position_size.py` 断言：
- `calc_position_size(Decimal("600000")) == Decimal("200000.00")`
- 总资产 205,173.27 时上限 68,391.09，且此时现金 9,265.27 < 68,391.09，**仍然允许用 9,265.27 内的金额开仓**（只要 ≤ 上限）
- 非法入参：总资产 ≤ 0 必须抛 `ValueError`（实现 `stockgroup/traders/base.py:208-225` 转 `account.positions.position_limit`，`ValueError` 由该函数抛出）

### 2.3 `check_t_plus_1`

```python
def check_t_plus_1(self, buy_date: str, as_of: str) -> bool:
    """
    判断持仓当日是否可卖。
    返回 True = 可卖；False = 买入当日，T+1 锁定
    """
```

**契约**：买入当日不得卖。乙在买入当日触发则**记触发日、执行顺延 T+1 开盘**；甲从买入日起算，**买入日为第 1 日**。

> **签名订正（2026-12-06，W23）**：原写 `check_t_plus_1(self, holding: Holding, as_of: date)`，**现改为 `(self, buy_date: str, as_of: str)`**。依据：判定只需要「买入日」与「判定日」两个 `'YYYY-MM-DD'` 字符串，传整个 `Holding` 会把账户模型耦合进纯日历判定；实现 `stockgroup/traders/base.py:227-241` 即 `return as_of > buy_date`，测试 `tests/unit/test_trader_contracts.py:284-290` 已按字符串签名写并通过。

### 2.4 `check_ban_period`

```python
def check_ban_period(self, code: str, as_of: date) -> bool:
    """
    判断该代码当日是否在禁买期内。
    返回 True = 禁买；False = 可买
    """
```

**契约（丙）**：查询 `trade` 表该账户该代码最近的 `op_type == '止损'` 记录，若距今**交易日数 ≤ 5** 则禁买。**离场日计第 1 日，第 6 日可买**。止盈不进禁买期。

**验收**：`tests/unit/test_trader_ban_period.py`
- 止损日 = 2026-12-01（周二），则 12-01/02/03/04/07 禁买（5 个交易日），12-08 可买（第 6 日）
- 若最近一次是 `op_type='止盈'`，则不禁买

> **上述例子的日历已按 2026-12 真实日历订正（2026-12-05）**：12-01 是**周二**不是周一；12-05 是**周六休市**，12-06 周日，12-07 才是周一。~~旧例子写「12-02/03/04/05/08 禁买、12-09 可买」~~把休市的 12-05 当成了交易日、又漏掉 12-07，且漏掉离场当日 12-01 本身也在禁买期内（「离场日计第 1 日」），两处都与本节自己的规则冲突。以规则为准。
>
> ⚠️ **以下为旧说法，仅作记录，不得作为判据（2026-12-06 W23 标注）**：上面这段里带删除线的「12-02/03/04/05/08 禁买、12-09 可买」是 2026-12-05 订正前的旧例子，保留它只是为了说明哪里错过、怎么改的。**判据只有一条**：本节「验收」第 1 条「止损日 = 2026-12-01（周二），则 12-01/02/03/04/07 禁买（5 个交易日），12-08 可买（第 6 日）」，对应 `tests/unit/test_trader_ban_period.py` 的正向用例。任何测试、脚本、报告都不得引用删除线里的日期。

#### 2.4.1 数据绑定与交易日历（架构补充，2026-12-05）

原 §2.4 只给了规则与例子，**没说连接从哪来、交易日历从哪来**，`tests/unit/test_trader_ban_period.py:187-201` 已把这个缺口显式判 FAIL。以下三条为补口，实现与测试都必须照此走。

**① 连接来源：`self.conn`，签名不变**

- `check_ban_period` 的签名**保持** `(self, code: str, as_of: date) -> bool`，**不加 `conn` 形参**（改签名会牵动 §二基类接口清单里 `check_ban_period` 那一行与三个插件的调用面，收益不为正）。
- 数据库连接一律从实例属性 `self.conn`（`sqlite3.Connection`）取。基类声明 `conn: sqlite3.Connection` 供类型检查，**不设默认值、不在基类里 `connect()`**：`data/db.py:67` 的 `connect()` 默认落到 `data/stockgroup.db`，而测试用的是 `:memory:`，基类自己连库会把测试打到真实库文件上。
- **不走 `DataPort`**：§四的 `DataPort` 协议没有任何连接或日历方法（`test_trader_ban_period.py` 也不构造它），禁买期查询是账户侧读库，不属于行情端口职责。
- 绑定方式：调用方在构造后赋值（`trader.conn = conn`）。**未绑定 `self.conn` 时不得静默返回 `True`/`False`**——让 Python 抛 `AttributeError`，由调用方暴露装配错误；吞掉会变成「静默不禁买」，属违规买入的风险方向。
- 本方法**只读**：不写 `trade`/`holding`，不自开 `BEGIN IMMEDIATE` 写事务。

**② 「交易日」的定义与取法：查 `bar` 表，不内置日历**

- 交易日历 = **库内 `bar` 表实际存在的 `trade_date` 集合**（`DISTINCT`，限 `kind = 'daily'`）。不引入内置节假日表、不读系统时钟、不按「周一至周五」推算——`bar` 是唯一权威，避免日历与库内数据打架。
- 判定方式（单一查询，返回 `bool`）：
  ```sql
  SELECT count(DISTINCT trade_date) AS n
    FROM bar
   WHERE kind = 'daily'
     AND trade_date BETWEEN :stop_date AND :as_of
  ```
  `n ≤ 5` → 禁买；`n ≥ 6` → 可买。`stop_date` 由下一段查询给出，`as_of` 即入参。
- 止损日取法：`SELECT max(trade_date) FROM trade WHERE account_id = :account_id AND code = :code AND op_type = '止损' AND trade_date <= :as_of`。**必须带 `trade_date <= :as_of`**——历史回放时不得把「未来」的止损记录算进当日判定。查无记录 → 直接返回 `False`。
- 账户口径：`account_id` = `self.trader_id`（`'rightlong'`/`'leftlong'`/`'right'`，与 `tests/golden/golden_20261204.json` 的 `accounts` 键一致），**不是** `account` 表的 `id` 之外的任何别名。
- 日期格式：`trade_date` 与 `as_of` 同为 `'YYYY-MM-DD'` 本地日期串，直接字符串比较（格式统一，字典序即时间序），不转 UTC、不带时分秒。

**③ `as_of` 当天无 `bar` 数据：不报错，按已灌交易日计算（保守方向）**

- **明确取「不报错」**：`as_of` 落在周末、节假日或当日数据未灌时，上面那条查询自然只统计到「≤ as_of 且库里真有」的交易日。因为缺数据只会让 `n` 偏小、更容易判成禁买，**风险方向是安全的**（宁可多禁一天，不会漏判禁买去违规买入）。
- 之所以不选「数据缺失报错」：`test_trader_ban_period.py:311-324` 用 `as_of = 2027-01-15`（日历里完全没有这一天）断言结果为 `False`，报错会直接推翻这条既有用例；且禁买期是**拦截条件**而非门禁，门禁才需要「数据没到就退出 3」。
- 反过来说清代价：`n` 偏小导致的多余禁买会体现为「该开仓未开仓」，由报告侧（当日候选与实际开仓的差额）暴露，不靠本方法自证。

**返回类型**：必须返回 `bool` 字面量 `True`/`False`，不得返回 `int`/`None`/可 truthy 的对象（`test_trader_ban_period.py:225-226` 用 `isinstance(result, bool)` 拦）。

### 2.5 `apply_stops`（核心）

```python
def apply_stops(self, holdings: list[Holding], as_of: date, data: DataPort) -> list[ExitDecision]:
    """
    套用止损规则甲/乙，返回当日应执行的离场判定。
    副作用：无（只读，不写库）；落库由 account/ledger.py 在同一事务内执行。
    """
```

> **签名订正（2026-12-06，W23）。** 原写 `def apply_stops(self, as_of: date, data: DataPort) -> list[Trade]:`，副作用写「写 trade / holding / stopcount / ratchet 表」。与本节自身的算法「**对每个持仓**：…」自相矛盾——签名里没有形参接收持仓，方法无从遍历；且返回 `Trade` 又把「判定」与「落库」耦在一处。
> **现改为以实现的签名为准**：`apply_stops(self, holdings: list[Holding], as_of: date, data: DataPort) -> list[ExitDecision]`（`stockgroup/traders/base.py:283-288`，`ExitDecision` 见 `stockgroup/traders/types.py:60-85`）。依据三条：①持仓查询属账户层，`DataPort` 八个方法全是行情，让 `apply_stops` 用它去查账户会越界，而 §2.4.1 已把账户读库归给 `self.conn`；②返回 `Trade` 与「副作用写四张表」把纯判定与落库耦合，违反 `spec.md` 分层；③测试与实现已按新签名写（`tests/unit/test_trader_contracts.py:244-270`），改契约侧改动面最小。落库责任归 `account/ledger.py`。

**判定顺序与优先级**：

```
对每个持仓：
  1. 算有效防线 eff = max(止损价, 颈线, 吊灯线[仅当吊灯线 > 含费成本])
  2. 算 5% 线 five = cost_px * 0.95
  3. 【乙】若 当日最低价 <= five：
        执行价 = five；若 开盘价 < five 则用开盘价
        op_type = '止损'
        若 买入当日 → 记触发日，执行顺延 T+1 开盘
        优先级最高，同日同时满足甲乙按乙记
  4. 【甲】分别对 止损价 / 颈线 / 吊灯线 计数：
        若 收盘 < 该线 → below_days += 1，否则归零
        任一 line_type 的 below_days >= 3 → 第 3 日收盘确认，次一交易日开盘价卖出
        op_type = '止损'
  5. 【插件】should_exit() 返回的决策，op_type 由插件指定
```

**三条线独立计数**是硬要求：止损价与颈线各自计数，不能合并成「有效防线」一个计数器。否则「止损价破 2 日 + 颈线破 1 日」会被误判成 3 日。

#### 2.5.1 吊灯线（ATR 棘轮）完整定义（W23 补齐）

原文只有一句「吊灯线[仅当吊灯线 > 含费成本]」，**没定义它怎么算、峰值从哪起算、初始值多少、几根 K 定 ATR**，实现侧只能自己补。以下六条为完整定义，逐条对应 `stockgroup/account/ratchet.py` 与现行手册 4.8。

**① ATR14（Wilder 平滑，与 R_S 共用同一实现）**
```
TR(t)   = max( high(t) − low(t), |high(t) − close(t−1)|, |low(t) − close(t−1)| )
ATR14(t) = ( ATR14(t−1) × 13 + TR(t) ) / 14
初始值   = 前 14 个 TR 的简单平均（下标 13 处首次有值）
取整     = 计算全程 Decimal，最终 quantize(Decimal('1'), ROUND_HALF_UP) 到「分」
```
依据：手册 4.8.1；`stockgroup/traders/rightlong.py:64` `_atr14()`、`:93` 种子、`:96` Wilder、`:97` 取整；窗口 `config.ATR_WINDOW = 14`（`config.py:112`）。
**必须用前复权数据**，否则除权跳变让 ATR 失真（手册 4.8.1）。**K 线不足 14 根 → ATR 无效 → 吊灯不启用**，只靠止损价与颈线把关，报告须明写「吊灯未生效（数据不足）」，**不得用不足 14 天的样本凑一个 ATR 顶上（fail-closed）**（手册第八章第 5 条）。

**② 峰值收盘（起算点是最易错的一处）**
```
peak(建仓日)     = 建仓日收盘价
peak(后续每日)   = max(peak(前一日), 当日收盘价)
```
「持仓期间最高收盘价」**从建仓日算起，建仓前的历史高点不算**（手册 4.8.3 第 1 步逐字）。仅当 `peak(当日) > peak(前一日) + 1e-9` 才视为创新高——**持平不算新高**，用 1e-9 容差挡住浮点抖动（`ratchet.py:17-18/26/37-57` `is_new_peak()`）。
反例（真实发生过）：2026-11-20 曾用「全文件最高收盘」算 600941 得 102.0486，用「建仓以来」得 101.3586——600941 的高点 109.40 出现在 2025-06-06，在建仓日之前。**契约取「建仓以来」口径**（手册 4.8.3 明文，且 11-17/18/19 三期历史均按此算）。

**③ 吊灯线公式与 N**
```
chandelier = peak_close − N × ATR14,   N = 3（固定，事前定）
```
N 是**风险偏好参数、不是从数据算出来的**，本轮持仓中**固定不变**（手册 4.8.2）。`config.CHANDELIER_ATR_MULTIPLE = Decimal(3)`（`config.py:109`）**必须取自常量，不许在函数体写 3**。结果 `<= 0` 时按 0 处理（`ratchet.py:60-84`）。

**④ 棘轮：只上移、绝不下移**
- 创新高当日 → 用新峰值重算并刷新 `ratchet.chandelier_cents`。
- 未创新高 → **保持原值，即使按当日 ATR 重算会更低也不许改**。
- 唯一合法更新语句是 `ratchet.py:30-35` 的 `RATCHET_UPDATE_SQL`，其 `WHERE` 带 `AND peak_close_cents < :peak_cents`——**去掉这个条件，棘轮就等于没有**（`data-model.md:192-223`）。
- 实测佐证：12-03 三只持仓裸算得 101.9755 / 41.6386 / 8.7202，均低于棘轮已存值 102.2054 / 41.5987 / 8.7660，说明「未创新高不下移」这条在真实数据上每期都在起作用。

**⑤ 生效前提（`live` 判定，用 `>` 不是 `>=`）**
```
live = chandelier_cents > cost_px_cents（含费成本单价）
```
不满足则吊灯**自动失效、不参与 `max()`**（手册 4.8.4；`data-model.md:228`；`ratchet.py:87-120` `effective_stop_cents()` 里吊灯须 `> 0 and > cost_px_cents` 才进候选）。理由：建仓初期峰值≈成本，`成本 − 3×ATR` 远在成本下方，此时它低于初始止损，没有保护意义。

**⑥ 触发与确认口径（用户 2026-11-17 21:25 拍板）**
- **连续 3 个交易日收盘严格低于吊灯线 → 第 3 日收盘确认 → 次一交易日开盘卖出**，**与甲同口径，不单日确认**（手册 4.8.3 原文写「当日收盘 < 止损线 → 次日开盘」，但实盘 11-17 起按用户拍板改为 3 日确认，**以拍板为准**；`data-model.md:253` 与 §2.4 已记该决定）。
- 盘中最低价跌破**不算**（不采用盘中触发，避免假摔洗下车）。
- 吊灯线与止损价、颈线**各自独立计数**（见本节末尾硬要求），`line_type = '吊灯'` 写入 `stopcount` 表。

**数值样本（可写成断言）**：
| 输入 | 期望输出 |
|---|---|
| `chandelier_cents(peak=1270, atr=30)`（亨通式例：峰值 12.70、ATR14 0.30） | `1270 − 3×30 = 1180` |
| `chandelier_cents(peak=1270, atr=450)` | `1270 − 1350 = −80 → 返回 0`（不生效） |
| `is_new_peak(940, 940)` | `False`（持平不算新高） |
| `is_new_peak(941, 940)` | `True` |
| `effective_stop_cents(815, 819, 844, 843)` | `844`（吊灯 844 > 含费成本 843，参选且最高） |
| `effective_stop_cents(815, 819, 843, 843)` | `819`（吊灯 843 不大于成本 843 → 不参选） |

### 2.6 `report`

```python
def report(self, payload: dict[str, Any]) -> dict[str, Any]:
    """
    校验复盘四段数据并原样返回。
    参数 payload: 四段数据字典（键名见 data-model.md 报告段）
    返回 同一字典（四等式已校验）
    异常 GateFailure: 任一等式不平时抛出
    副作用：无（只读入参，不写库）
    """
```

> **签名订正（2026-12-06，W23）**：原写 `def report(self, as_of: date) -> TraderReport:` 并注「产出复盘四段」——把「取数」和「校验」揉在一处。**现改为实现的 `report(self, payload: dict[str, Any]) -> dict[str, Any]`**（`stockgroup/traders/base.py:517-536`）：入参是调用方已组装好的四段字典，方法只做四等式校验并原样返回，取数由 `account/ledger.py` 与 `report/` 层负责。渲染成简报第二节文字另有 `report_text(self, payload) -> list[str]`（`base.py:538`），固定「资产总额 / 收益情况 / 持仓情况 / 次日交易计划」四项顺序（`spec.md` FR-121 硬要求）。

**四等式断言（必须内建，不平即 GateFailure）**：

```
① 总资产 = 现金 + 持仓市值
② 总盈亏 = 累计已实现 + 持仓浮盈亏
③ 累计收益率 = 总资产 / 200000 - 1
④ 现金 = 200000 - Σ买入支出 + Σ卖出净得
```

**分母易错点**：当日盈亏率分母是**前一日**总资产（不是本金）；每位交易员分母各自不同；累计收益率分母恒 `200000`。

### 2.7 加仓（加仓条件与成本重算，W23 补充）

**先给结论：`加仓` 不是基类能力，而是「默认禁止 + 只有左长在计划内分批这一种例外」；`buy()` 因此对已持仓代码一律返回 `None`。**

**① 默认禁止（右长与右交：硬禁止，无例外）**
- 右长手册 `右侧交易原则与纪律（重建）.md:449`「❌ **越跌越买**：下跌趋势中摊低成本（**仅右侧适用**；左侧的计划内分批是另一回事，见《左侧交易原则与纪律》）」——同句亦见 `右侧A级交易策略手册（重建）.md:405`。同手册第八章禁止行为清单另有「❌ 把止盈当止损」「❌ 下调止损线（棘轮只上移）」。
- 右交 `A股筑底突破颈线选股策略_定稿v1.0_20261107.md:110`「**不设**固定目标价、不设 ATR 三线止损、不设回撤百分比止损」，其建仓为一次性全仓，无分批设计。
- 实现侧已按此收口：`stockgroup/traders/base.py:434-436` `if candidate.code in held_codes: return None`——**已持仓代码再想买一律返回 None**，这是硬拦截。

**② 唯一例外：左长的计划内分批（五个条件必须同时满足）**
依据 `左侧长期持有交易员/output/左侧长期持有_执行手册v1.1切换登记_20261024.md:76` 逐字：「🚫 无计划的越跌越买（**计划内分批合法**，判定五条件：**4/4 门槛 + 预算内 + 批间距 ≥5 交易日 + 每批 ≤ 该标的预算 1/3 + 合计不超上限**）」。逐个给可判定定义：

| # | 条件 | 可判定定义 | 数据来源 |
|---|---|---|---|
| 1 | 4/4 门槛 | 该标的当日重新通过 L_S 五门（`b2 and b3 and b4a and b4b and b5`，见 §3.2）**且**四道基本面门槛全过；任一不满足则本批不执行 | `DataPort.indicators()` / `valuation()` / `bars()` |
| 2 | 预算内 | 该标的本轮累计投入（含费）`+ 本批金额 <= 单只预算`；单只预算 = **建仓当时总资产的 1/3**（`calc_position_size()`，§2.2） | `holding.cost_total_cents` + `account.cash_cents` |
| 3 | 批间距 | 距上一批成交日 `>= 5 个交易日`（交易日历取 `bar` 表 `kind='daily'` 的 `DISTINCT trade_date`，**不按 code 过滤**，与 §2.4.1 同源）；**上一批日计第 1 日，第 6 个交易日才可加** | `trade` 表最近一笔 `side='买入'` 的 `trade_date` |
| 4 | 每批上限 | 本批金额 `<= 该标的预算 × 1/3` | 同上 |
| 5 | 合计上限 | 该标的累计投入 `<= 单只开仓金额上限`（总资产 1/3，**金额上限不是现金门槛**，§2.2） | 同上 |

另有两条禁止项（同文件 `:78`）：🚫 高位追涨加仓（距 MA60 **正乖离 >30%** 或已入 8.2 降档区间）；🚫 当日反手做 T（同一标的同日既买又卖）。

**③ 加仓后成本如何重算（唯一口径）**
`holding` 表对 `(code, account_id)` 有唯一约束（`data-model.md:279`、`003_建成交与持仓表.sql:87`）→ **一个账户一只票只有一条持仓记录，加仓只能合并进同一条，不能新开一条**。合并规则：
```
qty_new        = qty_old + 本批股数
cost_total_new = cost_total_old + 本批 cost_total（含本批佣金，不含税，买入无印花税）
cost_px_new    = cost_total_new / qty_new，quantize(Decimal('0.0001'), ROUND_HALF_UP)
```
- **`cost_px` 必须由 `cost_total / qty` 反算，不许用「两批单价的加权平均」另算一遍**——两条路会因四舍五入差一分。
- `cost_total_cents` 保留分精度累加；`cost_px_cents` 存「分/股 × 10^4」还是「分」，见 `data-model.md:180`（`cost_px_cents` 为分，4 位小数的元价在 `account/models.py` 里换算）。
- `buy_date` **保持首次建仓日不变**（T+1 与甲计数的起点不变）；`holdings` 的 `stop_price_cents` 不变（**加仓不上调止损**，左长手册「建仓口径固定为 1/3 仓位一次到位、不加仓、不改止损线」同理）。

**④ 加仓次数上限**
无独立次数上限，**由条件 5 的合计上限与条件 4 的每批上限共同约束**：若首批即打满预算的 1/3（≈总资产 1/9），理论上最多 3 批。左长手册另记「分批建仓（3~4 批、首批 40%、递减 ≤80%、间隔 ≥5 个交易日）」为 v1.2 口径，**现行 v1.1 起统一为单批 1/3 一次到位，不再分批**（`左侧长期持有_全池LS重算与挂单_20261124.md:135`「建仓口径固定为 **1/3 仓位一次到位，不加仓、不改止损线**」；`左侧交易日志_20261018_首次对账.md:89`「每次开仓新股金额 ≈ 当时本金 1/3，分批买入也按此总额控制」）。→ **当前实盘账本里加仓笔数 = 0**。

**⑤ 数值样本（可直接写成断言；**下表右列是用 `stockgroup/account/fees.py` 实跑的原值**）**
| 输入 | 实跑输出 |
|---|---|
| 持仓 601398 已 7,700 股、`cost_total=65,014.95`（含费 8.4435×7700），再买 1,000 股 @8.50 | 本批成交额 `8,500.00` → `buy_cost_total=8,502.55`；`qty_new=8,700`、`cost_total_new=73,517.50`、`cost_px_new=8.4503`（=73,517.50/8,700，4 位小数 ROUND_HALF_UP） |
| 上一批成交日 2026-12-01（周二），下一批最早可买 | **2026-12-08**（第 6 个交易日；12-05/06 休市，12-07 是第 5 日） |
| 距 MA60 正乖离 31.2%、且 L_S 五门全过 | **不得加仓**（正乖离 >30%） |
| `buy()` 传入已持仓代码（任意账户） | 返回 `None`（`base.py:434-436`） |

### 2.8 止盈判据（W23 补充）

**结论：止盈是「插件能力」（`should_exit()`），不是基类统一逻辑；三个交易员各有一套，判据完全不同。** 基类只保证「止盈不进禁买期」（§2.4，`op_type='止盈'` 不算止损，`check_ban_period()` 只认 `op_type='止损'`）。

**① 右长（R_S）：三道正向止盈（手册 `右侧A级交易策略手册（重建）.md:259-276` 第六章）**

| # | 名称 | 触发条件（可判定） | 动作 |
|---|---|---|---|
| ① | 估值兑现（**条件启用**） | 仅对「分位 ≤20%~30% 买入的动量票」；PE/PB 分位修复至 **50%** 减 1/3、**60%~70%** 再减 1/3、**>80%** 清仓。**纯动量买入不启用**（实盘三只均为纯动量 → 恒不触发） | 减仓/清仓 |
| ② | 趋势透支降档（**主用**） | 浮盈巨大 **且** 距 MA60 乖离 **超波动率调整阈值** **且** 出现顶部结构（单周放量滞涨 / 单周跌 **>12%** / 长上影吞没 / 动量背离）。乖离阈值按近 20 日年化波动率分档：**<25% → 40%；25%~40% → 60%；>40% → 80%** | **减 1/2 锁利**，剩余仓继续颈线管理 |
| ③ | 逻辑失效 | 基本面恶化 / 行业逻辑破坏 / 估值锚失效 → **盘面触及即走** | 立即清仓 |

**铁律**：优先减仓不净清；减仓后颈线上移；**止盈用收盘价判定**，逻辑失效例外（盘面即走）（同处逐字）。
**实测佐证（此判据至今零触发）**：`右侧长期持有_复盘与挂单_20261125.md:97` 逐只核算——600941 波动率 21.99%→阈值 +40%、实乖离 +8.23%；600036 17.12%→+40%、+2.98%；601398 21.32%→+40%、+10.24%。**三只均远未达阈值，10-19~12-04 止盈成交 0 笔。**

**② 右交：移动止盈（第一优先离场）**
`A股筑底突破颈线选股策略_定稿v1.0_20261107.md:106` 逐字：「**移动止盈（第一优先）**：持仓期间收盘价最高浮盈曾达 **+3%** 后，若某日收盘价自持仓期间最高价（取**盘中最高价**）回撤 **≥3%**，次日开盘卖出。」`:112` 补充「移动止盈的『最高价』取持仓期间**盘中最高价**，『回撤』以**收盘价**判定；止盈线只随最高价上移，不下移；+3% 激活门槛用于避免买入初期被上影线扫出。」
可判定定义：
```
activate = 存在某一日 close >= buy_cost_px × 1.03        （买卖含费成本价，非裸价）
peak_high = max(high) for 建仓日 ~ 当日                （盘中最高价，非收盘）
trigger   = activate and (当日 close <= peak_high × 0.97)  → 次日开盘卖出全部
```
注意 `:110` 明确「不设固定目标价、不设 ATR 三线止损、不设回撤百分比止损」；离场规则与颈线 3 日、60 日时间止损**并列、按序先触发者执行**（`:154`）。
**口径核对（2026-12-06）**：实盘复盘段（`右侧交易员_复盘与挂单_20261202.md:40`、`20261204.md:40`）复述为「**收盘浮盈曾达 +3%** 后，**收盘价自持仓期间最高价**回撤 ≥3% 即次日开盘卖出」——与定稿 `:106` 的「最高价（取盘中最高价）」在**回撤参照价**上措辞不一致。本节按**定稿**取值（激活看收盘浮盈、回撤参照取盘中最高价），并把它登记为 **Q-32**（不阻塞开工：右交 10-19~12-04 从未建仓，0 笔成交，两种取法都无历史数据可分辨）。

**③ 左长（L_S）：吊灯止损（单档 7.4）**
- `左侧长期持有_执行手册v1.1切换登记_20261024.md:34`「差异 3【新增】吊灯止损（**7.4**）与四层优先级（7.5）」；`:101`「分档止盈 8.5 | **不启用**，统一用单档 7.4」；`:114`「N 档位（7.4.2 明示 AI 不得替用户定）：当前按默认 **3.0（标准档）** 执行」；`:117`「分档止盈（8.5）是否保留为可选项：默认不启用（用单档 7.4）」。
- 算法与 §2.5.1 完全同一套（ATR14 Wilder、peak 自建仓日、`peak − 3×ATR14`、只上移不下移、`> cost_px` 才生效）。**左长与右长共用 `account/ratchet.py` 与 `stopcount` 表，`trader` 字段区分账户**。
- 差异仅在确认口径：左长沿用**收盘确认 + 次日开盘**（手册 7.4 原口径），右长按用户 2026-11-17 拍板改为 **3 日收盘确认**。

**④ 止盈的执行价与成交判定**
- 一律**次日开盘价**执行（吊灯 / 右交移动止盈 / 右长降档均同）。
- 若以**限价挂单**形式出单（左长/右长历史上写成"止盈盈价单"）：按「**当日最高价 ≥ 挂单价即成交**」判定（`左侧长期持有交易员/AGENTS.md:55`）；未触及则作废、次日重挂（需求 §4.5）。
- 趋势暴力上涨时不可能亏，**「逻辑失效」与「移动止盈」都不走进禁买期**。

**⑤ 与 `op_type` 的关系（硬约束）**
`trade` 表 `ck_trade_op_type CHECK (op_type IN ('买入','止盈','止损'))`（`003_建成交与持仓表.sql:43`）——**只有三个值**。「减仓」「降档」「移动止盈」在落库时**一律记 `止盈`**，具体是哪一道用 `reason` 字段写清（如 `止盈-趋势透支降档-减半`）。**不许新增 op_type 值**，否则 CHECK 约束违约、且禁买期判定（只认 `止损`）会被污染。

**⑥ 数值样本（可直接写成断言）**
| 输入 | 期望输出 |
|---|---|
| 右交：`buy_cost_px=10.00`，建仓后盘中最高 10.80，某日收 10.30 | `10.80×0.97=10.476 > 10.30` → **触发**，次日开盘卖全部 |
| 右交：盘中最高仅 10.20（未达 +3% 激活）后回落 | **不触发**（activate 未成立） |
| 右长：波动率 21.99%（<25% → 阈值 40%）、实乖离 +8.23% | **不触发**（乖离不足） |
| 右长：波动率 45%（>40% → 阈值 80%）、实乖离 85%、单周跌 13% | **触发②**，减 1/2，`op_type='止盈'`、`reason` 含「趋势透支降档」 |
| 左长：`peak=1270`、`atr=30`、`cost_px=1200` | 吊灯 1180 > 1200? **否 → 不生效**，不参与有效防线 |
| 任一止盈成交后下一日同代码再买 | **允许**（禁买期只由 `止损` 触发，§2.4） |


---

## 三、三个插件契约

### 3.1 `rightlong`（R_S，右侧长期持有）

```python
class RightLongTrader(TraderBase):
    trader_id = 'rightlong'
    display_name = '右侧长期持有交易员'

    def scan_candidates(self, as_of, data) -> list[Candidate]:
        """R_S 选股：相对强度 + 突破结构。"""
```

**筛选流程（需求 §3.1 + 附录 A，源 `rs_scan_trade_data.py` 157 行）**：

| 步 | 条件 | 12-03 实测 |
|---|---|---:|
| 起始 | 全池 | 4,606 |
| 剔 | 688/689/8/4 前缀（科创/北交） | — |
| 剔 | `st == 1` | — |
| 剔 | `delist_phase == 1` 或名称以「退」结尾 | — |
| 剔 | PE 缺失或 ≤ 0 | → Stage1 **3,119** |
| L5 | `dist < -0.03` 淘汰（`dist = last/hi52 - 1`） | 3,119→3,097（K<130 剔 22） |
| L6 | `days < 3` 淘汰（`days = sum(1 for x in k[-3:] if x['high'] >= brk)`） | 3,097→29 |
| L7 | `room/risk < 阈值` | 29→21 |
| 终 | 席位检查（3/3 未满 + 银行Ⅱ 板块上限） | **8** |

**关键参数（不许改数值，改动须走口径表）**：
- `dist < -0.03` 淘汰 —— **不是全市场分位前 20%**，该标签 2026-12-02 已废（手册 v2.4）
- `brk = max(high for k[-120:-6])`
- bday 回溯上限 `max(len-60, 20)`，**不能从 `len-6` 倒推**（旧实现漏剔，11-19 实测漏 9 只）
- ATR14 Wilder，前 14 均值做种子
- `stop = round(last - 2*atr, 2)`、`risk = (last-stop)/last`、`room = (hi52-last)/last`、`meas = room/risk`
- `above5 > 5.0` 标「④追高区」

**验收（二期）**：`scan_candidates` 在 2026-12-03 数据上返回 **8** 只，代码集合必须与当期候选清单逐只相等。

### 3.2 `leftlong`（L_S，左侧长期持有）

```python
class LeftLongTrader(TraderBase):
    trader_id = 'leftlong'
    display_name = '左侧长期持有交易员'

    def scan_candidates(self, as_of, data) -> list[Candidate]:
        """L_S 选股：五门四道门槛 + 近10日不创新低。"""
```

**五门（源 `ls_scan_20261203.py` 178 行）**：`ok = b2 and b3 and b4a and b4b and b5`

| 门 | 条件 | 备注 |
|---|---|---|
| ① | `pct_low <= 15` | 估值分位 |
| ② | `drop = close/top_close - 1 <= -0.30` | `top_close` 取 250 日最高收盘 |
| ③ | 距最高收盘日 `days >= 90` | **自然日**，不是交易日 |
| ④a | `s4a = 1 - near20/mean(turn[top_i-20:top_i]) >= 0.40` | |
| ④b | `s4b = 1 - near20/mean(turn[top_i-10:top_i+10]) >= 0.40` | |
| ⑤ | `b5 = close > min_c and low > min_l` | 前 **10 交易日**（不含当日） |

**⚠️ ④ 双条件必须都过**：`b4a and b4b`，不是「或」。这是历史口径争议点，代码现为 `and`。

**换手率公式（易错）**：`float_sh = float_mv / last`；`turn[i] = vol*100/(float_sh*1e4)*100` —— 两层单位换算。

**验收（二期）**：2026-12-03 数据返回 **233** 只。

**离场（用户 2026-12-05 拍板 Q-06，依据 `docs/决策/拍板记录_20261205_需求待确认项.md` §一 Q-06）**：

- **以手册 8.4 为准**：持仓满 **12 个月**且累计亏损 → 减半；满 **15 个月**仍亏损 → 清仓。只有这两档。
- **60 日时间止损整条停用**：`leftlong.should_exit()` **不得实现 60 日分支**，也不许用 `days_held >= 60` 之类的等价写法藏回来。`ExitDecision.reason` 枚举里保留字面量 `'60日时间止损'` 仅为读取历史 `trade` 记录用，**新交易不得再产生该值**（校验器要断言当日新增记录中该值为 0）。
- 结构位止损（基类「甲 / 乙」）与吊灯线照常生效，不受本条影响。
- **回放纪律（开发经理明确的边界，不许扩大解释）**：`caliber` 表已登记 `2026-12-05 / leftlong_time_stop / manual_8_4_only`。变更日**之前**的历史按当时口径（含 60 日规则）判，**之后**按新口径判；**跨变更日不做比较，不得据 60 日规则的历史差异判 FAIL**。这不是「要用新口径重算历史」，也不是「历史判错要修」。

### 3.3 `right`（筑底突破颈线）

```python
class RightTrader(TraderBase):
    trader_id = 'right'
    display_name = '右侧交易员'

    def scan_candidates(self, as_of, data) -> list[Candidate]:
        """筑底突破颈线：枢轴 + 串底链 + 颈线 + 突破确认。"""
```

**参数（源 `scan_core.py` 245 行）**：
```
POOL_MAX, BOT_DEV, MIN_GAP, MIN_REB = 0.15, 0.03, 7, 0.04
BREAK_DAYS = 3
```

**串底链规则**：间隔 ≥ 7 日、后底 ≤ 前底 × (1+3%)、两底间有高点且反弹 ≥ 4%，不满足即重置。

**颈线取最高一条**（不是最近一条）。

**突破判据**：连续 3 日收盘 > 颈线 + fresh（`t-3` 无形态算 fresh）+ 3 日最小值 > 颈线。

**分级**：`cnt==6 → A` / `>=4 → B` / `>=2 → C` / 否则 D。**只买 A**。

**验收（二期）**：2026-12-03 形态池 **1,141**，分级 **A0 / B13 / C889 / D239**；漏斗 `4,424 − 1,484 − 13 = 2,927`、`2,927 − 0 − 13 − 1,673 − 100 − 1,141 = 0`（**逐级减法必须归零**）。

---

## 四、`DataPort` 接口（策略与数据解耦）

```python
class DataPort(Protocol):
    """策略只依赖这个协议，不直接读 CSV 或 SQLite。"""
    def bars(self, code: str, as_of: str, count: int) -> list[dict[str, Any]]: ...
    def snapshot(self, code: str, as_of: str) -> dict[str, Any] | None: ...
    def pool(self, as_of: str) -> list[dict[str, Any]]: ...
    def indicators(self, code: str, as_of: str) -> dict[str, Any] | None: ...
    def moneyflow(self, code: str, as_of: str) -> dict[str, Any] | None: ...
    def valuation(self, code: str, as_of: str) -> dict[str, Any] | None: ...
    def hi_lo_52w(self, code: str, as_of: str) -> tuple[int, int] | None: ...
    def close_on(self, code: str, day: str) -> int | None: ...
```

> **签名订正（2026-12-06，W23）**：本块原写「`bars(code, n)`、`snapshot(code)`、`pool()`、`close_on(code, day: date) -> float | None`」等**无 `as_of` 的签名**，与实现不符。现改为上表，依据：
> ① 实现 `stockgroup/traders/ports.py:36`/`:54`/`:71`/`:87`/`:104`/`:121`/`:138`/`:155` **每个方法都必须带 `as_of: str`**——因为同一 `data_hub` 目录下有多日份，不带 `as_of` 就必然读到 `_latest`，历史回放会串日；
> ② 返回**整数分**（`hi_lo_52w -> tuple[int, int]`、`close_on -> int | None`）而不是 `float` 元，合规范 3.2-⑪ 与 `data/money.py` 的分整数约定；
> ③ 返回 `dict[str, Any] | None` 而非 `Snapshot`/`Indicators` 值对象：`None` 是「该数据集当日无该代码」的显式语义（禁止静默返回空字典）；值对象化留给实现层，不改契约可判定性。

**为什么要有这一层**：`traders/` 里不许出现 `import csv` 或 `import sqlite3`。这既是宪章「依赖倒置」的落地，也让黄金测试可以用内存夹具驱动策略，不必准备 4,606 个 CSV。

**验证命令**（期望为空）：
```bash
grep -n "import csv\|import sqlite3" stockgroup/traders/*.py
```

---

## 五、待确认

> 全局总表见 `../README.md` §3（含「卡住哪个模块 / 是否阻塞开工 / 归属谁定」）。

- **Q-16**：左长 ④ 的「当前侧」取法（月日均 / 近 20 日均 / 当日单日）—— 长期记忆记录该口径用户尚未拍板，代码现用「近 20 日均」。契约暂按代码现状写，**需用户确认后才能固化为契约**。
- ~~**Q-17**：右交 `POOL_MAX=0.15` 等四个常量的业务含义命名（现为缩写），按《代码编写规范》1.1 第 2 条「禁止缩写」应改为语义名，但改动会影响与既有脚本的可比性，需定。~~ → **已关闭（2026-12-06）**：实现已改为语义名 `RIGHT_POOL_MAX` / `RIGHT_BOT_DEV` / `RIGHT_MIN_GAP` / `RIGHT_MIN_REB` / `RIGHT_BREAK_DAYS`（`stockgroup/config.py:162-176`，各带中文注释），符合规范 1.1 第 2 条，编号不再需要裁决。**但另发现一处语义错置（未改代码，如实登记）**：原 `scan_core.py:7` 的 `POOL_MAX = 0.15` 是**距 52 周低点涨幅上限**（`:193` `if closes[t] > lo52 * (1 + POOL_MAX)`），而 `config.py:162` 实现成 `RIGHT_POOL_MAX: int = 260` 并注释「候选池上限」，且 `traders/right.py` 内没有任何地方使用 0.15 / 52 周低点。这是**语义错置不是命名问题**，交开发经理定，见 `../README.md` §3.2 注。
- **Q-32（2026-12-06 新增）**：右交移动止盈的「持仓期间最高价」取**盘中最高价**还是**收盘价**。定稿 `A股筑底突破颈线选股策略_定稿v1.0_20261107.md:106/:112` 明写取盘中最高价；而实盘复盘段（`右侧交易员_复盘与挂单_20261202.md:40`、`20261204.md:40`）复述成「收盘价自持仓期间最高价回撤 ≥3%」，未点明参照价是盘中还是收盘。卡住 `traders/right.py` 的 `should_exit()`。**不阻塞开工**：右交 10-19~12-04 从未建仓（`A股筑底突破颈线选股策略` 定稿后 0 笔成交），两种取法在现有数据上无差异可验。归属：用户（属策略口径，非实现细节）。
- **Q-33（2026-12-06 新增）**：左长「计划内分批建仓」到底现行有效还是已废止。两处原文冲突：①`左侧长期持有_执行手册v1.1切换登记_20261024.md:76` 把「无计划的越跌越买」列为禁止，括号注「**计划内分批合法**，判定五条件：4/4 门槛 + 预算内 + 批间距 ≥5 交易日 + 每批 ≤ 该标的预算 1/3 + 合计不超上限」；②同手册 `:101/:117` 与 `左侧长期持有_全池LS重算与挂单_20261124.md:135` 写「建仓口径固定为 **1/3 仓位一次到位，不加仓**」。两者对「能否分批」结论相反。卡住 `traders/leftlong.py` 的建仓分支与 `base.py:434-436` 的「已持仓不买」是否对左长开口子。**不阻塞开工**（左长实盘加仓笔数 = 0，两种口径历史结果相同）。归属：用户。**本契约 §2.7 暂按②（一次到位、不加仓）写，即当前实现**，若用户拍板走①，§2.7 的五个条件已备好可直接启用。
