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
| `估值/pct_watchlist_<d>.csv` | **15** | **35** | `code,name,pe_pct_5y,pb_pct_5y,ps_pct_5y,dv_ratio,as_of,src,window,pe_ttm,pb,ps_ttm,pe_window_days,pb_window_days,ps_window_days` |
| `财务/indicators/indicators_<d>.csv` | **33** | 4,606 | `code,name,report_date,report_name,eps,eps_ly,eps_ttm,eps_kcf,bps,np_ytd,np_ly,np_ttm,np_kcf_ytd,np_kcf_ttm,rev_ytd,rev_ly,rev_ttm,rev_yoy,np_yoy,kcf_yoy,roe_w,roe_kcf,net_margin,gross_margin,debt_ratio,cfps,close,pb,pe_ttm,pe_status,np_total,cf_to_np,cf_to_np_status` |
| `财务/statements/income_<报告期>.csv` | — | — | 利润表，按报告期分文件（`income_2026-09-30.csv`） |
| `财务/derived/working_capital_<期>.csv` | — | — | 派生指标（需求未登记） |
| `财务/derived/derived_<期>.csv` | **16** | 16,756（3 个报告期 × 5,599 只） | `code,name,period,rev_q,cost_q,np_parent_q,deduct_q,kcf_q,gross_margin_q,rev_ytd,np_parent_ytd,deduct_ytd,kcf_ytd,np_qoq,deduct_qoq,rev_qoq` |
| `基础资料/f10_<d>.csv` | **6** | 4,606 | `code,name,industry,boards,listing_date,province` |
| `行情索引/price_index_<d>.csv` | **6** | 4,606 | `code,name,rows,first_day,last_day,last_close` |
| `事件/lhb_<d>.csv` | 可选 | 最新 20261201 | 龙虎榜 |
| `政策/policy_<d>.csv` | 可选 | 最新 20261201 | 政策 |
| `名单请求/pct_watchlist_<d>.txt` | — | **35** 只 | 纯文本，UTF-8-BOM，前 2 行 `#` 注释 |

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

### 3.5 `m1_mode` 三态判定（唯一合法实现）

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

**实测 12-04 池内分布**：`full 4,169 / lite 25 / none 229`（与当日简报 §5.1 一致）。

**⚠️ 极容易算错的一点**：「Wind20 空的只数」**不等于** lite 只数。lite 要求「无 Wind20 **且**有东财 20 日」；无 Wind20 又无东财 20 日的归 **none**。
实例：需求记 12-03 是 `Wind20 空 272 = lite 270 + none 2`；12-04 是 `无 Wind20 254 = lite 25 + none 229`。
**我自己复核时曾按「非停牌即 lite」粗分得 lite=253，与简报 25 不符，这是错的** —— 佐证「口径判定必须由唯一实现产出，不许另写简化版对账」。

**契约**：`m1_mode` 只允许 `full` / `lite` / `none`；`m1_src` 只允许 `wind` / `east_fallback` / `none`。跨段数字**不可拼接比较**。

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
