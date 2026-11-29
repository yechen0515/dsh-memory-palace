"""关系记忆：印象 → 结论（D09）。

做法：
1. 从观察里挑出"关于人"的（按 data/people.json 的名单匹配）
2. 按向量聚类，把说同一件事的观察归到一起
3. 一组 ≥2 条 → 印象；≥3 条且来自 ≥3 个情节 → 结论
4. 旧的标 superseded，不删；结论的置信度更高

用途：让"按人找"有料——她对这个人的理解，不是散落的观察。
"""

from __future__ import annotations

import hashlib
import json
import re
import time

from . import config, db, embed
from .dedupe import cluster, _compatible, _norm

PERSON_MASTER = ""  # 由 data/people.json 决定
PERSON_SELF = ""

IMPRESSION_MIN = 2
CONCLUSION_MIN = 3
CONCLUSION_EPISODES = 3


STRONG_TRAITS = (
    "喜欢", "讨厌", "习惯", "偏好", "反感", "在意", "害怕", "期待", "介意",
    "不想", "想要", "爱吃", "不爱", "愿意", "担心", "注重",
)
WEAK_TRAITS = ("要求", "决定", "认为", "希望", "确认", "让")
TECH_MARKERS = (
    "端口", "pid", "PID", "路径", "目录", "文件", "版本", "key", "KEY", "API", "http",
    "https", "E:\\", "C:\\", "D:\\", "进程", "报错", "token", "数据库", "sqlite",
    "模型", "参数", "部署", "服务器", "脚本", "代码", "命令", "配置",
)


def _trait_like(statement: str) -> bool:
    """这句话像不像"对人的理解"，而不是技术事实。

    强特质（喜欢/讨厌/习惯…）优先；技术词把"要求/决定"这类弱特质压下去。
    """
    s = statement or ""
    if any(t in s for t in STRONG_TRAITS):
        return True
    if any(t in s for t in TECH_MARKERS):
        return False
    if any(t in s for t in WEAK_TRAITS):
        return True
    return True  # 中性句子保留为印象


def _master() -> str:
    """「主人」这个人：名字在 data/people.json，没有就用通用称呼。"""
    from . import people

    names = people.person_names()
    return names[0] if names else "主人"


def _self_name() -> str:
    """AI 自己在这份记忆里的名字。

    走 people.self_name()（先读 data/people.json 的 "self"），
    别再退回 owner.title()——那会写出英文的 owner 名，与库里的中文名对不上。
    """
    from . import people

    return people.self_name()


def _person_of(statement: str) -> str | None:
    s = (statement or "").strip()
    if s.startswith("主人") or "主人" in s[:6]:
        return _master()
    if s.startswith(("我", "我的", "助手")):
        return _self_name()
    return None


def _load_observations() -> tuple[list[str], dict]:
    con = db.connect(readonly=True)
    try:
        rows = con.execute(
            "SELECT id, statement, confidence, source_episodes FROM observations "
            "WHERE status='current'"
        ).fetchall()
        vec_rows = con.execute(
            "SELECT id, vec FROM embeddings WHERE kind='observation' AND model=?",
            (embed.MODEL,),
        ).fetchall()
    finally:
        con.close()
    vec_by_id = {r["id"]: embed.from_blob(r["vec"]) for r in vec_rows}
    ids, meta = [], {}
    for r in rows:
        if r["id"] not in vec_by_id:
            continue
        person = _person_of(r["statement"])
        if not person or not _trait_like(r["statement"]):
            continue
        ids.append(r["id"])
        meta[r["id"]] = {
            "statement": r["statement"],
            "confidence": float(r["confidence"] or 0.5),
            "episodes": json.loads(r["source_episodes"] or "[]"),
            "person": person,
            "vec": vec_by_id[r["id"]],
        }
    return ids, meta


def build_relations(threshold: float = 0.82, apply: bool = False) -> dict:
    ids, meta = _load_observations()
    # 按人分组后再聚类
    by_person: dict[str, list[str]] = {}
    for i in ids:
        by_person.setdefault(meta[i]["person"], []).append(i)

    try:
        import numpy as np
    except ImportError as e:  # 可选依赖，别甩一个裸 ModuleNotFoundError 给用户
        raise RuntimeError(
            "关系聚类需要 numpy：pip install numpy（或 pip install -e '.[semantic]'）"
        ) from e

    relations = []
    for person, group in by_person.items():
        if not group:
            continue
        m = np.asarray([meta[i]["vec"] for i in group], dtype=np.float32)
        m /= np.linalg.norm(m, axis=1, keepdims=True) + 1e-9
        for g in cluster(group, m, threshold=threshold):
            rep_id = max(g, key=lambda i: (meta[i]["confidence"], len(meta[i]["statement"])))
            rep = meta[rep_id]
            # 只保留与代表句兼容的成员（同一件事换说法的保留，提到别的剔除）
            keep = [i for i in g if _compatible(rep["statement"], meta[i]["statement"], 0.35)]
            if len(keep) < IMPRESSION_MIN:
                continue
            episodes: set[str] = set()
            for i in keep:
                episodes.update(meta[i]["episodes"])
            level = None
            if len(keep) >= CONCLUSION_MIN and len(episodes) >= CONCLUSION_EPISODES:
                level = "conclusion"
            else:
                level = "impression"
            conf = sum(meta[i]["confidence"] for i in keep) / len(keep)
            conf = round(min(0.95, conf + (0.1 if level == "conclusion" else 0.0)), 2)
            relations.append(
                {
                    "id": "re_" + hashlib.sha1(
                        f"{person}|{_norm(rep['statement'])}".encode("utf-8")
                    ).hexdigest()[:16],
                    "person": person,
                    "statement": rep["statement"],
                    "level": level,
                    "sources": keep,
                    "episodes": sorted(episodes),
                    "confidence": conf,
                }
            )

    conclusions = [r for r in relations if r["level"] == "conclusion"]
    stats = {
        "observations": len(ids),
        "relations": len(relations),
        "conclusions": len(conclusions),
        "impressions": len(relations) - len(conclusions),
        "apply": apply,
    }
    if not apply:
        stats["samples"] = [
            {"person": r["person"], "level": r["level"], "statement": r["statement"][:60],
             "sources": len(r["sources"]), "episodes": len(r["episodes"])}
            for r in sorted(conclusions, key=lambda x: -len(x["sources"]))[:5]
        ]
        return stats

    now = int(time.time())
    con = db.connect()
    try:
        new_ids = set()
        for r in relations:
            new_ids.add(r["id"])
            con.execute(
                """INSERT INTO relations(id,person,statement,level,source_episodes,confidence,
                                          believed_at,version,status,created_at)
                   VALUES (?,?,?,?,?,?,?,1,'current',?)
                   ON CONFLICT(id) DO UPDATE SET
                     status='current', believed_until=NULL,
                     confidence=excluded.confidence,
                     source_episodes=excluded.source_episodes,
                     level=excluded.level""",
                (
                    r["id"], r["person"], r["statement"][:400], r["level"],
                    json.dumps(r["episodes"], ensure_ascii=False), r["confidence"], now, now,
                ),
            )
        for row in con.execute("SELECT id FROM relations WHERE status='current'").fetchall():
            if row["id"] not in new_ids:
                con.execute(
                    "UPDATE relations SET status='superseded', believed_until=? WHERE id=?",
                    (now, row["id"]),
                )
        con.execute(
            "INSERT INTO audit_log(actor,action,target,result,at) VALUES (?,?,?,?,?)",
            ("relations", "build_relations", "observations",
             f"relations={len(relations)} conclusions={len(conclusions)}", now),
        )
        con.commit()
    finally:
        con.close()
    return stats


def list_relations(limit: int = 50, person: str | None = None) -> list[dict]:
    if not config.DB.exists():
        return []
    con = db.connect(readonly=True)
    try:
        if person:
            rows = con.execute(
                "SELECT id,person,statement,level,confidence,source_episodes,believed_at "
                "FROM relations WHERE status='current' AND person=? "
                "ORDER BY CASE WHEN level='conclusion' THEN 0 ELSE 1 END, confidence DESC LIMIT ?",
                (person, limit),
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT id,person,statement,level,confidence,source_episodes,believed_at "
                "FROM relations WHERE status='current' "
                "ORDER BY CASE WHEN level='conclusion' THEN 0 ELSE 1 END, confidence DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        con.close()


