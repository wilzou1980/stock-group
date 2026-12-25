-- 口径版本表：新增一行 2026-12-25 快照取数口径变更（改口径一律新增行，不改旧行）。
-- 背景：2026-12-25 W4-b 起 snapshot 的八列（name + last/prev_close/open/high/low/vol/amplitude）
--       优先取当日归档 <src>/quotes_latest.csv，归档缺失时才回源实时；
--       回源时仍 Wind 五价首发、逐字段退腾讯。旧行 2026-12-04 wind_first_5cols_tencent_rest 保留不动。
-- 依据：docs/架构/派生层生产设计_20261223.md §3.1 行 4 两级取数；
--       specs/001-stockgroup-pipeline/contracts/hubbuild_snapshot.md（2026-12-25 新建）。
-- 可重复执行：INSERT OR IGNORE 靠唯一键 (effective_date, item) 去重。
INSERT OR IGNORE INTO caliber
    (effective_date, item, value, reason, affected_count, created_at, updated_at)
VALUES
    ('2026-12-25', 'snapshot_price_cols', 'archive_first_8cols_wind5_fallback',
     '快照八列（name+last/prev_close/open/high/low/vol/amplitude）自 2026-12-25 起改由当日归档优先，缺归档时 Wind 五价首发、逐字段退腾讯',
     4606, datetime('now'), datetime('now'));
