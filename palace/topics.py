"""主题卡（L3）：一件事的长期脉络 + 当前判断。

话题从哪来：`PALACE_HOME/data/topics.json`，格式

    {"装修": ["装修", "瓷砖", "水电"], "换车": ["换车", "二手车"]}

没有这个文件、库里也没有主题卡时，本命令什么都不做并告诉你怎么配——
主题是**用户自己的话题**，代码里不许写死。

纪律（D23）：一张主题卡至少挂 2 张事件卡当证据，否则不建。
"""

from __future__ import annotations

import hashlib
import json
import time

from . import config, db, llm

MAX_CARDS = 80

SYSTEM = """你是记忆整理助手。下面是一个话题的一批事件记录，按时间从早到晚。
请归纳出这个话题的「长期脉络」和「当前判断」。

要求：
- status：现状，一句话说清「截至现在这件事到哪一步了」
- recent：最近 2-3 个关键动作，每条带日期（格式 月-日）
- 脉络：从哪开始、经过哪些关键节点、现在到哪了（3-6 句，要有时间感）
- 当前判断：一句话，现在该怎么看这件事
- 必须引用编号当依据
- 只写这个话题本身：记录里混进别的话题（健康、买车、家庭）就忽略，不要写进脉络
- 只输出 JSON：
{"status": "现状一句话", "recent": ["10-15 做了X", "10-20 又Y"], "thread": "脉络文字", "judgement": "一句话判断", "open_loops": ["未决项..."], "evidence": [编号...], "confidence": 0.0}"""


def load_topics() -> dict[str, list[str]]:
    """读 data/topics.json → {话题: [关键词...]}。读不到返回空。"""
    path = config.DATA / "topics.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    out: dict[str, list[str]] = {}
    if isinstance(doc, dict):
        for name, keys in doc.items():
            if isinstance(keys, list) and keys:
                out[str(name)] = [str(k) for k in keys]
            else:
                out[str(name)] = [str(name)]
    return out


def gather(con, keys: list[str], topic_id: str | None = None, limit: int = MAX_CARDS) -> list[dict]:
    """取这个话题的事件卡：最近的为主，最早的留一点（只看最早会写出过期的"现状"）。

    优先走 `about_topic` 边（向量建的，已经归一到一个话题下）；没有边才退回关键词扫描。
    退回时必须命中话题名本身——只用 "L1/L2/卡片层" 这种泛词扫，会把健康、买车那些
    八竿子打不着的卡也收进来，脉络就写飞了（真库上实测过）。
    """
    rows: list[dict] = []
    if topic_id:
        rows = [
            dict(r)
            for r in con.execute(
                """SELECT c.id, c.title, c.body, c.event_process, c.interpretation,
                          c.happened_from, c.importance
                   FROM graph_edges e JOIN cards c ON c.id = e.src_id
                   WHERE e.kind='about_topic' AND e.src_kind='card'
                     AND e.dst_kind='topic' AND e.dst_id=?
                     AND c.kind='event' AND c.status='current'
                   ORDER BY c.happened_from""",
                (topic_id,),
            )
        ]
        if len(rows) < 2:
            rows = []
    if not rows:
        anchor = keys[0].lower() if keys else ""
        for r in con.execute(
            """SELECT id, title, body, event_process, interpretation, happened_from, importance
               FROM cards WHERE kind='event' AND status='current' ORDER BY happened_from"""
        ):
            text = " ".join([r["title"] or "", r["body"] or "", r["event_process"] or ""]).lower()
            if anchor and anchor not in text:
                continue
            if not any(k.lower() in text for k in keys):
                continue
            rows.append(dict(r))
    if len(rows) <= limit:
        return rows
    head = rows[:15]
    tail = rows[-(limit - 15):]
    seen = {r["id"] for r in head}
    out = head + [r for r in tail if r["id"] not in seen]
    out.sort(key=lambda r: r["happened_from"] or 0)
    return out


def run(*, apply: bool = False, only: str | None = None) -> int:
    topics = load_topics()
    if not topics:
        print("没有可用的主题：先写 data/topics.json")
        print('  格式：{"装修": ["装修", "瓷砖"], "换车": ["换车", "二手车"]}')
        print("  （主题是用户自己的话题，代码里不写死任何话题）")
        return 2
    if only and only not in topics:
        print(f"topics.json 里没有这个主题：{only}")
        print("现有：" + "、".join(topics))
        return 2
    if not llm.has_key():
        print("没有 LLM key：归纳主题卡要调模型。")
        return 2

    targets = [only] if only else list(topics)
    con = db.connect()
    written = 0
    try:
        for topic in targets:
            card_id = "tp_" + hashlib.sha256(topic.encode("utf-8")).hexdigest()[:16]
            cards = gather(con, topics[topic], topic_id=card_id)
            print(f"\n=== {topic}: {len(cards)} 张事件卡")
            if len(cards) < 2:
                print("  证据不足（少于 2 张），跳过——这是 D23：没有证据不许建主题卡")
                continue
            listing = "\n".join(
                f"{i + 1}. "
                f"{time.strftime('%Y-%m-%d', time.localtime(c['happened_from'])) if c['happened_from'] else '????'}"
                f"｜{c['title']}｜{(c['interpretation'] or '')[:60]}"
                for i, c in enumerate(cards)
            )[:8000]
            try:
                out = llm.chat_json(SYSTEM, listing, timeout=120, retries=1)
            except Exception as e:  # noqa: BLE001
                print("  LLM 失败:", e)
                continue
            thread = (out.get("thread") or "").strip()
            judge = (out.get("judgement") or "").strip()
            if not thread or not judge:
                print("  输出不完整，跳过")
                continue
            print(f"  脉络: {thread[:160]}")
            print(f"  判断: {judge}")
            if out.get("open_loops"):
                print(f"  未决: {out['open_loops']}")
            if not apply:
                continue

            now = int(time.time())
            card_id = "tp_" + hashlib.sha256(topic.encode("utf-8")).hexdigest()[:16]
            parts = []
            if out.get("status"):
                parts.append("现状：" + str(out["status"]).strip())
            if out.get("recent"):
                parts.append("最近变化：" + "；".join(str(x) for x in out["recent"][:3]))
            parts.append(thread)
            body = "\n".join(parts)
            if out.get("open_loops"):
                body += "\n\n未决：\n" + "\n".join(f"- {x}" for x in out["open_loops"])
            con.execute(
                """INSERT INTO cards(id,kind,title,body,status,version,context_project,source_type,
                                     confidence,interpretation,created_at,updated_at)
                   VALUES (?, 'topic', ?, ?, 'current', 1, ?, 'inference', ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                     body=excluded.body, confidence=excluded.confidence,
                     interpretation=excluded.interpretation, updated_at=excluded.updated_at""",
                (card_id, topic, body, topic, float(out.get("confidence") or 0.7), judge, now, now),
            )
            linked = 0
            for idx in out.get("evidence") or []:
                try:
                    ev = cards[int(idx) - 1]["id"]
                except (ValueError, IndexError, TypeError):
                    continue
                cur = con.execute(
                    """INSERT INTO card_links(from_id,to_id,kind,strength,reason,created_at,created_by)
                       VALUES (?,?,?,?,?,?,?)
                       ON CONFLICT(from_id,to_id,kind) DO NOTHING""",
                    (card_id, ev, "evidences", 0.8, topic, now, "llm"),
                )
                linked += cur.rowcount
                # 同时记一条 about_topic 边：事项层靠它把事件卡分到主题下。
                # 用 INSERT OR IGNORE：要是 build_edges 已经用余弦连过同一对，
                # 别用 0.8 把它的权重覆盖掉（两个权重混着比会失真）。
                con.execute(
                    "INSERT OR IGNORE INTO graph_edges(id,src_kind,src_id,dst_kind,dst_id,kind,weight,evidence,created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        "ed_" + hashlib.sha256(f"card|{ev}|topic|{card_id}".encode()).hexdigest()[:16],
                        "card", ev, "topic", card_id, "about_topic", 0.8, "evidence", now,
                    ),
                )
            con.commit()
            written += 1
            print(f"  写入主题卡 {card_id}，证据边 {linked} 条")
    finally:
        con.close()
    if not apply:
        print("\n（只出计划；加 --apply 真写）")
    else:
        print(f"\n写入主题卡 {written} 张")
    return 0
