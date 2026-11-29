"""备份 / 校验 / 恢复（单机版，对应蓝图阶段 6）。

快照结构：data/backups/snapshots/YYYYMMDD-HHMM/
  palace.db.gz   数据库一致性快照（sqlite backup API，压缩）
  palace.db.tmp  还原/校验时临时解压用（不留存）
  raw/           原料文件全量（很小，6 MB 级）
  manifest.json  类型、时间、文件哈希、行数、完整性

纪律：
- 备份先做一致性快照再压缩，压缩前跑 integrity_check
- 恢复前自动做"救援快照"，绝不裸覆盖
- 恢复需要口令；恢复后校验完整性与原料哈希链
- 每天 03:30 自动备份，保留最近 7 天 + 每周一份 4 周
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

from . import config, db, security

SNAP_DIR = config.BACKUPS / "snapshots"
DAILY_KEEP = 7
WEEKLY_KEEP = 4


# ── 工具 ──────────────────────────────────────────────
def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _sqlite_snapshot(src_path: Path, dst_path: Path) -> None:
    src = sqlite3.connect(f"file:{src_path.as_posix()}?mode=ro", uri=True, timeout=60)
    dst = sqlite3.connect(str(dst_path))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def _counts(con: sqlite3.Connection) -> dict:
    def q(sql: str) -> int:
        return con.execute(sql).fetchone()[0]

    return {
        "episodes": q("SELECT COUNT(*) FROM episodes WHERE status='current'"),
        "observations": q("SELECT COUNT(*) FROM observations WHERE status='current'"),
        "facts": q("SELECT COUNT(*) FROM facts WHERE status='current'"),
        "relations": q("SELECT COUNT(*) FROM relations WHERE status='current'"),
        "embeddings": q("SELECT COUNT(*) FROM embeddings"),
        "raw_entries": q("SELECT COALESCE(SUM(entry_count),0) FROM raw_files"),
        "raw_files": q("SELECT COUNT(*) FROM raw_files"),
        "sessions": q("SELECT COUNT(*) FROM sessions"),
    }


def list_snapshots() -> list[dict]:
    if not SNAP_DIR.exists():
        return []
    out = []
    for d in sorted(SNAP_DIR.iterdir()):
        mf = d / "manifest.json"
        if not d.is_dir() or not mf.exists():
            continue
        try:
            m = json.loads(mf.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        out.append({"name": d.name, **m})
    return sorted(out, key=lambda x: x.get("created_at", 0), reverse=True)


def latest_backup_at() -> int:
    snaps = list_snapshots()
    return int(snaps[0]["created_at"]) if snaps else 0


# ── 备份 ──────────────────────────────────────────────
def backup_now(full: bool = False, note: str = "") -> dict:
    if not config.DB.exists():
        raise FileNotFoundError(f"数据库不存在：{config.DB}")
    config.BACKUPS.mkdir(parents=True, exist_ok=True)
    SNAP_DIR.mkdir(parents=True, exist_ok=True)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    snap = SNAP_DIR / stamp
    # 同一秒内连做两次备份会撞名：自动加序号，别抛 FileExistsError
    n = 1
    while snap.exists():
        n += 1
        snap = SNAP_DIR / f"{stamp}-{n}"
    snap.mkdir(parents=True, exist_ok=False)

    # ① 数据库一致性快照
    tmp_db = snap / "palace.db.tmp"
    _sqlite_snapshot(config.DB, tmp_db)
    con = sqlite3.connect(str(tmp_db))
    try:
        integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"备份副本完整性异常：{integrity}")
        counts = _counts(con)
    finally:
        con.close()
    db_sha = sha256_file(tmp_db)
    db_size = tmp_db.stat().st_size
    gz = snap / "palace.db.gz"
    with tmp_db.open("rb") as fin, gzip.open(gz, "wb", compresslevel=6) as fout:
        shutil.copyfileobj(fin, fout, length=1024 * 1024)
    tmp_db.unlink()
    gz_sha = sha256_file(gz)

    # ② 原料全量
    raw_dst = snap / "raw"
    if config.RAW.exists():
        shutil.copytree(config.RAW, raw_dst)
    raw_files = []
    for p in sorted(raw_dst.rglob("*.md")):
        # 用相对路径（raw/<owner>/pending/xxx.md）：只记文件名的话，
        # verify 会去 snap/raw/ 顶层找，永远找不到 —— 备份就等于不可恢复。
        raw_files.append(
            {
                "name": p.relative_to(raw_dst).as_posix(),
                "sha256": sha256_file(p),
                "size": p.stat().st_size,
            }
        )

    # ③ 清单
    manifest = {
        "kind": "full" if full else "daily",
        "note": note,
        "created_at": int(time.time()),
        "db": {
            "file": "palace.db.gz",
            "sha256": gz_sha,
            "source_sha256": db_sha,
            "source_size": db_size,
            "compressed_size": gz.stat().st_size,
            "integrity": integrity,
        },
        "raw": {"count": len(raw_files), "files": raw_files},
        "counts": counts,
    }
    (snap / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # ④ 异机/移动硬盘镜像（可用 PALACE_BACKUP_EXTRA 指定，如 G:\palace-backups）
    mirror = os.environ.get("PALACE_BACKUP_EXTRA", "")
    mirrored = False
    if mirror:
        try:
            mdir = Path(mirror) / stamp
            mdir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(gz, mdir / gz.name)
            if raw_dst.exists():
                shutil.copytree(raw_dst, mdir / "raw", dirs_exist_ok=True)
            shutil.copy2(snap / "manifest.json", mdir / "manifest.json")
            mirrored = True
        except OSError:
            mirrored = False

    pruned = prune()
    return {
        "ok": True,
        "snapshot": stamp,
        "counts": counts,
        "db_mb": round(db_size / 1024 / 1024, 1),
        "gz_mb": round(gz.stat().st_size / 1024 / 1024, 1),
        "raw_files": len(raw_files),
        "mirrored": mirrored,
        "pruned": pruned,
    }


def prune() -> list[str]:
    """保留最近 7 份日常 + 每周日一份（4 周）。"""
    snaps = list_snapshots()  # 新→旧
    kept: set[str] = set()
    weekly = 0
    for i, s in enumerate(snaps):
        name = s["name"]
        tm = time.localtime(s.get("created_at", 0))
        is_week_end = tm.tm_wday == 6  # 周日
        if i < DAILY_KEEP:
            kept.add(name)
        elif is_week_end and weekly < WEEKLY_KEEP:
            kept.add(name)
            weekly += 1
    removed = []
    for s in snaps:
        if s["name"] in kept:
            continue
        # 只删自己生成的快照目录
        d = SNAP_DIR / s["name"]
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)
            removed.append(s["name"])
    return removed


# ── 校验 ──────────────────────────────────────────────
def verify_snapshot(name: str) -> dict:
    snap = SNAP_DIR / name
    mf = snap / "manifest.json"
    if not mf.exists():
        raise FileNotFoundError(f"快照不存在：{name}")
    manifest = json.loads(mf.read_text(encoding="utf-8"))
    problems: list[str] = []

    gz = snap / manifest["db"]["file"]
    if not gz.exists():
        problems.append("缺少 palace.db.gz")
    elif sha256_file(gz) != manifest["db"]["sha256"]:
        problems.append("palace.db.gz 哈希不符（被改过或损坏）")

    for f in manifest["raw"]["files"]:
        p = snap / "raw" / f["name"]
        if not p.exists():
            # 兼容旧清单（只记了文件名）
            cand = list((snap / "raw").rglob(Path(f["name"]).name))
            if cand:
                p = cand[0]
        if not p.exists():
            problems.append(f"缺少原料 {f['name']}")
        elif sha256_file(p) != f["sha256"]:
            problems.append(f"原料哈希不符 {f['name']}")

    # 解压数据库并校验完整性
    integrity = "未检查"
    if not problems:
        tmp = snap / "_verify.tmp"
        try:
            with gzip.open(gz, "rb") as fin, tmp.open("wb") as fout:
                shutil.copyfileobj(fin, fout, length=1024 * 1024)
            con = sqlite3.connect(str(tmp))
            try:
                integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
            finally:
                con.close()
            if integrity != "ok":
                problems.append(f"备份库完整性异常：{integrity}")
        finally:
            if tmp.exists():
                tmp.unlink()

    return {
        "ok": not problems,
        "snapshot": name,
        "integrity": integrity,
        "problems": problems,
        "counts": manifest.get("counts", {}),
    }


# ── 恢复 ──────────────────────────────────────────────
def restore_snapshot(name: str, passphrase: str = "", *, allow_local: bool = False) -> dict:
    """恢复快照。

    正常路径要恢复口令；`allow_local=True` 时，如果 security.json 在本机，
    允许跳过口令校验（用于口令丢失的自救），并在 stderr 说清楚走了哪条路。
    """
    if allow_local and security.local_restore_ok():
        sys.stderr.write("[backup] 本机恢复：跳过口令校验（security.json 在本机）\n")
    else:
        security.require(passphrase)
    snap = SNAP_DIR / name
    v = verify_snapshot(name)
    if not v["ok"]:
        raise RuntimeError(f"快照校验不通过，不恢复：{v['problems']}")

    # ① 救援快照：当前状态先存一份（库已经没了就跳过——那种情况本来就该直接恢复）
    rescue = None
    if config.DB.exists():
        rescue = backup_now(full=True, note=f"pre-restore {name}")
    else:
        sys.stderr.write("[backup] 当前库不存在，跳过救援快照，直接恢复\n")

    # ② 解压备份库到临时文件
    tmp_db = snap / "_restore.tmp"
    try:
        with gzip.open(snap / "palace.db.gz", "rb") as fin, tmp_db.open("wb") as fout:
            shutil.copyfileobj(fin, fout, length=1024 * 1024)
        con = sqlite3.connect(str(tmp_db))
        try:
            integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            con.close()
        if integrity != "ok":
            raise RuntimeError(f"解压后完整性异常：{integrity}")

        ts = time.strftime("%Y%m%d-%H%M%S")
        data = config.DATA
        old_db = data / f"palace.db.pre-restore-{ts}"
        old_raw = data / f"raw.pre-restore-{ts}"

        # ③ 替换（带重试，防 Windows 文件占用）
        def _replace(src: Path, dst: Path) -> None:
            for i in range(20):
                try:
                    src.replace(dst)
                    return
                except OSError:
                    time.sleep(0.25)
            shutil.copy2(src, dst)
            src.unlink()

        if config.DB.exists():
            try:
                _replace(config.DB, old_db)
            except OSError as e:
                raise RuntimeError(f"无法移走当前库：{e}")
        for suffix in ("-wal", "-shm"):
            p = Path(str(config.DB) + suffix)
            if p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass
        shutil.copy2(tmp_db, config.DB)

        # ④ 恢复原料
        if config.RAW.exists():
            config.RAW.replace(old_raw)
        snap_raw = snap / "raw"
        if snap_raw.exists():
            shutil.copytree(snap_raw, config.RAW)

        # ⑤ 校验恢复结果
        con = db.connect(readonly=True)
        try:
            integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
            counts = _counts(con)
        finally:
            con.close()

        from . import raw as rawmod

        store = rawmod.RawStore()
        bad = [p.name for p in store.list_files() if not store.verify(p)[0]]

        log = config.LOGS / "restore.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "at": int(time.time()),
                        "snapshot": name,
                        "rescue": (rescue or {}).get("snapshot"),
                        "integrity": integrity,
                        "counts": counts,
                        "bad_raw": bad,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
        return {
            "ok": integrity == "ok" and not bad,
            "snapshot": name,
            "rescue": (rescue or {}).get("snapshot"),
            "integrity": integrity,
            "counts": counts,
            "bad_raw": bad,
        }
    finally:
        if tmp_db.exists():
            tmp_db.unlink()
