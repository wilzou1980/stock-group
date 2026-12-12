-- 派生层建表迁移（W144 落地）：内容逐行取自
-- specs/001-stockgroup-pipeline/data-model.md §2.9（W139 于 2026-12-10 定稿），
-- 表清单：资金流与行情索引两表：moneyflow / price_index。
-- 可重复执行：建表与索引一律带 IF NOT EXISTS；灌库去重靠各表 uk_* 唯一索引。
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
