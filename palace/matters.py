"""事项卡（kind='matter'）：主题下把相近的事件卡聚成「一件有起止的事」。

做法：
  1) 每张事件卡只归一个主题（取 about_topic 权重最高的那条边）
  2) 主题内按向量相似度聚类（默认 0.72，每组 4–12 张）
  3) 每组交给 LLM：起事项名 + 写「现状 / 最近变化 / 未决」
  4) 同名事项先判断再处理：成员重叠够多 → 合并；不重叠 → 改名区分（不默默覆盖）

前提：有事件卡向量（`palace embed`）和主题边（`palace topics --apply`）。
"""

from __future__ import annotations

import hashlib
import re
import time
from collections import defaultdict

from . import db, llm

BATCH = 5

SYSTEM = (
    "你是记忆整理员。给你一组事件（同一主题下、内容相近的若干件事），"
    "请把它们归纳成一「事项」，并写出它的来龙去脉。\n"
    "只输出 JSON：{\"results\":[{\"i\":序号,\"title\":\"事项名\",\"scope\":\"这组事的共同点\","
    "\"status\":\"现状一句话\",\"recent\":[\"最近变化1\",\"变化2\"],\"open\":[\"未决1\"],\"skip\":false}]}\n"
    "要求：\n"
    "1. title 不超过 14 字，是「一件有起止的事」，不是大领域\n"
    "   （例：装修水电改造 / 换二手过渡机；反例：装修 / 工作）\n"
    "2. scope 用 6-12 字说清这组事到底在讲什么，用来区分同名事项\n"
    "3. status 说清「现在到哪一步了」\n"
    "4. recent 取最近 2-3 个关键动作，open 列 0-3 个没解决的\n"
    "5. 如果这组太杂、凑不成一件事，skip 设 true"
)


def norm_title(t: str) -> str:
    return re.sub(r"[\s。，,\.!！?？:：;；\"'（）()、·—－-]", "", t or "")


def cluster(cids, M, threshold, min_cards, max_cards):
    n = len(cids)
    seen = [False] * n
    out = []
    for i in range(n):
        if seen[i]:
            continue
        sims = M @ M[i]
        members = [j for j in range(n) if sims[j] >= threshold]
        if len(members) < min_cards:
            seen[i] = True
            continue
        members.sort(key=lambda j: -sims[j])
        members = members[:max_cards]
        out.append([cids[j] for j in members])
        for j in members:
            seen[j] = True
    return out


def jaccard(a, b) -> float:
    a, b = set(a), set(b)
    return len(a & b) / max(1, len(a | b))


def dedupe_titles(matters):
    """同名事项：重叠多就合并，不重叠就改名（带月份），绝不直接覆盖。"""
    by_key = defaultdict(list)
    for m in matters:
        by_key[(m["topic"], norm_title(m["title"]))].append(m)

    out = []
    for _key, group in by_key.items():
        if len(group) == 1:
            out.append(group[0])
            continue
        group.sort(key=lambda m: len(m["cards"]), reverse=True)
        base = group[0]
        renamed = []
        for other in group[1:]:
            if jaccard(base["cards"], other["cards"]) >= 0.35:
                base["cards"] = list(dict.fromkeys(base["cards"] + other["cards"]))
                if len(other["body"]) > len(base["body"]):
                    base["body"] = other["body"]
            else:
                span = time.strftime("%m月", time.localtime(other["from"] or time.time()))
                other["title"] = f"{other['title']}（{span}）"
                renamed.append(other)
        out.append(base)
        out.extend(renamed)
    seen = defaultdict(int)
    for m in out:
        k = (m["topic"], norm_title(m["title"]))
        seen[k] += 1
        if seen[k] > 1:
            m["title"] = f"{m['title']}{seen[k]}"
    return out


def run(
    *,
    apply: bool = False,
    reset: bool = False,
    threshold: float = 0.72,
    min_cards: int = 4,
    max_cards: int = 12,
    limit: int = 0,
) -> int:
    try:
        import numpy as np
    except ImportError:
        print("事项要向量聚类，需要 numpy：pip install -r requirements.txt")
        return 2
    if not llm.has_key():
        print("没有 LLM key：给事项起名要调模型。")
        return 2

    con = db.connect(readonly=not apply)
    cur = con.cursor()

    cards = {
        r["id"]: dict(r)
        for r in cur.execute(
            "select id,title,happened_from from cards where kind='event' and status='current'"
        )
    }
    # 不锁模型名：同一张卡可能有多个模型的向量，后写的覆盖前面的
    vec = {}
    for r in cur.execute("select id, vec from embeddings where kind='card'"):
        if r["id"] in cards:
            vec[r["id"]] = np.frombuffer(r["vec"], dtype=np.float32).copy()
    ids = [i for i in vec if i in cards]
    if not ids:
        print("没有可用的卡片向量：先跑 `palace embed`（或 `palace daily`）")
        con.close()
        return 2
    M = np.stack([vec[i] for i in ids])
    M /= np.linalg.norm(M, axis=1, keepdims=True) + 1e-9
    idx_of = {c: k for k, c in enumerate(ids)}
    print(f"事件卡 {len(cards)}，有向量 {len(ids)}")

    best = {}
    for r in cur.execute(
        "select src_id, dst_id, weight from graph_edges where kind='about_topic' and src_kind='card'"
    ):
        c, t, w = r["src_id"], r["dst_id"], float(r["weight"] or 0)
        if c in vec and (c not in best or w > best[c][1]):
            best[c] = (t, w)
    if not best:
        print("还没有主题边：先跑 `palace topics --apply`（主题卡是事项的前提）")
        con.close()
        return 2
    topic_title = {
        r["id"]: r["title"] for r in cur.execute("select id,title from cards where kind='topic'")
    }
    by_topic = defaultdict(list)
    for c, (t, _w) in best.items():
        by_topic[t].append(c)
    print(f"分到 {len(by_topic)} 个主题")

    groups = []
    for t, cids in by_topic.items():
        sub = M[[idx_of[c] for c in cids]]
        for g in cluster(cids, sub, threshold, min_cards, max_cards):
            groups.append((t, g))
    groups.sort(key=lambda g: -len(g[1]))
    print(f"聚出 {len(groups)} 个候选事项（阈值 {threshold}，{min_cards}–{max_cards} 张）")
    if limit:
        groups = groups[:limit]
    if not groups:
        print("没有凑够一组的卡片：调小 --th 或 --min 再试")
        con.close()
        return 0

    matters = []
    for s in range(0, len(groups), BATCH):
        chunk = groups[s : s + BATCH]
        lines = []
        for i, (tid, cids) in enumerate(chunk, start=1):
            items = []
            for cid in cids[:10]:
                d = (
                    time.strftime("%m-%d", time.localtime(cards[cid]["happened_from"]))
                    if cards[cid]["happened_from"]
                    else "?"
                )
                items.append(f"{d} {cards[cid]['title']}")
            lines.append(f"[{i}] 主题={topic_title.get(tid, '?')}｜" + "；".join(items))
        user = "\n".join(lines) + f"\n\n共 {len(chunk)} 组，按 i=1..{len(chunk)} 返回。"
        try:
            out = llm.chat_json(SYSTEM, user)
        except Exception as e:  # noqa: BLE001
            print("  [批次失败]", e)
            continue
        for r in out.get("results") or []:
            try:
                i = int(r.get("i"))
            except Exception:  # noqa: BLE001
                continue
            if not (1 <= i <= len(chunk)) or r.get("skip"):
                continue
            title = str(r.get("title") or "").strip()
            if not title:
                continue
            tid, cids = chunk[i - 1]
            parts = [f"现状：{r.get('status') or ''}"]
            if r.get("scope"):
                parts.append(f"范围：{r['scope']}")
            if r.get("recent"):
                parts.append("最近变化：" + "；".join(str(x) for x in r["recent"][:3]))
            if r.get("open"):
                parts.append("未决：" + "；".join(str(x) for x in r["open"][:3]))
            times = sorted(cards[c]["happened_from"] or 0 for c in cids)
            matters.append(
                {
                    "title": title,
                    "body": "\n".join(parts),
                    "topic": tid,
                    "cards": cids,
                    "from": times[0],
                    "to": times[-1],
                }
            )
        print(f"  已处理 {min(s + BATCH, len(groups))}/{len(groups)} 组，产出 {len(matters)} 个事项")

    before = len(matters)
    matters = dedupe_titles(matters)
    print(f"\n同名处理：{before} → {len(matters)} 个事项")
    for m in matters[:8]:
        print(f"  【{m['title']}】{m['body'].splitlines()[0]}  (挂 {len(m['cards'])} 张)")

    if not apply:
        print("\n（dry：未写库；加 --apply 真写）")
        con.close()
        return 0

    now = int(time.time())
    if reset:
        n = cur.execute("delete from cards where kind='matter'").rowcount
        e = cur.execute(
            "delete from graph_edges where kind='belongs_to_matter' or src_kind='matter' or dst_kind='matter'"
        ).rowcount
        con.commit()
        print(f"已清空旧事项：卡片 {n} 张、边 {e} 条")

    for m in matters:
        mid = "mt_" + hashlib.sha256(f"{m['topic']}|{norm_title(m['title'])}".encode()).hexdigest()[:16]
        cur.execute(
            "insert or replace into cards(id,kind,title,body,status,version,happened_from,happened_to,"
            "context_tag,source_type,confidence,created_at,updated_at,created_by) "
            "values (?,?,?,?,'current',1,?,?,?,'derived',0.8,?,?,'matter_builder')",
            (mid, "matter", m["title"], m["body"], m["from"], m["to"], topic_title.get(m["topic"], ""), now, now),
        )
        for cid in m["cards"]:
            cur.execute(
                "insert or replace into graph_edges(id,src_kind,src_id,dst_kind,dst_id,kind,weight,evidence,created_at) "
                "values (?,?,?,?,?,?,?,?,?)",
                (
                    "ed_" + hashlib.sha256(f"card|{cid}|matter|{mid}".encode()).hexdigest()[:16],
                    "card", cid, "matter", mid, "belongs_to_matter", 1.0, "cluster", now,
                ),
            )
        cur.execute(
            "insert or replace into graph_edges(id,src_kind,src_id,dst_kind,dst_id,kind,weight,evidence,created_at) "
            "values (?,?,?,?,?,?,?,?,?)",
            (
                "ed_" + hashlib.sha256(f"matter|{mid}|topic|{m['topic']}".encode()).hexdigest()[:16],
                "matter", mid, "topic", m["topic"], "about_topic", 1.0, "cluster", now,
            ),
        )
    con.commit()
    n = cur.execute("select count(*) from cards where kind='matter' and status='current'").fetchone()[0]
    cov = cur.execute("select count(distinct src_id) from graph_edges where kind='belongs_to_matter'").fetchone()[0]
    print(f"\n已写入：事项卡 {n} 张，覆盖事件卡 {cov}/{len(cards)}")
    con.close()
    return 0
