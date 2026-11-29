"""阶段 1 验收：原料落盘 + 哈希链。

    python tests/test_raw.py           # 跑测试
    python tests/test_raw.py --demo    # 额外打印一份生成的文件
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

from palace import config, db, raw  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")
    if not cond:
        FAILED.append(name)


def main() -> int:
    demo = "--demo" in sys.argv
    print("== 阶段 1 验收 ==")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        config.MIGRATIONS = HERE / "palace" / "migrations"
        config.RAW = tmp / "raw"
        config.DB = tmp / "palace.db"

        con = db.connect(config.DB)
        db.apply_migrations(con)
        con.close()

        store = raw.RawStore()
        now = int(time.time())

        r1 = store.append(session_id="s1", session_name="初识 Harness 与 Hermes",
                          turn=1, speaker="user", content="先说一下目标", produced_at=now - 300)
        r2 = store.append(session_id="s1", session_name="初识 Harness 与 Hermes",
                          turn=2, speaker="assistant", model="deepseek-v4",
                          content="好，我先确认三件事：\n\n1. 数据在哪\n2. 谁在用\n3. 坏了怎么办",
                          produced_at=now - 240)
        check("追加成功", not r1["skipped"] and not r2["skipped"])
        check("链式连接", r2["prev"] == r1["sha"])

        # 幂等
        dup = store.append(session_id="s1", session_name="初识 Harness 与 Hermes",
                           turn=2, speaker="assistant", content="任意内容", produced_at=now)
        check("同一轮次不重复写", dup["skipped"] is True)

        # 校验
        p = Path(r1["path"])
        ok, errors = store.verify(p)
        check("哈希链完好", ok, str(errors[:2]))

        # 篡改检测
        text = p.read_text(encoding="utf-8")
        p.write_text(text.replace("先说一下目标", "先说一下别的"), encoding="utf-8")
        ok2, errors2 = store.verify(p)
        check("篡改内容能被发现", ok2 is False, errors2[0] if errors2 else "")
        p.write_text(text, encoding="utf-8")  # 还原
        check("还原后链恢复", store.verify(p)[0] is True)

        # Markdown 与 emoji 安全
        r3 = store.append(session_id="s1", session_name="初识 Harness 与 Hermes",
                          turn=3, speaker="user",
                          content="```python\nprint('你好 🖤')\n```\n\n**加粗** 与 `代码`",
                          produced_at=now - 180)
        check("Markdown/emoji 原样保存", store.verify(p)[0] is True)

        # 不同会话 → 不同文件
        other = store.append(session_id="s2", session_name="另一个会话",
                             turn=1, speaker="user", content="换了个话题", produced_at=now - 120)
        check("不同会话分文件", other["path"] != r1["path"])
        check("文件数 = 2", len(store.list_files()) == 2)

        # 跨天 → 新文件
        tomorrow = store.append(session_id="s1", session_name="初识 Harness 与 Hermes",
                                turn=4, speaker="user",
                                content="第二天继续", produced_at=now + 86400)
        check("跨天自动分文件", tomorrow["path"] != r1["path"])

        # P1 回归：同一轮里 user 和 assistant 共用 turn 号，两条都该落盘
        s3 = "session-p1p2"
        a1 = store.append(session_id=s3, session_name="改名前的会话",
                          turn=1, speaker="user", content="同轮的用户话", produced_at=now - 60)
        a2 = store.append(session_id=s3, session_name="改名前的会话",
                          turn=1, speaker="assistant", content="同轮的助手话", produced_at=now - 59)
        check("P1 同轮 user/assistant 都写入", (not a1["skipped"]) and (not a2["skipped"]))
        check("P1 文件里两条", len(store.entries(Path(a1["path"]))) == 2)
        check("P1 链完好", store.verify(Path(a1["path"]))[0] is True)

        # P2 回归：会话改名后仍写同一个文件，名字写进会话登记
        a3 = store.append(session_id=s3, session_name="改名后的会话",
                          turn=2, speaker="user", content="改名后的话", produced_at=now - 50)
        check("P2 改名后不换文件", a3["path"] == a1["path"], a3["path"])
        check("P2 文件里三条", len(store.entries(Path(a1["path"]))) == 3)

        con = db.connect(config.DB, readonly=True)
        srow = con.execute("SELECT name, prev_names FROM sessions WHERE id=?", (s3,)).fetchone()
        con.close()
        check("P2 会话名跟随改名", srow and srow["name"] == "改名后的会话", str(srow["name"]) if srow else "none")
        check("P2 曾用名留痕", srow and "改名前的会话" in (srow["prev_names"] or ""), str(srow["prev_names"]) if srow else "none")

        # 封存
        store.seal(p)
        blocked = False
        try:
            store.append(session_id="s1", session_name="初识 Harness 与 Hermes",
                         turn=9, speaker="user", content="封存后写入", produced_at=now)
        except PermissionError:
            blocked = True
        check("封存后拒绝追加", blocked)

        # 条目数登记进库
        con = db.connect(config.DB, readonly=True)
        row = con.execute("SELECT entry_count FROM raw_files WHERE path=?", (str(p),)).fetchone()
        con.close()
        check("库中登记条目数 = 3", row and row["entry_count"] == 3, str(row["entry_count"]) if row else "none")

        if demo:
            print("\n===== 生成的原料文件 =====")
            print(p.read_text(encoding="utf-8"))

    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 项: {FAILED}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
