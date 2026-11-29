"""去重：近重复的观察/事实/卡片合并。

纪律：
- D03：旧的标 superseded + valid_to，绝不物理删
- 合并时把来源（source_episodes / source_observations）求并集，溯源不丢
- 安全阀：否定词不一致的不合并（"喜欢" vs "不喜欢" 余弦也很高）
- 安全阀：字面 2-gram 重合度 <0.4 的不合并（防止意思相近但内容不同）
- 卡片合并记 `dup_of`（指向留存卡），检索靠 `palace/redirects.py` 沿它跳

用法：
    palace dedupe --kind observations --threshold 0.93 [--apply]
    palace dedupe --kind facts --threshold 0.90 --apply
    palace dedupe --cards --apply          # 卡片近重复折叠（同日/同段/标题近）
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import time

try:  # numpy 是可选依赖：没有它只影响向量聚类，不能影响 MCP 启动
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

from . import config, db, embed

NEGATIONS = ("不", "没", "别", "勿", "未", "无")
# 含否定字但其实不是否定的词（"特别"里的"别"、"区别"里的"别"）
NEG_FALSE_POSITIVES = (
    "特别", "分别", "区别", "类别", "告别", "个别", "识别", "性别",
    "级别", "派别", "判别", "鉴别", "差别", "无比", "无论", "未来",
)


def _norm(text: str) -> str:
    return re.sub(r"[\s，。！？、；：,.!?;:（）()\[\]\"'…—\-]", "", text or "")


def _bigrams(s: str) -> set[str]:
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) > 1 else {s}


def _has_negation(text: str) -> bool:
    t = text
    for w in NEG_FALSE_POSITIVES:
        t = t.replace(w, "")
    return any(x in t for x in NEGATIONS)


def _compatible(a: str, b: str, min_jaccard: float = 0.4) -> bool:
    """安全阀：否定词方向不一致、或字面差太多的，不许合并。"""
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return False
    if _has_negation(na) != _has_negation(nb):
        return False
    ba, bb = _bigrams(na), _bigrams(nb)
    if not ba or not bb:
        return False
    jacc = len(ba & bb) / len(ba | bb)
    return jacc >= min_jaccard


def _load(kind: str):
    """返回 (ids, vectors, meta)。meta: id -> dict"""
    _require_numpy()
    con = db.connect(readonly=True)
    try:
        rows = con.execute(
            "SELECT id, vec FROM embeddings WHERE kind=? AND model=?", (kind, embed.MODEL)
        ).fetchall()
        vec_by_id = {r["id"]: embed.from_blob(r["vec"]) for r in rows}

        if kind == "observation":
            items = con.execute(
                "SELECT id, statement, confidence, source_episodes, version "
                "FROM observations WHERE status='current'"
            ).fetchall()
        elif kind == "fact":
            items = con.execute(
                "SELECT id, statement, confidence, source_observations, version "
                "FROM facts WHERE status='current'"
            ).fetchall()
        else:
            raise ValueError(f"不支持的 kind: {kind}")
    finally:
        con.close()

    ids, vecs, meta = [], [], {}
    for r in items:
        v = vec_by_id.get(r["id"])
        if v is None:
            continue
        ids.append(r["id"])
        vecs.append(v)
        meta[r["id"]] = dict(r)
    if not ids:
        return [], np.zeros((0, 0), dtype=np.float32), {}
    m = np.asarray(vecs, dtype=np.float32)
    m /= np.linalg.norm(m, axis=1, keepdims=True) + 1e-9
    return ids, m, meta


def _require_numpy():
    if np is None:
        raise RuntimeError(
            "这一项需要 numpy（向量聚类）：pip install numpy，或 pip install -e '.[semantic]'"
        )


def cluster(ids: list[str], m: "np.ndarray", threshold: float = 0.93, chunk: int = 512) -> list[list[str]]:
    _require_numpy()
    n = len(ids)
    if n == 0:
        return []
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for start in range(0, n, chunk):
        block = m[start:start + chunk] @ m.T  # (chunk, n)
        for a, b in np.argwhere(block >= threshold):
            i = start + int(a)
            j = int(b)
            if j > i:
                union(i, j)

    groups: dict[int, list[str]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(ids[i])
    return [g for g in groups.values() if len(g) > 1]


def _new_id(prefix: str, text: str, version: int) -> str:
    return prefix + hashlib.sha1(f"{_norm(text)}|v{version}".encode("utf-8")).hexdigest()[:16]


def dedupe_cards(
    *,
    title_same_seg: float = 0.90,
    title_cross_seg: float = 0.85,
    window_days: int = 7,
    apply: bool = False,
) -> dict:
    """卡片级近重复折叠。

    两轮，都很保守：
      ① 同一段原料内：标题相似 ≥0.90 就算同一件事（重建时一段常被切成 3-4 张近似卡）
      ② 跨段但在 7 天内：标题相似 ≥0.85 才算（同一天做的同一件事，措辞可能被改写）

    只用标题判、不用正文：正文是按段生成的，同段不同事件的正文几乎一样，
    拿正文比会把不相干的事并掉（作者本机实测过一次并掉几十件）。

    留存规则：正文最长的那张（信息最全）；相同长度取更早发生的。
    被折的写 `status='superseded'`、`valid_to=now`、`dup_of=留存卡`——重定向靠它。
    """
    con = db.connect(readonly=not apply)
    stats = {"cards": 0, "groups": 0, "folded": 0, "same_seg": 0, "cross_seg": 0}
    try:
        rows = [
            dict(r)
            for r in con.execute(
                "select id,title,body,happened_from,raw_ref from cards "
                "where kind='event' and status='current' order by happened_from"
            )
        ]
        stats["cards"] = len(rows)
        if len(rows) < 2:
            return stats

        def ref_key(raw):
            try:
                rs = json.loads(raw or "[]")
                if isinstance(rs, dict):  # 兼容写成单个对象的旧数据
                    rs = [rs]
                if rs and isinstance(rs[0], dict):
                    r = rs[0]
                    return f"{r.get('path')}#{r.get('start_turn')}-{r.get('end_turn')}"
            except (ValueError, TypeError):
                pass
            return None

        norm_title = {r["id"]: _norm(r["title"]) for r in rows}
        chars = {r["id"]: set(norm_title[r["id"]]) for r in rows}
        ref = {r["id"]: ref_key(r["raw_ref"]) for r in rows}

        parent: dict[str, str] = {}

        def find(x):
            parent.setdefault(x, x)
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        def sim(a, b):
            return difflib.SequenceMatcher(None, a, b).ratio()

        # ① 同段
        by_seg: dict[str, list[dict]] = {}
        for r in rows:
            if ref[r["id"]]:
                by_seg.setdefault(ref[r["id"]], []).append(r)
        for _seg, items in by_seg.items():
            for i in range(len(items)):
                for j in range(i + 1, len(items)):
                    a, b = items[i]["id"], items[j]["id"]
                    if find(a) != find(b) and sim(norm_title[a], norm_title[b]) >= title_same_seg:
                        union(a, b)
                        stats["same_seg"] += 1

        # ② 跨段，时间窗口内
        n = len(rows)
        for i in range(n):
            ti = rows[i]["happened_from"] or 0
            for j in range(i + 1, n):
                tj = rows[j]["happened_from"] or 0
                if tj - ti > window_days * 86400:
                    break
                A, B = rows[i]["id"], rows[j]["id"]
                if ref[A] is not None and ref[A] == ref[B]:
                    continue  # 同段已在 ① 处理
                if find(A) == find(B):
                    continue
                # 便宜预筛：标题字符集合重合太低就不值得跑 difflib
                if chars[A] and chars[B]:
                    inter = len(chars[A] & chars[B])
                    union_len = len(chars[A] | chars[B])
                    if union_len and inter / union_len < 0.45:
                        continue
                if sim(norm_title[A], norm_title[B]) >= title_cross_seg:
                    union(A, B)
                    stats["cross_seg"] += 1

        groups: dict[str, list[dict]] = {}
        for r in rows:
            if r["id"] in parent:
                groups.setdefault(find(r["id"]), []).append(r)

        plan = []
        for _root, members in groups.items():
            if len(members) < 2:
                continue
            members.sort(
                key=lambda r: (len(r["body"] or ""), r["happened_from"] or 0), reverse=True
            )
            stats["groups"] += 1
            for drop in members[1:]:
                plan.append((members[0], drop))
        stats["folded"] = len(plan)

        if not apply:
            stats["preview"] = [
                (k["title"][:40], d["title"][:40]) for k, d in plan[:10]
            ]
            return stats

        now = int(time.time())
        for keep, drop in plan:
            con.execute(
                "UPDATE cards SET status='superseded', valid_to=?, dup_of=?, updated_at=? "
                "WHERE id=? AND status='current'",
                (now, keep["id"], now, drop["id"]),
            )
        con.execute(
            "INSERT INTO audit_log(actor,action,target,result,at) VALUES (?,?,?,?,?)",
            ("dedupe", "dedupe_cards", "cards", f"folded={len(plan)} groups={stats['groups']}", now),
        )
        con.commit()
        return stats
    finally:
        con.close()


def dedupe_observations(threshold: float = 0.93, apply: bool = False) -> dict:
    ids, m, meta = _load("observation")
    groups = cluster(ids, m, threshold=threshold)

    merged = []
    for g in groups:
        # 安全阀：代表 = 置信最高；组内任意成员与代表不兼容就拆开（保守：跳过整组）
        rep_id = max(g, key=lambda i: (meta[i]["confidence"], len(meta[i]["statement"])))
        rep = meta[rep_id]
        if not all(_compatible(rep["statement"], meta[i]["statement"]) for i in g):
            continue
        episodes: set[str] = set()
        for i in g:
            try:
                episodes.update(json.loads(meta[i]["source_episodes"] or "[]"))
            except (json.JSONDecodeError, TypeError):
                continue
        new_version = max(int(meta[i]["version"] or 1) for i in g) + 1
        merged.append(
            {
                "ids": g,
                "statement": rep["statement"],
                "confidence": round(min(0.95, rep["confidence"] + 0.05), 2),
                "episodes": sorted(episodes),
                "version": new_version,
                "new_id": _new_id("ob_", rep["statement"], new_version),
            }
        )

    stats = {
        "kind": "observations",
        "current": len(ids),
        "clusters": len(merged),
        "members": sum(len(x["ids"]) for x in merged),
        "kept_distinct": len(ids) - sum(len(x["ids"]) for x in merged),
        "apply": apply,
    }
    if not apply:
        stats["samples"] = [
            {"statement": x["statement"][:60], "count": len(x["ids"]), "episodes": len(x["episodes"])}
            for x in merged[:5]
        ]
        return stats

    now = int(time.time())
    con = db.connect()
    try:
        for x in merged:
            con.execute(
                """INSERT INTO observations(id,statement,source_episodes,confidence,version,status,created_at)
                   VALUES (?,?,?,?,?,'current',?)
                   ON CONFLICT(id) DO UPDATE SET
                     status='current', valid_to=NULL, confidence=excluded.confidence,
                     source_episodes=excluded.source_episodes""",
                (
                    x["new_id"], x["statement"][:400],
                    json.dumps(x["episodes"], ensure_ascii=False),
                    x["confidence"], x["version"], now,
                ),
            )
            placeholders = ",".join("?" for _ in x["ids"])
            con.execute(
                f"UPDATE observations SET status='superseded', valid_to=? "
                f"WHERE id IN ({placeholders}) AND id != ? AND status='current'",
                (now, *x["ids"], x["new_id"]),
            )
        con.execute(
            "INSERT INTO audit_log(actor,action,target,result,at) VALUES (?,?,?,?,?)",
            ("dedupe", "dedupe_observations", "observations",
             f"clusters={len(merged)} members={stats['members']}", now),
        )
        con.commit()
    finally:
        con.close()
    return stats


def build_facts_clustered(threshold: float = 0.90, apply: bool = False) -> dict:
    """用向量聚类重建事实：比"完全相同"更宽容，能合并措辞相近的观察。"""
    ids, m, meta = _load("observation")
    groups = cluster(ids, m, threshold=threshold)

    facts = []
    for g in groups:
        rep_id = max(g, key=lambda i: (meta[i]["confidence"], len(meta[i]["statement"])))
        rep = meta[rep_id]
        if not all(_compatible(rep["statement"], meta[i]["statement"]) for i in g):
            continue
        episodes: set[str] = set()
        for i in g:
            try:
                episodes.update(json.loads(meta[i]["source_episodes"] or "[]"))
            except (json.JSONDecodeError, TypeError):
                continue
        if len(g) < 2 and len(episodes) < 2:
            continue
        conf = round(min(0.95, sum(meta[i]["confidence"] for i in g) / len(g) + 0.1), 2)
        facts.append(
            {
                "id": "fa_" + hashlib.sha1(_norm(rep["statement"]).encode("utf-8")).hexdigest()[:16],
                "statement": rep["statement"],
                "sources": g,
                "episodes": sorted(episodes),
                "confidence": conf,
            }
        )

    stats = {
        "kind": "facts",
        "observations": len(ids),
        "facts": len(facts),
        "apply": apply,
    }
    if not apply:
        stats["samples"] = [{"statement": f["statement"][:60], "sources": len(f["sources"])} for f in facts[:5]]
        return stats

    now = int(time.time())
    con = db.connect()
    try:
        new_ids = set()
        for f in facts:
            new_ids.add(f["id"])
            con.execute(
                """INSERT INTO facts(id,statement,source_observations,confidence,believed_at,
                                     version,status,created_at)
                   VALUES (?,?,?,?,?,1,'current',?)
                   ON CONFLICT(id) DO UPDATE SET
                     status='current', confidence=excluded.confidence,
                     source_observations=excluded.source_observations""",
                (
                    f["id"], f["statement"][:500],
                    json.dumps(f["sources"], ensure_ascii=False),
                    f["confidence"], now, now,
                ),
            )
        # 不在新集合里的旧事实 → superseded（不删）
        rows = con.execute("SELECT id FROM facts WHERE status='current'").fetchall()
        for r in rows:
            if r["id"] not in new_ids:
                con.execute(
                    "UPDATE facts SET status='superseded', believed_until=? WHERE id=?",
                    (now, r["id"]),
                )
        con.execute(
            "INSERT INTO audit_log(actor,action,target,result,at) VALUES (?,?,?,?,?)",
            ("dedupe", "rebuild_facts", "facts", f"facts={len(facts)}", now),
        )
        con.commit()
    finally:
        con.close()
    return stats
