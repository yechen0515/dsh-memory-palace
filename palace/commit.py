"""旧数据 commit：把 stage 产物写进主库。

幂等：原料靠 (session,date,turn) 分文件 + 已存在文件续写；情节/观察靠确定性 id + INSERT OR IGNORE。
默认只读（dry-run），加 --apply 才写库。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from . import config, db, raw
from .stage import STAGE_DIR


def _load(name: str) -> list[dict]:
    p = STAGE_DIR / name
    if not p.exists():
        return []
    out = []
    with p.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return out


def preview() -> dict:
    raws = _load("raw_entries.jsonl")
    eps = _load("episodes.jsonl")
    obs = _load("observations.jsonl")
    out = {
        "raw_entries": len(raws),
        "episodes": len(eps),
        "observations": len(obs),
        "raw_sessions": len({r["session_id"] for r in raws}),
        "raw_days": len({(r["session_id"], r["date"]) for r in raws}),
        "ep_origins": {},
        "ob_origins": {},
    }
    for e in eps:
        out["ep_origins"][e["origin"]] = out["ep_origins"].get(e["origin"], 0) + 1
    for o in obs:
        out["ob_origins"][o["origin"]] = out["ob_origins"].get(o["origin"], 0) + 1
    # 已有多少
    if config.DB.exists():
        con = db.connect(readonly=True)
        try:
            out["db_before"] = {
                "episodes": con.execute("SELECT COUNT(*) AS n FROM episodes").fetchone()["n"],
                "observations": con.execute("SELECT COUNT(*) AS n FROM observations").fetchone()["n"],
                "sessions": con.execute("SELECT COUNT(*) AS n FROM sessions").fetchone()["n"],
                "raw_files": con.execute("SELECT COUNT(*) AS n FROM raw_files").fetchone()["n"],
            }
        except Exception:
            out["db_before"] = {}
        finally:
            con.close()
    return out


def commit(apply: bool = False, limit: int = 0) -> dict:
    raws = _load("raw_entries.jsonl")
    eps = _load("episodes.jsonl")
    obs = _load("observations.jsonl")
    if limit:
        raws, eps, obs = raws[:limit], eps[:limit], obs[:limit]

    stats = {"raw": {}, "episodes": 0, "observations": 0, "skipped_raw": 0, "apply": apply}
    if not apply:
        stats["dry"] = preview()
        return stats

    # ── ① 原料：session_name 加后缀保证文件名唯一 ──
    # 用 id 的末尾 6 位（前缀常常相同，如 dsh-session-… / openclaw-…）
    for r in raws:
        r["session_name"] = f'{r["session_name"]}-{r["session_id"][-6:]}'
    store = raw.RawStore()
    stats["raw"] = store.append_many(raws)

    # ── ② 情节 ──
    con = db.connect()
    try:
        now = int(time.time())
        for e in eps:
            ep_id = "ep_" + e["key"]
            sess_id = e["session_id"]
            con.execute(
                """INSERT INTO sessions(id,name,summary,first_at,last_at,turn_count,created_at)
                   VALUES (?,?,NULL,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                     name=COALESCE(NULLIF(sessions.name,''), excluded.name),
                     first_at=MIN(COALESCE(sessions.first_at, excluded.first_at), excluded.first_at),
                     last_at=MAX(COALESCE(sessions.last_at, excluded.last_at), excluded.last_at)""",
                (sess_id, e["session_name"][:60], e["started_at"], e["ended_at"], e["end_turn"], now),
            )
            cur = con.execute(
                """INSERT OR IGNORE INTO episodes(
                     id,session_id,date,start_turn,end_turn,started_at,ended_at,
                     topic,summary,outcome,open_questions,weight,version,status,
                     raw_ranges,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1,'current',?,?)""",
                (
                    ep_id, sess_id, e["date"], e["start_turn"], e["end_turn"],
                    e["started_at"], e["ended_at"], e["topic"][:200], e["summary"],
                    e.get("outcome") or "", e.get("open_questions") or "",
                    float(e.get("weight") or 0.6),
                    json.dumps(e.get("raw_ranges") or [], ensure_ascii=False), now,
                ),
            )
            stats["episodes"] += cur.rowcount

        # ── ③ 观察 ──
        for o in obs:
            ep_id = "ep_" + o["episode_key"] if o.get("episode_key") else None
            cur = con.execute(
                """INSERT OR IGNORE INTO observations(
                     id,statement,source_episodes,confidence,version,status,created_at)
                   VALUES (?,?,?,?,1,'current',?)""",
                (
                    "ob_" + o["key"], o["statement"][:400],
                    json.dumps([ep_id] if ep_id else [], ensure_ascii=False),
                    float(o.get("confidence") or 0.7), now,
                ),
            )
            stats["observations"] += cur.rowcount

        con.execute(
            "INSERT INTO audit_log(actor,action,target,result,at) VALUES (?,?,?,?,?)",
            (
                "import",
                "import_commit",
                "stage",
                f"raw={stats['raw'].get('entries', 0)} ep={stats['episodes']} ob={stats['observations']}",
                now,
            ),
        )
        con.commit()
    finally:
        con.close()
    return stats


def render(stats: dict) -> str:
    if not stats["apply"]:
        d = stats["dry"]
        return "\n".join(
            [
                "# commit 预览（未写库）",
                "",
                f"- 原料条目：{d['raw_entries']}（{d['raw_sessions']} 个会话 / {d['raw_days']} 个会话日）",
                f"- 情节：{d['episodes']}  {d['ep_origins']}",
                f"- 观察：{d['observations']}  {d['ob_origins']}",
                f"- 库中现有：{d.get('db_before', {})}",
                "",
                "加 --apply 才会真正写入。",
            ]
        )
    r = stats["raw"]
    return "\n".join(
        [
            "# commit 完成",
            "",
            f"- 原料：写 {r.get('files', 0)} 个文件 / {r.get('entries', 0)} 条（跳过 {r.get('skipped', 0)}）",
            f"- 情节：新增 {stats['episodes']} 条",
            f"- 观察：新增 {stats['observations']} 条",
            "",
            "下一步：palace embed 补向量，然后 palace recall 验证。",
        ]
    )
