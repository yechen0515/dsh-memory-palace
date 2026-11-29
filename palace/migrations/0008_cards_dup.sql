-- 0008_cards_dup.sql
-- 回灌冲突标记（D19：冲突并列保留，标 duplicate-suspect）
-- dup_of 指向被怀疑重复的原卡 id；NULL 表示正常

ALTER TABLE cards ADD COLUMN dup_of TEXT;

CREATE INDEX IF NOT EXISTS idx_cards_dup ON cards(dup_of);

PRAGMA user_version = 8;
