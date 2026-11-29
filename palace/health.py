"""健康检查：库、原料链、备份新鲜度、向量覆盖率、磁盘。

对应蓝图 D12：每天一条摘要 + 异常立刻报。
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path

from . import backup, config, db, raw


def _free_mb(path: Path) -> float:
    try:
        return round(shutil.disk_usage(str(path)).free / 1024 / 1024, 1)
    except OSError:
        return -1.0


def run_health(write: bool = True) -> dict:
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str = "", critical: bool = True) -> None:
        checks.append({"name": name, "ok": ok, "detail": detail, "critical": critical})

    add("数据库存在", config.DB.exists(), str(config.DB))
    integrity = "未检查"
    fk = -1
    counts: dict = {}
    if config.DB.exists():
        con = db.connect(readonly=True)
        try:
            integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
            fk = len(con.execute("PRAGMA foreign_key_check").fetchall())

            def q(sql: str) -> int:
                return con.execute(sql).fetchone()[0]

            counts = {
                "episodes": q("SELECT COUNT(*) FROM episodes WHERE status='current'"),
                "observations": q("SELECT COUNT(*) FROM observations WHERE status='current'"),
                "facts": q("SELECT COUNT(*) FROM facts WHERE status='current'"),
                "relations": q("SELECT COUNT(*) FROM relations WHERE status='current'"),
                "embeddings": q("SELECT COUNT(*) FROM embeddings"),
                "raw_files": q("SELECT COUNT(*) FROM raw_files"),
            }
            # 向量覆盖
            from . import embed

            miss = {}
            for kind, table, key in (
                ("episode", "episodes", "id"),
                ("observation", "observations", "id"),
                ("fact", "facts", "id"),
                ("relation", "relations", "id"),
            ):
                current = con.execute(f"SELECT COUNT(*) FROM {table} WHERE status='current'").fetchone()[0]
                have = con.execute(
                    "SELECT COUNT(*) FROM embeddings WHERE kind=? AND model=?", (kind, embed.MODEL)
                ).fetchone()[0]
                miss[kind] = max(0, current - have)
        finally:
            con.close()
        add("完整性", integrity == "ok", integrity)
        add("外键", fk == 0, f"violations={fk}")

        # 原料哈希链（两个区都验：待精炼 + 已精炼）
        store = raw.RawStore()
        pending = raw.list_pending()
        refined_dir = config.RAW / getattr(config, "RAW_REFINED_NAME", "refined")
        refined_files = sorted(refined_dir.glob("*.md")) if refined_dir.exists() else []
        files = pending + refined_files
        bad = [p.name for p in files if not store.verify(p)[0]]
        add(
            "原料链",
            not bad,
            f"{len(files)} 文件（待精炼 {len(pending)} + 已精炼 {len(refined_files)}），损坏 {len(bad)}"
            + (f": {bad[:3]}" if bad else ""),
        )

        # 向量覆盖
        total_missing = sum(miss.values())
        add(
            "向量覆盖",
            total_missing <= 10,
            f"缺 {total_missing}（{miss}）",
            critical=False,
        )
    else:
        add("完整性", False, "库不存在")

    # 备份新鲜度
    latest = backup.latest_backup_at()
    if latest:
        age_h = (time.time() - latest) / 3600
        add("备份新鲜度", age_h <= 36, f"最近 {age_h:.1f} 小时前", critical=True)
    else:
        add("备份新鲜度", False, "从未备份", critical=True)

    # outbox 容量（D17/3.3：500 MB 上限，超了报警）
    try:
        from .outbox import Outbox

        ob = Outbox().check()
        add("outbox容量", ob["ok"], ob["detail"] + f"，待传 {ob['pending']}", critical=False)
    except Exception as e:
        add("outbox容量", False, f"{type(e).__name__}: {e}", critical=False)

    # 磁盘
    free = _free_mb(Path(config.HOME))
    add("磁盘空间", free > 1024, f"剩余 {free:.0f} MB", critical=False)

    ok = all(c["ok"] for c in checks if c["critical"])
    result = {
        "ok": ok,
        "checked_at": int(time.time()),
        "checks": checks,
        "counts": counts,
        "db_mb": round(config.DB.stat().st_size / 1024 / 1024, 1) if config.DB.exists() else 0,
        "wal_mb": round(db.wal_size() / 1024 / 1024, 1),
    }

    if write and config.DB.exists():
        con = db.connect()
        try:
            now = int(time.time())
            con.execute(
                "INSERT OR REPLACE INTO health(key,value,updated_at) VALUES (?,?,?)",
                ("last_check", str(now), now),
            )
            con.execute(
                "INSERT OR REPLACE INTO health(key,value,updated_at) VALUES (?,?,?)",
                ("last_result", "ok" if ok else "bad", now),
            )
            summary = "; ".join(f"{c['name']}={'OK' if c['ok'] else 'BAD'}" for c in checks)
            con.execute(
                "INSERT OR REPLACE INTO health(key,value,updated_at) VALUES (?,?,?)",
                ("last_summary", summary, now),
            )
            con.commit()
        finally:
            con.close()
    return result


def render(r: dict) -> str:
    lines = [f"健康检查：{'✅ 通过' if r['ok'] else '❌ 异常'}（库 {r['db_mb']} MB / WAL {r['wal_mb']} MB）"]
    for c in r["checks"]:
        mark = "OK " if c["ok"] else "BAD"
        lines.append(f"  [{mark}] {c['name']:<8} {c['detail']}")
    return "\n".join(lines)
