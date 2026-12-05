-- 成交、持仓、棘轮、连续跌破计数四张表。
-- 创建时间：2026-12-05；依据 specs/001-stockgroup-pipeline/data-model.md §2.3~§2.6 第 155~279 行。
-- 可重复执行：建表与全部索引均带 IF NOT EXISTS；本脚本不插任何初值。
-- 四张表都以 account_id 外键挂 account(id)，需先跑 002_建账户表.sql，否则外键校验会失败。

-- 成交流水表：一笔成交一行，只追加，永不 UPDATE / DELETE。
CREATE TABLE IF NOT EXISTS trade (
    -- 自增主键
    id                    INTEGER PRIMARY KEY,
    -- 所属账户，引用 account.id
    account_id            TEXT    NOT NULL,
    -- 证券代码，6 位数字
    code                  TEXT    NOT NULL,
    -- 成交时证券简称（按当日快照重算，非 universe 冻结名）
    name                  TEXT    NOT NULL,
    -- 买卖方向，取值仅 '买入' / '卖出'
    side                  TEXT    NOT NULL,
    -- 成交数量，单位：股，必须为正整数
    qty                   INTEGER NOT NULL,
    -- 原始成交价，未扣费，单位：分
    price_raw_cents       INTEGER NOT NULL,
    -- 买入总支出 = 成交额×(1+0.0003)，单位：分；卖出时留空
    cost_total_cents      INTEGER,
    -- 卖出净得 = 成交额×(1-0.0003-0.0005)，单位：分；买入时留空
    net_proceeds_cents    INTEGER,
    -- 手续费，单位：分，万三双边
    fee_cents             INTEGER NOT NULL,
    -- 印花税，单位：分，卖出单边 0.05%，买入填 0
    tax_cents             INTEGER NOT NULL,
    -- 成交日，日期型，格式 'YYYY-MM-DD'
    trade_date            TEXT    NOT NULL,
    -- 操作类型，取值仅 '买入' / '止盈' / '止损'；丙·禁买期只认止损，故必须区分
    op_type               TEXT    NOT NULL,
    -- 成交理由，自由中文文本，简报会原样引用
    reason                TEXT    NOT NULL,
    -- 行创建时刻，UTC，格式 'YYYY-MM-DD HH:MM:SS'
    created_at            TEXT    NOT NULL,
    -- 行最后更新时刻，UTC，同上格式
    updated_at            TEXT    NOT NULL,
    -- 买卖方向取值限定，写错会让报账把卖出记成买入
    CONSTRAINT ck_trade_side    CHECK (side    IN ('买入', '卖出')),
    -- 操作类型取值限定；止盈与止损不可合并，禁买期只对止损生效
    CONSTRAINT ck_trade_op_type CHECK (op_type IN ('买入', '止盈', '止损')),
    -- 成交数量下限约束，0 或负数会让持仓等式失真
    CONSTRAINT ck_trade_qty     CHECK (qty > 0),
    -- 外键挂账户，account_id 必须先存在于 account 表
    CONSTRAINT fk_trade_account FOREIGN KEY (account_id) REFERENCES account(id)
);

-- 按账户+日期取流水（报账、四等式都要）；字段顺序与查询条件顺序一致
CREATE INDEX IF NOT EXISTS idx_trade_account_id_trade_date ON trade(account_id, trade_date);

-- 禁买期查询：某代码最近的止损离场日
CREATE INDEX IF NOT EXISTS idx_trade_code_trade_date ON trade(code, trade_date);

-- 持仓表：成交流水的物化结果，每次成交后在同一事务内重算覆写，禁止手改。
CREATE TABLE IF NOT EXISTS holding (
    -- 自增主键
    id               INTEGER PRIMARY KEY,
    -- 证券代码，6 位数字
    code             TEXT    NOT NULL,
    -- 所属账户，引用 account.id
    account_id       TEXT    NOT NULL,
    -- 证券简称，按当日快照重算
    name             TEXT    NOT NULL,
    -- 持仓股数
    qty              INTEGER NOT NULL,
    -- 建仓总支出（含费），单位：分
    cost_total_cents INTEGER NOT NULL,
    -- 含费成本价 = cost_total_cents / qty，单位：分
    cost_px_cents    INTEGER NOT NULL,
    -- 止损价 = 买入日 close - 2×ATR14，单位：分
    stop_price_cents INTEGER NOT NULL,
    -- 买入日，日期型 'YYYY-MM-DD'，用于 T+1 与禁买期
    buy_date         TEXT    NOT NULL,
    -- 行创建时刻，UTC，格式 'YYYY-MM-DD HH:MM:SS'
    created_at       TEXT    NOT NULL,
    -- 行最后更新时刻，UTC，同上格式
    updated_at       TEXT    NOT NULL,
    -- 持仓股数下限约束，0 股记录会让持仓等式失真
    CONSTRAINT ck_holding_qty    CHECK (qty > 0),
    -- 外键挂账户，account_id 必须先存在于 account 表
    CONSTRAINT fk_holding_account FOREIGN KEY (account_id) REFERENCES account(id)
);

-- 一个账户一只票只允许一条持仓
CREATE UNIQUE INDEX IF NOT EXISTS uk_holding_code_account_id ON holding(code, account_id);

-- 吊灯线棘轮表：记录每只持仓自买入以来的峰值收盘与吊灯线，只上不下。
CREATE TABLE IF NOT EXISTS ratchet (
    -- 自增主键
    id               INTEGER PRIMARY KEY,
    -- 证券代码，6 位数字
    code             TEXT    NOT NULL,
    -- 所属账户，引用 account.id
    account_id       TEXT    NOT NULL,
    -- 买入日以来最高收盘价，单位：分
    peak_close_cents INTEGER NOT NULL,
    -- 该峰值所属交易日，日期型 'YYYY-MM-DD'
    peak_date        TEXT    NOT NULL,
    -- 吊灯线 = peak_close - 3×ATR14，单位：分
    chandelier_cents INTEGER NOT NULL,
    -- 行创建时刻，UTC，格式 'YYYY-MM-DD HH:MM:SS'
    created_at       TEXT    NOT NULL,
    -- 行最后更新时刻，UTC，同上格式
    updated_at       TEXT    NOT NULL,
    -- 外键挂账户，account_id 必须先存在于 account 表
    CONSTRAINT fk_ratchet_account FOREIGN KEY (account_id) REFERENCES account(id)
);

-- 一个账户一只票只有一条棘轮记录；合并写入靠它
CREATE UNIQUE INDEX IF NOT EXISTS uk_ratchet_code_account_id ON ratchet(code, account_id);

-- 连续跌破计数表：止损价/颈线/吊灯三条线各自独立计数，收回即归零。
CREATE TABLE IF NOT EXISTS stopcount (
    -- 自增主键
    id               INTEGER PRIMARY KEY,
    -- 证券代码，6 位数字
    code             TEXT    NOT NULL,
    -- 所属账户，引用 account.id
    account_id       TEXT    NOT NULL,
    -- 防线类型，取值仅 '止损价' / '颈线' / '吊灯'
    line_type        TEXT    NOT NULL,
    -- 连续收盘严格小于该线的交易日数，0 表示未破
    below_days       INTEGER NOT NULL,
    -- 最后一次判定日，日期型 'YYYY-MM-DD'
    last_date        TEXT    NOT NULL,
    -- 行创建时刻，UTC，格式 'YYYY-MM-DD HH:MM:SS'
    created_at       TEXT    NOT NULL,
    -- 行最后更新时刻，UTC，同上格式
    updated_at       TEXT    NOT NULL,
    -- 防线类型取值限定；三条线独立计数，合并会让「止损价破 2 日 + 颈线破 1 日」误判成 3 日
    CONSTRAINT ck_stopcount_line_type CHECK (line_type IN ('止损价', '颈线', '吊灯')),
    -- 连续跌破日数下限约束，负数无意义
    CONSTRAINT ck_stopcount_below     CHECK (below_days >= 0),
    -- 外键挂账户，account_id 必须先存在于 account 表
    CONSTRAINT fk_stopcount_account   FOREIGN KEY (account_id) REFERENCES account(id)
);

-- 一个账户一只票的每条线只有一行计数器
CREATE UNIQUE INDEX IF NOT EXISTS uk_stopcount_code_account_id_line_type
    ON stopcount(code, account_id, line_type);
