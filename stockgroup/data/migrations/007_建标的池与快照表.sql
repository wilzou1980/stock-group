-- 派生层建表迁移（W144 落地）：内容逐行取自
-- specs/001-stockgroup-pipeline/data-model.md §2.9（W139 于 2026-12-10 定稿），
-- 表清单：标的池与快照四表：universe / tradable_pool / snapshot / snapshot_etf。
-- 可重复执行：建表与索引一律带 IF NOT EXISTS；灌库去重靠各表 uk_* 唯一索引。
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
