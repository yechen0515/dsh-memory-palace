-- 0011：图与人物表
--
-- 这四张表原来只存在于作者本机的库里（由 tools/ 下手建），没有任何迁移创建它们。
-- 后果：全新装好的库没有 graph_edges / persons，人物图、事项维护、人物检索全部报
-- "no such table"。这里补齐，全部 IF NOT EXISTS，对已有库是幂等的。

CREATE TABLE IF NOT EXISTS graph_edges (
  id TEXT PRIMARY KEY,
  src_kind TEXT NOT NULL,
  src_id TEXT NOT NULL,
  dst_kind TEXT NOT NULL,
  dst_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  weight REAL NOT NULL DEFAULT 0.5,
  evidence TEXT NOT NULL DEFAULT '',
  created_at INTEGER NOT NULL,
  UNIQUE(src_kind, src_id, dst_kind, dst_id, kind)
);

CREATE INDEX IF NOT EXISTS idx_edges_src ON graph_edges(src_kind, src_id);
CREATE INDEX IF NOT EXISTS idx_edges_dst ON graph_edges(dst_kind, dst_id);
CREATE INDEX IF NOT EXISTS idx_edges_kind ON graph_edges(kind);

CREATE TABLE IF NOT EXISTS concepts (
  id TEXT PRIMARY KEY,
  name TEXT UNIQUE NOT NULL,
  type TEXT,
  hits INTEGER DEFAULT 0,
  created_at INTEGER
);

CREATE TABLE IF NOT EXISTS persons (
  id TEXT PRIMARY KEY,
  name TEXT UNIQUE NOT NULL,
  aliases TEXT,
  note TEXT,
  created_at INTEGER
);

CREATE TABLE IF NOT EXISTS person_links (
  id TEXT PRIMARY KEY,
  a TEXT NOT NULL,
  b TEXT NOT NULL,
  kind TEXT NOT NULL,
  confidence REAL DEFAULT 0.7,
  source_obs TEXT,
  created_at INTEGER,
  UNIQUE(a, b, kind)
);
