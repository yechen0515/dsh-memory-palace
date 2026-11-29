-- 0007_cards_strength.sql
-- 记忆强度（移植自旧宫殿梦境引擎的衰减设计）
-- 只影响排序，永不删卡（D03）

ALTER TABLE cards ADD COLUMN strength REAL NOT NULL DEFAULT 0.5;

-- 衰减与保护都会用到
CREATE INDEX IF NOT EXISTS idx_cards_strength ON cards(strength);
CREATE INDEX IF NOT EXISTS idx_cards_lasthit  ON cards(last_hit_at);

PRAGMA user_version = 7;
