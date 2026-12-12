-- 派生层建表迁移（W144 落地）：内容逐行取自
-- specs/001-stockgroup-pipeline/data-model.md §2.9（W139 于 2026-12-10 定稿），
-- 表清单：财务派生两表：financial_derived / financial_working_capital。
-- 可重复执行：建表与索引一律带 IF NOT EXISTS；灌库去重靠各表 uk_* 唯一索引。
-- 财务派生表 financial_derived：单季金额与环比。
-- 创建时间：2026-12-10；依据同上 §2.9.6。
-- 来源：data_hub/财务/derived/derived_<期>.csv（16 列）。
-- 结构陷阱：单文件含多个报告期。实测 derived_2026Q3.csv 16,756 行，
--   period 分布 {'2026Q1': 5594, '2026Q2': 5585, '2026Q3': 5577}，
--   故唯一键必须带 period，不能只用 report_date。
-- 与 port_impl 的关系：indicators() 会顺带把 derived_latest.csv 里最新报告期的
--   period / deduct_q / deduct_qoq 三列并进来（DERIVED_MERGE_COLUMNS），
--   入库后这三列从本表现查，不再读 CSV。
CREATE TABLE IF NOT EXISTS financial_derived (
    id            INTEGER PRIMARY KEY,
    -- 分区键：报告期，'YYYY-MM-DD'（由 period 归一，如 '2026Q3' → '2026-09-30'）
    report_date   TEXT    NOT NULL,
    -- 原始期间标记，如 '2026Q3'，原样存
    period        TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    -- 以下金额列源单位为元，×100 转分；实测最大 kcf_q 1.416e14，INT64 内安全
    rev_q_cents   INTEGER,
    cost_q_cents  INTEGER,
    np_parent_q_cents INTEGER,
    deduct_q_cents INTEGER,
    kcf_q_cents   INTEGER,
    -- 以下为比率，保留 REAL
    gross_margin_q REAL,
    rev_ytd_cents INTEGER,
    np_parent_ytd_cents INTEGER,
    deduct_ytd_cents INTEGER,
    kcf_ytd_cents INTEGER,
    np_qoq        REAL,
    deduct_qoq    REAL,
    rev_qoq       REAL,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_financial_derived_period_code ON financial_derived(period, code);
CREATE INDEX IF NOT EXISTS idx_financial_derived_code ON financial_derived(code);

-- 营运资本表 financial_working_capital：存货、应收应付、带息负债、流动比率。
-- 创建时间：2026-12-10；依据同上 §2.9.6。
-- 来源：data_hub/财务/derived/working_capital_<期>.csv（13 列）。
-- 实测：working_capital_2026Q3.csv 共 6,706 行，report_date 全为 '2026-09-30'，
--   unit 列全为 '元（比率除外）'。
CREATE TABLE IF NOT EXISTS financial_working_capital (
    id            INTEGER PRIMARY KEY,
    report_date   TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    -- 以下金额列源单位为元，×100 转分
    inventory_cents INTEGER,
    accounts_rece_cents INTEGER,
    accounts_payable_cents INTEGER,
    interest_bearing_debt_cents INTEGER,
    net_working_capital_cents INTEGER,
    -- 以下为比率，保留 REAL
    current_ratio REAL,
    inventory_to_assets REAL,
    total_assets_cents INTEGER,
    debt_asset_ratio REAL,
    -- 单位说明原文，原样存
    unit_label    TEXT,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_financial_working_capital_report_code
    ON financial_working_capital(report_date, code);
