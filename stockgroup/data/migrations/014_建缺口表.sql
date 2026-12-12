-- 派生层建表迁移（W144 落地）：内容逐行取自
-- specs/001-stockgroup-pipeline/data-model.md §2.9（W139 于 2026-12-10 定稿），
-- 表清单：缺口表：ingest_gap，missing_reason 三值锁定。
-- 可重复执行：建表与索引一律带 IF NOT EXISTS；灌库去重靠各表 uk_* 唯一索引。
-- 缺口表 ingest_gap：每个被请求但缺数据的 (数据集, 日期) 一行。
-- 创建时间：2026-12-10；依据 specs/001-stockgroup-pipeline/data-model.md §2.9.8（W139 定稿）。
-- 为什么单独建表：cli-contracts.md:127-134 已把 missing_reason 三值写成契约，
--   但磁盘 gaps_<d>.json 的元素键是 code/field/error，与三值不是同一层东西
--   （一个是「哪一类数据缺」，一个是「某只股票某个字段取不到」）。本表只承载前者。
-- 可重复执行：建表与索引带 IF NOT EXISTS，写缺口用 INSERT OR REPLACE 按唯一键覆盖。
-- 容量实测：区间 21 天 × 11 类判定口径 = 缺口 47 条（11 类口径，见 §2.9.12）。
CREATE TABLE IF NOT EXISTS ingest_gap (
    id            INTEGER PRIMARY KEY,
    -- 缺数据的交易日
    as_of         TEXT    NOT NULL,
    -- 数据集名，取 cli-contracts.md 命令 4 的 datasets 短名（如 'pct_local'），
    -- 与 stdout 输出行同域；不要填表名（表名见 §2.9.1 与本表头对照表）
    dataset       TEXT    NOT NULL,
    -- 缺口原因，三值之一，见下方 CHECK
    missing_reason TEXT   NOT NULL,
    -- 补充说明，如 '该数据集自 20261123 才开始生成'
    detail        TEXT,
    -- 数据来源标注：'hub_file' = 磁盘无该日文件；'meta_as_of' = meta 与文件名不符
    detected_by   TEXT,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL,
    -- 三值锁定：磁盘上没有源 = no_source；有源但当天没生成 = not_generated；
    -- 生成失败 = failed。不许出现第四种值，也不许用空串冒充。
    CONSTRAINT ck_ingest_gap_reason CHECK (missing_reason IN ('no_source', 'not_generated', 'failed')),
    CONSTRAINT ck_ingest_gap_detected CHECK (detected_by IS NULL OR detected_by IN ('hub_file', 'meta_as_of'))
);

-- 同一日同一数据集只允许一条缺口记录，重跑时靠它覆盖而不是累加
CREATE UNIQUE INDEX IF NOT EXISTS uk_ingest_gap_as_of_dataset ON ingest_gap(as_of, dataset);

-- 按原因统计、按数据集统计都要它
CREATE INDEX IF NOT EXISTS idx_ingest_gap_dataset ON ingest_gap(dataset);
