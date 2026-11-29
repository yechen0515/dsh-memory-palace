"""机器身份：每台机器一个 ID 和名字，原料上带 origin。"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import socket
import time
import uuid
from pathlib import Path

from . import config, db

MACHINE_FILE = "machine.json"
TOKEN_FILE = "relay_token.txt"


def _machine_path() -> Path:
    return config.DATA / MACHINE_FILE


def local_machine() -> dict:
    """读本机身份，没有就创建。"""
    p = _machine_path()
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    m = {
        "id": uuid.uuid4().hex[:12],
        "name": os.environ.get("PALACE_MACHINE_NAME") or socket.gethostname(),
        "role": "collector",
        "created_at": __import__("time").time().__int__(),
    }
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
    return m


def register(m: dict | None = None) -> dict:
    """写进 machines 表（幂等）。"""
    m = m or local_machine()
    con = db.connect()
    try:
        con.execute(
            """INSERT INTO machines(id,name,role,last_seen_at,created_at)
               VALUES (?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET name=excluded.name, last_seen_at=excluded.last_seen_at""",
            (m["id"], m["name"], m.get("role", "collector"), int(__import__("time").time()), m["created_at"]),
        )
        con.commit()
    finally:
        con.close()
    return m


def list_machines() -> list[dict]:
    if not config.DB.exists():
        return []
    con = db.connect(readonly=True)
    try:
        return [dict(r) for r in con.execute("SELECT id,name,role,last_seen_at FROM machines ORDER BY created_at")]
    finally:
        con.close()


def token(create: bool = True) -> str:
    """中转站令牌：本机首次使用时生成。多机部署时手动拷给对方。"""
    p = config.DATA / TOKEN_FILE
    if p.exists():
        return p.read_text(encoding="utf-8").strip()
    if not create:
        return ""
    t = uuid.uuid4().hex + uuid.uuid4().hex[:16]
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(t, encoding="utf-8")
    return t


# ── 设备令牌（v2 3.4/六：每台一个、库中存哈希、可单独撤销）──
def hash_token(t: str) -> str:
    return hashlib.sha256(t.encode("utf-8")).hexdigest()


def issue_device_token(name: str, machine_id: str | None = None, role: str = "collector") -> dict:
    """发一个新设备令牌。明文只返回这一次，库里只存哈希。"""
    mid = machine_id or uuid.uuid4().hex[:12]
    plain = secrets.token_urlsafe(24)
    now = int(time.time())
    con = db.connect()
    try:
        con.execute(
            """INSERT INTO machines(id,name,role,token_hash,last_seen_at,created_at)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 name=excluded.name, role=excluded.role, token_hash=excluded.token_hash""",
            (mid, name, role, hash_token(plain), now, now),
        )
        con.commit()
    finally:
        con.close()
    return {"id": mid, "name": name, "role": role, "token": plain}


def verify_device_token(machine_id: str, plain: str) -> dict | None:
    """校验设备令牌；通过则刷新 last_seen_at，返回设备信息。"""
    if not machine_id or not plain:
        return None
    con = db.connect()
    try:
        row = con.execute(
            "SELECT id,name,role FROM machines WHERE id=? AND token_hash=?",
            (machine_id, hash_token(plain)),
        ).fetchone()
        if not row:
            return None
        con.execute("UPDATE machines SET last_seen_at=? WHERE id=?", (int(time.time()), machine_id))
        con.commit()
        return dict(row)
    finally:
        con.close()


def revoke_device_token(machine_id: str) -> bool:
    con = db.connect()
    try:
        cur = con.execute("UPDATE machines SET token_hash=NULL WHERE id=?", (machine_id,))
        con.commit()
        return cur.rowcount > 0
    finally:
        con.close()


def list_devices() -> list[dict]:
    if not config.DB.exists():
        return []
    con = db.connect(readonly=True)
    try:
        out = []
        for r in con.execute(
            "SELECT id,name,role,token_hash,last_seen_at,created_at FROM machines ORDER BY created_at"
        ):
            d = dict(r)
            d["token_set"] = bool(d.pop("token_hash", None))
            out.append(d)
        return out
    finally:
        con.close()
