-- 016 重建资金曲线表（W279 落地）：按规范补齐 id / created_at / updated_at 三件套，
-- 主键改为显式 id INTEGER PRIMARY KEY，账户+交易日唯一性改由 CONSTRAINT 唯一约束承担。
-- 依据：docs/决策/裁定_20261220_016迁移与兜底口径.md R-1/R-2（用户 2026-12-20 10:08 拍板）。
-- 依赖机制：db.apply_migrations() 按 schema_version 登记表跳过已执行文件，
--   本文件随 016 登记后不会被重跑；不可手工重跑。
-- 为什么不动 015：真库已 schema_version=15，改 015 只会让新库与真库分叉（R-1）。
-- 为什么末尾再写一条 CREATE TABLE IF NOT EXISTS equity_curve：cli/schema.py 的
--   静态解析只采集 CREATE TABLE IF NOT EXISTS <表名> ( 段作为期望列，末尾这条是
--   no-op，只为让期望值取到最终八列（R-2 第 4 条）；临时表名不得带 IF NOT EXISTS，
--   否则会被解析成期望表而库内没有该表（R-2 第 1 条）。
-- 真库当前 0 行，但复制语句按非空表也成立的方式写（R-2 第 2 条）。
CREATE TABLE equity_curve_rebuild (
    -- 自增主键，替代原复合主键 (account_id, trade_date)
    id                 INTEGER NOT NULL,
    -- 账户标识，取值同 account.id（'rightlong' / 'leftlong' / 'right'）
    account_id         TEXT    NOT NULL,
    -- 交易日，'YYYY-MM-DD'（本地交易日，非 UTC 时刻；与时区无关）
    trade_date         TEXT    NOT NULL,
    -- 当日收盘后的可用现金，单位：分
    cash_cents         INTEGER NOT NULL,
    -- 当日收盘后的持仓市值，单位：分；无持仓时为 0
    market_value_cents INTEGER NOT NULL,
    -- 当日收盘后的总资产 = cash_cents + market_value_cents，单位：分
    total_asset_cents  INTEGER NOT NULL,
    -- 首次写入时间，UTC TEXT（'YYYY-MM-DD HH:MM:SS'）
    created_at         TEXT    NOT NULL,
    -- 最后一次覆盖写入时间，UTC TEXT
    updated_at         TEXT    NOT NULL,
    CONSTRAINT pk_equity_curve PRIMARY KEY (id),
    CONSTRAINT uk_equity_curve_account_trade_date UNIQUE (account_id, trade_date),
    CONSTRAINT fk_equity_curve_account FOREIGN KEY (account_id) REFERENCES account(id)
);

-- 旧表数据搬进新表：五列原样复制，两时间列按 UTC TEXT 补齐
INSERT INTO equity_curve_rebuild (
    account_id, trade_date, cash_cents, market_value_cents,
    total_asset_cents, created_at, updated_at
)
SELECT
    account_id, trade_date, cash_cents, market_value_cents,
    total_asset_cents,
    strftime('%Y-%m-%d %H:%M:%S', 'now'),
    strftime('%Y-%m-%d %H:%M:%S', 'now')
FROM equity_curve;

DROP TABLE equity_curve;

ALTER TABLE equity_curve_rebuild RENAME TO equity_curve;

-- no-op：结构与上方 equity_curve_rebuild 完全一致，仅供 cli/schema.py 静态解析取八列期望值
CREATE TABLE IF NOT EXISTS equity_curve (
    id                 INTEGER NOT NULL,
    account_id         TEXT    NOT NULL,
    trade_date         TEXT    NOT NULL,
    cash_cents         INTEGER NOT NULL,
    market_value_cents INTEGER NOT NULL,
    total_asset_cents  INTEGER NOT NULL,
    created_at         TEXT    NOT NULL,
    updated_at         TEXT    NOT NULL,
    CONSTRAINT pk_equity_curve PRIMARY KEY (id),
    CONSTRAINT uk_equity_curve_account_trade_date UNIQUE (account_id, trade_date),
    CONSTRAINT fk_equity_curve_account FOREIGN KEY (account_id) REFERENCES account(id)
);
