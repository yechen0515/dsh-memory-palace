-- 0003_embeddings.sql — 语义检索用的向量表
-- 一条记忆一个向量；模型名进主键，方便换模型时并存

CREATE TABLE IF NOT EXISTS embeddings (
    kind       TEXT NOT NULL,              -- episode | observation | fact
    id         TEXT NOT NULL,
    model      TEXT NOT NULL,
    dim        INTEGER NOT NULL,
    vec        BLOB NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (kind, id, model)
);

CREATE INDEX IF NOT EXISTS idx_embeddings_kind ON embeddings(kind);
