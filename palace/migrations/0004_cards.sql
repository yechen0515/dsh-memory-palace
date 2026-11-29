-- 0004_cards.sql
-- 卡片化（v3）：事件卡 / 主题卡 / 关系卡 + 关联边 + 每日记录
-- 原料不动；旧的 episodes/observations/facts/relations 保留只读，可回退

CREATE TABLE IF NOT EXISTS cards (
    id              TEXT PRIMARY KEY,               -- ev_/tp_/rel_ + 原 id 后缀
    kind            TEXT NOT NULL,                  -- event | topic | relation
    title           TEXT NOT NULL,
    body            TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'current',-- current | superseded | archived
    version         INTEGER NOT NULL DEFAULT 1,
    supersedes      TEXT,
    valid_from      INTEGER,
    valid_to        INTEGER,
    happened_from   INTEGER,
    happened_to     INTEGER,
    context_tag     TEXT,                           -- work|decision|daily|emotional|teaching|emergency|unknown
    context_project TEXT,
    context_tod     TEXT,                           -- dawn|morning|afternoon|evening|late_night
    participants    TEXT,                           -- JSON
    event_cause     TEXT,
    event_process   TEXT,
    event_result    TEXT,
    raw_ref         TEXT,                           -- JSON: [{file,start_turn,end_turn}]
    actions         TEXT,                           -- JSON
    valence         REAL,                           -- -1..1
    arousal         REAL,                           -- 0..1
    importance      REAL,                           -- 0..1
    source_type     TEXT,                           -- firsthand|hearsay|inference|secondhand|unknown
    confidence      REAL NOT NULL DEFAULT 0.5,
    interpretation  TEXT,
    hits            INTEGER NOT NULL DEFAULT 0,
    last_hit_at     INTEGER,
    created_at      INTEGER NOT NULL,
    updated_at      INTEGER
);

CREATE INDEX IF NOT EXISTS idx_cards_kind    ON cards(kind, status);
CREATE INDEX IF NOT EXISTS idx_cards_time    ON cards(happened_from);
CREATE INDEX IF NOT EXISTS idx_cards_context ON cards(context_tag, context_tod);
CREATE INDEX IF NOT EXISTS idx_cards_source  ON cards(source_type);

CREATE TABLE IF NOT EXISTS card_links (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    from_id     TEXT NOT NULL,
    to_id       TEXT NOT NULL,
    kind        TEXT NOT NULL,                      -- causes|follows|contrasts|contradicts|about|evidences
    strength    REAL NOT NULL DEFAULT 0.5,
    reason      TEXT,
    created_at  INTEGER NOT NULL,
    created_by  TEXT NOT NULL,                      -- rule|llm|user
    UNIQUE(from_id, to_id, kind)
);

CREATE INDEX IF NOT EXISTS idx_links_from ON card_links(from_id);
CREATE INDEX IF NOT EXISTS idx_links_to   ON card_links(to_id);
CREATE INDEX IF NOT EXISTS idx_links_kind ON card_links(kind, strength);

CREATE TABLE IF NOT EXISTS day_notes (
    id          TEXT PRIMARY KEY,
    date        TEXT NOT NULL UNIQUE,               -- YYYY-MM-DD
    body        TEXT NOT NULL,
    mood        TEXT,
    open_loops  TEXT,                               -- JSON
    card_refs   TEXT,                               -- JSON
    created_at  INTEGER NOT NULL
);

-- 全文索引（FTS5 外部内容表，跟随 cards 行）
CREATE VIRTUAL TABLE IF NOT EXISTS cards_fts USING fts5(
    title, body, event_cause, event_process, event_result,
    content='cards', content_rowid='rowid'
);

-- 旧数据保留只读标记
PRAGMA user_version = 4;
