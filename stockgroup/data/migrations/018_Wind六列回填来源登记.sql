-- 口径版本表：登记 Wind 六列「一次性回填」的来源（改口径一律新增行，不改旧行）。
-- 背景：2026-12-26 用户拍板方案 1 —— BOT 已有的 Wind 六列（wind_main_net_20d/…_20d_pct/
--       wind_days_20d/wind_main_net_60d/…_60d_pct/wind_days_60d）用一次性迁移脚本
--       `tools/backfill_wind_from_bot.py` 搬进本仓库 hub 产物，不进流水线、不新增运行时依赖；
--       我们自己的 Wind 额度 2026-12-25 已耗尽，12-25 起六列为空，待 2027-01-01 额度恢复后自采。
-- 依据：`docs/需求/需求_20261223_派生层生产.md` Wind 六列为必产；迁移脚本只填空值、不覆盖已有值。
-- 可重复执行：INSERT OR IGNORE 靠唯一键 (effective_date, item) 去重。
INSERT OR IGNORE INTO caliber
    (effective_date, item, value, reason, affected_count, created_at, updated_at)
VALUES
    ('2026-12-25', 'wind_moneyflow_source', 'bot_replay_backfill_before_20261225',
     '12-24 及以前的 Wind 六列由 BOT 回放一次性回填；12-25 起为空，待 2027-01-01 额度恢复后自采',
     4177, datetime('now'), datetime('now'));
