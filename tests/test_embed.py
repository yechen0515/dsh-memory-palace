"""阶段 5b 验收：语义路（向量 + 与关键词融合）。

离线测试：嵌入函数用假向量替换，不花钱。
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

from palace import config, db, embed, recall  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")
    if not cond:
        FAILED.append(name)


def main() -> int:
    print("== 阶段 5b 验收：语义路 ==")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        config.MIGRATIONS = HERE / "palace" / "migrations"
        config.DATA = tmp
        config.RAW = tmp / "raw"
        config.DB = tmp / "palace.db"

        con = db.connect(config.DB)
        db.apply_migrations(con)
        now = int(time.time())
        con.execute("INSERT INTO sessions(id,name,created_at) VALUES ('s1','测试会话',?)", (now,))
        con.execute(
            "INSERT INTO episodes(id,session_id,date,start_turn,end_turn,started_at,ended_at,"
            "topic,summary,outcome,weight,created_at) VALUES "
            "('e1','s1','2026-11-16',1,3,?,?,'重建记忆宫殿','目标是永久保存','定了只增不删',0.7,?)",
            (now - 60, now, now),
        )
        con.execute(
            "INSERT INTO observations(id,statement,source_episodes,confidence,version,status,created_at) "
            "VALUES ('o1','主人要求记忆永久不丢','[\"e1\"]',0.9,2,'current',?)",
            (now,),
        )
        con.commit()
        con.close()

        # 假嵌入：含"记忆/丢"的文本 → [1,0]；"记性"查询 → [1,0]
        embed.embed_texts = lambda texts, batch_size=16: [
            ([1.0, 0.0] if ("记忆" in t or "丢" in t) else [0.0, 1.0]) for t in texts
        ]
        embed.embed_query = lambda q: ([1.0, 0.0] if "记性" in q else [0.0, 1.0])
        embed.api_key = lambda: "fake"

        r = embed.backfill()
        check("补向量成功", r["episode"] == 1 and r["observation"] == 1, str(r))
        check("向量统计正确", embed.stats()["total"] == 2, str(embed.stats()))
        check("ready() 为真", embed.ready() is True)

        # 语义命中：查询"记性"（字面不出现）
        rr = recall.search("记性")
        check("语义路被启用", "semantic" in rr["diag"]["routes_used"], str(rr["diag"]["routes_used"]))
        check("降级列表只剩人物", rr["diag"]["routes_degraded"] == ["person"], str(rr["diag"]["routes_degraded"]))
        ids = [h["id"] for h in rr["results"]]
        check("按意思命中情节", "e1" in ids, str(ids))
        check("按意思命中观察", "o1" in ids, str(ids))
        check("结果带语义分", any("semantic" in h["trace"] for h in rr["results"]))

        # 无向量时降级要明说
        con = db.connect()
        con.execute("DELETE FROM embeddings")
        con.commit()
        con.close()
        rr2 = recall.search("记性")
        check("无向量时标记降级", "semantic" in rr2["diag"]["routes_degraded"])

    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 项: {FAILED}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
