-- 派生层建表迁移（W144 落地）：内容逐行取自
-- specs/001-stockgroup-pipeline/data-model.md §2.9（W139 于 2026-12-10 定稿），
-- 表清单：估值三表：valuation / valuation_percentile / valuation_watchlist。
-- 可重复执行：建表与索引一律带 IF NOT EXISTS；灌库去重靠各表 uk_* 唯一索引。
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
