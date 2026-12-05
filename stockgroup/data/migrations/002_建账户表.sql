-- 账户表 account：三个交易员各一个账户，本金固定 20 万元，现金为当前可用额。
-- 创建时间：2026-12-05；依据 specs/001-stockgroup-pipeline/data-model.md §2.2 第 116~153 行。
-- 可重复执行：建表带 IF NOT EXISTS，初值用 INSERT OR IGNORE 靠主键去重。
-- 账户数恒为 3，不做增删；现金一律整数分，避免 float 加总对不平四等式。
CREATE TABLE IF NOT EXISTS account (
    -- 账户标识：'rightlong' / 'leftlong' / 'right'，直接可读不做 UUID（Q-20 豁免说明）
    id                 TEXT PRIMARY KEY,
    -- 交易员中文名，如 '右侧长期持有交易员'
    trader             TEXT    NOT NULL,
    -- 本金，单位：分，恒为 20000000（即 20 万元）
    principal_cents    INTEGER NOT NULL,
    -- 当前可用现金，单位：分
    cash_cents         INTEGER NOT NULL,
    -- 建账时刻，UTC，格式 'YYYY-MM-DD HH:MM:SS'
    created_at         TEXT    NOT NULL,
    -- 最后更新时刻，UTC，同上格式
    updated_at         TEXT    NOT NULL
);

-- 三个账户初值：本金各 20 万元（20000000 分）
-- 现金初值同为 20000000 分；重放时由成交流水逐笔扣减，本语句只负责「账户存在」
-- 用 INSERT OR IGNORE 而非 REPLACE：重跑不得覆盖已经变化的现金余额
INSERT OR IGNORE INTO account
    (id, trader, principal_cents, cash_cents, created_at, updated_at)
VALUES
    ('rightlong', '右侧长期持有交易员', 20000000, 20000000, datetime('now'), datetime('now')),
    ('leftlong',  '左侧长期持有交易员', 20000000, 20000000, datetime('now'), datetime('now')),
    ('right',     '右侧交易员',         20000000, 20000000, datetime('now'), datetime('now'));
