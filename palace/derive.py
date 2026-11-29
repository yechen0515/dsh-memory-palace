"""从情节提炼观察（低置信，带出处）。

纪律：LLM 失败就抛错，不写库；解析失败也不写库。
"""

from __future__ import annotations

import hashlib
import json
import time

from . import config, db, llm, raw, slice as sl

PROMPT_VERSION = 2

SYSTEM = """你是记忆提炼器。从一段对话里提炼可以长期保存的"观察"。
规则：
1. 只输出 JSON 对象：{"observations":[{"statement":"...","confidence":0.6,"quote":"原话片段"}]}
2. statement 不超过 50 字，写"主人是什么样的人/发生过什么"
3. **人称**：user 一律称"主人"，assistant 一律称"我"；禁止用"她""他""用户""您"
4. confidence：主人明确说过 → 0.8~0.9；可以推断 → 0.4~0.6
5. 每条必须有 quote，且 quote 必须是对话原文里连续出现的一小段
6. 最多 8 条；没有值得记的就返回空数组
7. 不要写寒暄、不要复述整段对话、不要编造"""


def episode_transcript(ep: dict, max_chars: int = 6000) -> str:
    ranges = json.loads(ep.get("raw_ranges") or "[]")
    store = raw.RawStore()
    lines: list[str] = []
    for r in ranges:
        path = config.RAW / r.get("path", "")
        if not path.exists():
            continue
        for e in store.entries(path):
            if r["start_turn"] <= e.turn <= r["end_turn"]:
                lines.append(f"[{e.speaker}] {e.content}")
    text = "\n".join(lines)
    return text[:max_chars]


def build_prompt(ep: dict) -> str:
    text = episode_transcript(ep)
    return (
        f"情节主题：{ep['topic']}\n"
        f"经过摘要：{ep['summary']}\n"
        f"结果：{ep['outcome'] or '（无）'}\n\n"
        f"对话原文：\n{text}"
    )


def observe_episode(ep: dict, *, apply: bool = False) -> dict:
    prompt = build_prompt(ep)
    if not apply:
        return {"episode": ep["id"], "apply": False, "prompt": prompt, "chars": len(prompt)}

    data = llm.chat_json(SYSTEM, prompt)  # 失败会抛错，不写库
    items = data.get("observations") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise RuntimeError(f"LLM 返回格式不对：{type(data).__name__}")

    now = int(time.time())
    inserted = 0
    skipped = 0
    con = db.connect()
    try:
        for o in items:
            if not isinstance(o, dict):
                continue
            st = str(o.get("statement", "")).strip()
            if not st:
                continue
            try:
                conf = float(o.get("confidence", 0.5))
            except (TypeError, ValueError):
                conf = 0.5
            conf = max(0.0, min(1.0, conf))
            oid = "ob_" + hashlib.sha1(
                f"{ep['id']}|v{PROMPT_VERSION}|{st}".encode("utf-8")
            ).hexdigest()[:16]
            cur = con.execute(
                """INSERT OR IGNORE INTO observations(
                     id,statement,source_episodes,confidence,version,status,created_at)
                   VALUES (?,?,?,?,?,'current',?)""",
                (oid, st, json.dumps([ep["id"]], ensure_ascii=False), conf, PROMPT_VERSION, now),
            )
            inserted += cur.rowcount
            skipped += 1 - cur.rowcount
        # 只有真的写进新观察，才把旧版本标 superseded（否则宁可留着旧的）
        if inserted:
            con.execute(
                "UPDATE observations SET status='superseded', valid_to=? "
                "WHERE status='current' AND version<? AND source_episodes LIKE ?",
                (now, PROMPT_VERSION, f'%"{ep["id"]}"%'),
            )
        con.commit()
    finally:
        con.close()

    # 向量不在这里算：统一走 `palace embed`（批量、可重跑）
    return {
        "episode": ep["id"],
        "apply": True,
        "received": len(items),
        "inserted": inserted,
        "skipped": skipped,
        "observations": items,
    }


def covered_episode_ids() -> set[str]:
    """已经有观察的情节 id 集合（避免重复烧 token）。"""
    con = db.connect(readonly=True)
    try:
        out: set[str] = set()
        for r in con.execute(
            # 2026-11-24：原来只看 status='current'。dedupe 把被合并的观察标成 superseded 之后，
            # 那些情节就"看起来没提炼过"，下一次 derive 会重新烧一遍 token。改成不过滤状态。
            "SELECT source_episodes FROM observations"
        ):
            try:
                for eid in json.loads(r["source_episodes"] or "[]"):
                    out.add(eid)
            except (json.JSONDecodeError, TypeError):
                continue
        return out
    finally:
        con.close()


def derive_all(*, limit: int = 5, apply: bool = False) -> dict:
    eps = sl.list_episodes(limit=limit)
    # 跳过已有观察的情节
    covered = covered_episode_ids() if apply else set()
    todo = [e for e in eps if e["id"] not in covered]
    stats = {
        "episodes": len(todo),
        "skipped_covered": len(eps) - len(todo),
        "inserted": 0,
        "skipped": 0,
        "failed": 0,
        "results": [],
    }
    for i, ep in enumerate(todo, start=1):
        if apply and i % 10 == 1:
            print(f"  [{i}/{len(todo)}] 提炼中…", flush=True)
        try:
            r = observe_episode(ep, apply=apply)
            stats["inserted"] += r.get("inserted", 0)
            stats["skipped"] += r.get("skipped", 0)
            stats["results"].append(r)
        except Exception as e:  # 单条失败不写库，记下来继续
            stats["failed"] += 1
            stats["results"].append({"episode": ep["id"], "error": f"{type(e).__name__}: {e}"})
    return stats


def list_observations(limit: int = 50) -> list[dict]:
    if not config.DB.exists():
        return []
    con = db.connect(readonly=True)
    try:
        rows = con.execute(
            "SELECT id, statement, confidence, source_episodes, status, created_at "
            "FROM observations WHERE status='current' ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        con.close()
