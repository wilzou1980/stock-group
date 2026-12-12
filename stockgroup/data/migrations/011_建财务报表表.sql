-- 派生层建表迁移（W144 落地）：内容逐行取自
-- specs/001-stockgroup-pipeline/data-model.md §2.9（W139 于 2026-12-10 定稿），
-- 表清单：财务报表四表：financial_statement_balance / _balance_fin / _cashflow / _income。
-- 可重复执行：建表与索引一律带 IF NOT EXISTS；灌库去重靠各表 uk_* 唯一索引。
-- 资产负债表 financial_statement_balance：一般工商业口径。
-- 创建时间：2026-12-10；依据同上 §2.9.6。
-- 来源：data_hub/财务/statements/balance_<期>.csv（22 列）。
-- 列名陷阱：源表用大写驼峰（SECURITY_CODE / TOTAL_ASSETS），与本项目小写蛇形不一致，
--   入库必须逐列映射，不许原样建列。
-- 报告期实测：balance_2026-09-30.csv 共 6,706 行。
CREATE TABLE IF NOT EXISTS financial_statement_balance (
    id            INTEGER PRIMARY KEY,
    -- 分区键：报告期，'YYYY-MM-DD'，取文件名
    report_date   TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    -- 报告类型代码，实测全为 '001'
    report_type   TEXT,
    -- 公告日期
    notice_date   TEXT,
    -- 以下金额列源单位为元，×100 转分；实测最大 TOTAL_ASSETS 3.709e14，INT64 内安全
    monetary_funds_cents INTEGER,
    accounts_rece_cents INTEGER,
    note_accounts_rece_cents INTEGER,
    inventory_cents INTEGER,
    total_current_assets_cents INTEGER,
    fixed_asset_cents INTEGER,
    total_assets_cents INTEGER,
    short_loan_cents INTEGER,
    noncurrent_liab_1year_cents INTEGER,
    long_loan_cents INTEGER,
    bond_payable_cents INTEGER,
    lease_liab_cents INTEGER,
    accounts_payable_cents INTEGER,
    note_accounts_payable_cents INTEGER,
    total_current_liab_cents INTEGER,
    total_liabilities_cents INTEGER,
    total_equity_cents INTEGER,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_financial_statement_balance_report_code
    ON financial_statement_balance(report_date, code);

-- 资产负债表（金融口径）financial_statement_balance_fin：银行专用科目。
-- 创建时间：2026-12-10；依据同上 §2.9.6。
-- 来源：data_hub/财务/statements/balance_fin_<期>.csv（11 列）。
-- 实测：balance_fin_2026-09-30.csv 共 128 行（银行股）。
CREATE TABLE IF NOT EXISTS financial_statement_balance_fin (
    id            INTEGER PRIMARY KEY,
    report_date   TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    notice_date   TEXT,
    -- 报表模板名，原样存
    template      TEXT,
    -- 以下金额列源单位为元，×100 转分
    accept_deposit_cents INTEGER,
    loan_advance_cents INTEGER,
    monetary_funds_cents INTEGER,
    total_assets_cents INTEGER,
    total_liabilities_cents INTEGER,
    total_equity_cents INTEGER,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_financial_statement_balance_fin_report_code
    ON financial_statement_balance_fin(report_date, code);

-- 现金流量表 financial_statement_cashflow：只取经营活动净现金流一列。
-- 创建时间：2026-12-10；依据同上 §2.9.6。
-- 来源：data_hub/财务/statements/cashflow_<期>.csv（6 列）。
-- 实测：三期为 2026-03-31 / 06-30 / 09-30，各 5,594 / 5,585 / 5,577 行，合计 16,756。
CREATE TABLE IF NOT EXISTS financial_statement_cashflow (
    id            INTEGER PRIMARY KEY,
    report_date   TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    report_type   TEXT,
    -- 经营活动净现金流，单位：分（源为元）
    netcash_operate_cents INTEGER,
    notice_date   TEXT,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_financial_statement_cashflow_report_code
    ON financial_statement_cashflow(report_date, code);

-- 利润表 financial_statement_income：营收与利润科目。
-- 创建时间：2026-12-10；依据同上 §2.9.6。
-- 来源：data_hub/财务/statements/income_<期>.csv（13 列）。
-- 实测：三期为 2026-03-31 / 06-30 / 09-30，各 5,594 / 5,585 / 5,577 行，合计 16,756。
CREATE TABLE IF NOT EXISTS financial_statement_income (
    id            INTEGER PRIMARY KEY,
    report_date   TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    report_type   TEXT,
    -- 以下金额列源单位为元，×100 转分
    parent_netprofit_cents INTEGER,
    deduct_parent_netprofit_cents INTEGER,
    total_operate_income_cents INTEGER,
    total_operate_cost_cents INTEGER,
    operate_cost_cents INTEGER,
    operate_profit_cents INTEGER,
    total_profit_cents INTEGER,
    income_tax_cents INTEGER,
    notice_date   TEXT,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_financial_statement_income_report_code
    ON financial_statement_income(report_date, code);
