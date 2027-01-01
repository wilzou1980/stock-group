# CSV 数据契约（对外层）

**依据**：需求 §2 + 2026-12-04 磁盘实际表头【实测】。
**原则**：**契约以磁盘真实表头为准**；需求文档与之不符处已在 `plan.md`「与实际数据的偏差」表列出，不静默按需求写。

---

## 一、通用命名与镜像规则

```
<数据集>_<YYYYMMDD>.csv        当日份
<数据集>_latest.csv            最新份，必须与当日份逐字节相同
<数据集>_<YYYYMMDD>.meta.json  当日 meta
<数据集>_latest.meta.json      最新 meta
```

**硬断言 1（镜像）**：`md5(<数据集>_latest.csv) == md5(<数据集>_<当日>.csv)`。

**实测现状**：`checked=16 mismatch=0` —— 16 组 latest 与当日份全部字节一致。

**为什么必须字节相等而不是「内容等价」**：2026-11-17 曾出现「文本重写把 CRLF 折成 LF」，内容一样但 md5 不等，直接毁掉「md5 全等」这条验收口径。所以只认字节。

**硬断言 2（as_of）**：`meta.as_of` 必须等于文件名日期，且等于 CSV 里价格实际所属交易日。

**硬断言 3（generated_at）**：`meta.generated_at` 不得晚于 CSV 的 mtime。

**硬断言 4（列数只增不减）**：当日份列数必须与前一日份完全一致；合理增列属结构变更，**必须人工显式处理**，不静默放过。

> 这条是 2026-12-04 Chief 要求加的（`check_daily.py:246-251` 的 `5.14`）。起因：12-04 `universe` 被误读为「4,606 行、st 数都对」的回归，实为 `build_baseline` 复制的 5 列中间态被 `build_tradable` 补成 6 列前就被读到——「数对但结构错」靠行数与 st 数完全看不出来。

---

## 二、编码与 BOM

**实测：BOM 不统一**。`moneyflow_*.csv` 带 UTF-8 BOM，`snapshot_*.csv` 不带，`price_index_latest.csv` 带。

**后果**：`csv.DictReader` 读带 BOM 的文件，第一列名会变成 `'\ufeffcode'`，按 `row["code"]` 取值直接 `KeyError`。

**契约**：
1. 所有读取**必须**经 `stockgroup/data/csvio.py`，内部固定 `encoding='utf-8-sig'`。
2. **禁止**在业务代码里裸 `open(path, 'r')` 读 CSV。验证：`grep -rn "open(.*\.csv" stockgroup/` 期望只命中 `csvio.py`。
3. 当日份 BOM 风格必须与 `data_hub/bom_manifest.json` 登记一致；不一致即 FAIL（`check_daily.py:204-217` 的 `5.10`）。
4. 历史份不追改：按 as_of 分文件的规矩，过去的不重写。

---

## 三、各数据集契约（真实表头）

### 3.1 `trade_data/`（行情层，数据收集员产出）

| 文件 | 列数 | 行数 | 列名（逐字） |
|---|---:|---:|---|
| `universe.csv` | **5** | 4,606 | `code,name,market,board,st` |
| `quotes_latest.csv` | **9** | 4,606 | `code,name,last,prev_close,open,high,low,vol,amplitude` |
| `meta.json` | — | — | 见 §3.4 |
| `daily/<code>.csv` | — | 4,606 文件 | K 线，单只全量实测 min **32** / median 640 / `<130 根 23 只` |
| `etf/<code>.csv` | — | 5 | ETF K 线 |
| `index/<code>.csv` | — | 6 | 指数 K 线（000001/000300/000852/000905/399001/399006） |

**⚠️ `universe.csv` 只有 5 列，没有 `delist_phase`**。可交易池公式需要 `delist_phase`，它只在 `data_hub/标的池/universe_<d>.csv`（6 列）。**契约必须标明字段归属，否则会读到 5 列中间态。**

**⚠️ 不许用 `universe.csv` 重算 ST**：它是冻结清单，`name` 是旧名，用旧名判 ST 会错剔已摘帽股（如 603595 东尼电子）。`st` 必须按**当日简称**（`snapshot` 的 `name`）判定。

### 3.2 `data_hub/`（派生层，数据整理员产出）

| 路径 | 列数 | 行数(12-04) | 列名 |
|---|---:|---:|---|
| `标的池/universe_<d>.csv` | **6** | 4,606 | `code,name,market,board,st,delist_phase` |
| `标的池/可交易池_<d>.csv` | **7** | **4,423** | `code,name,market,board,st,delist_phase,tradable` |
| `收盘快照/snapshot_<d>.csv` | **16** | 4,606 | `code,name,last,prev_close,open,high,low,vol,amount,turnover_rate,vol_ratio,amplitude,float_mv,total_mv,pb,is_suspended` |
| `资金流/moneyflow_<d>.csv` | **21** | 4,606 | `code,name,flow_last_date,main_net,main_net_status,main_net_5d,main_net_5d_status,main_net_20d,main_net_20d_pct,days_20d,main_net_60d,main_net_60d_pct,days_60d,d1_tx,d5_tx,wind_main_net_20d,wind_main_net_20d_pct,wind_days_20d,wind_main_net_60d,wind_main_net_60d_pct,wind_days_60d` |
| `估值/valuation_<d>.csv` | **11** | 4,606 | `code,name,pe_ttm,pe_pct,pb,pb_pct,ps_ttm,ps_pct,dv_ratio,as_of_date,src` |
| `估值/pct_local_<d>.csv` | **9** | 4,606 | `code,name,pe_ttm,pe_pct_5y,pe_n,pe_reliable,as_of_date,src,note` |
| `估值/pct_watchlist_<d>.csv` | **15** | **35** | `code,name,pe_pct_5y,pb_pct_5y,ps_pct_5y,dv_ratio,as_of,src,window,pe_ttm,pb,ps_ttm,pe_window_days,pb_window_days,ps_window_days`（**2026-12-31 起由 build-hub 生产**，契约 §3.6.1） |
| `事件/audit_<d>.csv` | **5** | 39（12-11） | `code,name,audit_type,audit_firm,report_date`（**2026-12-31 起由 build-hub 生产**，契约 §3.6.2；`report_date` 固定 `2025-12-31`） |
| `财务/indicators/indicators_<d>.csv` | **33** | 4,606 | `code,name,report_date,report_name,eps,eps_ly,eps_ttm,eps_kcf,bps,np_ytd,np_ly,np_ttm,np_kcf_ytd,np_kcf_ttm,rev_ytd,rev_ly,rev_ttm,rev_yoy,np_yoy,kcf_yoy,roe_w,roe_kcf,net_margin,gross_margin,debt_ratio,cfps,close,pb,pe_ttm,pe_status,np_total,cf_to_np,cf_to_np_status` |
| `财务/statements/income_<报告期>.csv` | — | — | 利润表，按报告期分文件（`income_2026-09-30.csv`） |
| `财务/derived/working_capital_<期>.csv` | — | — | 派生指标（需求未登记） |
| `财务/derived/derived_<期>.csv` | **16** | 16,756（3 个报告期 × 5,599 只） | `code,name,period,rev_q,cost_q,np_parent_q,deduct_q,kcf_q,gross_margin_q,rev_ytd,np_parent_ytd,deduct_ytd,kcf_ytd,np_qoq,deduct_qoq,rev_qoq` |
| `基础资料/f10_<d>.csv` | **6** | 4,606 | `code,name,industry,boards,listing_date,province` |
| `行情索引/price_index_<d>.csv` | **6** | 4,606 | `code,name,rows,first_day,last_day,last_close` |
| `事件/lhb_<d>.csv` | 可选 | 最新 20261201 | 龙虎榜 |
| `政策/policy_<d>.csv` | 可选 | 最新 20261201 | 政策 |
| `名单请求/pct_watchlist_<d>.txt` | — | **35** 只（12-04 历史） | 纯文本，UTF-8-BOM，一行一个 6 位代码、无表头无注释、去重、硬上限 40，**只读**（Q-4）；文件缺失 → 0 行落盘 + gaps，不编名单（契约 §3.6.4）。2026-12-31 实测 `data/hub/名单请求/` 目录**尚不存在**（无历史目录），实现方不得假定它已存在 |

**⚠️ `data_hub/财务/` 有三层子目录**（`indicators/ statements/ derived/`），需求 §2.1 只列了一层。契约按真实层级写。

**⚠️ `收盘快照/snapshot_<d>.csv` 的取数口径是两级（2026-12-25 起）**：`build-hub` 自产该表时先取 `--src` 的当日归档 `quotes_latest.csv`（八列：`name`+七列数值），归档缺该代码才回源「Wind 五列首发 + 腾讯兜底」。列契约（16 列）与行数不受影响，取数口径、`vol` 手→股换算、`meta.checks` 的 `archive_used`/`archive_missing`/`archive_conflict` 三字段见 [`hubbuild_snapshot.md`](hubbuild_snapshot.md)。

**⚠️ F2 需要的 `deduct_q` / `deduct_qoq` 不在 `indicators` 里，在 `财务/derived/derived_<期>.csv`**（2026-12-07 W52 实测）：

- 需求文档 `docs/需求/股票投资组程序化_需求文档_v1.md:283` 的 F2 判据是 `deduct_q_Q3 > 0 and deduct_qoq is not None and deduct_qoq > 0`，`spec.md:248`（FR-104）照抄。
- 实测 `财务/indicators/indicators_20261106.csv` 表头**恰好 33 列**（`head -1 | awk -F, '{print NF}'` → `33`），**无 `deduct_q` / `deduct_qoq`**，`grep -c "deduct" stockgroup/data/contracts.py` → **0**。**因此不能把这两列写进 `indicators` 的 33 列契约——那会与磁盘不符。**
- 两列真实存在于 `财务/derived/derived_2026Q3.csv`（16 列、16,756 行 = 2026Q1/2/3 各 5,577~5,594 行、去重 5,599 只）：`deduct_q` 非空 **16,754**、`deduct_qoq` 非空 **11,155**（空 5,601）。
- **契约要求（实现侧尚未做）**：`DataPort.indicators()` 返回的字典**必须能取到这两列**——或由实现层把 `derived` 与 `indicators` 按 `code` 合并后一并返回，或在 `DataPort` 上另开一个 `derived()` 端口。**取哪条路由实现决定，契约只约束「`indicators` 字典里必须能读到 `deduct_q` / `deduct_qoq`」这一行为。**
- **当前实跑后果（如实登记）**：`stockgroup/traders/addposition.py:170-173` 的 F2 在缺这两列时返回「缺 deduct_q / deduct_qoq」，**加仓全部被拒**。这是 fail-closed 而非判据错误，但意味着**左长分批现在实际跑不通**。缺口已在 `addposition.py:147-151` 注释与本条登记。

**⚠️ 事件/政策是可选数据集**：`lhb_latest.csv` 停在 20261201，若断言「当日必有」会天天 FAIL。`check_daily.py:149` 已按可选处理，契约沿用。

### 3.3 三个数据陷阱（必须进断言）

**陷阱 1：`valuation_<d>.csv` 的 `pe_pct` 整列空**
实测 4,606 行里 `pe_pct` **0 个非空**。meta 明写「分位未取，pct_coverage 0，PE/PB/PS 历史分位唯 Wind 可得、单批≤6 只、全池不可行」。
按 `5.12` 规则「整列空必须进 gaps」，这一列**必须登记进 gaps.json**，**严禁 `fillna(0)`**。
真正的分位在 `pct_local_<d>.csv` 的 `pe_pct_5y`：非空 **3,158** 只，`reliable_1 2,214 / reliable_0 2,392 / n_lt_1000 2,161`。

**陷阱 2：资金流两源绝不可拼接**
`main_net*`（东财）与 `wind_main_net*`（Wind）是两套独立数据，实测 12-04：`wind_main_net_20d` 非空 **4,315**、`main_net_20d`（东财）非空仅 **580**。
两者量级差 0.57~5.48 倍、方向可能相反（000001 东财 −36,713.8 万 vs Wind +108,509.88 万；12-03 池内符号相反 2,058 只 / 49.57%）。
**契约**：两套列各自独立，**不许相加、不许互相填充、不许跨列拼一个「综合20日」**。降级三态 `m1_mode` 见 §3.4。

**陷阱 3：采集侧快照是列级混源（`trade_data/`，不是 `data_hub/`）**
`trade_data/meta.json` 原文：`"source": "daily=腾讯前复权(qfq)；snapshot=Wind首发+腾讯兜底"`，`wind_got 4602 / tencent_fallback 4`。
即：**同一行里价格（last/open/high/low/close）来自 Wind，其余列（amount/turnover_rate/vol_ratio/float_mv/total_mv）来自腾讯**。
**契约**：meta 必须记录混源批次与 `wind_got`/`tencent_fallback` 计数；跨批次（如 12-03 全腾讯 vs 12-04 Wind 首发）**不许直接比换手率与量能指标**，只可比价格。
> 本条只约束**采集层** `data/collect/quotes_latest.csv`（及 `trade_data/` 同形文件）。派生层 `data_hub/收盘快照/snapshot_<d>.csv` 自 2026-12-25 起改为「当日归档优先」，其口径见 [`hubbuild_snapshot.md`](hubbuild_snapshot.md)；两者同名不同物，引用须标层。

### 3.4 `meta.json` 必备字段

| 字段 | 断言 | 实测样本（`trade_data/meta.json`） |
|---|---|---|
| `as_of` 或可推导日 | 等于文件名日 | 由 `last_day: "2026-12-04"` 体现 |
| `generated_at` | 不晚于 CSV mtime | `"2026-12-04 18:29:31"` |
| `rows` | 等于 CSV 数据行数 | `stocks: 4606` |
| `source` | 必填 | `"daily=腾讯前复权(qfq)；snapshot=Wind首发+腾讯兜底"` |
| `gaps` | `total_in_file == len(gaps)` | `snapshot.gaps: []` |

**`trade_data/meta.json` 实测全文关键字段**：
```
generated_at: 2026-12-04 18:29:31    elapsed_sec: 514.1
stocks: 4606   etf: 5   index: 6   fail: 0
first_day: 2023-11-28   last_day: 2026-12-04
vol_unit: "手（腾讯原始值；vol 不切 Wind）"
snapshot: { wind_got: 4602, tencent_fallback: 4,
            suspended_codes: ["002717","002731","301139","603213"],
            gaps: [], batch_fail: [], warn: "" }
price_adjust: "前复权 qfq；复权基准为取数当日，除权后须重新生成"
validate: { compared: 4606, compared_same_day: 4602,
            stale_not_compared: 4, mismatch: 0, tol: 0.5 }
```

### 3.5 `m1_mode` 判定（唯一合法实现；2026-12-31 起两支 `full` / `none`）

> **2026-12-31 裁定（`docs/决策/裁定_20261231_分档与监控口径对齐.md` #1；需求 `docs/需求/需求_20261231_Wind缺失期口径对齐.md` §一.1）覆盖下文旧三支口径**：用户 2026-12-24 拍板「20/60 日固定只走 Wind」取代 12-05 Q-05 的东财兜底。派生层**不再**调东财 `fflow` 取 20/60 日，**不再**回放 `moneyflow` 缓存（`_collect_replay()` 路径在缺失期不执行）；`main_net_20d`/`main_net_20d_pct`/`days_20d`/`main_net_60d`/`main_net_60d_pct`/`days_60d` 六列在 Wind 缺失期**整列留空**（不填 0、不用前一日值、不跨源填充）并在根 `gaps_<YYYYMMDD>.json` 登记一条（`field` 逐字列这六列，见 `docs/架构/派生层生产设计_20261223.md` §四.3 与 `cli-contracts.md` §18.8）。
>
> **现行口径（两支，逐字照写）**：

```python
if is_susp or not base_ok:        # base_ok = 有 main_net 且 有 main_net_5d
    mode = 'none';   src = 'none'
elif has(r, 'wind_main_net_20d'):
    mode = 'full';   src = 'wind'
else:                             # Wind 20 日为空（含 Wind 缺失期整列全空）
    mode = 'none';   src = 'none'
```

> - **本段为 Wind 缺失期路径（`wind_` 六列全空）**：`m1_mode` 只允许 `full` / `none`；`m1_src` 只允许 `wind` / `none`。`east_fallback` **在本路径下不产生**；读历史文件时若见 `east_fallback`，按旧口径记录、**不与现行数比较**。**Wind 恢复日之后是否恢复东财兜底与三支口径，由用户在恢复日另行裁定**（需求 `docs/需求/需求_20261231_Wind缺失期口径对齐.md` §四边界末条「本次不预埋开关」），实现**不得自行预埋开关或按 Wind 有值自动切回三支**。
> - **不存在 `lite` 支**：东财 `main_net_20d` 不再是 20 日的任何来源（「Wind 空 → none」，不看东财 20 日有没有值）。
> - **自检式**：`full + none == pool`（旧 `full + lite + none == pool` 作废，见 §4.2）。
> - 12-30 实测（Wind 六列全空）：全池 `none`，`wind_main_net_20d` 非空 0 只。验收 A-01：「`m1_mode` 计数 == {none: 全池}（Wind 空）；Wind 有值日全 full」。
>
> **以下为 2026-12-11 旧三支口径（保留作历史记录，已被本段覆盖，不得再照此实现）**：

源 `tier_20261203.py:44-52`，**必须逐字复刻**：

```python
if is_susp or not base_ok:        # base_ok = 有 main_net 且 有 main_net_5d
    mode = 'none';   src = 'none'
elif has(r, 'wind_main_net_20d'):
    mode = 'full';   src = 'wind'
elif e20 is not None:             # e20 = main_net_20d (东财)
    mode = 'lite';   src = 'east_fallback'
else:
    mode = 'none';   src = 'none'
```

**实测 12-04 池内分布（旧三支，历史记录）**：`full 4,169 / lite 25 / none 229`（与当日简报 §5.1 一致）。

**⚠️ 极容易算错的一点**：「Wind20 空的只数」**不等于** lite 只数。lite 要求「无 Wind20 **且**有东财 20 日」；无 Wind20 又无东财 20 日的归 **none**。
实例：需求记 12-03 是 `Wind20 空 272 = lite 270 + none 2`；12-04 是 `无 Wind20 254 = lite 25 + none 229`。
**我自己复核时曾按「非停牌即 lite」粗分得 lite=253，与简报 25 不符，这是错的** —— 佐证「口径判定必须由唯一实现产出，不许另写简化版对账」。

**契约（2026-12-31 现行）**：`m1_mode` 只允许 `full` / `none`（无 `lite`）；`m1_src` 只允许 `wind` / `none`（无 `east_fallback`）。跨段数字（旧 `lite` 段与现行 `none`/`full`）**不可拼接比较**；现行自检式 `full + none == pool`。

### 3.6 `pct_watchlist` 与 `audit` 生产契约（2026-12-31 W308 新增；需求 `docs/需求/需求_20261231_pct_watchlist与审计意见.md` A-02~A-06）

> 本节把两个「只有历史迁移件、没有生成器」的数据集接进 `build-hub`（键名 `pct_watchlist` / `audit`，`DATASETS` 由 12 键扩到 14 键，见 `cli-contracts.md` §18.9）。**不改 12-31 裁定**：左长①估值门在 Wind 缺失期仍记「不可判」、仍禁用 `pct_watchlist` 旧表兜底（`trader-contracts.md` §3.2 补-3），本节只补「生产」。**不扩 ingest**：`ingest_hub.py:438-445` 的 `pct_watchlist` spec（表 `valuation_watchlist`）与 `:587-599` 的 `audit` spec（表 `event_audit`）既有，入库照旧。

#### 3.6.1 `pct_watchlist`（自选名单估值分位）

| 项 | 契约（逐字） |
|---|---|
| 落盘路径 | `data/hub/估值/pct_watchlist_<YYYYMMDD>.csv` + `pct_watchlist_<YYYYMMDD>.meta.json` + `pct_watchlist_latest.csv` + `pct_watchlist_latest.meta.json`（latest 与当日份 **逐字节相同**，写法照 §四.1 第 5 条：按字节复制，不重新序列化） |
| 列序 | `== stockgroup/data/contracts.py:279` 的 `PCT_WATCHLIST_COLUMNS` 15 列，**不许在生成器里另写一份列名串**：`code,name,pe_pct_5y,pb_pct_5y,ps_pct_5y,dv_ratio,as_of,src,window,pe_ttm,pb,ps_ttm,pe_window_days,pb_window_days,ps_window_days` |
| BOM | **BOM**（`utf-8-sig`）；`bom_manifest.json` 首次出现自动登记为 `"BOM"`（设计 §四.4），之后改动即 FAIL；历史份 `pct_watchlist_20261224.csv` 实测带 BOM |
| 行数 | 每只名单内代码一行，行序 = 名单文件出现顺序（**钉死这一种**，meta `checks.row_order` 写 `"request"`；不得改 code 升序）；**当日名单为空或文件缺失 → 0 行落盘**（只写表头 + 两份 meta + latest），不编名单、不报错 |
| 行内容后续三列 | `pe_window_days/pb_window_days/ps_window_days` 取 Wind 回传的「最大序号」；取不到留空 |
| `as_of` 列 | `YYYY-MM-DD`（带横线），等于目标日（`as_of` 顶层同值） |
| `src` 列 | 固定串：`Wind get_stock_fundamentals（<YYYY-MM-DD> 截面）：PE/PB/PS 近5年序号与最大序号，本地算 (seq-1)/(max-1)*100`（照 12-24 份实测原文） |
| `window` 列 | `近5年` |

**分位算法（唯一合法实现，A-04）**：

```
pct = round((seq - 1) / (max - 1) * 100, 4)     # 四位小数，保留尾零（如 0.0000）
```

- `seq` 为 Wind 回传的近 5 年序号、`max` 为回传最大序号（即 `*_window_days`）；
- **`seq == 1` 且 `max == 1211` → `(1-1)/(1211-1)*100 = 0.0` → 写 `0.0000`**（四位小数统一）**——是有效值，不得当空串**（12-24 meta `count_note` 实测：300014 亿纬锂能三项分位真值 0.0）；
- `max <= 1` 或 `seq` 为空（None / 空串）→ 分位列写 **空串**（不写 0、不写 0.5），该列计入 `per_col_filled` 的未填数并登记 gap；
- `dv_ratio` 是百分数（0~100），Wind 返回 null（不分红）→ 空串 + 记 `dv_blank`，**不是抓取失败**；
- 分位**不用 Wind 自报分位数值**，本地算；`pe_ttm/pb/ps_ttm` 为倍。

**`checks` 必填字段（两份 meta 同形，A-02）**：

| 字段 | 必填 | 语义 / 断言 |
|---|:-:|---|
| `requested` | 是 | 名单请求文件解析后**去重、截断到硬上限 40 后**的只数（= 本份 CSV 应有行数） |
| `filled` | 是 | 分位列（三项分位任一非空）有值的只数；断言 `filled + missing == requested` |
| `missing` | 是 | 分位全空白的只数；断言 `filled + missing == requested` |
| `missing_codes` | 是 | 上项对应的 code 列表（list[str]，按行序） |
| `per_col_filled` | 是 | `{pe_pct_5y,pb_pct_5y,ps_pct_5y,dv_ratio}` 各自非空只数（**None 或空串才算空**，0.0 算有值） |
| `stop_reason` | 是 | `null`（全部取到）/ `"wind_quota_exhausted"`（Wind 额度耗尽，A-05）/ `"wind_unavailable"`（工具不可用、cols=0）/ `"no_request_file"`（名单请求文件缺失，§3.6.4）；**null 之外的值出现时 `filled == 0`**（除已取到部分，若中途耗尽，则 `filled` 为已取到的只数、`missing` 为剩余，禁止补 0/补旧值） |
| `unit_normalized` | 是 | 逐字：`分位由 Wind 回传序号/最大序号本地算 (seq-1)/(max-1)*100，不用回传分位数值` |
| `window` | 是 | `近5年；每只窗口天数见 *_window_days（即 Wind 回传的最大序号），本次共 <k> 种窗口长度：[...]` |
| `unit_note` | 是 | `pe_ttm/pb/ps_ttm 为倍；dv_ratio 为百分数；*_pct_5y 为百分数（0~100）` |
| `cross_day_comparable` | 是 | `false`（Wind 分位逐日随序号与最大序号平移），`cross_day_note` 写明不可跨日、不可与 `pct_local` 混比 |
| `list_request_file` | 是 | 名单请求文件的相对路径（`data/hub/名单请求/pct_watchlist_<YYYYMMDD>.txt`）或 `null`（文件缺失）；**只读语义：build-hub 只读该文件，绝不写、绝不生成它**（Q-4） |

**gaps（根 `gaps_<YYYYMMDD>.json`，与 §18.8 同结构）**：
1. 名单请求文件缺失 → 1 条：`code="ALL(0)"`、`field=REQ_FILE`、`error="无名单请求：data/hub/名单请求/pct_watchlist_<d>.txt 不存在，按空集落盘（Q-4）"`；
2. Wind 额度耗尽 / 工具不可用 → 1 条：`code="ALL(<requested>)"`、`field="pe_pct_5y/pb_pct_5y/ps_pct_5y/dv_ratio"`、`error` 含 `wind_quota_exhausted` 或 `wind_unavailable` 字样；
3. 部分只缺（单只分位全空）→ 逐只 1 条 `code=<6位>`、`field=pe_pct_5y/pb_pct_5y/ps_pct_5y`、`error` 中文原因；
4. 名单被截断（去重后 > 40）→ 1 条 `code="ALL(<raw>)"`、`field=REQUEST_CAP`、`error` 含 `超硬上限 40，按文件序保留前 40`。

**退出码**：名单缺失、Wind 额度耗尽、空名单 → **均退 0 且落盘 0 行或空分位列的份**（「空集落盘」合法，A-05：不改退出码、不 FAIL）；只有取数抛出**非额度类**异常（网络 5xx、解析失败）才退 2（§18.3）。

#### 3.6.2 `audit`（审计意见，年报口径）

| 项 | 契约（逐字） |
|---|---|
| 落盘路径 | `data/hub/事件/audit_<YYYYMMDD>.csv` + `audit_<YYYYMMDD>.meta.json` + `audit_latest.csv` + `audit_latest.meta.json`（latest 逐字节同） |
| 列序（5 列） | `code,name,audit_type,audit_firm,report_date`（== `ingest_hub.py:587-599` `HubDatasetSpec(short="audit")` 的 mapping 5 列，列名逐字） |
| BOM | **BOM**（`utf-8-sig`）；历史 `audit_20261211.csv` 实测带 BOM |
| `report_date` | **年报口径固定 `2025-12-31`**（不是当日），历史份实测 39 行全为该值 |
| 取数顺序 | ① **沿用**：本仓库既有 `data/hub/事件/audit_*.csv` 中已覆盖的 code → 直接用该 code 历史行（**不重取**，A-06）；② **补取**：未覆盖的 code 走 Wind 取；③ **仍缺** → 该行 4 列（`name,audit_type,audit_firm,report_date`）**留空**（只留 `code`）+ gaps 1 条 |
| 名单 | **同一份当日名单** `data/hub/名单请求/pct_watchlist_<YYYYMMDD>.txt`（历史 meta `checks.list_source = "pct_watchlist_20261211.txt"`）；名单文件缺失或为空 → **0 行落盘 + gaps 1 条**（同 §3.6.4） |
| 行序 | 名单文件出现顺序（钉死；meta `checks.row_order` 写 `"request"`；与 pct_watchlist 同序；不得改 code 升序） |

**`checks` 必填字段（A-06）**：`list_rows`（名单只数，= CSV 行数）、`list_source`（名单请求文件名）、`history`（历史沿用只数）、`wind`（Wind 补取只数）、`filled`（5 列全非空只数）、`empty`（留空只数，断言 `filled + empty == list_rows`）、`empty_codes`（list[str]）、`report_date`（逐字 `"2025-12-31（年报口径，非当日数据）"`）、`requested`/`missing`（同 §3.6.1，`requested == list_rows`）、`stop_reason`（同 §3.6.1 取值域）。

**gaps**：名单缺失 → `code="ALL(0)"`、`field=REQ_FILE`；Wind 额度耗尽 → `code="ALL(<list_rows>)"`、`field="audit_type/audit_firm/report_date"`、`error` 含 stop_reason；逐只仍缺 → 逐只 1 条 `code=<6位>`、`field="audit_type/audit_firm"`。

#### 3.6.3 `meta` 必填字段（两份数据集，A-02 / A-05）

除 §3.4 的顶层 `as_of`/`rows`/`source`/`gaps`/`generated_at` 外，两份 meta **必须**有（`checks` 下）：
- `requested` / `filled` / `missing` 三个计数（断言 `filled + missing == requested`，`requested == rows` 对 0 行份）；
- `stop_reason`（取值域见 §3.6.1 表）；
- `list_request_file`（相对路径或 `null`）+ `request_readonly` 必为 `true`（名单请求只读语义，Q-4：本程序不生成名单）；
- `wind_available`（bool；额度耗尽时 `false`）。
- `gaps` 字段合计：`gaps` 写 `{"total_in_file": <n>, "file": "gaps_<YYYYMMDD>.json"}` 或 `int`（§四.3）。

**meta 幂等**：同日连跑两次，CSV 与 latest **逐字节相同**、`stop_reason`/`requested`/`filled`/`missing` 相同；只有 `generated_at`、`elapsed_*`、`md5`（由内容决定，不变）可不同。

#### 3.6.4 名单请求文件契约（`data/hub/名单请求/pct_watchlist_<YYYYMMDD>.txt`）

| 项 | 契约 |
|---|---|
| 只读 | **程序只读不写**（Q-4；需求 §四）；不由 build-hub 生成、不用其他日期名单顶替当日名单（**不跨日回退**） |
| 编码 | UTF-8-BOM（`utf-8-sig`）；无 BOM 的也按 `utf-8-sig` 读（兼容） |
| 行格式 | 一行一个 **6 位数字代码**；**无表头、无注释**；空行忽略；**非法行（非 6 位数字、带 #、带逗号、带空白前缀后非纯数字）一律忽略并计入 meta `checks.invalid_lines`**；历史份 `#` 注释行按此规则被忽略（读旧档不报错） |
| 去重 | 按出现顺序去重，保留首现；`checks.duplicates` 记重复条数 |
| 硬上限 | **40**（Q-08 拍板；`config.PCT_WATCHLIST_CAP = 40` 唯一来源，**不得硬编码 32 或别的数**）；去重保序后 **> 40 → 保留文件序前 40 只**（截断尾部）+ gaps 1 条 `REQUEST_CAP`（§3.6.1 第 4 条）+ `checks.truncated = raw - 40` |
| 文件缺失 | **不报错、不编名单**：0 行落盘（只写表头）+ 两份 meta + latest + gaps 1 条「无名单请求」；`stop_reason = "no_request_file"`；退出码 0 |
| 文件存在但 0 合法行 | 同上「0 行落盘 + gaps」；`checks.requested = 0` |
| 路径 | 固定取 `<build-hub 输出根>/名单请求/pct_watchlist_<YYYYMMDD>.txt`（`--out` 决定根，不恒定 `data/hub`）；**不许从 `--src` 读名单** |

#### 3.6.5 验收（命令 + 判据，可跑）

```bash
PY="D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"
PYTHONPATH="vendor;." "$PY" -m stockgroup build-hub 20261231 --only pct_watchlist,audit; echo $?
```
期望：退 0；stdout 出现两行 `[build-hub] pct_watchlist rows=<n> ...` / `[build-hub] audit rows=<n> ...` 与 SUMMARY（§18.2）；当日名单文件缺失时 `n=0`、gaps 含 `REQ_FILE` 两条。

```bash
PYTHONPATH="vendor;." "$PY" -m pytest -q -k "pct_watchlist or audit"
```
期望：单测覆盖 A-03（名单解析：去重/非法行/截断 40/缺失 0 行+gap）、A-04（分位四位小数、seq=1/max=1211→0.0000、max<=1 或 seq 空→空串）、A-05（Wind 额度耗尽替身：stop_reason、requested/filled/missing、退 0）、A-06（audit 沿用/补取/留空/gap）；passed 全绿，基线失败数照 AGENTS.md E-02 并列。

**不做（边界，需求 §四）**：只做 `pct_watchlist` 与 `audit`；`connect`/`bank`/`statements`/`derived`/`policy` 不动；不改 12-31 裁定与左长①判定逻辑；不新增第三方依赖；不改现有 12 个数据集落盘内容与 md5。

---

## 四、`moneyflow` 状态列取值（全集待定，见 Q-10）

**实测 12-04**：`main_net_status` = `{'real': 4604, 'missing': 2}`，`main_net_5d_status` 同。

但 `check_daily.py:113` 的注释写的是三值：`real / zero_unverified / missing`。

**契约**：以代码注释的三值为全集（`real / zero_unverified / missing`），出现第四值即 FAIL。
**待确认 Q-10**：现磁盘未出现 `zero_unverified`，需确认该值是否仍在使用。

---

## 五、价格对账

**规则**：`snapshot.last` 与 `price_index.last_close` 逐只对账，容差 **0.5%**，**mismatch 必须为 0**。

**实测**：`validate: { compared: 4606, compared_same_day: 4602, stale_not_compared: 4, mismatch: 0, tol: 0.5 }`

**注意 `stale_not_compared: 4`**：4 只停牌（002717/002731/301139/603213）的价格不是当日，**不参与对账**。所以 `compared (4606)` 与 `compared_same_day (4602)` 不等是正常的，不是缺陷。契约必须写清这一点，否则会有人把 4606−4602=4 当 mismatch 报上去。

---

## 六、产出物契约（本程序写出）

| 文件 | 结构契约 |
|---|---|
| `复盘简报_<d>.md` | 十节，标题逐字：`## 一、当日结论` / `## 二、逐人四段` / `## 三、团队合计` / `## 四、次日交易计划汇总` / `## 五、筛选摘要` / `## 六、数据与口径变更` / `## 七、待用户拍板` / `## 八、附件清单` / `## 九、Chief 独立复核记录` / `## 十、收尾记录与跳过标记` |
| `微信待推送_复盘_<d>.txt` | **只含三位交易员每人四项**：资产总额 / 收益情况 / 持仓情况 / 次日交易计划。**禁止**出现：筛选第一层、七条基本面、指数涨跌、A/B/C/D 分档、十判据、资金四象限、数据刷新与口径变更、逐笔成交明细、相对位置类指标 |
| `邮件_<d>.html` | 由简报 md 转换；字节数必须记入 `mail.log`（12-03 曾把 89509 误写成 97730） |
| `全量明细_<d>.csv` | 十判据逐只明细；报告的每个数都必须能由它重算 |

**实测参考**：`复盘简报_最新.md` = **50,844 B / 410 行**（12-04）。十节全部存在，标题与上表一致。

---

## 七、待确认

> 全局总表见 `../README.md` §3（含「卡住哪个模块 / 是否阻塞开工 / 归属谁定」）。本章只保留 Q-11/Q-12/Q-13（Q-18 已同 Q-08 关闭）。

- **Q-11**：`trade_data/universe.csv` 是否扩到 6 列（加 `delist_phase`）？
- **Q-12**：`valuation_*.csv` 的 `pe_pct` 整列空，是永久不取还是后续补？
- **Q-13**：事件/政策数据集最新日停在 20261201，确认属可选、不参与当日完整性门禁？
- ~~**Q-18**：`pct_watchlist` 上限是 40 还是 32？实测 12-04 是 35 只。需求两处不一致。~~ → **已拍板（用户 2026-12-05），结论同 Q-08**：上限 **40** 为硬阈值（断言写「实际只数 ≤ 40」），实际只数从 meta 读取并记录，**不硬编码 32**。依据 `docs/决策/拍板记录_20261205_需求待确认项.md` §一 Q-08。本条与 Q-08 同题，以 Q-08 为准，本号仅留作索引。
