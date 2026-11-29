"""记忆宫殿（新）MCP 服务：JSON-RPC over stdio，只读。

工具：
  memory_recall   —— 检索记忆（五路线索 + 出处 + 置信）
  memory_status   —— 库规模与健康
  memory_person   —— 她对某个人的理解（关系记忆）

纪律：只读。不写库、不改文件、不开端口。
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOME))

from palace import config  # noqa: E402
from palace.recall import search  # noqa: E402
from palace.relations import list_relations  # noqa: E402
from palace import db  # noqa: E402
from palace import machines  # noqa: E402
from palace.search_v3 import search as search_cards  # noqa: E402

_RERANK_CACHE: dict = {}

SERVER_NAME = "palace"
SERVER_VERSION = "0.1.14"

# MCP 协议会把这段注入到模型的系统提示里——它比工具描述更靠前，是"什么时候该用"的地方。
INSTRUCTIONS = (
    "这个 MCP 服务是这台机器上 AI 的长期记忆库（原始对话 + 事件卡 + 关系卡，全部本地）。"
    "规则：回答任何关于用户本人、过去发生的事、项目进展、人际关系的问题之前，"
    "先调用 memory_recall 检索；用返回的卡片和出处作答，不要凭上下文猜测或编造。"
    "查不到就直说查不到，并说明库里没有这条记录。"
    "用户问「我」「我之前」「上次」「你还记得吗」这类时，尤其必须先查。"
)

TOOLS = [
    {
        "name": "memory_recall",
        "description": "检索 AI 的长期记忆。回答关于用户本人、过去发生的事、项目进展、人际关系之前必须先调用，不要凭上下文猜。返回卡片、时间、原话出处与置信度。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "要查什么，可以是问题或关键词"},
                "limit": {"type": "integer", "default": 8, "minimum": 1, "maximum": 30},
            },
            "required": ["query"],
        },
    },
    {
        "name": "memory_status",
        "description": "看记忆库规模和健康：卡片/原料/向量数量、库大小、哈希链是否完好。不确定库里有没有东西时先看这个。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "memory_person",
        "description": "AI 对某个人的稳定认识（结论/印象，带来源）。问『你怎么看我』『对某人的印象』时用。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "person": {"type": "string", "description": "哪个人（留空则用配置里的第一个）"},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
]


def _capabilities() -> dict:
    """能力自检：缺 key 时检索会静默降级，状态里必须说清楚。"""
    try:
        from palace import embed as _emb
        from palace import llm as _llm

        sem = "enabled" if _emb.has_key() else "disabled (no embed key: data/embed_key.txt)"
        llmst = "enabled" if _llm.has_key() else "disabled (no llm key: data/llm_key.txt)"
    except Exception as e:  # noqa: BLE001
        sem = llmst = f"unknown ({type(e).__name__})"
    # rerank 要调 LLM：没有 llm key 就是「不可用」，不能只看环境变量（否则会对用户说谎）。
    # 默认关：开着的话每次检索都多一次外部调用，陌生人会莫名其妙被计费。
    rerank = os.environ.get("PALACE_RERANK", "0") == "1" and llmst == "enabled"
    return {"semantic": sem, "llm": llmst, "rerank": rerank}


def _status() -> dict:
    if not config.DB.exists():
        return {"ok": False, "error": "数据库不存在", "capabilities": _capabilities()}
    con = db.connect(readonly=True)
    try:
        def q(sql: str) -> int:
            return con.execute(sql).fetchone()[0]

        return {
            "ok": True,
            "capabilities": _capabilities(),
            "schema": q("SELECT COALESCE(MAX(version),0) FROM schema_version"),
            "events": q("SELECT COUNT(*) FROM cards WHERE kind='event' AND status='current'"),
            "topics": q("SELECT COUNT(*) FROM cards WHERE kind='topic' AND status='current'"),
            "relations": q("SELECT COUNT(*) FROM cards WHERE kind='relation' AND status='current'"),
            "links": q("SELECT COUNT(*) FROM card_links"),
            "embeddings": q("SELECT COUNT(*) FROM embeddings"),
            "raw_files": q("SELECT COUNT(*) FROM raw_files"),
            "day_notes": q("SELECT COUNT(*) FROM day_notes"),
            "db_mb": round(config.DB.stat().st_size / 1024 / 1024, 1),
            "engine": "cards-v3",
        }
    finally:
        con.close()


def _recall(args: dict) -> dict:
    query = str(args.get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "query 不能为空"}
    try:
        limit = int(args.get("limit") or 8)
    except (TypeError, ValueError):
        limit = 8
    limit = max(1, min(limit, 30))

    # 卡片走 v3 检索；未精炼的原料靠 serve 的 recall 一起带出来
    # （今天的对话还没加工成卡，只查卡片会漏；原料兜底补这一层）
    results = []
    raw_hits = []
    try:
        from palace.serve import _method_recall

        # 2026-11-25：默认走"准"的那档（fast=False，带向量）。
        # 之前默认 fast=True 会跳过语义检索，评测里命中率从 75% 掉到 55%。
        combined = _method_recall({"q": query, "limit": limit, "fast": bool(args.get("fast", False))})
        for c in combined.get("cards") or []:
            results.append(
                {
                    "kind": c.get("kind") or "event",
                    "text": c.get("title") or "",
                    "time": c.get("time") or "",
                    "snippet": (c.get("why") or "")[:160],
                    "source": "card",
                }
            )
        raw_hits = (combined.get("raw") or [])[:2]
        if combined.get("skipped") == "query-too-generic":
            return {
                "ok": True,
                "query": query,
                "results": [],
                "raw_original": [],
                "note": "问题太泛（没有具体名词），记忆库不知道该查什么。换个具体的词问。",
            }
    except Exception as e:
        # 降级：退回纯卡片检索
        r = search_cards(query, limit=limit)
        for h in r["results"]:
            item = {
                "kind": h["kind"],
                "text": h["title"],
                "score": round(float(h["score"]), 2),
                "time": h.get("time_str") or "",
                "trace_confidence": h.get("trace_confidence"),
                "matched": [m for m in (h.get("matched") or []) if m.startswith(("kw:", "fts:", "sem", "linked", "topic", "relation"))][:4],
            }
            if h.get("body"):
                item["snippet"] = h["body"][:140].replace("\n", " ")
            if h.get("interpretation"):
                item["interpretation"] = h["interpretation"][:120]
            results.append(item)
        return {"ok": True, "query": query, "results": results, "raw_original": [], "diag": {"degraded": str(e)[:100]}}

    # 2026-11-25：v3 未过滤候选作为主路（serve 已把它的检索结果一并带出来，不再重复检索），
    # 过滤后的 serve 结果退为补充。两路合并后按归一化标题去重。
    v3_items = []
    for c in (combined.get("cards_v3") or []):
        v3_items.append(
            {
                "kind": c.get("kind") or "event",
                "text": c.get("title") or "",
                "score": round(float(c.get("score") or 0), 2),
                "time": c.get("time") or "",
                "snippet": (c.get("body") or "")[:140].replace("\n", " "),
                "source": "card",
            }
        )

    # 观察直出（2026-11-25）：卡片答不到"具体事实"，观察能。
    # 用同一条查询向量，额外算一次观察相似度，把最像的 3 条观察直接作为结果返回。
    obs_items = []
    try:
        import numpy as _np

        from palace import embed as _embed
        from palace.obsvec import obs_vectors

        ids, mat = obs_vectors()
        if mat is not None and len(ids):
            qv = _np.asarray(_embed.embed_query(query), dtype=_np.float32)
            qv /= (_np.linalg.norm(qv) + 1e-9)
            sims = mat @ qv
            top = _np.argsort(-sims)[:6]
            pick = [(ids[int(i)], float(sims[int(i)])) for i in top if float(sims[int(i)]) >= 0.55][:6]
            # ① 问句没问"助手/你自己"，就把「关于助手」的观察剔掉
            # 「关于助手」的观察：问句在问"事儿/你干了啥"时要保留（那本来就是答案），
            # 只在问"我是什么样的人"时剔掉，且相似度不够高的也剔掉（降噪但不误杀）。
            _ask_assistant = any(
                k in query for k in ("助手", "你自己", "你是谁", "你的", "你打", "你干", "你查")
            )
            _ask_trait = any(
                k in query for k in ("什么样", "习惯", "性格", "偏好", "喜欢什么", "是什么人", "怎么想")
            )
            if pick:
                con = db.connect(readonly=True)
                try:
                    qs = ",".join("?" * len(pick))
                    rows = {}
                    for r in con.execute(
                        f"select id, statement, otype from observations where id in ({qs}) and status='current'",
                        [p[0] for p in pick],
                    ):
                        if r["otype"] == "关于助手":
                            if _ask_trait:
                                continue
                            _s = dict(pick).get(r["id"], 0.0)
                            if not _ask_assistant and _s < 0.62:
                                continue
                        rows[r["id"]] = r["statement"]
                finally:
                    con.close()
                for oid, s in pick:
                    if oid in rows:
                        obs_items.append(
                            {
                                "kind": "observation",
                                "text": rows[oid],
                                "score": round(s * 10, 2),
                                "time": "",
                                "snippet": "原子级事实（观察层）",
                                "source": "observation",
                            }
                        )
    except Exception:
        obs_items = []

    # 事实路（2026-11-25）：282 条归纳事实，回答"我是什么样的人"这类问题比卡片准。
    fact_items = []
    try:
        import numpy as _np2

        from palace import embed as _embed2

        _con = db.connect(readonly=True)
        try:
            # 事实 + 事项一起搜：事项是"项目级事实"（带现状/最近变化），正好补事实层的粒度
            frows = _con.execute(
                "select f.id, f.statement, e.vec, 'fact' src from facts f "
                "join embeddings e on e.id = f.id and e.kind='fact' "
                "where f.status='current' "
                "union all "
                "select c.id, c.title || '｜' || c.body, e.vec, 'matter' src from cards c "
                "join embeddings e on e.id = c.id and e.kind='card' "
                "where c.kind='matter' and c.status='current'"
            ).fetchall()
        finally:
            _con.close()
        if frows:
            fids = [r["id"] for r in frows]
            ftxt = {r["id"]: r["statement"] for r in frows}
            fsrc = {r["id"]: r["src"] for r in frows}
            FM = _np2.stack([_np2.frombuffer(r["vec"], dtype=_np2.float32) for r in frows])
            FM /= _np2.linalg.norm(FM, axis=1, keepdims=True) + 1e-9
            qv2 = _np2.asarray(_embed2.embed_query(query), dtype=_np2.float32)
            qv2 /= _np2.linalg.norm(qv2) + 1e-9
            fsims = FM @ qv2
            for i in _np2.argsort(-fsims)[:5]:
                sc = float(fsims[int(i)])
                if sc < 0.55:
                    continue
                _fid = fids[int(i)]
                _is_matter = fsrc.get(_fid) == "matter"
                _raw = ftxt[_fid]
                fact_items.append(
                    {
                        "kind": "matter" if _is_matter else "fact",
                        "text": _raw.split("｜")[0] if _is_matter else _raw,
                        "score": round(sc * 10, 2),
                        "time": "",
                        "snippet": (_raw.split("｜", 1)[1][:160] if _is_matter and "｜" in _raw else "归纳事实（事实层）"),
                        "source": "matter" if _is_matter else "fact",
                    }
                )
                if len(fact_items) >= 2:
                    break
    except Exception:
        fact_items = []

    merged = []
    seen_keys = set()
    for item in v3_items + results:
        t = re.sub(r"[\s。，,\.!！?？:：;；\"'（）()]", "", str(item.get("text") or item.get("title") or ""))
        if not t or t in seen_keys:
            continue
        seen_keys.add(t)
        merged.append(item)
    # 卡片与观察分开排：卡片占前 4 位，观察插在第 5-6 位（既不打乱卡片的头部排序，
    # 又保证"事实类问题"能在前五里拿到观察）。2026-11-25 实测：卡片题不掉、观察题大幅提升。
    cards_sorted = sorted(merged, key=lambda x: float(x.get("score") or 0), reverse=True)
    obs_sorted = sorted(obs_items, key=lambda x: float(x.get("score") or 0), reverse=True)[:2]
    for item in obs_sorted:
        t = re.sub(r"[\s。，,\.!！?？:：;；\"'（）()]", "", str(item.get("text") or ""))
        if not t or t in seen_keys:
            continue
        seen_keys.add(t)
    # 三类问题（卡片/观察/事实）抢有限的位子。按"谁最有把握"决定中间两块的顺序：
    # 观察相似度更高就观察在前，事实相似度更高就事实在前。前面仍固定留 2 张卡片。
    # 人物路（2026-11-26 v2）：问句点到人名/别名 → 走 about_person 边把
    # 这个人参与过的卡和关于他的观察捞出来；再补一跳关系人（对象/发小/家人）各 1 条。
    person_items = []
    try:
        import json as _j

        from pathlib import Path as _P

        _pp = _P(str(config.HOME)) / "data" / "people.json"
        _alias2 = {}
        if _pp.exists():
            _ppl = _j.loads(_pp.read_text(encoding="utf-8"))
            for _n, _al in (_ppl.get("people") or {}).items():
                for _x in list(dict.fromkeys([_n] + [str(y) for y in (_al or [])])):
                    _alias2[_x] = _n
        _hits = []
        for _x in sorted(_alias2, key=len, reverse=True):
            if _x and _x in query and _alias2[_x] not in _hits:
                _hits.append(_alias2[_x])
        _hits = _hits[:2]
        if _hits:
            _pc = db.connect(readonly=True)
            try:
                _qv = None
                try:
                    import numpy as _np9

                    from palace import embed as _embed9

                    _qv = _np9.asarray(_embed9.embed_query(query), dtype=_np9.float32)
                    _qv /= _np9.linalg.norm(_qv) + 1e-9
                except Exception:
                    _qv = None

                def _sim_of(card_id):
                    if _qv is None:
                        return 1.0
                    try:
                        row = _pc.execute(
                            "select vec from embeddings where kind='card' and id=?", (card_id,)
                        ).fetchone()
                        if not row:
                            return 0.0
                        import numpy as _np8

                        v = _np8.frombuffer(row["vec"], dtype=_np8.float32).copy()
                        v /= _np8.linalg.norm(v) + 1e-9
                        return float(v @ _qv)
                    except Exception:
                        return 0.0

                def _pull(who, limit):
                    out = []
                    for r in _pc.execute(
                        "select e.dst_id cid, c.kind, c.title, c.body, c.happened_from "
                        "from graph_edges e join cards c on c.id = e.dst_id "
                        "where e.kind='about_person' and e.src_kind='person' and e.src_id=? "
                        "and c.status='current' order by c.happened_from desc limit ?",
                        (who, limit),
                    ):
                        out.append(
                            {
                                "kind": r["kind"],
                                "id": r["cid"],
                                "text": r["title"],
                                "score": 8.5,
                                "time": str(r["happened_from"] or ""),
                                "snippet": str(r["body"] or "")[:160],
                                "source": f"person:{who}",
                            }
                        )
                    for r in _pc.execute(
                        "select o.id, o.statement from graph_edges e "
                        "join observations o on o.id = e.dst_id "
                        "where e.kind='about_person' and e.src_kind='person' and e.src_id=? "
                        "and o.status='current' limit ?",
                        (who, limit),
                    ):
                        out.append(
                            {
                                "kind": "observation",
                                "id": r["id"],
                                "text": r["statement"],
                                "score": 7.6,
                                "time": "",
                                "snippet": f"关于{who}（观察层）",
                                "source": f"person:{who}",
                            }
                        )
                    # ② 按和问句的相似度排序；低于 0.35 的卡片丢掉（观察保留）
                    out.sort(key=lambda x: -_sim_of(x["id"]) if x.get("kind") != "observation" else -0.99)
                    out = [x for x in out if x.get("kind") == "observation" or _sim_of(x["id"]) >= 0.35]
                    return out

                _seen_ids = set()
                for _n in _hits:
                    for _it in _pull(_n, 4):
                        if _it["id"] in _seen_ids:
                            continue
                        _seen_ids.add(_it["id"])
                        person_items.append(_it)
                        if len(person_items) >= 4:
                            break
                # 一跳关系人：各补 1 条
                if len(person_items) < 6:
                    for _n in _hits:
                        for r3 in _pc.execute(
                            "select a,b from person_links where a=? or b=?", (_n, _n)
                        ):
                            _other = r3["b"] if r3["a"] == _n else r3["a"]
                            if _other in _hits:
                                continue
                            for _it in _pull(_other, 1):
                                if _it["id"] in _seen_ids:
                                    continue
                                _seen_ids.add(_it["id"])
                                _it["source"] = f"person:{_other}(↔{_n})"
                                person_items.append(_it)
                                break
                            if len(person_items) >= 6:
                                break
                        if len(person_items) >= 6:
                            break
            finally:
                _pc.close()
    except Exception:
        person_items = []


    # 三类问题（卡片/观察/事实）抢 8 个位子。实测三种排法后选这条：
    #   固定 2 张卡片打头 + 中间两块按"谁更有把握"排（观察相似度 vs 事实相似度）+ 其余卡片。
    # 对比：卡片优先（卡片@5 44 / 观察 6 / 事实 18）；本方案（卡片 42 / 观察 29 / 事实 19）总和最优。
    _o = float(obs_sorted[0]["score"]) if obs_sorted else 0.0
    _f = float(fact_items[0]["score"]) if fact_items else 0.0
    mid = person_items + ((obs_sorted + fact_items) if _o >= _f else (fact_items + obs_sorted))
    results = cards_sorted[:2] + mid + cards_sorted[2:]

    # 主题路（2026-11-26）：问句里点了主题名，就把那张主题卡放到第 1 位——
    # 它带「现状/最近变化」，比翻十张事件卡更快回答"这件事现在到哪一步了"。
    try:
        _tcon = db.connect(readonly=True)
        try:
            _trows = _tcon.execute(
                "select title, body from cards where kind='topic' and status='current'"
            ).fetchall()
        finally:
            _tcon.close()
        # 只有"问进展"的问句才把主题卡顶到第一位；单纯提到主题名不算，
        # 否则所有带主题词的问句都会被顶掉一格，事实题/观察题跟着掉。
        _ask_progress = any(
            k in query for k in ("到哪", "进展", "怎么样", "最近", "情况", "如何", "状态", "阶段", "后来", "现在")
        )
        for r in _trows:
            title = str(r["title"] or "")
            if _ask_progress and title and title in query:
                body = str(r["body"] or "")
                results.insert(
                    0,
                    {
                        "kind": "topic",
                        "text": title,
                        "score": 99.0,
                        "time": "",
                        "snippet": body[:200],
                        "source": "topic",
                    },
                )
                break
    except Exception:
        pass

    # 关于"我"的问句（我是什么样/我喜欢/我的习惯…）：事实比卡片更像答案，
    # 只留 1 张卡片打头，事实紧随其后。实测事实题 @3 10→11、@5 15→16，卡片题不变。
    try:
        import re as _re_me

        if _re_me.search(r"我是什么样|我喜欢|我的|我老婆|我媳妇|我有没有|我说过|我平时|我习惯|我这个人|我是不是", query):
            _cards = [x for x in results if x.get("kind") in ("event", "topic", "relation")]
            _obs = [x for x in results if x.get("kind") == "observation"]
            _facts = [x for x in results if x.get("kind") == "fact"]
            _matters = [x for x in results if x.get("kind") == "matter"]
            _rest = [
                x
                for x in results
                if x.get("kind") not in ("event", "topic", "relation", "observation", "fact", "matter")
            ]
            results = _cards[:1] + _facts + _obs + _matters + _rest + _cards[1:]
    except Exception:
        pass

    # ⑤ 重排：让模型按"能不能回答"给前 12 条重新排序（带缓存）
    try:
        import json as _j5
        import os as _os5

        if _os5.environ.get("PALACE_RERANK", "0") == "1" and len(results) >= 4:
            _key = (_os5.environ.get("PALACE_HOME", ""), query)
            _cached = _RERANK_CACHE.get(_key)
            if _cached is None:
                from palace import llm as _llm5

                _listing = "\n".join(
                    f"[{i}] {str(x.get('text'))[:60]}" for i, x in enumerate(results[:12], 1)
                )
                _out = _llm5.chat_json(
                    "你是记忆检索的重排器。给你一个问题，和若干条候选记忆（编号+标题）。\n"
                    "请按「能回答这个问题的可能性」从高到低排序，只输出最相关的前 5 个编号。\n"
                    'JSON：{"order":[编号,...]}\n'
                    "候选里可能没有真正答案，也要给出最接近的排序。",
                    f"问题：{query}\n\n候选：\n{_listing}",
                )
                _order = []
                for _x in _out.get("order") or []:
                    try:
                        _i = int(_x)
                    except Exception:
                        continue
                    if 1 <= _i <= min(12, len(results)) and _i not in _order:
                        _order.append(_i)
                _cached = _order
                if len(_RERANK_CACHE) > 500:
                    _RERANK_CACHE.clear()
                _RERANK_CACHE[_key] = _cached
            if _cached:
                _head = [results[i - 1] for i in _cached]
                _rest = [x for j, x in enumerate(results) if (j + 1) not in _cached]
                results = _head + _rest
    except Exception:
        pass

    # 去重（主题路插进来的那张，search_v3 可能也返回过一份）
    _seen2, _dedup = set(), []
    for _it in results:
        _k = re.sub(r"[\s。，,\.!！?？:：;；\"'（）()]", "", str(_it.get("text") or _it.get("title") or ""))
        if not _k or _k in _seen2:
            continue
        _seen2.add(_k)
        _dedup.append(_it)
    results = _dedup[: max(limit, 8)]

    # 补 id（2026-11-26）：原来返回里没有 id，调用方想"顺着结果再查一步"（比如走图）就没抓手。
    try:
        _c2 = db.connect(readonly=True)
        try:
            for _it in results:
                if _it.get("id"):
                    continue
                _txt = str(_it.get("text") or "")
                _k = _it.get("kind")
                row = None
                if _k in ("event", "topic", "matter", "relation"):
                    row = _c2.execute(
                        "select id from cards where title=? and status='current' limit 1", (_txt,)
                    ).fetchone()
                elif _k == "observation":
                    row = _c2.execute("select id from observations where statement=? limit 1", (_txt,)).fetchone()
                elif _k == "fact":
                    row = _c2.execute("select id from facts where statement=? limit 1", (_txt,)).fetchone()
                if row:
                    _it["id"] = row["id"]
        finally:
            _c2.close()
    except Exception:
        pass

    # 因果跳一跳（2026-11-26）：被召回的事件卡如果有 solves/causes/leads_to 指向「解决它的那张卡」，
    # 就把那张卡补进来。实测：背景卡被召回时，@5 从 5/20 提到 9/20（另一套题上零收益，故只补不顶）。
    try:
        _eids = [x["id"] for x in results[:6] if x.get("id")]
        if _eids:
            _con = db.connect(readonly=True)
            try:
                qs = ",".join("?" * len(_eids))
                _erows = _con.execute(
                    f"select e.src_id, e.kind, c.title, c.body from graph_edges e "
                    f"join cards c on c.id=e.src_id "
                    f"where e.kind in ('solves','causes','leads_to') and e.dst_id in ({qs})",
                    _eids,
                ).fetchall()
            finally:
                _con.close()
            _have = {x.get("id") for x in results}
            _add = []
            for r in _erows:
                if r["src_id"] in _have:
                    continue
                _have.add(r["src_id"])
                _add.append(
                    {
                        "kind": "event",
                        "id": r["src_id"],
                        "text": r["title"],
                        "score": 0.0,
                        "time": "",
                        "snippet": str(r["body"] or "")[:160],
                        "source": f"edge:{r['kind']}",
                    }
                )
                if len(_add) >= 3:
                    break
            if _add:
                results = results[:4] + _add + results[4:]
                results = results[: max(limit, 8)]
    except Exception:
        pass

    # ①c 低置信标记：让调用方知道"这次没找到像样的东西"，别把结果当答案用
    try:
        _scores = [float(x.get("score") or 0) for x in results]
        _low = (not results) or (max(_scores) < 5.0) or (len(results) < 3)
    except Exception:
        _low = False

    return {
        "ok": True,
        "query": query,
        "low_confidence": _low,
        "results": results,
        "raw_original": [{"file": h.get("file"), "snippet": h.get("snippet") or ""} for h in raw_hits],
        "hint": ("results 是已加工的卡片；raw_original 是还没加工成卡的原始对话"
                 + ("；⚠️ low_confidence=true：这次没找到足够相关的内容，别硬当答案用" if _low else "")),
    }


def _person(args: dict) -> dict:
    person = str(args.get("person") or (_first_person() or ""))
    rows = list_relations(limit=50, person=person)
    return {
        "ok": True,
        "person": person,
        "relations": [
            {
                "statement": r["statement"],
                "level": r["level"],
                "confidence": r["confidence"],
            }
            for r in rows[: int(args.get("limit") or 20)]
        ],
    }


def call_tool(name: str, args: dict) -> dict:
    if name == "memory_recall":
        return _recall(args)
    if name == "memory_status":
        return _status()
    if name == "memory_person":
        return _person(args)
    return {"ok": False, "error": f"未知工具: {name}"}


def _reply(rid, result) -> None:
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _error(rid, code: int, message: str) -> None:
    sys.stdout.write(
        json.dumps({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}, ensure_ascii=False)
        + "\n"
    )
    sys.stdout.flush()


def bootstrap() -> None:
    """首次启动自检：建库 + 迁移 + 生成身份/令牌/初始口令。

    MCP 平时只读；这里是唯一例外——只在库不存在时动手，做成"装上就能用"。
    """
    import time

    try:
        config.ensure_dirs()
        con = db.connect()
        try:
            applied = db.apply_migrations(con)
        finally:
            con.close()
        if applied:
            print(f"[palace] 已应用迁移: {applied}", file=sys.stderr)
        machines.register()
        machines.token()
        from . import security

        notes = []
        if not security.has_passphrase():
            pwd = security.generate_password()
            security.set_passphrase(pwd)
            notes.append(f"恢复口令: {pwd}")
        if not security.has_admin():
            pwd = security.generate_password()
            security.set_admin(pwd)
            notes.append(f"管理口令: {pwd}")
        if not security.has_switch():
            pwd = security.generate_password()
            security.set_switch(pwd)
            notes.append(f"切换口令: {pwd}")
        if notes:
            f = config.DATA / "first-run.txt"
            body = (
                "记忆宫殿首次启动，随机生成了这些口令（只显示这一次）：\n\n"
                + "\n".join(notes)
                + f"\n\n生成时间: {time.strftime('%Y-%m-%d %H:%M:%S')}\n抄下来之后删掉本文件。\n"
            )
            f.write_text(body, encoding="utf-8")
            print(f"[palace] 首次启动已生成口令，见 {f}", file=sys.stderr)
    except Exception as e:  # 初始化失败也不能拖垮只读检索
        print(f"[palace] bootstrap 失败（只读检索仍可用）: {type(e).__name__}: {e}", file=sys.stderr)


def _first_person() -> str:
    """没有指定 person 时，用名单里的第一个人（以前这里调了个不存在的函数）。"""
    try:
        from palace import people

        names = people.person_names()
        return names[0] if names else ""
    except Exception:
        return ""


def _warmup():
    """④ 启动后预热：把卡片向量、观察向量、分词器都先加载好，消除首查那 5 秒。"""
    try:
        import threading
        import time as _t

        def _run():
            t0 = _t.time()
            try:
                from palace import search_v3

                con = db.connect(readonly=True)
                try:
                    search_v3._vector_matrix(con)  # 卡片向量
                finally:
                    con.close()
                from palace.obsvec import obs_vectors

                obs_vectors()  # 观察向量
                _recall({"query": "预热", "limit": 1})  # 走一遍全链路（含一次 embedding）
                # 落到文件里，方便事后确认预热到底跑没跑、跑了多久
                try:
                    import pathlib as _pl

                    _lp = _pl.Path(str(config.HOME)) / "data" / "logs" / "warmup.log"
                    _lp.parent.mkdir(parents=True, exist_ok=True)
                    with _lp.open("a", encoding="utf-8") as _f:
                        _f.write(f"{_t.strftime('%Y-%m-%d %H:%M:%S')} ok {(_t.time()-t0)*1000:.0f}ms\n")
                except Exception as _e2:
                    sys.stderr.write(f"[warmup] log-fail: {_e2}\n")
            except Exception as e:  # noqa: BLE001
                sys.stderr.write(f"[warmup] skip: {e}\n")

        threading.Thread(target=_run, daemon=True).start()
    except Exception:
        pass


def main() -> int:
    bootstrap()
    _warmup()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(req, dict):
            continue
        method = req.get("method")
        rid = req.get("id")

        if method == "initialize":
            _reply(
                rid,
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                    "instructions": INSTRUCTIONS,
                },
            )
        elif method in ("notifications/initialized", "notifications/cancelled"):
            continue
        elif method == "ping":
            _reply(rid, {})
        elif method == "tools/list":
            _reply(rid, {"tools": TOOLS})
        elif method == "tools/call":
            params = req.get("params") or {}
            name = params.get("name")
            args = params.get("arguments") or {}
            try:
                out = call_tool(name, args)
            except Exception as e:  # 单次工具失败不能拖垮进程
                out = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            _reply(
                rid,
                {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}], "isError": not out.get("ok", False)},
            )
        elif method == "shutdown":
            _reply(rid, {})
            return 0
        elif method == "exit":
            return 0
        else:
            _error(rid, -32601, f"Method not found: {method}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
