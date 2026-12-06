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

    def compute_fees(self, side: str, amount: float) -> tuple[float, float]: ...
    def calc_position_size(self, total_asset: float) -> float: ...
    def check_t_plus_1(self, holding: Holding, as_of: date) -> bool: ...
    def check_ban_period(self, code: str, as_of: date) -> bool: ...
    def apply_stops(self, as_of: date, data: DataPort) -> list[Trade]: ...
    def buy(self, code: str, as_of: date, reason: str) -> Trade: ...
    def sell(self, code: str, as_of: date, op_type: str, reason: str) -> Trade: ...
    def report(self, as_of: date) -> TraderReport: ...
```

### 2.1 `compute_fees`

```python
def compute_fees(self, side: str, amount: float) -> tuple[float, float]:
    """
    计算手续费与印花税。
    参数 side: '买入' 或 '卖出'
    参数 amount: 成交金额（qty × price），单位元
    返回 (fee, tax)
    买入: fee = amount * 0.0003, tax = 0
    卖出: fee = amount * 0.0003, tax = amount * 0.0005
    """
```

**契约**：费率 `0.0003`（万三，双边）与 `0.0005`（0.05%，卖出单边）必须是 `config.py` 的常量，不许写死在函数体里。

**验收**：需求 §4.4 两条公式必须逐字实现：
- 买：`cost_total = 成交额 × (1 + 0.0003)`
- 卖：`net_proceeds = 成交额 × (1 - 0.0003 - 0.0005)`

### 2.2 `calc_position_size`

```python
def calc_position_size(self, total_asset: float) -> float:
    """
    计算单只开仓金额上限。
    返回 单笔上限 = total_asset / 3
    """
```

**契约（极易搞错，必须写进注释）**：这是**金额上限**，不是现金门槛。「现金不足 1/3 不能开仓」是错的——判断依据是「本笔金额 ≤ 总资产的 1/3」且「现金足够支付本笔」。用户 2026-10-24 拍板原文：每次开仓新股 = 当时总资产 1/3（约 6.67 万/笔），不叠加 R 制风险上限。

**验收**：`tests/unit/test_trader_base.py::test_position_size` 断言：
- `calc_position_size(600000) == 200000`
- 总资产 205,173.27 时上限 68,391.09，且此时现金 9,265.27 < 68,391.09，**仍然允许用 9,265.27 内的金额开仓**（只要 ≤ 上限）

### 2.3 `check_t_plus_1`

```python
def check_t_plus_1(self, holding: Holding, as_of: date) -> bool:
    """
    判断持仓当日是否可卖。
    返回 True = 可卖；False = 买入当日，T+1 锁定
    """
```

**契约**：买入当日不得卖。乙在买入当日触发则**记触发日、执行顺延 T+1 开盘**；甲从买入日起算，**买入日为第 1 日**。

### 2.4 `check_ban_period`

```python
def check_ban_period(self, code: str, as_of: date) -> bool:
    """
    判断该代码当日是否在禁买期内。
    返回 True = 禁买；False = 可买
    """
```

**契约（丙）**：查询 `trade` 表该账户该代码最近的 `op_type == '止损'` 记录，若距今**交易日数 ≤ 5** 则禁买。**离场日计第 1 日，第 6 日可买**。止盈不进禁买期。

**验收**：`tests/unit/test_ban_period.py`
- 止损日 = 2026-12-01（周二），则 12-01/02/03/04/07 禁买（5 个交易日），12-08 可买（第 6 日）
- 若最近一次是 `op_type='止盈'`，则不禁买

> **上述例子的日历已按 2026-12 真实日历订正（2026-12-05）**：12-01 是**周二**不是周一；12-05 是**周六休市**，12-06 周日，12-07 才是周一。旧例子写「12-02/03/04/05/08 禁买、12-09 可买」把休市的 12-05 当成了交易日、又漏掉 12-07，且漏掉离场当日 12-01 本身也在禁买期内（「离场日计第 1 日」），两处都与本节自己的规则冲突。以规则为准。

#### 2.4.1 数据绑定与交易日历（架构补充，2026-12-05）

原 §2.4 只给了规则与例子，**没说连接从哪来、交易日历从哪来**，`tests/unit/test_ban_period.py:187-201` 已把这个缺口显式判 FAIL。以下三条为补口，实现与测试都必须照此走。

**① 连接来源：`self.conn`，签名不变**

- `check_ban_period` 的签名**保持** `(self, code: str, as_of: date) -> bool`，**不加 `conn` 形参**（改签名会牵动本节 §二 第 61 行与三个插件的调用面，收益不为正）。
- 数据库连接一律从实例属性 `self.conn`（`sqlite3.Connection`）取。基类声明 `conn: sqlite3.Connection` 供类型检查，**不设默认值、不在基类里 `connect()`**：`data/db.py:67` 的 `connect()` 默认落到 `data/stockgroup.db`，而测试用的是 `:memory:`，基类自己连库会把测试打到真实库文件上。
- **不走 `DataPort`**：§四的 `DataPort` 协议没有任何连接或日历方法（`test_ban_period.py` 也不构造它），禁买期查询是账户侧读库，不属于行情端口职责。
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
- 之所以不选「数据缺失报错」：`test_ban_period.py:311-324` 用 `as_of = 2027-01-15`（日历里完全没有这一天）断言结果为 `False`，报错会直接推翻这条既有用例；且禁买期是**拦截条件**而非门禁，门禁才需要「数据没到就退出 3」。
- 反过来说清代价：`n` 偏小导致的多余禁买会体现为「该开仓未开仓」，由报告侧（当日候选与实际开仓的差额）暴露，不靠本方法自证。

**返回类型**：必须返回 `bool` 字面量 `True`/`False`，不得返回 `int`/`None`/可 truthy 的对象（`test_ban_period.py:225-226` 用 `isinstance(result, bool)` 拦）。

### 2.5 `apply_stops`（核心）

```python
def apply_stops(self, as_of: date, data: DataPort) -> list[Trade]:
    """
    套用止损规则甲/乙/丙，返回当日应执行的成交。
    副作用：写 trade / holding / stopcount / ratchet 表。
    """
```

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

### 2.6 `report`

```python
def report(self, as_of: date) -> TraderReport:
    """
    产出复盘四段：总资产/收益、持仓、当日成交、次日计划。
    返回 TraderReport，副作用：无（只读）。
    """
```

**四等式断言（必须内建，不平即 GateFailure）**：

```
① 总资产 = 现金 + 持仓市值
② 总盈亏 = 累计已实现 + 持仓浮盈亏
③ 累计收益率 = 总资产 / 200000 - 1
④ 现金 = 200000 - Σ买入支出 + Σ卖出净得
```

**分母易错点**：当日盈亏率分母是**前一日**总资产（不是本金）；每位交易员分母各自不同；累计收益率分母恒 `200000`。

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
    def bars(self, code: str, n: int) -> list[Bar]: ...
    def snapshot(self, code: str) -> Snapshot: ...
    def pool(self) -> set[str]: ...
    def indicators(self, code: str) -> Indicators: ...
    def moneyflow(self, code: str) -> MoneyFlow: ...
    def valuation(self, code: str) -> Valuation: ...
    def hi_lo_52w(self, code: str, n: int = 250) -> tuple[float, float]: ...
    def close_on(self, code: str, day: date) -> float | None: ...
```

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
