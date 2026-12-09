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
| 1.6 必备字段 | `id`、`created_at`、`updated_at` 三件套 | 七张表全有 | 已含在上条体积里 |
| 1.6 金额 | 金额存 `INTEGER`（分），字段名带 `_cents` 后缀 | 所有价格/金额字段改 `_cents`，元改分的换算只允许在 `data/money.py` 里做 | 价格无损：全池 11,597,968 个价格单元格，第 3、4 位小数**恒为 0**（实测），压成分不丢精度；`dist` 阈值翻转实测 `flip 0/0` |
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
    price_raw_cents       INTEGER NOT NULL,      -- 原始成交价，未扣费，单位：分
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

规范 3.1-5 要求「迁移脚本名 `<序号>_<中文短名>.sql`，序号连续不跳号」。本方案**五个**文件，序号从 001 起连排：

**⚠️ 路径前缀必须看清**：迁移脚本在**包内** `stockgroup/data/migrations/`，不是仓库根的 `data/migrations/`。仓库根的 `data/` 是运行期产物目录（`stockgroup.db`、`outputs/`），**不进 git**；包内 `stockgroup/data/` 是源码目录，**进 git**。两者同名不同物，`tools/check_sql.py` 默认扫包内路径、同时兼容根路径以免放错漏检。

| 序号 | 文件（仓库根相对） | 建了什么 | 可重复执行 |
|---:|---|---|---|
| 001 | `stockgroup/data/migrations/001_建行情表.sql` | `bar` + `uk_bar_kind_code_trade_date` + `idx_bar_trade_date` | 是（`IF NOT EXISTS`） |
| 002 | `stockgroup/data/migrations/002_建账户表.sql` | `account` + 三条初值 `INSERT OR IGNORE` | 是 |
| 003 | `stockgroup/data/migrations/003_建成交与持仓表.sql` | `trade` + `holding` + `ratchet` + `stopcount` + 五个索引 | 是 |
| 004 | `stockgroup/data/migrations/004_建口径表.sql` | `caliber` + 唯一索引 + **10 行 `INSERT OR IGNORE` 初值**（6 行 2026-12-05 拍板项 + 4 行历史 M1 漂移） | 是 |
| 005 | `stockgroup/data/migrations/005_给持仓加颈线价.sql` | `holding` 加一列 `neckline_cents INTEGER NOT NULL DEFAULT 0`（形态颈线价，0=无形态） | **否**（`ALTER TABLE ADD COLUMN` 在 SQLite 不支持 `IF NOT EXISTS`，靠执行器按 `schema_version` 版本号跳过已执行文件保证不重复） |
| 006 | `stockgroup/data/migrations/006_给成交加清仓原因.sql` | `trade` 加一列 `close_reason TEXT`（清仓原因枚举，5 项，见 §2.3；Q-36 拍板）**+ `CHECK` 约束** | **否**（同上，`ALTER TABLE ADD COLUMN` 靠执行器跳过；本机 SQLite 3.53.1 的 `ADD COLUMN` 带 `CHECK` 实测真实生效，无需重建表） |

> **006 尚未创建**（截至 2026-12-07 21:09 实测，`ls stockgroup/data/migrations/` 只有 `001`~`005`）。本行是**契约先行登记**，开发师实现时按以下三点对齐 §2.3：列名 `close_reason`、类型 `TEXT`、CHECK 措辞 `close_reason IS NULL OR close_reason IN ('主动止损','吊灯离场','ST强制','退市强制','逻辑失效')`。**注意书写形态**：`006` 只能用**列级内联 CHECK**（`ALTER TABLE trade ADD COLUMN close_reason TEXT CHECK (...)`），不能照抄 §2.3 `CREATE TABLE` 里的 `CONSTRAINT ck_trade_close_reason CHECK (...)` 表级命名约束——后者在 `ALTER` 里是语法错误（实测 `near ",": syntax error`）。**允许的差异只有「约束有没有名字」，列名/类型/5 项字面量必须完全一致。** **4 项 vs 5 项待用户确认，见 §2.3。**

> **005 为什么不写成幂等**：001~004 都是 `CREATE TABLE IF NOT EXISTS` / `INSERT OR IGNORE`，重跑无害；005 是 `ALTER TABLE ADD COLUMN`，SQLite 没有 `ADD COLUMN IF NOT EXISTS` 语法，重跑必然报 `duplicate column name`。**因此它依赖执行器的一次性保证**——`stockgroup/data/db.py:227` 起按文件名排序遍历、`:233-237` 先查 `schema_version` 表有没有该 `version`，有则 `continue` 跳过整个文件。这不是新机制，是读取现有机制；执行逻辑一行没改。

**执行器契约**：`stockgroup/data/migrations/run.py` 按文件名排序逐个执行，每个文件包在**一个 `BEGIN IMMEDIATE` 事务**里（规范 3.1-2），失败即整文件回滚并抛 `MigrationError`。已执行记录写在 `schema_version` 表（`version INTEGER PRIMARY KEY`、`file_name TEXT`、`applied_at TEXT`），重复执行同一文件时按 `version` 跳过。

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
| 价格（open/high/low/close/last/prev_close）、成交额、市值、止损价、吊灯线 | 1~2 位；**全池 11,597,968 个价格单元格的第 3、4 位恒为 0** | **存整数分** | 压成分无损，`dist` 阈值翻转实测 0/0 |
| `pe_ttm` | `dp_hist={1:9, 2:29, 3:442, 4:4126}` | **保留 REAL** | 真有 3~4 位小数，压成分会丢精度 |
| `pe_pct_5y` | `dp_hist={1:43, 2:33, 3:319, 4:2763}` | **保留 REAL** | 同上 |
| `pb` / `ps_ttm` / `dv_ratio` / `turnover_rate` / `vol_ratio` / `amplitude` | 1~2 位 | 保留 REAL | 属于比率，不是金额，规范 1.6 只管金额 |

**`moneyflow` 的 `main_net` 系列是「万元」**（实测 `-36713.8` 表示 −3.67 亿），若入库也须先统一到分再存 `_cents`，但**当前方案不把这些列入库**（只进 CSV 契约与内存计算），故不涉换算。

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

→ **写任何截面统计都必须加 `WHERE trade_date >= '2024-04-17'`**，否则早期那 92 天的几十只股票会把分母拉错（这正是「反完美结果」要防的那类错）。稀疏尾巴照迁入库留证，但不参与回放。

| 段 | 区间 | 交易日 | 层 | 可跑什么 |
|---|---|---:|---|---|
| **A 完整层** | 2026-11-23 ~ 2026-12-04 | 10（全层齐全 8） | 日K + 4 核心表 + 估值 + 财务 + 分位 + 名单 | 全部策略与十判据，可作验收基准 |
| **B 核心层** | 2026-11-06 ~ 2026-11-20 | 11 | 日K + 4 核心表（+ 部分估值/财务） | R_S / 左长五门 / 右交形态；M1、P3 无分位需跳过并标「无源」 |
| **C 纯行情层** | 2024-04-17 ~ 2026-11-05 | 619 | 只有日 K，但**是全池截面**（单日 ≥4,425 只） | 只做技术面回放（ATR / 颈线 / 形态 / 防线位置） |
| **C− 稀疏尾巴** | 2023-11-28 ~ 2024-04-16 | 92 | 只有个别股票日 K（合计 4,349 行、单日最多 726 只） | **不回放**，仅入库留证；所有截面查询加 `trade_date >= '2024-04-17'` |

各数据集实际有日期份数（实测，`probe_gaps.py` 按 20261106~20261204 的 21 个交易日核）：`universe/snapshot/moneyflow/price_index` 各 **21**（全齐）、`valuation` **19**（缺 20261202/20261203）、`indicators` **19**（同两日）、`f10` **12**、`pct_watchlist` **18**（缺 20261106/20261109/20261202）、`lhb` **18**（止 20261201）、`policy` **6**（目录有 8 个日期，其中 20261108 周日、20261121 周六不在交易日历）、**`pct_local` 仅 8（20261123 起，缺 20261202/20261203）**。→ **10 张表全齐只有 5 天**（实测交集 `20261124/25/27/30`、`20261201`），去掉两张稀疏可选表（lhb/policy）是 **11 天**；4 张核心表齐全 21 天。A 段区间内 10 个交易日里**全层齐全只有 8 天**。缺口记录合计 **47** 条。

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
