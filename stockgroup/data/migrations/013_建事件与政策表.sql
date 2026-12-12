-- 派生层建表迁移（W144 落地）：内容逐行取自
-- specs/001-stockgroup-pipeline/data-model.md §2.9（W139 于 2026-12-10 定稿），
-- 表清单：事件与政策六表：event_lhb / event_block / event_audit / event_bank / event_connect / policy。
-- 可重复执行：建表与索引一律带 IF NOT EXISTS；灌库去重靠各表 uk_* 唯一索引。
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
-- 单位陷阱：hold_market_cap 实测有 8 位小数的值（如 14.94），meta 未声明单位，
--   故保留 REAL 不转分，并在 §2.9.11 登记为待确认项。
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
    -- 持股市值，单位未在 meta 声明，原样存 REAL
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
