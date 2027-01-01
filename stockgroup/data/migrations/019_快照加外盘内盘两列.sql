-- 收盘快照加「外盘/内盘」两列（W329 落地）：snapshot 与 snapshot_etf 各加 outer_vol / inner_vol。
-- 创建时间：2027-01-01。
-- 依据：docs/需求/需求_20270101_收盘快照外盘内盘两列.md（A-06）；specs/001-stockgroup-pipeline/data-model.md §2.9.2。
-- 口径：两列取腾讯 qt.gtimg 同一次请求的 f7（外盘）/ f8（内盘），单位手，×100 换成股（与 vol 同单位同口径），
--   0 为真值、取不到留空、停牌行留空；自 2027-01-04 起随 CSV 新形态（snapshot 18 列 / snapshot_etf 20 列）产出入库。
-- 可重复执行：SQLite 的 ADD COLUMN 不支持 IF NOT EXISTS，改由迁移执行器保证同一文件只跑一次
--   （stockgroup/data/db.py 按 schema_version 表跳过已执行的版本号），故本文件 DDL 不幂等；
--   口径行用 INSERT OR IGNORE 靠唯一键 (effective_date, item) 去重。
-- 历史份：2027-01-04 之前的 CSV 只有旧形态，灌库时两列无此字段，写 NULL（不回填历史，见需求 U-2）。

-- 个股快照外盘量，单位：股；旧份与取不到时为 NULL
ALTER TABLE snapshot ADD COLUMN outer_vol INTEGER;

-- 个股快照内盘量，单位：股；旧份与取不到时为 NULL
ALTER TABLE snapshot ADD COLUMN inner_vol INTEGER;

-- ETF 快照外盘量，单位：股；旧份与取不到时为 NULL
ALTER TABLE snapshot_etf ADD COLUMN outer_vol INTEGER;

-- ETF 快照内盘量，单位：股；旧份与取不到时为 NULL
ALTER TABLE snapshot_etf ADD COLUMN inner_vol INTEGER;

-- 口径版本表：登记 2027-01-04 快照新增外盘/内盘两列（改口径一律新增行，不改旧行）。
-- 影响只数无法量化（两列自生效日才开始产），affected_count 留 NULL，不写 0 冒充「影响 0 只」。
INSERT OR IGNORE INTO caliber
    (effective_date, item, value, reason, affected_count, created_at, updated_at)
VALUES
    ('2027-01-04', 'snapshot_outer_inner_vol', 'tencent_qt_f7_f8_lots_times_100',
     '收盘快照（个股 snapshot 18 列 / ETF snapshot_etf 20 列）自 2027-01-04 起末尾加 outer_vol、inner_vol 两列：取腾讯 qt.gtimg 同一次请求 f7（外盘）/ f8（内盘），单位手×100 转股；0 为真值、取不到留空、停牌行为空；历史份不回填',
     NULL, datetime('now'), datetime('now'));
