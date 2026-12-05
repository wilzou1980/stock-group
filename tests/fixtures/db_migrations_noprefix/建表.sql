-- 文件名缺少数字序号前缀的迁移脚本，用于验证执行器显式拒绝而不是当成 version=0
CREATE TABLE IF NOT EXISTS probe_no_prefix (
    -- 主键
    id INTEGER PRIMARY KEY
);
