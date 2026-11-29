-- 0002_raw_chain.sql — 原料文件的哈希链状态
-- raw_files 需要记住"链尾哈希"和"条目数"，避免每次追加都重读整个文件

ALTER TABLE raw_files ADD COLUMN hash_tail   TEXT;
ALTER TABLE raw_files ADD COLUMN entry_count  INTEGER NOT NULL DEFAULT 0;
