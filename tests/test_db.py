"""阶段 0 验收：空库自检。

不用 pytest，直接跑：
    python tests/test_db.py
"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

from palace import config, db  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    mark = "PASS" if cond else "FAIL"
    print(f"  [{mark}] {name}{(' — ' + detail) if detail else ''}")
    if not cond:
        FAILED.append(name)


def main() -> int:
    print("== 阶段 0 验收 ==")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db_path = tmp / "palace.db"

        # 迁移目录指向真实目录
        config.MIGRATIONS = HERE / "palace" / "migrations"

        # 1) 建库
        con = db.connect(db_path)
        applied = db.apply_migrations(con)
        check("首次建库：执行了迁移", len(applied) > 0, f"{applied}")
        check("schema 版本 >= 1", db.current_version(con) >= 1, f"v{db.current_version(con)}")

        # 2) 表齐全
        expect = {
            "schema_version", "machines", "sessions", "raw_files", "episodes",
            "observations", "facts", "relations", "jobs", "health",
            "audit_log", "relay_inbox", "backup_sessions", "embeddings",
        }
        have = set(db.table_counts(con))
        check("表齐全", expect <= have, f"缺 {sorted(expect - have)}" if not expect <= have else f"{len(have)} 张")

        # 3) 完整性
        check("完整性 ok", db.integrity_check(con) == "ok")

        # 4) 外键开启
        fk = con.execute("PRAGMA foreign_keys").fetchone()[0]
        check("外键已开启", fk == 1)

        # 5) 重复迁移不重复执行
        again = db.apply_migrations(con)
        check("重复 init 幂等", again == [], f"{again}")

        # 6) 外键真的拦住坏数据
        now = int(time.time())
        con.execute(
            "INSERT INTO machines(id,name,role,created_at) VALUES ('m1','测试机','master',?)",
            (now,),
        )
        con.commit()
        bad_ok = False
        try:
            con.execute(
                "INSERT INTO episodes(id,session_id,date,start_turn,end_turn,started_at,ended_at,"
                "topic,summary,created_at) VALUES ('e1','不存在','2026-11-16',1,2,?,?, 't','s',?)",
                (now, now, now),
            )
            con.commit()
        except sqlite3.IntegrityError:
            bad_ok = True
        check("外键拦截孤儿情节", bad_ok)

        # 7) 幂等键真的拦住重复
        dup_ok = False
        con.execute(
            "INSERT INTO relay_inbox(machine_id,envelope,content_hash,received_at) VALUES ('m1','{}','h1',?)",
            (now,),
        )
        con.commit()
        try:
            con.execute(
                "INSERT INTO relay_inbox(machine_id,envelope,content_hash,received_at) VALUES ('m1','{}','h1',?)",
                (now,),
            )
            con.commit()
        except sqlite3.IntegrityError:
            dup_ok = True
        check("content_hash 唯一拦截重复", dup_ok)

        con.close()

        # 8) 只读连接不能写
        ro = db.connect(db_path, readonly=True)
        ro_blocked = False
        try:
            ro.execute("INSERT INTO health(key,value,updated_at) VALUES ('x','y',1)")
            ro.commit()
        except sqlite3.OperationalError:
            ro_blocked = True
        ro.close()
        check("只读连接拒绝写入", ro_blocked)

        # 9) 只读连接不会创建不存在的库
        missing_ok = False
        try:
            db.connect(tmp / "nope.db", readonly=True)
        except FileNotFoundError:
            missing_ok = True
        check("只读不创建空库", missing_ok)

    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 项: {FAILED}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

