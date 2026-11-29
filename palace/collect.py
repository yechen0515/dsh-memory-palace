"""采集与中转：collect → outbox → relay → drain → 原料文件。

单机时也可以只用 collect（直接进 relay），多机时每台机器各跑 collect。
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
import uuid

from . import config, db, machines, raw
from .outbox import Outbox

DEFAULT_RELAY = os.environ.get("PALACE_RELAY_URL", "http://127.0.0.1:8765")
REQUIRED = ("id", "machine_id", "session_id", "turn", "speaker", "content", "produced_at", "content_hash")


def make_envelope(
    *,
    session_id: str,
    session_name: str,
    turn: int,
    speaker: str,
    content: str,
    model: str | None = None,
    produced_at: int | None = None,
    machine: dict | None = None,
    mode: str = "normal",
    owner: str | None = None,
) -> dict:
    m = machine or machines.local_machine()
    produced_at = int(produced_at or time.time())
    return {
        "id": uuid.uuid4().hex,
        "machine_id": m["id"],
        "machine_name": m["name"],
        "owner": (owner or config.OWNER),
        "session_id": session_id,
        "session_name": session_name,
        "turn": int(turn),
        "speaker": speaker,
        "model": model,
        "content": content,
        "produced_at": produced_at,
        "content_hash": raw.entry_hash(session_id, int(turn), speaker, produced_at, content),
        "mode": mode,
    }


# ── 采集端 ──────────────────────────────────────────────
def collect(**kwargs) -> dict:
    """写入本地出箱，并尝试立刻推给中转站。"""
    box = Outbox()
    env = make_envelope(**kwargs)
    box.enqueue(env)
    pushed = push_pending(box)
    return {"envelope": env, "pushed": pushed}


def push_pending(box: Outbox | None = None, url: str | None = None, limit: int = 200) -> dict:
    box = box or Outbox()
    pend = box.pending(limit=limit)
    if not pend:
        return {"ok": True, "sent": 0, "accepted": 0, "duplicate": 0, "pending": 0}
    m = machines.local_machine()
    payload = json.dumps(
        {"machine_id": m["id"], "token": machines.token(), "envelopes": pend}, ensure_ascii=False
    ).encode("utf-8")
    req = urllib.request.Request(
        (url or DEFAULT_RELAY).rstrip("/") + "/api/relay/push",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return {"ok": False, "error": str(e), "sent": len(pend), "pending": len(pend), "accepted": 0, "duplicate": 0}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}", "sent": len(pend), "pending": len(pend), "accepted": 0, "duplicate": 0}

    if not data.get("ok"):
        return {"ok": False, "error": data.get("error", "relay 拒绝"), "sent": len(pend), "pending": len(pend), "accepted": 0, "duplicate": 0}

    accepted = data.get("accepted_ids", [])
    duplicates = data.get("duplicate_ids", [])
    box.ack(accepted + duplicates)
    return {
        "ok": True,
        "sent": len(pend),
        "accepted": len(accepted),
        "duplicate": len(duplicates),
        "pending": len(box.pending(limit=100000)),
    }


# ── 中转站（服务端）────────────────────────────────────
def _owner_of(env: dict) -> str:
    owner = str(env.get("owner") or config.OWNER).strip().lower()
    return owner if owner in config.OWNERS else config.OWNER


def _check_clock_drift(envelopes: list[dict]) -> None:
    """envelope 里的 produced_at 与本机时间差超过 60 秒就记一条告警。"""
    import json as _json
    import time as _time

    now = int(_time.time())
    worst = 0
    worst_env = None
    for env in envelopes:
        ts = int(env.get("produced_at") or 0)
        if not ts:
            continue
        drift = abs(now - ts)
        if drift > worst:
            worst, worst_env = drift, env
    if worst <= 60 or not worst_env:
        return
    alert_dir = config.DATA / "alerts"
    alert_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "at": now,
        "drift_seconds": worst,
        "machine_id": worst_env.get("machine_id"),
        "produced_at": worst_env.get("produced_at"),
        "session_id": worst_env.get("session_id"),
    }
    try:
        (alert_dir / f"clock-drift-{_time.strftime('%Y%m%d-%H%M%S')}.json").write_text(
            _json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:
        pass
    try:
        con = db.connect()
        con.execute(
            "INSERT INTO audit_log(actor,action,target,result,at) VALUES (?,?,?,?,?)",
            ("collect", "clock_drift", str(worst_env.get("machine_id") or ""), f"偏差 {worst}s", now),
        )
        con.commit()
        con.close()
    except Exception:
        pass


def accept(envelopes: list[dict], token: str) -> dict:
    if not envelopes:
        return {"ok": True, "accepted_ids": [], "duplicate_ids": [], "rejected": []}
    # 回灌期间禁止写入（v2 5.2 第 3 条：两边都停写）
    if (config.DATA / "backfill.lock").exists():
        return {"ok": False, "error": "回灌进行中，暂不接收原料"}
    # 时钟漂移检查（v2 八·⑤：偏差 > 60 秒告警）
    _check_clock_drift(envelopes)
    global_ok = bool(token) and token == machines.token(create=False)
    if not global_ok:
        # 再试设备令牌：按 envelope 里的 machine_id 校验（v2 3.4）
        device_ok = False
        for env in envelopes:
            mid = str(env.get("machine_id") or "")
            if mid and machines.verify_device_token(mid, token):
                device_ok = True
                break
        if not device_ok:
            return {"ok": False, "error": "令牌无效"}

    accepted_ids: list[str] = []
    duplicate_ids: list[str] = []
    rejected: list[dict] = []
    conns: dict[str, object] = {}
    try:
        for env in envelopes:
            missing = [k for k in REQUIRED if not env.get(k)]
            if missing:
                rejected.append({"id": env.get("id"), "reason": f"缺字段 {missing}"})
                continue
            owner = _owner_of(env)
            db_path = config.db_for(owner)
            if not db_path.exists():
                rejected.append({"id": env.get("id"), "reason": f"{owner} 的库不存在，先建库"})
                continue
            con = conns.get(owner)
            if con is None:
                con = db.connect(db_path)
                conns[owner] = con
            cur = con.execute(
                """INSERT INTO relay_inbox(machine_id, envelope, content_hash, received_at)
                   VALUES (?,?,?,?)
                   ON CONFLICT(content_hash) DO NOTHING""",
                (env["machine_id"], json.dumps(env, ensure_ascii=False), env["content_hash"], int(time.time())),
            )
            if cur.rowcount == 1:
                accepted_ids.append(env["id"])
            else:
                duplicate_ids.append(env["id"])
        for con in conns.values():
            con.commit()
    finally:
        for con in conns.values():
            con.close()
    return {"ok": True, "accepted_ids": accepted_ids, "duplicate_ids": duplicate_ids, "rejected": rejected}


def relay_status(owner: str | None = None) -> dict:
    db_path = config.db_for(owner or config.OWNER)
    if not db_path.exists():
        return {"owner": owner or config.OWNER, "received": 0, "consumed": 0, "waiting": 0, "machines": []}
    con = db.connect(db_path, readonly=True)
    try:
        total = con.execute("SELECT COUNT(*) AS n FROM relay_inbox").fetchone()["n"]
        waiting = con.execute("SELECT COUNT(*) AS n FROM relay_inbox WHERE consumed_at IS NULL").fetchone()["n"]
        rows = con.execute(
            "SELECT machine_id, COUNT(*) AS n, MAX(received_at) AS last FROM relay_inbox GROUP BY machine_id"
        ).fetchall()
        return {
            "owner": owner or config.OWNER,
            "received": total,
            "consumed": total - waiting,
            "waiting": waiting,
            "machines": [dict(r) for r in rows],
        }
    finally:
        con.close()


# ── 主机 worker：中转站 → 原料文件 ─────────────────────
def _drain_owner(owner: str, limit: int = 200) -> dict:
    """（内部）单个库的 drain：中转站 → 原料文件。

    纪律：
    - 先只读把待办取出来，关掉连接，再逐条写（避免自己锁自己）
    - 每条一个短事务
    - 失败的**不标记已消费**，留给下次重试；连续失败 3 次就停
    """
    db_path = config.db_for(owner)
    if not db_path.exists():
        raise FileNotFoundError("数据库不存在")

    ro = db.connect(db_path, readonly=True)
    try:
        # 库存在但没建表（旧版本可能在被指错的目录里建出空文件）：
        # 直接跳过并说明，不要让调用方每 30 秒崩一次。
        has_table = ro.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='relay_inbox'"
        ).fetchone()
        if not has_table:
            ro.close()
            print(f"  [跳过] {owner} 的库没有 relay_inbox 表：{db_path}（可能是连错了库）")
            return {"drained": 0, "skipped": 0, "failed": 0, "pending_after": 0, "no_table": True}
        rows = ro.execute(
            "SELECT seq, envelope FROM relay_inbox WHERE consumed_at IS NULL ORDER BY seq LIMIT ?",
            (limit,),
        ).fetchall()
    finally:
        ro.close()

    stats = {"drained": 0, "skipped": 0, "failed": 0, "pending_after": 0}
    store = raw.RawStore(root=config.raw_for(owner) / getattr(config, "RAW_PENDING_NAME", "pending"), db_path=db_path)
    consecutive_fail = 0

    for row in rows:
        env = json.loads(row["envelope"])
        try:
            date_str = time.strftime("%Y-%m-%d", time.localtime(env["produced_at"]))
            r = store.append(
                session_id=env["session_id"],
                session_name=env["session_name"],
                turn=env["turn"],
                speaker=env["speaker"],
                content=env["content"],
                produced_at=env["produced_at"],
                model=env.get("model"),
                date_str=date_str,
            )
        except Exception as e:  # 单条失败不影响其它
            consecutive_fail += 1
            stats["failed"] += 1
            w = db.connect(db_path)
            try:
                w.execute(
                    "INSERT INTO audit_log(actor,action,target,result,at) VALUES (?,?,?,?,?)",
                    ("worker", "drain_failed", str(env.get("id")), f"{type(e).__name__}: {e}", int(time.time())),
                )
                w.commit()
            finally:
                w.close()
            if consecutive_fail >= 3:
                break
            continue

        consecutive_fail = 0
        if r.get("skipped"):
            stats["skipped"] += 1
        else:
            stats["drained"] += 1
        w = db.connect(db_path)
        try:
            w.execute("UPDATE relay_inbox SET consumed_at=? WHERE seq=?", (int(time.time()), row["seq"]))
            w.commit()
        finally:
            w.close()

    ro = db.connect(db_path, readonly=True)
    try:
        stats["pending_after"] = ro.execute(
            "SELECT COUNT(*) AS n FROM relay_inbox WHERE consumed_at IS NULL"
        ).fetchone()["n"]
    finally:
        ro.close()
    return stats


def drain(limit: int = 200) -> dict:
    """把每个库里待入库的原料写进各自的原料文件。

    分库后按 owner 各走各的：<owner> → <owner>.db + raw/<owner>。
    不存在的库直接跳过。
    """
    total = {"drained": 0, "skipped": 0, "failed": 0, "pending_after": 0, "by_owner": {}}
    for owner in config.OWNERS:
        if not config.db_for(owner).exists():
            continue
        st = _drain_owner(owner, limit=limit)
        for k in ("drained", "skipped", "failed", "pending_after"):
            total[k] += st[k]
        total["by_owner"][owner] = st
    return total
