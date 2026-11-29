"""人物网：把「人」连到事件卡和观察上。

产物：
  persons        人/角色节点（有名字用名字，没名字用角色名，如「老师」「同事」）
  graph_edges    person → card         kind='about_person'
                 person → observation  kind='about_person'

别名表在 `PALACE_HOME/data/people.json`，格式：

    {"people": {"张三": ["老三", "三哥"], "妈妈": ["母亲", "老妈"]},
     "role_words": ["老师", "同事", "朋友"]}

没有这个文件也能跑：只会按角色词建节点。人物关系（谁和谁是什么）不在这里，
这里只回答「这件事跟谁有关」。
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import Counter, defaultdict

from . import config, db

MIN_MENTIONS = 4  # 角色词被提到 4 次以上才建节点
# 这些角色词太泛，不做节点（会把"朋友"这种泛指全挂一起）
SKIP_ROLES = {"对象", "领导", "客户", "同学", "发小", "兄弟", "主任", "护士长", "老公"}
DEFAULT_ROLE_WORDS = ["老师", "同事", "朋友", "妹妹", "妈妈", "爸爸", "母亲", "父亲", "媳妇", "老婆"]


def _hid(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def load_aliases() -> tuple[dict[str, str], list[str]]:
    """读 people.json → (别名→人, 角色词表)。文件不存在就用默认角色词。"""
    path = config.DATA / "people.json"
    data: dict = {}
    if path.exists():
        try:
            # utf-8-sig：Windows 记事本写的 JSON 常带 BOM
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            data = {}
    alias2person: dict[str, str] = {}
    for name, al in (data.get("people") or {}).items():
        for x in dict.fromkeys([name] + [str(y) for y in (al or [])]):
            alias2person[x] = name
    role_words = data.get("role_words") or DEFAULT_ROLE_WORDS
    return alias2person, list(role_words)


def run(*, apply: bool = False) -> int:
    alias2person, role_words = load_aliases()
    con = db.connect(readonly=not apply)
    cur = con.cursor()

    cards = cur.execute(
        "select id, kind, title, body, quote from cards where status='current'"
    ).fetchall()
    obs = cur.execute("select id, statement from observations where status='current'").fetchall()
    print(f"卡片 {len(cards)}，观察 {len(obs)}")
    if not cards and not obs:
        print("库里还没有卡片和观察，先跑 cards / derive")
        con.close()
        return 0

    # 角色词统计（观察 + 卡片标题）
    role_count: Counter = Counter()
    for r in obs:
        for w in role_words:
            if w in (r["statement"] or ""):
                role_count[w] += 1
    for r in cards:
        for w in role_words:
            if w in (r["title"] or ""):
                role_count[w] += 1
    extra_roles = [w for w, n in role_count.items() if n >= MIN_MENTIONS and w not in SKIP_ROLES]
    print(f"提及 ≥{MIN_MENTIONS} 次的角色词:", {w: role_count[w] for w in extra_roles})

    for w in extra_roles:
        alias2person.setdefault(w, w)
    aliases = sorted(set(alias2person), key=len, reverse=True)
    if not aliases:
        print("没有可用的名字或角色词：写 data/people.json 再跑")
        con.close()
        return 0

    def persons_in(text: str) -> list[str]:
        text = text or ""
        hit, used = [], []
        for al in aliases:
            if al and al in text:
                if any(al in h for h in used):  # 长别名优先：长名字不会被短名字抢先匹配
                    continue
                used.append(al)
                p = alias2person[al]
                if p not in hit:
                    hit.append(p)
        return hit

    # 精度过滤：只在「标题 / 原话 / 正文出现 ≥3 次」时才连边，
    # 否则一张偶然提到某人的卡会被错挂到他名下。
    per_card: dict[str, list[str]] = defaultdict(list)
    for r in cards:
        title = r["title"] or ""
        body = r["body"] or ""
        quote = r["quote"] or ""
        for p in persons_in(" ".join([title, body, quote])):
            aliases_p = [a for a, n in alias2person.items() if n == p]
            hit_title = any(a in title for a in aliases_p)
            hit_quote = any(a in quote for a in aliases_p)
            cnt = sum(body.count(a) for a in aliases_p)
            if hit_title or hit_quote or cnt >= 3:
                per_card[p].append(r["id"])

    per_obs: dict[str, list[str]] = defaultdict(list)
    for r in obs:
        for p in persons_in(r["statement"]):
            per_obs[p].append(r["id"])

    all_persons = set(per_card) | set(per_obs)
    print(f"涉及人物/角色 {len(all_persons)} 个")
    for p in sorted(all_persons, key=lambda x: -len(per_card.get(x, []))):
        print(f"  {p}: 卡片 {len(per_card.get(p, []))} 张 / 观察 {len(per_obs.get(p, []))} 条")

    if not apply:
        print("\n（dry：未写库；加 --apply 真写）")
        con.close()
        return 0

    now = int(time.time())
    for p in all_persons:
        cur.execute(
            "insert or ignore into persons(id,name,aliases,note,created_at) values (?,?,?,?,?)",
            (_hid("person", p), p, json.dumps([p], ensure_ascii=False), "", now),
        )
    # 旧的 about_person 边整批重建（幂等：跑几次结果一样）
    cur.execute("delete from graph_edges where kind='about_person'")
    n = 0
    for p, ids in per_card.items():
        for cid in ids:
            cur.execute(
                "insert or replace into graph_edges(id,src_kind,src_id,dst_kind,dst_id,kind,weight,evidence,created_at) "
                "values (?,?,?,?,?,?,?,?,?)",
                (_hid("person", p, "card", cid), "person", p, "card", cid, "about_person", 1.0, "mention", now),
            )
            n += 1
    for p, ids in per_obs.items():
        for oid in ids:
            cur.execute(
                "insert or replace into graph_edges(id,src_kind,src_id,dst_kind,dst_id,kind,weight,evidence,created_at) "
                "values (?,?,?,?,?,?,?,?,?)",
                (_hid("person", p, "obs", oid), "person", p, "observation", oid, "about_person", 1.0, "mention", now),
            )
            n += 1
    con.commit()
    total = cur.execute("select count(*) from persons").fetchone()[0]
    print(f"\n已写入 about_person 边 {n} 条；persons {total} 个")
    con.close()
    return 0
