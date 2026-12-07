-- 给持仓表加「形态颈线价」承接字段。
-- 创建时间：2026-12-07。
-- 依据：specs/001-stockgroup-pipeline/data-model.md §2.6；
--       docs/架构/_回执_20261207_W44.md；
--       stockgroup/traders/rules.py 的 neckline_cents() 原先恒返回 0（无承接字段）。
-- 为什么必须加：甲判定要求「止损价 / 颈线 / 吊灯线」三条线各自独立计数，
--   而 base.py 对线价 <= 0 的一律 continue 跳过，颈线恒 0 就恒被跳过，
--   甲判定的第二条线完全没参与计数，等于三条线退化成两条。
-- 可重复执行：SQLite 的 ADD COLUMN 不支持 IF NOT EXISTS，改由迁移执行器保证
--   同一个文件只跑一次（stockgroup/data/db.py 按 schema_version 表跳过已执行的版本号），
--   因此本文件不需要也不能写成幂等 DDL。

-- 形态颈线价（分）；0 表示无形态、该线不参与甲判定计数
ALTER TABLE holding ADD COLUMN neckline_cents INTEGER NOT NULL DEFAULT 0;
