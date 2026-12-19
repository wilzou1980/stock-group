# 右长五关过滤 · 同板块 ≤2 · 禁买期接入买单链路契约（rightlong-fivegates-contracts）

- 文件：`specs/001-stockgroup-pipeline/contracts/rightlong-fivegates-contracts.md`（**新建**，C-04：此前无同名文件，实测 `ls specs/001-stockgroup-pipeline/contracts/` 为 8 个文件，不含本文件名）
- 出具：技术架构师，2026-12-19（W269 / Work #W102）
- 依据：`docs/决策/裁定_20261219_W269右长五关与同板块及禁买期派工.md`（下称「裁定」，52 行，R1~R10）；`docs/开发/回执_20261218_W267.md` §五 D-3；`specs/001-stockgroup-pipeline/contracts/trader-contracts.md` §一（分层与插件边界）、§2.4（`check_ban_period`）、§四（`DataPort` 八方法，:1004-1028）；手册 `D:/AI文档/股票投资/右侧A级交易策略手册（重建）.md`（:31/:49/:50/:57/:87/:102-104/:116/:119/:469）。
- 范围：只出**接口与验收契约**。本 W269 不写业务代码、不改任何 `stockgroup/` 或 `tests/` 文件、不改 `spec.md`、不 commit。文中所有行号与数值均为 **2026-12-19 实测**（工作树 HEAD `99310f4`，只读真库 `data/stockgroup.db` 与只读区 `data_hub`）。

---

## 零、总览（R1~R10 → 本契约条目）

| 编号 | 事 | 落点（写死） | 作者（C-01） | 本契约 |
|---|---|---|---|---|
| R1~R3 | 右长五关过滤 | `stockgroup/traders/rightlong.py::scan_candidates`（:255-348）返回前过滤 | 后端开发工程师（该文件创建者，git 首提交作者署名「软件开发师」，按 C-01 三步法第 3 条以其为内容作者） | §一 |
| R4/R5 | 同板块 ≤2（仅右长） | `stockgroup/cli/buy_orders.py::build_buy_orders`（:67）内，**在调 `trader.buy` 之前** | 开发经理（该文件创建者） | §二 |
| R6 | 禁买期接入 | 与 R5 **同一层同一处**：`build_buy_orders` 内 | 开发经理 | §三 |
| R7 | 财务造假永久排除 | **不在本契约实现**，只登记缺口（无数据源） | 待另立 | §四.3 |
| R8 | 左长/右交 | 左长无五关；右交无五关无同板块；左长同板块 ≤2 另立 | — | §一.5 |
| R9 | 12-11 验收基线 | 右长候选 30→**0**、右长买入挂单 29→**0**；左长 214、右交 1 不变 | — | §六 D-2~D-3 |
| R10 | 卡点明细/报告 | 本轮**只过滤、不出明细**；不改 `BRIEF_SECTION_TITLES` 与 `wechat.py` | — | §四 |

**共同硬约束（照抄不重定义）**：

- 命令行**17 个子命令不扩**；不加新开关。实测 `python -m stockgroup -h | grep -c "^    [a-z]"` = 17。
- 五个约束原件不动：`settle.py` / `settle_buys.py` 一行不改；`traders/base.py` 的 `buy` / `check_ban_period` 一行不改；`traders/buy.py::plan_buy` 一行不改；`BRIEF_SECTION_TITLES`（`stockgroup/report/model.py:43`，十节）不动；`stockgroup/report/wechat.py` 不动。
- `candidates` / `candidate_count` 语义不变：`candidates` 只放**五关全过**的候选，`candidate_count = len(candidates)`（`trader_run.py:996-997`）；「进入名单」绝不进 `candidates`、不计入 `candidate_count`（裁定 R10；`docs/架构/legacy产物字段映射定稿_20261216.md:210`）。
- 金额一律整数分；比率一律 `Decimal`（禁内置 `round()`）；比较用未取整原值（裁定 R3）。
- 测试不得写 `data/outputs/`、`data/collect/`、真库 `data/stockgroup.db`；文件一律 LF。
- 解释器 `D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe`（3.12.14）；`PYTHONPATH="vendor;."`。

---

## 一、五关过滤（R1~R3）

### 1.1 现状（实测）

| 项 | 实测 | 命令/位置 |
|---|---|---|
| 候选链 | 只做 FR-069~FR-080 池过滤，`rows.sort(...)` 后原样返回全部进入者 | `stockgroup/traders/rightlong.py:255` `scan_candidates`；`:347` sort；`:348` `return [candidate for _, candidate in rows]` |
| 五关字段 | **0 命中**：代码里没有 `newhigh` / `above5` / `meas` | `grep -c "newhigh\|meas\|above5" stockgroup/traders/rightlong.py` → `0` |
| 追高 | 只有 MA5 文案「，追高警示：高于 5 日均线 x 个百分点」，不剔；判据是 `RIGHTLONG_CHASE_ABOVE_MA5=Decimal("5.0")` | `:325-332`（`above_pct=(last−ma5)/ma5*100`）；`config.py:195` |
| 测度比 | 全文无 `room` / `risk` / `meas` 判定（FR-079 只写了公式） | `rightlong.py` 全文 |
| 12-11 现状 | `candidate_count=30`、买入挂单 29、卖出 0 | `python -m stockgroup trader rightlong 2026-12-11 --json --db data/stockgroup.db`（实测） |

### 1.2 判定式逐字与量纲（写死，实现方不得改写）

来源逐字：`D:/AI文档/BOT/groups/股票投资组/右侧长期持有交易员/data/cand_20261211.py:30-40` 的 `judge(o)`；阈值与手册 `右侧A级交易策略手册（重建）.md:31/:49/:50/:87/:102-104/:116/:469` 一致。**不得新增或调整任何阈值**。

设（单位：分，均为整数；比率均为 `Decimal`，保留实现内部精度、比较时不取整）：

```
hi      = hi_lo_52w(code, as_of_text)[0]          # 52 周最高价（分）
last    = bars[-1]["close_cents"]                 # 当日收盘（分）
brk     = max(b["high_cents"] for b in bars[-120:-6])   # 突破价（分），窗口 RIGHTLONG_BREAK_WINDOW_START/END
stop    = stop_cents                              # 现有实现：round(last − 2×ATR14)，:321-324
newhigh = last >= hi                              # 布尔
dist    = (last / hi − 1) × 100                   # 百分点（不是小数！）
above5  = (last / brk − 1) × 100                  # 百分点，相对突破价（不是相对 MA5）
room    = (hi − last) / last                      # 小数
risk    = (last − stop) / last                    # 小数
meas    = room / risk   ，risk <= 0 时 meas 记 0   # 与旧脚本 `meas = room/risk if risk else 0` 逐字一致
```

五道判定（**命中即剔除该候选**）：

| 关 | 判定式（逐字） | 备注 |
|---|---|---|
| ① | `_breakout_days_recent(bars, brk) < config.RIGHTLONG_BREAK_DAYS` → 剔 | **已实现**（`:313`），保留，不改 |
| ② | `(not newhigh) and dist > -2.0` → 剔 | 新增；`newhigh=True` **豁免** |
| ③ | `volr < 1.3` → 剔 | **已实现**计算（`:315` `_volume_ratio`），新增判定；阈值取 `RIGHTLONG_MIN_VOLUME_RATIO` |
| ④ | `above5 > 5.0` → 剔 | 新增；**不豁免**；判据是 `above5`（相对突破价），**不是**现有 MA5 文案 |
| ⑤ | `(not newhigh) and meas < 1.5` → 剔 | 新增；`newhigh=True` **豁免** |

**量纲硬约束（裁定 R2 明令）**：

1. 现成函数 `_distance_to_high_pct(last_cents, hi_cents)`（`:103`）返回的是**小数**（`(last/hi−1)`，`quantize(_DIST_STEP=1e-6)`），**不得**直接与 `-2.0` 比较。实现必须另有百分点口径（模块级新函数或就地 `*100`），且 ② 的比较对象恒为百分点。
2. 现有 `:305` 的池过滤 `if dist < Decimal(str(config.RIGHTLONG_MAX_DIST))`（`-0.03`，小数口径，FR-071）**原样保留**；② 是**额外**一道，不是替换。
3. ⑤ 的 `stop` 必须复用 `:321-324` 算出的 `stop_cents`（Wilder ATR14、`_PRICE_STEP=0.01`、`ROUND_HALF_UP`），**不得**另算一套 ATR。
4. 所有比较用未取整原值：`Decimal` 与 `Decimal("1.3")` / `Decimal("1.5")` / `Decimal("5.0")` / `Decimal("-2.0")` 比，禁止先 `round(x, 2)` 再比。实测三处「两位小数会把结论翻面」的样本：`601225` volr 未取整 `1.3008`（取整显示 1.30，仍 >1.3）、`603889` `1.3009`、`000538` `1.3143`；`002563` dist 未取整 `-2.0000`（**恰等 −2.0，不命中 ②**）。

### 1.3 落点与改动范围（写死，实现方不得另选）

- 过滤位置：`scan_candidates` 内、`stop_cents` 算完（`:324` 之后）、`rows.append(...)`（`:336`）之前；命中任一道即 `continue`，不 append。之后 `:347` 排序、`:348` 返回不变。
- 允许的改动：新增**模块级**辅助函数（不得加进 `RightLongTrader` 类体——`tests/unit/test_plugin_boundary.py:101` `test_plugin_has_no_extra_members` 只允许插件的自有成员是 `scan_candidates` / `should_exit`；`:27` `ALLOWED_PLUGIN_MEMBERS`）。
- `Candidate` 字段**不增不减**：不加卡点字段、不改 `reason` 的既有格式、不改 `structure_cents` 语义（`stockgroup/traders/types.py:36-63`；`stockgroup/cli/trader_view.py:180-205` 的 5 键 payload 不变）。
- 模块 docstring 需同步：`:1` / `:9-11`（「**不剔除**——只进理由文本」）/ `:261`（「追高只标不剔」）——实现后这三处表述与行为矛盾，必须改文案（文案由实现方改，因为 `rightlong.py` 的修改权归其创建者）。
- `trader.buy` / `plan_buy` / `base.py` **零改动**（`plan_buy` 是共享基类调用点，改它要动 `traders/buy.py`，且会连带 6 处直调它的旧用例，见 §七）。

### 1.4 12-11 逐只卡点期望（30 只进入名单 → 通过 0）

复算方法：用程序自己的数据端口（`HubDataPort(config.DB_PATH, config.DATA_HUB_DIR)`）取 `bars` / `hi_lo_52w`，按 §1.2 公式复算。**实测输出与 BOT 复盘逐只一致，卡点分布一致**：`{'①': 0, '②': 21, '③': 17, '④': 12, '⑤': 27}`，「进入 30 → 通过 0」。

| 代码 | 名称 | 收盘(元) | 距高 | 量能 | 距突破 | 测度比 | 卡点 |
|---|---|---:|---:|---:|---:|---:|:--|
| 603883 | 老百姓 | 16.52 | −1.37% | 3.31 | +7.41% | 0.21 | ②④⑤ |
| 603939 | 益丰药房 | 28.78 | −0.28% | 2.23 | +3.97% | 0.04 | ②⑤ |
| 603658 | 安图生物 | 40.20 | −1.95% | 2.22 | +0.10% | 0.33 | ②⑤ |
| 603355 | 莱克电气 | 37.96 | −2.47% | 2.12 | +7.38% | 0.28 | ④⑤ |
| 002946 | 新乳业 | 19.26 | −2.83% | 2.11 | +4.11% | 0.40 | ⑤ |
| 603766 | 隆鑫通用 | 17.75 | −1.06% | 1.99 | +6.54% | 0.16 | ②④⑤ |
| 600887 | 伊利股份 | 34.70 | −1.25% | 1.75 | +2.72% | 0.27 | ②⑤ |
| 603233 | 大参林 | 23.56 | −1.13% | 1.52 | +8.62% | 0.15 | ②④⑤ |
| 600519 | 贵州茅台 | 1542.00 | −0.52% | 1.47 | +3.16% | 0.12 | ②⑤ |
| 600285 | 羚锐制药 | 26.20 | −0.98% | 1.43 | +6.33% | 0.17 | ②④⑤ |
| 000538 | 云南白药 | 57.68 | −1.06% | 1.31 | +1.85% | 0.28 | ②⑤ |
| 603889 | 新澳股份 | 7.18 | −0.28% | 1.30 | +7.65% | 0.05 | ②④⑤ |
| 601225 | 陕西煤业 | 29.40 | −0.81% | 1.30 | +3.01% | 0.15 | ②⑤ |
| 603009 | 北特科技 | 71.95 | −1.98% | 1.26 | +25.02% | 0.17 | ②③④⑤ |
| 002832 | 比音勒芬 | 31.26 | −0.45% | 1.22 | +5.64% | 0.07 | ②③④⑤ |
| 600312 | 平高电气 | 24.74 | −2.10% | 1.17 | +3.51% | 0.30 | ③⑤ |
| 002563 | 森马服饰 | 6.37 | −2.00% | 1.16 | +0.79% | 0.34 | ③⑤ |
| 600060 | 海信视像 | 29.78 | −0.93% | 1.13 | +2.06% | 0.14 | ②③⑤ |
| 601033 | 永兴股份 | 15.79 | −1.31% | 1.05 | +1.54% | 0.33 | ②③⑤ |
| 603195 | 公牛集团 | 43.15 | −1.46% | 1.02 | +0.35% | 0.36 | ②③⑤ |
| 600926 | 杭州银行 | 17.87 | −2.14% | 1.01 | −0.45% | 0.54 | ③⑤ |
| 601886 | 江河集团 | 14.94 | 0.00% | 0.98 | +7.10% | 0.00 | ③④（已新高，②⑤豁免） |
| 601766 | 中国中车 | 6.81 | −2.01% | 0.96 | +0.44% | 0.47 | ③⑤ |
| 601156 | 东航物流 | 20.60 | −1.81% | 0.94 | +2.64% | 0.33 | ②③⑤ |
| 600901 | XD江苏金 | 7.99 | −0.37% | 0.94 | +1.27% | 0.08 | ②③⑤ |
| 002014 | 永新股份 | 12.76 | −0.39% | 0.93 | +5.80% | 0.09 | ②③④⑤ |
| 603338 | 浙江鼎力 | 64.62 | 0.00% | 0.92 | +3.10% | 0.00 | ③（已新高） |
| 002032 | 苏泊尔 | 56.07 | 0.00% | 0.90 | +8.92% | 0.00 | ③④（已新高） |
| 600323 | 瀚蓝环境 | 32.80 | −1.35% | 0.85 | +1.08% | 0.30 | ②③⑤ |
| 002268 | 电科网安 | 24.58 | −0.28% | 0.56 | +54.59% | 0.03 | ②③④⑤ |

唯一「只卡 ③」的 002946 与唯一「只卡 ④⑤」的 603355 是关键对照：前者证明 ③ 单独成立即可拦住，后者证明 ⑤ 必须与 ③ 独立计数（把 ⑤ 并进 ③ 会漏判）。

### 1.5 左长/右交（R8，写明边界不给实现）

- 左长（`leftlong`）**无五关**，其五门另计，本契约不改 `leftlong.py` 一行。
- 右交（`right`）手册 `A股筑底突破颈线选股策略.md` 无「同板块 ≤2」字样，**不加**五关、**不加**同板块。
- 左长同板块 ≤2（左长手册 `左侧交易原则与纪律（重建）.md:136`「同板块合计 ≤2 只」）**本契约不实现**，按裁定 R8 **登记待另立**。

---

## 二、同板块 ≤2（R4 / R5）

### 2.1 口径（写死，不扩大解释）

- 行业口径：**当日份 f10 的 `industry` 原值**（同一字符串视为同板块；不做行业映射/合并/上位归并）。依据：裁定 R4、手册 `:30`「同板块合计 ≤2 只」/`:57`「分散度：同板块 ≤2 只」/`:119`、legacy 样本 `docs/需求/legacy样本/20261211/右侧长期持有_复盘与挂单_20261211.md:137`、左长样本 `左侧长期持有_复盘_20261211.md:12`「行业归属为当日份」。
- 计数式（写死）：

```
占用量(industry) = 该账户「在手持仓」中 industry 相同者只数
                + 本批「已挂出的买入挂单」中 industry 相同者只数
若 占用量(候选.industry) >= RIGHTLONG_SECTOR_MAX_PER_INDUSTRY(=2) → 该候选不挂买单（不是不入选）
```

- 顺序依赖（写死）：按 `candidates` 给定顺序（即 `scan_candidates` 的 `volr` 降序）逐只处理，**先到先得**；只有真正 `orders.append(...)` 之后才把该 industry 计入占用量。
- 不扣当日卖出计划：`build_buy_orders` 不接 `decisions`，「卖出后释放额度」本轮**不做**，计数以 `holdings` 与已挂买单为准（见 §八 Q-5）。
- 范围：**仅 `trader_id == "rightlong"`**；`right` / `leftlong` 走原逻辑（左长同板块另立）。

### 2.2 f10 读取入口（写死，实现方不得另选数据源）

| 项 | 写死内容 |
|---|---|
| 数据源 | `data_hub/基础资料/f10_<YYYYMMDD>.csv`（`as_of` **当日份**），**不读** hub 库 `f10` 表（库只到 2026-12-04，实测 12 个日期），**不读** `f10_latest.csv`（随当日刷新，回放会串日） |
| 列契约 | `F10_COLUMNS = ("code","name","industry","boards","listing_date","province")`（`stockgroup/data/contracts.py:278-285`），只消费 `code` 与 `industry` |
| 读法 | 复用现成机制：`HubDataPort._dated_csv("基础资料", "f10_", as_of_text)`（`port_impl.py:283-306`，只认当日份、**不回退**）+ `_load_indexed("f10", path, F10_COLUMNS)`（`:342-376`，按 `code` 建索引、实例内缓存） |
| 新方法（写死签名） | `DataPort.industry(self, code: str, as_of: str) -> str | None`：返回该日 f10 的 `industry` 原值（去首尾空白后）；**当日份缺失**、**该 code 不在表内**、**industry 为空串**三者一律返回 `None` |
| 实现层 | `stockgroup/traders/ports.py`（协议，作者：后端开发工程师）+ `stockgroup/data/port_impl.py`（`HubDataPort` 实现，作者：开发经理）。实现仿 `moneyflow`（`:605-630`）：`path = self._dated_csv(...)` → `None` 则 `return None` → `index = self._load_indexed("f10", path, F10_COLUMNS)` → `raw = index.get(code)` |
| 常量 | `port_impl.py` 需加 `F10_SUBDIR: str = "基础资料"` 与 `F10_PREFIX: str = "f10_"`（与 `POOL_SUBDIR` 等同级，:106-119 区），并 import `F10_COLUMNS`。**不得**在 `traders/` 里 `import csv`（`tests/unit/test_plugin_boundary.py:165` 明文拦） |

### 2.3 fail-closed（写死，不得默认放行、不得用旧份顶当日）

| 情形 | 行为 |
|---|---|
| 当日 f10 缺份（`industry()` 全返回 `None`） | 右长**本批全部候选不挂买单**（挂单列表为空）；**不抛异常**、不中止流程、不回落 `f10_latest.csv` 或旧日期份 |
| 候选自身无 `industry` | 仅该候选不挂买单，其余继续 |
| 任一**在手持仓**无 `industry` | 该账户右长**本批全部候选不挂买单**（无法判定已占用板块，按「不得默认放行」处理） |
| 列名/列数不符 `F10_COLUMNS` | 由 `csvio.read_csv` 抛 `ContractError`，**不吞**（与其它 CSV 数据集一致） |

### 2.4 12-11 事实基线（用于判据）

- f10 当日份 `f10_20261211.csv` 实测：4,606 行、4,606 个 code、`industry` 空值 0。
- 右长在手持仓 2 只：`600941` **通信服务**、`601398` **银行Ⅱ**（不同板块，占用量各 1、不触顶）。
- 进入名单 30 只的板块分布（与 legacy 样本 `:137` 一致）：医药商业 3（603883/603939/603233）、饮料乳品 2（002946/600887）、小家电 2（603355/002032）、中药Ⅱ 2（600285/000538）、服装家纺 2（002832/002563）、环境治理 2（601033/600323），其余 17 个板块各 1 只；`600926` 杭州银行 = 银行Ⅱ（与持仓 601398 同板块，若它进到挂单阶段会被 2 只上限拦住——12-11 它被五关 ③⑤ 拦住，不触发）。
- 12-11 三账户候选的 `check_ban_period` 命中实测均为空：`rightlong` 30→`[]`、`leftlong` 214→`[]`、`right` 1→`[]`，故禁买期在 12-11 不改变任何数量。

---

## 三、禁买期接入（R6）

### 3.1 口径（照 `trader-contracts.md` §2.4，不重定义）

- 规则：**止损后 5 个交易日内禁买，离场日计第 1 日，第 6 日可买**；只认 `op_type='止损'`，止盈不进禁买期（`base.py:245-282` 已实现，**一行不改**）。
- 交易日历：`bar` 表 `kind='daily'` 的 `DISTINCT trade_date`，**不按 code 过滤**（`base.py:276-280`）。
- 落点（写死）：`build_buy_orders` 内，**逐候选、取参考价之后、`trader.buy(...)` 之前**调用：
  `if trader.check_ban_period(candidate.code, as_of): continue`
- 命中行为：该候选**不挂买单**，且**不占用**同板块额度；不写任何提示字段（R10 不出明细），不影响其它候选。
- 三账户统一：`rightlong` / `leftlong` / `right` **都判**（裁定 R6「范围三账户买单链路统一」）。
- 不捕获 `AttributeError`：`trader.conn` 未挂载时 `check_ban_period` 按契约抛 `AttributeError`（`base.py:260-262`「契约明确要求不许静默返回」），实现方**不得** try/except 吞掉；`build_payload` 已在 `:911` 挂 `trader.conn = conn`。
- 不改 `check_ban_period` 签名（不加 `conn` 形参）、不改其 SQL、不改 `BAN_PERIOD_TRADING_DAYS=5`（`config.py:127`）。

### 3.2 正反例样本（实测，判据见 D-8）

真库 `data/stockgroup.db` 中 `600036` 招商银行 `rightlong` 账户最近一次止损为 `2026-12-07`（甲 3/3 清仓）。实测 `RightLongTrader().check_ban_period("600036", d)`：`2026-12-07` → `True`、`2026-12-11` → `True`；legacy 复盘记「12-07 计第 1 日 … 12-14 起解除」。反例：未止损过的代码 → `False`；`op_type='止盈'` 的离场 → `False`。

---

## 四、卡点明细与报告（R10）

1. **本轮只做过滤，不出卡点明细**：不新增 payload 键、不加 `Candidate` 字段、不改 `trader_view.candidates_payload` 的 5 键、不改 `brief` 的「候选 N 只」文案逻辑（`stockgroup/report/brief.py:220` 读 `account.candidate_count`，五关后自然变 0）。
2. **不改** `BRIEF_SECTION_TITLES`（`stockgroup/report/model.py:43`，十节标题与顺序）与 `stockgroup/report/wechat.py`。
3. **R7 财务造假永久排除登记为缺口**（本契约不实现）：legacy 用人工清单 `FRAUD={'002069': ...}`（`cand_20261211.py:23-27`，用户 2026-11-17 拍板），程序侧**无**处罚/立案数据源。**不得**把单只代码写死进 `stockgroup/` 冒充规则，**不得**在报告里写「造假 0 只」。此事另立单，阻塞项交开发经理。

---

## 五、新增常量与归属（写死，不许把数值散落）

| 常量 | 建议值 | 类型 | 定义处 | 作者 | 语义 |
|---|---|---|---|---|---|
| `RIGHTLONG_SECTOR_MAX_PER_INDUSTRY` | `2` | `int` | `stockgroup/config.py`（`:118` 同区附近） | 开发经理 | 同板块上限 |
| `RIGHTLONG_MIN_VOLUME_RATIO` | `Decimal("1.3")` | `Decimal` | 同上（`:195` 附近） | 开发经理 | ③ 量能下限 |
| `RIGHTLONG_MAX_ABOVE_BREAKOUT` | `Decimal("5.0")` | `Decimal` | 同上 | 开发经理 | ④ 距突破价上限（百分点） |
| `RIGHTLONG_MIN_MEASURE` | `Decimal("1.5")` | `Decimal` | 同上 | 开发经理 | ⑤ 测度比下限 |
| `RIGHTLONG_NEAR_HIGH_PTS` | `Decimal("-2.0")` | `Decimal` | 同上 | 开发经理 | ② 距高上限（百分点，`>` 则剔） |

- `config.py` 作者为**开发经理**（`git log --diff-filter=A stockgroup/config.py` → 开发经理，2026-12-05）；按 C-01 由开发经理本人写，或开发经理在派工时授权后端代写并记明。
- **既有常量一律不动**：`RIGHTLONG_MAX_DIST`（`-0.03`，小数口径，FR-071）、`RIGHTLONG_BREAK_DAYS=3`、`RIGHTLONG_CHASE_ABOVE_MA5=5.0`（MA5 文案用）、`BAN_PERIOD_TRADING_DAYS=5`、`STOP_ATR_MULTIPLE=2`、`MAX_HOLDINGS_PER_ACCOUNT=3`。
- 判据：`grep -rn "1\.3\|1\.5\|-2\.0" stockgroup/traders/rightlong.py stockgroup/cli/buy_orders.py` 在实现后**不得出现裸字面量**（必须引用上述常量）——该 grep 允许命中注释与 docstring，实现方在回执中逐条说明。

---

## 六、D-1~D-14 验收判据（命令 + 期望）

前置：`$PY="D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"`；`PYTHONPATH="vendor;."`；`PYTHONUTF8=1`；只读真库或 `tmp_path` 副本，**不写** `data/outputs/`、`data/collect/`。

| 编号 | 判据 | 命令 / 期望 |
|---|---|---|
| D-1 | 五关落到 `scan_candidates`、且不越权加类成员 | `grep -c "newhigh\|meas\|above5" stockgroup/traders/rightlong.py` → **≥3**（现为 `0`）；`$PY -m pytest tests/unit/test_plugin_boundary.py -q` → 全 pass（插件类自有成员仍只有 2 个） |
| D-2 | 12-11 右长候选 0 / 买入挂单 0 | `$PY -m stockgroup trader rightlong 2026-12-11 --json --db data/stockgroup.db \| $PY -c "import json,sys;d=json.load(sys.stdin);b=[o for o in d['orders'] if o['side']=='买入'];print(d['candidate_count'],len(b),len(d['candidates']))"` → 期望 **`0 0 0`**（现状 `30 29 30`） |
| D-3 | 左长 214 / 右交 1 不变 | 同命令换 `leftlong` → `214 0 214`；换 `right` → `1 1 1`（`candidate_count 买入挂单数 candidates 长度`） |
| D-4 | 五关逐只卡点与 BOT 一致 | `$PY data/tmp/w269/probe_five_gates.py` → 末两行原文 `卡点分布: {'①': 0, '②': 21, '③': 17, '④': 12, '⑤': 27}` 与 `进入 30 → 通过 0 []`；逐只卡点对照 §1.4 表（30/30 一致） |
| D-5 | 量纲②：百分点而非小数 | 逐只断言 `002563` 卡点**恰为 `③⑤`（不含 ②）**、`601766` 为 `③⑤`、`603009` 为 `②③④⑤`；若实现误按小数比 `dist > -2.0`，`002563`（dist=−2.00）与 `601766`（−2.0144）会被判成「−0.02 > −2.0 恒真」→ 30 只全剔、卡点分布变成 `②`=30，D-4 即同时失败 |
| D-6 | 量纲④：`above5` 相对突破价 | 断言 `601886`（已新高、above5=+7.10%）卡点**含 ④**；`603355`（+7.38%）含 ④；`002946`（+4.11%）**不含 ④**。若误用 MA5 口径，`601886`/`603338` 的 ④ 判定会翻面 |
| D-7 | 五关不豁免错位 | 断言 3 只已新高者（`601886` `603338` `002032`）卡点**均不含 ② ⑤**，但**均含 ③**（volr 0.98/0.92/0.90 < 1.3）——证明「②⑤ 豁免、①③④ 不豁免」 |
| D-8 | 禁买期正反例（三账户） | 正例：真库 `600036` 在 `2026-12-07`、`2026-12-11` 由 `check_ban_period` 返回 `True` → 若它出现在右长候选中则**不产生买入挂单**（用 `tmp_path` 副本 + 构造 trade/bar 断言，构造法见 `tests/unit/test_trader_ban_period.py:103-125`）；反例：`op_type='止盈'` 离场 → `False` → 挂单照出。三账户各一条（`rightlong`/`leftlong`/`right`） |
| D-9 | 禁买期在任何挂单前判、且不吞缺连接 | `grep -n "check_ban_period" stockgroup/cli/buy_orders.py` → **≥1**；`grep -c "except AttributeError" stockgroup/cli/buy_orders.py` → **0**；未挂 `conn` 的 trader 直调 `build_buy_orders` → 抛 `AttributeError`（不得静默放行） |
| D-10 | 同板块正例：同板块最多 2 只 | 构造 4 只候选全为「医药商业」且五关全过、持仓 0 → 挂单**恰 2 行**（顺序取 `candidates` 前 2）；把其中一只改成「饮料乳品」→ 挂单 3 行。持仓 1 只同行业 → 该行业只出 1 行 |
| D-11 | 同板块 fail-closed | `industry()` 返回 `None`（当日缺份 / code 缺失 / industry 空串）三种情形各一条：候选侧 → 该候选不挂单、其余照出；持仓侧 → 本批**全部**不挂单；全程 **0 异常抛出** |
| D-12 | f10 只读当日份 | `$PY -c` 调 `HubDataPort.industry("600941","2026-12-11")` → `'通信服务'`；`"2026-12-13"`（无当日份）→ `None`；`"600036"`→`'银行Ⅱ'`。`grep -n "f10_latest" stockgroup/` → **0 命中** |
| D-13 | 顶层键与候选 payload 不变 | `$PY -m stockgroup trader right 2026-12-11 --json --db data/stockgroup.db \| $PY -c "import json,sys;d=json.load(sys.stdin);print(len(d),sorted(d['candidates'][0]) if d['candidates'] else 'NA')"` → **19** 键（改动前后相同），候选 5 键 `['code','name','reason','structure_cents','tier']`；`candidate_count == len(candidates)` 恒成立 |
| D-14 | 全量基线不退化 | `$PY -m pytest tests -q` → **0 failed**，passed 数 **≥ 908**（现基线 908 passed / 301.03s；本轮新增用例应使其增加）。子集基线（改动前实测）：`tests/unit/test_buy_orders.py` + `test_w262_decision_fixes.py` = 47 passed / 7.78s；再加 `test_delist_phase_guard.py` + `test_plugin_boundary.py` + `tests/integration/test_switch_wiring.py` = 99 passed / 12.68s |

**验收顺序建议**：D-1 → D-2/D-3（真实库回放，最快暴露方向错）→ D-4~D-7（量纲与豁免）→ D-8/D-9（禁买期）→ D-10~D-12（同板块）→ D-13 → D-14。

---

## 七、不改清单与作者归属（C-01 三步法已核）

| 文件 | git 首提交作者 | 内容作者（回执/提交信息佐证） | 本契约要求 |
|---|---|---|---|
| `stockgroup/traders/rightlong.py` | 软件开发师（2026-12-06） | 后端开发工程师（现名） | **只改 §一 五关**（含模块 docstring 文案） |
| `stockgroup/traders/ports.py` | 软件开发师 | 后端开发工程师 | **只加 `industry` 协议方法**（§2.2） |
| `stockgroup/traders/base.py` | 软件开发师 | 后端开发工程师 | **一行不改**（`check_ban_period`、`buy` 都不动；`trader-contracts.md:11` 共享基类只有架构层可改，本轮无需改） |
| `stockgroup/cli/buy_orders.py` | 开发经理（2026-12-19） | 开发经理 | 由**开发经理**加 §二、§三 两段（R5/R6 唯一落点） |
| `stockgroup/data/port_impl.py` | 开发经理（W66 代提交，提交信息：软件开发师 交付） | 开发经理（W262 后实际改动方） | 由**开发经理**实现 `industry()` 与两个前缀常量 |
| `stockgroup/config.py` | 开发经理（2026-12-05） | 开发经理 | 由**开发经理**加 §五 五个常量；既有常量不动 |
| `stockgroup/traders/buy.py` | dev-manager（W43 代提交） | 后端开发工程师 | **一行不改**（`plan_buy` 不动，见 §1.3） |
| `stockgroup/cli/trader_run.py` | 开发经理 | 开发经理 | 本契约**无需改**（:964-976 调用签名不变） |
| `stockgroup/cli/trader_view.py` | 开发经理 | 开发经理 | **一行不改**（5 键 payload 不变） |
| `stockgroup/report/brief.py` / `report/wechat.py` / `report/model.py` | 开发经理 | 开发经理 | **一行不改**（R10） |
| `tests/unit/test_w262_decision_fixes.py`（:697 `assert len(right_codes) == 30`、:698 首 5、:699-702 成员） | 开发经理（2026-12-17 代提交，提交信息：后端开发工程师 交付） | 开发经理 | **必红**，由**开发经理**改判（改为「进入名单 30 由探针复算 / 五关通过 0」），不得注释或删断言（E-03） |
| `tests/unit/test_delist_phase_guard.py`（`_rightlong_codes` :303-315；三个 `@parametrize(RightLongTrader…)` 用例 :336/:358/:373） | 开发经理（2026-12-06） | 开发经理 | **必红**：共享样本 130 根每根 `vol=100` → 量比 `1.0000 < 1.3`（实测），五关后右长候选由「保留」变 0。由**开发经理**改样本（把突破首日 `bars[bday]` 的 `vol` 提到 ≥ 140，实测 140 时 volr=1.4000）或改断言；左长分支不受影响 |
| `tests/unit/test_buy_orders.py`（`FakePort` :29、`FakeTrader` :115、`_build` :224-262，8 个用例） | 开发经理（2026-12-19） | 开发经理 | 由**开发经理**补两个假对象能力：`FakePort.industry(code, as_of)` 返回固定行业串、`FakeTrader.check_ban_period(code, as_of)` 返回 `False`（并加一条返回 `True` 的反例用例）；不改既有 8 条断言的期望 |
| `tests/unit/test_add_ratio.py` / `test_w57_verify.py` / `test_add_position.py`（直调 `plan_buy`） | 开发经理 / dev-manager | 后端开发工程师（W54/W57 交付） | **一行不改**——这正是落点不选 `plan_buy` 的实测理由：这些用例用**未挂 `conn`** 的 `RightLongTrader()` / `RightTrader()` 或 `FakeTrader` 直调 `plan_buy`，若把禁买期塞进 `plan_buy` 会因 `AttributeError`/缺 `industry` 全红 |
| `tests/integration/test_switch_wiring.py`（A-14 :658-672；A-16 :713+，:821 `len(rightlong_orders)==2`） | 开发经理（2026-12-16） | 开发经理 | **一行不改**：A-14 用空 sandbox `data_hub` 只断言无 `legacy_artifact`（`build_payload` 不因 f10 缺份抛错，符合 §2.3）；:821 走 **legacy 适配器**，与本契约无关 |
| `tests/integration/test_20261204_seed_replay.py` | 开发经理 | 开发经理 | **一行不改**：只比 golden 的四段标量（`total_asset/cash/market_value/profit_cum/pct`），不比对 `candidates`/`orders` |
| `docs/运维/项目进度_20261216.md` 序 6、`docs/运维/替换顺序表_20261208.md:57` | 开发经理 | 开发经理 | 由**开发经理**在实现完成后补注（裁定 §四.4） |

---

## 八、待确认项（不自行拍板，逐条交开发经理；每条给建议默认）

| 编号 | 问题 | 建议默认 | 影响面 |
|---|---|---|---|
| Q-1 | `DataPort` 加第 9 方法 `industry` 是否需同步改 `trader-contracts.md` §四（现文写「八方法」，:1004-1028） | 需改：§四补第 9 方法并在契约注明「本契约新增」；`tests/unit/test_plugin_boundary.py:186-211` 只判「缺集为空」不判等，加方法不红，但文档会失真 | 契约一致性 |
| Q-2 | 后端能否代写 `config.py` 五个常量（C-01：该文件作者是开发经理） | 由开发经理本人写，或派工单明确授权并记明「代写」 | 实现排期 |
| Q-3 | ④ 阈值语义：现有 `RIGHTLONG_CHASE_ABOVE_MA5`（MA5 口径）与新增 ④（突破价口径）并存，`reason` 文案是否保留「追高警示：高于 5 日均线 x 个百分点」 | **保留 MA5 文案**（不属 R2 范围、不构成剔除），但要求实现方在 docstring 写清「MA5 文案 ≠ ④ 判定」；若开发经理认为会误导，另立单改文案 | 报告可读性 |
| Q-4 | `spec.md:218` FR-081 写「候选过关有两条硬约束：席位 3/3 已满、银行Ⅱ 已持 2 只达板块上限」，与 R4「任意 industry 计数 ≤2」措辞不一致 | 由开发经理决定是否订正 FR-081 措辞（本契约不改 `spec.md`） | 需求文本 |
| Q-5 | 同板块计数是否扣「当日卖出计划」（`decisions` 里当日清仓会释放板块额度） | **本轮不扣**（`build_buy_orders` 不接 `decisions`，改动面会扩到 `trader_run`），按 `holdings` + 已挂买单计；下一轮再评估 | 边界口径 |
| Q-6 | 持仓 `industry` 不可判时的粒度：全部不挂（本契约 §2.3）还是仅该持仓视为 0 占用 | **全部不挂**（fail-closed，符合裁定「不得默认放行」） | 极端数据日 |
| Q-7 | 本轮是否顺带补「卡点明细」进产物（如 `data/outputs/<d>/rightlong_gates_<d>.json`） | **不做**（R10：最小实现只过滤；出明细要另评 legacy 映射与 `candidate_count` 消费方） | 报告与产物 |

---

## 九、验证记录（本次 W269 实际执行过的命令与输出）

| 命令 | 输出要点（原文） |
|---|---|
| `grep -c "newhigh\|meas\|above5" stockgroup/traders/rightlong.py` | `0`（五关字段全无） |
| `grep -rn "industry" stockgroup/ --include=*.py`（剔除 `ingest_hub.py`/`contracts.py`/`check.py`） | `0` 命中（业务侧无 industry 判定） |
| `grep -rn "\.industry(" stockgroup/ --include=*.py` | `0`（无该读取口） |
| `grep -rn "check_ban_period" stockgroup/ --include=*.py \| grep -v "def check_ban_period"` | 3 命中，**全是注释/docstring**（`addposition.py:289`、`gates.py:724`、`trader_run.py:774`），**0 处真实调用** |
| `python -m stockgroup trader rightlong 2026-12-11 --json --db data/stockgroup.db` | `candidate_count=30`、买入挂单 `29`、卖出 `0`、`monitors=2`、持仓 `['600941','601398']` |
| 同上换 `leftlong` / `right` | `214` / 买入 `0`；`1` / 买入 `1`（`600930`，`右交-A`） |
| `python data/tmp/w269/probe_five_gates.py` | `进入 30 → 通过 0 []`；`卡点分布: {'①': 0, '②': 21, '③': 17, '④': 12, '⑤': 27}`；30 只逐只卡点见 §1.4 |
| 未取整边界实测（Decimal 原值） | `603658` dist −1.9512 / meas 0.333333 / above5 0.0996 / volr 2.2241 / stop 3780；`002563` dist −2.0000 / volr 1.1587；`603009` dist −1.9755 / volr 1.2638 / meas 0.173031 / stop 6357；`600312` dist −2.0973；`601766` dist −2.0144；`000538` volr 1.3143；`603889` volr 1.3009；`601225` volr 1.3008；`601886`/`603338`/`002032` newhigh=True、meas 0.0 |
| f10 读取 | `csvio.read_csv("data_hub/基础资料/f10_20261211.csv", F10_COLUMNS)` → 4,606 行、空 industry **0**；`600941` 通信服务、`601398`/`600036`/`600926` 银行Ⅱ、`603883`/`603939` 医药商业；`port._dated_csv("基础资料","f10_","2026-12-11")` 返回该路径，`"2026-12-13"` 返回 `None` |
| 禁买期实测 | `RightLongTrader().check_ban_period("600036", 2026-12-11)` → `True`；12-07 → `True`；12-11 三账户候选命中均为 `[]` |
| 改动前基线 | `pytest tests/unit/test_buy_orders.py tests/unit/test_w262_decision_fixes.py -q` → **47 passed / 7.78s**；再加 `test_delist_phase_guard.py`、`test_plugin_boundary.py`、`tests/integration/test_switch_wiring.py` → **99 passed / 12.68s**；全量（W265 交付后）= **908 passed / 301.03s** |
| 文件规模 | `rightlong.py` 368 行、`ports.py` 174、`base.py` 599、`buy.py` 161、`buy_orders.py` 158、`port_impl.py` 772、`config.py` 467、`trader_run.py` 1016、`contracts.py` 340 |

（**未执行**：五关/同板块/禁买期的实现与 D-2~D-14 的通过结论——属实现派工后；D-4 探针脚本 `data/tmp/w269/probe_five_gates.py` 是开发经理的只读探针，未提交，未改动。）

---

## 十、本契约明确不做的事

1. 不改 `stockgroup/` 任何业务代码、不改 `tests/` 任何文件（本 W269 只写契约与回执）。
2. 不改 `spec.md`（FR-081 措辞订正列 §八 Q-4）。
3. 不改 `trader-contracts.md` / `cli-contracts.md` / `daily-write-gaps-contracts.md`（§八 Q-1 只提需求，改动归开发经理）。
4. 不加子命令（17 章不变）、不加开关、不改 `run` 阶段数。
5. 不改 `BRIEF_SECTION_TITLES` 十节、不改 `wechat.py`、不改 `brief.py` 文案逻辑。
6. 不实现 R7 财务造假排除、不实现左长同板块 ≤2（均登记另立）。
7. 不重跑 12-05~12-11 历史、不重做 W262/W265/W267 已通过的结论。
8. 不碰真库写：全部实测为只读 `data/stockgroup.db` 与只读区 `data_hub`；不写 `data/outputs/`、`data/collect/`、`D:\AI文档\BOT`。
