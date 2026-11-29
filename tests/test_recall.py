"""阶段 5 验收：检索（关键词 / 时间 / 会话 + 降级明说）。"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

from palace import config, db, recall  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")
    if not cond:
        FAILED.append(name)


def main() -> int:
    print("== 阶段 5 验收 ==")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        config.MIGRATIONS = HERE / "palace" / "migrations"
        config.DATA = tmp
        config.RAW = tmp / "raw"
        config.DB = tmp / "palace.db"

        con = db.connect(config.DB)
        db.apply_migrations(con)
        now = int(time.time())
        today = time.strftime("%Y-%m-%d", time.localtime(now))
        yesterday = time.strftime("%Y-%m-%d", time.localtime(now - 86400))

        con.execute(
            "INSERT INTO sessions(id,name,created_at) VALUES ('s1','重建记忆宫殿',?)", (now,)
        )
        con.execute(
            "INSERT INTO episodes(id,session_id,date,start_turn,end_turn,started_at,ended_at,"
            "topic,summary,outcome,weight,created_at) VALUES "
            "('e1','s1',?,1,6,?,?,'在新的文件里重建记忆宫殿','目标是不丢记忆','定了只增不删',0.75,?)",
            (today, now - 600, now, now),
        )
        con.execute(
            "INSERT INTO episodes(id,session_id,date,start_turn,end_turn,started_at,ended_at,"
            "topic,summary,outcome,weight,created_at) VALUES "
            "('e2','s1',?,7,9,?,?,'晚餐吃什么','清淡点','定了不吃辣',0.5,?)",
            (yesterday, now - 90000, now - 89940, now),
        )
        con.execute(
            "INSERT INTO observations(id,statement,source_episodes,confidence,version,status,created_at) "
            "VALUES ('o1','主人习惯先做规划再写代码','[\"e1\"]',0.6,2,'current',?)",
            (now,),
        )
        con.commit()
        con.close()

        # 关键词
        r = recall.search("记忆宫殿")
        kinds = {h["kind"] for h in r["results"]}
        check("关键词命中情节", "episode" in kinds, str(kinds))
        check("情节排第一", r["results"][0]["kind"] == "episode" and r["results"][0]["id"] == "e1")

        r_obs = recall.search("规划")
        check("关键词命中观察", any(h["kind"] == "observation" for h in r_obs["results"]),
              str([h["kind"] for h in r_obs["results"]]))

        # 时间
        r2 = recall.search("今天聊了什么")
        ids = [h["id"] for h in r2["results"]]
        check("时间过滤：今天命中 e1", "e1" in ids, str(ids))
        check("时间过滤：昨天的不混进来", "e2" not in ids, str(ids))
        check("时间路被记录", "time" in r2["diag"]["routes_used"], str(r2["diag"]["routes_used"]))

        r3 = recall.search("昨天聊了什么")
        ids3 = [h["id"] for h in r3["results"]]
        check("时间过滤：昨天命中 e2", "e2" in ids3, str(ids3))

        # 会话
        r4 = recall.search("重建记忆宫殿里说了什么")
        check("会话名匹配被记录", "session" in r4["diag"]["routes_used"], str(r4["diag"]["routes_used"]))

        # 无结果
        r5 = recall.search("量子纠缠")
        check("无关查询返回空", r5["results"] == [], str(r5["results"][:1]))
        check("空结果给提示", bool(r5["hint"]))

        # 降级必须明说
        check("降级路被标出", set(r["diag"]["routes_degraded"]) == {"semantic", "person"})
        check("结果带出处", bool(r["results"][0]["trace"].get("date")))

    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 项: {FAILED}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
