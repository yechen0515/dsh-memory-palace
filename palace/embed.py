"""嵌入：BGE-M3（硅基流动 API）。

纪律：
- 失败抛错，不写空向量
- 查询向量做进程内缓存（同一个问题不重复花钱）
- 换模型时向量按 model 分键并存（不覆盖旧的）
"""

from __future__ import annotations

import array
import hashlib
import http.client
import json
import math
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import config, db

KEY_FILE = config.DATA / "embed_key.txt"

# 运行时配置：环境变量 > data/settings.json > 内置默认
_s = config.load_settings().get("embed", {}) if isinstance(config.load_settings(), dict) else {}
MODEL = os.environ.get("PALACE_EMBED_MODEL") or _s.get("model") or "BAAI/bge-m3"
ENDPOINT = (
    os.environ.get("PALACE_EMBED_ENDPOINT")
    or _s.get("base_url")
    or "https://api.siliconflow.cn/v1/embeddings"
)
# 本地/自建端点（Ollama、llama.cpp、vLLM）通常不要 key
_LOCAL_HINTS = ("127.0.0.1", "localhost", "0.0.0.0", "192.168.", "10.", "host.docker.internal")


def is_local_endpoint() -> bool:
    return any(h in ENDPOINT for h in _LOCAL_HINTS)
CACHE: dict[str, list[float]] = {}


def has_key() -> bool:
    """有没有配 key（不抛异常，供状态展示用）。本地端点不需要 key 也算可用。"""
    import os

    if os.environ.get("PALACE_EMBED_KEY"):
        return True
    if is_local_endpoint():
        return True
    return KEY_FILE.exists() and KEY_FILE.read_text(encoding="utf-8").strip() != ""


def api_key() -> str:
    import os

    if os.environ.get("PALACE_EMBED_KEY"):
        return os.environ["PALACE_EMBED_KEY"].strip()
    for p in (KEY_FILE,):
        if p.exists():
            return p.read_text(encoding="utf-8").strip()
    if is_local_endpoint():
        return ""  # 本地服务一般不看 key
    raise RuntimeError("没有嵌入 key（放 data/embed_key.txt 或设 PALACE_EMBED_KEY）")


def _post(batch: list[str], timeout: int = 30, attempts: int = 3) -> list[list[float]]:
    payload = json.dumps({"model": MODEL, "input": batch}, ensure_ascii=False).encode("utf-8")
    last: Exception | None = None
    for i in range(attempts):
        _key = api_key()
        _headers = {"Content-Type": "application/json"}
        if _key:
            _headers["Authorization"] = f"Bearer {_key}"
        req = urllib.request.Request(ENDPOINT, data=payload, headers=_headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except (
            urllib.error.URLError,
            TimeoutError,
            OSError,
            http.client.HTTPException,
            ConnectionError,
            json.JSONDecodeError,
        ) as e:
            last = e
            if i < attempts - 1:
                time.sleep(1.5 * (i + 1))
                continue
            raise RuntimeError(f"嵌入调用失败: {type(e).__name__}: {e}") from e
        items = data.get("data")
        if not isinstance(items, list) or len(items) != len(batch):
            raise RuntimeError(f"嵌入返回数量不符: 期望 {len(batch)}，实际 {items if not isinstance(items, list) else len(items)}")
        return [it["embedding"] for it in items]
    raise RuntimeError(f"嵌入调用失败: {last}")


def embed_texts(texts: list[str], batch_size: int = 32) -> list[list[float]]:
    out: list[list[float]] = []
    for i in range(0, len(texts), batch_size):
        chunk = [t[:4000] if t else "（空）" for t in texts[i:i + batch_size]]
        out.extend(_post(chunk))
        time.sleep(0.05)
    return out


def embed_query(text: str) -> list[float]:
    key = hashlib.sha1(text.encode("utf-8")).hexdigest()
    if key in CACHE:
        return CACHE[key]
    vec = embed_texts([text])[0]
    if len(CACHE) > 500:
        CACHE.clear()
    CACHE[key] = vec
    return vec


def to_blob(vec: list[float]) -> bytes:
    return array.array("f", vec).tobytes()


def from_blob(blob: bytes) -> list[float]:
    a = array.array("f")
    a.frombytes(blob)
    return a.tolist()


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


# ── 索引 ──────────────────────────────────────────────
def _episode_text(row) -> str:
    return f"{row['topic']}。{row['summary'] or ''}。{row['outcome'] or ''}"


def _observation_text(row) -> str:
    return row["statement"]


def pending_texts(kind: str, limit: int = 500, force: bool = False) -> list[tuple[str, str]]:
    """返回 [(id, text)] 还需要嵌入的。过滤放在 SQL 里，避免 LIMIT 先截断。"""
    con = db.connect(readonly=True)
    try:
        if kind == "episode":
            rows = con.execute(
                """SELECT e.id, e.topic, e.summary, e.outcome FROM episodes e
                   WHERE e.status='current'
                     AND NOT EXISTS (SELECT 1 FROM embeddings m
                                     WHERE m.kind='episode' AND m.id=e.id AND m.model=?)
                   LIMIT ?""",
                (MODEL, limit),
            ).fetchall()
            return [(r["id"], _episode_text(r)) for r in rows]
        if kind == "observation":
            rows = con.execute(
                """SELECT o.id, o.statement FROM observations o
                   WHERE o.status='current'
                     AND NOT EXISTS (SELECT 1 FROM embeddings m
                                     WHERE m.kind='observation' AND m.id=o.id AND m.model=?)
                   LIMIT ?""",
                (MODEL, limit),
            ).fetchall()
            return [(r["id"], _observation_text(r)) for r in rows]
        if kind == "fact":
            rows = con.execute(
                """SELECT f.id, f.statement FROM facts f
                   WHERE f.status='current'
                     AND NOT EXISTS (SELECT 1 FROM embeddings m
                                     WHERE m.kind='fact' AND m.id=f.id AND m.model=?)
                   LIMIT ?""",
                (MODEL, limit),
            ).fetchall()
            return [(r["id"], r["statement"] or "") for r in rows]
        if kind == "relation":
            rows = con.execute(
                """SELECT r.id, r.statement FROM relations r
                   WHERE r.status='current'
                     AND NOT EXISTS (SELECT 1 FROM embeddings m
                                     WHERE m.kind='relation' AND m.id=r.id AND m.model=?)
                   LIMIT ?""",
                (MODEL, limit),
            ).fetchall()
            return [(r["id"], r["statement"] or "") for r in rows]
        return []
    finally:
        con.close()


def backfill(limit: int = 500, force: bool = False, chunk: int = 200) -> dict:
    """分批补向量：每 chunk 条提交一次，失败只影响当前批。"""
    stats = {"episode": 0, "observation": 0, "fact": 0, "relation": 0, "failed": 0}
    for kind in ("episode", "observation", "fact", "relation"):
        while True:
            items = pending_texts(kind, limit=chunk, force=force)
            if not items:
                break
            try:
                vecs = embed_texts([t for _, t in items])
            except Exception:
                stats["failed"] += 1
                if stats["failed"] >= 3:
                    break
                time.sleep(3)
                continue
            con = db.connect()
            try:
                now = int(time.time())
                for (oid, _text), vec in zip(items, vecs):
                    con.execute(
                        "INSERT OR REPLACE INTO embeddings(kind,id,model,dim,vec,updated_at) VALUES (?,?,?,?,?,?)",
                        (kind, oid, MODEL, len(vec), to_blob(vec), now),
                    )
                con.commit()
            finally:
                con.close()
            stats[kind] += len(items)
            full = len(items) >= chunk
            if force and not full:
                break
            if not full:
                break
    return stats


def ensure(kind: str, oid: str, text: str) -> bool:
    """给单条补向量（切片/提炼后调用）。失败不抛，返回 False。"""
    try:
        con = db.connect(readonly=True)
        try:
            row = con.execute(
                "SELECT 1 FROM embeddings WHERE kind=? AND id=? AND model=?", (kind, oid, MODEL)
            ).fetchone()
        finally:
            con.close()
        if row:
            return True
        vec = embed_texts([text])[0]
        w = db.connect()
        try:
            w.execute(
                "INSERT OR REPLACE INTO embeddings(kind,id,model,dim,vec,updated_at) VALUES (?,?,?,?,?,?)",
                (kind, oid, MODEL, len(vec), to_blob(vec), int(time.time())),
            )
            w.commit()
        finally:
            w.close()
        return True
    except Exception:
        return False


# ── 检索 ──────────────────────────────────────────────
def semantic_search(query: str, top_k: int = 20, threshold: float = 0.25) -> list[dict]:
    """向量相似度检索，返回 [{kind,id,text,score}]。没有向量或没 key 会抛错。"""
    con = db.connect(readonly=True)
    try:
        rows = con.execute(
            "SELECT kind,id,vec FROM embeddings WHERE model=? LIMIT 20000", (MODEL,)
        ).fetchall()
        if not rows:
            raise RuntimeError("还没有向量（先跑 palace embed）")
        texts = {
            ("episode", r["id"]): (r["topic"] or "")
            for r in con.execute("SELECT id,topic FROM episodes WHERE status='current'")
        }
        texts.update(
            {
                ("observation", r["id"]): (r["statement"] or "")
                for r in con.execute("SELECT id,statement FROM observations WHERE status='current'")
            }
        )
        texts.update(
            {
                ("fact", r["id"]): (r["statement"] or "")
                for r in con.execute("SELECT id,statement FROM facts WHERE status='current'")
            }
        )
        texts.update(
            {
                ("relation", r["id"]): (r["statement"] or "")
                for r in con.execute("SELECT id,statement FROM relations WHERE status='current'")
            }
        )
    finally:
        con.close()

    qv = embed_query(query)
    scored = []
    for r in rows:
        key = (r["kind"], r["id"])
        if key not in texts:  # 已失效/已过期的记忆不参与语义检索
            continue
        cos = cosine(qv, from_blob(r["vec"]))
        if cos >= threshold:
            scored.append(
                {
                    "kind": r["kind"],
                    "id": r["id"],
                    "text": texts.get(key, ""),
                    "score": round(cos, 4),
                }
            )
    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:top_k]


def ready() -> bool:
    if not config.DB.exists():
        return False
    con = db.connect(readonly=True)
    try:
        return bool(con.execute("SELECT COUNT(*) AS n FROM embeddings").fetchone()["n"])
    except Exception:
        return False
    finally:
        con.close()


def stats() -> dict:
    if not config.DB.exists():
        return {"total": 0, "by_kind": {}}
    con = db.connect(readonly=True)
    try:
        total = con.execute("SELECT COUNT(*) AS n FROM embeddings").fetchone()["n"]
        by = {
            r["kind"]: r["n"]
            for r in con.execute("SELECT kind, COUNT(*) AS n FROM embeddings GROUP BY kind")
        }
        return {"total": total, "by_kind": by, "model": MODEL}
    finally:
        con.close()


