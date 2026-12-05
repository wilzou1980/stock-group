-- 半途失败迁移：第一条建表合法，第二条引用不存在的表而报错。
-- 期望：整文件回滚——probe_half 不存在、schema_version 该版本没有登记行。
-- 用「引用不存在的表」而不是语法错误，因为 SQLite 对纯语法错误在 prepare 阶段就拒绝，
-- 而这类错误能更真实地模拟「执行到一半才失败」的场景。
CREATE TABLE IF NOT EXISTS probe_half (
    -- 主键
    id INTEGER PRIMARY KEY
);

INSERT INTO probe_table_that_does_not_exist (id) VALUES (1);
