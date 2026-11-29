"""检索：五路线索融合。

一期可用：关键词 / 时间 / 会话
一期降级：语义（等嵌入）、人物（等关系数据）——降级必须在结果里明说

纪律：返回里永远带 trace（出处）与 diag（用了哪几路、缺哪几路）。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from . import config, db

ROUTES_ALL = ("keyword", "time", "session", "semantic", "person")


@dataclass
class Hit:
    kind: str            # episode | observation | fact
    id: str
    title: str
    snippet: str
    score: float = 0.0
    trace: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "id": self.id,
            "title": self.title,
            "snippet": self.snippet,
            "score": round(self.score, 4),
            "trace": self.trace,
        }


def split_terms(q: str) -> list[str]:
    parts = re.split(r"[\s,，。、；;:：!！?？]+", q.strip())
    return [p for p in parts if p]


def parse_time_filter(q: str) -> tuple[str | None, str | None]:
    """从查询里识别时间词，返回 (start_date, end_date) 的 YYYY-MM-DD。"""
    today = time.localtime()
    y, m, d = today.tm_year, today.tm_mon, today.tm_mday

    def fmt(yy, mm, dd):
        return f"{yy:04d}-{mm:02d}-{dd:02d}"

    def shift(days: int):
        t = time.localtime(time.time() + days * 86400)
        return fmt(t.tm_year, t.tm_mon, t.tm_mday)

    if "今天" in q or "今日" in q:
        return shift(0), shift(0)
    if "昨天" in q or "昨日" in q:
        return shift(-1), shift(-1)
    if "前天" in q:
        return shift(-2), shift(-2)
    if "本周" in q or "这周" in q:
        start = time.localtime(time.time() - ((time.localtime().tm_wday) * 86400))
        return fmt(start.tm_year, start.tm_mon, start.tm_mday), shift(0)
    if "上周" in q:
        start = time.localtime(time.time() - ((time.localtime().tm_wday + 7) * 86400))
        end = time.localtime(time.time() - ((time.localtime().tm_wday + 1) * 86400))
        return fmt(start.tm_year, start.tm_mon, start.tm_mday), fmt(end.tm_year, end.tm_mon, end.tm_mday)
    m1 = re.search(r"(\d{4})-(\d{2})-(\d{2})", q)
    if m1:
        s = m1.group(0)
        return s, s
    m2 = re.search(r"(\d{1,2})月(\d{1,2})[日号]", q)
    if m2:
        s = fmt(y, int(m2.group(1)), int(m2.group(2)))
        return s, s
    return None, None


def _snippet(text: str, terms: list[str], width: int = 60) -> str:
    if not text:
        return ""
    low = text.lower()
    pos = -1
    for t in terms:
        pos = low.find(t.lower())
        if pos >= 0:
            break
    if pos < 0:
        return text[:width].replace("\n", " ")
    start = max(0, pos - width // 3)
    return text[start:start + width].replace("\n", " ")


def _fact_trace(fact_id: str) -> dict:
    con = db.connect(readonly=True)
    try:
        r = con.execute(
            "SELECT confidence, source_observations, believed_at FROM facts WHERE id=?", (fact_id,)
        ).fetchone()
        if not r:
            return {}
        return {
            "confidence": float(r["confidence"] or 0.5),
            "source_observations": r["source_observations"],
            "believed_at": r["believed_at"],
        }
    finally:
        con.close()


def _relation_trace(rel_id: str) -> dict:
    con = db.connect(readonly=True)
    try:
        r = con.execute(
            "SELECT person, level, confidence, source_episodes FROM relations WHERE id=?",
            (rel_id,),
        ).fetchone()
        if not r:
            return {}
        return {
            "person": r["person"],
            "level": r["level"],
            "confidence": float(r["confidence"] or 0.5),
            "source_episodes": r["source_episodes"],
        }
    finally:
        con.close()


def _episode_trace(ep_id: str) -> dict:
    con = db.connect(readonly=True)
    try:
        r = con.execute(
            "SELECT date,start_turn,end_turn,session_id FROM episodes WHERE id=?", (ep_id,)
        ).fetchone()
        if not r:
            return {}
        return {"date": r["date"], "turns": [r["start_turn"], r["end_turn"]], "session_id": r["session_id"]}
    finally:
        con.close()


def search(query: str, *, limit: int = 10) -> dict:
    """返回 {query, results, diag}。"""
    q = (query or "").strip()
    terms = split_terms(q)
    date_from, date_to = parse_time_filter(q)
    diag = {
        "routes_used": [],
        "routes_degraded": [],
        "search_mode": "keyword",
        "time_filter": [date_from, date_to] if date_from else None,
        "semantic_ready": False,
        "person_ready": False,
    }
    if not config.DB.exists():
        return {"query": q, "results": [], "diag": diag}

    con = db.connect(readonly=True)
    hits: dict[str, Hit] = {}
    try:
        # ① 关键词：情节
        rows = con.execute(
            """SELECT id,session_id,date,start_turn,end_turn,topic,summary,outcome,weight,raw_ranges
               FROM episodes WHERE status='current'"""
        ).fetchall()
        used_kw = bool(terms)
        if terms:
            diag["routes_used"].append("keyword")
        for r in rows:
            score = 0.0
            for t in terms:
                tl = t.lower()
                if tl in (r["topic"] or "").lower():
                    score += 3
                if tl in (r["summary"] or "").lower():
                    score += 2
                if tl in (r["outcome"] or "").lower():
                    score += 1
            if date_from and not (date_from <= r["date"] <= date_to):
                continue
            if date_from:
                score += 1.5  # 时间命中加权
                if "time" not in diag["routes_used"]:
                    diag["routes_used"].append("time")
            if score <= 0 and not date_from:
                continue
            h = Hit(
                kind="episode",
                id=r["id"],
                title=r["topic"],
                snippet=_snippet(r["summary"] or r["outcome"] or "", terms),
                score=score + 0.5 * float(r["weight"] or 0.5),
                trace={
                    "date": r["date"],
                    "turns": [r["start_turn"], r["end_turn"]],
                    "file": (r["raw_ranges"] or "[]"),
                    "session_id": r["session_id"],
                    "confidence": "episode",
                },
            )
            hits[h.id] = h

        # ② 关键词：观察
        obs = con.execute(
            "SELECT id,statement,confidence,source_episodes,created_at FROM observations WHERE status='current'"
        ).fetchall()
        for o in obs:
            score = 0.0
            for t in terms:
                if t.lower() in (o["statement"] or "").lower():
                    score += 2.5
            if score <= 0:
                continue
            h = Hit(
                kind="observation",
                id=o["id"],
                title=o["statement"],
                snippet="",
                score=score + float(o["confidence"] or 0.5),
                trace={
                    "source_episodes": o["source_episodes"],
                    "created_at": o["created_at"],
                    "confidence": float(o["confidence"] or 0.5),
                },
            )
            hits[h.id] = h

        # ③ 关键词：事实（最高置信，排前面）
        facts = con.execute(
            "SELECT id,statement,confidence,source_observations,believed_at "
            "FROM facts WHERE status='current'"
        ).fetchall()
        for f in facts:
            score = 0.0
            for t in terms:
                if t.lower() in (f["statement"] or "").lower():
                    score += 5.0
            if score <= 0:
                continue
            hits[f["id"]] = Hit(
                kind="fact",
                id=f["id"],
                title=f["statement"],
                snippet="",
                score=score + float(f["confidence"] or 0.5) + 2.0,
                trace={
                    "confidence": float(f["confidence"] or 0.5),
                    "believed_at": f["believed_at"],
                    "source_observations": f["source_observations"],
                },
            )

        # ④ 关系（关于人的理解）
        rels = con.execute(
            "SELECT id,person,statement,level,confidence,source_episodes "
            "FROM relations WHERE status='current'"
        ).fetchall()
        for r in rels:
            score = 0.0
            for t in terms:
                if t.lower() in (r["statement"] or "").lower() or t in (r["person"] or ""):
                    score += 4.0
            if score <= 0:
                continue
            hits[r["id"]] = Hit(
                kind="relation",
                id=r["id"],
                title=r["statement"],
                snippet="",
                score=score + float(r["confidence"] or 0.5)
                + (1.5 if r["level"] == "conclusion" else 0.5),
                trace={
                    "person": r["person"],
                    "level": r["level"],
                    "confidence": float(r["confidence"] or 0.5),
                    "source_episodes": r["source_episodes"],
                },
            )

        # ⑤ 人物路：查询里点名了人，直接把她对人的理解端出来
        from . import people as _people  # noqa: F401
        if any(p in q for p in _people.person_names()):
            diag["routes_used"].append("person")
            diag["person_ready"] = True
            person_rows = con.execute(
                "SELECT id,person,statement,level,confidence FROM relations "
                "WHERE status='current' "
                "ORDER BY level DESC, confidence DESC LIMIT 10"
            ).fetchall()
            for r in person_rows:
                h = hits.get(r["id"])
                bonus = 4.0 + float(r["confidence"] or 0.5) + (1.5 if r["level"] == "conclusion" else 0.5)
                if h:
                    h.score += bonus
                else:
                    hits[r["id"]] = Hit(
                        kind="relation",
                        id=r["id"],
                        title=r["statement"],
                        snippet="",
                        score=bonus,
                        trace={
                            "person": r["person"],
                            "level": r["level"],
                            "confidence": float(r["confidence"] or 0.5),
                        },
                    )

        # ⑥ 会话名匹配
        if terms:
            sessions = con.execute("SELECT id,name FROM sessions").fetchall()
            term_text = q.lower()
            for s in sessions:
                if s["name"] and s["name"].lower() in term_text:
                    diag["routes_used"].append("session")
                    for h in hits.values():
                        if h.trace.get("session_id") == s["id"]:
                            h.score += 2
    finally:
        con.close()

    if not diag["routes_used"]:
        diag["routes_used"].append("keyword")

    # ④ 语义（向量）：按意思找
    sem_results: list[dict] = []
    try:
        from . import embed

        if embed.ready():
            sem_results = embed.semantic_search(q, top_k=20)
    except Exception as e:
        diag["semantic_error"] = f"{type(e).__name__}: {e}"

    if sem_results:
        diag["routes_used"].append("semantic")
        diag["semantic_ready"] = True
        diag["search_mode"] = "hybrid"
        for s in sem_results:
            boost = max(0.0, s["score"] - 0.25) * 10
            h = hits.get(s["id"])
            if h is not None:
                h.score += boost
                h.trace["semantic"] = s["score"]
                continue
            trace: dict = {"semantic": s["score"], "confidence": s["kind"]}
            if s["kind"] == "episode":
                trace.update(_episode_trace(s["id"]))
            elif s["kind"] == "fact":
                trace.update(_fact_trace(s["id"]))
            elif s["kind"] == "relation":
                trace.update(_relation_trace(s["id"]))
            else:
                trace["statement"] = s["text"]
            hits[s["id"]] = Hit(
                kind=s["kind"],
                id=s["id"],
                title=(s["text"][:48] or "（无语义文本）"),
                snippet="",
                score=boost,
                trace=trace,
            )

    degraded: list[str] = []
    if not diag["semantic_ready"]:
        degraded.append("semantic")
    if not diag["person_ready"]:
        degraded.append("person")
    diag["routes_degraded"] = degraded

    results = sorted(hits.values(), key=lambda h: h.score, reverse=True)[:limit]
    used = "/".join(diag["routes_used"])
    missing = "/".join(diag["routes_degraded"]) or "无"
    hint = (
        f"这轮用了 {used}；缺 {missing}"
        + ("；可以换个说法或指定日期" if not results else "")
    )
    return {
        "query": q,
        "results": [h.as_dict() for h in results],
        "diag": diag,
        "hint": hint,
    }

