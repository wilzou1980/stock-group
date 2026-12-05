-- 行情表 bar：日 K（前复权开高低收）+ 成交量，一类一码一日一行。
-- 创建时间：2026-12-05；依据 specs/001-stockgroup-pipeline/data-model.md §2.1 第 52~114 行。
-- 可重复执行：建表与两个索引均带 IF NOT EXISTS，灌库靠唯一键做 UPSERT 去重。
-- 容量实测：全量 2,906,532 行（daily 2,899,492 + etf 3,200 + index 3,840）灌库 82.67 s、库 409.2 MB。
CREATE TABLE IF NOT EXISTS bar (
    -- 自增主键，走 rowid，不占用每日查询路径
    id          INTEGER PRIMARY KEY,
    -- 证券代码，6 位数字字符串，如 '600941'
    code        TEXT    NOT NULL,
    -- 行情类别，取值只能是 daily / etf / index；同码不同物靠它区分
    kind        TEXT    NOT NULL,
    -- 交易日，日期型，格式 'YYYY-MM-DD'
    trade_date  TEXT    NOT NULL,
    -- 开盘价，前复权，单位：分（原值 2 位小数无损）
    open_cents  INTEGER NOT NULL,
    -- 最高价，前复权，单位：分
    high_cents  INTEGER NOT NULL,
    -- 最低价，前复权，单位：分
    low_cents   INTEGER NOT NULL,
    -- 收盘价，前复权，单位：分
    close_cents INTEGER NOT NULL,
    -- 成交量，单位：手（腾讯原始值，非股）
    vol         INTEGER NOT NULL,
    -- 行创建时刻，UTC，格式 'YYYY-MM-DD HH:MM:SS'
    created_at  TEXT    NOT NULL,
    -- 行最后更新时刻，UTC，同上格式
    updated_at  TEXT    NOT NULL,
    -- 类别取值限定；写错会让同码的股票与指数混成一行
    CONSTRAINT ck_bar_kind CHECK (kind IN ('daily', 'etf', 'index'))
);

-- 一类一码一日只允许一行，灌库靠它做 UPSERT 去重，缺了会重复累加
-- 必须带 kind：漏掉 kind 会让 000001 平安银行与上证指数互相覆盖
-- 唯一索引本身已能支撑等值前缀查询，不要再建同列普通索引（实测会多占 100 MB）
CREATE UNIQUE INDEX IF NOT EXISTS uk_bar_kind_code_trade_date ON bar(kind, code, trade_date);

-- 全池「取最新一日」与按日回放都要它；实测加索引后该查询 0.683 s → 0.0244 s
CREATE INDEX IF NOT EXISTS idx_bar_trade_date ON bar(trade_date);
