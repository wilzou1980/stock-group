-- 派生层建表迁移（W144 落地）：内容逐行取自
-- specs/001-stockgroup-pipeline/data-model.md §2.9（W139 于 2026-12-10 定稿），
-- 表清单：财务指标与基础资料三表：financial_indicator / f10 / f10_board。
-- 可重复执行：建表与索引一律带 IF NOT EXISTS；灌库去重靠各表 uk_* 唯一索引。
-- 财务指标 financial_indicator：每股/总量/比率三类财务指标，一日一码一行。
-- 创建时间：2026-12-10；依据同上 §2.9.5。
-- 来源：data_hub/财务/indicators/indicators_<d>.csv（33 列）。
-- 报告期陷阱：同一交易日截面会混多个报告期。实测 12-10 分布为
--   {'2026-09-30': 4604, '2025-09-30': 1, '2026-06-30': 1}，故 report_date 必须逐行存。
-- 容量实测：区间 19 份共 87,514 行（缺 20261202/03）。
CREATE TABLE IF NOT EXISTS financial_indicator (
    id            INTEGER PRIMARY KEY,
    -- 分区键：交易日（采集日），取文件名日期
    as_of         TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    -- 报告期，逐行存，不能当常量
    report_date   TEXT,
    report_name   TEXT,
    -- 每股收益，元，源最大 4 位小数；每股指标不是金额，保留 REAL
    eps           REAL,
    eps_ly        REAL,
    eps_ttm       REAL,
    eps_kcf       REAL,
    -- 每股净资产，元，源最大 4 位小数，保留 REAL
    bps           REAL,
    -- 以下金额列源单位均为亿元，×1e10 转分；实测最大 rev_ttm 3.01647e14，INT64 内安全
    np_ytd_cents  INTEGER,
    np_ly_cents   INTEGER,
    np_ttm_cents  INTEGER,
    np_kcf_ytd_cents INTEGER,
    np_kcf_ttm_cents INTEGER,
    rev_ytd_cents INTEGER,
    rev_ly_cents  INTEGER,
    rev_ttm_cents INTEGER,
    -- 以下为比率，保留 REAL
    rev_yoy       REAL,
    np_yoy        REAL,
    kcf_yoy       REAL,
    roe_w         REAL,
    roe_kcf       REAL,
    net_margin    REAL,
    gross_margin  REAL,
    -- 资产负债率，比率保留 REAL
    debt_ratio    REAL,
    -- 每股现金流，元，保留 REAL
    cfps          REAL,
    -- 采集时点收盘价，单位：分（源 2 位小数无损）
    close_cents   INTEGER,
    pb            REAL,
    pe_ttm        REAL,
    pe_status     TEXT,
    -- 净利润总额，单位：分（源为亿元）
    np_total_cents INTEGER,
    cf_to_np      REAL,
    cf_to_np_status TEXT,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_financial_indicator_as_of_code ON financial_indicator(as_of, code);
CREATE INDEX IF NOT EXISTS idx_financial_indicator_code ON financial_indicator(code);

-- 基础资料 f10：行业、板块、上市日、省份。
-- 创建时间：2026-12-10；依据同上 §2.9.5。
-- 来源：data_hub/基础资料/f10_<d>.csv（6 列）。
-- boards 多值处理：原文是 '|' 与 ',' 混用的复合串，实测 4,606 只全为 3 段，
--   形如 '深主板|广东|广东自贸区,跨境支付,区块链,互联网金融,深圳特区'。
--   按规范 1.6「禁止逗号分隔字符串存多值」，拆出 f10_board 关联表；
--   原文另存 boards_raw 供追溯，标注「不参与任何判定」。
-- 容量实测：区间 12 份共 55,272 行（缺 9 天）。
CREATE TABLE IF NOT EXISTS f10 (
    id            INTEGER PRIMARY KEY,
    as_of         TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    -- 行业分类，如 '银行Ⅱ'
    industry      TEXT,
    -- 复合串第一段，即上市板，如 '深主板'
    board         TEXT,
    -- 复合串第二段，即所属省份，如 '广东'
    region        TEXT,
    -- 复合串原文，仅供追溯，不参与任何判定（多值已在 f10_board）
    boards_raw    TEXT,
    -- 上市日期，'YYYY-MM-DD'
    listing_date  TEXT,
    province      TEXT,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_f10_as_of_code ON f10(as_of, code);
CREATE INDEX IF NOT EXISTS idx_f10_code ON f10(code);

-- 概念板块关联表 f10_board：一只股票一个概念一行。
-- 创建时间：2026-12-10；依据同上 §2.9.5。
-- 来源：f10.boards 第三段按逗号拆开。实测单只概念条目 0~47 条，
--   区间 12 份合计 463,020 行（若按全 16 份则 765,846 行，含第一二段）。
-- 为什么单独建表：规范 1.6 禁止用逗号串存多值；且概念检索必须能走索引。
CREATE TABLE IF NOT EXISTS f10_board (
    id            INTEGER PRIMARY KEY,
    as_of         TEXT    NOT NULL,
    code          TEXT    NOT NULL,
    -- 概念/板块名，如 '跨境支付'、'广东自贸区'
    board_name    TEXT    NOT NULL,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

-- 同一日同一只股票同一概念只允许一行，防止同一概念在串里重复导致灌库重复累加
CREATE UNIQUE INDEX IF NOT EXISTS uk_f10_board_as_of_code_name ON f10_board(as_of, code, board_name);
CREATE INDEX IF NOT EXISTS idx_f10_board_name ON f10_board(board_name);
