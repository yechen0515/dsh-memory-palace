"""事实收敛：观察 → 事实（D09 第二级）。

一期用确定性规则（不调 LLM）：
  - 把观察按"规范化后完全相同"分组
  - 一组至少 2 条、且来自至少 2 个不同情节 → 升为事实
  - 事实保留全部来源观察 id，可点回原话

幂等：事实 id 由规范化文本派生，重跑只补不重。
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import defaultdict

from . import config, db

FACT_MIN_SOURCES = 2
FACT_MIN_EPISODES = 2


def _norm(s: str) -> str:
    return re.sub(r"[\s，。！？、；：,.!?;:（）()\[\]\"'…—\-]", "", s or "")


def _fact_id(norm_text: str) -> str:
    return "fa_" + hashlib.sha1(norm_text.encode("utf-8")).hexdigest()[:16]


def build_facts(apply: bool = False) -> dict:
    if not config.DB.exists():
        raise FileNotFoundError("数据库不存在")
    con = db.connect(readonly=True)
    try:
        rows = con.execute(
            "SELECT id,statement,confidence,source_episodes,created_at "
            "FROM observations WHERE status='current'"
        ).fetchall()
        existing = {
            r["id"]
            for r in con.execute("SELECT id FROM facts WHERE status='current'")
        }
    finally:
        con.close()

    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        try:
            eps = json.loads(r["source_episodes"] or "[]")
        except (json.JSONDecodeError, TypeError):
            eps = []
        groups[_norm(r["statement"])].append(
            {
                "id": r["id"],
                "statement": r["statement"],
                "confidence": float(r["confidence"] or 0.5),
                "episodes": eps,
                "created_at": r["created_at"],
            }
        )

    facts = []
    for norm_text, items in groups.items():
        if not norm_text:
            continue
        distinct_eps = {e for it in items for e in it["episodes"]}
        if len(items) < FACT_MIN_SOURCES and len(distinct_eps) < FACT_MIN_EPISODES:
            continue
        fid = _fact_id(norm_text)
        if fid in existing:
            continue
        best = max(items, key=lambda x: x["confidence"])
        conf = round(min(0.95, sum(it["confidence"] for it in items) / len(items) + 0.1), 2)
        facts.append(
            {
                "id": fid,
                "statement": best["statement"],
                "sources": [it["id"] for it in items],
                "episodes": sorted(distinct_eps),
                "confidence": conf,
                "believed_at": min(it["created_at"] for it in items),
            }
        )

    stats = {
        "observations": len(rows),
        "groups": len(groups),
        "facts": len(facts),
        "existing": len(existing),
        "apply": apply,
    }
    if not apply:
        stats["samples"] = facts[:5]
        return stats

    now = int(time.time())
    con = db.connect()
    try:
        for f in facts:
            con.execute(
                """INSERT OR IGNORE INTO facts(
                     id,statement,source_observations,confidence,believed_at,
                     version,status,created_at)
                   VALUES (?,?,?,?,?,1,'current',?)""",
                (
                    f["id"],
                    f["statement"][:500],
                    json.dumps(f["sources"], ensure_ascii=False),
                    f["confidence"],
                    f["believed_at"],
                    now,
                ),
            )
        con.execute(
            "INSERT INTO audit_log(actor,action,target,result,at) VALUES (?,?,?,?,?)",
            ("facts", "build_facts", "observations", f"new={len(facts)}", now),
        )
        con.commit()
    finally:
        con.close()
    return stats


def list_facts(limit: int = 50) -> list[dict]:
    if not config.DB.exists():
        return []
    con = db.connect(readonly=True)
    try:
        return [
            dict(r)
            for r in con.execute(
                "SELECT id,statement,confidence,source_observations,believed_at,created_at "
                "FROM facts WHERE status='current' ORDER BY confidence DESC, created_at DESC LIMIT ?",
                (limit,),
            )
        ]
    finally:
        con.close()
