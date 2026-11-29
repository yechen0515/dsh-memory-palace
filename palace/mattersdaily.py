"""事项层·每日增量维护。

每天跑，做三件不贵的事：
  1) 新卡先「认领」到最近的事项上（按成员卡均值算相似度，纯本地，0 成本）
  2) 有 ≥2 张新卡加入的事项，重写它的「现状 / 最近变化 / 未决」
  3) 认领不上的新卡只记数，不急着建新事项（`palace matters --reset` 会重建）

比全量重建便宜得多：一天一两个事项改写，约几分钱。
"""

from __future__ import annotations

import hashlib
import time
from collections import defaultdict

from . import db, llm

SYSTEM = (
    "你是记忆整理员。下面是一个「事项」最近的事件记录（按时间从早到晚）。"
    "请重写这个事项的现状。\n"
    "只输出 JSON：{\"title\":\"事项名\",\"status\":\"现状一句话\","
    "\"recent\":[\"最近变化1\",\"变化2\"],\"open\":[\"未决1\"]}\n"
    "要求：title ≤14 字；status 说清现在到哪一步；recent 取最近 2-3 个动作（带月-日）；"
    "open 列 0-3 个没解决的；不要编造记录里没有的事。"
)


def run(*, apply: bool = False, min_sim: float = 0.65, refresh: int = 2, no_refresh: bool = False) -> int:
    try:
        import numpy as np
    except ImportError:
        print("事项要向量聚类，需要 numpy：pip install -r requirements.txt")
        return 2

    con = db.connect(readonly=not apply)
    cur = con.cursor()

    matters = {
        r["id"]: dict(r)
        for r in cur.execute(
            "select id,title,body,context_tag from cards where kind='matter' and status='current'"
        )
    }
    if not matters:
        print("还没有事项卡：先跑 `palace matters --apply`")
        con.close()
        return 0

    vec = {}
    for r in cur.execute("select id, vec from embeddings where kind='card'"):
        vec[r["id"]] = np.frombuffer(r["vec"], dtype=np.float32).copy()

    members = defaultdict(list)
    for r in cur.execute("select dst_id, src_id from graph_edges where kind='belongs_to_matter'"):
        if r["dst_id"] in matters and r["src_id"] in vec:
            members[r["dst_id"]].append(r["src_id"])
    print(f"事项 {len(matters)} 个，有成员 {len(members)} 个")

    centroid = {}
    for mid, cids in members.items():
        M = np.stack([vec[c] for c in cids])
        v = M.mean(axis=0)
        v /= np.linalg.norm(v) + 1e-9
        centroid[mid] = v

    have = set()
    for r in cur.execute("select src_id from graph_edges where kind='belongs_to_matter'"):
        have.add(r["src_id"])
    new_cards = [
        (r["id"], r["title"])
        for r in cur.execute("select id, title from cards where kind='event' and status='current'")
        if r["id"] not in have and r["id"] in vec
    ]
    print(f"未归属事件卡: {len(new_cards)}")

    mids = [m for m in centroid if centroid[m] is not None]
    if not mids or not new_cards:
        print("没有可分配的卡")
        con.close()
        return 0
    CM = np.stack([centroid[m] for m in mids])

    gained = defaultdict(int)
    assigned = leftovers = 0
    now = int(time.time())
    for cid, _title in new_cards:
        v = vec[cid]
        v = v / (np.linalg.norm(v) + 1e-9)
        sims = CM @ v
        k = int(np.argmax(sims))
        if float(sims[k]) >= min_sim:
            mid = mids[k]
            if apply:
                cur.execute(
                    "insert or replace into graph_edges(id,src_kind,src_id,dst_kind,dst_id,kind,weight,evidence,created_at) "
                    "values (?,?,?,?,?,?,?,?,?)",
                    (
                        "ed_" + hashlib.sha256(f"card|{cid}|matter|{mid}".encode()).hexdigest()[:16],
                        "card", cid, "matter", mid, "belongs_to_matter",
                        round(float(sims[k]), 2), "daily", now,
                    ),
                )
            members[mid].append(cid)
            gained[mid] += 1
            assigned += 1
        else:
            leftovers += 1
    if apply:
        con.commit()
    print(f"认领到旧事项: {assigned} 张（阈值 {min_sim}）；认领不上: {leftovers} 张")

    todo = [] if no_refresh else [(m, n) for m, n in sorted(gained.items(), key=lambda x: -x[1]) if n >= refresh]
    print(f"需要重写现状的事项: {len(todo)} 个")
    if apply and todo:
        if not llm.has_key():
            print("  没有 LLM key，跳过改写（认领已写入）")
        else:
            for mid, n in todo:
                cids = members[mid]
                rows = cur.execute(
                    f"select title, happened_from from cards where id in ({','.join('?' * len(cids))})",
                    cids,
                ).fetchall()
                rows = sorted(rows, key=lambda r: r["happened_from"] or 0)
                lines, seen = [], set()
                for r in rows[:5] + rows[-20:]:
                    if r["title"] in seen:
                        continue
                    seen.add(r["title"])
                    d = time.strftime("%m-%d", time.localtime(r["happened_from"])) if r["happened_from"] else "?"
                    lines.append(f"{d} {r['title']}")
                user = f"事项名：{matters[mid]['title']}\n" + "\n".join(lines[-25:])
                try:
                    out = llm.chat_json(SYSTEM, user)
                except Exception as e:  # noqa: BLE001
                    print("  [失败]", matters[mid]["title"], e)
                    continue
                parts = [f"现状：{out.get('status') or ''}"]
                if out.get("recent"):
                    parts.append("最近变化：" + "；".join(str(x) for x in out["recent"][:3]))
                if out.get("open"):
                    parts.append("未决：" + "；".join(str(x) for x in out["open"][:3]))
                cur.execute("update cards set body=?, updated_at=? where id=?", ("\n".join(parts), now, mid))
                print(f"  重写【{matters[mid]['title']}】+{n} 张卡")
            con.commit()

    cov = cur.execute("select count(distinct src_id) from graph_edges where kind='belongs_to_matter'").fetchone()[0]
    print(f"当前覆盖: {cov} 张事件卡")
    con.close()
    return 0
