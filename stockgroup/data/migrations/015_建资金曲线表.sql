-- 资金曲线建表迁移（W121 落地）：三账户逐日净值快照。
-- 依据：2026-12-19 开发经理派工 W121 第一条（A.1）给出的列与键；
--   specs/001-stockgroup-pipeline/data-model.md §2.8 的清单当前只到 014，
--   本表尚未进 §2.2/§2.8，属契约待补项，已在回执里列为「待拍板」。
-- 可重复执行：建表带 IF NOT EXISTS；同账户同日写快照靠主键 UPSERT 覆盖，不累加。
-- 为什么单独建表：资金曲线是「每个交易日一张历史照片」，不是当前状态；
--   account 表只存当下的 cash_cents，查询任意历史日的总资产需要另存。
-- 金额口径：一律整数分（规范 3.2-11），总资产 = 现金 + 持仓市值 精确相等。
CREATE TABLE IF NOT EXISTS equity_curve (
    -- 账户标识，取值同 account.id（'rightlong' / 'leftlong' / 'right'）
    account_id          TEXT    NOT NULL,
    -- 交易日，'YYYY-MM-DD'（本地交易日，非 UTC 时刻；与时区无关）
    trade_date          TEXT    NOT NULL,
    -- 当日收盘后的可用现金，单位：分
    cash_cents          INTEGER NOT NULL,
    -- 当日收盘后的持仓市值，单位：分；无持仓时为 0
    market_value_cents  INTEGER NOT NULL,
    -- 当日收盘后的总资产 = cash_cents + market_value_cents，单位：分
    total_asset_cents   INTEGER NOT NULL,
    -- 同一账户同一交易日只有一张照片：重跑同一日靠它覆盖而不是追加
    -- 必须带 CONSTRAINT 前缀：cli/schema.py 的结构校验只跳过 CONSTRAINT 行
    CONSTRAINT pk_equity_curve PRIMARY KEY (account_id, trade_date),
    -- 账户必须真实存在；删账户前先删其净值（SQLite 无 ON DELETE 时默认 RESTRICT）
    CONSTRAINT fk_equity_curve_account FOREIGN KEY (account_id) REFERENCES account(id)
);
