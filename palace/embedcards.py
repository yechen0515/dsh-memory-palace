"""给卡片算向量（`embeddings(kind='card')`）。

为什么单独一层：`embed` 那条命令补的是情节和观察；卡片是后面才生成的，
没有卡片向量，事项聚类（`matters`）就无从下手。

只算还没有向量的卡；换模型按 model 分键另存，不覆盖旧向量。
"""

from __future__ import annotations

import time

from . import db, embed

BATCH = 32


def card_text(r) -> str:
    parts = [r["title"] or ""]
    for k in ("event_process", "event_result", "body"):
        v = r[k]
        if v and v != "unknown":
            parts.append(v)
    return "\n".join(parts)[:1200]


def run(*, limit: int = 0, force: bool = False) -> dict:
    if not embed.has_key():
        print("没有嵌入 key：卡片向量算不了（放 data/embed_key.txt 或设 PALACE_EMBED_KEY）")
        return {"done": 0, "failed": 0, "skipped": True}

    con = db.connect()
    try:
        if force:
            rows = con.execute(
                """SELECT c.id, c.title, c.event_process, c.event_result, c.body
                   FROM cards c WHERE c.kind IN ('event','relation','topic')
                   ORDER BY c.happened_from"""
            ).fetchall()
        else:
            rows = con.execute(
                """SELECT c.id, c.title, c.event_process, c.event_result, c.body
                   FROM cards c
                   WHERE c.kind IN ('event','relation','topic')
                     AND NOT EXISTS (SELECT 1 FROM embeddings e
                                     WHERE e.kind='card' AND e.id=c.id AND e.model=?)
                   ORDER BY c.happened_from""",
                (embed.MODEL,),
            ).fetchall()
        todo = rows[: (limit or len(rows))]
        print(f"待算卡片向量 {len(rows)} 张，本轮 {len(todo)}")
        if not todo:
            return {"done": 0, "failed": 0}

        done = failed = 0
        t0 = time.time()
        for i in range(0, len(todo), BATCH):
            batch = todo[i : i + BATCH]
            try:
                vecs = embed.embed_texts([card_text(r) for r in batch], batch_size=BATCH)
            except Exception as e:  # noqa: BLE001
                failed += len(batch)
                print(f"  批次失败 {i}: {type(e).__name__}: {e}")
                continue
            now = int(time.time())
            for r, v in zip(batch, vecs):
                if not v:
                    failed += 1
                    continue
                con.execute(
                    "INSERT OR REPLACE INTO embeddings(kind,id,model,dim,vec,updated_at) VALUES (?,?,?,?,?,?)",
                    ("card", r["id"], embed.MODEL, len(v), embed.to_blob(v), now),
                )
                done += 1
            con.commit()
            rate = (time.time() - t0) / max(done, 1)
            print(f"  已写 {done}/{len(todo)}，失败 {failed}，{rate:.2f}s/张")
        return {"done": done, "failed": failed}
    finally:
        con.close()
