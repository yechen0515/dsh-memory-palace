-- 0001_init.sql — 初始 schema
-- 纪律：时间一律整数 epoch；删除一律软删；外键显式；每张表都有幂等键

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_version (
    version    INTEGER PRIMARY KEY,
    applied_at INTEGER NOT NULL
);

-- 机器（主机 / 副机 / 采集节点）
CREATE TABLE IF NOT EXISTS machines (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    role         TEXT NOT NULL CHECK (role IN ('collector','master','backup')),
    token_hash   TEXT,
    last_seen_at INTEGER,
    created_at   INTEGER NOT NULL
);

-- 会话（每个对话窗口）
CREATE TABLE IF NOT EXISTS sessions (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    prev_names  TEXT NOT NULL DEFAULT '[]',
    summary     TEXT,
    first_at    INTEGER,
    last_at     INTEGER,
    turn_count  INTEGER NOT NULL DEFAULT 0,
    created_at  INTEGER NOT NULL
);

-- 原料文件（正文在 data/raw/，这里只登记）
CREATE TABLE IF NOT EXISTS raw_files (
    path        TEXT PRIMARY KEY,
    session_id  TEXT REFERENCES sessions(id),
    date        TEXT NOT NULL,
    sealed_at   INTEGER,
    sha256      TEXT NOT NULL,
    prev_sha256 TEXT,
    machine_id  TEXT REFERENCES machines(id)
);

-- 情节：记忆的基本单位
CREATE TABLE IF NOT EXISTS episodes (
    id             TEXT PRIMARY KEY,
    session_id     TEXT NOT NULL REFERENCES sessions(id),
    date           TEXT NOT NULL,
    start_turn     INTEGER NOT NULL,
    end_turn       INTEGER NOT NULL,
    started_at     INTEGER NOT NULL,
    ended_at       INTEGER NOT NULL,
    topic          TEXT NOT NULL,
    summary        TEXT NOT NULL,
    outcome        TEXT,
    open_questions TEXT,
    weight         REAL NOT NULL DEFAULT 0.5,
    version        INTEGER NOT NULL DEFAULT 1,
    supersedes     TEXT REFERENCES episodes(id),
    status         TEXT NOT NULL DEFAULT 'current' CHECK (status IN ('current','superseded')),
    raw_ranges     TEXT NOT NULL DEFAULT '[]',
    created_at     INTEGER NOT NULL,
    valid_to       INTEGER,
    UNIQUE (session_id, start_turn, end_turn, version)
);

-- 观察（低置信，带出处）
CREATE TABLE IF NOT EXISTS observations (
    id              TEXT PRIMARY KEY,
    statement       TEXT NOT NULL,
    source_episodes TEXT NOT NULL DEFAULT '[]',
    confidence      REAL NOT NULL DEFAULT 0.5,
    version         INTEGER NOT NULL DEFAULT 1,
    supersedes      TEXT REFERENCES observations(id),
    status          TEXT NOT NULL DEFAULT 'current' CHECK (status IN ('current','superseded')),
    created_at      INTEGER NOT NULL,
    valid_to        INTEGER
);

-- 事实（高置信，双时态）
CREATE TABLE IF NOT EXISTS facts (
    id                  TEXT PRIMARY KEY,
    statement           TEXT NOT NULL,
    source_observations TEXT NOT NULL DEFAULT '[]',
    confidence          REAL NOT NULL DEFAULT 0.5,
    believed_at         INTEGER NOT NULL,
    believed_until      INTEGER,
    version             INTEGER NOT NULL DEFAULT 1,
    supersedes          TEXT REFERENCES facts(id),
    status              TEXT NOT NULL DEFAULT 'current' CHECK (status IN ('current','superseded')),
    created_at          INTEGER NOT NULL
);

-- 关系（印象 -> 结论）
CREATE TABLE IF NOT EXISTS relations (
    id              TEXT PRIMARY KEY,
    person          TEXT NOT NULL,
    statement       TEXT NOT NULL,
    level           TEXT NOT NULL CHECK (level IN ('impression','conclusion')),
    source_episodes TEXT NOT NULL DEFAULT '[]',
    confidence      REAL NOT NULL DEFAULT 0.5,
    believed_at     INTEGER NOT NULL,
    believed_until  INTEGER,
    version         INTEGER NOT NULL DEFAULT 1,
    supersedes      TEXT REFERENCES relations(id),
    status          TEXT NOT NULL DEFAULT 'current' CHECK (status IN ('current','superseded')),
    created_at      INTEGER NOT NULL
);

-- 任务队列（断点 / 心跳 / 重试）
CREATE TABLE IF NOT EXISTS jobs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    kind         TEXT NOT NULL,
    cursor       TEXT,
    status       TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','done','failed')),
    attempts     INTEGER NOT NULL DEFAULT 0,
    last_error   TEXT,
    heartbeat_at INTEGER,
    created_at   INTEGER NOT NULL,
    updated_at   INTEGER NOT NULL
);

-- 健康
CREATE TABLE IF NOT EXISTS health (
    key        TEXT PRIMARY KEY,
    value      TEXT,
    updated_at INTEGER NOT NULL
);

-- 审计（只追加）
CREATE TABLE IF NOT EXISTS audit_log (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    actor  TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT,
    result TEXT,
    at     INTEGER NOT NULL
);

-- 中转站收件箱（去重靠 content_hash）
CREATE TABLE IF NOT EXISTS relay_inbox (
    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
    machine_id   TEXT NOT NULL,
    envelope     TEXT NOT NULL,
    content_hash TEXT NOT NULL UNIQUE,
    received_at  INTEGER NOT NULL,
    consumed_at  INTEGER
);

-- 备份库会话（切换 / 回灌）
CREATE TABLE IF NOT EXISTS backup_sessions (
    id          TEXT PRIMARY KEY,
    switched_at INTEGER NOT NULL,
    reason      TEXT,
    restored_at INTEGER,
    mode        TEXT NOT NULL DEFAULT 'backup'
);

CREATE INDEX IF NOT EXISTS idx_episodes_session   ON episodes(session_id, started_at);
CREATE INDEX IF NOT EXISTS idx_episodes_status    ON episodes(status, valid_to);
CREATE INDEX IF NOT EXISTS idx_facts_current      ON facts(status, believed_until);
CREATE INDEX IF NOT EXISTS idx_relations_person   ON relations(person, status);
CREATE INDEX IF NOT EXISTS idx_jobs_status        ON jobs(status, heartbeat_at);
CREATE INDEX IF NOT EXISTS idx_relay_consumed     ON relay_inbox(consumed_at);
CREATE INDEX IF NOT EXISTS idx_audit_at           ON audit_log(at);
