"""WebUI：本地只读界面 + 管理占位。

    python -m palace.web --port 8765

默认只监听 127.0.0.1。管理接口一期只做占位，全部需要口令（还没接入）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import collect, config, db, machines, raw, security
from .backup import list_snapshots
from .derive import list_observations
from .facts import list_facts
from .health import run_health
from .outbox import Outbox
from .recall import search as recall_search
from .relations import list_relations
from .slice import list_episodes

STATIC = Path(__file__).resolve().parent / "static"


def _overview() -> dict:
    out: dict = {
        "name": config.NAME,
        "now": int(time.time()),
        "identity": {"role": None, "machine": None},
        "db": {"exists": config.DB.exists(), "size": 0, "wal": 0, "schema": 0, "tables": {}},
        "raw": {"files": 0, "entries": 0, "chain_ok": None, "last_seal": None},
        "system": {"home": str(config.HOME), "version": config.SCHEMA_VERSION},
    }
    if config.DB.exists():
        con = db.connect(readonly=True)
        try:
            counts = db.table_counts(con)
            out["db"].update(
                size=config.DB.stat().st_size,
                wal=db.wal_size(),
                schema=db.current_version(con),
                tables=counts,
            )
            row = con.execute(
                "SELECT name, role FROM machines WHERE role IN ('master','backup') "
                "ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
            if row:
                out["identity"] = {"role": row["role"], "machine": row["name"]}
            seal = con.execute("SELECT MAX(sealed_at) AS t FROM raw_files").fetchone()["t"]
            out["raw"]["last_seal"] = seal
        finally:
            con.close()
    out["alerts"] = _recent_alerts()
    out["db_mode"] = config.db_mode()

    store = raw.RawStore()
    files = store.list_files()
    total = 0
    all_ok = True
    for f in files:
        entries = store.entries(f)
        total += len(entries)
        ok, _ = store.verify(f)
        all_ok = all_ok and ok
    out["raw"].update(files=len(files), entries=total, chain_ok=all_ok if files else None)
    out["relay"] = collect.relay_status()
    out["machines"] = machines.list_machines()
    out["outbox"] = Outbox().stats()
    return out


def _sessions() -> list[dict]:
    if not config.DB.exists():
        return []
    con = db.connect(readonly=True)
    try:
        rows = con.execute(
            "SELECT id, name, summary, first_at, last_at, turn_count FROM sessions ORDER BY last_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        con.close()


def _raw_db() -> list[dict]:
    if not config.DB.exists():
        return []
    con = db.connect(readonly=True)
    try:
        rows = con.execute(
            "SELECT path, session_id, date, sealed_at, entry_count, hash_tail FROM raw_files "
            "ORDER BY date DESC, path"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        con.close()


def _raw_list() -> list[dict]:
    store = raw.RawStore()
    out = []
    for f in store.list_files():
        ok, errors = store.verify(f)
        out.append(
            {
                "name": f.name,
                "path": str(f),
                "entries": len(store.entries(f)),
                "chain_ok": ok,
                "errors": errors[:3],
                "size": f.stat().st_size,
                "mtime": int(f.stat().st_mtime),
            }
        )
    return out


def _raw_content(name: str) -> dict:
    root = config.RAW.resolve()
    p = (root / name).resolve()
    if root not in p.parents:
        raise PermissionError("越界路径")
    if not p.exists() or p.suffix != ".md":
        raise FileNotFoundError(name)
    return {"name": p.name, "text": p.read_text(encoding="utf-8")}


def _cards(kind: str | None = None, limit: int = 80) -> list[dict]:
    if not config.DB.exists():
        return []
    con = db.connect(readonly=True)
    try:
        sql = (
            "SELECT id, kind, title, body, happened_from, interpretation, confidence, "
            "context_tag, source_type, raw_ref FROM cards WHERE status='current'"
        )
        args: list = []
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        sql += " ORDER BY CASE kind WHEN 'relation' THEN 0 WHEN 'topic' THEN 1 ELSE 2 END, happened_from DESC LIMIT ?"
        args.append(limit)
        return [dict(r) for r in con.execute(sql, args)]
    finally:
        con.close()


def _card_stats() -> dict:
    out = {"event": 0, "topic": 0, "relation": 0, "links": 0, "day_notes": 0}
    if not config.DB.exists():
        return out
    con = db.connect(readonly=True)
    try:
        for r in con.execute("SELECT kind, COUNT(*) AS n FROM cards WHERE status='current' GROUP BY kind"):
            out[r["kind"]] = r["n"]
        out["links"] = con.execute("SELECT COUNT(*) AS n FROM card_links").fetchone()["n"]
        out["day_notes"] = con.execute("SELECT COUNT(*) AS n FROM day_notes").fetchone()["n"]
    except Exception:
        pass
    finally:
        con.close()
    return out


def _card_content(card_id: str) -> dict:
    con = db.connect(readonly=True)
    try:
        r = con.execute(
            "SELECT c.*, (SELECT group_concat(to_id) FROM card_links WHERE from_id=c.id AND kind='evidences') AS evidence_ids "
            "FROM cards c WHERE c.id=?",
            (card_id,),
        ).fetchone()
        if not r:
            raise FileNotFoundError(card_id)
        d = dict(r)
        ids = [x for x in (d.get("evidence_ids") or "").split(",") if x]
        d["evidences"] = []
        if ids:
            marks = ",".join("?" * len(ids))
            for e in con.execute(
                f"SELECT id, title, interpretation FROM cards WHERE id IN ({marks})", tuple(ids)
            ):
                d["evidences"].append(dict(e))
        return d
    finally:
        con.close()


_ADMIN_FAILS = {"count": 0, "until": 0.0}


_RATE_LOCK = {}
RATE_LIMIT = 120          # 每 IP 每分钟最多 120 次 API 请求
RATE_WINDOW = 60.0


def _rate_ok(ip: str) -> bool:
    now = time.time()
    arr = [t for t in _RATE_LOCK.get(ip, []) if now - t < RATE_WINDOW]
    arr.append(now)
    _RATE_LOCK[ip] = arr
    return len(arr) <= RATE_LIMIT


def _recent_alerts(limit: int = 5) -> list[dict]:
    d = config.DATA / "alerts"
    if not d.exists():
        return []
    out = []
    for f in sorted(d.glob("*.json"))[-limit:]:
        try:
            out.append(json.loads(f.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            pass
    return out


def _local_ips() -> set[str]:
    """本机地址白名单：data/local_ips.txt（一行一个），再加回环。

    这样「主机自己用局域网 IP / Tailscale IP 访问」也不用输令牌——
    只有别的机器才需要。
    """
    ips = {"127.0.0.1", "::1", "localhost"}
    try:
        for line in (config.DATA / "local_ips.txt").read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                ips.add(line)
    except OSError:
        pass
    return ips


# ── 登录会话（首次访问要登录，登录后受信任，直到管理后台踢掉）──
_SESSION_FILE = config.DATA / "web_sessions.json"
_SESSION_TTL = 7 * 86400
_WEB_SESSIONS: dict | None = None


def _web_sessions() -> dict:
    global _WEB_SESSIONS
    if _WEB_SESSIONS is None:
        try:
            _WEB_SESSIONS = json.loads(_SESSION_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            _WEB_SESSIONS = {}
    return _WEB_SESSIONS


def _save_web_sessions() -> None:
    try:
        _SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
        _SESSION_FILE.write_text(json.dumps(_web_sessions(), ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def new_session(ip: str, ua: str) -> str:
    tok = secrets.token_urlsafe(24)
    now = int(time.time())
    _web_sessions()[tok] = {"created_at": now, "last_seen": now, "ip": ip, "ua": (ua or "")[:140]}
    _save_web_sessions()
    return tok


def session_valid(tok: str) -> bool:
    s = _web_sessions().get(tok)
    if not s:
        return False
    if time.time() - int(s.get("created_at", 0)) > _SESSION_TTL:
        _web_sessions().pop(tok, None)
        _save_web_sessions()
        return False
    s["last_seen"] = int(time.time())
    return True


def kick_session(tok: str) -> bool:
    if tok in _web_sessions():
        _web_sessions().pop(tok, None)
        _save_web_sessions()
        return True
    return False


def list_web_sessions() -> list[dict]:
    out = []
    for tok, s in _web_sessions().items():
        out.append(
            {
                "token": tok,
                "short": tok[:8] + "…",
                "created_at": s.get("created_at"),
                "last_seen": s.get("last_seen"),
                "ip": s.get("ip"),
                "ua": s.get("ua"),
            }
        )
    return sorted(out, key=lambda x: x.get("last_seen") or 0, reverse=True)


# ── agent-only 开关 ────────────────────────────────────────────
# 本版不做浏览器界面：只保留采集中转（数据入口）与健康检查。
# 想恢复完整 UI：设 PALACE_WEB_UI=1，并把 sealed/palace/static 移回来。
import os as _os

RELAY_ONLY = _os.environ.get("PALACE_WEB_UI", "0") != "1"
RELAY_PATHS = {"/api/relay/push", "/api/relay/status", "/api/health"}


def _blocked(path: str) -> bool:
    return RELAY_ONLY and path not in RELAY_PATHS


LOGIN_HTML = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>记忆宫殿 · 登录</title>
<style>
  body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
       background:#0d1117;color:#e6edf3;font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
  .box{width:320px;background:#161b22;border:1px solid #30363d;border-radius:12px;padding:28px}
  h1{font-size:18px;margin:0 0 4px;font-weight:600}
  p{color:#8b949e;font-size:12px;margin:0 0 18px}
  input{width:100%;box-sizing:border-box;padding:10px 12px;border:1px solid #30363d;border-radius:8px;
        background:#0d1117;color:#e6edf3;font-size:14px;outline:none}
  input:focus{border-color:#58a6ff}
  button{margin-top:14px;width:100%;padding:10px;border:0;border-radius:8px;background:#238636;color:#fff;
         font-size:14px;cursor:pointer}
  button:hover{background:#2ea043}
  .err{color:#f85149;font-size:12px;margin-top:10px;min-height:16px}
</style></head><body>
<div class="box">
  <h1>🖤 记忆宫殿</h1>
  <p>首次访问需要登录，登录后保持信任</p>
  <input id="pw" type="password" placeholder="密码" autofocus onkeydown="if(event.key==='Enter')go()">
  <button onclick="go()">登录</button>
  <div class="err" id="err"></div>
</div>
<script>
async function go(){
  const el = document.getElementById("err");
  el.textContent = "";
  try {
    const r = await fetch("/api/login", {method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({password: document.getElementById("pw").value})});
    const j = await r.json();
    if (!r.ok) { el.textContent = j.error || "登录失败"; return; }
    location.href = "/";
  } catch (e) { el.textContent = "连接失败：" + e.message; }
}
</script>
</body></html>
"""


def _check_admin(handler) -> tuple[bool, str]:
    """管理口令：连错 3 次锁 5 分钟。"""
    now = time.time()
    if now < _ADMIN_FAILS["until"]:
        return False, f"锁定中，{int(_ADMIN_FAILS['until'] - now)} 秒后再试"
    pw = handler.headers.get("X-Admin-Pass") or ""
    if security.check_admin(pw):
        _ADMIN_FAILS["count"] = 0
        _ADMIN_FAILS["until"] = 0.0
        return True, ""
    _ADMIN_FAILS["count"] += 1
    if _ADMIN_FAILS["count"] >= 3:
        _ADMIN_FAILS["count"] = 0
        _ADMIN_FAILS["until"] = now + 300
        return False, "连错 3 次，锁定 5 分钟"
    return False, f"管理口令不正确（还可试 {3 - _ADMIN_FAILS['count']} 次）"


def _audit(action: str, target: str, result: str) -> None:
    try:
        con = db.connect()
        con.execute(
            "INSERT INTO audit_log(actor,action,target,result,at) VALUES (?,?,?,?,?)",
            ("webui", action, target, (result or "")[:300], int(time.time())),
        )
        con.commit()
        con.close()
    except Exception:
        pass


def _run_cli(args: list[str], timeout: int = 900) -> dict:
    """在子进程里跑 palace.cli（备份/巩固这类会写库的活）。"""
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PALACE_OWNER"] = config.OWNER
    try:
        r = subprocess.run(
            [sys.executable, "-m", "palace.cli"] + args,
            cwd=str(config.HOME),
            capture_output=True,
            timeout=timeout,
            env=env,
        )
        return {
            "code": r.returncode,
            "out": (r.stdout or b"").decode("utf-8", "replace")[-3000:],
            "err": (r.stderr or b"").decode("utf-8", "replace")[-1500:],
        }
    except subprocess.TimeoutExpired:
        return {"code": -1, "out": "", "err": f"超时（{timeout}s）"}


def _default_host() -> str:
    """监听地址：data/web_host.txt 可改（写局域网/Tailscale IP 就只开那一张网卡），默认只监听本机。"""
    try:
        h = (config.DATA / "web_host.txt").read_text(encoding="utf-8").strip()
        if h and not h.startswith("#"):
            return h
    except OSError:
        pass
    return "127.0.0.1"


class Handler(BaseHTTPRequestHandler):
    server_version = "PalaceUI/0.1"

    def log_message(self, fmt, *args):  # 安静
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _file(self, path: Path, ctype: str) -> None:
        if not path.exists():
            self._json({"error": "not found"}, 404)
            return
        self._send(200, path.read_bytes(), ctype)

    def _authed(self) -> bool:
        """本机免登录；其他机器要有效登录会话（Cookie）。"""
        ip = self.client_address[0]
        if ip in _local_ips():
            return True
        cookie = self.headers.get("Cookie") or ""
        m = re.search(r"palace_session=([A-Za-z0-9_\-]+)", cookie)
        return bool(m and session_valid(m.group(1)))

    def do_GET(self) -> None:  # noqa: N802
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if _blocked(u.path):
            self._send(404, b'{"ok": false, "error": "agent-only build: UI disabled"}', "application/json")
            return
        if u.path == "/login":
            self._send(200, LOGIN_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return
        authed = self._authed()
        if u.path in ("/", "/index.html") and not authed:
            self._send(200, LOGIN_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return
        if u.path.startswith("/api/"):
            if not authed:
                self._json({"error": "未登录", "hint": "先访问 /login 登录"}, 401)
                return
            if self.client_address[0] not in _local_ips() and not _rate_ok(self.client_address[0]):
                self._json({"error": "请求太频繁，稍后再试"}, 429)
                return
        try:
            if u.path in ("/", "/index.html"):
                self._file(STATIC / "index.html", "text/html; charset=utf-8")
            elif u.path == "/app.js":
                self._file(STATIC / "app.js", "application/javascript; charset=utf-8")
            elif u.path == "/style.css":
                self._file(STATIC / "style.css", "text/css; charset=utf-8")
            elif u.path == "/api/overview":
                self._json(_overview())
            elif u.path == "/api/sessions":
                self._json({"sessions": _sessions()})
            elif u.path == "/api/raw":
                self._json({"files": _raw_list(), "registered": _raw_db()})
            elif u.path == "/api/raw/content":
                name = (q.get("name") or [""])[0]
                self._json(_raw_content(unquote(name)))
            elif u.path == "/api/relay/status":
                self._json({"relay": collect.relay_status(), "machines": machines.list_machines()})
            elif u.path == "/api/machines":
                self._json({"machines": machines.list_machines()})
            elif u.path == "/api/episodes":
                self._json({"episodes": list_episodes(limit=100)})
            elif u.path == "/api/cards":
                kind = (q.get("kind") or [None])[0]
                try:
                    limit = int((q.get("limit") or ["80"])[0] or 80)
                except (TypeError, ValueError):
                    limit = 80
                self._json({"cards": _cards(kind, min(limit, 300)), "stats": _card_stats()})
            elif u.path == "/api/logins":
                self._json({"sessions": list_web_sessions()})
            elif u.path == "/api/cards/content":
                cid = (q.get("id") or [""])[0]
                self._json(_card_content(cid))
            elif u.path == "/api/observations":
                self._json({"observations": list_observations(limit=100)})
            elif u.path == "/api/facts":
                self._json({"facts": list_facts(limit=100)})
            elif u.path == "/api/relations":
                self._json({"relations": list_relations(limit=100)})
            elif u.path == "/api/health":
                self._json(run_health(write=False))
            elif u.path == "/api/backups":
                snaps = list_snapshots()[:20]
                self._json(
                    {
                        "backups": [
                            {
                                "name": s["name"],
                                "kind": s.get("kind"),
                                "created_at": s.get("created_at"),
                                "compressed_mb": round(
                                    s.get("db", {}).get("compressed_size", 0) / 1024 / 1024, 1
                                ),
                                "counts": s.get("counts", {}),
                            }
                            for s in snaps
                        ]
                    }
                )
            elif u.path == "/api/recall":
                query = (q.get("q") or [""])[0]
                try:
                    limit = int((q.get("limit") or ["10"])[0] or 10)
                except (TypeError, ValueError):
                    limit = 10
                self._json(recall_search(query, limit=max(1, min(limit, 50))))
            elif u.path == "/api/admin/status":
                self._json(
                    {
                        "locked": True,
                        "reason": "管理口令尚未配置（阶段 7 接入）",
                        "devices": [],
                        "backup": {"enabled": False, "last": None},
                    }
                )
            else:
                self._json({"error": "not found", "path": u.path}, 404)
        except PermissionError as e:
            self._json({"error": str(e)}, 403)
        except FileNotFoundError as e:
            self._json({"error": f"文件不存在: {e}"}, 404)
        except Exception as e:  # 兜底：返回错误而不是断连
            self._json({"error": f"{type(e).__name__}: {e}"}, 500)

    def do_POST(self) -> None:  # noqa: N802
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if _blocked(u.path):
            self._send(404, b'{"ok": false, "error": "agent-only build: UI disabled"}', "application/json")
            return
        try:
            if u.path == "/api/login":
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                except json.JSONDecodeError:
                    body = {}
                pw = str(body.get("password") or "")
                if not security.check_admin(pw):
                    self._json({"error": "密码不正确"}, 401)
                    return
                tok = new_session(self.client_address[0], self.headers.get("User-Agent") or "")
                payload = json.dumps({"ok": True}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header(
                    "Set-Cookie",
                    f"palace_session={tok}; Path=/; Max-Age={_SESSION_TTL}; HttpOnly; SameSite=Lax",
                )
                self.end_headers()
                self.wfile.write(payload)
                return
            if u.path == "/api/logout":
                cookie = self.headers.get("Cookie") or ""
                m = re.search(r"palace_session=([A-Za-z0-9_\-]+)", cookie)
                if m:
                    kick_session(m.group(1))
                self._json({"ok": True})
                return
            if u.path == "/api/relay/push":
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0 or length > 20 * 1024 * 1024:
                    self._json({"ok": False, "error": "请求体为空或过大"}, 400)
                    return
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                result = collect.accept(body.get("envelopes") or [], body.get("token") or "")
                self._json(result, 200 if result.get("ok") else 401)
                return
            if u.path.startswith("/api/") and not self._authed():
                self._json({"error": "未登录"}, 401)
                return
            if u.path.startswith("/api/admin/"):
                ok, msg = _check_admin(self)
                if not ok:
                    self._json({"error": msg}, 401)
                    return
                op = u.path[len("/api/admin/"):]
                if op == "backup":
                    r = _run_cli(["backup", "--full", "--note", "WebUI 手动"])
                    _audit("admin_backup", "palace.db", f"code={r['code']} {(r['out'] or '')[:120]}")
                    self._json(r)
                    return
                if op == "consolidate":
                    steps = []
                    for args in (
                        ["slice"],
                        ["derive", "--apply", "--limit", "50"],
                        ["facts", "--apply"],
                        ["dedupe", "--apply"],
                        ["relations", "--apply"],
                    ):
                        steps.append({"cmd": args[0], "result": _run_cli(args)})
                    _audit("admin_consolidate", "pipeline", f"steps={len(steps)}")
                    self._json({"steps": steps})
                    return
                if op == "kick-session":
                    length = int(self.headers.get("Content-Length") or 0)
                    try:
                        body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                    except json.JSONDecodeError:
                        body = {}
                    tok = str(body.get("token") or "")
                    ok2 = kick_session(tok)
                    _audit("admin_kick", "web_session", f"token={tok[:8]}… ok={ok2}")
                    self._json({"ok": ok2})
                    return
                if op == "issue-token":
                    # 新增设备要管理口令确认（v2 八·④）
                    length = int(self.headers.get("Content-Length") or 0)
                    try:
                        body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                    except json.JSONDecodeError:
                        body = {}
                    name = str(body.get("name") or "未命名设备")
                    r = machines.issue_device_token(name)
                    _audit("admin_issue_token", name, "ok")
                    self._json({"ok": True, "machine": r})
                    return
                self._json({"error": "未知管理操作", "op": op}, 404)
                return
            self._json({"error": "not found"}, 404)
        except json.JSONDecodeError as e:
            self._json({"ok": False, "error": f"JSON 解析失败: {e}"}, 400)
        except Exception as e:
            self._json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="palace.web")
    ap.add_argument("--host", default=None, help="监听地址（默认读 data/web_host.txt，没有就 0.0.0.0）")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args(argv)

    config.ensure_dirs()
    srv = ThreadingHTTPServer((args.host or _default_host(), args.port), Handler)
    print(f"记忆宫殿 WebUI: http://{args.host}:{args.port}")
    print(config.describe())
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

