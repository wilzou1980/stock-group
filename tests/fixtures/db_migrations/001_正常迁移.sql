-- 正常迁移：建一张极简表，供迁移执行器的「整文件成功」分支使用
CREATE TABLE IF NOT EXISTS probe_ok (
    -- 主键
    id INTEGER PRIMARY KEY,
    -- 名称
    name TEXT NOT NULL
);
