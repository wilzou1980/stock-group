# 股票筛选契约（十判据分档 + 两套资金口径）

**依据**：需求 §3.4（文档甲第 282~319 行）+ `spec.md` FR-103 ~ FR-121（已逐条落为判据）+ `tests/golden/golden_20261203.json` / `golden_20261204.json`（黄金值）。
**创建时间**：2026-12-10（本文件此前缺失，筛选只嵌在 `cli-contracts.md` 命令 7 一节，无表结构与 `ScreenResult` 定义）。
**身份**：本文件是筛选模块的**唯一契约**。`cli-contracts.md` 命令 7 只管命令行行为与 stdout 格式，判据口径一律以本文件为准；两者冲突时以本文件为准，并把 `cli-contracts.md` 改过来。

---

## 一、定位与边界

| 项 | 结论 |
|---|---|
| 入口函数 | `stockgroup/screener/tier.py` 的 `screen(as_of: date, data: DataPort) -> ScreenResult` |
| 允许做什么 | 读 `DataPort`、算十判据、分四档、算两套口径、返回 `ScreenResult` |
| **不许做什么** | **不读 CSV、不写文件、不 import `csv` / `sqlite3`**（与 `report/` 同一条分层原则，`plan.md:212`）。落盘由 `cli/commands.py` 的 `cmd_screen` 做 |
| 不许做什么 | **不生成任何报告文本**。筛选只出档位与判据明细，报告归 `report` |
| 现状 | `stockgroup/screener/` 下只有 `.gitkeep`（0 个 `.py`）；`cli/commands.py:357 cmd_screen` 为 `raise NotImplementedError`（`:368`） |

**为什么单独一份契约**：`ScreenResult` 是筛选与下游（复盘、交易员参考、CSV 明细）之间的唯一数据形状。它此前没有任何文件定义，只散落在 `cli-contracts.md` 的 stdout 示例里——那样谁都能改、改了没人发现。本文件把它固化成 dataclass 字段表。

---

## 二、`ScreenResult` 数据结构（唯一定义）

落在 `stockgroup/screener/types.py`（**与 `traders/types.py` 同一做法**：数据结构与算法分文件，`traders/types.py` **96 行**的先例）。字段名一律**中文语义 + 英文标识符**两列对照，实现只准用英文标识符。

```python
@dataclass(slots=True)
class TierCount:
    """一套口径的四档计数。

    功能：A/B/C/D 四档只数 + 合计，供「sum 必须等于 pool」这条验收直接比对。
    参数：见字段。
    返回：无。
    异常：无。
    副作用：无。
    """

    tier_a: int          # A 档只数
    tier_b: int          # B 档只数
    tier_c: int          # C 档只数
    tier_d: int          # D 档只数

    @property
    def total(self) -> int:
        """四档合计（不是取最后一次赋值，必须真加）。"""
```

| 字段 | 类型 | 含义 | 判据来源 |
|---|---|---|---|
| `as_of` | `str` | 交易日 `'YYYY-MM-DD'` | 入参 |
| `pool` | `int` | 可交易池只数（`len([r for r in data.pool(as_of) if r["tradable"]==1])`，**不是 `len(data.pool())`**） | §三 |
| `main` | `TierCount` | **主口径**四档：Wind20 优先 + 东财 20 日兜底 + 停牌 `none` | FR-107/108 |
| `east` | `TierCount` | **对照口径**四档：全东财 20 日 | FR-118 |
| `m1_mode_full` | `int` | `m1_mode == full` 的只数 | FR-108 |
| `m1_mode_lite` | `int` | **恒 0**（2026-12-31 起 `m1_mode` 无 `lite` 支；字段保留只为旧 JSON 结构兼容，**不得再计数非 0**） | FR-108 / 裁定 20261231 #1 |
| `m1_mode_none` | `int` | `m1_mode == none` 的只数（**停牌 ∪ Wind 20 日为空**，2026-12-31 起无「东财兜底」支，§4.2） | FR-108 / 裁定 20261231 #1 |
| `m1_mode_none_suspended` | `int` | 其中「停牌」成因只数（2026-12-11 加） | §4.2 |
| `m1_mode_none_no_source` | `int` | 其中「两源20日皆空」成因只数（2026-12-11 加） | §4.2 |
| `board_other` | `int` | `board == '其他'` 只数（当日 1：302132），**S-10 靠它才可判** | §6.1 |
| `rows` | `list[StockJudgement]` | 逐只明细，**唯一**的明细来源 | 本文件 §四 |

> **两个新增字段的理由（2026-12-11，W141 反馈 + 开发经理复核）**：`m1_mode_none` 拆两成因，是因为 `none` 现在有两种语义（停牌 / 两源皆空），合并报数会把数据缺口藏起来；`board_other` 是 §6.1 处置第 3 条与 S-10 的硬要求——原文 S-10 要求「单独打印 `board_other`」，但 §二 的 `ScreenResult` 里**没有这个字段**，实现者无从取数，两处自相矛盾，现补齐。**`m1_mode_full + lite + none` 必须等于 `pool`**（三段自检式，见 §4.2）。

**`StockJudgement`（逐只，一行 CSV 的全部来源）**：

| 字段 | 类型 | 含义 |
|---|---|---|
| `code` / `name` | `str` | 代码 / 名称 |
| `board` | `str` | 板块，**涨跌停幅度由它决定**（§六） |
| `f1` `f2` `f3` `f4` | `bool` | 四道基本面门逐项结果 |
| `m1` | `bool \| None` | 主口径 M1 结果。**三态**：`True` 通过 / `False` 有值但不满足 / **`None` 不可判**（停牌、当日或 5 日缺、20 日两源皆空）。`m1_known == (m1 is not None)`，见 §五 补-1 |
| `m1_east` | `bool \| None` | **对照口径** M1 结果，三态语义同 `m1`。`east_known == (m1_east is not None)`，见 §七 |
| `m2` `m3` | `bool` | 另两道资金面逐项结果（缺 → `False`，**不设三态**——M2/M3 缺数即不达标，无「不可判」语义） |
| `p1` `p2` `p3` | `bool` | 三道技术面逐项结果 |
| `m1_mode` | `str` | `full` / `none`（**无 `lite`**，2026-12-31 裁定 #1），M1 用了哪支 |
| `tier_main` | `str` | 主口径档位 `A`/`B`/`C`/`D` |
| `tier_east` | `str` | 对照口径档位 |
| `is_limit_up` / `is_limit_down` | `bool` | 涨跌停（§六，**只记不改档**） |
| `missing` | `tuple[str, ...]` | 缺哪几列导致判不过（空元组 = 无缺失） |

**硬约束**：
1. `rows` 长度 **必须** `== pool`，一只不少。缺数据的票不是剔掉，是**判不过并记 `missing`**——剔掉会让 `sum != pool`，那条验收就失效了。
2. 四档判定**只读 `rows` 里的 bool**，不许读 CSV、不许二次取数。
3. `missing` 非空时，对应判据一律判 `False`（fail-closed，**禁止 `fillna(0)` 蒙过**，`csv-contracts.md` 明令）。

---

## 三、可交易池（`pool`）的口径

- 池 = **`len([r for r in data.pool(as_of) if r["tradable"] == 1])`**，即 `universe_<d>.csv` 里 `tradable=1` 的行数（`port_impl.py:458-506`，`tradable` 在 `:506`：`0 if (is_st or is_delist) else 1`）。

> **`pool()` 返回的是全池，不是可交易池（2026-12-11 实测更正）**：`HubDataPort.pool(as_of)` 直接返回 `universe_<d>.csv` 的全部行，**含 ST 与退市整理**，实测量：`len(pool('2026-12-04'))` = **4,606**，按 `tradable==1` 过滤后才是 **4,423**。契约原文写「池 = `data.pool(as_of)` 的返回长度」是错的，照字面实现会把 ST 和退市票算进池，`sum` 立刻变 4,606，与 `cli-contracts.md:266` 的 4,423 冲突。**实现必须过滤，不许直接把 `pool()` 的长度当池。**

- **黄金值**：`2026-12-03` → **4,424**；`2026-12-04` → **4,423**（`golden_20261203.json:tradable_pool`、`golden_20261204.json:tradable_pool`）。
- **⚠️ 常见错**：`data/collect/universe.csv` 是 4,606 行（全池，含 ST 与退市整理），**不是可交易池**。`cli-contracts.md:266` 写「`sum` 必须等于 4,423，**不是 4,424**」是对的——4,423 是可交易池，4,606 是原始全池。**筛选只跑可交易池**。
- 池只数**每天会变**，不许写成常量；验收一律「四档合计 == 当日 `pool`」，不写死数字。

---

## 四、十判据（逐条可判定，实现不得改写）

### 4.1 基本面 F1~F4（数据源：`data.indicators(code, as_of)`）

| 编号 | 判据 | 字段 | 缺失处理 |
|---|---|---|---|
| **F1** | 扣非归母净利 YTD **> 0** | `np_kcf_ytd` | 缺 → `False` + `missing += ('np_kcf_ytd',)` |
| **F2** | 单季扣非 **> 0** 且 环比 **> 0** | `deduct_q` **且** `deduct_qoq`（**两列都要有值**） | 任一缺 → `False` |
| **F3** | 加权 ROE **≥ 8** | `roe_w` | 缺 → `False` |
| **F4** | 现金流状态 **== `'正常'`** 且 现金/净利 **≥ 0.5** | `cf_to_np_status` **且** `cf_to_np` | 任一缺 → `False` |

**F2 的取数陷阱（最容易踩）**：`deduct_q` / `deduct_qoq` **不在** `indicators_<d>.csv` 的 33 列里（实测表头恰好 33 列、无 `deduct`；`data/contracts.py` 的 `INDICATORS_COLUMNS` 也就没有这两列，`grep -c deduct stockgroup/data/contracts.py` → 0）。它们来自 `财务/derived/derived_<期>.csv`（16 列）。**现成通路**：`port_impl.py:511-560` 的 `indicators()` 已按 `DERIVED_MERGE_COLUMNS = ("period","deduct_q","deduct_qoq")`（`port_impl.py:119`，合并动作在 `:558-559`）把这三列并进返回值，**筛选直接 `indicators.get("deduct_q")` 即可，不需要自己读 derived**。

**F2 的期次陷阱**：derived 单文件含 **3 个报告期**（实测 `derived_2026Q3.csv` 16,756 行 = 2026Q1 5,594 + Q2 5,585 + Q3 5,577），`port_impl._latest_derived_row()` 按 `period` 字符串**取最大者**（`:562-591`）。筛选**不得**自己按 `code` 建索引（会取到文件里最后出现的那期，文件重排就静默取错）。

**F3/F4 阈值**必须走 `config.py` 常量（`config.py:151 FUNDAMENTAL_ROE_MIN = Decimal(8)`、`config.py:154 FUNDAMENTAL_CF_TO_NP_MIN = Decimal("0.5")`），**不许写死在筛选里**；这两个常量已被 `traders/addposition.py:178`/`:185` 使用，筛选与它同源。

### 4.2 资金面 M1~M3（数据源：`data.moneyflow()` + `data.snapshot()`）

| 编号 | 判据 | 字段 | 缺失处理 |
|---|---|---|---|
| **M1** | 当日 **> 0** 且 5 日 **> 0** 且 20 日 **> 0** | `main_net` / `main_net_5d` / `main_net_20d`（20 日按 `m1_mode` 取两套之一） | 任一缺 → **`None`（不可判）**，不是 `False`。`m1_mode` 如实记 |
| **M2** | 量比 **≥ 1** | `vol_ratio` | 缺 → `False` |
| **M3** | 换手率 **1 ≤ x ≤ 15** | `turnover_rate` | 缺 → `False` |

**M1 的现行两支 `m1_mode`（2026-12-31 裁定 #1 + 需求 A-01 覆盖原三支；两段不可拼接比较）**：

| `m1_mode` | 触发条件 | 20 日用哪套 | 20/60 日整列 |
|---|---|---|---|
| `full` | `wind_main_net_20d` **有值** | `wind_main_net_20d`（万元字符串） | 有值 |
| `none` | 停牌（`is_suspended == '1'`）**或** `wind_main_net_20d` 为空 | 不判，M1 直接 `False` | 空 |

> **2026-12-31 裁定口径（`docs/决策/裁定_20261231_分档与监控口径对齐.md` #1；`docs/需求/需求_20261231_Wind缺失期口径对齐.md` A-01）**：
> - **没有 `lite` 支，也不存在「东财兜底」**：用户 2026-12-24 拍板「20/60 日固定只走 Wind」，12-05 Q-05 的东财 `fflow` 兜底被其取代。派生层在 **Wind 缺失期**（`wind_` 六列全空）**不取东财 20/60 日、不回放 moneyflow 缓存**；`main_net_20d/60d` 六列整列留空并登记 gap（见 `csv-contracts.md` §3.5、`cli-contracts.md` §18.8）。
> - Wind 缺失期全池 `m1_mode == none`（12-30 实测非空 0 只）；Wind 有值日全池 `full`。**自检式改为 `full + none == pool`**（旧 `full + lite + none == pool` 作废，见 S-3）。**Wind 恢复日之后是否恢复东财兜底与三支 `m1_mode`，由用户在恢复日另行裁定（需求 §四边界「本次不预埋开关」），实现不得自行切回。**
> - `m1_src` 只在 `full` 时取 `wind`，其余 `none`。历史文件里读到的 `lite` / `east_fallback` 属旧口径，**不与现行数比较**。
>
> **以下为 2026-12-11 旧三支口径（历史记录，已被上段覆盖，不得再照此实现）**：

**M1 的三支 `m1_mode`（`plan.md:335` Q-05 决议，**三段不可拼接比较**）**：

| `m1_mode` | 触发条件 | 20 日用哪套 | 20/60 日整列 |
|---|---|---|---|
| `full` | `wind_main_net_20d` **有值** | `wind_main_net_20d`（万元字符串） | 有值 |
| `lite` | `wind_main_net_20d` 空 **且** `main_net_20d` 有值 | 东财 `main_net_20d`（万元字符串，兜底） | 有值 |
| `none` | 停牌（`is_suspended == '1'`）**或** 两源 20 日皆空 | 不判，M1 直接 `False` | 空 |

> **第 ④ 支（2026-12-11 补，W141 实测发现）**：契约原文只写「`none` = 停牌」，但 12-04 池内 `wind_main_net_20d` 空的 **254 只里停牌是 0 只**，其中 **229 只两源 20 日皆空**。这些票按原文字面**无类可归**：既不是 `full`（Wind 空）、也不该是 `lite`（东财也空，兜底无值），更不是停牌。必须补「两源皆空 → `none`」这一条，否则实现者只能自己发明规则。实测口径：池 4,423 只中 `full` 4,169 / `lite` 25 / `none` 229，三段相加 = 4,423（**相加必须等于池，这是 `m1_mode` 的唯一自检式**）。
>
> 注意 `none` 现在是**两种成因**（停牌、两源皆空），报数时必须分开打印（`none_suspended` / `none_no_source` 两个计数），**不得合并成一个 `none` 就交差**——两者的处置完全不同：停牌是当日不可交易，两源皆空是数据缺口。
>
> **不需要再加 `m1_mode_none_base_missing` 之类的第三个成因字段（2026-12-11 裁决，驳回）**：W142 曾提出「`none` 应三分（停牌 / 两源皆空 / 无任何基础资金数据）」并建议加字段。实测不成立——按本表四支严格重算 9 天，`停牌 + 两源 20 日空 == none` **逐日全相等，一天都不差**：12-01 `2=0+2`、12-02 `1=0+1`、12-03 `2=2+0`、12-04 `229=1+228`、12-07 `1=1+0`、12-08 `2=2+0`、12-09 `1=1+0`、12-10 `1=1+0`、12-11 `2=2+0`。既然两种成因已经**互斥且穷尽**本表所有 `none`，第三个成因在数据里不存在，加字段只会让实现者以为还有别的分支。
>
> **W142 之所以算出「12-07 有 367 只 none」**，是把「M1 不可判（`M['M1'] is None`）」当成了 `m1_mode == 'none'`。两者不等价：12-07 全池 `m1_mode='none'` 实际**只有 1 只**（`603213 红星发展`，停牌），另外 **366 只**是「当日/5 日有值、两源 20 日皆空」，按本表第 ② 支应记 `none`；但 BOT 侧 `tiered_20261207.json` 把它们记成了 `lite`（脚本走了 `src='lite_no20src'` 这个**契约里不存在**的分支）。这是**数据生产端与契约不符**，不是契约缺字段——契约口径不变，问题在 BOT 侧脚本，记入 §十一 **S-Q-05**。

**`m1_mode` 三段口径以本表为准，不写 `*_cents`**：`moneyflow()` 返回的 21 个键**全部是 `str`**（万元为单位的十进制字符串），**没有任何 `*_cents` 键**（2026-12-11 实测，`sorted(moneyflow('600519','2026-12-04').keys())` 共 21 键：`code`/`d1_tx`/`d5_tx`/`days_20d`/`days_60d`/`flow_last_date`/`main_net`/`main_net_20d`/`main_net_20d_pct`/`main_net_5d`/`main_net_5d_status`/`main_net_60d`/`main_net_60d_pct`/`main_net_status`/`name`/`wind_days_20d`/`wind_days_60d`/`wind_main_net_20d`/`wind_main_net_20d_pct`/`wind_main_net_60d`/`wind_main_net_60d_pct`）。判正负用 `Decimal(值) > 0`，**不许 `float()`**。

**铁律**：`main_net*` 与 `wind_main_net*` 两套列**绝不合并、绝不相加、绝不互相填充**（`data-model.md:597`，12-03 实测两源符号相反占 49.6%，见同文件 `:599`）。

**「Wind20 空的只数」≠ `lite` 只数**：池内停牌记 `none` 不记 `lite`。实测 12-03 池内 Wind20 空 272 = `lite` 270 + `none` 2。**验收时两组数分开报，不许相减倒推成一组**。

> **↑ 旧三支口径（`lite`/东财兜底）结束**：2026-12-31 裁定 #1 起作废，现行两支口径见本节开头的表；本段以下不再出现 `lite` 分支。

**当日/5 日两列**：M1 的「当日」与「5 日」**只用东财那套**（`main_net` / `main_net_5d`），不走 Wind——Wind 那套只有 20/60 日，没有当日/5 日列（`data-model.md:596-632` 只有 4 个 `wind_*` 列，全是 20/60 日）。这是 Q-05 决议原话「不加 Wind 当日/5 日列」。

### 4.3 技术面 P1~P3（数据源：`data.bars()` + `data.hi_lo_52w()`）

| 编号 | 判据 | 算法 |
|---|---|---|
| **P1** | 收盘 **>** MA20 | `mean(close_cents[-20:])`，**含当日、共 20 根** |
| **P2** | 收盘 **>** MA60 | `mean(close_cents[-60:])`，**含当日、共 60 根** |
| **P3** | 距 52 周高点 **≥ −0.25** | `dist = last / hi52 − 1`，`hi52 = max(high_cents)` 取近 250 根 |

**P1/P2 的根数不足**：不足 20 / 60 根 → `False`（**不许按「取得到的根数」凑平均**）。均线一律**含当日**，与 `rightlong._distance_to_high_pct()` 同风格。

**P3 的 `dist_hi52` 是比率不是价差**：`≥ −0.25` 意思是「距 52 周高点跌幅不超过 25%」，不是「价差不超过 0.25 元」。**保留 4 位小数、`ROUND_HALF_UP`** 后再比（与 `rightlong.py:100 _distance_to_high_pct()` 同一刻度，4 位）。

**52 周窗口**：`max(high) for bar in bars[-250:]`，与右交形态搜索窗口**同长但不同量**（右交那 250 是形态搜索窗口，这里是 52 周极值窗口，`trader-contracts.md` §3.3 已明确分开记）。

---

## 五、分档规则（四条，`spec.md:258-261` 原文）

```
A = fAll and m_pass == 3 and (P1 or P2)
B = fAll and m_pass >= 2 and pAny
C = fAll and m_pass >= 2
D = 其余
```

> **补-2（2026-12-31 加，裁定 #2 + 需求 A-02）：分档闸门两套口径，按当日派生数据状态自动择一，整日统一、不得逐只混用。**
>
> | 口径 | 适用条件（当日 as_of 判定） | 闸门规则 | 12-30 实测 |
> |---|---|---|---|
> | **A · Wind 有值闸门**（12-11 补-1 原口径） | 当日池内 `wind_main_net_20d` **存在非空值**（Wind 有值） | `m1_known = (M1 is not None)`；为假**整只直接落 `D`**，A/B/C 都不进 | — |
> | **B · Wind 缺失期口径**（12-29 用户「Wind 缺失期临时口径」） | 当日 `wind_` 六列**全空**（12-30 实测非空 0 只） | **M1 记不通过（`False`）、M2/M3 照算**；B/C 按其余判据**照常分档**；**不判 A**（A 档不可判）；明细 `m1_known` 列照实为 `0` | A 0 / B 47 / C 46 / D 4328（池 4421） |
>
> **口径 B 的精确写法（实现照此，不许自创）**：
> 1. `M['M1'] = None`（M1 不可判，如实记）；分档时 `M1` 按 `False` 计入 `m_pass`（即 `m_pass = int(M2) + int(M3)`，**不是**把 M1 判成 True）。`m1_known = (M['M1'] is not None) = False`，**明细 CSV `m1_known` 列照实写 `0`**。
> 2. 去掉「`m1_known` 为假整只 D」的前置：`A/B/C/D` 四条按其字面 + `M1=False` 计算。因为 `A` 要求 `m_pass == 3` 而 `M1=False` 使 `m_pass <= 2`，**A 档自然恒为 0（A 档不可判）**——不许为此另加规则、不许把 F 全过且 M2/M3 全过且 P1/P2 的票升档或降档。
> 3. `m_pass >= 2` 在 `M1=False` 下等价于 `M2 and M3`；`B` 还需 `pAny`，`C` 不需。**不许写「缺失期 B = ⋯」的新公式**，仍走同一个四条字面。
> 4. 一套 `grade()` 两套口径：入参新增一个「是否缺失期」的开关位（实现名自选，如 `wind_missing: bool`），**不得写成两份分档函数**。口径 A 下 `wind_missing=False` 行为与现行逐字节一致（`if not m1_known: return TIER_D` 保留）。
> 5. **Wind 恢复日之后是否恢复东财兜底与三支 `m1_mode`，由用户在恢复日另行裁定**（需求 §四边界「本次不预埋开关」）——实现不得按「Wind 有一值就自动回口径 A 之外的第三套」。
>
> **补-1（2026-12-11 加，W141 实测 + 开发经理独立复核；同日按用户拍板修订 `m1_known` 定义）：上面四条全部前置一条 `m1_known`。**（**2026-12-31 起：本补-1 只在口径 A「Wind 有值日」适用；Wind 缺失期按上表补-2 口径 B 执行**）
>
> `m1_known = (M1 判据 is not None)`，即 **M1 这一项有可判值**（不是「20 日至少一源有值」）。`m1_known` 为假时**整只直接落 `D`，不进 A/B/C 任何一条**——不是「M1 判 False、其余照算」，而是**连 C 都进不去**。
>
> **为什么不能用 `m1_mode != 'none'` 作判据（2026-12-11 实测反例，会算错 2 只）**：`m1_mode` 记的是「20 日该用哪一源」，而 12-07 起东财 20/60 日整列空、脚本走 `src='lite_no20src'` 分支时，`m1_mode` 仍记 `lite` 但 `M['M1']` 实为 `None`——**M1 一个可用源都没有**。逐日实测 `m1_mode='lite'` 中 `M1 is None` 的只数：12-07 **366/366**、12-08 **295/295**、12-09 **426/426**、12-10 **6/326**；12-01 **0/2924**、12-04 **0/25**。即 12-07~12-09 三天的 `lite` **全部** M1 不可判。反例：12-07 `600455 博通股份`、12-08 `003025 思进智能` 均 `m1_mode='lite'`、`M={'M1': None, 'M2': True, 'M3': True}`、`f_pass=4`、`m_pass=2`，黄金档位 **`D`**；按 `m1_mode != 'none'` 会算成 `C`，各错 1 只。
>
> **`m1_mode` 与 `m1_known` 是两件事，不得互相顶替**：前者答「20 日用了哪一源」（报数用，三段不可拼接），后者答「M1 能不能判」（分档闸门用）。`m1_mode='full'` 且当日/5 日缺票同样 `m1_known=False`；`m1_mode='lite'` 也可因无源而 `m1_known=False`。
>
> **为什么必须有这条**：`C = fAll and m_pass >= 2` 不要求 `pAny`，也不要求 M1 通过，所以一只 M1 完全无数据的票照样能凑够 `m_pass == 2` 落进 C。12-04 的 `600455 博通股份`就是如此——`f_pass=4`、`m_pass=2`、`p_pass=0`、`wind_main_net_20d` 为 `None`，黄金档位是 **`D`**，而按原四条字面算出 **`C`**。
>
> **实测验证（2026-12-11，`tiered_20261204.json` 全池 4,423 只用其自带 `f_pass`/`m_pass`/`p_pass` 字段反推）**：
> - 原四条字面：**不符 1 只**（就 `600455`，黄金 `D`、算得 `C`）
> - 加 `m1_known` 前置：**不符 0 只**
> - 佐证分布：`wind20` 为空的 254 只**全部落 D**；A/B/C 三档共 87 只的 `wind20` **全部非空**（0 只缺失）
>
> **注意**：这条不是「按数字凑」凑出来的规则。它的语义是「M1 是分档的必要条件之一，数据都没有的票不许进有级别的档」——A/B/C 三档都要求至少 2 项资金面通过，而 M1 是其中权重最大的一项，M1 无数据则该票的资金面结论不成立，只能归为不可评级。写进契约是为了让实现者照做，不是让实现者去猜。

| 符号 | 定义 |
|---|---|
| `fAll` | F1~F4 **全过**（`f1 and f2 and f3 and f4`） |
| `m_pass` | M1~M3 **过几项**（0~3 的整数） |
| `pAny` | P1~P3 **任一项** |
| `m1_known` | **`M1 is not None`**（M1 有可判值）。**口径 A（Wind 有值日）**：为假则整只落 `D`，见补-1；**口径 B（Wind 缺失期）**：M1 记 `False`、M2/M3 照算、不判 A，见补-2。**不是 `m1_mode != 'none'`** |

**执行顺序**：`A` → `B` → `C` → 其余 `D`，**先命中先走**（互斥，一只票只落一档）。

**这四条是引用，不是新口径**——原文在 `spec.md:258-261`（FR-114~117）。**任何人不得在实现里改写成「A 优先于 B、B 包含 C」之类的等价说法**——它们是四个独立条件：`C` 不含 `pAny` 要求、`B` 含 `m_pass >= 2` 但 `A` 要 `== 3`，写成嵌套会静默改口径。

**四条自检（实现必须过）**：
1. 一只票只落一档，`tier_a + tier_b + tier_c + tier_d == pool`。
2. `A ⊆ (m_pass == 3)`，`B ⊆ (m_pass >= 2 and pAny)`，`C ⊆ (m_pass >= 2)`。取 `rows` 反查计数必须与四档计数逐项相等（**同一份 `rows` 不许出现两种算法给出两个数**）。
3. `m_pass == 0` 的票必然落 `D`（`fAll` 也救不了它）。
4. **口径 A（Wind 有值日）：`m1_known == False`（即 `M1 is None`）的票必然落 `D`**——不是「永不落 A」而是**四档都进不去，直接 D**（补-1）。**口径 B（Wind 缺失期，2026-12-31 起）：去掉该前置**——`m1_known` 照实记 `0`，M1 按 `False` 计入 `m_pass`，B/C 按其余判据照常、**A 档恒 0**（补-2）。注意 `m1_mode != 'none'` 不等于 `m1_known`：12-07~12-09 的 `lite` 票 M1 全为 `None`，`m1_mode` 却是 `lite`。**两种口径不得逐只混用；判别开关只看当日池内 Wind 六列是否全空，整日统一。**

**关于 A 档的 `(P1 or P2)` 与 `pAny`——已裁定，A 档只用 `(P1 or P2)`，禁 `pAny`（2026-12-11 用户拍板）**：契约 §五原文 `A = fAll and m_pass == 3 and (P1 or P2)` 即最终口径，**不得改写**。`pAny` 是 P1~P3 任一项，**只许用于 B 档**，A 档用 `pAny` 会把「离 52 周高点近但站不上均线」的票错升为 A。

- **语义差别**：P1 = 收盘 > MA20，P2 = 收盘 > MA60，P3 = 距 52 周高点 ≥ −25%。A 档要求**站上均线**（趋势已成），**不认** P3（位置够近）；B/C 档才用 `pAny`。故 A **严于** B。
- **`spec.md:258` FR-114、`docs/需求/股票投资组程序化_需求文档_v1.md:310` 与本契约三处一字不差的 `(P1 or P2)` 是原始需求，不是笔误。**
- **实测判别票（12-01~12-10 八天全扫，`tiered_<d>.json` 自带 `F`/`M`/`P` 字段反推）**：

| 日期 | 代码 | 名称 | F | m_pass | P1/P2/P3 | 黄金档 | `pAny` 会算成 |
|---|---|---|---|---|---|---|---|
| 20261201 | 300908 | 中炬食品 | 全过 | 3 | F/F/T | **B** | **A** |
| 20261201 | 600461 | 洪城环境 | 全过 | 3 | F/F/T | **B** | **A** |
| 20261207 | 600461 | 洪城环境 | 全过 | 3 | F/F/T | **B** | **A** |
| 20261210 | 600461 | 洪城环境 | 全过 | 3 | F/F/T | **B** | **A** |

- **全 8 天合计不符只数**：A 用 `(P1 or P2)` → **0 只**；A 用 `pAny` → **4 只**。即 `pAny` 是**可证伪的错**，不是「无法区分的两种写法」。先前 12-03/12-04 两天得出「无法区分」，是因为那两天恰好没有 P1/P2 皆假而 P3 真的票，**样本不足，不是无差别**。
- **实现自检**：A 档票必须满足 `p_pass` 的 P1 或 P2 为真；若某票 `tier=='A'` 而 `P1==False and P2==False`，即为违反本裁定。

---

## 六、涨跌停判定（FR-119~121，只记不改档）

```
涨停价 = (Decimal(str(prev_close)) * (1 + pct)).quantize(Decimal('0.01'), ROUND_HALF_UP)
跌停价 = (Decimal(str(prev_close)) * (1 - pct)).quantize(Decimal('0.01'), ROUND_HALF_UP)
涨停 = (close == high) and (close >= 涨停价)
跌停 = (close == low)  and (close <= 跌停价)
```

**四个价格一律取 `snapshot()`，禁止取 `bars()`（2026-12-11 补，W141 实测发现契约漏写）**

> `prev_close` / `close` / `high` / `low` 四值必须**同源**，且取自**当日快照** `data.snapshot(code, as_of)` 的 `prev_close_cents` / **`last_cents`** / `high_cents` / `low_cents`。
>
> **注意 `snapshot` 的收盘价字段名是 `last_cents`，不是 `close_cents`**（实测 21 键：`amount`/`amplitude`/`code`/`float_mv`/`high`/`high_cents`/`is_suspended`/`last`/`last_cents`/`low`/`low_cents`/`name`/`open`/`open_cents`/`pb`/`prev_close`/`prev_close_cents`/`total_mv`/`turnover_rate`/`vol`/`vol_ratio`——**没有 `close`/`close_cents` 键**，写 `snap["close_cents"]` 会直接 `KeyError`）。
>
> **为什么必须同源、且必须用 snapshot**：12-03 用 `bars` 算出涨停 **82** 只，黄金值是 **81** 只，多 1 只；同一批票改用 `snapshot` 后两天**逐项全等**：
>
> | 日 | 黄金 涨停/跌停 | `bars` 源 | `snapshot` 源 |
> |---|---|---|---|
> | 2026-12-03 | 81 / 16 | **82 / 16** ✗ | **81 / 16** ✓ |
> | 2026-12-04 | 33 / 62 | 33 / 62 | **33 / 62** ✓ |
>
> `bars` 与 `snapshot` 在个别票上 `prev_close` 有常数差（两个数据源抓取时点不同），**混用两个源算一个判据必然翻面**。这正是 `data-model.md` 那条「两源不许混算」铁律在涨跌停判据上的具体落点。
>
> **实现禁令**：`limit_prices()` 的入参与判定用的 `close`/`high`/`low` **必须来自同一次 `snapshot()` 调用**，不许一个取 snapshot、另一个取 `bars[-1]`，也不许把 `bars` 的 `close_cents` 与 `snapshot` 的 `prev_close_cents` 拼在一起。

**必须用 `Decimal` + `ROUND_HALF_UP`，禁内置 `round()`**（银行家舍入：`10.05×1.1` 应为 `11.06`，内置 `round()` 得 `11.05`）。
**唯一实现**：`stockgroup/data/contracts.py:42 limit_prices(prev_close, pct)` 与 `:82 board_price_limit_pct(board)`。筛选**只准调用，不准另写**（`data-model.md:1526` 明令）。

### 6.1 涨跌停幅度（`pct`）取自 `board` 列

| `board` 取值 | `pct` | 常量 |
|---|---|---|
| `沪主板` / `深主板` | `0.10` | `config.PRICE_LIMIT_MAIN`（`config.py:261`） |
| `创业板` / `科创` | `0.20` | `config.PRICE_LIMIT_GEM`（`config.py:264`） |
| **`其他`** | **`0.10`（兜底）** | ⚠️ 见下 |

> **常量名更正（2026-12-11）**：上一版写 `PRICE_LIMIT_CHINEXT`，该常量**不存在**。实际是 `config.PRICE_LIMIT_MAIN: Decimal = Decimal("0.10")`（`config.py:261`）与 `config.PRICE_LIMIT_GEM: Decimal = Decimal("0.20")`（`config.py:264`），`contracts.py:105-106` 引用的就是这两个。

**⚠️ 已知缺陷（2026-12-10 实测，非本文杜撰）**：`data/collect/universe.csv` 4,606 只里 board 分布为 沪主板 1,700 / 深主板 1,494 / 创业板 1,411 / **其他 1**，那 1 只是 `302132 中航成飞`（深交所 302 号段，属创业板，实际幅度 20%）。`contracts.py:103 board_price_limit_pct()` 只字面匹配「创业板」「科创」，该股会落 10% 兜底 → **涨停价算错**。

**处置（本契约定的，不是可选）**：
1. 筛选**照实调用** `board_price_limit_pct()`，不自己加 `code.startswith("302")` 之类的硬编码特例——那会在板票规则变化时变成第二份真相。
2. 该缺陷的**正解在源侧**：`universe_<d>.csv` 的 `board` 列应把 `302132` 标为 `创业板`。这属数据整理员的产出（`data_hub/标的池/`），不由筛选代码修。
3. **在源侧修正前**，筛选必须在 stdout 里**如实打印** `board_other` 只数（当日为 1），不许静默兜底。**禁止**因此把 302132 从池里剔掉——剔掉会让 `sum != pool`。
4. 全池 **无 ST 5% 档**：`config.py` 只有主板 10% / 双创 20% 两个常量；ST 股本在池外（`tradable=0`），故当前**不需要** 5% 档。若日后 ST 进池，须先回来加档，不许用 10% 兜底糊过去。

---

## 七、两套口径（FR-118，必须同时输出）

**两套口径的唯一差别只有一个：M1 的 20 日取哪一源。** 其余 F1~F4、M2、M3、P1~P3、分档四条**完全共用同一份代码**（一个 `grade()` 函数，入参为 `fAll`/`m_pass`/`pAny`/`m1_known` + 2026-12-31 加的一个缺失期开关位，见 §五补-2 第 4 条），**不许写两份分档实现**。**Wind 缺失期两套口径（main 与 east）都会退化为同一值**（无东财 20 日可对照）——对照口径 `east` 在缺失期与 `main` 同档（都按 `M1=False`），不得据此判「两套一致」为口径已对齐；缺 Wind 时 `east` 等同 `main`，验收须另报「east=main 因缺失期退化」。

| 口径 | M1 的 20 日取 | 用途 |
|---|---|---|
| `main` | 按 §4.2 的 `m1_mode` **现行两支**（Wind 有值 `full`、Wind 空 `none`；Wind 缺失期不取东财 20/60 日、不回放缓存，裁定 2026-12-31 #1） | **决策口径**，主输出 |
| `east` | **一律东财 `main_net_20d`**，不看 Wind | 只作对照，不许当决策依据 |

**`east` 口径的缺失处置（2026-12-11 补，W141 实测发现契约漏写）**：

> 东财 `main_net_20d` 为空时，**该票整只落 `D`**，不进 A/B/C。闸门是 **`east_known = (m1_east is not None)`**，不是 `m1_mode`，也不是单看「东财 20 日非空」。
>
> **`m1_east` 的定义（与主口径 `m1` 严格同构）**：东财 `main_net_20d` **非空 且** 当日 `main_net` **非空 且** 5 日 `main_net_5d` **非空 且** 三者皆 `> 0` → `True`；三者皆非空但有不满足 → `False`；**任一为空 → `None`（不可判）**。即 `m1_east` 就是「用东财 20 日那一套、按 §4.2 同一判式算出的 M1」，与 `m1` 只差 20 日取哪一源。
>
> **`east_known` 的正确等价式（2026-12-11 实测，修正本节旧文）**：正确配对是 **`(m1_east is not None)`**，实测 **0 只不符**（12-04、12-07 两天）。旧文写的 `(main_net_20d 非空) != (M['M1'] is not None)` 把**主口径**的 M1 拿来和东财 20 日比，**字面错误**：12-04 不符 **3,639 只**、12-07 不符 **4,056 只**（主口径 full 的票 Wind 有值但东财空，east 口径必须 D，两者本就不该相等）。
>
> **闸门不能只写「东财 20 日非空」**：还须要求当日/5 日非空。实测 12-10 单看「东财 20 日非空」会与 `m1_east is not None` 差 **6 只**（东财 20 日有值但当日 `main_net` 缺，M1 仍不可判）。写成「东财 20 非空 **且** 当日/5 日非空」后差 **0 只**。
>
> **为什么契约原文必须补这一条**：原文只说「`east`：一律东财 `main_net_20d`」，没说东财为空怎么办。12-04 东财 20 日**空 3,868 只**（全池 4,423 只的 87.5%），若按「空就判 M1 False、其余照算」，会算出 `A1 B37 C39 D4346`；按「空则整只落 D」算出 **`A1 B2 C3 D4417`**，后者与黄金值**逐档完全相等**。
>
> **更正上一句的「差 37 只」（2026-12-11 复核实测）**：逐只比对两种写法，实际**移动 71 只**——`B→D` **35** 只、`C→D` **36** 只（35+36=71）。原先写的 37 只是错的，来源已不可考，**不要引用**。两套写法的逐档分布（`A1/B37/C39/D4346` 与 `A1/B2/C3/D4417`）本身是对的，错的是「差 37 只」这个移动量。
>
> **实测验证（2026-12-11，`tiered_20261204.json` 全池 4,423 只）**：
> - `main_net_20d` 为空的 **3,868 只全部落 `tier_east = D`**（0 例外）
> - `tier_east` 分布 `A1 / B2 / C3 / D4417`，与 §8.1 黄金值**逐档相等**
> - 对照 `main` 口径 `A8 / B39 / C40 / D4336`——两套口径差得极远（A 档 8 只 vs 1 只）正是东财覆盖率低造成的，这也是「`east` 只作对照、不能当决策」的实证依据

**两套必须同算同打印**：`ScreenResult.main` 与 `.east` 两个 `TierCount` 字段**都要填、都要打印**，`pool` 必须相等（同一份池、同一批票，只是 M1 源不同）。**禁止**只算一套、或用一套的数冒充另一套。

**禁止跨口径相减做结论**：`main` 与 `east` 的差额**不是**「Wind 与东财的分歧只数」，里面混了「覆盖率差」这一项（东财空 3,868 只直接落 D）。要看两源分歧，必须在**两源都有值**的子集上看，那是另一个统计，不属于本契约。

**硬约束（与上表同源，此处只列不许违反的三条）**：
1. 两套口径**必须同时算、同时打印**，不许只算主口径。
2. **两套结果不许混用**，跨口径比较必须标「不可比」（`data-model.md:597` 同一条铁律）。
3. 两套的 `pool` **必须是同一个数**（同一份池），只判据结果不同。

---

## 八、黄金值与验收

### 8.1 黄金档位（`tests/golden/`，**只在 `data_hub` 当日份可用时可断言，否则 `skipif`**）

| 日期 | `pool` | `main` A/B/C/D | `east` A/B/C/D |
|---|---|---|---|
| 2026-12-03 | 4,424 | 14 / 33 / 11 / 4,366 | 8 / 31 / 9 / 4,376 |
| 2026-12-04 | 4,423 | 8 / 39 / 40 / 4,336 | 1 / 2 / 3 / 4,417 |

> **终验证据（2026-12-11，开发经理独立复算，不是抄架构师数）**：按改后契约的完整规则（`m1_known` 前置 + `east_known` + A 档 `(P1 or P2)`）在两天全池上重算，结果：
> ```
> 2026-12-03 pool=4424 (exp 4424)
>    main (14, 33, 11, 4366) exp (14, 33, 11, 4366) PASS  per-stock-mismatch=0
>    east (8, 31, 9, 4376) exp (8, 31, 9, 4376) PASS  per-stock-mismatch=0
> 2026-12-04 pool=4423 (exp 4423)
>    main (8, 39, 40, 4336) exp (8, 39, 40, 4336) PASS  per-stock-mismatch=0
>    east (1, 2, 3, 4417) exp (1, 2, 3, 4417) PASS  per-stock-mismatch=0
> ```
> **四组档位逐档相等、逐只零不符**。这同时证明了 §五 补-1（`m1_known`）与 §七 east 缺失处置两条规则是对的——少了任一条，12-04 主口径差 1 只或 east 差 37 只。数据源是 `D:\AI文档\BOT\...\股票筛选员\data\tiered_<d>.json`（外部只读），用的是它自带的 `F`/`M`/`P` 判据字段与金额字段，**没有另算十判据**，所以这条验的是「分档规则」不是「判据实现」——判据实现对不对，须由实现批次用 `HubDataPort` 真取数再验一遍。

> **可复现性（2026-12-11 实测更正，W141 结论已由开发经理复核）**：这四组档位**确实可以在本机复现**——`HubDataPort` 直读 `data/stockgroup.db`（行情）与 `data_hub`（派生层），两天八档全对。所以原文「只作记录、不得断言」的说法**不成立**，改为**有条件可断言**。
>
> **但条件必须写清楚**：`data_hub` 的真实路径是 `config.py:57` `DATA_HUB_DIR = BOT_READONLY_ROOT / "data_hub"`，而 `BOT_READONLY_ROOT` = `config.py:51` `BOT_ROOT / "groups" / "股票投资组"` —— 即 **`D:\AI文档\BOT\groups\股票投资组\data_hub`，是仓库外的外部产出目录，不随仓库保存、不受版本控制**。另一侧 `data/stockgroup.db` 虽在仓库路径下，但它是采集产物、同样不进 git（体量 400 MB 级）。
>
> **因此断言的正确写法**（实现批次照此，不许简化）：
> ```python
> # 前提：两个外部输入都在，否则跳过而非失败
> pytest.mark.skipif(
>     not (config.DATA_HUB_DIR / "引用").is_dir() or not config.DB_PATH.is_file(),
>     reason="data_hub 或行情库缺失，黄金值不可复现",
> )
> # 断言：绑固定日期，逐档相等
> assert result.main.a == 8 and result.main.b == 39 and result.main.c == 40 and result.main.d == 4336
> ```
> **三条禁令**：①`data_hub` 缺失时**必须 `skipif` 跳过，不许静默改断言值**；②断言必须**绑死日期**（`2026-12-03` / `2026-12-04`），不许对「今天」断言；③黄金值变了**不许就地改数字让测试变绿**——先证明是 `data_hub` 源侧变了还是代码错了，再决定改哪个（这条对应 `团队协作规范` E-02/E-03）。
>
> **仍未解决的前提**：若要让黄金值在**任何机器**上都能断言（而不是只在装了 `data_hub` 的本机），必须先补一份随仓库保存的当日 `data_hub` 样本（或把它落成 fixture）。这属未决项 S-Q-02，**不阻塞开工**。

### 8.2 可验收项（**这些才是断言**）

| 编号 | 判据 | 判定方式 |
|---|---|---|
| **S-1** | 四档合计 == `pool`，两套口径都闭合 | stdout 的 `sum` 与 `pool` 相等 |
| **S-2** | `rows` 长度 == `pool` | `len(result.rows) == result.pool` |
| **S-3** | `m1_mode` 计数合计 == `pool`（2026-12-31 起两支） | `full + none == pool`；`lite` 恒 0（若出现在现行明细即失败） |
| **S-4** | 四档计数与 `rows` 反查计数逐项相等 | 按 `rows` 的 `tier_main` 分组计数，与 `main` 四档比 |
| **S-5** | `A` 档全部 `m_pass == 3` **且 `P1 or P2` 为真（`pAny` 不算数）**；`B` 档全部 `m_pass >= 2 and pAny` | 取 `rows` 反查：`tier=='A'` 的行必须 `P1 or P2`，出现 `P1==False and P2==False` 即 FAIL |
| **S-5b** | `m1_known` 口径按两套分别验：**Wind 有值日**不得出现 `M1 is None` 却在 A/B/C 的票；**Wind 缺失期** `A` 栏必须 0 且 `B/C` 只由 `M2 and M3`（+`pAny`）决定 | 取 `rows` 反查：有值日 `count(M1 is None and tier != D) == 0`；缺失期 `tier_a == 0` 且 `m1_known` 列全 0。**不得用 `m1_mode != 'none'` 代替**（历史反例：12-07~12-09 的 `lite` 票 M1 全为 `None`，误用会把 366/295/426 只错判） |
| **S-6** | `m1_mode == none` 的票 **0 只**落 A/B/C 任何一档（**必须落 D**） | 取 `rows` 反查，三档各查一次 |
| **S-7** | 两套口径的 `pool` 相等 | `main.pool == east.pool` |
| **S-8** | 幂等：连跑两次同一日期，四档计数与 `rows` 逐字段一致 | 跑两次比 `screen_<d>.json` |
| **S-9** | `screen_<d>.json` 与 stdout 数值一致 | 读 JSON 与 stdout 逐项比 |
| **S-10** | `board=其他` 只数单独打印，不与涨跌停计数合并 | 看 stdout 有无 `board_other` 行 |
| **S-11** | `m1_mode_none` 两成因分开报：`none_suspended + none_no_source == none` | 取 `ScreenResult` 三字段相加比 |
| **S-12** | 涨跌停四价**同源**：`prev_close`/`close`/`high`/`low` 全部来自同一次 `snapshot()` 调用 | 代码审查 + 打桩验证（若混用 `bars`，12-03 涨停会得 82 而非 81） |
| **S-13** | `pool` 取的是 `tradable==1` 过滤后的数，不是 `len(pool())` | 打印两个数：`pool_raw`（应为 4,606 级）与 `pool`（4,423 级），二者必须不等 |

**S-1 的具体形态**（stdout 必须逐字含）：
```
[screen] as_of=<d> pool=<pool>
[screen] main  : A=?  B=?  C=?  D=?  sum=<pool> OK
[screen] east  : A=?  B=?  C=?  D=?  sum=<pool> OK
[screen] m1_mode: full=? none=?  (suspended=? / no_source=?)    # 2026-12-31 起无 lite 项；Wind 缺失期 full=0
[screen] board_other: <?>
```
五行少一行即不通过。`OK` 是程序自检后打印的字面量，**不是人手写的**——`sum != pool` 时应打印 `MISMATCH` 并以非 0 退出。

**口径澄清（开发经理 2026-12-15 22:19，针对 W244 S-6 疑点①）**：`sum=` 后的 `OK`/`MISMATCH` **只表示「四档合计 == pool」这一条闭合关系**（S-1），**不表示整体自检通过**；整体结论以**退出码**（`0` 全过 / `2` 任一条 S-1~S-13 不成立）与 `BAD …` 明细行为准。W244 反证实测：错档时 S-4/S-5 报 `BAD`、退出码 `2`，该行仍显示 `OK` 属**按本定义正确**，**不改实现、不新增第六行**（五行格式既定，不得增行）。

---

## 九、落地产物（`cmd_screen` 负责写，`screen()` 不写）

| 文件 | 内容 | 何时写 |
|---|---|---|
| `data/outputs/<d>/全量明细_<d>.csv` | 逐只一行，含 F1~F4/M1~M3/P1~P3 各列 + `m1_mode` + `tier_main` + `tier_east` + 涨跌停两列 | **恒写** |
| `data/outputs/<d>/screen_<d>.json` | 两套口径的 `{A,B,C,D,sum}` + `m1_mode` 三段 + `pool` + `board_other` | **恒写**（`--json` 与它同源，数值必须一致） |
| `--detail-csv PATH` | 同「全量明细」内容的副本 | 仅给了参数时写 |

**`全量明细_<d>.csv` 的归属**：内容由 `screen()` 计算、由 `cmd_screen` 落盘，`report` **只做自证（字节数/行数/md5）不复写**。理由：明细是十判据的产物，`report` 若自己算一遍就是第二份实现（`plan.md:212` 禁 `report` import `csv` 的硬规则也是这么来的）。

---

## 十、拆文件方案（Q-23 600 行上限）

| 文件 | 职责 | 不许做什么 | 预估行数 |
|---|---|---|---|
| `screener/types.py` | `ScreenResult` / `TierCount` / `StockJudgement` 三个 dataclass | 不含任何判断 | ~110 |
| `screener/tier.py` | 编排：遍历池、调三个判据组、分档、算两套口径、返回 `ScreenResult` | 不含判据算式本身 | ~180 |
| `screener/fundamental.py` | F1~F4 | 不判资金面/技术面 | ~150 |
| `screener/money_tech.py` | M1~M3（含 `m1_mode` 三支）+ P1~P3 + 涨跌停 | 不做分档 | ~260 |

**拆四个而非一锅的理由**：F2 的取数路由（derived 而非 indicators 33 列）与 M1 的三支降级是**两个独立易错点**，各有独立的黄金值；混在一个文件里，12-03 那类「口径换血」排查时无法一眼定位是基本面错还是资金面错。**若实现时任一文件超 600 行：不必回来改本节——600 行自 2026-12-12 起是建议值不是门禁（见 `coding-standard-compliance.md`「超限登记」），但新超限文件须在该表登记；单函数仍受 ≤60 行硬约束。**（原先的「须先回来改本节再拆」规则同日作废。）

---

## 十一、未决问题

| 编号 | 问题 | 卡住什么 | 归属 |
|---|---|---|---|
| **S-Q-01** | `board=其他`（302132）的正解是改源侧 `board` 列，还是筛选里按代码号段特判？本契约定「改源侧 + 如实打印」，但源侧修正要数据整理员动 `data_hub` 产出，需确认谁发起 | 涨跌停价正确性（1 只） | 开发经理 + 数据整理员 |
| **S-Q-02** | 档位黄金值要不要「随仓库保存 `data_hub` 样本」以恢复可复现性？**2026-12-11 实测已确认档位在本机可复现**（两天四组全 PASS），但依赖仓库外的 `D:\AI文档\BOT\...\data_hub`；换机器仍不可复现。不补样本则 S-1~S-13 在别的机器上只能验自洽、验不了档位对不对 | 验收强度（跨机器） | 用户 |
| **S-Q-03** | `screen` 是否要输出「入档理由」人读文本（如「F2 卡在 deduct_qoq」）？现只存 `missing` 列，人读理由在 `report` 层生成。若要，涉及 `StockJudgement` 加字段 | 报告可读性 | 用户 |
| **S-Q-04** | ~~A 档条件 `(P1 or P2)` 与 `pAny` 的写法差异需拍板~~ **已裁定（2026-12-11 用户）：A 档只用 `(P1 or P2)`，禁 `pAny`。** 八天全扫实测判别票 4 只（300908、600461×3），`pAny` 会错升为 A；原「两天无法区分」结论作废（样本不足）。详见 §五 该条 | — | 已结 |
| **S-Q-05** | **BOT 侧 `m1_src='lite_no20src'` 与契约不符**：`tiered_20261207.json` 有 366 只「当日/5 日有值、两源 20 日皆空」的票被记成 `m1_mode='lite'`，按本契约 §4.2 第 ② 支应记 `none`。该标签是 BOT 侧脚本 `D:\AI文档\BOT\groups\股票投资组\股票筛选员\data\tier_<date>.py` 自造的，**契约里没有这个 `m1_src` 值**。影响：12-07~12-09 三天 `lite` 票的 `M1` 全为 `None`（12-07 366/366、12-08 295/295、12-09 426/426），若按 `m1_mode` 判 `m1_known` 会错档。本契约已用 `m1_known = (M1 is not None)` 绕开该数据缺陷，但**数据侧标签本身仍是错的** | 数据侧口径一致性 | 待定（数据整理员 / 股票筛选员，需用户指派） |

**S-Q-01~S-Q-03 不阻塞开工**：S-Q-01 有兜底（如实打印）、S-Q-02 不影响本机验收、S-Q-03 可后补字段。S-Q-04 已结。**S-Q-05 不阻塞开工**（契约已用 `m1_known` 绕开），但它是数据侧真实缺陷，须有人认领，否则每天都会产出一批标签错误的 `tiered_*.json`。
