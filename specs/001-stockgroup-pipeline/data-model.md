# Phase 1 数据模型（Data Model）

**日期**：2026-12-04 | **依据**：需求文档 v1 §2/§4 + 2026-12-04 磁盘实际表头【实测】
**原则**：所有列名、列数、行数均取自真实文件表头，不凭需求文档转述。

---

## 一、存储布局

```
data/
├── stockgroup.db                    # SQLite 主库（WAL 模式）
└── outputs/
    └── 20261204/                    # 每个交易日一个目录
        ├── 复盘简报_20261204.md
        ├── 微信待推送_复盘_20261204.txt
        ├── 邮件_20261204.html
        ├── 全量明细_20261204.csv      # 十判据逐只明细
        ├── trader_rightlong_20261204.json
        ├── trader_leftlong_20261204.json
        ├── trader_right_20261204.json
        ├── mail.log
        └── FAILED.json               # 仅在门禁失败时生成
```

**外部只读数据**（不进本仓库，程序只读不写）：`D:\AI文档\BOT\groups\股票投资组\trade_data\` 与 `data_hub\`。

---

## 二、SQLite 表结构

### 2.0 规范 v1.1 符合性（先读这一节，否则会以为下面的表长得怪）

本方案的表结构按 `docs/规范/代码编写规范_20261204.md` **v1.1 第 1.6 节与第 3.1 节**重写，与 2026-12-04 21:18 之前的草稿相比有八处**强制变更**，每处都附实测代价：

| 规范条款 | 本条要求 | 本方案的落地 | 实测代价 / 影响 |
|---|---|---|---|
| 1.6 主键 | 主键必须显式 `INTEGER PRIMARY KEY`（自增走 rowid）或 `TEXT PRIMARY KEY` 存 UUID | 所有明细表用 `id INTEGER PRIMARY KEY`；`account` 用 `TEXT PRIMARY KEY`（账号本身是稳定语义标识，非随机 UUID，见 §2.2 说明） | 库从 193.2 MB → **372.2 MB**，灌库 19.18s → **64.67s**（2026-12-04 时点的 2,899,492 行实测）；加 `kind` 后该时点 **409.2 MB / 82.67s** |
| 1.6 必备字段 | `id`、`created_at`、`updated_at` 三件套 | §2.1~§2.7 的七张表全有；§2.9 新增的 25 张派生层表同样全有（实测 `PRAGMA table_info` 逐表核对，缺 0 列） | 已含在上条体积里 |
| 1.6 金额 | 金额存 `INTEGER`（分），字段名带 `_cents` 后缀 | 所有价格/金额字段改 `_cents`，元改分的换算只允许在 `data/money.py` 里做 | 个股价格无损：`trade_data/daily` 全池 **11,600,480** 个价格单元格（4,606 只，2026-12-10 复测；12-05 首次实测为 11,597,968），第 3、4 位小数**恒为 0**。⚠️ **此结论只对 `trade_data/daily` 成立**：`etf`/`index` 另测 28,160 个单元格，`etf` 12,800 个里 **11,330 个（88.52%）转分有损**（ETF 价格 3 位小数），`index` 15,360 个零有损；`bar` 表既有行为就是按 `ROUND_HALF_UP` 截断（`etf/159915` 首行 `1.7050` → `170` 分）。详见 §2.9.11 与回执未决项 ③；`dist` 阈值翻转实测 `flip 0/0` |
| 1.6 时间 | 时间存 `TEXT` 固定 `YYYY-MM-DD HH:MM:SS`（UTC），字段 `_at` 后缀 | `created_at`/`updated_at`/`generated_at` 用 UTC 秒精度；**交易日字段用 `YYYY-MM-DD` 且不加 `_at`**（它是日期不是时刻，见下方豁免说明） | 无 |
| 1.6 唯一约束 | 唯一约束命名 `uk_<表>_<字段>` | `bar` 用 `uk_bar_kind_code_trade_date`（三列，因存在同码不同物，见 §2.1） | 修好一版错结构：第一版同时建了唯一索引与同列普通索引，库涨到 **510.7 MB / 91.24 s**，删掉重复索引回落到 409.2 MB |
| 3.1 连接 | 每连接 `PRAGMA foreign_keys = ON`；写事务 `BEGIN IMMEDIATE`；`timeout 5000`；`journal_mode = WAL` | 全部集中在 `data/db.py` 的 `connect()` 一处，其它模块不许自己 `sqlite3.connect` | `bench` 实测 WAL 下灌库与查询均正常 |
| 3.1 批量 | 批量写入包在单个事务并注释预期条数 | `ingest` 单事务写入；**预期条数不写死绝对值**，改为「现场数出的 Σ(各 CSV 数据行数)」（2026-12-04 时点为 2,906,532 行 = daily 2,899,492 + etf 3,200 + index 3,840，此后每交易日增长，不作判据） | 12-04 时点一次事务 82.67 s；12-09 时点 94.81 s，均 < 180 s（抓数 514.1 s） |
| 3.1 迁移 | 迁移脚本 `<序号>_<中文短名>.sql`，序号连续不跳号 | **包内** `stockgroup/data/migrations/001_建行情表.sql` … 见 §2.8（不是仓库根 `data/migrations/`，那是运行期产物目录） | 无 |

**两处需要解释的豁免（都属于规范的字面未覆盖，不是我绕规则）**：

1. **交易日字段不叫 `trade_date_at`**。规范 1.6 说「时间类型统一 `TEXT` 且字段 `_at` 后缀」，指的是**时刻**（`created_at`、`updated_at`）。`trade_date`、`peak_date`、`buy_date` 存的是**日期**（`YYYY-MM-DD`，10 字符，不含时分秒），加 `_at` 会让人误以为有时区。若规范评审要求一律加后缀，改名为 `trade_date_at` 只影响 §2.1/2.3 三处字段与两个索引名，**待确认项 Q-19**。
2. **`account.id` 用可读标识而非 UUID**。规范允许 `TEXT PRIMARY KEY` 存 UUID，但不禁止存稳定业务键。这里存 `'rightlong'`/`'leftlong'`/`'right'`，因为这三个值会出现在文件名（`trader_rightlong_20261204.json`）与报告里，UUID 会让交付物无法与账户对应。**待确认项 Q-20**。

### 2.1 `bar` — 日 K（行情层）

**必须先解决的碰撞**（2026-12-05 实测发现）：`trade_data/` 下三个目录**存在同码不同物**——

| 代码 | `daily/` 里是什么 | `index/` 里是什么 |
|---|---|---|
| `000001` | 平安银行，2024-04-17 收盘 **8.45** | 上证指数，同日收盘 **3071.38** |
| `000852` | 个股，收盘 **6.52** | 中证 1000，收盘 **5287.46** |
| `000905` | 个股，收盘 **5.99** | 中证 500，收盘 **5339.75** |

只按 `(code, trade_date)` 建唯一键会把**股票和指数当同一只互相覆盖**，且覆盖顺序取决于遍历顺序——这正是「看起来灌成功了、数字是错的」那类问题。现 `load.py:78-86` 的 `bars()` 按 `daily → etf → index` 顺序查找、靠目录区分；DB 里必须用 `kind` 列复现这个区分。

```sql
-- 日 K 行情表：前复权开高低收与成交量，一类一码一日一行。
-- kind 区分 daily（个股）/ etf（ETF）/ index（指数），因三者存在同码不同物（如 000001 平安银行 vs 上证指数）。
-- 创建/更新时间：2026-12-05；首批灌入 2024-04-17 至 2026-12-04 共 2,906,532 行（daily 2,899,492 + etf 3,200 + index 3,840）。
-- 注意：上述行数是 2026-12-04 时点值，随每个交易日增长（未满 640 根的次新股每日 +3 行），仅作容量记录，不作验收判据。
CREATE TABLE IF NOT EXISTS bar (
    id          INTEGER PRIMARY KEY,      -- 自增主键，走 rowid
    code        TEXT    NOT NULL,         -- 证券代码，6 位数字字符串，如 '600941'
    kind        TEXT    NOT NULL,         -- 行情类别，取值只能是 daily/etf/index
    trade_date  TEXT    NOT NULL,         -- 交易日，日期型，格式 'YYYY-MM-DD'
    open_cents  INTEGER NOT NULL,         -- 开盘价，前复权，单位：分（原值 2 位小数无损）
    high_cents  INTEGER NOT NULL,         -- 最高价，前复权，单位：分
    low_cents   INTEGER NOT NULL,         -- 最低价，前复权，单位：分
    close_cents INTEGER NOT NULL,         -- 收盘价，前复权，单位：分
    vol         INTEGER NOT NULL,         -- 成交量，单位：手（腾讯原始值，非股）
    created_at  TEXT    NOT NULL,         -- 行创建时刻，UTC，格式 'YYYY-MM-DD HH:MM:SS'
    updated_at  TEXT    NOT NULL,         -- 行最后更新时刻，UTC，同上格式
    -- 类别取值限定；写错会让同码的股票与指数混成一行
    CONSTRAINT ck_bar_kind CHECK (kind IN ('daily', 'etf', 'index'))
);
-- 一类一码一日只允许一行；灌库靠它做 UPSERT 去重，缺了会重复累加
-- 必须带 kind：漏掉 kind 会让 000001 平安银行与上证指数互相覆盖
-- 这个唯一索引同时支撑「按 kind+code 取单只序列」，不要再建同列普通索引（实测会多占 100 MB）
CREATE UNIQUE INDEX IF NOT EXISTS uk_bar_kind_code_trade_date ON bar(kind, code, trade_date);
-- 全池「取最新一日」与按日回放都要它；实测加索引后该查询 0.683s → 0.0244s
CREATE INDEX IF NOT EXISTS idx_bar_trade_date ON bar(trade_date);
```

**实测填充结果（三版对照，同一台机器）**：

| 版本 | 表结构 | 插入耗时 | 库大小 | 3×250 根 | 全池最新日 | GROUP BY |
|---|---|---:|---:|---:|---:|---:|
| 草稿版 | `PRIMARY KEY(code,date) WITHOUT ROWID`，REAL 价格，无 id/时间戳 | 19.18 s | 193.2 MB | 0.0020 s | 0.683 s | 0.354 s |
| 合规版（无 kind） | `id` + `_cents` + 时间戳 + 两个索引 | 64.67 s | 372.2 MB | 0.0113 s | 0.041 s | 0.079 s |
| **合规版 + `kind`（最终采用）** | 上表 DDL，三列唯一键 + `ck_bar_kind` | **82.67 s** | **409.2 MB** | **0.0004 s** | **0.0244 s** | **0.363 s** |

数据源为 2026-12-04 时点的 `files=4617 rows=2906532`（daily 4,606 + etf 5 + index 6；行数比纯 daily 的 2,899,492 多 7,040）。**这是该时点的历史实测输出，原样保留留证；行数随后续交易日增长，不可当判据。** 脚本 `sessions\2026-12-05-0828-全量迁移可行性核查\bench_kind.py`，真实输出：

```
files=4617 rows=2906532 elapsed=82.67s size=409.2MB
Q 3x250bars=0.0004s rows=250
Q latest_day=0.0244s rows=4602
Q group_by_kind_code=0.3630s codes=4617
```

**一处自己踩过的坑，记下来**：第一次跑时我给 `(kind, code, trade_date)` 既建了唯一索引又建了同列普通索引，库涨到 **510.7 MB**、灌库 **91.24 s**——多出来的 100 MB 全是一个与唯一索引完全重复的索引。删掉重复索引后回落到 409.2 MB。**唯一索引本身已能支撑等值前缀查询，不要再建同列普通索引。**

**验收线**：灌库 **< 180 s**（实测 82.67 s，留 2.2 倍余量）、库 **< 500 MB**（实测 409.2 MB）、全池最新日 **< 2 s**（实测 0.0244 s）。

**口径约束**：前复权 qfq，复权基准为取数当日（`trade_data/meta.json` 原文）；`vol` 单位是「手」，不切 Wind（meta 原文 `vol_unit`）；`etf` 与 `index` 同样是前复权/原始值，与 `daily` 同一口径。

**口径约束**：前复权 qfq，复权基准为取数当日（`trade_data/meta.json` 原文）；`vol` 单位是「手」，不切 Wind（meta 原文 `vol_unit`）。

### 2.2 `account` — 账户

```sql
-- 账户表：三个交易员各一个账户，本金固定 20 万，现金为当前可用额。
-- 创建/更新时间：2026-12-04；账户数恒为 3，不做增删。
CREATE TABLE IF NOT EXISTS account (
    id                 TEXT PRIMARY KEY,   -- 账户标识：'rightlong' / 'leftlong' / 'right'（见 Q-20 豁免说明）
    trader             TEXT    NOT NULL,   -- 交易员中文名，如 '右侧长期持有交易员'
    principal_cents    INTEGER NOT NULL,   -- 本金，单位：分，恒为 20000000（即 20 万元）
    cash_cents         INTEGER NOT NULL,   -- 当前可用现金，单位：分
    created_at         TEXT    NOT NULL,   -- 建账时刻，UTC，格式 'YYYY-MM-DD HH:MM:SS'
    updated_at         TEXT    NOT NULL    -- 最后更新时刻，UTC，同上格式
);
```

**金额为什么必须存分**【实测】：`复盘简报_最新.md` 里的总资产是 `205,173.27` / `179,620.75` / `584,794.02`，都是两位小数。用 `REAL` 存 `0.1 + 0.2` 会得到 `0.30000000000000004`，四等式 `总资产 = 现金 + 持仓市值` 就永远对不平；用整数分做加总，等式是**精确相等**而不是「容差内相等」。这是规范 3.2-11 的直接后果，也顺手解决了原来方案里「等式容差设多少」这个说不清的问题。

**三条账户的初值**【实测 `复盘简报_最新.md` 12-04 团队合计 584,794.02 = 现金 210,077.02 + 市值 374,717.00，总盈亏 −15,205.98 对 60 万】：

| id | trader | principal_cents | 12-04 总资产（元） | 12-04 现金（元） |
|---|---|---:|---:|---:|
| `rightlong` | 右侧长期持有交易员 | 20000000 | **205,173.27** | 9,265.27 |
| `leftlong` | 左侧长期持有交易员 | 20000000 | **179,620.75** | 811.75 |
| `right` | 右侧交易员 | 20000000 | **200,000.00** | 200,000.00 |

写入语句（幂等，重放时不覆盖已变化的现金）：

```sql
-- 三个账户初值：本金各 20 万元（20000000 分）；现金初值取重放起点日的前一日
INSERT OR IGNORE INTO account
    (id, trader, principal_cents, cash_cents, created_at, updated_at)
VALUES
    ('rightlong', '右侧长期持有交易员', 20000000, 20000000, :now_utc, :now_utc),
    ('leftlong',  '左侧长期持有交易员', 20000000, 20000000, :now_utc, :now_utc),
    ('right',     '右侧交易员',         20000000, 20000000, :now_utc, :now_utc);
```

> 重放验收时必须能复现这三个数（`plan.md` 一期验收②）。注意 `plan.md` 若引用的是 2026-12-03 的 204,254.27/187,867.75/200,000.00，属需求 §9.1 的历史基准，两者都对——**差别只是日期，验收时必须写明「按哪个交易日」**。

### 2.3 `trade` — 成交流水（只追加，不改不删）

```sql
-- 成交流水表：一笔成交一行，只追加，永不 UPDATE / DELETE。
-- 创建/更新时间：2026-12-04；重放 2026-10-17 起全部成交，逐笔落库。
CREATE TABLE IF NOT EXISTS trade (
    id                    INTEGER PRIMARY KEY,   -- 自增主键
    account_id            TEXT    NOT NULL,      -- 所属账户，引用 account.id
    code                  TEXT    NOT NULL,      -- 证券代码，6 位数字
    name                  TEXT    NOT NULL,      -- 成交时证券简称（按当日快照重算，非 universe 冻结名）
    side                  TEXT    NOT NULL,      -- 买卖方向，取值仅 '买入' / '卖出'
    qty                   INTEGER NOT NULL,      -- 成交数量，单位：股，必须为正整数
    price_raw_cents       INTEGER NOT NULL,      -- 计划成交价，未扣费，单位：分。含费金额看 cost_total_cents / net_proceeds_cents；tests/fixtures/seed_20261204.sql 的本列是含费单价占位（买入 ROUND_HALF_UP(cost_total/qty)、卖出 ROUND_HALF_UP(net/qty)），不得作原始成交价判据
    cost_total_cents      INTEGER,               -- 买入总支出 = 成交额×(1+0.0003)，单位：分；卖出时留空
    net_proceeds_cents    INTEGER,               -- 卖出净得 = 成交额×(1-0.0003-0.0005)，单位：分；买入时留空
    fee_cents             INTEGER NOT NULL,      -- 手续费，单位：分，万三双边
    tax_cents             INTEGER NOT NULL,      -- 印花税，单位：分，卖出单边 0.05%，买入填 0
    trade_date            TEXT    NOT NULL,      -- 成交日，日期型，格式 'YYYY-MM-DD'
    op_type               TEXT    NOT NULL,      -- 操作类型，取值仅 '买入' / '止盈' / '止损'；ST强制清仓与逻辑失效清仓一律记 '止损'（Q-27 拍板，2026-12-07）
    reason                TEXT    NOT NULL,      -- 成交理由，自由中文文本，简报会原样引用
    close_reason          TEXT,                  -- 清仓原因枚举，仅卖出填；买入填 NULL；5 项见下方 ck_trade_close_reason（Q-36 拍板，2026-12-07）
    created_at            TEXT    NOT NULL,      -- 行创建时刻，UTC，格式 'YYYY-MM-DD HH:MM:SS'
    updated_at            TEXT    NOT NULL,      -- 行最后更新时刻，UTC，同上格式
    CONSTRAINT ck_trade_side    CHECK (side    IN ('买入', '卖出')),
    CONSTRAINT ck_trade_op_type CHECK (op_type IN ('买入', '止盈', '止损')),
    CONSTRAINT ck_trade_close_reason CHECK (
        close_reason IS NULL
        OR close_reason IN ('主动止损', '吊灯离场', 'ST强制', '退市强制', '逻辑失效')
    ),
    CONSTRAINT ck_trade_qty     CHECK (qty > 0),
    CONSTRAINT fk_trade_account FOREIGN KEY (account_id) REFERENCES account(id)
);
-- 按账户+日期取流水（报账、四等式都要）；字段顺序与查询条件顺序一致
CREATE INDEX IF NOT EXISTS idx_trade_account_id_trade_date ON trade(account_id, trade_date);
-- 禁买期查询：某代码最近的止损离场日
CREATE INDEX IF NOT EXISTS idx_trade_code_trade_date ON trade(code, trade_date);
```

**`op_type` 三值的不对称是故意的**：买入不再细分，卖出必须区分止盈与止损，因为**丙·禁买期只对「止损」生效**（需求 §4.3）。这个区分是唯一能让禁买期自动判定的依据，不能合并。

**Q-27 拍板后（用户 2026-12-07）：三值不变，但「止损」是四类离场的并集**——正常止损、吊灯离场（Q-37）、ST/退市强制清仓、逻辑失效清仓**一律记 `'止损'`**。后果两条：

1. **四类都进 5 个交易日禁买期**（丙只认 `op_type='止损'`，见 `contracts/trader-contracts.md` §2.4），这是拍板明确接受的。
2. **`op_type` 本身仍无法区分是哪一类清仓**，报告、复盘、验收**一律不得从 `op_type` 反推原因**——原因改由下面的 `close_reason` 承载。

**Q-36 拍板后（用户 2026-12-07）：原因改由受约束的 `close_reason` 枚举承载，Q-27 的已知信息损失消除。**

- 列定义（本表 DDL 内 `:175` 行，紧跟 `reason` 之后）：`close_reason TEXT`，**卖出填、买入填 NULL**。
- 约束 `ck_trade_close_reason`（与 `ck_trade_op_type` 同级）：`close_reason IS NULL OR close_reason IN ('主动止损', '吊灯离场', 'ST强制', '退市强制', '逻辑失效')`，**共 5 项**。
- 五项的含义与写入时机：`主动止损`（甲-止损价线 3 日确认、乙-5% 线）／`吊灯离场`（甲-吊灯线 3 日确认，Q-37 归止损）／`ST强制`（持仓股被 ST 强制清仓）／`退市强制`（退市整理或退市）／`逻辑失效`（右长三道止盈③基本面恶化、行业逻辑破坏、估值锚失效，盘面触及即走）。**五项对应的 `op_type` 全部是 `'止损'`，全部进禁买期。**
- **真正的止盈不填 `close_reason`，留 NULL**（右长估值兑现减仓、右长趋势透支降档、右交移动止盈），对应 `op_type='止盈'`，不进禁买期。日后若要细分止盈原因，另立需求。
- **⚠️ 5 项待用户确认**：用户 Q-36 拍板时给的枚举原型只有 4 项（`主动止损` / `ST强制` / `退市强制` / `逻辑失效`），第 5 项「吊灯离场」是开发经理基于 Q-37 提的实现建议（吊灯的 `op_type` 是 `'止损'`，若不单列会与「主动止损」混在一起，复盘无法区分「被 5% 线扫出」与「浮盈回撤被棘轮锁走」，两者策略含义相反）。**若用户只要 4 项，把「吊灯离场」并回「主动止损」即可，程序侧只改 `models.py` 枚举常量与 CHECK 一处。**
- **迁移编号 `006`**（`005` 已被 W44 颈线价 `holding.neckline_cents` 占用）：`stockgroup/data/migrations/006_给成交加清仓原因.sql`。写法已实测确定——SQLite 3.53.1 的 `ALTER TABLE ... ADD COLUMN ... CHECK (...)` **可直接带 CHECK 且真实生效**（实测 NULL 通过、`'吊灯离场'` 通过、`'主动止损2'` 与 `''` 均 `IntegrityError`），**故只需一条 `ALTER TABLE trade ADD COLUMN close_reason TEXT CHECK (...)`，不建新表、不拷数据**。存量行的新列为 NULL，满足 CHECK 的 `IS NULL` 分支，不违约。
- **本条 DDL 与将来 `006` 的对应关系（2026-12-07 W45 实测，勿按「逐字一致」要求 `006`）**：**列名 `close_reason`、类型 `TEXT`、CHECK 的 5 个字面值与顺序**必须一致；但**约束的书写形态必然不同**——本节的 `CREATE TABLE` 用的是**命名表级约束** `CONSTRAINT ck_trade_close_reason CHECK (...)`，而 `ALTER TABLE ... ADD COLUMN` **不能**带表级命名约束（实测 `ALTER TABLE t ADD COLUMN close_reason TEXT, CONSTRAINT ck_x CHECK (...)` → `OperationalError: near ",": syntax error`），只能写成**列级内联 CHECK**：`ALTER TABLE trade ADD COLUMN close_reason TEXT CHECK (close_reason IS NULL OR close_reason IN ('主动止损','吊灯离场','ST强制','退市强制','逻辑失效'))`（实测通过，NULL/`'吊灯离场'` 通过、`'主动止损2'` 与 `''` 均 `IntegrityError`）。**故 `006` 落地后库里该约束无名字**，比对时以 `PRAGMA table_info(trade)` 的列名+类型、以及 `sqlite_master.sql` 里的 CHECK 文本为准，不要按约束名断言。这是**文档与迁移的唯一允许差异**，已在此写明，验收时不得据此判为不一致。

**`close_reason` 与 `op_type` 的分工（硬约束）**：
- **丙·禁买期判定只看 `op_type='止损'`，不看 `close_reason`**（`stockgroup/traders/base.py:265-269` 的 SQL 只有 `op_type = ?`）。给 `close_reason` 加值不会改变禁买期行为。
- `close_reason` 只用于**统计、分组、门禁断言**（如「本月被吊灯扫出几次」）。
- `reason`（自由文本）继续写人读理由，**程序仍不得用 `reason` 做任何判定**；`close_reason` 出现后，`reason` 与它内容重复不违规。
- 判定与写入**不要互串**：不许用 `close_reason` 反推 `op_type`，也不许用 `op_type` 反推 `close_reason`（`'止损'` 对应四项）。

**为什么不加第四值 `op_type`**：`ck_trade_op_type` 是 CHECK 约束（`stockgroup/data/migrations/003_建成交与持仓表.sql:43`、`stockgroup/account/models.py:35`），加值要改迁移与模型，且会让「卖出扣不扣禁买期」的判定从一处 `op_type='止损'` 变成一个集合判断，反而更容易漏。Q-36 拍板选择**另开 `close_reason` 列**而不是扩 `op_type` 枚举——这样禁买期判定代码一行不改。

**`fee_cents` 与 `tax_cents` 拆两列而不是一列总费用**：简报要分别披露佣金与印花税，且四等式里卖出净得的扣减项是两项相加，拆开后能让「卖出净得 = 成交额 − fee − tax」这条等式独立成立。

### 2.4 `ratchet` — 吊灯线棘轮

```sql
-- 吊灯线棘轮表：记录每只持仓自买入以来的峰值收盘与吊灯线，只上不下。
-- 创建/更新时间：2026-12-04；持仓变动时随行增删，峰谷历史不删。
CREATE TABLE IF NOT EXISTS ratchet (
    id                 INTEGER PRIMARY KEY,   -- 自增主键
    code               TEXT    NOT NULL,      -- 证券代码，6 位数字
    account_id         TEXT    NOT NULL,      -- 所属账户，引用 account.id
    peak_close_cents   INTEGER NOT NULL,      -- 买入日以来最高收盘价，单位：分
    peak_date          TEXT    NOT NULL,      -- 该峰值所属交易日，日期型 'YYYY-MM-DD'
    chandelier_cents   INTEGER NOT NULL,      -- 吊灯线 = peak_close - 3×ATR14，单位：分
    created_at         TEXT    NOT NULL,      -- 行创建时刻，UTC，'YYYY-MM-DD HH:MM:SS'
    updated_at         TEXT    NOT NULL,      -- 行最后更新时刻，UTC，同上格式
    CONSTRAINT fk_ratchet_account FOREIGN KEY (account_id) REFERENCES account(id)
);
-- 一个账户一只票只有一条棘轮记录；合并写入靠它
CREATE UNIQUE INDEX IF NOT EXISTS uk_ratchet_code_account_id ON ratchet(code, account_id);
```

**更新规则（唯一合法写法）**：

```sql
-- 只在创出更高峰时更新；未创新高绝不下移，这是棘轮的定义
UPDATE ratchet
   SET peak_close_cents = :peak_cents,
       chandelier_cents = :chand_cents,
       peak_date        = :peak_date,
       updated_at       = :now_utc
 WHERE code = :code
   AND account_id = :acct
   AND peak_close_cents < :peak_cents;   -- 不加这个条件，棘轮就会被下移，等于没有棘轮
```

**为什么必须持久化**【实测】：12-03 裸算 101.9755 / 41.6386 / 8.7202 **全部低于**棘轮值 102.2054 / 41.5987 / 8.7660。裸算退化的原因是「每天重算 ATR 会随复权基准变化」，持久化后历史值封存。

**`live` 判定**：`chandelier_cents > cost_px_cents`（含费成本）时才算有效防线，否则该线不参与 `max()`。这是右长脚本 `acct_20261204.py` 的真实逻辑，不是推测。

### 2.5 `stopcount` — 连续跌破计数

```sql
-- 连续跌破计数表：止损价/颈线/吊灯三条线各自独立计数，收回即归零。
-- 创建/更新时间：2026-12-04；每条持仓固定三行（三条线）。
CREATE TABLE IF NOT EXISTS stopcount (
    id                 INTEGER PRIMARY KEY,   -- 自增主键
    code               TEXT    NOT NULL,      -- 证券代码，6 位数字
    account_id         TEXT    NOT NULL,      -- 所属账户，引用 account.id
    line_type          TEXT    NOT NULL,      -- 防线类型，取值仅 '止损价' / '颈线' / '吊灯'
    below_days         INTEGER NOT NULL,      -- 连续收盘严格小于该线的交易日数，0 表示未破
    last_date          TEXT    NOT NULL,      -- 最后一次判定日，日期型 'YYYY-MM-DD'
    created_at         TEXT    NOT NULL,      -- 行创建时刻，UTC，'YYYY-MM-DD HH:MM:SS'
    updated_at         TEXT    NOT NULL,      -- 行最后更新时刻，UTC，同上格式
    CONSTRAINT ck_stopcount_line_type CHECK (line_type IN ('止损价', '颈线', '吊灯')),
    CONSTRAINT ck_stopcount_below     CHECK (below_days >= 0),
    CONSTRAINT fk_stopcount_account   FOREIGN KEY (account_id) REFERENCES account(id)
);
-- 一个账户一只票的每条线只有一行计数器
CREATE UNIQUE INDEX IF NOT EXISTS uk_stopcount_code_account_id_line_type
    ON stopcount(code, account_id, line_type);
```

**三条线独立计数、收回即归零**（需求 §4.3 甲）：止损价与颈线各自计数，不能合并成「有效防线」一个计数器——否则「止损价破 2 日、颈线破 1 日」的合并计数会误判成 3 日。吊灯线与甲同口径（2026-11-17 拍板）。

### 2.6 `holding` — 持仓（由成交流水推导，不独立维护余额）

```sql
-- 持仓表：成交流水的物化结果，每次成交后在同一事务内重算覆写，禁止手改。
-- 创建/更新时间：2026-12-04；当前右长 3 只、左长 2 只、右交 0 只（以 12-04 简报为准）。
CREATE TABLE IF NOT EXISTS holding (
    id              INTEGER PRIMARY KEY,   -- 自增主键
    code            TEXT    NOT NULL,      -- 证券代码，6 位数字
    account_id      TEXT    NOT NULL,      -- 所属账户，引用 account.id
    name            TEXT    NOT NULL,      -- 证券简称，按当日快照重算
    qty             INTEGER NOT NULL,      -- 持仓股数
    cost_total_cents INTEGER NOT NULL,     -- 建仓总支出（含费），单位：分
    cost_px_cents   INTEGER NOT NULL,      -- 含费成本价 = cost_total_cents / qty，单位：分
    stop_price_cents INTEGER NOT NULL,     -- 止损价 = 买入日 close - 2×ATR14，单位：分
    neckline_cents  INTEGER NOT NULL DEFAULT 0, -- 形态颈线价（分）；0 表示无形态、该线不参与甲判定计数
    buy_date        TEXT    NOT NULL,      -- 买入日，日期型 'YYYY-MM-DD'，用于 T+1 与禁买期
    created_at      TEXT    NOT NULL,      -- 行创建时刻，UTC，'YYYY-MM-DD HH:MM:SS'
    updated_at      TEXT    NOT NULL,      -- 行最后更新时刻，UTC，同上格式
    CONSTRAINT ck_holding_qty CHECK (qty > 0),
    CONSTRAINT fk_holding_account FOREIGN KEY (account_id) REFERENCES account(id)
);
-- 一个账户一只票只允许一条持仓
CREATE UNIQUE INDEX IF NOT EXISTS uk_holding_code_account_id ON holding(code, account_id);
```

**`neckline_cents` 是 2026-12-07 由 `005_给持仓加颈线价.sql` 补的**（原 `holding` 只有 11 列、没有颈线承接字段，导致甲判定的第二条线恒被跳过）。三点必须写明：

1. **它是落库量，不是派生量**：与本节顶部「派生量一律按需重算、不落库」不冲突——`cost_px_cents`、`hard_stop_line_cents()` 这类能从已有列算出来的才是派生量；颈线由**选股阶段**算出（`traders/right.py` 的 `Candidate.structure_cents`），买入之后无法从持仓表任何一列反推，所以必须存。
2. **上表里的位置是逻辑顺序，物理顺序在末列**：SQLite 的 `ALTER TABLE ... ADD COLUMN` 只能追加到末尾，实测 `cid=11`（证据见 `docs/架构/_回执_20261207_W44.md` §4）。DDL 里排在 `stop_price_cents` 之后是为了可读性，与 `buy_date` 等「止损相关列」放一起；**没有任何代码按列序号取值**（全仓无 `SELECT * FROM holding`，`cli/schema.py:_verify_schema` 只做「期望列是否缺失」的成员判断、不比顺序）。
3. **`0` 表示「无形态」**：`traders/rules.py:neckline_cents()` 返回 0，`traders/base.py` 的 `if limit <= 0: continue` 据此跳过该线，**不参与甲判定计数**。这与「颈线价恰好为 0」不可混——真实颈线价是正的，0 只作哨兵值。

**为什么 `holding` 可以存余额**：它是 `trade` 的物化视图，每次成交后在同一事务内重算并覆写，任何人不得手改。加一条测试：`holding.qty` 必须等于 `SUM(买入 qty) − SUM(卖出 qty)`。

### 2.7 `caliber` — 口径版本表

```sql
-- 口径版本表：每次口径变更一行，供 caliber-diff 判定两日是否可比。
-- 创建/更新时间：2026-12-05；首批六行口径变更见下方表格，第四条迁移脚本以 INSERT OR IGNORE 落库。
CREATE TABLE IF NOT EXISTS caliber (
    id                 INTEGER PRIMARY KEY,   -- 自增主键
    effective_date     TEXT    NOT NULL,      -- 该口径生效日，日期型 'YYYY-MM-DD'
    item               TEXT    NOT NULL,      -- 口径项，小写蛇形，如 'm1_20d_source'、'snapshot_price_cols'
    value              TEXT    NOT NULL,      -- 取值，如 'wind_primary_east_fallback'
    reason             TEXT    NOT NULL,      -- 为什么改，会进简报第六节
    affected_count     INTEGER,               -- 影响只数；无法量化时留空
    created_at         TEXT    NOT NULL,      -- 行创建时刻，UTC，'YYYY-MM-DD HH:MM:SS'
    updated_at         TEXT    NOT NULL,      -- 行最后更新时刻，UTC，同上格式
    CONSTRAINT ck_caliber_count CHECK (affected_count IS NULL OR affected_count >= 0)
);
-- 同一生效日同一口径项只允许一行；改口径是新增行不是改旧行
CREATE UNIQUE INDEX IF NOT EXISTS uk_caliber_effective_date_item ON caliber(effective_date, item);
```

**为什么要有这张表**：需求 §7 的真实漂移是 11-30 A27 → 12-01 A18 → 12-02 A16 → 12-03 A14，四天四个口径。这张表让 `caliber-diff d1 d2` 能机器判定「可比 / 不可比」，而不是靠人记。

**首个迁移脚本必须写入的六行**（用户 2026-12-05 拍板的口径变更，依据 `docs/决策/拍板记录_20261205_需求待确认项.md` §六；`004_建口径表.sql` 末尾以 `INSERT OR IGNORE` 落库，重复执行不报错；另外还有 4 行历史漂移必填，见本小节末，合计 **10 行**）：

| `effective_date` | `item` | `value` | `reason` | 来源 |
|---|---|---|---|---|
| `2026-12-04` | `snapshot_price_cols` | `wind_first_5cols_tencent_rest` | 快照五列纯价格自 2026-12-04 起改由 Wind 首发、腾讯兜底，其余列仍同源腾讯 | 需求文档乙 §八；`snapshot_20261204.meta.json` 与 `snapshot_20261202/03.meta.json` 对比实测 |
| `2026-12-05` | `leftlong_time_stop` | `manual_8_4_only` | 左长时间止损以手册 8.4（12 个月亏损减半 / 15 个月清仓）为准，60 日规则停用 | 拍板记录 Q-06 |
| `2026-12-05` | `wechat_final_writer` | `program_report_wechat` | 微信版改由 `report/wechat.py` 直接出终稿，不再经 IM助理 撰写 / Chief 审核 / 人工传指纹 | 拍板记录 Q-07 |
| `2026-12-05` | `pct_watchlist_cap` | `hard_40_read_actual_from_meta` | 上限 40 为硬阈值，实际只数从 meta 读取记录，不硬编码 32 | 拍板记录 Q-08 |
| `2026-12-05` | `valuation_table_set` | `three_tables_validated` | 估值三套表全纳入契约校验，整列为空强制进 gaps | 拍板记录 Q-09 |
| `2026-12-05` | `migration_segment_policy` | `segments_ABC_sparse_tail` | 全量迁按 A/B/C/C− 四段口径，截面统计强制 `trade_date >= '2024-04-17'` | 拍板记录 Q-25 |

**2026-12-25 另增一行**（由 `017_新增快照口径行.sql` 落库；旧行 `2026-12-04 wind_first_5cols_tencent_rest` 保留不动，改口径一律新增行）：

| `effective_date` | `item` | `value` | `reason` | 来源 |
|---|---|---|---|---|
| `2026-12-25` | `snapshot_price_cols` | `archive_first_8cols_wind5_fallback` | 快照八列（`name`+`last/prev_close/open/high/low/vol/amplitude`）自 2026-12-25 起改由当日归档优先，缺归档时 Wind 五价首发、逐字段退腾讯 | W4-b 归档优先落地；`contracts/hubbuild_snapshot.md`（2026-12-25 新建）；迁移 `017` |

**`caliber-diff` 的判定规则（三条硬约束，禁止只写不判）**：
1. 两日的 `item` 集合不同，或同名 `item` 的 `value` 不同 → 该 `item` 标 `NOT COMPARABLE`，退出码 **2**。
2. **2026-12-05 的 60 日时间止损变更**：`effective_date` 早于它的历史按当时口径判、晚于它的按新口径判，**跨变更日不做比较，不得据此判 FAIL**（这是开发经理明确划的边界，不许扩大解释成「历史数据要按新口径重算」）。
3. **2026-12-04 的快照五列换源**：跨该日不得直接比价格列与换手率 / 量比（价格与量能不同源），只能各自比自身批次内的一致性。

**另须补的四行历史漂移**（**不是** 2026-12-05 拍板项，是需求 §7 表格里「已经真实发生过」的 M1 口径漂移，供 `caliber-diff` 有真东西可比；需求 §7 原文四天四个 A 档只数、**没有一天能和另一天直接比**）：

| `effective_date` | `item` | `value` | `reason` | 来源 |
|---|---|---|---|---|
| `2026-11-30` | `m1_20d_source` | `east_full` | 东财 20 日完整口径，A 档 27 只（基准日） | 需求 §7 第 516～521 行 |
| `2026-12-01` | `m1_20d_source` | `east_degraded_1497` | 东财 20 日有值 1,497/33.85%，A 档降至 18 只（降级日） | 需求 §7 第 519 行 |
| `2026-12-02` | `m1_20d_source` | `east_degraded_1108` | 东财 20 日仅 1,108/24.1%，A 档降至 16 只（严重降级） | 需求 §7 第 520 行 |
| `2026-12-03` | `m1_20d_source` | `wind_primary_east_fallback` | 换源日，A 档 14 只；12-02 的 16 只中仅 2 只留存、新进 12 只 | 需求 §7 第 521～523 行；拍板记录 Q-05 定为长期口径 |

> ⚠️ **`uk_caliber_effective_date_item` 与这四行的冲突**：四行都叫 `m1_20d_source` 但 `effective_date` 不同，唯一键 `(effective_date, item)` **不冲突**，可以共存。`caliber-diff d1 d2` 取「`effective_date <= 该日` 的最新一行」作为该日的有效口径——这条取值规则必须在实现里显式写，不能依赖「表里只有一行」的假设。
>
> ⚠️ **命名统一**：`item` 取值一律小写蛇形（规范 1.6），故历史漂移用 `m1_20d_source`；上表六行里的 `snapshot_price_cols` 等同理。**不许同时存在 `M1_20d_source` 与 `m1_20d_source` 两个 key**——12-03 那次「同一判据两种写法」就是这么出的错。

### 2.8 迁移脚本清单

规范 3.1-5 要求「迁移脚本名 `<序号>_<中文短名>.sql`，序号连续不跳号」。本方案**十七个**文件（`001`~`017`），序号从 001 起连排。其中 `001`~`006` 是行情层与账户层，`007`~`014` 是派生层（`data_hub` 入库，W139 于 2026-12-10 定稿，详见 §2.9），`015`~`016` 是资金曲线（账户层扩展，W121 建表、W279 重建为规范八列），`017` 是口径账扩展（2026-12-25 新增一行快照取数口径，见 §2.7）：

**⚠️ 路径前缀必须看清**：迁移脚本在**包内** `stockgroup/data/migrations/`，不是仓库根的 `data/migrations/`。仓库根的 `data/` 是运行期产物目录（`stockgroup.db`、`outputs/`），**不进 git**；包内 `stockgroup/data/` 是源码目录，**进 git**。两者同名不同物，`tools/check_sql.py` 默认扫包内路径、同时兼容根路径以免放错漏检。

| 序号 | 文件（仓库根相对） | 建了什么 | 可重复执行 |
|---:|---|---|---|
| 001 | `stockgroup/data/migrations/001_建行情表.sql` | `bar` + `uk_bar_kind_code_trade_date` + `idx_bar_trade_date` | 是（`IF NOT EXISTS`） |
| 002 | `stockgroup/data/migrations/002_建账户表.sql` | `account` + 三条初值 `INSERT OR IGNORE` | 是 |
| 003 | `stockgroup/data/migrations/003_建成交与持仓表.sql` | `trade` + `holding` + `ratchet` + `stopcount` + 五个索引 | 是 |
| 004 | `stockgroup/data/migrations/004_建口径表.sql` | `caliber` + 唯一索引 + **10 行 `INSERT OR IGNORE` 初值**（6 行 2026-12-05 拍板项 + 4 行历史 M1 漂移） | 是 |
| 005 | `stockgroup/data/migrations/005_给持仓加颈线价.sql` | `holding` 加一列 `neckline_cents INTEGER NOT NULL DEFAULT 0`（形态颈线价，0=无形态） | **否**（`ALTER TABLE ADD COLUMN` 在 SQLite 不支持 `IF NOT EXISTS`，靠执行器按 `schema_version` 版本号跳过已执行文件保证不重复） |
| 006 | `stockgroup/data/migrations/006_给成交加清仓原因.sql` | `trade` 加一列 `close_reason TEXT`（清仓原因枚举，5 项，见 §2.3；Q-36 拍板）**+ `CHECK` 约束** | **否**（同上，`ALTER TABLE ADD COLUMN` 靠执行器跳过；本机 SQLite 3.53.1 的 `ADD COLUMN` 带 `CHECK` 实测真实生效，无需重建表） |
| 007 | `stockgroup/data/migrations/007_建标的池与快照表.sql` | `universe` + `tradable_pool` + `snapshot` + `snapshot_etf` + 各 2 条索引（§2.9.2） | 是（`IF NOT EXISTS`；灌库靠 `uk_*_as_of_code` 做 UPSERT） |
| 008 | `stockgroup/data/migrations/008_建资金流与行情索引表.sql` | `moneyflow` + `price_index` + 各 2 条索引（§2.9.3） | 是 |
| 009 | `stockgroup/data/migrations/009_建估值表.sql` | `valuation` + `valuation_percentile` + `valuation_watchlist` + 5 条索引（§2.9.4） | 是 |
| 010 | `stockgroup/data/migrations/010_建财务指标与基础资料表.sql` | `financial_indicator` + `f10` + `f10_board` + 5 条索引（§2.9.5） | 是 |
| 011 | `stockgroup/data/migrations/011_建财务报表表.sql` | `financial_statement_balance` + `_balance_fin` + `_cashflow` + `_income` + 4 条唯一索引（§2.9.6） | 是 |
| 012 | `stockgroup/data/migrations/012_建财务派生表.sql` | `financial_derived` + `financial_working_capital` + 3 条索引（§2.9.6） | 是 |
| 013 | `stockgroup/data/migrations/013_建事件与政策表.sql` | `event_lhb` + `event_block` + `event_audit` + `event_bank` + `event_connect` + `policy` + 7 条索引（§2.9.7） | 是 |
| 014 | `stockgroup/data/migrations/014_建缺口表.sql` | `ingest_gap` + 2 条索引 + 2 条 `CHECK`（三值 `missing_reason`，§2.9.8） | 是（写缺口按 `uk_ingest_gap_as_of_dataset` 覆盖，不累加） |
| 015 | `stockgroup/data/migrations/015_建资金曲线表.sql` | `equity_curve`（三账户逐日净值快照，五列：`account_id`/`trade_date`/`cash_cents`/`market_value_cents`/`total_asset_cents`）+ 复合主键 `pk_equity_curve (account_id, trade_date)` + `fk_equity_curve_account` | 是（`CREATE TABLE IF NOT EXISTS`；同账户同日写快照按主键 UPSERT **覆盖**，不累加） |
| 016 | `stockgroup/data/migrations/016_重建资金曲线表.sql` | **重建** `equity_curve` 为八列：新增 `id INTEGER PRIMARY KEY`、`created_at`、`updated_at`（规范 1.6 必备三件套，`docs/规范/代码编写规范_20261204.md:104`/`:123`/`:132`），账户+交易日唯一性改由 `uk_equity_curve_account_trade_date UNIQUE (account_id, trade_date)` 承担，保留 `fk_equity_curve_account`；旧表五列 `INSERT … SELECT` 搬迁 → `DROP` → `RENAME`，末尾另有一条 `CREATE TABLE IF NOT EXISTS equity_curve`（no-op，仅供 `cli/schema.py` 静态解析取八列期望值） | **否**（不可重跑，依赖 `db.apply_migrations` 的 `schema_version` 登记跳过，G-05 `docs/规范/团队协作规范_20261207.md:220`。**已于 2026-12-20 10:34（`schema_version.applied_at` 记 `2026-12-20 02:34:11` UTC）在真库执行**，随提交 `ffcdf5c` 合入；2026-12-20 10:50 实测 `schema_version=16`、用户表 34 张、`equity_curve` 八列且 **0 行**，`account 3 / trade 25 / holding 5 / ratchet 5 / stopcount 15 / bar 2,908,096` 行数均未变） |
| 017 | `stockgroup/data/migrations/017_新增快照口径行.sql` | `caliber` 新增一行（`INSERT OR IGNORE`）：`('2026-12-25','snapshot_price_cols','archive_first_8cols_wind5_fallback')`，`affected_count=4606`；旧行 `2026-12-04 wind_first_5cols_tencent_rest` 不动（改口径一律新增行，见 §2.7） | 是（`INSERT OR IGNORE` 靠 `uk_caliber_effective_date_item` 去重） |

> **006 尚未创建**（截至 2026-12-07 21:09 实测，`ls stockgroup/data/migrations/` 只有 `001`~`005`）。本行是**契约先行登记**，后端开发工程师实现时按以下三点对齐 §2.3：列名 `close_reason`、类型 `TEXT`、CHECK 措辞 `close_reason IS NULL OR close_reason IN ('主动止损','吊灯离场','ST强制','退市强制','逻辑失效')`。**注意书写形态**：`006` 只能用**列级内联 CHECK**（`ALTER TABLE trade ADD COLUMN close_reason TEXT CHECK (...)`），不能照抄 §2.3 `CREATE TABLE` 里的 `CONSTRAINT ck_trade_close_reason CHECK (...)` 表级命名约束——后者在 `ALTER` 里是语法错误（实测 `near ",": syntax error`）。**允许的差异只有「约束有没有名字」，列名/类型/5 项字面量必须完全一致。** **4 项 vs 5 项待用户确认，见 §2.3。**

> **005 为什么不写成幂等**：001~004 都是 `CREATE TABLE IF NOT EXISTS` / `INSERT OR IGNORE`，重跑无害；005 是 `ALTER TABLE ADD COLUMN`，SQLite 没有 `ADD COLUMN IF NOT EXISTS` 语法，重跑必然报 `duplicate column name`。**因此它依赖执行器的一次性保证**——`stockgroup/data/db.py:227` 起按文件名排序遍历、`:233-237` 先查 `schema_version` 表有没有该 `version`，有则 `continue` 跳过整个文件。这不是新机制，是读取现有机制；执行逻辑一行没改。

**执行器契约**：`stockgroup/data/migrations/run.py` 按文件名排序逐个执行，每个文件包在**一个 `BEGIN IMMEDIATE` 事务**里（规范 3.1-2），失败即整文件回滚并抛 `MigrationError`。已执行记录写在 `schema_version` 表（`version INTEGER PRIMARY KEY`、`file_name TEXT`、`applied_at TEXT`），重复执行同一文件时按 `version` 跳过。

### 2.9 派生层表结构（`data_hub` 入库）

> **本节由 W139 于 2026-12-10 定稿**，填的是 `contracts/cli-contracts.md:1012`「凡标注『待实现时定稿』的，实现前必须先回来改本节」这条规矩留下的空。此前 §二 只有 7 张行情层/账户层表，`data_hub` 的派生层**零表**，而 `cli-contracts.md:140` 已经拿 `valuation_percentile` 的 `COUNT(DISTINCT as_of)=8` 当验收锚点——锚点指向一张不存在的表，这是契约断裂，不是笔误。

#### 2.9.0 五条设计原则（先读，否则会以为表长得啰嗦）

| # | 原则 | 依据 / 代价 |
|---:|---|---|
| 1 | **一数据集一表**，表名取 `cli-contracts.md` 已用的英文名，不取磁盘中文目录名 | 磁盘目录是 `标的池/`、`收盘快照/`、`资金流/`、`估值/`、`财务/indicators`、`基础资料/`、`行情索引/`、`事件/`、`政策/`；表名用英文才符合规范 1.6「小写蛇形单数」。映射表见 §2.9.1 |
| 2 | **分区键统一叫 `as_of`**（`TEXT`，`YYYY-MM-DD`），值取**文件名里的日期**，不取 CSV 行内的 `as_of_date` 列 | 实测 `pct_local_20261208/09/10.csv` 三份的行内 `as_of_date` **全是 `2026-11-23`**，与文件名不符（详见 §2.9.9）。行内列原样入库、只作数据源标注，不作分区键 |
| 3 | **每表都带 `id INTEGER PRIMARY KEY` + `created_at` + `updated_at`** | 规范 1.6 必备字段。`bar` 已按此建，派生层同规格 |
| 4 | **金额存整数分（`_cents`），比率保留 `REAL`** | 规范 1.6「金额字段存 INTEGER（分）」「禁止用 REAL 存金额」。比率（PE、PB、换手率、涨跌幅）不是金额，规范 1.6 不管，`money.py` 模块 docstring 亦明写「不处理比率类字段」。**逐列归类见 §2.9.11** |
| 5 | **多值字段建关联表，不存逗号串** | 规范 1.6 明令「禁止用逗号分隔字符串存多值（应建关联表）」。`f10.boards` 是 `\|` 与 `,` 混用的复合串（实测 4,606 只全为 3 段，第三段逗号拆后区间 12 份共 **463,020** 条目，去重入库后 **458,995** 行，差 4,025 为源内重复项），故拆出 `f10_board`，原文另存一列供追溯（§2.9.5） |

#### 2.9.1 数据集 → 表名 → 来源目录映射（逐字对齐磁盘）

磁盘上 `data_hub/` 下是 **10 个一级目录**，其中 `财务/` 还有 3 个子目录、`事件/` 下有 5 个文件前缀。按文件前缀实数是 **17 类**带交易日期的数据集，另有 **6 类**按报告期命名（`财务/statements` 4 类 + `财务/derived` 2 类），合计 **23 类**。下表是全部 23 行的权威映射，**不许按目录名猜表名**：

| # | 磁盘相对路径与前缀 | 表名 | 日期轴 | 区间份数 | 区间行数 | 参与 `days_all_tables` |
|---:|---|---|---|---:|---:|---|
| 1 | `标的池/universe_<d>.csv` | `universe` | 交易日 | 21 | 96,726 | ✅ |
| 2 | `标的池/可交易池_<d>.csv` | `tradable_pool` | 交易日 | 20 | 88,460 | ❌ |
| 3 | `收盘快照/snapshot_<d>.csv` | `snapshot` | 交易日 | 21 | 96,726 | ✅ |
| 4 | `收盘快照/snapshot_etf_<d>.csv` | `snapshot_etf` | 交易日 | 18 | 90 | ❌ |
| 5 | `资金流/moneyflow_<d>.csv` | `moneyflow` | 交易日 | 21 | 96,726 | ✅ |
| 6 | `估值/valuation_<d>.csv` | `valuation` | 交易日 | 19 | 87,514 | ✅ |
| 7 | `估值/pct_local_<d>.csv` | **`valuation_percentile`** | 交易日 | 8 | 36,848 | ✅ |
| 8 | `估值/pct_watchlist_<d>.csv` | `valuation_watchlist` | 交易日 | 18 | 654 | ✅ |
| 9 | `基础资料/f10_<d>.csv` | `f10` + `f10_board` | 交易日 | 12 | 55,272 | ✅ |
| 10 | `行情索引/price_index_<d>.csv` | `price_index` | 交易日 | 21 | 96,726 | ✅ |
| 11 | `财务/indicators/indicators_<d>.csv` | `financial_indicator` | 交易日 | 19 | 87,514 | ✅ |
| 12 | `事件/lhb_<d>.csv` | `event_lhb` | 交易日 | 18 | 1,468 | ✅ |
| 13 | `政策/policy_<d>.csv` | `policy` | 交易日 | 6 | 19 | ✅ |
| 14 | `事件/audit_<d>.csv` | `event_audit` | 交易日 | 19 | 737 | ❌ |
| 15 | `事件/bank_<d>.csv` | `event_bank` | 交易日 | 19 | 798 | ❌ |
| 16 | `事件/block_<d>.csv` | `event_block` | 交易日 | 18 | 1,347 | ❌ |
| 17 | `事件/connect_<d>.csv` | `event_connect` | 交易日 | 19 | 75,576 | ❌ |
| 18 | `财务/statements/balance_<期>.csv` | `financial_statement_balance` | **报告期** | 1 | 6,706 | ❌ |
| 19 | `财务/statements/balance_fin_<期>.csv` | `financial_statement_balance_fin` | **报告期** | 1 | 128 | ❌ |
| 20 | `财务/statements/cashflow_<期>.csv` | `financial_statement_cashflow` | **报告期** | 3 | 16,756 | ❌ |
| 21 | `财务/statements/income_<期>.csv` | `financial_statement_income` | **报告期** | 3 | 16,756 | ❌ |
| 22 | `财务/derived/derived_<期>.csv` | `financial_derived` | **报告期** | 1（含 3 期） | 16,756 | ❌ |
| 23 | `财务/derived/working_capital_<期>.csv` | `financial_working_capital` | **报告期** | 1 | 6,706 | ❌ |

> **`datasets` 短名 vs 表名（两套名字，别混）**：`cli-contracts.md` 命令 4 的 `datasets` 对象键与 stdout 输出行用**短名**（`indicators` / `pct_local` / `pct_watchlist` / `lhb`），入库表名用上表的**长名**（`financial_indicator` / `valuation_percentile` / `valuation_watchlist` / `event_lhb`）。`ingest_gap.dataset` 存**短名**。两套名字的逐行对照见 `cli-contracts.md` 命令 4 的键名表。

**「区间份数/行数」的口径**：区间取 `20261106~20261204` 的 **21 个交易日**（交易日全集由 `universe ∪ snapshot` 的并集实测得出，逐日为 `20261106/09/10/11/12/13/16/17/18/19/20/23/24/25/26/27/30`、`20261201/02/03/04`）。行数按该区间内**实际存在的份**逐份累加，缺失日不补行——这与「不许用后一日回填前一日」是同一条规矩的两面。

> **订正记录（2026-12-11，开发经理自订）**：上表第 13 行 `policy` 的区间行数原写 **32**，实测应为 **19**，已改。错因是数的时候把磁盘上两份**非交易日**文件也算进去了：`policy_20261108.csv`（10 行，周日）与 `policy_20261121.csv`（8 行，周六），`2+10+8+0+2+4+6=32`；按本表声明的 21 交易日口径只取六份，`20261106(2) / 20261124(0) / 20261125(2) / 20261127(4) / 20261130(6) / 20261201(5)` 合计 **19**。复现命令与逐份明细见 `docs/开发/_回执_20261211_W144.md` §4.4 与 §五①。同日对其余 16 行逐份复算：份数与行数**全部相符**（`snapshot` 需排除 `snapshot_etf_*` 才得到 21 份/96,726 行，`snapshot_etf` 单列一行）。

**为什么不把 `days_all_tables` 按 17 类或 23 类算**：`plan.md:239` 与 `cli-contracts.md:140` 已经把 `days_all_tables=5`、`gaps_written=47` 钉成验收锚点，而这两个数**只在 11 类口径下精确成立**（实测：11 类 → 5 天/47 条；13 类 → 8 天/36 条；17 类 → 5 天/60 条）。改口径等于改验收基准，属用户拍板范围，不在本次定稿权限内。故**锁死 11 类**（上表标 ✅ 的 11 行），其余 12 类照建表、照入库、照记缺口，只是**不进 `days_all_tables` 的判定集合**。理由与推荐见 §2.9.12 与回执「未决项」。

#### 2.9.2 标的池与快照（迁移 `007`）

```sql
-- 标的池 universe：全池 4,606 只的身份与风险标记，一日一码一行。
-- 创建时间：2026-12-10；依据 specs/001-stockgroup-pipeline/data-model.md §2.9.2（W139 定稿）。
-- 可重复执行：建表与索引均带 IF NOT EXISTS，灌库靠 uk_universe_as_of_code 做 UPSERT 去重。
-- 容量实测：区间 21 份共 96,726 行；单份恒 4,606 行。
-- 来源：data_hub/标的池/universe_<d>.csv（6 列）。
CREATE TABLE IF NOT EXISTS universe (
    id            INTEGER PRIMARY KEY,
    -- 分区键：交易日，取文件名日期，格式 'YYYY-MM-DD'
    as_of         TEXT    NOT NULL,
    -- 证券代码，6 位数字字符串
    code          TEXT    NOT NULL,
    -- 简称
    name          TEXT    NOT NULL,
    -- 市场，如 '深市' / '沪市'
    market        TEXT    NOT NULL,
    -- 板块，如 '深主板' / '创业板'；涨跌停幅度按它取
    board         TEXT    NOT NULL,
    -- 是否 ST，布尔存 INTEGER，取值只能 0/1
    is_st         INTEGER NOT NULL DEFAULT 0,
    -- 是否退市整理期，布尔存 INTEGER，取值只能 0/1
    is_delist_phase INTEGER NOT NULL DEFAULT 0,
    -- 可交易标记，由 is_st 与 is_delist_phase 现算写入（不读可交易池文件）
    is_tradable   INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL,
    CONSTRAINT ck_universe_is_st CHECK (is_st IN (0, 1)),
    CONSTRAINT ck_universe_is_delist CHECK (is_delist_phase IN (0, 1)),
    CONSTRAINT ck_universe_is_tradable CHECK (is_tradable IN (0, 1))
);

-- 一日一码只允许一行，灌库靠它做 UPSERT 去重
CREATE UNIQUE INDEX IF NOT EXISTS uk_universe_as_of_code ON universe(as_of, code);

-- 按日取全池、按码回看历史都要它
CREATE INDEX IF NOT EXISTS idx_universe_code ON universe(code);

-- 可交易池 tradable_pool：universe 的子集，原样入档不重算。
-- 创建时间：2026-12-10；依据同上 §2.9.2。
-- 来源：data_hub/标的池/可交易池_<d>.csv（7 列）。
-- 注意：本表 st 与 delist_phase 恒为 0（实测 12-10 全部 4,422 行 tradable 均为 '1'），
--       判强制清仓必须用 universe 表，不许用本表，否则 ST 与退市股永远判不出来。
-- 容量实测：区间 20 份共 88,460 行（缺 20261106，该日无此文件）。
CREATE TABLE IF NOT EXISTS tradable_pool (
    id            INTEGER PRIMARY KEY,
    as_of         TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    market        TEXT    NOT NULL,
    board         TEXT    NOT NULL,
    is_st         INTEGER NOT NULL DEFAULT 0,
    is_delist_phase INTEGER NOT NULL DEFAULT 0,
    is_tradable   INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL,
    CONSTRAINT ck_tradable_pool_is_st CHECK (is_st IN (0, 1)),
    CONSTRAINT ck_tradable_pool_is_delist CHECK (is_delist_phase IN (0, 1)),
    CONSTRAINT ck_tradable_pool_is_tradable CHECK (is_tradable IN (0, 1))
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_tradable_pool_as_of_code ON tradable_pool(as_of, code);
CREATE INDEX IF NOT EXISTS idx_tradable_pool_code ON tradable_pool(code);

-- 收盘快照 snapshot：个股当日量价与估值快照，一日一码一行。
-- 创建时间：2026-12-10；依据同上 §2.9.2。
-- 来源：data_hub/收盘快照/snapshot_<d>.csv（16 列）。
-- 容量实测：区间 21 份共 96,726 行；单份恒 4,606 行。
CREATE TABLE IF NOT EXISTS snapshot (
    id            INTEGER PRIMARY KEY,
    as_of         TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    -- 最新价，单位：分（个股实测最大 2 位小数，转分无损）
    last_cents    INTEGER NOT NULL,
    -- 昨收价，单位：分
    prev_close_cents INTEGER NOT NULL,
    -- 今开价，单位：分
    open_cents    INTEGER NOT NULL,
    -- 最高价，单位：分
    high_cents    INTEGER NOT NULL,
    -- 最低价，单位：分
    low_cents     INTEGER NOT NULL,
    -- 成交量，单位：股（注意与 bar.vol 的手不同，实测 snapshot.vol = bar.vol × 100）
    vol           INTEGER NOT NULL,
    -- 成交额，单位：分（源为万元，1 位小数，×1e6 无损；实测最大 1.617e12）
    amount_cents  INTEGER NOT NULL,
    -- 换手率，百分比数值，保留 REAL
    turnover_rate REAL,
    -- 量比，保留 REAL
    vol_ratio     REAL,
    -- 振幅，百分比数值，保留 REAL
    amplitude     REAL,
    -- 流通市值，单位：分（源为亿元，×1e10；实测最大 2.405e15，INT64 内安全）
    float_mv_cents INTEGER,
    -- 总市值，单位：分（同上；实测最大 3.179e15）
    total_mv_cents INTEGER,
    -- 市净率，比率保留 REAL
    pb            REAL,
    -- 是否停牌，布尔存 INTEGER
    is_suspended  INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL,
    CONSTRAINT ck_snapshot_is_suspended CHECK (is_suspended IN (0, 1))
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_snapshot_as_of_code ON snapshot(as_of, code);
CREATE INDEX IF NOT EXISTS idx_snapshot_code ON snapshot(code);

-- ETF 快照 snapshot_etf：5 只 ETF 的当日快照，与个股快照分开建表。
-- 创建时间：2026-12-10；依据同上 §2.9.2。
-- 来源：data_hub/收盘快照/snapshot_etf_<d>.csv（16 列）。
-- 为什么单独建表：实测 ETF 代码与个股代码交集为空（512480/515880/159915/510300/588000），
--   且 ETF 价格是 3 位小数，与个股 2 位不同（转分有损，见 §2.9.11 与未决项）。
-- 容量实测：区间 18 份共 90 行（单份恒 5 行）；缺 20261202/03/04。
CREATE TABLE IF NOT EXISTS snapshot_etf (
    id            INTEGER PRIMARY KEY,
    as_of         TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    -- 最新价，单位：分；源为 3 位小数，转分按 ROUND_HALF_UP，有损，见 §2.9.11
    last_cents    INTEGER NOT NULL,
    prev_close_cents INTEGER NOT NULL,
    open_cents    INTEGER NOT NULL,
    high_cents    INTEGER NOT NULL,
    low_cents     INTEGER NOT NULL,
    vol           INTEGER NOT NULL,
    amount_cents  INTEGER NOT NULL,
    turnover_rate REAL,
    vol_ratio     REAL,
    amplitude     REAL,
    float_mv_cents INTEGER,
    total_mv_cents INTEGER,
    pb            REAL,
    is_suspended  INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL,
    CONSTRAINT ck_snapshot_etf_is_suspended CHECK (is_suspended IN (0, 1))
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_snapshot_etf_as_of_code ON snapshot_etf(as_of, code);
```

#### 2.9.3 资金流与行情索引（迁移 `008`）

```sql
-- 资金流 moneyflow：东财与 Wind 两套主力资金列，各自原样入库不相加。
-- 创建时间：2026-12-10；依据同上 §2.9.3。
-- 来源：data_hub/资金流/moneyflow_<d>.csv（21 列）。
-- 铁律：main_net* 与 wind_main_net* 两套列绝不合并、绝不相加、绝不互相填充
--       （契约 csv-contracts.md 陷阱 2；12-03 实测两源符号相反占 49.6%）。
--       需要哪一套由判据层的 m1_mode 三段决定。
-- 容量实测：区间 21 份共 96,726 行；单份恒 4,606 行。
CREATE TABLE IF NOT EXISTS moneyflow (
    id            INTEGER PRIMARY KEY,
    as_of         TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    -- 资金流最后有值日，日期型；停牌股会停在更早的日期（实测 12-10 有 4 只非当日）
    flow_last_date TEXT,
    -- 东财当日主力净额，单位：分（源为万元，×1e6）
    main_net_cents INTEGER,
    -- 东财当日主力净额状态标记，原样存
    main_net_status TEXT,
    main_net_5d_cents INTEGER,
    main_net_5d_status TEXT,
    main_net_20d_cents INTEGER,
    -- 20 日净额占比，百分比数值，保留 REAL（源最大 4 位小数）
    main_net_20d_pct REAL,
    -- 20 日窗口有效天数
    days_20d      INTEGER,
    main_net_60d_cents INTEGER,
    main_net_60d_pct REAL,
    days_60d      INTEGER,
    -- 当日大单成交额，单位：分
    d1_tx_cents   INTEGER,
    -- 5 日大单成交额，单位：分
    d5_tx_cents   INTEGER,
    -- Wind 20 日主力净额，单位：分；与东财那套独立，不互相填充
    wind_main_net_20d_cents INTEGER,
    -- Wind 20 日占比，保留 REAL（源最大 6 位小数）
    wind_main_net_20d_pct REAL,
    wind_days_20d INTEGER,
    wind_main_net_60d_cents INTEGER,
    wind_main_net_60d_pct REAL,
    wind_days_60d INTEGER,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_moneyflow_as_of_code ON moneyflow(as_of, code);
CREATE INDEX IF NOT EXISTS idx_moneyflow_code ON moneyflow(code);

-- 行情索引 price_index：每只股票已有多少根日 K、首末日、末收盘。
-- 创建时间：2026-12-10；依据同上 §2.9.3。
-- 来源：data_hub/行情索引/price_index_<d>.csv（6 列）。
-- 容量实测：区间 21 份共 96,726 行；单份恒 4,606 行。
CREATE TABLE IF NOT EXISTS price_index (
    id            INTEGER PRIMARY KEY,
    as_of         TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    -- 已有日 K 根数
    bar_rows      INTEGER NOT NULL,
    -- 首根日期，'YYYY-MM-DD'
    first_day     TEXT    NOT NULL,
    -- 末根日期，'YYYY-MM-DD'
    last_day      TEXT    NOT NULL,
    -- 末根收盘价，单位：分
    last_close_cents INTEGER NOT NULL,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_price_index_as_of_code ON price_index(as_of, code);
CREATE INDEX IF NOT EXISTS idx_price_index_code ON price_index(code);
```

#### 2.9.4 估值三表（迁移 `009`）

```sql
-- 估值表 valuation：Wind 口径三套分位 + 市值派生估值，一日一码一行。
-- 创建时间：2026-12-10；依据同上 §2.9.4。
-- 来源：data_hub/估值/valuation_<d>.csv（11 列）。
-- 实测陷阱：pe_pct / pb_pct / ps_pct / dv_ratio 四列整列为空（4,606 行全空），
--   属既定事实（Wind 单批 ≤6 只不可行），必须登记进 gaps，不许 fillna(0)。
--   真正的分位在 valuation_percentile 表。
-- 容量实测：区间 19 份共 87,514 行（缺 20261202/03）。
CREATE TABLE IF NOT EXISTS valuation (
    id            INTEGER PRIMARY KEY,
    as_of         TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    -- 滚动市盈率，比率保留 REAL（源最大 4 位小数）
    pe_ttm        REAL,
    -- PE 分位，整列空；保留 REAL 以便日后有值时直接落
    pe_pct        REAL,
    -- 市净率，比率保留 REAL
    pb            REAL,
    pb_pct        REAL,
    -- 滚动市销率，比率保留 REAL
    ps_ttm        REAL,
    ps_pct        REAL,
    -- 股息率，百分比数值，保留 REAL
    dv_ratio      REAL,
    -- 数据源自带日期，原样存，不作分区键（分区键是 as_of）
    as_of_date    TEXT,
    -- 取值口径说明，原样存
    src           TEXT,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_valuation_as_of_code ON valuation(as_of, code);
CREATE INDEX IF NOT EXISTS idx_valuation_code ON valuation(code);

-- 估值分位 valuation_percentile：本地名次法算出的近 5 年 PE 分位。
-- 创建时间：2026-12-10；依据同上 §2.9.4。
-- 来源：data_hub/估值/pct_local_<d>.csv（9 列）。
-- 表名裁定：cli-contracts.md:140 的「valuation_percentile」就是本表，不是另建的聚合表，
--   依据是 stockgroup/data/port_impl.py:626 valuation() 读的正是 pct_local_<d>.csv。
-- 铁律：只有 pe_reliable = 1 才采信分位；=0 的按缺失处理（置空），不置 0。
--   实测 12-10 全池 4,606 只里 pe_reliable=1 的约 2,216 只，过半被此条砍掉。
-- 分区键陷阱：as_of 必须取**文件名日期**。实测 pct_local_20261208/09/10 三份
--   行内 as_of_date 列全是 '2026-11-23'，与文件名不符；行内列原样入库只作标注。
-- 容量实测：区间 8 份共 36,848 行（20261123 起，缺 20261202/03）。
CREATE TABLE IF NOT EXISTS valuation_percentile (
    id            INTEGER PRIMARY KEY,
    as_of         TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    -- 滚动市盈率，比率保留 REAL（源最大 4 位小数）
    pe_ttm        REAL,
    -- 近 5 年 PE 分位，0~100 的百分数，保留 REAL
    pe_pct_5y     REAL,
    -- 参与名次计算的样本数，整数（实测全为整数，小数位 0）
    pe_n          INTEGER,
    -- 分位是否可信，布尔存 INTEGER；只有 1 才采信
    is_pe_reliable INTEGER NOT NULL DEFAULT 0,
    -- 数据源自带日期，原样存，不作分区键
    as_of_date    TEXT,
    src           TEXT,
    note          TEXT,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL,
    CONSTRAINT ck_valuation_percentile_reliable CHECK (is_pe_reliable IN (0, 1))
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_valuation_percentile_as_of_code ON valuation_percentile(as_of, code);
CREATE INDEX IF NOT EXISTS idx_valuation_percentile_code ON valuation_percentile(code);

-- 估值观察名单 valuation_watchlist：小批名单的 PE/PB/PS 三套 5 年分位。
-- 创建时间：2026-12-10；依据同上 §2.9.4。
-- 来源：data_hub/估值/pct_watchlist_<d>.csv（15 列）。
-- 上限口径：用户拍板「上限 40 为硬阈值，实际只数从 meta 读」（拍板记录 Q-08），
--   但实测 20261124/25/26/27 四天分别 60/83/56/60 行，**已超 40**。
--   本表如实入档不截断；超限事实见 §2.9.12 未决项。
-- 容量实测：区间 18 份共 654 行，单份 8~83 行。
CREATE TABLE IF NOT EXISTS valuation_watchlist (
    id            INTEGER PRIMARY KEY,
    as_of         TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    pe_pct_5y     REAL,
    pb_pct_5y     REAL,
    ps_pct_5y     REAL,
    dv_ratio      REAL,
    -- 数据源自带日期，原样存，不作分区键
    src_as_of     TEXT,
    src           TEXT,
    -- 分位窗口描述，如 '近5年'
    window_label  TEXT,
    pe_ttm        REAL,
    pb            REAL,
    ps_ttm        REAL,
    pe_window_days INTEGER,
    pb_window_days INTEGER,
    ps_window_days INTEGER,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_valuation_watchlist_as_of_code ON valuation_watchlist(as_of, code);
```

#### 2.9.5 财务指标与基础资料（迁移 `010`）

```sql
-- 财务指标 financial_indicator：每股/总量/比率三类财务指标，一日一码一行。
-- 创建时间：2026-12-10；依据同上 §2.9.5。
-- 来源：data_hub/财务/indicators/indicators_<d>.csv（33 列）。
-- 报告期陷阱：同一交易日截面会混多个报告期。实测 12-10 分布为
--   {'2026-09-30': 4604, '2025-09-30': 1, '2026-06-30': 1}，故 report_date 必须逐行存。
-- 容量实测：区间 19 份共 87,514 行（缺 20261202/03）。
CREATE TABLE IF NOT EXISTS financial_indicator (
    id            INTEGER PRIMARY KEY,
    -- 分区键：交易日（采集日），取文件名日期
    as_of         TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    -- 报告期，逐行存，不能当常量
    report_date   TEXT,
    report_name   TEXT,
    -- 每股收益，元，源最大 4 位小数；每股指标不是金额，保留 REAL
    eps           REAL,
    eps_ly        REAL,
    eps_ttm       REAL,
    eps_kcf       REAL,
    -- 每股净资产，元，源最大 4 位小数，保留 REAL
    bps           REAL,
    -- 以下金额列源单位均为亿元，×1e10 转分；实测最大 rev_ttm 3.01647e14，INT64 内安全
    np_ytd_cents  INTEGER,
    np_ly_cents   INTEGER,
    np_ttm_cents  INTEGER,
    np_kcf_ytd_cents INTEGER,
    np_kcf_ttm_cents INTEGER,
    rev_ytd_cents INTEGER,
    rev_ly_cents  INTEGER,
    rev_ttm_cents INTEGER,
    -- 以下为比率，保留 REAL
    rev_yoy       REAL,
    np_yoy        REAL,
    kcf_yoy       REAL,
    roe_w         REAL,
    roe_kcf       REAL,
    net_margin    REAL,
    gross_margin  REAL,
    -- 资产负债率，比率保留 REAL
    debt_ratio    REAL,
    -- 每股现金流，元，保留 REAL
    cfps          REAL,
    -- 采集时点收盘价，单位：分（源 2 位小数无损）
    close_cents   INTEGER,
    pb            REAL,
    pe_ttm        REAL,
    pe_status     TEXT,
    -- 净利润总额，单位：分（源为亿元）
    np_total_cents INTEGER,
    cf_to_np      REAL,
    cf_to_np_status TEXT,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_financial_indicator_as_of_code ON financial_indicator(as_of, code);
CREATE INDEX IF NOT EXISTS idx_financial_indicator_code ON financial_indicator(code);

-- 基础资料 f10：行业、板块、上市日、省份。
-- 创建时间：2026-12-10；依据同上 §2.9.5。
-- 来源：data_hub/基础资料/f10_<d>.csv（6 列）。
-- boards 多值处理：原文是 '|' 与 ',' 混用的复合串，实测 4,606 只全为 3 段，
--   形如 '深主板|广东|广东自贸区,跨境支付,区块链,互联网金融,深圳特区'。
--   按规范 1.6「禁止逗号分隔字符串存多值」，拆出 f10_board 关联表；
--   原文另存 boards_raw 供追溯，标注「不参与任何判定」。
-- 容量实测：区间 12 份共 55,272 行（缺 9 天）。
CREATE TABLE IF NOT EXISTS f10 (
    id            INTEGER PRIMARY KEY,
    as_of         TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    -- 行业分类，如 '银行Ⅱ'
    industry      TEXT,
    -- 复合串第一段，即上市板，如 '深主板'
    board         TEXT,
    -- 复合串第二段，即所属省份，如 '广东'
    region        TEXT,
    -- 复合串原文，仅供追溯，不参与任何判定（多值已在 f10_board）
    boards_raw    TEXT,
    -- 上市日期，'YYYY-MM-DD'
    listing_date  TEXT,
    province      TEXT,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_f10_as_of_code ON f10(as_of, code);
CREATE INDEX IF NOT EXISTS idx_f10_code ON f10(code);

-- 概念板块关联表 f10_board：一只股票一个概念一行。
-- 创建时间：2026-12-10；依据同上 §2.9.5。
-- 来源：f10.boards 第三段按逗号拆开。实测单只概念条目 0~47 条。
--   **两个数都要看清，别拿一个判另一个错**（2026-12-11 测试 W154 实测后订正口径）：
--   ① 源头 CSV 原始条目数 = 463,020（区间 12 份，含同一只股票同一概念重复出现）；
--   ② 库内 `f10_board` 行数 = 458,995，比①少 4,025，差额**全部来自唯一索引
--      `uk_f10_board_as_of_code_name` 的去重**，逐日重复数 472/415/510/566/431/432/293/462/444 相加
--      正好 4,025。重复是源数据本身有（如 `000009` 的「新能源」在同一串里出现两次），
--      不是灌库算法丢数据。验收该表容量时以 **458,995（去重后）** 为准，463,020 只用于说明源侧条目量。
--   （若按全 16 份则 765,846 行，含第一二段——该数未去重，仅作量级参考。）
-- 为什么单独建表：规范 1.6 禁止用逗号串存多值；且概念检索必须能走索引。
CREATE TABLE IF NOT EXISTS f10_board (
    id            INTEGER PRIMARY KEY,
    as_of         TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    -- 概念/板块名，如 '跨境支付'、'广东自贸区'
    board_name    TEXT    NOT NULL,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

-- 同一日同一只股票同一概念只允许一行，防止同一概念在串里重复导致灌库重复累加
CREATE UNIQUE INDEX IF NOT EXISTS uk_f10_board_as_of_code_name ON f10_board(as_of, code, board_name);
CREATE INDEX IF NOT EXISTS idx_f10_board_name ON f10_board(board_name);
```

#### 2.9.6 财务报告期六表（迁移 `011`、`012`）

**这一组的分区键是 `report_date`（报告期），不是 `as_of`（交易日）。** 理由：财务数据是按季度变化的存量事实，同一份 12-01 采集的表装的就是 2026 三季报，不存在「当日份」概念（`port_impl.py` 模块 docstring 第 3 条已就此订正过）。两张轴不能混用，否则会出现「用 12-03 的数据判 12-02」这类跨期污染。

```sql
-- 资产负债表 financial_statement_balance：一般工商业口径。
-- 创建时间：2026-12-10；依据同上 §2.9.6。
-- 来源：data_hub/财务/statements/balance_<期>.csv（22 列）。
-- 列名陷阱：源表用大写驼峰（SECURITY_CODE / TOTAL_ASSETS），与本项目小写蛇形不一致，
--   入库必须逐列映射，不许原样建列。
-- 报告期实测：balance_2026-09-30.csv 共 6,706 行。
CREATE TABLE IF NOT EXISTS financial_statement_balance (
    id            INTEGER PRIMARY KEY,
    -- 分区键：报告期，'YYYY-MM-DD'，取文件名
    report_date   TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    -- 报告类型代码，实测全为 '001'
    report_type   TEXT,
    -- 公告日期
    notice_date   TEXT,
    -- 以下金额列源单位为元，×100 转分；实测最大 TOTAL_ASSETS 3.709e14，INT64 内安全
    monetary_funds_cents INTEGER,
    accounts_rece_cents INTEGER,
    note_accounts_rece_cents INTEGER,
    inventory_cents INTEGER,
    total_current_assets_cents INTEGER,
    fixed_asset_cents INTEGER,
    total_assets_cents INTEGER,
    short_loan_cents INTEGER,
    noncurrent_liab_1year_cents INTEGER,
    long_loan_cents INTEGER,
    bond_payable_cents INTEGER,
    lease_liab_cents INTEGER,
    accounts_payable_cents INTEGER,
    note_accounts_payable_cents INTEGER,
    total_current_liab_cents INTEGER,
    total_liabilities_cents INTEGER,
    total_equity_cents INTEGER,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_financial_statement_balance_report_code
    ON financial_statement_balance(report_date, code);

-- 资产负债表（金融口径）financial_statement_balance_fin：银行专用科目。
-- 创建时间：2026-12-10；依据同上 §2.9.6。
-- 来源：data_hub/财务/statements/balance_fin_<期>.csv（11 列）。
-- 实测：balance_fin_2026-09-30.csv 共 128 行（银行股）。
CREATE TABLE IF NOT EXISTS financial_statement_balance_fin (
    id            INTEGER PRIMARY KEY,
    report_date   TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    notice_date   TEXT,
    -- 报表模板名，原样存
    template      TEXT,
    -- 以下金额列源单位为元，×100 转分
    accept_deposit_cents INTEGER,
    loan_advance_cents INTEGER,
    monetary_funds_cents INTEGER,
    total_assets_cents INTEGER,
    total_liabilities_cents INTEGER,
    total_equity_cents INTEGER,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_financial_statement_balance_fin_report_code
    ON financial_statement_balance_fin(report_date, code);

-- 现金流量表 financial_statement_cashflow：只取经营活动净现金流一列。
-- 创建时间：2026-12-10；依据同上 §2.9.6。
-- 来源：data_hub/财务/statements/cashflow_<期>.csv（6 列）。
-- 实测：三期为 2026-03-31 / 06-30 / 09-30，各 5,594 / 5,585 / 5,577 行，合计 16,756。
CREATE TABLE IF NOT EXISTS financial_statement_cashflow (
    id            INTEGER PRIMARY KEY,
    report_date   TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    report_type   TEXT,
    -- 经营活动净现金流，单位：分（源为元）
    netcash_operate_cents INTEGER,
    notice_date   TEXT,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_financial_statement_cashflow_report_code
    ON financial_statement_cashflow(report_date, code);

-- 利润表 financial_statement_income：营收与利润科目。
-- 创建时间：2026-12-10；依据同上 §2.9.6。
-- 来源：data_hub/财务/statements/income_<期>.csv（13 列）。
-- 实测：三期为 2026-03-31 / 06-30 / 09-30，各 5,594 / 5,585 / 5,577 行，合计 16,756。
CREATE TABLE IF NOT EXISTS financial_statement_income (
    id            INTEGER PRIMARY KEY,
    report_date   TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    report_type   TEXT,
    -- 以下金额列源单位为元，×100 转分
    parent_netprofit_cents INTEGER,
    deduct_parent_netprofit_cents INTEGER,
    total_operate_income_cents INTEGER,
    total_operate_cost_cents INTEGER,
    operate_cost_cents INTEGER,
    operate_profit_cents INTEGER,
    total_profit_cents INTEGER,
    income_tax_cents INTEGER,
    notice_date   TEXT,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_financial_statement_income_report_code
    ON financial_statement_income(report_date, code);
```

```sql
-- 财务派生表 financial_derived：单季金额与环比。
-- 创建时间：2026-12-10；依据同上 §2.9.6。
-- 来源：data_hub/财务/derived/derived_<期>.csv（16 列）。
-- 结构陷阱：单文件含多个报告期。实测 derived_2026Q3.csv 16,756 行，
--   period 分布 {'2026Q1': 5594, '2026Q2': 5585, '2026Q3': 5577}，
--   故唯一键必须带 period，不能只用 report_date。
-- 与 port_impl 的关系：indicators() 会顺带把 derived_latest.csv 里最新报告期的
--   period / deduct_q / deduct_qoq 三列并进来（DERIVED_MERGE_COLUMNS），
--   入库后这三列从本表现查，不再读 CSV。
CREATE TABLE IF NOT EXISTS financial_derived (
    id            INTEGER PRIMARY KEY,
    -- 分区键：报告期，'YYYY-MM-DD'（由 period 归一，如 '2026Q3' → '2026-09-30'）
    report_date   TEXT    NOT NULL,
    -- 原始期间标记，如 '2026Q3'，原样存
    period        TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    -- 以下金额列源单位为元，×100 转分；实测最大 kcf_q 1.416e14，INT64 内安全
    rev_q_cents   INTEGER,
    cost_q_cents  INTEGER,
    np_parent_q_cents INTEGER,
    deduct_q_cents INTEGER,
    kcf_q_cents   INTEGER,
    -- 以下为比率，保留 REAL
    gross_margin_q REAL,
    rev_ytd_cents INTEGER,
    np_parent_ytd_cents INTEGER,
    deduct_ytd_cents INTEGER,
    kcf_ytd_cents INTEGER,
    np_qoq        REAL,
    deduct_qoq    REAL,
    rev_qoq       REAL,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_financial_derived_period_code ON financial_derived(period, code);
CREATE INDEX IF NOT EXISTS idx_financial_derived_code ON financial_derived(code);

-- 营运资本表 financial_working_capital：存货、应收应付、带息负债、流动比率。
-- 创建时间：2026-12-10；依据同上 §2.9.6。
-- 来源：data_hub/财务/derived/working_capital_<期>.csv（13 列）。
-- 实测：working_capital_2026Q3.csv 共 6,706 行，report_date 全为 '2026-09-30'，
--   unit 列全为 '元（比率除外）'。
CREATE TABLE IF NOT EXISTS financial_working_capital (
    id            INTEGER PRIMARY KEY,
    report_date   TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    -- 以下金额列源单位为元，×100 转分
    inventory_cents INTEGER,
    accounts_rece_cents INTEGER,
    accounts_payable_cents INTEGER,
    interest_bearing_debt_cents INTEGER,
    net_working_capital_cents INTEGER,
    -- 以下为比率，保留 REAL
    current_ratio REAL,
    inventory_to_assets REAL,
    total_assets_cents INTEGER,
    debt_asset_ratio REAL,
    -- 单位说明原文，原样存
    unit_label    TEXT,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_financial_working_capital_report_code
    ON financial_working_capital(report_date, code);
```

#### 2.9.7 事件与政策六表（迁移 `013`）

```sql
-- 龙虎榜 event_lhb：上榜明细，稀疏数据集。
-- 创建时间：2026-12-10；依据同上 §2.9.7。
-- 来源：data_hub/事件/lhb_<d>.csv（10 列）。
-- 实测：区间 18 份共 1,468 行（58~104 行/份），最新止 20261201，缺 20261202/03/04。
--   稀疏是既定事实，不可断言当日必有（见 data-model.md §七 Q-13）。
CREATE TABLE IF NOT EXISTS event_lhb (
    id            INTEGER PRIMARY KEY,
    as_of         TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    -- 上榜日期，原样存
    event_date    TEXT,
    -- 上榜原因
    reason        TEXT,
    -- 以下金额列源单位为万元，×1e6 转分
    buy_amt_cents INTEGER,
    sell_amt_cents INTEGER,
    net_amt_cents INTEGER,
    deal_amt_cents INTEGER,
    -- 涨跌幅与换手率，百分比数值，保留 REAL
    change_pct    REAL,
    turnover_rate REAL,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_event_lhb_as_of ON event_lhb(as_of);
CREATE INDEX IF NOT EXISTS idx_event_lhb_code ON event_lhb(code);

-- 大宗交易 event_block：逐笔成交明细，稀疏数据集。
-- 创建时间：2026-12-10；依据同上 §2.9.7。
-- 来源：data_hub/事件/block_<d>.csv（11 列）。
-- 实测：区间 18 份共 1,347 行（42~112 行/份），最新止 20261201。
-- 注意：同一只股票同日可有多笔，唯一键不能带 code 去重，用 id 自增 + 复合索引。
CREATE TABLE IF NOT EXISTS event_block (
    id            INTEGER PRIMARY KEY,
    as_of         TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    event_date    TEXT,
    -- 成交价，单位：分（源为元，2 位小数）
    price_cents   INTEGER,
    -- 成交量，单位：股
    vol           INTEGER,
    -- 成交额，单位：分（源为万元）
    amount_cents  INTEGER,
    -- 溢价率，百分比数值，保留 REAL
    premium_pct   REAL,
    buyer         TEXT,
    seller        TEXT,
    -- 当日收盘价，单位：分
    close_cents   INTEGER,
    change_pct    REAL,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_event_block_as_of_code ON event_block(as_of, code);

-- 审计意见 event_audit：年报审计意见类型与事务所。
-- 创建时间：2026-12-10；依据同上 §2.9.7。
-- 来源：data_hub/事件/audit_<d>.csv（5 列）。
-- 实测：区间 19 份共 737 行（14~83 行/份），只覆盖观察名单，非全池。
--   meta 明写 report_date 为 '2025-12-31（年报口径，非当日数据）'。
CREATE TABLE IF NOT EXISTS event_audit (
    id            INTEGER PRIMARY KEY,
    as_of         TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    audit_type    TEXT,
    audit_firm    TEXT,
    -- 报告期，原样存
    report_date   TEXT,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_event_audit_as_of_code ON event_audit(as_of, code);

-- 银行专项指标 event_bank：净息差、不良率、拨备覆盖率。
-- 创建时间：2026-12-10；依据同上 §2.9.7。
-- 来源：data_hub/事件/bank_<d>.csv（6 列）。
-- 实测：区间 19 份共 798 行，单份恒 42 行（42 家银行）。
--   meta 明写 carried_forward=true、report_period '2026-09-30'，
--   即当日份是季度口径整表沿用，不可当当日新披露解读。
CREATE TABLE IF NOT EXISTS event_bank (
    id            INTEGER PRIMARY KEY,
    as_of         TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    -- 净息差，百分比数值，保留 REAL
    nim           REAL,
    -- 不良贷款率，百分比数值，保留 REAL
    npl_ratio     REAL,
    -- 拨备覆盖率，百分比数值，保留 REAL
    provision_cov REAL,
    report_date   TEXT,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_event_bank_as_of_code ON event_bank(as_of, code);

-- 陆股通持股 event_connect：北向持股数量与占比。
-- 创建时间：2026-12-10；依据同上 §2.9.7。
-- 来源：data_hub/事件/connect_<d>.csv（8 列）。
-- 实测：区间 19 份共 75,576 行（3,953~4,422 行/份），覆盖多数标的。
-- 单位：hold_market_cap 的单位是「元」（2026-12-11 实测更正，原「meta 未声明、疑似 8 位小数」判断作废）。
--   依据：hold_market_cap / hold_shares 等于持股日当日收盘价——connect_20261204.csv 的
--   002574 明牌珠宝 14.94 / 3 股 = 4.9800，与该日收盘 4.9800（trade_data/daily/002574.csv）精确相等；
--   全量 3,500 只可比样本中 3,074 只 implied/close 精确等于 1.000000，3,217 只在 ±0.5% 内、3,434 只在 ±2% 内。
--   对照实验排除「万元」口径：若单位为万元，该比值中位数恰为 10000.0、落 1.0 附近 0 只。
--   本次仍保留 REAL 不转分，不改列类型；转 _cents 需**新增一个迁移**改列 + 重灌 event_connect
--   （不能用 013：`013_建事件与政策表.sql:114` 已用 `CREATE TABLE IF NOT EXISTS event_connect` 建过本表，
--    改 013 违反 G-05「迁移脚本不可重跑」；013/014 均已占用，下一个空闲号是 **015**），
--   尚未获批，属开发经理侧待办登记项（2026-12-11 已登记，编号 hold_market_cap→_cents，尚无排期）。
CREATE TABLE IF NOT EXISTS event_connect (
    id            INTEGER PRIMARY KEY,
    as_of         TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    event_date    TEXT,
    -- 持股数量，单位：股（实测为整数）
    hold_shares   INTEGER,
    -- 持股占流通股比例，百分比数值，保留 REAL
    hold_ratio    REAL,
    -- 占总股本比例，百分比数值，保留 REAL
    a_share_ratio REAL,
    -- 持股市值，单位：元（2026-12-11 实测确认，见上方单位说明），原样存 REAL 不转分
    hold_market_cap REAL,
    -- 持股数量环比变动，股；实测有空值
    hold_shares_qoq_change INTEGER,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_event_connect_as_of_code ON event_connect(as_of, code);

-- 政策 policy：政策文件与受益方向，无 code 列。
-- 创建时间：2026-12-10；依据同上 §2.9.7。
-- 来源：data_hub/政策/policy_<d>.csv（8 列）。
-- 主键陷阱：源表没有 code 列，只能靠自增 id；业务唯一性用 (as_of, title, pub_date)。
-- 实测：区间 6 份共 32 行（0~13 行/份），最新止 20261201。
--   注意 policy_<d>.csv 存在 0 行份（区间内实测最小 0 行），空表是合法状态。
-- 长文本：note 列单条实测可达 1,000 字以上，beneficiary 亦为长文本，均用 TEXT。
CREATE TABLE IF NOT EXISTS policy (
    id            INTEGER PRIMARY KEY,
    as_of         TEXT    NOT NULL,
    title         TEXT    NOT NULL,
    issuer        TEXT,
    doc_no        TEXT,
    -- 发文日期，原样存
    pub_date      TEXT,
    url           TEXT,
    -- 定级，如 '方向受益'
    grade         TEXT,
    beneficiary   TEXT,
    note          TEXT,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

-- 同一日同一标题同一发文日只允许一行；空标题用 id 兜底不建唯一键会重复累加
CREATE UNIQUE INDEX IF NOT EXISTS uk_policy_as_of_title_pubdate ON policy(as_of, title, pub_date);
```

#### 2.9.8 缺口表 `ingest_gap`（迁移 `014`）

这是把 `contracts/cli-contracts.md:127-134` 已定义的 `missing_reason` 三值与磁盘上 `gaps_<d>.json` 的元素结构接起来的桥。

```sql
-- 缺口表 ingest_gap：每个被请求但缺数据的 (数据集, 日期) 一行。
-- 创建时间：2026-12-10；依据 specs/001-stockgroup-pipeline/data-model.md §2.9.8（W139 定稿）。
-- 为什么单独建表：cli-contracts.md:127-134 已把 missing_reason 三值写成契约，
--   但磁盘 gaps_<d>.json 的元素键是 code/field/error，与三值不是同一层东西
--   （一个是「哪一类数据缺」，一个是「某只股票某个字段取不到」）。本表只承载前者。
-- 可重复执行：建表与索引带 IF NOT EXISTS，写缺口用 INSERT OR REPLACE 按唯一键覆盖。
-- 容量实测：区间 21 天 × 11 类判定口径 = 缺口 47 条（11 类口径，见 §2.9.12）。
CREATE TABLE IF NOT EXISTS ingest_gap (
    id            INTEGER PRIMARY KEY,
    -- 缺数据的交易日
    as_of         TEXT    NOT NULL,
    -- 数据集名，取 cli-contracts.md 命令 4 的 datasets 短名（如 'pct_local'），
    -- 与 stdout 输出行同域；不要填表名（表名见 §2.9.1 与本表头对照表）
    dataset       TEXT    NOT NULL,
    -- 缺口原因，三值之一，见下方 CHECK
    missing_reason TEXT   NOT NULL,
    -- 补充说明，如 '该数据集自 20261123 才开始生成'
    detail        TEXT,
    -- 数据来源标注：'hub_file' = 磁盘无该日文件；'meta_as_of' = meta 与文件名不符
    detected_by   TEXT,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL,
    -- 三值锁定：磁盘上没有源 = no_source；有源但当天没生成 = not_generated；
    -- 生成失败 = failed。不许出现第四种值，也不许用空串冒充。
    CONSTRAINT ck_ingest_gap_reason
        CHECK (missing_reason IN ('no_source', 'not_generated', 'failed')),
    CONSTRAINT ck_ingest_gap_detected
        CHECK (detected_by IS NULL OR detected_by IN ('hub_file', 'meta_as_of'))
);

-- 同一日同一数据集只允许一条缺口记录，重跑时靠它覆盖而不是累加
CREATE UNIQUE INDEX IF NOT EXISTS uk_ingest_gap_as_of_dataset ON ingest_gap(as_of, dataset);

-- 按原因统计、按数据集统计都要它
CREATE INDEX IF NOT EXISTS idx_ingest_gap_dataset ON ingest_gap(dataset);
```

**三值的判定边界（必须逐条写死，否则同一份缺失会被两处判成两种原因）**：

| `missing_reason` | 判定条件 | 区间内实例 |
|---|---|---|
| `no_source` | 该数据集在**磁盘上从未有过** `as_of` 当日或之前的任何一份文件 | `valuation_percentile` 在 `20261123` 之前的所有请求日（共 13 天）；依据 §2.9.9 的「8 个 as_of」实测 |
| `not_generated` | 该数据集**此前有过份**，但 `as_of` 当日没有生成 | `valuation` / `financial_indicator` 缺 `20261202/03`；`f10` 缺 9 天；`event_lhb` 缺 `20261202/03/04` |
| `failed` | 当日份存在但 meta 的 `as_of` 与文件名日期不一致，或 meta 自报采集失败 | 本区间实测 **0 条**（三份 `pct_local_2026120{8,9,10}` 行内 `as_of_date` 不符属数据源标注问题，按 §2.9.9 处理，**不记 failed**） |

> ⚠️ **`failed` 在本区间是 0 条，但这不等于规则可以省**。`cli-contracts.md` 已把它写进退出码 `2` 的触发条件（「某数据集 meta 的 `as_of` 与文件名日期不一致」）。若照 §2.9.9 把 `pct_local` 的三份当作 `failed`，`gaps_written` 会从 47 变成 50，与 `plan.md:239` 的锚点冲突——**这是必须由用户拍板的取舍，见回执未决项 ②**。本次定稿取「不记 failed」，理由是 `pct_local` 那三份的 meta `as_of` 与文件名**一致**（只有 CSV 行内列不一致），不满足契约原文的触发条件。

#### 2.9.9 `valuation_percentile` 归属裁定

**结论：`valuation_percentile` 就是 `pct_local_<d>.csv` 的表名，不是另建一张聚合表。** 四处证据：

| # | 证据 | 位置 |
|---:|---|---|
| 1 | `cli-contracts.md:140` 用 `SELECT COUNT(DISTINCT as_of)` = 8 当验收锚点，而 `pct_local` 在区间内正好 8 天 | `contracts/cli-contracts.md:140` |
| 2 | `data-model.md` §6.2 已写「`valuation_percentile` 表只会有 8 个 `as_of`」 | 本文件 §6.2 |
| 3 | `port_impl.py` 的 `valuation()` 读的正是 `估值/pct_local_<d>.csv`，`source_date` 取文件名日期 | `stockgroup/data/port_impl.py:626-680` |
| 4 | 全仓库 `grep -rn "valuation_percentile"` 只命中 4 处文档（`cli-contracts.md:140/732`、`data-model.md:628`、`quickstart.md:549`），**源码零命中、无任何 `.sql` 建它** | 本次实测 |

**分区键的陷阱（本表专有，其余表没有）**：`as_of` 必须取**文件名里的日期**，不能取 CSV 行内的 `as_of_date` 列。实测：

| 文件名 | 行内 `as_of_date` 取值 | 是否一致 |
|---|---|---|
| `pct_local_20261123.csv` ~ `pct_local_20261207.csv`（8 份） | 各自对应日期 | ✅ 一致 |
| `pct_local_20261208.csv` | `2026-11-23` | ❌ 不一致 |
| `pct_local_20261209.csv` | `2026-11-23` | ❌ 不一致 |
| `pct_local_20261210.csv` | `2026-11-23` | ❌ 不一致 |

**这三份不是整表复制**：`pct_local_20261210.csv` 与 `pct_local_20261123.csv` 逐只比对 `(pe_pct_5y, pe_n)`，**只有 507 / 4,606 只相同**，说明当日确实重算了，只是行内 `as_of_date` 字段没跟着更新。`pct_local_20261210.meta.json` 的 `as_of` 是 `2026-12-10`（与文件名一致）。故按文件名入档是正确的，行内列原样存进 `as_of_date` 字段只作数据源标注。

> ⚠️ **这一条与 `port_impl.py` 的既有实现一致**，其注释原文：「实际取到的是哪一天的分位：文件名里的日期比行内 `as_of_date` 更可信」。不是本次新立规矩。

#### 2.9.10 报告期轴 vs 交易日轴（两轴不许混用）

| 轴 | 字段 | 用于哪些表 | 取值来源 | 跨日比较规则 |
|---|---|---|---|---|
| 交易日轴 | `as_of` | `universe`、`tradable_pool`、`snapshot`、`snapshot_etf`、`moneyflow`、`valuation`、`valuation_percentile`、`valuation_watchlist`、`f10`、`price_index`、`financial_indicator`、`event_*`、`policy` | **文件名日期** | 可逐日比对；缺日必须走 `ingest_gap` |
| 报告期轴 | `report_date`（+ `period`） | `financial_statement_*`、`financial_derived`、`financial_working_capital` | **文件名里的报告期** | **不可逐日比对**，只按报告期比对；同一报告期多次采集视为同一事实 |

**为什么 `financial_indicator` 走交易日轴而财务报表走报告期轴**：前者是「某交易日采到的那一版指标快照」（每日一份，含当日的 `close` 与 `pe_ttm`），逐日有差异；后者是「某报告期的报表」（按季度，一季度一份）。混轴的后果实测已有先例：`port_impl.py` 模块 docstring 第 3 条记载，`indicators()` 原先不回退，导致「当日无财务表即返 None」，后订正为「取不晚于 `as_of` 的最近一份」。

**同一交易日截面混多个报告期**（实测 `indicators_20261210.csv`）：`{'2026-09-30': 4604, '2025-09-30': 1, '2026-06-30': 1}`。故 `financial_indicator.report_date` 必须**逐行存**，不许当表级常量。

#### 2.9.11 精度与单位换算（逐列归类，本节是 `money.py` 的上游依据）

**换算规则**（只允许在 `data/money.py` 一处做，禁止各模块各写）：

| 源单位 | 换算 | 实测最大绝对值 | INT64 余量 |
|---|---|---|---|
| 元（`statements` 报表、`derived`、`working_capital`） | ×100 | `TOTAL_ASSETS` 3.709e14 | 安全（上限 9.223e18） |
| 万元（`snapshot.amount`、`moneyflow.main_net*`、`event_lhb` 金额、`event_block.amount`） | ×1e6 | `main_net_60d` 1.683e12 | 安全 |
| 亿元（`snapshot.float_mv/total_mv`、`indicators` 金额列） | ×1e10 | `total_mv` 3.179e15 | 安全 |
| 元/股（`eps`、`bps`、`cfps`） | **不换算，保留 REAL** | `bps` 216.9496 | — |

**金额列（存 `_cents INTEGER`）**：`snapshot` 的 `last/prev_close/open/high/low/amount/float_mv/total_mv`；`moneyflow` 的 `main_net/main_net_5d/main_net_20d/main_net_60d/d1_tx/d5_tx/wind_main_net_20d/wind_main_net_60d`；`price_index.last_close`；`financial_indicator` 的 `np_ytd/np_ly/np_ttm/np_kcf_ytd/np_kcf_ttm/rev_ytd/rev_ly/rev_ttm/np_total/close`；四张 `financial_statement_*` 的全部金额列；`financial_derived` 的全部金额列；`financial_working_capital` 的全部金额列；`event_lhb` 的四个金额列；`event_block` 的 `price/amount/close`。

**比率列（保留 `REAL`）**：`turnover_rate`、`vol_ratio`、`amplitude`、`pb`、`pe_ttm`、`ps_ttm`、`dv_ratio`、`pe_pct*`、`pb_pct*`、`ps_pct*`、`roe_w`、`roe_kcf`、`net_margin`、`gross_margin`、`gross_margin_q`、`debt_ratio`、`debt_asset_ratio`、`cf_to_np`、`rev_yoy`、`np_yoy`、`kcf_yoy`、`np_qoq`、`deduct_qoq`、`rev_qoq`、`current_ratio`、`inventory_to_assets`、`change_pct`、`premium_pct`、`nim`、`npl_ratio`、`provision_cov`、`hold_ratio`、`a_share_ratio`、`hold_market_cap`（单位已实测为元，本次保留 `REAL`；待改 `_cents` 另议）、`eps*`、`bps`、`cfps`。

> ⚠️ **§5.1「价格压成分无损」这条要收窄（本次实测订正）**：§5.1 原写「全池 11,597,968 个价格单元格的第 3、4 位恒为 0」（12-05 实测数），那是**只统计了 `trade_data/daily`**，没算 `etf` 与 `index`。12-10 复测 `trade_data/daily` 为 **11,600,480** 个单元格（4,606 只，全无损，已同步订正 §5.1 表）；再测 `trade_data/etf/*.csv` 与 `trade_data/index/*.csv` 共 **28,160** 个价格单元格，其中 **11,330 个（40.23%）转分有损**；分来源看，**`etf` 12,800 个里 11,330 个有损（88.52%），`index` 15,360 个零有损**。`bar` 表已经在按 `yuan_to_cents()`（`ROUND_HALF_UP`）截断，例如 `etf/159915.csv` 首行 `close=1.7050` 入库为 `170` 分（丢 0.5 分）。**这是既有实现的既定行为，不是本次引入的**；但「无损」的说法不成立，已收窄为「个股日 K 无损，ETF 价格转分有损」。是否需要给 ETF 改存 4 位小数的整数（如 `_ten_thousandths`）或加一列原始值，属用户拍板范围，见回执未决项 ③。

#### 2.9.12 覆盖度与 `days_all_tables` 判定口径

**判定集合锁死为 11 类**（§2.9.1 标 ✅ 的 11 行）。三套口径的实测对比：

| 口径 | 数据集数 | `days_all_tables` | 齐的是哪几天 | `gaps_written` |
|---|---:|---:|---|---:|
| **原契约 11 类（锁定）** | 11 | **5** | `20261124/25/27/30`、`20261201` | **47** |
| 必填 13 类（加 `tradable_pool`、`snapshot_etf`） | 13 | 8 | `20261123~20261127`、`20261130`、`20261201`、`20261204` | 36 |
| 全 17 类（再加 4 类事件） | 17 | 5 | 同 11 类那 5 天 | 60 |

**11 类口径下 `gaps_written=47` 的逐类分布（实测复现，与 `cli-contracts.md:145` 原文逐项对上）**：

| 表名 | `ingest_gap.dataset`（短名） | 缺口日数 | 缺的是哪几天 |
|---|---|---:|---|
| `valuation` | `valuation` | 2 | `20261202`、`20261203` |
| `financial_indicator` | `indicators` | 2 | `20261202`、`20261203` |
| `valuation_percentile` | `pct_local` | 13 | `20261106/09/10/11/12/13/16/17/18/19/20`、`20261202/03` |
| `f10` | `f10` | 9 | `20261109/10/11/13/16/18/19`、`20261202/03` |
| `valuation_watchlist` | `pct_watchlist` | 3 | `20261106`、`20261109`、`20261202` |
| `event_lhb` | `lhb` | 3 | `20261202/03/04` |
| `policy` | `policy` | 15 | 区间内只有 `20261106/24/25/27/30`、`20261201` 六天 |
| `universe` / `snapshot` / `moneyflow` / `price_index` | 同表名 | 0 | 全齐 21 天 |
| **合计** | — | **47** | — |

> **`ingest_gap.dataset` 存短名**（`indicators`/`pct_local`/`pct_watchlist`/`lhb`），与 `cli-contracts.md` 命令 4 的 `datasets` 键、stdout 输出行**同域**，便于三处对账。表名另建一列只为指路。

`days_core_only=21` 在**任何口径下都成立**：`universe`、`snapshot`、`moneyflow`、`price_index` 四张核心表在区间内 21 天全齐。

**其余 12 类照建表、照入库、照记缺口**，只是不进 `days_all_tables` 判定集合。其中 6 类（`event_audit`/`event_bank`/`event_block`/`event_connect`/`snapshot_etf`/`tradable_pool`）的缺口也**不计入 `gaps_written=47`**。这样处理的原因：`gaps_written` 若按 17 类算会变成 60，与 `plan.md:239` 的验收锚点冲突；而口径变更属用户拍板范围。**推荐做法与备选见回执未决项 ①。**

> ⚠️ **`policy` 的 15 天缺口要看清成因**：`政策/` 目录实有 8 个日期份（`20261106~20261201`），但其中 `20261108`（周日）、`20261121`（周六）不在交易日历，故区间 21 个交易日里只有 6 天有份（`20261106 周五 / 1124 周二 / 1125 周三 / 1127 周五 / 1130 周一 / 1201 周二`）。缺的 15 天**全部是工作日（周一至周五），周末 0 天**（2026-12-11 测试 W154 实测后订正：原文写「13 天是非交易日」，归因错误——非交易日那两天 1108/1121 根本不在 21 天区间内，其行数也不计入）。
>
> **正确归因是采集节奏而非日历**：`政策/README.md:3` 写明「**按周或按需更新**」，有份的六天落在周五/周一/周二（`1106 周五 / 1124 周二 / 1125 周三 / 1127 周五 / 1130 周一 / 1201 周二`），说明按周批量采集、并非每个交易日采一份。因此这 15 天缺口的性质是「按当前采集策略本期本就不采」而非「数据缺失」。按现有三值规则一律记 `not_generated`，语义上应区分「不适用」与「缺失」——这是三值规则的表达能力不足，见回执未决项 ④。
>
> **关于 `20261202/03/04`**：原文称这三天「属该有但没有」。实测订正 —— 政策目录里 12-01 之后下一份是 `policy_20261211.csv`（`generated_at=2026-12-11T20:13:27+08:00`，`rows=12`），其 meta 写明 `window=2026-12-02..2026-12-11`、`window_type=补断档（上一份 policy_20261201.csv 覆盖到 2026-12-01，本份补 12-02~12-11 全窗，非当日窗）`，即这三天**最终由 12-11 那份批量文件覆盖了**，只因该文件日期 `20261211` 落在 21 天区间之外，回头看区间内才显得「该有却没有」。故截至 2026-12-11，`policy` 在区间内没有真正意义上的「采集失误」缺口，15 天全部归因为「按周批量采集的固有空白」。

#### 2.9.13 本节产出清单与自检结果

**共 25 张表**（23 类数据集 → 24 张表，其中 `f10` 拆出关联表 `f10_board`；另加缺口表 `ingest_gap`），分 8 个迁移文件：

| 迁移 | 表 | 表数 |
|---|---|---:|
| `007` | `universe`、`tradable_pool`、`snapshot`、`snapshot_etf` | 4 |
| `008` | `moneyflow`、`price_index` | 2 |
| `009` | `valuation`、`valuation_percentile`、`valuation_watchlist` | 3 |
| `010` | `financial_indicator`、`f10`、`f10_board` | 3 |
| `011` | `financial_statement_balance`、`financial_statement_balance_fin`、`financial_statement_cashflow`、`financial_statement_income` | 4 |
| `012` | `financial_derived`、`financial_working_capital` | 2 |
| `013` | `event_lhb`、`event_block`、`event_audit`、`event_bank`、`event_connect`、`policy` | 6 |
| `014` | `ingest_gap` | 1 |
| **合计** | — | **25** |

**自检结果（2026-12-10 实测，命令与输出见回执）**：

| 检查项 | 方法 | 结果 |
|---|---|---|
| 8 段 DDL 全部可执行 | 抽出本节 8 个 ```sql 块，按 `db.py:_split_sql_statements()` 同规则（剔 `--` 行、按 `;` 切）逐条 `execute` | **63 条语句全部成功** |
| 可重复执行 | 全部 63 条再跑一遍 | **成功**（`IF NOT EXISTS` 生效，无 `duplicate` 报错） |
| 建表数 | `SELECT name FROM sqlite_master WHERE type='table'` | **25 张**（与上表一致） |
| 索引数 | 同上 `type='index'` | **38 条** |
| 必备字段 | 逐表 `PRAGMA table_info` 查 `id`/`created_at`/`updated_at` | **缺 0 列** |
| 金额列类型 | 凡列名以 `_cents` 结尾者，类型必须是 `INTEGER` | **违规 0 列** |
| `CHECK` 真生效 | 插 `missing_reason='bogus'`、插 `is_st=2` | 均抛 `IntegrityError`（`ck_ingest_gap_reason`、`ck_universe_is_st`） |
| 唯一键真生效 | 重复插同一 `(as_of, dataset)` 缺口 | 抛 `IntegrityError`（`uk_ingest_gap_as_of_dataset`） |
| Markdown 围栏配对 | 全文 ``` 计数 | **48 个（偶数，配对）** |

### 2.10 资金曲线每日快照（`equity_curve`，写入口径）

依据：用户 2026-12-20 10:08 拍板 + `docs/决策/裁定_20261220_016迁移与兜底口径.md` R-3/R-4/R-5；实现全在 `stockgroup/pipeline/runner.py`。本节只登记口径，不改表结构（表结构见 §2.8 的 016 行）。

**写入时点与开关**

- **只在 `run --commit` 时写**：`_stage_traders()`（`runner.py:1288` 起）取 `commit_enabled = bool(getattr(args, "commit", False))`（`:1301`），三位交易员全部 `_do_one_trader` 成功后，才在 `if commit_enabled:` 分支里调 `_write_equity_snapshot(db_path, as_of_text)`（`:1323-1327`）；非 `--commit` 集一处不写（契约 §9.0.2「缺省 false 时凡与 commit 相关的分支一个都不进」）。
- **写失败不跳过**：捕获 `GateFailure` / `sqlite3.Error` 后 `_mark_failure(..., "gate_failure", "资金曲线快照写入失败：{err}", 2)` 并让该阶段返回失败（`:1327-1337`），不允许「快照写不进就继续出简报」。
- 一行 = 一个账户 × 一个交易日。`trade_date` 取 `as_of` 的 `'YYYY-MM-DD'`（本地交易日，与 UTC 时刻无关）；`created_at` / `updated_at` 取 `datetime.now(UTC).strftime(config.DATETIME_FORMAT_UTC)`（UTC TEXT `'YYYY-MM-DD HH:MM:SS'`）。

**取价顺序与两类兜底（R-4）**

`_account_equity(conn, trader_id, trade_date) -> (cash_cents, market_value_cents, last_close_rows, cost_fallback_rows)`（`runner.py:1129-1190`）：

1. 当日 `bar` 收盘价：`kind='daily'` 且 `trade_date = as_of` 的 `close_cents`；
2. 否则取**该日之前最近一个** `trade_date < as_of` 且 `close_cents > 0` 的收盘价（停牌/未落库按前收盘计值），该笔计入 `last_close_rows`；
3. 连一条历史收盘价都没有，才退回 `holding.cost_px_cents`，该笔计入 `cost_fallback_rows`。

现金取 `account.cash_cents`；只统计 `holding.qty > 0` 的行（`qty=0` 的历史行不参与市值，也不参与兜底计数）；`market_value_cents = Σ(qty × 取到的单价)`，`total_asset_cents = cash_cents + market_value_cents`（整数分，精确相等，不引入 float）。账户行缺失抛 `GateFailure`（三账户恒存在，缺即库不完整）。

**两类兜底分开上报，不许合成一个数（R-5）**

- 四元组返回、两个笔数并列返回；`_write_equity_snapshot()` 只返回 `(last_close_rows, cost_fallback_rows)`；
- 日志原文（`runner.py:1339-1344`）：`[run] {STAGE_TRADERS}  资金曲线：{last_close_rows} 笔按最近有效收盘价计值，{cost_fallback_rows} 笔无任何历史收盘价，按成本价计值`；两者都为 0 时不打这条（当日收盘价全部取到，无兜底）。
- 「按前收盘计值」与「按成本价计值」是不同信号：前者是停牌/未落库，后者是连历史都没有，不得合并成「兜底 N 笔」。

**写入与覆盖（R-3）**

- 单个 `db.transaction()`（`BEGIN IMMEDIATE`）内三账户各一次 `INSERT INTO equity_curve (account_id, trade_date, cash_cents, market_value_cents, total_asset_cents, created_at, updated_at)`，`id` 不显式写（自增）；
- `ON CONFLICT(account_id, trade_date) DO UPDATE SET cash_cents = excluded.cash_cents, market_value_cents = excluded.market_value_cents, total_asset_cents = excluded.total_asset_cents, updated_at = excluded.updated_at`——**只更新这四列，`created_at` 保留首次写入时刻**；
- 冲突键自 016 起是 `uk_equity_curve_account_trade_date`，故同一交易日重跑**行数不变、数值取最后一次**。

**实测（2026-12-20，开发经理探针 `data/tmp/mgr_precheck/probe_fallback.py`，副本库 10 项全 PASS）**：当日有价 → 两类兜底全 0、市值 13,197,100 分；当日缺价但有历史 → `last=1, cost=0`、市值 13,158,700 分（前收 10,471 分）；无任何历史价 → `last=0, cost=1`、市值 12,997,900 分（成本 10,203 分）；二次写仍 3 行、`created_at` 未变、`updated_at` 刷新、不带 `id` 插入自增得 4。真库 `equity_curve` 至 2026-12-20 10:50 仍 **0 行**（尚未跑过 `--commit`）。

**消费方**：`stockgroup/ui/sources.py::read_equity_series`（字段契约见 §8.2），按 `trade_date` 合计三账户总资产，分母取 `SUM(account.principal_cents)`（三账户合计 60,000,000 分）。

---

## 三、CSV 数据契约（对外层，只读外部 + 本程序产出）

**通用命名规则**（需求 §2.1）：`<数据集>_<YYYYMMDD>.csv` + `<数据集>_latest.csv` + `<数据集>_<YYYYMMDD>.meta.json`。`_latest` 必须与当日份**逐字节相同**（md5 相等）。

**实测校验**：`checked=16 mismatch=0` —— 当前 16 组 latest 与当日份全部字节一致，规则成立。

### 3.1 各数据集真实列契约【实测表头】

| 路径 | 列数 | 行数(12-04) | 列名 |
|---|---:|---:|---|
| `trade_data/universe.csv` | **5** | 4,606 | `code,name,market,board,st` |
| `trade_data/quotes_latest.csv` | **9** | 4,606 | `code,name,last,prev_close,open,high,low,vol,amplitude` |
| `data_hub/标的池/universe_<d>.csv` | **6** | 4,606 | `code,name,market,board,st,delist_phase` |
| `data_hub/标的池/可交易池_<d>.csv` | **7** | **4,423** | `code,name,market,board,st,delist_phase,tradable` |
| `data_hub/收盘快照/snapshot_<d>.csv` | **16** | 4,606 | `code,name,last,prev_close,open,high,low,vol,amount,turnover_rate,vol_ratio,amplitude,float_mv,total_mv,pb,is_suspended` |
| `data_hub/资金流/moneyflow_<d>.csv` | **21** | 4,606 | `code,name,flow_last_date,main_net,main_net_status,main_net_5d,main_net_5d_status,main_net_20d,main_net_20d_pct,days_20d,main_net_60d,main_net_60d_pct,days_60d,d1_tx,d5_tx,wind_main_net_20d,wind_main_net_20d_pct,wind_days_20d,wind_main_net_60d,wind_main_net_60d_pct,wind_days_60d` |
| `data_hub/估值/valuation_<d>.csv` | **11** | 4,606 | `code,name,pe_ttm,pe_pct,pb,pb_pct,ps_ttm,ps_pct,dv_ratio,as_of_date,src` |
| `data_hub/估值/pct_local_<d>.csv` | **9** | 4,606 | `code,name,pe_ttm,pe_pct_5y,pe_n,pe_reliable,as_of_date,src,note` |
| `data_hub/估值/pct_watchlist_<d>.csv` | **15** | **35** | `code,name,pe_pct_5y,pb_pct_5y,ps_pct_5y,dv_ratio,as_of,src,window,pe_ttm,pb,ps_ttm,pe_window_days,pb_window_days,ps_window_days` |
| `data_hub/财务/indicators/indicators_<d>.csv` | **33** | 4,606 | `code,name,report_date,report_name,eps,eps_ly,eps_ttm,eps_kcf,bps,np_ytd,np_ly,np_ttm,np_kcf_ytd,np_kcf_ttm,rev_ytd,rev_ly,rev_ttm,rev_yoy,np_yoy,kcf_yoy,roe_w,roe_kcf,net_margin,gross_margin,debt_ratio,cfps,close,pb,pe_ttm,pe_status,np_total,cf_to_np,cf_to_np_status` |
| `data_hub/财务/derived/derived_<期>.csv` | **16** | 16,756（3 个报告期 × 5,599 只） | `code,name,period,rev_q,cost_q,np_parent_q,deduct_q,kcf_q,gross_margin_q,rev_ytd,np_parent_ytd,deduct_ytd,kcf_ytd,np_qoq,deduct_qoq,rev_qoq` |
| `data_hub/基础资料/f10_<d>.csv` | **6** | 4,606 | `code,name,industry,boards,listing_date,province` |
| `data_hub/行情索引/price_index_<d>.csv` | **6** | 4,606 | `code,name,rows,first_day,last_day,last_close` |
| `data_hub/事件/lhb_<d>.csv` | 可选 | 最新到 20261201 | 龙虎榜（**稀疏，不可断言当日必有**） |
| `data_hub/政策/policy_<d>.csv` | 可选 | 最新到 20261201 | 政策（同上） |
| `data_hub/名单请求/pct_watchlist_<d>.txt` | — | **35** 只 | 纯文本，UTF-8-BOM，前 2 行 `#` 注释 |

### 3.2 三个必须写进契约的陷阱【实测】

1. **`universe.csv` 只有 5 列、无 `delist_phase`**。可交易池公式需要的 `delist_phase` 只在 `data_hub/标的池/universe_<d>.csv`（6 列）。契约必须标明「字段归属哪张表」，否则会像 12-04 那样读到 5 列中间态被补成 6 列 —— `check_daily.py:246-251` 的 `5.14` 就是为这件事加的。

2. **BOM 不统一**：`moneyflow_*.csv` 带 UTF-8 BOM，`snapshot_*.csv` 不带，`price_index_latest.csv` 带。`csv.DictReader` 读带 BOM 的文件会得到 `'\ufeffcode'`，按 `row["code"]` 取直接 `KeyError`。**所有读取必须经 `data/csvio.py` 统一用 `encoding='utf-8-sig'`**，禁止裸 `open()`。

3. **`valuation_*.csv` 的 `pe_pct` 整列空**（0 个非空），meta 明写「分位未取，pct_coverage 0」。按 `check_daily.py` 的 `5.12` 规则「整列空必须进 gaps」，这一列必须登记进 gaps，**不许 `fillna(0)`**。真正的分位在 `pct_local_*.csv` 的 `pe_pct_5y`（非空 3,158 只，`reliable_1 2,214 / reliable_0 2,392 / n_lt_1000 2,161`）。

### 3.3 meta.json 统一字段

每个数据集一份，必须具备：

| 字段 | 含义 | 断言 |
|---|---|---|
| `as_of` | 数据实际所属交易日 | 必须等于文件名日期 |
| `generated_at` | 生成时间 | 不得晚于 CSV 的 mtime（`check_daily.py:452` 的 `5.5`） |
| `rows` | 行数 | 必须等于 CSV 实际数据行数 |
| `source` | 数据源说明 | 必填，用于口径追溯 |
| `gaps` | 缺口清单 | `total_in_file` 必须等于该 meta 指向的 gaps 文件 `len(gaps)` |

**实测样本**（`标的池/可交易池_20261204.meta.json`）：`rows 4606`…`tradable_count 4423`、`pool_formula "universe - st - delist_phase"`、`st_count 181`、`delist_phase_count 2`、`delist_phase_codes ["002731","301139"]`、`st_by_board {创业板 41, 沪主板 66, 深主板 74}`、`md5_match true`。

---

## 四、状态机

### 4.1 持仓生命周期

```
[空仓] --买入(挂单成交)--> [持有·T+1锁定] --次日--> [持有·可卖]
                              |                      |
                              |                      +--止损甲触发(3日收盘<结构位)--> [待卖出·次日开盘]
                              |                      +--止损乙触发(最低<=成本×0.95)--> [当日卖出]
                              |                      +--止盈--> [卖出·不进禁买期]
                              |                      +--止损--> [卖出·进5日禁买期]
                              v
                         [禁买期 5 交易日] --> [空仓]
```

**关键约束**：
- **T+1**：买入当日不得卖。乙在买入当日触发则记触发日、执行顺延 T+1 开盘；甲从买入日起算，买入日为第 1 日（需求 §4.3）。
- **甲的执行价是次一交易日开盘价**，不是当日收盘价 —— 这是「收盘确认、次日开盘执行」，需求原文。
- **乙的执行价 = 5% 线价**；若开盘已低于 5% 线，则按开盘价。
- **同日同时满足甲乙按乙记**（乙更严格）。
- **丙·禁买期**：止损类离场后同一代码 5 个交易日内不得买，离场日计第 1 日，第 6 日可买；止盈不进。

### 4.2 挂单状态机（模拟盘）

```
[计划] --次日开盘--> [挂出]
   [挂出] --买单: 当日最低 <= 挂单价--> [成交@挂单价]
   [挂出] --卖单: 当日最高 >= 挂单价--> [成交@挂单价]
   [挂出] --未触及--> [作废] --次日重挂--> [挂出]
```

需求口径原文。**判定必须用当日 high/low，不能用 close**。

> **补注（用户 2026-12-15 00:09 拍板）**：上图是需求原文的语义图，**不新增表**——「计划」与「挂出」的承接载体是**上一交易日 `trader_<id>_<d>.json` 的 `orders`**（新表路线作废、不用迁移 `015`）；`[作废] --次日重挂--> [挂出]` 的**重挂价沿用原挂单价**、不设 N 日上限（图中「作废」只表示**当日**该笔失效、计划本身延续，不是计划终止）；**执行日停牌视同未触及、顺延**；买单**开盘即低于挂单价仍按挂单价成交**（「成交@挂单价」无例外）。逐条见 `contracts/ledger-write-contracts.md` §2.4.6。

> **补注（2026-12-15 W237）**：上图是**语义图，不是可执行入口**——`[挂出] → [成交]/[未触及]` 这一跳在契约里由命令 15 `settle-orders` 承接（`contracts/cli-contracts.md` §15），未触及与停牌的承接载体是独立文件 `orders_carry_<id>_<d>.json`（`contracts/ledger-write-contracts.md` §2.4.7.6，**不改本节「不新增表」的结论**：那是文件不是表）。本节状态图**不承担「谁读上一交易日 orders」的定义**，读法只在 §2.4.7。

---

## 五、派生量计算规范（唯一实现，不许各模块各算）

| 量 | 公式 | 陷阱 |
|---|---|---|
| ATR14 | Wilder：前 14 均值做种子，`atr = (atr*13 + t)/14` | 种子不能省；用简单均值替代会系统性偏小 |
| 止损价 | `round(last - 2*ATR14, 2)` → 存分 | 必须 `Decimal.quantize(0.01, ROUND_HALF_UP)`，禁内置 `round()` |
| 5% 线 | `cost_px * 0.95` | 用**含费**成本价 |
| 涨跌停价 | `Decimal(str(prev_close)) * (1 ± pct)` 后 `quantize(Decimal('0.01'), ROUND_HALF_UP)` | **禁止内置 `round()`**，它是银行家舍入，9.225 会得 9.22 而非 9.23 |
| 涨停判定 | `close == high and close >= 涨停价` | 两个条件都要 |
| 跌停判定 | `close == low and close <= 跌停价` | 两个条件都要 |
| 板块幅度 | 创业板 20%，主板 10% | 取可交易池的 `board` 列 |
| 换手率（左长） | `turn[i] = vol*100/(float_sh*1e4)*100`，`float_sh = float_mv/last` | 单位换算两层，极易错 |
| 距 52 周高（R_S） | `dist = last / hi52 - 1` | 淘汰线是 `dist < -0.03`，**不是全市场分位前 20%**（该标签 2026-12-02 已废） |
| 棘轮 | 见 §2.4 | 只上不下，`1e-9` 容差判新高 |

### 5.0 涨跌停价的唯一实现（C-06 契约缺口补齐）

上表「涨跌停价」一行只给了公式，没钉死函数名与 `pct` 的正负语义，导致测试只能按实现反推（`docs/测试/第二批补充用例报告_20261205.md:189-193`）。补为可判定契约：

```python
def limit_prices(prev_close: str, pct: str) -> tuple[Decimal, Decimal]:
    """返回 (涨停价, 跌停价)。"""

def board_price_limit_pct(board: str) -> str:
    """可交易池 board 列 → 涨跌幅幅度字符串。"""
```

| 契约项 | 规定 | 依据/反例 |
|---|---|---|
| 函数名与签名 | `limit_prices(prev_close: str, pct: str) -> tuple[Decimal, Decimal]` | 入参一律**字符串**，不用 float；实现见 `stockgroup/data/contracts.py:42` |
| `pct` 语义 | **板块涨跌幅正值**（主板 `'0.10'`、创业板/科创板 `'0.20'`），**跌停由函数内部取负**，调用方不得传负数 | 传 `'-0.10'` 会得到 `(9.05, 11.06)`，两个返回值对调，等于把涨停当跌停——见下方实测 |
| 返回顺序 | **`(涨停价, 跌停价)`**，先涨后跌，不可对调 | 调用方按元组下标取值，顺序即契约 |
| 舍入 | `quantize(Decimal('0.01'), ROUND_HALF_UP)`，**禁内置 `round()`** | `10.05×1.1` 交易所口径 `11.06`，内置 `round()` 得 `11.05` |
| 板块幅度映射 | `board_price_limit_pct(board)` → `'0.20'`（创业板、科创板）/ `'0.10'`（其余含北交所） | 未知板块按 10% 保守处理，宁紧不松 |

**实测证据（2026-12-05，`python -c` 直接调用）**：

```
limit_prices('10.05', '0.10')  = (Decimal('11.06'), Decimal('9.05'))
limit_prices('9.225', '0.10')  = (Decimal('10.15'), Decimal('8.30'))
limit_prices('10.05', '-0.10') = (Decimal('9.05'), Decimal('11.06'))   ← 反证：负 pct 会让涨跌对调
board_price_limit_pct('创业板') = 0.20 ; board_price_limit_pct('沪主板') = 0.10
signature = (prev_close: 'str', pct: 'str') -> 'tuple[Decimal, Decimal]'
```

### 5.1 元 ↔ 分 的唯一换算层（`data/money.py`）

规范 1.6 与 3.2-11 要求「金额只整数分」。外部 CSV 里全是**元**（`205173.27`、`3140.055`），所以必须有一处专门做 `元 → 分`，禁止各模块各写 `int(x * 100)`。

```python
"""
金额换算模块。

只负责元与分之间的整数换算，不做任何业务判定；不处理比率类字段（如 PE、PB、换手率），
那些字段保留原始 REAL 精度，详见 README「精度分界」一节。
"""

from decimal import Decimal, ROUND_HALF_UP

# 一元的分数表示；换算的乘数基准，写成常量避免各处出现魔法数 100
CENTS_PER_YUAN: int = 100


def yuan_to_cents(value: str | float | Decimal) -> int:
    """
    把元金额换算为整数分。

    副作用：无（纯函数，不修改入参，不读写外部状态）。

    Args:
        value: 元金额，可为 CSV 原始字符串、float 或 Decimal；必须能表示为不超过两位小数的金额。

    Returns:
        整数分；输入为空字符串或 None 时应由调用方先处理，本函数不接受空值。

    Raises:
        ValueError: 当输入无法解析为数字时抛出。
        ArithmeticError: 当金额小数位超过两位且无法精确表示为分时抛出。
    """
    amount = Decimal(str(value))
    return int((amount * CENTS_PER_YUAN).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def cents_to_yuan(amount_cents: int) -> Decimal:
    """
    把整数分还原为元，供报告渲染使用。

    副作用：无（纯函数）。

    Args:
        amount_cents: 整数分金额。

    Returns:
        精确到两位小数的 Decimal 元金额；不做四舍五入以外的任何加工。

    Raises:
        TypeError: 当入参不是 int 时抛出（float 会静默丢精度，必须拒绝）。
    """
    if not isinstance(amount_cents, int):
        raise TypeError(f"分金额必须是 int，收到 {type(amount_cents).__name__}")
    return (Decimal(amount_cents) / CENTS_PER_YUAN).quantize(Decimal("0.01"))
```

**精度分界（必须写进 README，否则后人会把 PE 也压成分）**【实测】：

| 字段类型 | 实测小数位 | 存法 | 依据 |
|---|---|---|---|
| 个股价格（open/high/low/close/last/prev_close）、成交额、市值、止损价、吊灯线 | 1~2 位；**`trade_data/daily` 全池 4,606 只、2026-12-10 实测 11,600,480 个价格单元格，转分有损 0 个** | **存整数分** | 个股日 K 压成分无损，`dist` 阈值翻转实测 0/0 |
| **ETF 价格**（`trade_data/etf`、`snapshot_etf`） | **3 位**（如 `1.7050`、`0.837`） | **存整数分，按 `ROUND_HALF_UP` 截断，有损** | ⚠️ **W139 实测订正**：`etf` 12,800 个价格单元格里 **11,330 个（88.52%）转分有损**；`index` 15,360 个零有损。`bar` 表既有行为即截断（`etf/159915` 首行 `1.7050` → `170` 分）。是否改存 4 位小数整数见回执未决项 ③ |
| `pe_ttm` | `dp_hist={1:9, 2:29, 3:442, 4:4126}` | **保留 REAL** | 真有 3~4 位小数，压成分会丢精度 |
| `pe_pct_5y` | `dp_hist={1:43, 2:33, 3:319, 4:2763}` | **保留 REAL** | 同上 |
| `pb` / `ps_ttm` / `dv_ratio` / `turnover_rate` / `vol_ratio` / `amplitude` | 1~2 位 | 保留 REAL | 属于比率，不是金额，规范 1.6 只管金额 |

**`moneyflow` 的 `main_net` 系列是「万元」**（实测 `-36713.8` 表示 −3.67 亿）。**W139 定稿已改为入库**（`moneyflow` 表，迁移 `008`），故须先统一到分再存 `_cents`：源万元 × `1e6` 即得整数分，实测最大值 `main_net_60d` 1.683e12 分，INT64 内安全。换算一律走 `money.py`，**禁止各模块各写 `int(x * 1e6)`**——与元改分同一条规矩。逐列归类见 §2.9.11。

---

## 六、数据量与容量

### 6.1 全量（12-04 实测值）
| 项 | 12-04 实测值 |
|---|---:|
| 全池证券数 | 4,606 |
| 可交易池 | **4,423**（4,606 − 181 ST − 2 退市整理） |
| 日 K 文件数 | 4,606（daily）+ 5（etf）+ 6（index）= **4,617** |
| 日 K 总行数 | **不写死**（2026-12-04 时点为 2,899,492 + 3,200 + 3,840 = 2,906,532；12-09 时点 2,907,003）。判据见 `docs/运维/替换顺序表_20261208.md` §3.1：逐只与源 CSV 相等、重复组 = 0、幂等、冻结单日锚点 12-04 = 4,602 |
| 单只日 K 根数（daily） | min **32** / median **640** / max 640；**<130 根 23 只** |
| SQLite 库大小（合规版 + kind） | **409.2 MB** |
| SQLite 灌库耗时（合规版 + kind） | **82.67 s** |
| data_hub 文件数 | 717（需求记录值；12-04 未重数） |
| 单日增量 | 约 4,600 行（每只一根） |

**「日 K < 130 根即剔」这条断言会真实剔到股票**：实测 min 32 根（次新股），不能假设都满 640。R_S 漏斗 12-03 实测因此剔 22 只。

### 6.2 历史迁移的四段边界（用户 2026-12-05 拍板全量迁，但不是全区间齐全）

**日 K 是 640 根滚动窗口的逐股快照，且窗口以每只股票自己的最后交易日为右端**。实测（`bench_kind.sqlite`）：`MIN(trade_date)` = **2023-11-28**，但那天只有 **1 只**（`002731`，2026-11-12 起停牌，640 根窗口整体前移到 2023-11-28）；2024-04-17 之前 92 个交易日合计 **4,349 行**、单日最多 **726 只**；2024-04-17 当天 **4,447 只**，此后 640 个交易日单日最少 **4,425 只**。起始日分布：`<2024-04-17` 727 只、`=2024-04-17` 3,722 只、`>2024-04-17` 157 只。取数上限由 `tools/build_trade_data.py:286`（`raw_kline(..., 640)`）与 `:433`（`pubdata.kline(c, days=640)`）决定，**2023-11-28 之前磁盘上没有、接口也拉不回**。

→ **写任何截面统计都必须加「最近 640 个交易日」这个下界**，否则早期那 92 天的几十只股票会把分母拉错（这正是「反完美结果」要防的那类错）。**该下界必须现算、不得写死日期**（2026-12-14 依 W102 缺陷 2 改）：`2024-04-17` 是 2026-12-04 时点的值，2026-12-09 时点已漂到 `2024-04-22`，每推进 1 个交易日必漂 1 天。稀疏尾巴照迁入库留证，但不参与回放。

| 段 | 区间 | 交易日 | 层 | 可跑什么 |
|---|---|---:|---|---|
| **A 完整层** | 2026-11-23 ~ 2026-12-04 | 10（全层齐全 8） | 日K + 4 核心表 + 估值 + 财务 + 分位 + 名单 | 全部策略与十判据，可作验收基准 |
| **B 核心层** | 2026-11-06 ~ 2026-11-20 | 11 | 日K + 4 核心表（+ 部分估值/财务） | R_S / 左长五门 / 右交形态；M1、P3 无分位需跳过并标「无源」 |
| **C 纯行情层** | 2024-04-17 ~ 2026-11-05 | 619 | 只有日 K，但**是全池截面**（单日 ≥4,425 只） | 只做技术面回放（ATR / 颈线 / 形态 / 防线位置） |
| **C− 稀疏尾巴** | 2023-11-28 ~ 2024-04-16 | 92 | 只有个别股票日 K（合计 4,349 行、单日最多 726 只） | **不回放**，仅入库留证；所有截面查询加「最近 640 个交易日」下界（**现算，不写死日期**；本行 4,349/726 是 2026-12-04 时点记录，2026-12-09 已漂到 2,611/406） |

各数据集实际有日期份数（实测，`probe_gaps.py` 按 20261106~20261204 的 21 个交易日核）：`universe/snapshot/moneyflow/price_index` 各 **21**（全齐）、`valuation` **19**（缺 20261202/20261203）、`indicators` **19**（同两日）、`f10` **12**、`pct_watchlist` **18**（缺 20261106/20261109/20261202）、`lhb` **18**（止 20261201）、`policy` **6**（目录有 8 个日期，其中 20261108 周日、20261121 周六不在交易日历）、**`pct_local` 仅 8（20261123 起，缺 20261202/20261203）**。→ **11 张表全齐只有 5 天**（实测交集 `20261124/25/27/30`、`20261201`），去掉两张稀疏可选表（lhb/policy）是 **11 天**；4 张核心表齐全 21 天。A 段区间内 10 个交易日里**全层齐全只有 8 天**。缺口记录合计 **47** 条。

> **口径锁定（W139，2026-12-10）**：`days_all_tables=5` 与 `gaps_written=47` 只在**上表这 11 类**口径下精确成立，这两个数是 `plan.md:239` 与 `contracts/cli-contracts.md:140/145` 的验收锚点，**不得改动**。`data_hub/` 磁盘上实有 17 类带交易日期的数据集（另 6 类按报告期命名），其余 6 类（`tradable_pool`/`snapshot_etf`/`event_audit`/`event_bank`/`event_block`/`event_connect`）**照建表、照入库、照记缺口，但不进 `days_all_tables` 判定集合**。三套口径的实测对比（11 类 5 天/47 条、13 类 8 天/36 条、17 类 5 天/60 条）与推荐见 §2.9.12；口径是否放宽属用户拍板范围（回执未决项 ①）。

对入库的影响：
- `bar` 表全量灌（2026-12-04 时点 **2,906,532 行** = daily 2,899,492 + etf 3,200 + index 3,840；行数随交易日增长、**不作判据**），一次 `ingest --all`，该时点实测 82.67 s / 409.2 MB（12-09 时点 94.81 s / 409.3 MB）；其中 C− 段那 92 天稀疏尾巴（4,349 行）照迁不剔。
- **etf 与 index 与 daily 同码不同物**（`000001`/`000852`/`000905`），入库必须带 `kind`；只查个股的语句一律加 `WHERE kind='daily'`，否则会把指数价当股票价算。
- `valuation_percentile` 表只会有 **8 个 `as_of`**；更早日期必须写 `missing_reason='no_source'` 的缺口记录，**不许留空当 0，不许用后一日分位回填**。
- 账本重放的逐笔可复算起点是 **2026-11-23**（A 段起点）；20261021~20261104 共 11 天只有简报、无对应行情 CSV，只能做总资产结果比对。

---

## 七、待用户确认的数据问题

> 全局总表见 `README.md` §3（含「卡住哪个模块 / 是否阻塞开工 / 归属谁定」）。本章只保留数据层相关的 Q-11/Q-12/Q-13/Q-19/Q-20。

1. **`delist_phase` 字段归属**：`trade_data/universe.csv` 没有，只有 `data_hub/标的池/universe_<d>.csv` 有。是否要把 `trade_data/universe.csv` 扩到 6 列？（Q-11）
2. **`valuation_*.csv` 的 `pe_pct` 整列空**：是永久不取（Wind 单批 ≤6 只不可行），还是后续补？决定契约里这条是「登记 gaps」还是「必须非空」。（Q-12）
3. **事件/政策数据集的最新日明显滞后**（`lhb_latest` 停在 20261201）：确认它们属可选数据集、不参与当日完整性门禁。（Q-13）
4. **交易日字段是否要加 `_at` 后缀**（`trade_date` → `trade_date_at`）：规范 1.6 的「时间字段 `_at` 后缀」字面适用于时刻，日期字段是我判断可从宽，需规范负责人确认。（Q-19）
5. **`account.id` 用可读标识 `'rightlong'` 还是 UUID**：规范允许 `TEXT PRIMARY KEY` 存 UUID 但未禁止业务键；我选了可读标识以便产物文件名与账户对应，需确认是否违规。（Q-20）
6. ~~**`bar` 表体积从 193.2 MB 涨到 372.2 MB、灌库从 19.18 s 涨到 64.67 s 是否接受**~~ → **已接受**：用户 2026-12-05 原话「体积与灌库耗时翻倍接受，历史数据全量迁移」。最终形态（合规版 + `kind` 列）为 **409.2 MB / 82.67 s**，验收线定灌库 < 180 s、库 < 500 MB。（原 Q-21）
7. ~~**历史迁移的区间不齐是否可接受**~~ → **已拍板（用户 2026-12-05）**：按推荐口径执行——A/B/C/C− 四段；截面统计强制 `trade_date >= '2024-04-17'`；无分位日按 B 段口径跑并标「无源」。全量迁的是**磁盘上存在的数据**，行情 `MIN(trade_date)`=2023-11-28 但只有 1 只（002731 停牌前移窗口），此前 92 天合计 4,349 行；`pct_local` 只有 8 天；10 表全齐只有 5 天。详见 §6.2 与 `plan.md`「历史数据全量迁移」章。（Q-25）

## 八、界面数据接入的只读产物与读取器契约（W115/W276 一次性豁免新增）

> 本节由开发经理一次性豁免（仅 W115/W276 有效，不自动继承后续单）新增，用于固化门禁明细落盘结构与 UI 只读读取器的返回字段。权威 data-model 在本文件（非 `contracts/` 下）。既有章节不受本节影响。

### 8.1 门禁明细产物 `data/outputs/<YYYYMMDD>/gates_<YYYYMMDD>.json`

- 落盘时机：阶段「全轮校验」门禁阶段结束即写；门禁失败时**先写 gates json，再写 FAILED.json**。
- 顶层字段：`as_of`（`YYYY-MM-DD`）、`generated_at`（UTC，`%Y-%m-%d %H:%M:%S`）、`items`（数组）。
- `items` 每项字段：
  - `key`：八项固定键，顺序 `team_equations|tier_sum|funnel|ten_criteria|attachment_md5|copies_md5|stop_count|ban_period`。
  - `label`：门禁中文名。
  - `status`：三值枚举 `PASS|FAIL|DEFERRED`。`PASS`=已复核且通过；`FAIL`=已复核且不通过（阻断下游）；`DEFERRED`=本次未要求复核（UI 显示中性「未复核」，非红）。
  - `message`：门禁原文说明，逐字保留，不改写。
  - `blocks_downstream`：`bool`。逐项按 `gate_item.status == ITEM_FAIL` 推导——只有 `FAIL` 阻断下游，`DEFERRED` 不阻断（该属性在 `GateResult`，`GateItem` 本身无此字段）。
  - `stage`：门禁所属阶段名。
- 失败或异常时：八项全部记 `DEFERRED`，`message` 写明原因，文件仍落盘。

### 8.2 UI 只读读取器字段契约（`stockgroup/ui/sources.py`）

六个读取器全部返回 `{"ok": bool, ...}`，异常内部消化、`ok=False` 体现，绝不向上抛、绝不写盘。

- `read_holdings_detail()` → `{ok, rows, price_date, error}`。`rows` 每项含 `code/account_id/account_name/trader/name/qty/cost_total_cents/cost_px_cents/stop_price_cents/neckline_cents/buy_date/last_cents/market_value_cents/profit_cents`；`price_date` 取 `MAX(trade_date) FROM bar WHERE kind='daily'`；某票当日无 bar 行时 `last_cents/market_value_cents/profit_cents` 为 `null`（不补 0）；金额一律整数分。
- `read_trades(as_of)` → `{ok, rows, dates, error}`。取 `trade_date <= as_of` 最近 6 个不同交易日（含当日，非交易日自然前移）全部流水，`dates` 为该交易日倒序列表，`rows` 为 trade 表 15 字段（`id/account_id/code/name/side/qty/price_raw_cents/cost_total_cents/net_proceeds_cents/fee_cents/tax_cents/trade_date/op_type/reason/close_reason`）。
- `read_screen(as_of)` → `{ok, as_of, main, m1_mode, pool, funnel, error}`。取 `data/outputs/<d>/screen_<d>.json`；`main` 为 `A/B/C/D/sum` 五档，`m1_mode` 为 `full/lite/none/none_no_source/none_suspended` 五字段，`pool` 为整数总计；`funnel` 为**六层漏斗列表**（不是字典），每项形状 `{stage, in, out, dropped, reasons}`，与 `stockgroup/screener/tier.py::funnel_stages`（`:579`）输出逐层一致，顺序固定 ①「全池（含 ST 与退市整理）→ 可交易池」②「F 四项全过」③「M1 可判」④「M 过 2 项以上」⑤「P 任一项成立」⑥「A 档（M 全过 3 项 + P1 或 P2）」，每层 `dropped = in - out`、下一层 `in` 等于上一层 `out`（第 2 层 `reasons` 四条可重叠、之和 ≥ `dropped`；第 3~6 层成因互斥、之和 = `dropped`）。12-11 真库只读实测六层 in/out 链 = `4606 → 4422 → 300 → 278 → 144 → 122 → 35`（`data/tmp/w121_funnel_out.txt`，六层闭合与两条恒等式全 OK）。缺字段留 `null`；`funnel` 缺键或非列表时返回 `null`（不拿旧日期顶替、不补 0）；文件缺失时 `ok=False`、`main/m1_mode` 为空字典。**现状差异**：已落盘的 `screen_*.json`（20261204/1207/1209/1211/1220）**均无 `funnel` 键**，原因是这些产物生成于 W121 提交 `ea0942d`（2026-12-20 01:09）之前。`funnel_stages` 的调用方是 `stockgroup/cli/commands.py:54`（import）与 `:802-803`（`if getattr(result, "rows", None) is not None:` 才 `payload["funnel"] = funnel_stages(result, pool_raw)`），**重跑 `screen` 即写入该键**；对上述旧产物读取器返回 `null`，UI 按 `stockgroup/ui/render.py:1060 _funnel_block` 的空态呈现。
- `read_trader_plans(as_of)` → `{ok, traders, error}`。取三份 `trader_<id>_<d>.json`（`id` 取 `config.ACCOUNT_IDS`）；每个 trader 条目含 `trader_id/ok/trader/as_of/summary/sell_orders/buy_orders/error`；卖出单保留 `op_type/close_reason`，买入单保留 `plan`；单份缺失只在对应条目记 `error`，三份全缺时 `ok=False`、`error="三位交易员计划均未落盘"`。
- `read_gates(as_of)` → `{ok, as_of, generated_at, items, error}`。原样透传 8.1 的 `as_of/generated_at/items`（含每项 `status` 三值、`blocks_downstream`、`stage`、`message` 原文）；缺失时 `items=[]`、`error` 含「当日门禁明细未落盘」。
- `read_equity_series()` → `{ok, points, error}`（实现 `stockgroup/ui/sources.py:833`）。读 `equity_curve` 表，不做逐账户快照、按交易日合计：`SELECT e.trade_date, SUM(e.total_asset_cents), SUM(a.principal_cents) FROM equity_curve e JOIN account a ON a.id = e.account_id GROUP BY e.trade_date ORDER BY e.trade_date`。`points` 每项 `{date, total_asset_cents, nav_pct}`：`date` 为 `'YYYY-MM-DD'`、按日期升序，`total_asset_cents` 为整数分（三账户合计），`nav_pct` 为 `Decimal` 计算、`ROUND_HALF_UP` 两位的字符串（如 `"-1.23%"`）。净值分母取 `account.principal_cents` 的**库内实时合计**（不写死常量；2026-12-20 实测三账户各 20,000,000 分，合计 **60,000,000 分**）。表空、库不存在、表未建或本金合计 ≤ 0 时 `ok=False`、`points=[]`、`error` 以「净值序列尚未落库」开头，不编造时间序列、不用总资产快照顶替。
