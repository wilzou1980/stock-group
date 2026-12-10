# 快速开始（本地运行）

**形态**：单机、单进程、CLI 驱动。无 Web、无 Docker、无数据库服务、无第三方依赖。
**前提**：本机已实测 —— `python 3.12.14`（DSH 运行时）或任意 `python >= 3.10`，`sqlite3` 模块自带。

---

## 一、环境确认（30 秒）

```bash
python -c "import sys, sqlite3; print(sys.version.split()[0], sqlite3.sqlite_version)"
```

**本机期望输出**（实测于 `D:\deepseek\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe`）：

```
3.12.14 3.53.1
```

**若系统 `python` 是 3.15.2**：也能跑（纯标准库），但 DSH 运行时已验证更充分，建议用后者。

**⚠️ 不要用系统 python 3.15.2 装 pandas**：本项目零第三方依赖，`grep -rl "import pandas\|from pandas" groups/股票投资组 tools/` 实测**输出为空** —— 现有 860 个脚本一个都没用 pandas，新程序也不需要。

---

## 二、初始化（一次性）

```bash
cd D:\AI文档\软件开发
python -m stockgroup init --db data\stockgroup.db
```

**期望输出**：

```
init db=data\stockgroup.db schema_version=6 tables=8
```

建 7 张业务表：`bar` / `account` / `trade` / `ratchet` / `stopcount` / `holding` / `caliber`，另有 `schema_version` 1 张，**合计 8 张用户表**（开发经理 2026-12-05 裁定：`tables` 口径 = 数据库内全部用户表，含 `schema_version`）。

> `tables` 这个数**不许写字面量**，必须由程序从 `sqlite_master` 数出来（`SELECT count(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'`），再打印（§3.6 判据型数字不许写死）。上面 `tables=8` 是 `init` 跑完后的期望输出，不是代码里的常量。

**幂等**：重复执行输出 `init db=... schema_version=6 (existing, verified)`，不丢数据。

**初始化三个账户**（本金各 20 万）：

```bash
python -m stockgroup account init 2026-10-19
```

**期望输出**：

```
account init date=2026-10-19 created=0 (rightlong, leftlong, right) principal=200000
```

> `created=0`：三行账户初值由 002 迁移的 `INSERT OR IGNORE` 打底（`data-model.md:341`），`init` 跑完三行已存在，本命令只做幂等确保；`created` 是本次实际新增行数，不是账户总数。（开发经理 2026-12-05 裁定：契约文本错、代码对）

---

## 三、第一次灌数据（把现有 CSV 收进 DB）

用户 2026-12-05 已拍板**历史数据全量迁移**，所以首次是 `--all` 而不是单日：

```bash
python -m stockgroup ingest --all
```

**期望输出**（2026-12-05 时点实测基准，行数此后每交易日增长）：

```
ingest --all files=4617 rows=2906532 bad=0 elapsed=82.67s db=409.2MB
```

**验收阈值**（2026-12-09 重订，取代「rows 落在 2,906,000~2,907,000」这个会过期的区间）：`bad=0`、`elapsed < 180s`、库大小 < 500 MB，且满足 **K1-1~K1-7**（`docs/运维/替换顺序表_20261208.md` §3.1）——核心是**逐只**与源 CSV 数据行数相等（不一致只数 = 0）、总量差 = 0、重复组 = 0、交易日无缺失、幂等复跑不变、冻结单日锚点 `trade_date='2026-12-04'` = 4,602。**`rows` 不再与任何绝对值比**（12-09 实测已是 2,907,003，超出旧区间）。

> 注：最终版 = 规范 1.6/3.1 合规版（`id INTEGER PRIMARY KEY` + 金额整数分 + `created_at`/`updated_at` + 两个索引）+ `kind` 列。三档代价：草稿版 19.18 s / 193.2 MB → 合规版 64.67 s / 372.2 MB → **加 `kind` 后 82.67 s / 409.2 MB**，用户 2026-12-05 已明确接受。`kind` 不能省——`daily/000001.csv` 是平安银行（8.45）、`index/000001.csv` 是上证指数（3071.38），只按 `(code, trade_date)` 建键会互相覆盖。**查询反而更快**（全池最新日 0.683 s → 0.0244 s）。

**只灌某一天**（回补或重跑）：

```bash
python -m stockgroup ingest 2026-12-04
```

**日常增量**（每天只需 upsert 当日新行）：

```bash
python -m stockgroup ingest 2026-12-05 --incremental
```

**期望输出**：

```
ingest date=20261205 incremental=true rows_added=4602 rows_skipped=0 elapsed=1.2s
```

**再灌 data_hub 的历史层**（与行情分开，见 `contracts/cli-contracts.md` **命令 4 `ingest-hub`**）：

```bash
python -m stockgroup ingest-hub --from 20261106 --to 20261204
```

**期望输出**：

```
[ingest-hub] universe=21 snapshot=21 moneyflow=21 price_index=21 valuation=19 indicators=19 pct_watchlist=18 pct_local=8 f10=12 lhb=18 policy=6
[ingest-hub] days_all_tables=5 days_core_only=21 gaps_written=47
```

> `policy=6`（目录里 8 个日期中 20261108 是周日、20261121 是周六，不在 21 个交易日里）；`pct_watchlist` 实为 **18**（缺 20261106、20261109、20261202）。缺口 47 条 = `pct_local` 13 + `policy` 15 + `f10` 9 + `pct_watchlist` 3 + `lhb` 3 + `valuation` 2 + `indicators` 2，其余 4 类为 0。

---

## 四、一条命令跑完一个交易日（第一版目标）

```bash
python -m stockgroup run 2026-12-04
```

**它会按顺序做**（2026-12-08 W64 重写：7 个具名阶段，与 `contracts/cli-contracts.md` 命令 9 §阶段编排 逐字一致）：

| # | 阶段名 | 动作 | 失败即停 / 退出码 |
|---|---|---|---|
| — | 取锁（不是阶段） | 查 `tmp\skip_daily_20261204.flag`（`--force` 可跳），再取 `data/outputs/20261204/.lock` | 取不到锁 → `2`，且不写进度文件 |
| 1 | **采集行情** | 等价命令 12 `collect`：抓全池日K + 快照 + 落盘 + 直连灌 `bar` | `fail != 0` → `2`；源不可用 → `3` |
| 2 | **数据门禁** | 等价命令 5 `check`（含原 `builder` 的 `FAIL == 0` 断言，FR-127） | `FAIL != 0` 或 `mismatch != 0` → `2`；缺当日份 → `3` |
| 3 | **选股** | 等价命令 7 `screen`：十判据两套口径 | 分档合计 ≠ 可交易池 → `2` |
| 4 | **交易员决策** | 等价命令 6 `trader` ×3（`rightlong`/`leftlong`/`right` 并行） | 四等式不平 → `2` |
| 5 | **全轮校验** | `pipeline/gates.py`：四式、漏斗闭合、止损计数、禁买期、附件指纹 | 任一不过 → `2` |
| 6 | **报告** | 等价命令 8 `report`（不含发信） | `self-check` 不过 → `2` |
| 7 | **邮件** | 命令 8 的 `--send-mail` 段；未给参数记 `SKIP` 不是失败 | 未实发 → `2` |
| — | 写 skip flag（不是阶段） | `tmp/skip_daily_20261204.flag` | 写失败只记 stderr，不改退出码 |

> **`ingest` 阶段已从 `run` 中删除**：`collect` 契约自己写死「直连 SQLite 把刚落的盘灌进 `bar` 表，不需要再跑第二段 `ingest`」，实现同此（`commands.py:466-467` 的 `_source_root(out_dir)` + `store.ingest_since`）。保留就是同一天全池两遍 UPSERT，且两段源根不同（`data/collect/` vs `trade_data/`）会造混合态。`ingest` 命令本身保留作独立运维入口。完整四条理由见 `contracts/cli-contracts.md` 命令 9。

> **派生层不在本按钮范围**：`collect` 落盘到本仓库 `data/collect/`（`config.py:64`），而 `check` 校验外部 `trade_data/` + `data_hub/`（`config.py:54`/`:57`）。故「启动复盘」覆盖行情层采集 + 全部计算与产出，**不含 `data_hub` 构建**（归数据整理员）；派生层未就绪时阶段 2 退 `3`。

**进度文件**（UI 唯一进度来源，UI 不得读 SQLite 判进度）：`data/outputs/20261204/run_progress.json`，每阶段开始与结束各原子替换一次；**第一版必须在「采集行情」开跑之前写**（`collect` 一段实测 514~914.58 s，等它跑完才写会让 UI 空白 8~15 分钟）。字段、状态枚举、UI 读取规则见 `contracts/cli-contracts.md` §9.1。

**期望末尾输出**：

```
[run] 2026-12-04 lock acquired pid=12345
[run] 采集行情     OK  stocks=4606 etf=5 index=6 fail=0
[run] 数据门禁     OK  mismatch=0 FAIL=0
[run] 选股         OK  main A=8 B=39 C=40 D=4336 sum=4423
[run] 交易员决策   OK  rightlong leftlong right
[run] 全轮校验     OK  4 equations balanced, funnel closed
[run] 报告         OK  4 files
[run] 邮件         SKIP（未给 --send-mail）
[run] skip flag written
[run] total elapsed 1032s
out: 复盘简报_20261204.md (50844B)
out: 微信待推送_复盘_20261204.txt
out: 邮件_20261204.html
out: 全量明细_20261204.csv
```

> **原此处最后一行 `skip_flag: NOT WRITTEN (mail pending)` 与契约规则冲突，已删**：契约写「全部完成 **且** 邮件实发（**若** `--send-mail`）才写 flag」，未给 `--send-mail` 时邮件段记 `SKIP`，于是「全部完成」成立、flag 应当写；而原样例既没带 `--send-mail` 又报「flag 未写」，两者不能同时成立。本样例保留 `[run] skip flag written`，**删掉那行矛盾输出**。这条冲突正是本次上报经理的待确认第 ③ 条（按钮触发的 run 无 `--send-mail`，跑完写不写 flag 会影响当天能否再点），**经理裁定前，实现应严格照契约规则写 flag**。

**⚠️ `skip_flag` 只有在邮件实发成功后才写**。这是需求 §5 的红线第 4 条。

---

## 五、只做单步（调试用）

```bash
# 只校验数据层
python -m stockgroup check 2026-12-04
# 期望：SUMMARY as_of=2026-12-04 rows=4606 mismatch=0 gaps=6 FAIL=0
#       （原写 gaps=4，现改为 6，依据：2026-12-06 实跑 check_daily.py 12-04 得 gaps=6、
#        FAIL=0；同日跑 12-03 得 gaps=4 但 FAIL=20，其中 16 条是 latest 已翻到 12-04
#        造成的镜像比对（历史复跑必然）、4 条是真缺档（indicators/f10/valuation/
#        pct_local 的 20261203 不在磁盘）。gaps 取自当天 gaps_<d>.json 的 count，是
#        当日事实不是阈值；判据只有 mismatch=0 与 FAIL=0，gaps 不设上限）

# 只跑某一位交易员
python -m stockgroup trader rightlong 2026-12-04
# 期望：rightlong total_asset=205173.27 cash=9265.27 mv=195908.00 pnl=+5173.27 (+2.5866%)

# 只跑筛选
python -m stockgroup screen 2026-12-04
# 期望：screen date=20261204 pool=4423 A=8 B=39 C=40 D=4336 sum=4423 caliber=wind+east

# 只出报告（不写 skip）
python -m stockgroup report 2026-12-04
```

> **命令形态以 `contracts/cli-contracts.md` 为准：位置参数，不做选项式兼容**（开发经理 2026-12-05 裁定）。日期一律作位置参数传，`--date` / `--name` 两种写法都不存在。

**三位交易员的 12-04 黄金值**（用于回归）：

| trader | total_asset | cash | market_value | 累计盈亏 | 累计收益率 |
|---|---:|---:|---:|---:|---:|
| rightlong | 205,173.27 | 9,265.27 | 195,908.00 | +5,173.27 | +2.5866% |
| leftlong | 179,620.75 | 811.75 | 178,809.00 | −20,379.25 | −10.1896% |
| right | 200,000.00 | 200,000.00 | 0.00 | 0.00 | 0.00% |
| **团队** | **584,794.02** | **210,077.02** | **374,717.00** | **−15,205.98** | **−2.5343%** |

---

## 六、口径对比（跨日必做）

```bash
python -m stockgroup caliber-diff <d1> <d2>
```

**期望输出（两日口径一致，逐项可比）**：

```
caliber <d1> vs <d2>: IDENTICAL
  items_compared: 6
  changed: (none)
comparable: YES
exit=0
```

> 只列 `items_compared` 与 `changed`，**不在脚手架里写死任何只数**——各 `item` 的具体取值一律从当日 meta 读（`Q-08` 拍板「实际只数从 meta 读取并记录，不硬编码」），谁把数字写进契约，谁就在制造下一个 12-03 事故。

**期望输出（口径变了，跨日拒绝比较）**：

```
caliber 20261130 vs 20261201: DIFFERENT
  changed: m1_20d_source  east -> wind_primary_east_fallback
comparable: NO — 拒绝跨日比较，已标 NOT COMPARABLE
exit=2
```

**期望输出（20261203 vs 20261204，本条是 2026-12-05 新增的必测用例）**：

```
caliber 20261203 vs 20261204: DIFFERENT
  changed (effective 2026-12-04): snapshot_price_cols  tencent_all -> wind_first_5cols_tencent_rest
  scope: 快照价格列(last/prev_close/open/high/low) 与 amount/turnover_rate/vol_ratio/float_mv/pb 不同源
  comparable: NO（仅限价格列与量能列）
  tier_summary: 从当日 meta 读（形如 A=<meta 值> B=<meta 值> C=<meta 值> D=<meta 值>；筛选结论仍可比，但简报第六节必须并列标注「快照已换源」）
exit=2
```

> 这条输出是 `spec.md` 冲突-1 的落地形态：**换源确实发生在 2026-12-04**（`snapshot_20261204.meta.json` 记 `wind_got=4602 / tencent_fallback=4`，`checks.wind_first_cols` = 那 5 列；而 `snapshot_20261202.meta.json` / `snapshot_20261203.meta.json` 的 `source` 仍写「腾讯 qt.gtimg.cn（批量 60 只/次）」）。这是**已核对的原文差异**，不是推断。因此 `caliber-diff` 必须**按项判定**，不能整日一刀切：某一项一致 ≠ 全部可比。

**退出码**：口径不同 → 退出码 `2`，**不许只打印警告就当通过**。`m1_mode` 一致但 `snapshot_price_cols` 不同，同样返回 `2`（详见 `data-model.md` §2.7 的三条判定规则）。

---

## 七、跑测试

> **运行前提（必须遵守，否则会误判成自己的代码有问题）**
>
> 本节所有命令里的 `<python>` **必须是 3.12 运行时**：
>
> ```bash
> <python> = D:\deepseek\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe
> ```
>
> **系统 `python` 是 3.15.2，跑不了 `vendor/` 里的工具**——vendor 里的轮子全是 **cp312**。实测（2026-12-05）：
>
> | 用系统 python 3.15.2 跑 | 真实报错 |
> |---|---|
> | `python -m ruff --version` | `No module named ruff` |
> | `PYTHONPATH=./vendor python -m mypy tools` | `ModuleNotFoundError: No module named 'librt.internal'. Although a module with this name was found for a different Python version (internal.cp312-win_amd64.pyd)` |
>
> 改用 3.12 运行时后同样两条命令：`All checks passed!` / `Success: no issues found in 4 source files`。
> **ruff 不经过 python**，直接调可执行文件 `./vendor/bin/ruff.exe`（也可用系统 python 调它，因为是个独立 exe）；**mypy 只能由 3.12 运行时驱动**。pytest 同理必须 3.12。
> 这不是代码问题、不是 vendor 没装全，是 Python 版本不匹配；别去重装 vendor，换 `<python>` 即可。

**第一步：装开发工具到 `vendor/`（只需一次，换机重做）**

规范 v1.1 的 3.2-2 与 3.2-12 要求 pytest 与 ruff/mypy，但本机 `pip install` 不可用（PyPI 证书握手超时，实测），所以走 vendor：

```bash
# 从清华源抓 12 个 wheel 并解压到 vendor/（纯标准库脚本，不装任何东西到系统）
<python> tools/vendor_bootstrap.py
```

**真实输出（2026-12-04 22:0x 实测，清空 `vendor/` 与 `wheels/` 后全量重跑）**：

```
vendor: iniconfig 2.3.1 OK  (7552 bytes)
vendor: packaging 26.4 OK  (140049 bytes)
vendor: pluggy 1.7.0 OK  (27082 bytes)
vendor: pygments 2.21.0 OK  (1250147 bytes)
vendor: pytest 9.2.0 OK  (411776 bytes)
vendor: ruff 0.17.6 OK  (10365847 bytes)
vendor: typing_extensions 4.16.0 OK  (45571 bytes)
vendor: mypy_extensions 1.2.0 OK  (5114 bytes)
vendor: pathspec 1.1.1 OK  (57328 bytes)
vendor: librt 0.17.0 OK  (139474 bytes)
vendor: ast_serialize 0.13.1 OK  (1171153 bytes)
vendor: mypy 2.4.1 OK  (11383067 bytes)
vendor: 可执行文件已集中 ruff.exe
vendor: pytest 版本 pytest 9.2.0
vendor: mypy 版本 mypy 2.4.1 (compiled: yes)
vendor: ruff 版本 ruff 0.17.6
vendor 已解压 12 个包，验证通过 3/3
vendor 就绪；测试需带 PYTHONPATH=./vendor
ruff 可执行文件: D:\AI文档\软件开发\vendor\bin\ruff.exe
```

**12 个包，缺一不可**（pytest 5 个 + ruff 1 个 + mypy 及其 5 个依赖）。若网络不可达，脚本直接返回 1 并打印 `vendor 缺失，测试不可跑`，不静默降级。

**第二步：跑测试**

```bash
PYTHONPATH=./vendor <python> -m pytest tests -q
```

**期望末尾**：

```
87 passed in 12.4s
```

**附：代码质量基线（规范 3.2-2，已在 `tools/` 上实测双绿）**

```bash
./vendor/bin/ruff.exe check stockgroup tools
PYTHONPATH=./vendor <python> -m mypy stockgroup tools
```

真实输出（2026-12-04 22:09，范围 `tools/`）：

```
All checks passed!
ruff_exit=0
Success: no issues found in 4 source files
mypy_exit=0
```

**测试目录**（规范 3.2-12 要求文件名 `test_<模块名>.py`、函数名 `test_<被测行为>`；**目录名以磁盘实建为准**，`stockgroup/` 骨架已按 `plan.md` 源码结构建好）：

| 目录 | 内容 | 目录个数目标 |
|---|---|---:|
| `tests/unit/` | 纯函数（ATR14、涨跌停价格、换手率、分档、四等式、禁买期） | ~55 |
| `tests/golden/` | 用 12-04 真实数据跑出黄金值 | ~10 |
| `tests/integration/` | 邮件 SMTP 桩、collector 录制回放、`run` 全流程（用夹具，不真发邮件） | ~22 |
| `tests/fixtures/` | 2026-12-03/12-04 快照切片（非测试文件） | — |

> 早先文档里写过 `tests/contract/`、`tests/e2e/` 两个目录名，**磁盘上不存在，已改回 `unit / golden / integration / fixtures` 四目录**（与 `plan.md` 源码结构和已建骨架一致）。CSV 契约测试放 `tests/integration/`，`run` 全流程也放那里。

**第三步：跑规范自检（D-07 / D-08 / D-09）**

这三个脚本**已实现并实测**（`tools/check_docstrings.py` 142 行、`tools/check_py_lint.py` 289 行、`tools/check_sql.py` 366 行），只用标准库 `ast` / `pathlib`，**不需要 vendor**，任何环境都能跑：

```bash
# D-07：每个 def 必须有 docstring
<python> tools/check_docstrings.py tools stockgroup

# D-08：英文 docstring / 裸 except / 星号导入
<python> tools/check_py_lint.py tools stockgroup

# D-09：SQL 字段注释 / PRAGMA foreign_keys / WAL 残留
# 只认 --root <路径>，位置参数会 exit=2（2026-12-05 修，原因见下）
<python> tools/check_sql.py
```

**真实输出（2026-12-05 10:15 实测，用 DSH 运行时 python 3.12.14）**：

```
$ python tools/check_docstrings.py tools stockgroup
D-07 共检查 4 个文件
D-07 缺 docstring 的函数数=0
exit=0

$ python tools/check_py_lint.py tools stockgroup
D-08 共检查 4 个文件
D-08 问题数=0
exit=0

$ python tools/check_sql.py
D-09 SQL 注释缺项=0  PRAGMA foreign_keys 命中=0  WAL 残留=0
exit=1
```

**⚠️ 扫描范围必须同时给 `tools` 与 `stockgroup`**：只传 `tools` 时，`stockgroup/` 里新增的实现代码会被漏检，而输出仍是「共检查 4 个文件」，看一眼还以为检全了。实现阶段务必写成 `tools stockgroup`。

**当前 D-09 的 `命中=0` / `exit=1` 是如实的结果，不是失败**：`stockgroup/` 与 `stockgroup/data/migrations/` 目前只有 `.gitkeep`（本阶段只交付方案与契约），仓库里不存在真实执行 `PRAGMA foreign_keys` 的代码。实现阶段 `stockgroup/data/db.py` 落地后该条转绿。**不要为了让这条变绿而往检查器里塞假命中**——检查器已排除自身文件，正是为了防止这种自我复制（详见 `contracts/coding-standard-compliance.md` §四）。

**检查器自身可信度已验证**：用故意违规的样本（`sessions/.../bad_sample.py`、`sessions/.../bad_sql/`）反向跑，D-07 抓出 1 处缺 docstring、D-08 抓出 4 处违规、D-09 精确抓出 3 处缺注释且放过 2 处已注释的——**说明它不是「看起来合规就算过」**。

**⚠️ 位置参数不会被当成目录**：`tools/check_sql.py` 只认 `--root <路径>`。要检查某个样本目录必须 `--root <该目录>`；直接把它当位置参数传会 `exit=2` 并打用法错误。这条是 2026-12-05 修的——原来未知参数被静默忽略，脚本照旧扫当前目录返回 0，看起来像通过，实则样本没被检查。

**⚠️ 无覆盖率工具**：coverage.py 的 vendor wheel 闭包我**没有实测**（R-04 只验证了 pytest 一路），所以方案不承诺覆盖率数字；覆盖判据靠 `tests/golden/` 的关键数逐项相等，见 `plan.md` 复杂度跟踪表第 1 行与 `research.md` R-05。

---

## 八、关键机制（跑之前必须知道）

### 8.1 日期双格式

`20261204` 和 `2026-12-04` **都要能接受**。

原因：现有 `check_daily.py:17` 是 `DAY = sys.argv[1]`，只认紧凑格式；传 `2026-12-03` 会拼出 `2026--1-2-02` 路径，导致假警报 `FAIL=4`。新 CLI 内部统一归一化，但**调外部脚本时必须传紧凑格式**。

```bash
# 对
python -m stockgroup check 2026-12-04     # 内部转成 20261204 再调脚本
# 错（会级联出假 FAIL）
python 数据整理员\data\check_daily.py 2026-12-04
```

### 8.2 单日单写锁

同一日产物**只许一个进程写**。写前取 `.lock`（`O_CREAT|O_EXCL`），写完原子 `rename`。

**并发冲突期望输出**：

```
FAIL: lock held by pid=12345 since 21:03:12 (run 2026-12-04)
```

退出码 `3`。

### 8.3 密码不进文件

`tools\send_daily_mail.py` **第 26 行现在是硬编码口令、第 155 行 `s.login(USER, PASS)`**。新程序必须改为：

```bash
# 环境变量（会话级，不落盘）
set STOCKGROUP_MAIL_PASS=<从密钥卡取>
```

```python
import os
password = os.environ.get("STOCKGROUP_MAIL_PASS")
if not password:
    raise SystemExit("FAIL: STOCKGROUP_MAIL_PASS 未设置")
```

**硬规则**：口令不得写入任何文件、不得进日志、不得进 `mail.log`、不得进简报。

### 8.4 附件自证

每份产出必须自报「字节数 + 行数 + md5」，且与 `_latest` 副本一致。

```bash
python -m stockgroup report 2026-12-04
```

> 自证（`self-check`）**不是开关**，`report` 每次都做：`contracts/cli-contracts.md` **命令 8** 的命令签名只有 `report <YYYY-MM-DD> [--send-mail]`，没有 `--self-check`，且同一命令的默认期望输出里就带 `[report] self-check: team-balance=OK funnel=OK copies-md5=OK`。故此处不再传任何修饰符。

**期望输出**：

```
简报 md : 50844B 410行 md5=a1b2c3...
微信 txt: 1092B  42行 md5=d4e5f6...
邮件 html: 89509B 0行 md5=g7h8i9...
明细 csv : 1876003B 4423行 md5=j0k1l2...
latest 一致: 4/4
```

**12-03 事故对照**：当时 html 实际 89509 B，`mail.log` 写成 97730 —— 所以字节数**必须程序实测后写入，不许手填**。

---

## 九、首次跑通的检查清单

按顺序全绿才算跑通：

- [ ] `powershell -NoProfile -ExecutionPolicy Bypass -File .specify/scripts/powershell/setup-plan.ps1 -Json` 输出 `"BRANCH":"main"`、`"FEATURE_DIR":"...\\specs\\001-stockgroup-pipeline"`、`"GATE":"pass"`、**退出码 0**。若输出 `"GATE":"blocked"` 且退出码 2，说明 `spec.md` 不存在——这是门禁拦人，**不是脚本坏了**；补 `spec.md`，或在明确记录「本次规划基于外部需求文档」的前提下加 `-AllowMissingSpec` 显式放行（放行后 `WARNINGS` 会多一条「门禁已显式放行」，报告须转述）
- [ ] `<python> -c "import sqlite3; print(sqlite3.sqlite_version)"` 输出 `3.53.1`（**必须用 3.12 运行时**；系统 python 3.15.2 会输出 `3.53.4`，不是同一个解释器）
- [ ] `<python> tools/vendor_bootstrap.py` 输出 `vendor 已解压 12 个包，验证通过 3/3` + `vendor: pytest 版本 pytest 9.2.0` + `vendor: ruff 版本 ruff 0.17.6` + `vendor: mypy 版本 mypy 2.4.1 (compiled: yes)`
- [ ] `./vendor/bin/ruff.exe check stockgroup tools` 输出 `All checks passed!`
- [ ] `PYTHONPATH=./vendor <python> -m mypy stockgroup tools` 输出 `Success: no issues found`
- [ ] `init` 输出 `tables=8`（七张业务表 + `schema_version`，数值由 `sqlite_master` 数出，非字面量）且 `PRAGMA foreign_keys` 生效
- [ ] `ingest --all` 输出 `bad=0`、`rows=2906532`、`elapsed<180s`、`db≈409MB`（最终版实测 82.67 s / 409.2 MB）；`WHERE kind='daily'` 计数 = 2,899,492
- [ ] `check 2026-12-04` 输出 `mismatch=0 FAIL=0`
- [ ] `trader rightlong 2026-12-04` 输出 `205173.27`
- [ ] `trader leftlong 2026-12-04` 输出 `179620.75`
- [ ] `trader right 2026-12-04` 输出 `200000.00`
- [ ] `screen 2026-12-04` 输出 `A=8 B=39 C=40 D=4336 sum=4423`
- [ ] `report 2026-12-04` 四份文件齐全且 `latest 一致: 4/4`
- [ ] `caliber-diff 2026-12-03 2026-12-04` 输出 `items_compared=6 changed=1`（`snapshot_price_cols`）与 `NOT COMPARABLE — 仅限价格列与量能列`，**退出码 2**（这两天恰在换源当日，不是 `comparable: YES`；契约见 `contracts/cli-contracts.md` **命令 10 `caliber-diff`** 的必测用例）
- [ ] `caliber-diff 2026-12-04 2026-12-04` 输出 `IDENTICAL` 且 `comparable: YES`、退出码 0（同一天才该是 YES）
- [ ] `PYTHONPATH=./vendor <python> -m pytest tests -q` 输出 `87 passed`
- [ ] `<python> tools/check_docstrings.py tools stockgroup` 输出 `D-07 缺 docstring 的函数数=0`（当前 `stockgroup/` 无 `.py`，实际只检到 4 个文件）
- [ ] `<python> tools/check_py_lint.py tools stockgroup` 输出 `D-08 问题数=0`
- [ ] `<python> tools/check_sql.py` 输出 `PRAGMA foreign_keys 命中>=1`（**实现阶段**才可能成立；当前仓库无 `stockgroup/` 与 `data/migrations/*.sql`，命中=0 且 exit=1 属正常）

---

## 十、常见失败与处置

| 症状 | 原因 | 处置 |
|---|---|---|
| `KeyError: '\ufeffcode'` | 读了带 BOM 的 CSV 且未用 `utf-8-sig` | 走 `csvio.py`，禁裸 `open` |
| `check_daily` 报 `FAIL=4` 但数据看着没问题 | 传了 `2026-12-03` 给只认紧凑格式的脚本 | 传 `20261203`（CLI 内部已归一化，直调脚本时注意） |
| `池内 Wind20 空 254` 但 `lite` 只有 25 | 把「无 Wind20」误当 lite | lite 还需「有东财20」，其余归 none |
| `universe` 行数对但 `delist_phase` 不存在 | 读到 `trade_data/universe.csv`（5 列）而非 `data_hub/标的池/universe_<d>.csv`（6 列） | 按契约取 `data_hub` |
| 换手率与昨日不可比 | 12-04 起快照价格列改 Wind 首发 | 看 meta 的 `source`，跨批次只比价格 |
| `lock held by pid` | 上一轮没退干净 | 确认无进程后删 `.lock`（仅手工确认后） |
| 邮件未发但报告生成 | `STOCKGROUP_MAIL_PASS` 未设 | 设环境变量后重跑 `report` |
| `ModuleNotFoundError: No module named 'pytest'` | 没跑 `tools/vendor_bootstrap.py`，或没设 `PYTHONPATH=./vendor` | 先跑引导脚本；vendor 是目录不是安装，每条命令都要带 `PYTHONPATH` |
| `ModuleNotFoundError: No module named 'pygments'` | vendor 里只解了 pytest 本体，漏了依赖 | 12 个包缺一不可，见 `research.md` R-04 的闭包表 |
| `ModuleNotFoundError: No module named 'librt'` | mypy 2.4.1 的依赖没装 | 同上，mypy 还要 `typing_extensions`/`mypy_extensions`/`pathspec`/`librt`/`ast_serialize` |
| `ModuleNotFoundError: No module named 'librt.internal'. … found for a different Python version (internal.cp312-win_amd64.pyd)` | **用错了 python**：拿系统 3.15.2 驱动 cp312 的轮子 | 换 3.12 运行时 `D:\deepseek\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe`；不是代码问题，别重装 vendor |
| `No module named ruff` | 同上，用 `python -m ruff` 且解释器是 3.15.2 | ruff 是独立 exe，直接 `./vendor/bin/ruff.exe check …` |
| `PermissionError: [WinError 5]`（跑 `python -m venv` 时） | 本机 TEMP 目录权限问题，`ensurepip` 无法清理临时目录 | **不要建 venv**，直接用 DSH 运行时 python 3.12.14 + `PYTHONPATH` |
| `ERROR: Could not find a version that satisfies the requirement X (from versions: none)` | 本机 pip 走不通（PyPI 证书握手超时） | 不要反复试 pip；用 `tools/vendor_bootstrap.py`（urllib 直连清华源） |

---

## 十一、尚未定案（跑之前需用户拍板）

**全局总表见 `README.md` §3**（一张表列「编号 / 一句话 / 卡住哪个模块 / 是否阻塞开工 / 归属谁定」）。仍开放 **16 条**：Q-10 / Q-11 / Q-12 / Q-13 / Q-14 / Q-15 / Q-16 / Q-19 / Q-20 / Q-26 / Q-28 / Q-29 / Q-30 / Q-31 / **Q-32**（W23 新增的策略口径，见 `contracts/trader-contracts.md` §五）/ Q-34。Q-35、Q-38 已于 2026-12-07 由用户拍板关闭（依据 `docs/决策/拍板记录_20261207_Q35.md`、`docs/决策/拍板记录_20261207_Q38.md`）：**Q-35** 首批 = 该标的预算 40%、其后每批 ≤ 前一批实际成交金额 80%、批数无硬上限、条件④「每批 ≤ 预算 1/3」只约束第 2 批及以后、基数由手册的 60,000 换为总资产 1/3、40% 只约束分批建仓（备选路径）；**Q-38** 每交易日扫全持仓、0 确认日、执行价 = 触发当日收盘价（**全手册唯一「当日成交」口径**，三条配套约束见 `contracts/trader-contracts.md` §2.5.0）、逻辑失效本轮不做。**当前无阻塞开工项**——原「Q-38 阻塞清仓功能开工」已随该条拍板作废（Q-27 定记哪个 `op_type`、Q-36 定记哪个 `close_reason`、Q-38 定何时判，三块齐备），但清仓逻辑本身仍未实现（三个插件 `should_exit()` 全 `return None`，`apply_stops()` 无第 0 步分支），需按 §2.5 新写。此前已拍板关闭的还有 Q-27/Q-33（2026-12-07，依据 `docs/决策/拍板记录_20261207_Q27_Q33.md`）、Q-36（`trade` 加 `close_reason` 受约束 5 项枚举列、迁移 `006`）、Q-37（吊灯止盈进禁买期、落库记 `'止损'`）（依据 `docs/决策/拍板记录_20261207_Q36_Q37.md`）。

其中**会直接影响跑通的**一条：

1. **Q-16 左长 ④「当前侧」取法**：月日均 / 近 20 日均 / 当日单日 —— 契约暂按代码现状（近 20 日均）写，**用户未拍板前不算定案**。

### 已拍板后仍需知道的三件事（结论已定，只是容易被误读）

> Q-22 已拍为「工具链不算运行时依赖」，`vendor/` 可用，第 0 步照常执行。

2. **「全量迁移」实际能迁到的范围**（Q-25 已拍：按 A/B/C/C− 四段）：磁盘上的行情是 640 根滚动窗口的**逐股**快照，且窗口以每只股票自己的最后交易日为右端。实测 `MIN(trade_date)` = **2023-11-28**，但那天只有 **1 只**（`002731`，停牌把窗口整体前移）；2024-04-17 之前 92 个交易日**合计只有 4,349 行、单日最多 726 只**，不是全池截面；2024-04-17 起 640 个交易日**单日最少 4,425 只**。另 `pct_local` **只有 8 天**（20261123 起，缺 20261202、20261203），10 表全齐只有 5 天。所以「全量迁」= 迁完磁盘上存在的全部（含 92 天稀疏尾巴），**截面统计强制 `trade_date >= '2024-04-17'`**，不是 2023-11-28。
3. **账本逐笔可复算起点是 2026-11-23**：20261021~20261104 共 11 天只有简报、无对应行情 CSV，只能比总资产不能复算交易；左长与右交没有 `acct_*.py`，逐笔流水需从 `_calc_*`/`_gen_*`/`_agg_*` 重建。一期验收因此拆成「逐笔可复算区间」与「结果可比区间」两条。
4. **`ingest-hub` 是否单独成命令**（Q-26）：现方案 `ingest`（行情）与 `ingest-hub`（data_hub 10 类数据集）分两条，避免重演 12-03 两层混写；但命令数从 8 增至 9（该决策作出时尚未纳入 `init` 与 `account init`，加上 2026-12-06 补入的 `collect` 后当前契约共 **12 条命令**，见 `contracts/cli-contracts.md` 文首命令清单）。

---

## 十二、全量迁移的执行顺序（用户 2026-12-05 拍板后的实际步骤）

```bash
# 0. 一次性的工具链就位（Q-22 已拍板：算工具链不算运行时依赖）
<python> tools/vendor_bootstrap.py

# 1. 建库与迁移脚本
<python> -m stockgroup init

# 2. 行情全量灌库（4,617 文件 2,906,532 行；实测 82.67 s / 409.2 MB）
<python> -m stockgroup ingest --all

# 3. data_hub 历史份入档（20261106 ~ 20261204）
<python> -m stockgroup ingest-hub --from 20261106 --to 20261204

# 4. 验收边界
<python> -m stockgroup bench
```

`bench` 必须打印出的八行（任一不符即为迁移失败，退出码 `2`）：

```
[bench] bar rows=2906532 (daily 2899492 + etf 3200 + index 3840) daily_codes=4606 db=409.2MB
[bench] date range MIN=2023-11-28 MAX=2026-12-04 effective_section_start=2024-04-17 (>=4400 codes/day)
[bench] sparse_tail days=92 rows=4349 max_codes_per_day=726 -> excluded from section stats
[bench] full_section days=640 min_codes_per_day=4425
[bench] same_code_check index/000001=307138 | daily/000001=845
[bench] last_day_close rows=4602
[bench] valuation_percentile distinct_as_of=8 (20261123..20261204)
[bench] gaps pct_local_before_20261123=no_source
```

**已知会「看起来像少了」的七件事，不要当 bug 修**：
- `MIN(trade_date)` 是 2023-11-28 但那只有 1 只股票，**有效截面起点 2024-04-17**（640 根窗口以每只股票自己的末交易日为右端，停牌股前移）；早期 92 天 4,349 行是稀疏尾巴，不是采集失败；
- 分位只有 8 天（Wind 单批 ≤6 只，全池不可行的既定事实），且**缺 20261202、20261203**，A 段那两天要按 B 段口径跑；
- 10 表全齐只有 5 天、去 lhb/policy 后 11 天——**不是每天都该齐全**，`lhb` 18 天、`policy` 6 天、`f10` 12 天、`pct_watchlist` 18 天本来是稀疏数据集；
- 20261021~20261104 无行情 CSV（当时未做数据层）；
- `bar` 总行数比 daily 行数多 7,040（那是 etf 3,200 + index 3,840，不是重复灌）；
- `bar` 里 `000001`/`000852`/`000905` 各有两行不同价（个股与指数，靠 `kind` 区分），不是重复；
- 左长/右交无 `acct_*.py`（账本散在日期脚本里，需重建）。
