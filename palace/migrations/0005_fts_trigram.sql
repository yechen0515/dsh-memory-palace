-- 0005_fts_trigram.sql
-- FTS5 换 trigram 分词器：unicode61 把整句中文当一个 token，"分库"这种词查不到。
-- trigram 支持子串匹配（≥3 字），2 字词由检索层用 LIKE 兜底（卡片量小，够快）。

DROP TABLE IF EXISTS cards_fts;

CREATE VIRTUAL TABLE cards_fts USING fts5(
    title, body, event_cause, event_process, event_result,
    content='cards', content_rowid='rowid',
    tokenize='trigram'
);

INSERT INTO cards_fts(cards_fts) VALUES('rebuild');
