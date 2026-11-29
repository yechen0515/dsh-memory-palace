-- 0006_cards_ownership.sql
-- 0006 变更：归属、去重键、素材消化标记

PRAGMA foreign_keys = ON;

-- A1. 这张卡是谁写出来的（不是"信息来源"，来源是 source_type）
ALTER TABLE cards ADD COLUMN created_by TEXT NOT NULL DEFAULT 'unknown';
-- rule | llm | migrate | user | unknown

-- A2. 去重键：给 L3 用，事件卡不填
ALTER TABLE cards ADD COLUMN dedupe_key TEXT;

-- 只对 current 生效：superseded 的旧版本不能占用这个键
CREATE UNIQUE INDEX IF NOT EXISTS uq_cards_dedupe
    ON cards(kind, dedupe_key)
    WHERE dedupe_key IS NOT NULL AND status = 'current';

-- A3. 观察层降级成素材后，记"被哪张 L3 卡消化过"
ALTER TABLE observations ADD COLUMN digested_by TEXT;   -- JSON: [card_id, ...]

-- 已迁移的卡补归属
UPDATE cards SET created_by='migrate' WHERE id LIKE 'ev_%' AND created_by='unknown';

PRAGMA user_version = 6;
