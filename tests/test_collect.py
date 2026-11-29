"""阶段 3 验收：采集 → 中转站 → 入库。

回归两个真实踩过的 bug：
  B1 drain 自己锁自己（database is locked）
  B2 库写失败后文件留下孤儿条目 → 哈希链断
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import socket


def _relay_up(port: int = 8765) -> bool:
    """没起中转站就跑不了这组，直接跳过，别记成失败。"""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


from palace import collect, config, db, machines, raw  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")
    if not cond:
        FAILED.append(name)


def main() -> int:
    print("== 阶段 3 验收 ==")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        config.MIGRATIONS = HERE / "palace" / "migrations"
        config.DATA = tmp
        config.RAW = tmp / "raw"
        config.DB = tmp / "palace.db"

        con = db.connect(config.DB)
        db.apply_migrations(con)
        con.close()

        m = machines.local_machine()
        token = machines.token()
        now = int(time.time())

        envs = [
            collect.make_envelope(
                session_id="s1", session_name="测试会话", turn=1,
                speaker="user", content="第一条", produced_at=now - 20, machine=m,
            ),
            collect.make_envelope(
                session_id="s1", session_name="测试会话", turn=2,
                speaker="assistant", content="第二条", produced_at=now - 10, machine=m,
            ),
            collect.make_envelope(
                session_id="s1", session_name="测试会话", turn=3,
                speaker="user", content="第三条", produced_at=now, machine=m,
            ),
        ]

        # 中转站收货
        r = collect.accept(envs, token)
        check("中转站收货 3 条", r["ok"] and len(r["accepted_ids"]) == 3)

        # 坏令牌
        bad = collect.accept([envs[0]], "wrong-token")
        check("坏令牌被拒", bad["ok"] is False)

        # 入库（B1 回归：不能 database is locked）
        stats = collect.drain()
        check("入库 3 条且无失败", stats["drained"] == 3 and stats["failed"] == 0, str(stats))

        p = next(config.RAW.glob("*.md"))
        store = raw.RawStore()
        ok, errs = store.verify(p)
        check("入库后哈希链完好", ok, str(errs[:2]))

        # 重复投递
        dup = collect.accept(envs, token)
        check("重复投递被去重", len(dup["duplicate_ids"]) == 3 and not dup["accepted_ids"])

        # 再 drain 一次：没有待处理
        again = collect.drain()
        check("重复 drain 不重复写入", again["drained"] == 0 and again["pending_after"] == 0, str(again))
        check("条目数仍为 3", len(store.entries(p)) == 3)

        # B2 回归：模拟库写失败，文件必须回滚
        orig_connect = db.connect

        class Boom:
            def __init__(self, real):
                self._real = real

            def __getattr__(self, k):
                return getattr(self._real, k)

            def execute(self, sql, *a, **kw):
                if "INSERT INTO sessions" in sql:
                    raise RuntimeError("模拟库写失败")
                return self._real.execute(sql, *a, **kw)

        calls = {"n": 0}

        def flaky_connect(*a, **kw):
            calls["n"] += 1
            real = orig_connect(*a, **kw)
            return Boom(real) if calls["n"] == 1 else real

        db.connect = flaky_connect
        try:
            failed = False
            try:
                store.append(session_id="s1", session_name="测试会话", turn=4,
                             speaker="user", content="这条应该写不进去", produced_at=now + 5)
            except RuntimeError:
                failed = True
        finally:
            db.connect = orig_connect
        check("库写失败时抛错", failed)
        check("失败后文件已回滚", len(store.entries(p)) == 3, f"实际 {len(store.entries(p))}")
        ok2, _ = store.verify(p)
        check("回滚后哈希链仍完好", ok2)

    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 项: {FAILED}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
