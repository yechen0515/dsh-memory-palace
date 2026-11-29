"""阶段 6 验收：备份 / 校验 / 恢复（含口令与救援快照）。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

from palace import backup, config, db, health, raw, security  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")
    if not cond:
        FAILED.append(name)


def _init(tmp: Path):
    config.MIGRATIONS = HERE / "palace" / "migrations"
    config.DATA = tmp / "data"
    config.RAW = config.DATA / "raw"
    config.RAW_PENDING = config.RAW / "pending"
    config.RAW_REFINED = config.RAW / "refined"
    config.DB = config.DATA / "palace.db"
    config.BACKUPS = config.DATA / "backups"
    config.LOGS = config.DATA / "logs"
    backup.SNAP_DIR = config.BACKUPS / "snapshots"
    security.SEC_FILE = config.DATA / "security.json"
    for p in (config.DATA, config.RAW, config.RAW_PENDING, config.RAW_REFINED, config.BACKUPS, config.LOGS):
        p.mkdir(parents=True, exist_ok=True)
    con = db.connect(config.DB)
    db.apply_migrations(con)
    now = int(time.time())
    con.execute("INSERT INTO sessions(id,name,created_at) VALUES ('s1','测试',?)", (now,))
    con.execute(
        "INSERT INTO episodes(id,session_id,date,start_turn,end_turn,started_at,ended_at,"
        "topic,summary,weight,created_at) VALUES ('e1','s1','2026-11-17',1,2,?,?,'话题A','摘要A',0.5,?)",
        (now - 60, now, now),
    )
    con.commit()
    con.close()
    store = raw.RawStore()
    store.append(session_id="s1", session_name="测试会话", turn=1, speaker="user",
                 content="备份测试第一句", produced_at=now)


def test_backup_verify(tmp: Path):
    print("\n[1] 备份 + 校验")
    _init(tmp)
    r = backup.backup_now(full=True, note="test")
    check("快照生成", (backup.SNAP_DIR / r["snapshot"]).is_dir(), r["snapshot"])
    check("压缩后比原库小", r["gz_mb"] <= r["db_mb"], f"{r['gz_mb']} vs {r['db_mb']}")
    check("清单记录了原料", (r.get("counts") or {}).get("raw_files") == 1, str((r.get("counts") or {}).get("raw_files")))

    v = backup.verify_snapshot(r["snapshot"])
    check("校验通过", v["ok"], str(v["problems"]))
    check("完整性 ok", v["integrity"] == "ok", v["integrity"])

    # 篡改原料 → 校验必须报错
    snap = backup.SNAP_DIR / r["snapshot"] / "raw"
    f = next(snap.rglob("*.md"))
    f.write_text("被改过了", encoding="utf-8")
    v2 = backup.verify_snapshot(r["snapshot"])
    check("篡改能被发现", v2["ok"] is False, str(v2["problems"][:2]))


def test_restore(tmp: Path):
    print("\n[2] 恢复（口令 + 救援快照）")
    _init(tmp)
    os.environ["PALACE_PASSPHRASE"] = "test-pass-123"
    security.set_passphrase("test-pass-123", force=True)

    r = backup.backup_now(note="before-change")
    snap_name = r["snapshot"]
    check("备份时情节 1 条", r["counts"]["episodes"] == 1, str(r["counts"]["episodes"]))

    # 备份后再加数据（恢复后应该消失）
    con = db.connect()
    con.execute(
        "INSERT INTO episodes(id,session_id,date,start_turn,end_turn,started_at,ended_at,"
        "topic,summary,weight,created_at) VALUES ('e2','s1','2026-11-17',3,4,?,?,'后加','后加',0.5,?)",
        (int(time.time()) - 30, int(time.time()), int(time.time())),
    )
    con.commit()
    con.close()
    store = raw.RawStore()
    store.append(session_id="s1", session_name="测试会话", turn=2, speaker="user",
                 content="备份之后的新话", produced_at=int(time.time()))

    # 错口令
    try:
        backup.restore_snapshot(snap_name, "wrong-pass")
        check("错口令被拒", False)
    except PermissionError:
        check("错口令被拒", True)

    rr = backup.restore_snapshot(snap_name, "test-pass-123")
    check("恢复成功", rr["ok"], str(rr.get("bad_raw")))
    check("恢复后有救援快照", bool(rr["rescue"]) and (backup.SNAP_DIR / rr["rescue"]).is_dir(), rr["rescue"])
    check("数据回到备份时（1 条情节）", rr["counts"]["episodes"] == 1, str(rr["counts"]["episodes"]))
    check("原料也回到备份时", len(raw.RawStore().list_files()) == 1, str(len(raw.RawStore().list_files())))
    check("恢复后完整性 ok", rr["integrity"] == "ok", rr["integrity"])


def test_health(tmp: Path):
    print("\n[3] 健康检查")
    _init(tmp)
    r = health.run_health(write=True)
    names = {c["name"] for c in r["checks"]}
    check("包含关键项", {"完整性", "原料链", "备份新鲜度", "磁盘空间"} <= names, str(sorted(names)))
    check("没备份时备份项报 BAD", any(c["name"] == "备份新鲜度" and not c["ok"] for c in r["checks"]))
    check("总体因缺备份而不通过", r["ok"] is False)

    backup.backup_now(note="health")
    r2 = health.run_health(write=True)
    check("备份后总体通过", r2["ok"] is True, str([c for c in r2["checks"] if c["critical"] and not c["ok"]]))


def test_prune(tmp: Path):
    print("\n[4] 保留策略")
    _init(tmp)
    # 造 12 个假快照
    for i in range(12):
        d = backup.SNAP_DIR / f"202611{i + 1:02d}-0000"
        d.mkdir(parents=True)
        (d / "manifest.json").write_text(
            json.dumps({"kind": "daily", "created_at": int(time.time()) - i * 86400, "counts": {}}),
            encoding="utf-8",
        )
    removed = backup.prune()
    left = len(backup.list_snapshots())
    check("保留约 7 份", left <= 8 and len(removed) >= 4, f"left={left} removed={len(removed)}")


def main() -> int:
    print("== 备份/恢复验收 ==")
    for fn in (test_backup_verify, test_restore, test_health, test_prune):
        with tempfile.TemporaryDirectory() as td:
            fn(Path(td))
    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 项: {FAILED}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
