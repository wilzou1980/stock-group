-- 口径版本表：每次口径变更一行，供 caliber-diff 判定两日是否可比。
-- 创建时间：2026-12-05；本脚本同时落库 10 行初值（6 行 2026-12-05 拍板项 + 4 行历史 M1 漂移）。
-- 依据：specs/001-stockgroup-pipeline/data-model.md §2.7 第 281~330 行；
--       docs/决策/拍板记录_20261205_需求待确认项.md §六；需求 §7。
-- 可重复执行：建表与索引均带 IF NOT EXISTS，初值插入用 INSERT OR IGNORE 靠唯一键去重。
CREATE TABLE IF NOT EXISTS caliber (
    -- 自增主键
    id                 INTEGER PRIMARY KEY,
    -- 该口径生效日，日期型 'YYYY-MM-DD'；取值规则是「<= 目标日的最新一行」为该日有效口径
    effective_date     TEXT    NOT NULL,
    -- 口径项名称，小写蛇形，如 'm1_20d_source'、'snapshot_price_cols'
    item               TEXT    NOT NULL,
    -- 该项在该生效日的取值，如 'wind_primary_east_fallback'
    value              TEXT    NOT NULL,
    -- 为什么改；会进复盘简报第六节
    reason             TEXT    NOT NULL,
    -- 影响只数；无法量化时留空（NULL），不写 0 冒充「影响 0 只」
    affected_count     INTEGER,
    -- 本行创建时刻，UTC，'YYYY-MM-DD HH:MM:SS'
    created_at         TEXT    NOT NULL,
    -- 本行最后更新时刻，UTC，同上格式
    updated_at         TEXT    NOT NULL,
    -- 影响只数下限约束：留空合法，填了就必须非负
    CONSTRAINT ck_caliber_count CHECK (affected_count IS NULL OR affected_count >= 0)
);

-- 同一生效日同一口径项只允许一行；改口径一律新增行，不改旧行（历史必须可追溯）
CREATE UNIQUE INDEX IF NOT EXISTS uk_caliber_effective_date_item
    ON caliber(effective_date, item);

-- ===== 初值第 1 组：2026-12-05 用户拍板的六项口径变更 =====

-- 快照五列自 2026-12-04 起改由 Wind 首发、腾讯兜底，其余列仍同源腾讯
INSERT OR IGNORE INTO caliber
    (effective_date, item, value, reason, affected_count, created_at, updated_at)
VALUES
    ('2026-12-04', 'snapshot_price_cols', 'wind_first_5cols_tencent_rest',
     '快照五列纯价格自 2026-12-04 起改由 Wind 首发、腾讯兜底，其余列仍同源腾讯',
     NULL, datetime('now'), datetime('now'));

-- 左长时间止损以手册 8.4 为准，60 日规则停用（拍板记录 Q-06）
INSERT OR IGNORE INTO caliber
    (effective_date, item, value, reason, affected_count, created_at, updated_at)
VALUES
    ('2026-12-05', 'leftlong_time_stop', 'manual_8_4_only',
     '左长时间止损以手册 8.4（12 个月亏损减半 / 15 个月清仓）为准，60 日规则停用',
     NULL, datetime('now'), datetime('now'));

-- 微信版改由 report/wechat.py 直接出终稿（拍板记录 Q-07）
INSERT OR IGNORE INTO caliber
    (effective_date, item, value, reason, affected_count, created_at, updated_at)
VALUES
    ('2026-12-05', 'wechat_final_writer', 'program_report_wechat',
     '微信版改由 report/wechat.py 直接出终稿，不再经 IM助理 撰写 / Chief 审核 / 人工传指纹',
     NULL, datetime('now'), datetime('now'));

-- pct_watchlist 上限 40 为硬阈值，实际只数从 meta 读取（拍板记录 Q-08）
INSERT OR IGNORE INTO caliber
    (effective_date, item, value, reason, affected_count, created_at, updated_at)
VALUES
    ('2026-12-05', 'pct_watchlist_cap', 'hard_40_read_actual_from_meta',
     '上限 40 为硬阈值，实际只数从 meta 读取记录，不硬编码 32',
     NULL, datetime('now'), datetime('now'));

-- 估值三套表全纳入契约校验，整列为空强制进 gaps（拍板记录 Q-09）
INSERT OR IGNORE INTO caliber
    (effective_date, item, value, reason, affected_count, created_at, updated_at)
VALUES
    ('2026-12-05', 'valuation_table_set', 'three_tables_validated',
     '估值三套表全纳入契约校验，整列为空强制进 gaps',
     NULL, datetime('now'), datetime('now'));

-- 全量迁按 A/B/C/C− 四段口径（拍板记录 Q-25）
INSERT OR IGNORE INTO caliber
    (effective_date, item, value, reason, affected_count, created_at, updated_at)
VALUES
    ('2026-12-05', 'migration_segment_policy', 'segments_ABC_sparse_tail',
     '全量迁按 A/B/C/C− 四段口径，截面统计强制 trade_date >= ''2024-04-17''',
     NULL, datetime('now'), datetime('now'));

-- ===== 初值第 2 组：已经真实发生过的 M1 口径漂移四行（需求 §7 第 516~523 行）=====
-- 四行 item 同为 m1_20d_source 但 effective_date 不同，唯一键 (effective_date, item) 不冲突。
-- 这四天四个口径，没有一天能和另一天直接比，正是 caliber-diff 要机器判定的事。

-- 东财 20 日完整口径，A 档 27 只（基准日）
INSERT OR IGNORE INTO caliber
    (effective_date, item, value, reason, affected_count, created_at, updated_at)
VALUES
    ('2026-11-30', 'm1_20d_source', 'east_full',
     '东财 20 日完整口径，A 档 27 只（基准日）',
     27, datetime('now'), datetime('now'));

-- 东财 20 日有值 1,497/33.85%，A 档降至 18 只（降级日）
INSERT OR IGNORE INTO caliber
    (effective_date, item, value, reason, affected_count, created_at, updated_at)
VALUES
    ('2026-12-01', 'm1_20d_source', 'east_degraded_1497',
     '东财 20 日有值 1,497/33.85%，A 档降至 18 只（降级日）',
     18, datetime('now'), datetime('now'));

-- 东财 20 日仅 1,108/24.1%，A 档降至 16 只（严重降级）
INSERT OR IGNORE INTO caliber
    (effective_date, item, value, reason, affected_count, created_at, updated_at)
VALUES
    ('2026-12-02', 'm1_20d_source', 'east_degraded_1108',
     '东财 20 日仅 1,108/24.1%，A 档降至 16 只（严重降级）',
     16, datetime('now'), datetime('now'));

-- 换源日，A 档 14 只；12-02 的 16 只中仅 2 只留存、新进 12 只（拍板记录 Q-05 定为长期口径）
INSERT OR IGNORE INTO caliber
    (effective_date, item, value, reason, affected_count, created_at, updated_at)
VALUES
    ('2026-12-03', 'm1_20d_source', 'wind_primary_east_fallback',
     '换源日，A 档 14 只；12-02 的 16 只中仅 2 只留存、新进 12 只',
     14, datetime('now'), datetime('now'));
