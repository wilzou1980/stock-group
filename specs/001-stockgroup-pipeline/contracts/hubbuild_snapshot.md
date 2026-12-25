# 契约：派生层快照 `收盘快照/snapshot_<d>.csv` 的取数口径（两级）

> 维护：技术架构师（`specs/` 归架构，其他人不动本文件）
> 实现：`stockgroup/data/hubbuild/sources/snapshot_a.py`（HEAD `f4acff3`，W4-b 落地）
> 建档：2026-12-25 W224。**此前仓库内没有本文件**（`git log --all -- specs/001-stockgroup-pipeline/contracts/hubbuild_snapshot.md` 无记录）；开发经理与 W4 回执引用的「仍写 Wind 首发 + 腾讯回源」的契约文本，实际散在 `cli-contracts.md` 命令 18 与 `csv-contracts.md` §3.2/§3.3。本文件是这两级口径的**唯一落点**，另两处改为指路。

## 1 适用范围

- 命令：`python -m stockgroup build-hub <YYYYMMDD> --only snapshot`（`DATASETS` 十二键之一，`build.py:60-81`）。
- 产物：`<out>/收盘快照/snapshot_<YYYYMMDD>.csv`，**16 列**，列序 = `contracts.SNAPSHOT_COLUMNS`：
  `code,name,last,prev_close,open,high,low,vol,amount,turnover_rate,vol_ratio,amplitude,float_mv,total_mv,pb,is_suspended`。
- meta：同目录 `snapshot_<YYYYMMDD>.meta.json`，根键 `{as_of,rows,source,columns,dataset,note,checks,gaps,generated_at}`（`hubbuild/meta.py:100-109`）。
- 行数 = 当日 `universe` 只数（12-22 实测 **4606**；12-25 实跑 4606）。

## 2 两级取数：一级归档优先 → 二级回源实时

### 2.1 一级：当日归档 `<src>/quotes_latest.csv`

- 表头必须逐字等于 `contracts.QUOTES_LATEST_COLUMNS`（9 列：`code,name,last,prev_close,open,high,low,vol,amplitude`，`contracts.py:116-126`）。
- **表头不符 → 抛 `ContractError`，不许静默跳过**（`csvio.read_csv(path, expected_columns)` 的列校验，`csvio.py:227-257`；调用点 `snapshot_a.py:419`）。理由：口径失真比失败更难查。
- 文件不存在 → 视为「无归档」，整池走二级（`snapshot_a.py:414-417`）。
- **命中**（归档含该 `code` 且 `last` 非空）→ 该只以下**八列**取归档：`name`、`last`、`prev_close`、`open`、`high`、`low`、`vol`、`amplitude`。
  - 数值七列由 `ARCHIVE_FIRST_COLS`（`snapshot_a.py:81-89`，`("last","prev_close","open","high","low","vol","amplitude")`）控制；`name` 单独在 `:490` 取 `archived["name"] or local["name"] or names[code]`。**八列 = 七列常量 + `name`**，引用常量时勿误读成「归档只覆盖七列」。
  - `vol` 单位换算：归档列是「手」，快照契约要「股」，写入时 **×100**（`snapshot_a.py:428-433`），与腾讯解析同口径（腾讯原始手数×100）。
- 归档只供上述八列；其余六列（`amount`/`turnover_rate`/`vol_ratio`/`float_mv`/`total_mv`/`pb`）**恒取腾讯实时原值**，归档里没有也不补。

### 2.2 二级：回源实时（原口径，不变）

无归档文件、或归档缺该 `code`（`last` 为空）→ 该只按 2026-12-04 起的老口径：

1. Wind 白名单五列纯价格首发：`WIND_FIRST_COLS = ("last","prev_close","open","high","low")`（`snapshot_a.py:78`）；
2. Wind 某列空 → **逐列**退腾讯 `qt.gtimg.cn`（整只不整体作废），并记入 `checks.tencent_fallback_detail`；
3. 其余列恒取腾讯；整行除五列价格外同源腾讯；
4. 停牌判定：`last` 空/0 或 `vol` 空/0 → `is_suspended="1"`（`snapshot_a.py:346-365`），不拿 Wind 的 null 当停牌标记。

### 2.3 两级共同不变式

- 输出恒 16 列、列序不变；行按 `code` 升序（与 BOT 同日份同序）。
- 单位：`vol` 股（腾讯手数×100 或归档手数×100）、`amount` 万元、市值亿元。
- 只读 `<src>`；不写 `data/collect`、不写 `D:\AI文档\BOT`（`build-hub` 的 `--out`/`--src` 守卫见 `cli-contracts.md` §18.1）。

## 3 `meta.checks` 三字段与判据

| 字段 | 类型 | 判据（逐条可查） | 实现 |
|---|---|---|---|
| `archive_used` | int | 归档供上 `last` 的只数（`archive_last` 非空即 +1） | `:506-508`，写 `:551` |
| `archive_missing` | int | 归档里没有该代码（`archive_last` 为空）的只数 | `:522-523`，写 `:552` |
| `archive_conflict` | int | 归档 `last` 与实时 `last` 相对差 **> 0.5 百分点** 的只数，**只计不阻断** | `:509-521`，写 `:553` |

- 阈值：`ARCHIVE_CONFLICT_PCT = Decimal("0.5")`（`snapshot_a.py:92`），判式 `|archive_last − live_last| / |live_last| × 100 > 0.5`（`_pct_diff_exceeds`，`:370-396`）；任一侧解析失败或 `live_last=0` 视为不可比、不计冲突。
- 同组附带字段：`archive_file`（命中时 `"quotes_latest.csv"`，否则 `""`）、`archive_rows`、`archive_conflict_detail`（前 100 条 `{code,archive_last,live_last}`）、`archive_conflict_pct`（字符串 `"0.5"`）。
- **不变式**：`archive_used + archive_missing == 当日快照数据行数`（`:506`/`:522` 对同一 `codes` 二选一）。12-25 实跑：`4606 + 0 = 4606 = rows`。
- **`wind_got` 口径随之变化**：归档命中**不计入** `wind_got`——只有「归档未覆盖 + Wind 五列齐 + 无回退」才 +1（`:525-530`）。12-25 实跑 `archive_used=4606 → wind_got=0 / tencent_fallback=0`。因此 `wind_got` 不再是全池「Wind 供价只数」；同名字段在 `cli-contracts.md` D.5.3（命令 12 `collect`）指采集侧的另一件事，引用必须标命令名。

## 4 历史回放约束（本口径的由来）

- BOT 12-22 当日 `snapshot` 与其 `price_index` **同源**（`000001` last=11.92）。历史日回放若取**实时**行情，会与该日 `price_index`/kline 跨日不一致——同日实测程序轮 `mismatch 4374 / fail 1`（开发经理 2026-12-25 记录，W4 回执）。
- 故：回放历史日必须给 `--src` 指向含**当日** `quotes_latest.csv` 的档（如 `data/tmp/w167/collect`）；`--src` 的 `meta.json as_of` 仍需等于目标日（`cli-contracts.md` §18.1，不符退 3）。
- 若该档**没有** `quotes_latest.csv`：本日快照退化为实时行情，**不得与同日 `price_index` 互证**，须在回执写明「本日快照非归档档」。

## 5 实测证据（2026-12-25 W224，本项目解释器）

命令与真实输出（`PY="D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"`）：

```
$ PYTHONPATH="vendor;." $PY -m pytest tests/unit/test_hubbuild_w2_quotes.py -q
4 passed in 0.28s

$ PYTHONPATH="vendor;." $PY -m stockgroup build-hub 20261222 --src data/tmp/w167/collect --out data/_w224 --only snapshot --workers 16
[build-hub] snapshot rows=4606 elapsed=51058ms
[build-hub] SUMMARY datasets=1 rows_total=4606 gaps=0 elapsed=51.11s out=data\_w224
```

meta 实测（`data/_w224/收盘快照/snapshot_20261222.meta.json`）：`archive_file=quotes_latest.csv`、`archive_rows=4606`、`archive_used=4606`、`archive_missing=0`、`archive_conflict=4374`、`wind_got=0`、`tencent_fallback=0`、`rows=4606`、`columns=16`；`archive_used+archive_missing = 4606 = rows`。

与 BOT `data_hub/收盘快照/snapshot_20261222.csv` 逐值比对（同 4606 个 code）：八列 `name/last/prev_close/open/high/low/vol/amplitude` **数值 diff 全 0**；其余六列（`amount`/`turnover_rate`/`vol_ratio`/`float_mv`/`total_mv`/`pb`）取的是实时值，与 12-22 当日档不同属预期。

> **比较口径警告**：BOT 当日份数值写成 `9.0`，本仓写 `9`，`vol` BOT 写 `143612100.0`、本仓写 `143612100`。**逐字节比 CSV 会假报差异，比对必须按数值（`Decimal` 相等）**，否则 4606 行全被误判。

## 6 引用关系

- `cli-contracts.md` 命令 18 §18.6 给出一句口径摘要并指向本文件；命令 18 的 `--src`/`--out`/退出码契约不受本文件影响。
- `csv-contracts.md` §3.2 的 `收盘快照/snapshot_<d>.csv` 行只保留列契约与行数，取数口径指向本文件。
- `spec.md` FR-032/FR-033 讲的是**采集侧**（`data/collect/quotes_latest.csv` 的 Wind 首发合成），与本节无关，不得据本文件改写 FR-032。

## 7 与实现的两处已知不一致（代码归后端，本文件只登记）

1. `snapshot_a.py:5-6` docstring 写「当日归档优先…**九列**（name/last/prev_close/open/high/low/vol/amplitude）」，但括号里是 **8** 个列名，且 `code` 不参与取值。
2. `ARCHIVE_FIRST_COLS`（`:81-89`）只有 **7** 列（不含 `name`），而归档优先实际是 **8** 列——常量名易被读成「归档优先的全部列」，建议改名或补注释（如 `ARCHIVE_FIRST_VALUE_COLS`）。

以上两条不影响行为，仅影响可读性；是否订正由开发经理派后端决定。
