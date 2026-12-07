# Phase 0 技术调研（Research）

**日期**：2026-12-04 | **Spec**：需求文档 v1（627 行）
**规则**：每条决策必须给 **Decision / Rationale / Alternatives considered**。凡有实测的写命令与真实输出；无证据的一律标 `NEEDS CLARIFICATION` 并进待确认清单，不填看起来合理的值。

---

## R-01 Python 运行时用哪个

**Decision**：固定 **Python 3.12.14**，路径 `D:\deepseek\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe`，项目内建 `.venv`（`python -m venv .venv`）以锁定解释器，`pyproject.toml` 声明 `requires-python = ">=3.12,<3.13"`。

**Rationale**（实测三个解释器）：

```
$ D:\deepseek\dsh-runtimes\...\python.exe -V
Python 3.12.14
$ D:\deepseek\dsh-runtimes\...\python.exe -m pip --version
pip 26.2.1 from D:\deepseek\dsh-runtimes\...\Lib\site-packages\pip (python 3.12)

$ python -V                     # 系统 PATH
Python 3.15.2
$ C:\Users\...\Python310\python.exe -V
Python 3.10.11
```

三个都可跑现有脚本，但只有 3.12.14 是 DSH 运行时自带、`sqlite3` 模块完整（3.53.1）且带 pip 的。3.15.2 太新，生态与工具链风险高（工作区《技术栈选型建议_20261202》第 58 行已记录「Python 3.15 太新，部分库轮子尚未跟上」）；3.10.11 已 EOL 边缘。**锁 3.12 一条线，不许三台解释器混用**——混用是本项目最容易复现的「我这儿能跑」类事故。

**Alternatives considered**：
- 用系统 `python` 3.15.2（PATH 直接可用）：**否决**，太新且有 pip 但无任何第三方库，一旦补依赖就有轮子风险。
- 用 3.10.11：**否决**，无收益。
- 不锁版本、只要 `>=3.10`：**否决**，`sqlite3` 的 UPSERT 语法与 `datetime` 行为在小版本间有差异，锁死才可复现。

---

## R-02 要不要引 pandas

**Decision**：**不引。全项目零第三方依赖，只用标准库**（`csv/json/sqlite3/decimal/datetime/re/glob/hashlib/argparse/dataclasses/unittest/urllib`）。

**Rationale**：
1. 【实测】现有 449 个不同逻辑的脚本**没有任何一个 import pandas**：
   ```
   $ grep -rl "import pandas\|from pandas" --include=*.py groups/股票投资组 tools/
   （输出为空）
   ```
   现有脚本的 import 统计只有 `csv/os/sys/time/json/hashlib/glob` 等标准库。也就是说**这次重构不需要迁移任何 pandas 代码**——引 pandas 反而是给项目新加一个从未有过的依赖。
2. 【实测】本机没有 pandas：系统 3.15.2 与 3.10.11 都 `MISSING`（工作区《技术栈选型建议_20261202》第 117 行实测记录：`numpy/pandas/flask/fastapi/django/requests/pytest/openpyxl/PIL 全部 MISSING`）。只有 DSH 运行时 3.12 带 pandas 3.0.1——但把项目绑死在 DSH 的运行时上，等于让流水线依赖「DSH 有没有升级」，这不是业务依赖。
3. 数据规模不需要 pandas：全池 4,606 只、单只 640 根、日 K 289.9 万行。SQLite 实测全池查询 0.68 秒；逐只算 ATR/均线用纯 Python 循环完全够（现有脚本就是这么跑的，`build_trade_data.py --refresh` 514 秒主要花在抓数不在计算）。

**Alternatives considered**：
- 引 pandas + numpy：**否决**，为「算得快一点」新增两个依赖、一次联网安装、一层版本漂移，而实测瓶颈根本不在这里。
- 引 numpy 单独：**否决**，纯 Python 的 640 点循环在毫秒级，numpy 无感。
- 用 polars：**否决**，同上且更冷门。

---

## R-03 存储：SQLite 还是纯 CSV

**Decision**：**SQLite 作查询层 + CSV 作交付层，双写**。SQLite 主库 `data/stockgroup.db`，表结构按规范 v1.1 §1.6 定为 `bar(id INTEGER PRIMARY KEY, code, trade_date, open_cents, high_cents, low_cents, close_cents, vol, created_at, updated_at)` + `uk_bar_code_date` + `idx_bar_trade_date`，`journal_mode=WAL`；对外交付仍出 CSV，`.csv` 契约与现有 `load.py` 完全兼容。

**Rationale**（三版实测对照；脚本 `sessions\2026-12-04-2059-股票投资组程序化架构方案\bench_sqlite.py`、`bench_schema2.py`，以及 `sessions\2026-12-05-0828-全量迁移可行性核查\bench_kind.py`）：

草稿版（复合主键、REAL 价格、无三件套字段）：
```
daily files = 4606
INSERT   rows=2899492 bad=0 elapsed=19.18s (151171 rows/s)
DB size  193.2 MB
QUERY 3x250bars elapsed=0.0020s
QUERY 全池最新一日 close = 4602 rows, 0.683s
QUERY GROUP BY code = 4606 codes, 0.354s
```

合规版（无 kind，仅 daily）：
```
VARIANT_B insert=64.67s size=372.2MB
q250_overall=0.0113s  q_all_last_day=0.041s  count query=0.079s
```

**最终采用：合规版 + `kind` 列（daily/etf/index 三个目录同码不同物，必须区分）**：
```
files=4617 rows=2906532 elapsed=82.67s size=409.2MB
Q 3x250bars=0.0004s rows=250
Q latest_day=0.0244s rows=4602
Q group_by_kind_code=0.3630s codes=4617
```

结论五句：
- 最终版灌全量 **82.67 秒**、库 **409.2 MB**（草稿版的 4.3 倍与 2.12 倍），**用户 2026-12-05 已明确接受体积与耗时翻倍**；仍远小于一次抓数的 514 秒。
- **查询反而更快**：全池最新一日 **0.0244 秒**（原 0.683 秒，快 28 倍，`idx_bar_trade_date` 生效），单只 250 根 **0.0004 秒**（被唯一索引前缀直接命中）。
- **`kind` 列不能省**：`daily/000001.csv` 是平安银行（收盘 8.45）、`index/000001.csv` 是上证指数（3071.38），`000852`、`000905` 同样同码不同物。只按 `(code, trade_date)` 建键会让股票和指数互相覆盖，且覆盖结果取决于遍历顺序。
- **唯一索引不要重复建普通索引**：我第一版同时建了 `uk_bar_kind_code_trade_date` 与同列普通索引，库涨到 510.7 MB、灌库 91.24 s；删掉重复索引后回落到 409.2 MB。
- `bad=0` —— 4,617 个 CSV 全部可解析，无需容错特例。
- 价格存整数分无损：全池 11,597,968 个价格单元格第 3、4 位小数**恒为 0**，`dist<-3%` 判定翻转 0/0（脚本 `chk_dp2.py` / `chk_impact.py`）。

**为什么必须双写**：CSV 是对外交付契约，磁盘上 `data_hub/` 已有 717 个文件、`trade_data/daily/` 4,606 个文件，所有历史口径、简报附件、`load.py` 消费方都按 CSV 走；只留 SQLite 会打断全部历史比对。只留 CSV 则每次全池扫描要重读 4,606 个文件（19 秒只是解析时间，不含多次重复读），且无法做截面聚合。

**Alternatives considered**：
- 纯 CSV：**否决**，全池截面查询每次都要重扫 4,606 文件，流水线里每阶段一次会到分钟级。
- DuckDB：**否决**，需联网安装，违反零依赖。
- PostgreSQL：**否决**，需求 §1.6 明确「单机 Python + SQLite」，且本机无 psql（工作区选型文档第 121 行实测 `psql` command not found）。
- 只 SQLite 不出 CSV：**否决**，见上。
- `bar` 表不带 `kind`、只按 `(code, trade_date)` 建键：**否决**，实测 `000001`/`000852`/`000905` 三个代码在 `daily/` 与 `index/` 里是不同标的，合并会互相覆盖。
- `etf`/`index` 单开两张表（`bar_etf`/`bar_index`）：**暂不**，三表结构完全相同、查询逻辑也一样，用 `kind` 一列区分比三套重复代码更省事；若后续 ETF/指数要加专属字段再拆。

---

## R-04 测试框架

**Decision**：用 **pytest 9.2.0**，但**不用 pip 安装**，改为把 wheel 抓到仓库内 `vendor/` 目录解压后加 `PYTHONPATH` 运行。命令固定为：

```bash
PYTHONPATH=./vendor <python> -m pytest tests -q
```

**Rationale**：
1. **规范 v1.1 3.2-12 明文强制 pytest**：「测试用 `pytest`，文件 `tests/test_<模块名>.py`，函数 `test_<被测行为>`，禁 `pytest.skip` 掉失败用例」。旧的 `unittest` 方案直接违规。
2. **pip 在本机整体不可用**【实测，2026-12-04】：
   ```
   $ python -m pip download --no-deps -d ./dl -v iniconfig
   Looking in indexes: https://pypi.tuna.tsinghua.edu.cn/simple
   ERROR: Could not find a version that satisfies the requirement iniconfig (from versions: none)
   ERROR: No matching distribution found for iniconfig
   ```
   换 `https://pypi.org/simple` 与加长超时同样失败（`ssl.c:993: The handshake operation timed out`）。`python -m venv` 也失败：`ensurepip` 报 `PermissionError: [WinError 5] 拒绝访问: 'C:\Users\ADMINI~1\AppData\Local\Temp\dsh-oXxSHk\tmp…'`。
3. **`urllib.request` 直连清华源可用**【实测】：`https://pypi.tuna.tsinghua.edu.cn/simple/pytest/` → HTTP 200。于是用 urllib 解析 simple 索引页 → 取 wheel 链接 → 下载 → `zipfile` 解压，全程标准库。
4. **这条路径已实测跑通（且已扩展到 ruff/mypy）**：`PYTHONPATH=./vendor_probe python -m pytest --version` → **`pytest 9.2.0`**；最终版 `tools/vendor_bootstrap.py` 全量重跑输出 `vendor 已解压 12 个包，验证通过 3/3`，三个工具版本分别为 `pytest 9.2.0` / `ruff 0.17.6` / `mypy 2.4.1 (compiled: yes)`。

**依赖闭包（实测 12 个 wheel，缺一不可）**：

| wheel | 大小 | 为什么必须有 |
|---|---:|---|
| `iniconfig-2.3.1-py3-none-any.whl` | 7,552 B | pytest 读 `pytest.ini`/`pyproject.toml` 的配置解析 |
| `packaging-26.4-py3-none-any.whl` | 140,049 B | pytest 做版本比较 |
| `pluggy-1.7.0-py3-none-any.whl` | 27,082 B | pytest 的插件内核 |
| `pygments-2.21.0-py3-none-any.whl` | 1,250,147 B | **实测踩到**：pytest 9 的 `_pytest/_io/terminalwriter.py:13 import pygments`，缺它报 `ModuleNotFoundError: No module named 'pygments'` |
| `pytest-9.2.0-py3-none-any.whl` | 411,776 B | 测试本体 |
| `ruff-0.17.6-py3-none-win_amd64.whl` | 10,365,847 B | 规范 3.2-2 要求 `ruff check` 0 error；exe 在 `<pkg>.data/scripts/`，须搬到 `vendor/bin/` |
| `mypy-2.4.1-cp312-cp312-win_amd64.whl` | 11,383,067 B | 规范 3.2-2 要求过 mypy 基线 |
| `typing_extensions-4.16.0-py3-none-any.whl` | 45,571 B | mypy 的 `Requires-Dist: typing_extensions>=4.6.0` |
| `mypy_extensions-1.2.0-py3-none-any.whl` | 5,114 B | mypy 的 `Requires-Dist: mypy_extensions>=1.0.0` |
| `pathspec-1.1.1-py3-none-any.whl` | 57,328 B | mypy 的 `Requires-Dist: pathspec>=1.0.0` |
| `librt-0.17.0-py3-none-any.whl` | 139,474 B | **实测踩到**：缺它报 `ModuleNotFoundError: No module named 'librt'` |
| `ast_serialize-0.13.1-py3-none-any.whl` | 1,171,153 B | mypy 的 `Requires-Dist: ast-serialize<1.0.0,>=0.12.1`；**该包 0.0.1 是坏版本**（早期纯 Python，新版才是编译扩展），必须按版本号取 |

**引导脚本**：`tools/vendor_bootstrap.py`（纯标准库，528 行），只在首次或换机时跑一次，产出 `vendor/`。它**不联网做任何业务取数**，只下这 12 个 wheel；网络不可达时直接失败并打印「vendor 缺失，测试不可跑」，不静默降级。

**引导脚本的五个实现坑（都实测踩到，实现阶段不要重犯）**：
1. **按完整 URL 字符串排序会挑错版本** —— simple 页链接含哈希分片目录（`packages/ab/cd/…`），字符串序由哈希决定，会挑到 `iniconfig 2.0.0`。必须只按文件名里的版本号元组排序。
2. **验证只看「有输出」会把异常当版本号** —— 实测曾输出 `vendor: pytest 版本 Traceback (most recent call last):`，还报「验证通过」。必须同时判「退出码 0 + 输出非空 + 不含 `Traceback`」。
3. **`python -m ruff --version` 找不到 exe** —— wheel 把 `ruff.exe` 放在 `ruff-0.17.6.data/scripts/`，`ruff/_find_ruff.py` 只查 `sysconfig` 的 scripts 路径。必须搬进 `vendor/bin/` 再直接跑该 exe。
4. **按 `py3-none-any` 优先过滤会把 `ast-serialize` 挑成 0.0.1** —— 平台偏好只能表「兼容性」（任一子串命中即可），版本一律交给版本号排序。
5. **预发布版会被选中** —— `typing_extensions 4.16.0rc2` 抽数字得 `(4,16,2)` > 稳定版 `(4,16,0)`。必须先 `re.split(r"(rc|a|b|dev)\d*$", …)` 剥掉预发布后缀再取数字。

**Alternatives considered**：
- `unittest`（旧方案）：**否决**，违反规范 3.2-12。
- 直接 `pip install pytest`：**否决**，本机实测不可用，不是配置问题。
- 提交 `vendor/` 进 git：**否决**，26 MB 二进制进版本库会污染提交历史且随版本升级反复变大；改为 `.gitignore` + 引导脚本，换机可重建。
- 用 DSH 运行时的 pandas 环境顺带装包：**否决**，DSH 运行时也是同一个 pip，同样失败。
- 用 `vendor/bin/ruff.exe` 而非 `python -m ruff`：**采用**，前者实测可用、后者找不到 exe。

---

## R-05 覆盖率工具

**Decision**：**不用 coverage.py**，改用「黄金测试 + 四式断言」。这是对覆盖率门禁的**显式降级**，已在 `plan.md` 复杂度跟踪里登记理由。

**Rationale**：
1. 【实测】本机 pip 整体不可用，coverage.py 装不上（与 R-04 同一根因）。
2. 覆盖率对本项目的误导性大于指导性：`report/templates/` 是纯渲染、`contracts.py` 是纯声明，这些行不执行也无害；而真正会出错的是**数值口径**（如 ATR 种子、棘轮不下移、Decimal 涨跌停），一行算错就全错，覆盖率 100% 也发现不了。
3. 替代判据更硬：黄金测试要求「A14/B33/C11/D4,366 逐项相等」，是集合相等而非「跑过」。

**这条降级不是「因为 pytest 能装了所以顺带解决了」**：pytest 可 vendor、coverage 同样可 vendor，但**我没有实测 coverage 的 vendor 闭包**，不敢写「已跑通」。所以结论仍是「不用覆盖率工具」，理由从「装不上」变成「未验证 + 判据不适用」。若要上，须先像 R-04 那样把 wheel 闭包实测出来。

**Alternatives considered**：
- 装 coverage.py 并设 90% 门禁：**暂缓**，需先验证 vendor 闭包（`coverage` 的 C 扩展 wheel 在 win_amd64 + cp312 是否可用未测）；且 `coverage` 的 `branch` 模式对 `if mode == 'lite'` 这类口径分支只会报「都覆盖了」，不会报「口径选错」。
- 手工统计「函数有注释率」代替：**否决**，那是注释规范（D-07/D-02）的事，不是逻辑覆盖。

---

## R-06 账户层数据结构

**Decision**：四张表，字段与需求 §4.1 逐字对齐：
- `account(id, trader, principal, cash, created_at)`
- `trade(id, account_id, code, name, side, qty, price_raw, cost_total, net_proceeds, fee, tax, trade_date, op_type, reason)`
- `ratchet(code, account_id, peak_close, peak_date, chandelier, updated_at)`
- `stopcount(code, account_id, line_type, below_days, last_date)`

`op_type` 取值**只允许** `买入/止盈/止损`（需求 §4.1 原文）。

**Rationale**：现状是 `acct_<日期>.py` 里写死元组 `(code,name,qty,cost_tot,cost_px,stop,prev_chandelier,buyday)` + `CASH` + `ASSET_PREVDAY`，每天人工复制一份。这带来三个必然缺陷，需求 §1.2 都记录成真实事故：①账本写进源码 → 改一次要改代码；②`prev_chandelier` 靠人手抄 → 12-03 实测裸算 101.9755/41.6386/8.7202 全部低于棘轮值 102.2054/41.5987/8.7660，说明手抄会退；③无历史表 → 无法重放、无法追「这笔为什么卖」。

**为什么 op_type 只有三个值**：需求原文限定。但注意「买入」与「止盈/止损」不对称——买入没有细分，而卖出必须区分，因为**丙·禁买期只对「止损类离场」生效**（需求 §4.3），靠 `op_type` 判定，止盈不进禁买期。这条不对称是故意的，不是设计缺陷。

**Alternatives considered**：
- 继续用 Python 源文件当账本：**否决**，需求 §9.2「明确不继承」的第一条就是「每天复制脚本副本、账本写源码」。
- 用 JSON 文件存账本：**否决**，无事务、无索引、并发写会互相覆盖（12-03 报告被两路脚本同写成 445 行旧 + 446~720 行新的拼接，就是无锁写同一文件的后果）。
- 用 Excel/CSV 存账：**否决**，同上且更难做四等式断言。

---

## R-07 棘轮（吊灯线）必须持久化

**Decision**：`ratchet` 表存 `peak_close / peak_date / chandelier`，更新规则**只在创新高当日更新，未创新高绝不下移**，用一条 SQL 保证：

```sql
UPDATE ratchet SET peak_close=?, chandelier=?, peak_date=?, updated_at=?
WHERE code=? AND account_id=? AND peak_close < ?   -- 只有更高峰才写
```

**Rationale**：【实测】可复用的现成实现是 `右侧长期持有交易员\data\acct_20261204.py`，核心四行：
```python
peak = max(close for date >= buyday)
raw_ch = peak - 3*at                                  # 裸算吊灯
new_high = peak > peak_prev + 1e-9                     # 是否创新高
ch = raw_ch if new_high else prev_ch                   # 未创新高沿用旧值，绝不下移
live = ch > cost_px                                    # 吊灯线只在高于含费成本时才算「有效防线」
eff  = max(stop, ma60, ch if live else -1)
```
`1e-9` 是浮点容差，不能省——`peak` 与 `peak_prev` 都是 float，直接 `>` 在「同价」时会因累加误差判成创新高，导致吊灯线反而上移。这个坑当前脚本已经踩过并修好，新方案必须原样保留。

**为什么必须持久化**：吊灯线是**路径依赖**的（今天的值依赖历史上每一个峰的旧值）。不持久化就只能从买入日重算，而重算要用「当时的」ATR14，ATR 本身又依赖复权基准——一旦除权重新生成日 K（`trade_data/meta.json` 明写「复权基准为取数当日，除权后须重新生成」），重算结果就会漂。持久化后，历史值封存，只在创新高时更新，复权变化不会倒改已发生的棘轮。

**Alternatives considered**：
- 每次从买入日重算（无表）：**否决**，见上，复权变化会倒改历史。
- 存成 `acct_*.py` 的 `prev_chandelier` 字段：**否决**，就是现状，人手抄会退（12-03 已实证）。
- 用「历史最高收盘」单一列代替 peak_date：**否决**，`peak_date` 要用来答「这个峰是哪天的」，简报 §2.4 要引用。

---

## R-08 三位交易员共享基类 + 插件

**Decision**：`traders/base.py` 实现 `TraderBase`，三个插件只实现**选股**与**卖出触发判断**两个方法；止损（甲/乙/丙）、费用、T+1、仓位、报账、四等式**全部只在基类实现一次**。

基类接口（详见 `contracts/trader-contracts.md`）：

```python
class TraderBase(ABC):
    trader_id: str            # 账户标识，如 'rightlong'
    def scan_candidates(self, as_of) -> list[Candidate]      # 插件实现
    def should_exit(self, holding, as_of) -> ExitDecision|None  # 插件可覆盖，默认走基类甲乙丙
    # 以下基类实现，插件不许覆盖（覆盖即架构破坏，用测试拦）
    def apply_stops(self, as_of) -> list[Trade]
    def calc_position_size(self, total_asset) -> Decimal
    def buy(self, code, as_of, reason) -> Trade
    def sell(self, code, as_of, op_type, reason) -> Trade
    def report(self, as_of) -> TraderReport
```

**Rationale**：需求 §1.1 硬要求原文「三位交易员共享一套止损/报账/仓位逻辑，必须是一个共享基类 + 三个策略插件，不能各写一遍」。现状是反例：`右侧长期持有交易员/data/acct_20261204.py` 有完整核算，而【实测】`左侧长期持有交易员/data/`、`右侧交易员/data/` 里**没有 `acct_*.py`**，账本逻辑散在各自的 `_calc_*`/`_gen_*`/`_agg_*` 日期脚本里。这就是同一套止损规则被实现三遍、然后三处各自漂移的成因。

**怎么防止插件偷偷重写基类逻辑**：测试 `tests/unit/test_trader_base.py` 用 `assertNotIn('apply_stops', cls.__dict__)` 遍历三个插件类，只允许 `scan_candidates`/`should_exit` 出现在插件自己的 `__dict__` 里。这比人工 code review 可靠。

**Alternatives considered**：
- 三个独立类、复制粘贴共享逻辑：**否决**，就是现状，已证明会漂移。
- 用 mixin 组合：**否决**，mixin 能绕开「基类唯一实现」这条约束（可以只 mixin 一部分），而需求要的是**强制的**共享。
- 用策略参数化（一个类 + 配置）：**否决**，三个策略的**数据结构**都不同（右长要 dist/brk/ATR，左长要 pct_low/drop/days/shrink，右交要 pivot/neckline），塞进一个类会变成三个 `if` 分支。

---

## R-09 报告：中间结构 + 模板

**Decision**：`report/model.py` 先把所有要出场的数算进 dataclass，`report/templates/` 只做字符串渲染，**模板里不许出现算式与常量**。

**Rationale**：需求 §8 明确「报告生成器先把数算进中间结构，模板只渲染，不许在模板里写算式或常量」。这条是事故换来的：
- `build_report3` 硬编码了 12-02 的标的，12-03 因此推倒重写两遍。
- `build_report_20261203.py:206-210` 把「池内四条全过」当 A 档，半导体报 15 实为 3。
- 报告的 `f_pass/m_pass/p_pass` 曾写成「恰好通过 1 条」719/2,214/1,640，正确的「全过」是 300/373/2,461——同一个数两种含义，模板里现算就会算错。

**验证方法**：`grep -nE "[0-9]{2,}" stockgroup/report/templates/*` 期望只命中纯格式串（如日期格式），不许命中业务数字；另有一条测试断言模板渲染同样 model 两次结果逐字节相同。

**Alternatives considered**：
- 模板里直接查库算数：**否决**，就是 `build_report3` 的路，无法单测也无法重算。
- 用 Jinja2：**否决**，第三方依赖；标准库 `str.format` / `string.Template` 够用，且模板越简单越难藏算式。

---

## R-10 门禁与失败语义

**Decision**：所有校验内建成**异常即停**。定义 `GateFailure(stage, code, detail)`，任一失败 → 该阶段不产出、下游不启动、进程退出码 `2`，并写 `data/outputs/<d>/FAILED.json` 记录阶段与原因。**绝不降级为警告**。

**Rationale**：需求 §5.3 红线 5 条（任一级未交付停、as_of 落后停、mismatch/FAIL≠0 停、邮件实发前不写 flag、一封定稿）。现有事故都是「降级成警告」造成的：12-03 数据收集员报 `986 bytes / mtime 18:29:47` 而磁盘 `meta.json` 实为 743 B —— 这是**声称成功**而不是校验失败，比报错更危险。因此门禁必须**阻断**且**留证**。

**退出码约定**（详见 `contracts/cli-contracts.md`）：`0` 成功 / `1` 用法错误 / `2` 门禁失败 / `3` 数据缺失。

**Alternatives considered**：
- 校验只打日志不阻断：**否决**，见上，等于允许「看起来正常」的报告流出去。
- 用 `assert` 语句：**否决**，`python -O` 会把 assert 全去掉，正好给「为跑通删断言」留后门；用显式 `raise GateFailure`。

---

## R-11 口径版本管理与跨日可比性

**Decision**：`config.py` 里维护口径版本表（按日期记录「改了哪条判据 / 为什么 / 影响只数」），每条判据结果带 `source` 标记（`wind`/`east`/`east_fallback`/`none`）。提供 `caliber-diff <d1> <d2>`：先比两条日期的口径版本，**不一致就直接标「不可比」并拒绝输出对比表**。

**Rationale**：【需求 §7】真实漂移表——11-30 东财完整 A27 → 12-01 东财 20 日 A18 → 12-02 东财 A16 → 12-03 Wind 主+东财兜底 A14，**四天没有一天可与另一天直接比**；12-03 是口径换血（12-02 的 16 只仅 2 只留存、新进 12 只）。

【实测】12-04 当天又换了一次源：`moneyflow` 的 `main_net_status` 取值分布 `{'real': 4604, 'missing': 2}`，`wind_main_net_20d` 非空 **4,315** 只，而 `main_net_20d`（东财）非空仅 **580** 只。按 `tier_20261203.py:44-52` 的判定，12-04 池内 `m1_mode` = **full 4,169 / lite 25 / none 229**（与当日简报 §5.1 的 `full 4,169 / lite 25 / none 229` 一致）。而需求文档记录 12-03 是 `full 4,152 / lite 270 / none 2`——**lite 从 270 掉到 25，跨日完全不可比**。这正是必须有口径版本表的原因。

> 复核说明：我最初按「非停牌即 lite」粗分得 `lite=253`，与简报的 25 不符；核对 `tier_20261203.py:49-52` 后确认代码是「无 Wind20 **且**有东财 20 日才算 lite，否则 none」，228 只应归 none。**以代码与简报为准：full 4,169 / lite 25 / none 229。** 这条复核本身也说明：口径判定必须由唯一实现产出，不许另写一份简化版对账。

**Alternatives considered**：
- 只写文档不写代码门禁：**否决**，需求 §7 已因「文档写了但没人执行」漂了四天。
- 自动选最优源、不让用户看见：**否决**，需求 §9.3 第 2 条「Wind 是否作主源」是待用户拍板的，程序不许替用户决定。
- 只打警告继续出对比表：**否决**，会产出「A 从 16 掉到 8」这种假结论。

---

## R-12 幂等与并发写

**Decision**：同一日产物只许一个进程写。写前取 `data/outputs/<d>/.lock`（`O_CREAT|O_EXCL`），写完先写 `.tmp` 再 `os.replace()` 原子改名；产物自证（字节数 + 行数 + md5），且必须与 `_latest` 一致。

**Rationale**：12-03 真实事故——两路脚本同时写 `筛选报告_20261203.md`，结果 445 行旧内容 + 446~720 行新内容拼在一起（`筛选报告_20261203.md.polluted.bak` 102,989 B）。12-04 简报 §10.2 又记了同类事故：「两个 Chief 会话并发跑同一轮，今天实际发出两封邮件」。这类问题的根因是「没有独占 + 不是原子写」，不是「人手不小心」。

**Alternatives considered**：
- 靠约定「同一时间只跑一个」：**否决**，12-04 已证明约定失效。
- 用 `fcntl`/`msvcrt` 文件锁：**否决**，Windows 下行为不一致；`O_CREAT|O_EXCL` 创建锁文件跨平台够用，且能记录持锁 PID 与时间便于人工清锁。
- 用数据库行锁：**否决**，产物是文件不是表，锁不到文件系统。

---

## R-13 邮件发信与日志

**Decision**：`report/mail.py` 用标准库 `smtplib.SMTP_SSL('smtp.139.com', 465)`，凭据从**环境变量 / 密钥卡**读取，**绝不出现在源码与任何产物文件**；每次发信写 `data/outputs/<d>/mail.log`（时间、简报版本 md5、html 字节数、退出状态）。

**Rationale**：【实测】现脚本 `D:\AI文档\BOT\tools\send_daily_mail.py`（162 行）**第 26 行 `PASS = <硬编码口令>`、第 155 行 `s.login(USER, PASS)`**，口令明文写在源码里。这必须改掉——工作区 `README.md` 第 29 行明写「不许把密钥、token、口令写进任何文件」，需求也要求程序落发信日志（现脚本不写日志，12-03 曾把 html 字节数 89509 误写成 97730）。

**Alternatives considered**：
- 继续硬编码：**否决**，违反工作区纪律，且口令随备份/提交外泄。
- 写进独立 `config.local.json`：**仍可能被提交**；用环境变量（`SMTP_PASS`）或 DSH 密钥卡，源码里只有变量名。
- 不写日志：**否决**，需求 §6 明确要求，且误报字节数已发生过。

---

## R-14 数据层校验的承载方式

**Decision**：把现 `check_daily.py`（**实测 489 行**，需求写「约 250」）拆成 `data/contracts.py`（列契约声明）+ `data/check.py`（校验执行），保留全部现有特例，**一条都不删**。

**Rationale**：489 行里大量条目是历史事故换来的防回归，逐条有据：
- `5.8 latest 与当日份必须逐字节相等`（2026-11-17 加）——防「文本重写把 CRLF 折成 LF」，内容一样但 md5 不等。
- `5.10 BOM 约定`（2026-11-17 加，Chief 报）——`moneyflow` 带 BOM、`snapshot` 不带，`csv.DictReader` 会读出 `\ufeffcode` 致 `KeyError`。
- `5.12 整列空必须进 gaps`、`5.13 meta.gaps.total_in_file 必须等于该 meta 自己指向的 gaps 文件 len(gaps)`——防「meta 自报 7、文件 6」。
- `5.14 当日份列数必须与前一日一致`（2026-12-04 Chief 要求）——起因是 12-04 `universe` 被误读为「4,606 行、st 数都对」的回归，实为 5 列中间态被补成 6 列前读到，「数对但结构错」靠行数看不出来。

**另有一处必须保留的行为**：`check_daily.py:17` 的日期参数——`DAY = sys.argv[1]`，**必须传紧凑 `20261203`**，传 `2026-12-03` 会被后面的拼路径逻辑解析成 `2026--1-2-02` 致 FAIL=4 假警报。新 CLI 要接受两种写法并在入口归一化，避免重踩。

**Alternatives considered**：
- 重写一套更干净的校验：**否决**，会丢掉上述每一条事故记忆。
- 保留 `check_daily.py` 原样调用：**否决**，它是脚本不是模块（顶层直接 `print` 与 `sys.argv`），无法被流水线 import 与单测；必须模块化但保留行为。

---

## R-15 候选与胜出方案汇总

| # | 维度 | 决定 | 一句话理由 |
|---|---|---|---|
| R-01 | 运行时 | Python 3.12.14（DSH 运行时），不建 venv | 【实测】`python -m venv` 因 `ensurepip` 的 `WinError 5` 失败，且只有 3.12 带完整 `sqlite3` 3.53.1 |
| R-02 | 运行时依赖 | 零第三方 | 现有 449 脚本无一用 pandas，不新加依赖 |
| R-03 | 存储 | SQLite + CSV 双写，**金额整数分**，`bar` 带 `kind` 列 | 最终版实测 290.6 万行灌库 82.67s / 库 409.2MB / 全池最新日 0.0244s |
| R-04 | 测试 | **pytest 9.2.0（vendor 12 wheel 闭包，已实测跑通；ruff 0.17.6 + mypy 2.4.1 同路径可用）** | 规范 3.2-12 强制 pytest；pip 在本机不可用 |
| R-05 | 覆盖率 | 不用覆盖率工具，改黄金测试 | 未验证 coverage 的 vendor 闭包 + 覆盖率测不出口径错 |
| R-06 | 账户 | 四表 + op_type 三值，全部 `_cents` 整数 | 取代 acct_*.py 写死账本；整数字段让四等式精确相等 |
| R-07 | 棘轮 | 持久化，只上不下 | 路径依赖 + 复权基准会变 |
| R-08 | 交易员 | 基类 + 三插件 | 需求硬要求，现状三处漂移 |
| R-09 | 报告 | 中间结构 + 纯渲染模板 | build_report3 硬编码的教训 |
| R-10 | 门禁 | 异常即停，退出码 2 | 降级成警告出过事故 |
| R-11 | 口径 | 版本表 + caliber-diff | 四天四个口径，实测 12-04 又变 |
| R-12 | 幂等 | 独占锁 + 原子改名 | 12-03 拼接、12-04 双邮件 |
| R-13 | 邮件 | 环境变量凭据 + 发信日志 | 现脚本第 26 行口令明文 |
| R-14 | 校验 | 拆模块但保留全部特例 | 489 行每条都是事故 |
| R-16 | 历史迁移 | **全量迁，但按可信度分 A/B/C/C− 四段** | 日K 是 640 根滚动窗口（`MIN`=2023-11-28 仅 1 只、有效截面起点 2024-04-17）、`pct_local` 只有 8 天、10 表全齐 5 天 |

---

## R-16 历史数据全量迁移的边界（用户 2026-12-05 拍板「全量迁」）

**Decision**：全量迁移**所有磁盘上存在的历史数据**，但按数据可信度分四段（A/B/C/C−）使用，不假装「从 2023 年起都齐」。

| 段 | 区间 | 交易日数 | 有哪几层 | 能跑什么 |
|---|---|---:|---|---|
| **A 完整层** | 2026-11-23 ~ 2026-12-04 | 10（全层齐全 8） | 日K + 4 核心表 + 估值 + 财务 + 分位 + 名单 | 全部策略与十判据；可作验收基准 |
| **B 核心层** | 2026-11-06 ~ 2026-11-20 | 11 | 日K + 4 核心表（+ 部分估值/财务） | R_S / 左长五门 / 右交形态；十判据的 M1、P3 因无分位需跳过并标「无源」 |
| **C 纯行情层** | 2024-04-17 ~ 2026-11-05 | 619 | 只有日K，但**是全池截面**（单日 ≥4,425 只） | 只做技术面回放（ATR/颈线/形态/防线位置） |
| **C− 稀疏尾巴** | 2023-11-28 ~ 2024-04-16 | 92 | 只有个别股票的日K（合计 4,349 行，单日最多 726 只） | **不做回放**，仅入库留证；截面统计必须加 `trade_date >= '2024-04-17'` |

**Rationale（三条硬边界，均有实测）**：

1. **日K 是 640 根滚动窗口，有效截面起点是 2024-04-17，但 `MIN(trade_date)` 是 2023-11-28**。证据：
   - `tools/build_trade_data.py:286` `raw_kline(COLLIDE.get(c, pubdata._tx(c)), 640)`、`:433` `pubdata.kline(c, days=640)`——取数上限就是 640 根，**且每只股票的窗口以它自己的最后交易日为右端**，停牌股会把窗口整体前移；
   - 实测 `bench_kind.sqlite`：`MIN(trade_date) = 2023-11-28`，但那天**只有 1 只**（`002731`，2026-11-12 起停牌，640 根从 2023-11-28 拉到 2026-11-12、整窗 640 根）；
   - 2024-04-17 之前共 **92 个交易日、合计 4,349 行**，单日最多 **726 只**（2024-04-16）——**不是全池截面**；
   - 2024-04-17 当天 **4,447 只**，此后 640 个交易日**单日最少 4,425 只**；
   - 起始日分布：`<2024-04-17` **727 只**、`=2024-04-17` **3,722 只**、`>2024-04-17` **157 只**；满 640 根 **4,449 只**、不足 640 根 **157 只**（最少 32 根）。
   - → **2024-04-17 是全池截面回放的可信起点；2023-11-28~2024-04-16 这 92 天只能当个别股票的稀疏样本。2023-11-28 之前磁盘上确实没有，接口也拉不回来。**
2. **`pct_local`（PE 分位）只有 8 个日期**：20261123/24/25/26/27/30、20261201、20261204。比原先估计的「12-01 起」更窄。更早的 `valuation_*.csv` 里 `pe_pct` **整列为空**（`pct_coverage 0`，meta 明写 Wind 单批 ≤6 只、全池不可行）。→ **任何依赖 PE 分位的回放，起点只能是 2026-11-23。**
3. **10 张表全部齐全的交易日只有 5 天**，实测交集 `20261124 / 20261125 / 20261127 / 20261130 / 20261201`（脚本 `sessions\2026-12-05-0828-全量迁移可行性核查\probe_ten_tables.py`）；把两张本就稀疏的可选表（`事件/lhb` 18 天止于 20261201、`政策/policy` 6 天）排除后是 **11 天**：`20261112 / 20261117 / 20261120 / 20261123 / 20261124 / 20261125 / 20261126 / 20261127 / 20261130 / 20261201 / 20261204`。**4 张核心表（universe/snapshot/moneyflow/price_index）齐全的有 21 天**（20261106~20261204）。各表在 21 个交易日内的份数（`probe_gaps.py` 实测）：`universe/snapshot/moneyflow/price_index` 各 **21**、`valuation` **19**、`indicators` **19**、`f10` **12**、`pct_watchlist` **18**、`lhb` **18**、`policy` **6**、`pct_local` **8**；**缺口合计 47 条**。
4. **A 段（2026-11-23~2026-12-04）区间内共 10 个交易日**，但**全层齐全的只有 8 天**——`pct_local` 缺 20261202 与 20261203（它只有 20261123/24/25/26/27/30、20261201、20261204 这 8 天）。所以 A 段那 2 天要按 B 段口径跑（跳过依赖 PE 分位的 M1-20 日与 P3 分位判据并标「无源」），不能当成缺数据追究。

**账本重放的真实起点 = 2026-11-23，不是 2026-10-21**：

- 历史简报有 **32 份，20261021 ~ 20261204**（`D:\AI文档\BOT\groups\股票投资组\Chief\output\复盘简报_2026*.md`）；
- 但 **20261021~20261104 共 11 天连 4 张核心表都没有**——那 11 天只有简报、没有对应行情 CSV。→ **账本总资产可以对（用简报数字做结果比对），但交易无法逐笔复算。**
- `右侧长期持有交易员\data\` 有 `acct_*.py` 10 个（20261123~20261204）；**左长与右交一个都没有**，其账本散在 `_calc_*`/`_gen_*`/`_agg_*` 日期脚本里 → 左长与右交的逐笔流水需要从各自复盘脚本里重建，成本高于右长。
- 一期验收因此要拆成两条：①**逐笔可复算区间 2026-11-23 ~ 2026-12-04**（应严格逐分对上）；②**结果可比区间 2026-10-21 ~ 2026-11-20**（只能比简报里的总资产与持仓，不能比每笔成交）。

**迁移命令与验收**：

```bash
<python> -m stockgroup init
<python> -m stockgroup ingest --all                              # 4617 文件 2,906,532 行，实测 82.67 s / 409.2 MB
<python> -m stockgroup ingest-hub --from 20261106 --to 20261204  # data_hub 全部历史份按 as_of 原样入档
<python> -m stockgroup bench                                     # 行数与日期边界
```

验收条目：`SELECT COUNT(*) FROM bar` = **2,906,532**（daily 2,899,492 + etf 3,200 + index 3,840）；`SELECT COUNT(*) FROM bar WHERE kind='daily'` = **2,899,492**；`MIN/MAX(trade_date)` = **2023-11-28 / 2026-12-04**；**有效截面起点** `MIN(trade_date) WHERE n>=4400` = **2024-04-17**；`COUNT(DISTINCT trade_date) WHERE kind='daily'` = **732**（其中 ≥2024-04-17 的 640 天单日均 ≥4,425 只）；`COUNT(DISTINCT code) WHERE kind='daily'` = 4,606；分位表 `COUNT(DISTINCT as_of)` = 8；`pct_local` 在 20261123 之前每个请求日都要有一条 `missing_reason='no_source'` 的缺口记录；同码覆盖检查：`SELECT close_cents FROM bar WHERE kind='index' AND code='000001' AND trade_date='2024-04-17'` = **307138**、同码同日 `kind='daily'` = **845**。

**Alternatives considered**：
- 只迁 A 段（区间内 10 个交易日、全层齐全 8 天）：**否决**，用户明确要全量迁，且 B/C 段的日K 对策略参数校验（ATR 分布、颈线形态频率）有真实价值。
- 把 640 根窗口当成完整历史、声称「2023-11-28 起全齐」：**否决**，2023-11-28 只有 1 只股票（`002731`，停牌使窗口整体前移），2024-04-17 之前 92 天合计才 4,349 行、单日最多 726 只，照此算截面分母会凭空少 3,800 多只。
- 用后一日 PE 分位回填前一日，凑出「完整分位序列」：**否决**，这是典型的数据造假，会直接污染 12-03 事故同类问题（口径不明导致结论不可比）。
- 从券商/第三方补拉 2024-04-17 之前的历史：**暂不**，本方案运行时零第三方依赖且本机无可用取数通道；若后续要补，需用户单独指定数据源。

---

## 待确认清单（NEEDS CLARIFICATION，不替用户决定）

> **状态口径（2026-12-05 起）**：用户已拍板的条目**保留原「我的建议」原文**（供追溯当时的判断），另在建议列末追加「用户 2026-12-05 已拍板：<结论>」并注明依据 `docs/决策/拍板记录_20261205_需求待确认项.md`。**已拍板条目在编号上加删除线**，但编号不再复用——编号是索引，作废的号也占位，避免下游误认。
>
> **注**：`spec.md` 的待确认清单与本表共用同一套编号。本表目前是**全局编号的权威登记处**，新增问题一律从 **Q-39** 起编号（Q-32、Q-33 于 2026-12-06 由 W23 占用；Q-34 于 2026-12-06 由 W36 占用；Q-35、Q-36 于 2026-12-07 由 W39 占用；**Q-37、Q-38 于 2026-12-07 占用，两条均已随当日拍板关闭**），先在本表登记再引用。

| ID | 问题 | 为什么必须问 | 我的建议（非决定） |
|---|---|---|---|
| ~~**Q-01**~~ | ~~是否先补 `.specify/`（`setup-plan.ps1`、`memory/constitution.md`）？~~ | — | **已由开发经理解除（2026-12-05）**：`.specify/` 已建成（七条宪章 v1.0 + `setup-plan.ps1` + `update-agent-context.ps1` + `plan-template.md` / `agent-file-template.md` / `spec-template.md` 三份模板）。同日补 `spec-template.md`（140 行）并把缺 `spec.md` 升为硬门禁：实测 `"GATE":"blocked"` **exit=2**，`-AllowMissingSpec` 才 `"GATE":"pass"` exit=0。**故本方案当前为门禁 blocked 状态**，`spec.md` 待需求方放入 `docs\需求\` 后由我按模板五条铁律转录 |
| ~~**Q-02**~~ | ~~规范技术栈是 Java/PostgreSQL，本需求要 Python + SQLite~~ | ~~两份文件直接冲突，不豁免就要 Java 重写~~ | **已解除**：用户 2026-12-04 更新规范到 v1.1，第 6 行已含 `SQLite（嵌入式/本地库）` 与 `Python 3.11+`；用户原话「已更新编码规范，本方案采用 SQLite 和 Python」 |
| ~~**Q-03**~~ | ~~新代码建在哪个目录、归属哪个 git 仓库？~~ | — | **已由开发经理拍板（2026-12-05）**：代码 `D:\AI文档\软件开发\stockgroup\`、测试 `tests/`，归属工作区根新建的 git 仓库（`git init -b main`，首个提交 `54ec624`，40 个跟踪文件）；`output/` 仍是独立文档仓库、不放代码并已被根 `.gitignore` 排除 |
| ~~**Q-04**~~ | ~~历史数据是否全量迁移？（需求 §9.3-①）~~ | — | **已拍板：全量迁**（用户 2026-12-05 原话「体积与灌库耗时翻倍接受，历史数据全量迁移」）。实测有硬边界，见 R-16 |
| ~~**Q-05**~~ | ~~Wind 是否作为主源？（需求 §9.3-②）~~ | — | **用户 2026-12-05 已拍板：维持现状**——Wind 20 日为主 + 东财 20 日兜底 + 停牌记 `none`，不加 Wind 当日/5 日列。原推荐与结论一致。依据 `docs/决策/拍板记录_20261205_需求待确认项.md` §一 Q-05。**注意**：本条不覆盖 `spec.md` 冲突-1（快照五列换源），见该处处置 |
| ~~**Q-06**~~ | ~~左长「60 日时间止损」与手册 8.4（12 个月减半 / 15 个月清仓）冲突未拍板（需求 §9.3-③）~~ | — | **用户 2026-12-05 已拍板：以手册 8.4 为准，60 日时间止损停用。** 原推荐即此。依据拍板记录 §一 Q-06、§四。**连带**：变更日 2026-12-05 之前的历史按当时口径判、之后按新口径判，跨变更日不做比较，不得据 60 日规则的历史差异判 FAIL；已登记 `data-model.md` §2.7 `caliber` 表 |
| ~~**Q-07**~~ | ~~微信版是否仍由 IM助理 撰写？（需求 §9.3-④）~~ | — | **用户 2026-12-05 已拍板：程序直接出终稿**——`report/wechat.py` 生成最终版 txt，不再经 IM助理 撰写、Chief 审核；人工传指纹核对取消。**与我原推荐相反，以用户结论为准。** 需求 §6.2 约束未变（**三**位交易员每人四项、九类禁写清单、两处 md5 一致、不主动推送）。依据拍板记录 §一 Q-07、§三 |
| ~~**Q-08**~~ | ~~需求 §2.1 一处写「pct_watchlist 32 只」、另一处写「上限 40 只」；实测 12-04 是 **35 只**~~ | — | **用户 2026-12-05 已拍板：上限 40 为硬阈值**，实际只数从 meta 读取并记录，**不硬编码 32**。原推荐一致。依据拍板记录 §一 Q-08 |
| ~~**Q-09**~~ | ~~估值三套表（`valuation_` 11 列 / `pct_local_` 9 列 / `pct_watchlist_` 15 列）在需求 §2.2 只登记了第三套，另两套是否纳入契约校验？~~ | — | **用户 2026-12-05 已拍板：三套全纳入**，整列为空按规范 5.12 强制进 gaps，禁 `fillna(0)`。原推荐一致。依据拍板记录 §一 Q-09（实测佐证：`valuation_/pe_pct` 全空 0 个非空、`pct_local_/pe_pct_5y` 非空 3,158 只） |
| **Q-32** | 右交移动止盈的「持仓期间最高价」取**盘中最高价**还是**收盘价**？ | 定稿写「盘中最高价」，实盘复盘段复述成「收盘价自持仓期间最高价回撤」，两种取法在盘中有上影线时结果不同 | 取盘中最高价（定稿 v1.0 原文更明确）；复述段按此改。登记待用户确认策略口径 |
| **Q-33** | 左长「计划内分批建仓」现行有效还是已废止？手册两处结论相反 | 决定「已持仓不买」要不要给左长开口子（分流点现为 `buy.py:95-126`） | **已拍板（用户 2026-12-07）：启用**——按 §2.7② 五条件执行，只有左长开口子；批次参数已由 Q-35 同日拍板（首批=预算 40%、其后 ≤前批实际成交 80%） |
| **Q-10** | `moneyflow` 的 `main_net_status` 允许取值集合？需求只说「取值受限」，实测仅见 `real` / `missing`，但 `check_daily.py:113` 注释写的是 `real / zero_unverified / missing` 三值 | 契约要枚举全集才能校验；现磁盘未出现 `zero_unverified` | 以代码注释的三值为全集，出现第四值即 FAIL |
| **Q-19** | 交易日字段（`trade_date`/`peak_date`/`buy_date`/`effective_date`/`last_date`）是否要按规范 1.6 加 `_at` 后缀？ | 规范说「时间统一 `TEXT` 且字段 `_at` 后缀」，但这些是**日期**不是时刻；两者混用会让人误判是否有 UTC 时区 | 日期字段保持原名（`trade_date`），时刻字段（`created_at`/`updated_at`）带 `_at`；请规范负责人确认这算不算违反 |
| **Q-20** | `account.id` 用可读标识 `'rightlong'`/`'leftlong'`/`'right'` 还是 UUID？ | 规范允许 `TEXT PRIMARY KEY` 存 UUID 但未禁止业务键；可读标识能让 `trader_rightlong_20261204.json` 与账户对上，UUID 则对不上 | 用可读标识；若要严格 UUID，需接受产物文件名与账户失去可读对应 |
| ~~**Q-21**~~ | ~~`bar` 表按规范加 `id` + 三件套字段后，库从 193.2 MB 涨到 372.2 MB、灌库从 19.18 s 涨到 64.67 s，是否接受？~~ | — | **已接受**（用户 2026-12-05 原话「体积与灌库耗时翻倍接受」）。最终形态为合规版 + `kind` 列 = **409.2 MB / 82.67 s**，验收线灌库 < 180 s、库 < 500 MB |
| ~~**Q-22**~~ | ~~vendor 三个工具（pytest 9.2.0 / ruff 0.17.6 / mypy 2.4.1，共 12 个 wheel）进 `vendor/` 目录（不进 git，`tools/vendor_bootstrap.py` 首次抓取）算不算「加装依赖」？~~ | — | **用户 2026-12-05 已拍板：算「工具链」不算「运行时依赖」**——运行时仍零第三方，`vendor/` 不进 git，由 `tools/vendor_bootstrap.py` 首次抓取。原推荐一致。依据拍板记录 §一 Q-22 |
| ~~**Q-25**~~ | ~~「全量迁」的实际覆盖边界（行情 `MIN`=2023-11-28 但只 1 只、有效截面起点 2024-04-17、`pct_local` 只 8 天且缺 20261202/20261203、10 表全齐只 5 天、账本逐笔可复算起点 2026-11-23）是否就是预期的「全量」？~~ | — | **用户 2026-12-05 已拍板：按推荐口径**——A/B/C/C− 四段执行；截面统计强制 `trade_date >= '2024-04-17'`；无分位日按 B 段口径跑并标「无源」。原推荐一致。依据拍板记录 §一 Q-25 |
| **Q-26** | `ingest`（行情）与 `ingest-hub`（data_hub 十类数据集）是否分成两条命令？ | 分成两条能避免重演 12-03 两层混写（行情与派生层写进同一批），但命令数从 8 增至 9（该决策作出时尚未纳入 `init` 与 `account init`，加上 2026-12-06 补入的 `collect` 后当前契约共 **12 条命令**，见 `contracts/cli-contracts.md` 文首命令清单） | 分两条：`ingest --all` 只灌 `bar`，`ingest-hub` 只灌派生层，各自独立验收 |
| ~~**Q-27**~~ | ~~ST/退市强制清仓、逻辑失效清仓应记为哪个 `op_type`？~~ | — | **已拍板（用户 2026-12-07）：一律记 `'止损'`**，三值不变、不加第四值；三类离场都进 5 个交易日禁买期；`op_type` 反推不出原因（**Q-36 拍板后原因改由 `trade.close_reason` 5 项枚举承载，本条所述信息损失已消除**；`reason` 自由文本仍不得用于判定）。**触发条件未定**，见下方 12-07 订正段的「未登记缺口」 |
| **Q-28** | `trade_data` 文件总数是 4,624、约 4,600，还是实测 4,617？ | 数量口径是 SC-010 自证基线 | 以实测 4,617（daily 4,606 + etf 5 + index 6）为准，需求文档第 621 行的 4,624 需需求编写者订正 |
| **Q-29** | 邮件发信凭据放哪、日志如何避免回显？ | 需求未规定凭据管理方式，属安全边界判断 | 走环境变量或密钥卡，源码零凭据；发信日志只记时间与 md5，不记口令 |
| **Q-30** | 「一份逻辑只有一个实现」如何判定？ | 是验收口径的定义权，不是实现方式 | 按「同一算法可执行实现只允许出现一处」判定，用 `grep` 计数 + 插件禁覆盖名单核对 |
| **Q-31** | 「程序应能自动给出这种反证」中的反证指什么形态？ | 需求方原意指的核对方式，需澄清 | 按「并列打印两侧原始值」实现：偏差恒 0 时强制输出两个独立来源的原始数，供人判断是否自我复制 |
| **Q-34** | 退出码要不要在文本模式也加 `4`（未预期异常）？ | `--json` 已把未预期异常定为 `internal_error` / 退 `4`（`cli-contracts.md` 附录 D.2），但文本模式现为异常冒泡打栈、退出码仍是 1 或 128+SIGSEGV 之类，shell 侧无法区分「程序崩了」与「参数错」 | 只在 `--json` 下用 `4`，文本模式保持不变（不改现有 `main()` 行为、不碰已写的 4 条退出码断言）；要不要统一等开发经理裁定 |
| **Q-35**（2026-12-07 新增，**同日已拍板关闭**） | 左长分批的批次参数：契约 §2.7 的「每批 ≤ 预算 1/3」，还是手册 v1.2 的「3~4 批、首批 40%、递减 ≤80%」？ | 首批买多少直接决定第一笔仓位金额与现金占用 | **已拍板（用户 2026-12-07）**：首批 = 该标的**预算的 40%**、其后每批 **≤ 前一批实际成交金额的 80%**、**批数无硬上限**（由合计 ≤ 预算自然收敛，v1.2「3~4 批」是参考值）；批间距 ≥5 交易日与合计 ≤总资产 1/3 均不变；条件④「每批 ≤ 预算 1/3」**只约束第 2 批及以后**（首批 40% > 33.33% 必然违反条件④，决策文件 §3.2 已解释：条件④语境是加仓判定、首批走 `calc_position_size()`，两者不同路径；且从第 2 批起自动收敛 32.00%/25.60% < 33.33%，条件④永不触发只是保险）。**基数替换**：手册 `左侧交易原则与纪律（重建）.md:89` 的 40% 以 **60,000 元**为基数，已被 2026-10-24「每次开仓 = 总资产 1/3」覆盖，`:91` 的 24,000/18,000/12,000/6,000 **是历史值不落地**。**40% 只约束「分批建仓（备选路径）」**，标准路径（一次性买入）日后实现时走 100% 预算；右长/右交首仓完全不受影响。⚠️ 两点仍待用户最终确认：§3.2 vs §3.3 是否取交集、§3.5.4 标准路径是否也压 40% |
| ~~**Q-36**（2026-12-07 新增，同日已拍板关闭）~~ | ~~`trade` 表要不要加**受约束的枚举原因字段**？~~ | — | **已拍板（用户 2026-12-07）：加，`trade.close_reason`**——`close_reason TEXT`，卖出填、买入 NULL；CHECK 5 项 `('主动止损','吊灯离场','ST强制','退市强制','逻辑失效')`；**迁移编号 `006`**，一条 `ALTER TABLE ADD COLUMN` 即可（SQLite 3.53.1 实测带 CHECK 真实生效、不重建表）。`op_type` 三值不变、丙禁买期代码一行不改。**⚠️ 第 5 项「吊灯离场」待用户确认**（原型只 4 项）。依据 `docs/决策/拍板记录_20261207_Q36_Q37.md` §三 |
| ~~**Q-37**（2026-12-07 新增，同日已拍板关闭）~~ | ~~吊灯线止盈是否进 5 个交易日禁买期？~~ | — | **已拍板（用户 2026-12-07）：进禁买期**，落库 `op_type` 记 `'止损'`（按第八章「被动止损必须全清」定性，第八章分类优先于 7.3.8:201 的括号举例）。手写复盘仍可说「吊灯止盈」，落库必须 `'止损'`；**日后不得按 7.3.8 改成 `'止盈'`**。`OP_TYPE_TAKE_PROFIT` 仍只用于真正的止盈，不进禁买期。**无需改代码**（`base.py:344` 已固定写 `OP_TYPE_STOP_LOSS`）。依据 `docs/决策/拍板记录_20261207_Q36_Q37.md` §二 |
| **Q-38**（2026-12-07 新增，**同日已拍板关闭**） | **强制清仓的触发条件 + 执行价**：ST/退市怎么判、逻辑失效怎么判、按什么价成交？ | 决定清仓功能能否开工；执行价口径决定成交价与后续盈亏核算。`should_exit()` 钩子已有（`base.py:165` 定义、`base.py:352` 调用）但三个插件全是 `return None`（`leftlong.py:362` / `rightlong.py:295` / `right.py:519`） | **已拍板（用户 2026-12-07）**：①每交易日扫**全部持仓**；②数据源 `universe_<d>.csv` 的 `st`/`delist_phase`，`st==1` 或 `delist_phase==1` 即触发（判真空值须 `str(...).strip() not in ("", "0")`，**不能直接判真值**——`'0'` 在 Python 里是真值）；③确认 **0 日**；④**执行价 = 触发当日收盘价**，**全手册唯一的「当日成交」口径**，三条配套约束缺一不可（显式标例外防被当 bug 改掉、**仅模拟盘成立**、触发日停牌不得用前一日收盘凑须降级复牌首日收盘并在 `reason` 写明）；⑤逻辑失效**本轮不做**，`close_reason` 的 `'逻辑失效'` 只留人工补录。**只在「买入时正常、持有期间戴帽」生效**（选股阶段已剔 ST：`leftlong.py:321`、`right.py:404`、`rightlong.py:233`）。**挂基类 `apply_stops()` 排【乙】之前**，取数 `data.pool(as_of)`（`ports.py:71`），不许自己读 CSV。落库 `op_type='止损'`(Q-27) + `close_reason='ST强制'/'退市强制'`(Q-36) + 禁买期 5 日。**未实现** |

> **编号索引（防再次撞号）**：本表为全局编号的**权威登记处**。目前全库已用到 Q-38，分布如下——
> - 本表：Q-01～Q-10、Q-19～Q-22、Q-25～Q-38（其中 Q-01/Q-02/Q-03/Q-04/Q-05/Q-06/Q-07/Q-08/Q-09/Q-21/Q-22/Q-25/Q-27/Q-33/Q-35/Q-36/Q-37/Q-38 共 18 条已解除或已拍板）
> - `contracts/csv-contracts.md`：Q-11（universe 5→6 列）、Q-12（`valuation` 的 `pe_pct` 整列空）、Q-13（事件/政策停在 20261201）、Q-18（与 Q-08 同题，**Q-08 已拍板，Q-18 结论同 Q-08**）
> - `contracts/cli-contracts.md`：Q-14（`trader` 默认不写库）、Q-15（`run` 25 分钟上限）、**Q-34**（文本模式退出码 `4`）
> - `contracts/trader-contracts.md`：Q-16（左长 ④「当前侧」取法）、Q-17（右交常量缩写命名，**已因实现改语义名而关闭**）、**Q-32**（右交移动止盈参照价）、**Q-33**（左长计划内分批，**已拍板启用**）、**Q-35**（分批批次参数，**已拍板**）、**Q-36**（清仓原因枚举列，**已拍板**）、**Q-37**（吊灯进禁买期，**已拍板**）、**Q-38**（强制清仓触发条件与执行价，**已拍板**）
> - `contracts/coding-standard-compliance.md`：Q-23（Python 单文件行数上限，**已定 600 行**）、Q-24（mypy 默认 vs `--strict`，**已定默认基线**）
> - `spec.md`：Q-04、Q-05、Q-06、Q-07、Q-08、Q-09、Q-22、Q-25、Q-27～Q-38（与上表同号同义，属投影非另起）
>
> **新增问题一律从 Q-39 起编号**（Q-38 已用；本批未再登记新编号）。
>
> ~~**未决条目只剩 5 条**（用户 2026-12-05 拍板后）：Q-10（`main_net_status` 取值全集）、Q-16（左长 ④ 当前侧取法）、Q-19（日期字段 `_at` 后缀）、Q-20（`account.id` 形式）、Q-26（`ingest` 是否分两条命令）；另 `spec.md` 独有未决 5 条：Q-27（`op_type` 归类）、Q-28（文件数 4,624/4,617）、Q-29（邮件凭据）、Q-30（「一份逻辑只有一个实现」判定）、Q-31（「反证」形态）。~~
> ⚠️ **以上为旧统计（仅作记录，不得作为判据）**，现行统计见下方 2026-12-07 订正。
>
> **2026-12-06 订正（原写「未决 5 条 + spec 独有 5 条」，现改为 17 条并逐条注明归属）**：Q-23（Python 单文件行数上限）、Q-24（mypy 默认 vs `--strict`）已由开发经理 2026-12-05 裁定「沿用本方案推荐」，本轮已在 `contracts/coding-standard-compliance.md` 改为**已定**；Q-17（右交常量缩写命名）**因实现已改语义名而关闭**（`config.py:162-171`）。同日 W23 新增两条策略口径待确认：**Q-32**（右交移动止盈参照价取盘中最高价还是收盘价）、**Q-33**（左长计划内分批建仓是否仍有效），均已登记到 `contracts/trader-contracts.md` §五。**收敛后的全局总表见 `specs/001-stockgroup-pipeline/README.md` §3**，含「卡住哪个模块 / 是否阻塞开工 / 归属谁定」三列。本表仍是编号权威登记处，新增问题当时从 Q-35 起（**同年 12-07 起改为从 Q-39 起，见下方 12-07 订正段**）。仍开放 17 条：Q-10~Q-16、Q-19、Q-20、Q-26~Q-33，其中~~**唯一阻塞开工的是 Q-27**~~——**此结论已被 2026-12-07 拍板推翻**（Q-27、Q-33 均已关闭，见下方最新订正段）。
>
> **2026-12-07 订正（W45，Q-36/Q-37 拍板）**：Q-36、Q-37 已由用户 2026-12-07 拍板（`docs/决策/拍板记录_20261207_Q36_Q37.md`）→ 从开放项移出：**Q-36** `trade` 加 `close_reason` 受约束枚举列（5 项，迁移 `006`，一条 `ADD COLUMN` 即可）；**Q-37** 吊灯线止盈进 5 个交易日禁买期、落库记 `'止损'`。**现场数出仍开放 18 条**：Q-10~Q-16、Q-19、Q-20、Q-26、Q-28~Q-32、Q-34、Q-35、**Q-38**（Q-38 是唯一**阻塞**清仓功能开工的条目；Q-35 不阻塞）。~~条数以 `specs/001-stockgroup-pipeline/README.md` §3.1 现场 `grep -c "^| \*\*Q-"` 的 18 为准~~——**该计数已被上方 W53 订正段取代，现为 16**。
>
> **2026-12-07 订正（W53，Q-35/Q-38 拍板）**：Q-35、Q-38 已由用户 2026-12-07 拍板（`docs/决策/拍板记录_20261207_Q35.md`、`docs/决策/拍板记录_20261207_Q38.md`）→ 从开放项移出：**Q-35** 首批=该标的预算 40%、其后每批 ≤ 前一批实际成交金额 80%、批数无硬上限、条件④只约束第 2 批及以后、基数由 60,000 换为总资产 1/3、40% 只约束备选路径；**Q-38** 每交易日扫全持仓、0 确认日、执行价=触发当日收盘价（全手册唯一当日成交口径，三条配套约束）、逻辑失效本轮不做。**现场数出仍开放 16 条**：Q-10~Q-16、Q-19、Q-20、Q-26、Q-28~Q-32、Q-34（Q-35、Q-38 已移出）。**清仓功能自此不再阻塞**——Q-27 定记哪个值、Q-36 定记哪里、Q-38 定何时判，三块齐了；本表此前「Q-38 是唯一阻塞清仓功能开工的条目」的结论作废。**条数以 `specs/001-stockgroup-pipeline/README.md` §3.1 现场 `grep -c "^| \*\*Q-"` 的 16 为准。**⚠️ 仍待用户最终确认两点（Q-35 的决策文件自己标了待确认）：§3.2 vs §3.3 的 40% 是否取交集、§3.5.4 标准路径是否也压 40%——开发经理按「条件④只约束第 2 批起」+「只压备选路径」定。
>
> **2026-12-07 订正（W39，Q-27/Q-33 拍板）**：Q-27、Q-33 已由用户 2026-12-07 拍板（`docs/决策/拍板记录_20261207_Q27_Q33.md`，提交 `3b0471d`）→ 从开放项移出：**Q-27** ST/退市强制清仓、逻辑失效清仓一律记 `'止损'`；**Q-33** 左长启用计划内分批。同日拍板带出两条新开放项：**Q-35**（分批批次参数，用户）、**Q-36**（清仓原因字段，用户）；Q-34（W36 新增）仍在开放。当时现场数出 20 条：Q-10~Q-16、Q-19、Q-20、Q-26、Q-28~Q-32、Q-34~Q-38（**该计数已被上方 12-07 W45 订正段取代**；Q-38 是唯一**阻塞**清仓功能开工的条目）。**「唯一阻塞开工的是 Q-27」的说法作废。**
>
> ~~**强制清仓的触发条件（Q-38，2026-12-07 由开发经理编号）**：Q-27 只拍了「记哪个 `op_type`」、Q-36 只拍了「原因记哪里」，**「什么时候判清仓」仍未拍**……这条**卡住清仓功能本身**~~ → **已由用户 2026-12-07 拍板关闭（见上方 W53 订正段）**，触发条件与执行价均定，不再开放。

---

## 调研中发现的、需求文档没有的风险

1. **快照源在 12-04 当天变了**：`trade_data/meta.json` 记 `"source": "daily=腾讯前复权(qfq)；snapshot=Wind首发+腾讯兜底"`，`wind_got 4602 / tencent_fallback 4`。需求 §2.6 只讲了日 K/资金/估值的源，**没讲快照是列级混源**——同一行的价格来自 Wind、其余列（成交额/换手/量比/市值）来自腾讯。这会造成「价格与量能不同源」，必须加断言：`amount/turnover_rate/vol_ratio` 与 `last/vol` 的同源一致性无法逐行验证，只能在 meta 里记录混源批次并禁止跨批次直接比。
2. **`universe.csv` 只有 5 列**（`code,name,market,board,st`），**没有 `delist_phase`**。需求说可交易池 = 全部 − st − delist_phase，`delist_phase` 只存在于 `data_hub/标的池/universe_<d>.csv`（6 列）。契约必须写清「哪个字段在哪张表」，否则会像 12-04 那样读到 5 列中间态。
3. **`data_hub/财务/` 有三层子目录**（`indicators/ statements/ derived/`），需求 §2.1 只列了一层。`derived/` 里还有 `working_capital_*.csv` 等需求未登记的表。
4. **`事件/` 数据集稀疏**：`lhb_latest.csv` 最新到 `20261201`，`pct_audit_bank_20261108` 更早。若契约要求「事件必须有当日份」，会天天 FAIL——必须明确事件/政策是**可选数据集**（`check_daily.py:149` 已按可选处理）。
5. **`右侧交易员` 与 `左侧长期持有交易员` 没有 `acct_*.py`**（实测目录列表），一期「重放历史交易」的数据来源只有右长一份完整核算脚本，另两个账户的历史账本要从各自的 `_calc_*`/`_agg_*` 脚本里反推。**这会显著抬高一期成本，需求 §9.1 把它估成 2~3 周可能偏乐观。**
