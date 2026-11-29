"""阶段 4 验收：情节切分（确定性规则 + 幂等 + 版本化）。"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

from palace import config, db, raw, slice as sl  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")
    if not cond:
        FAILED.append(name)


def main() -> int:
    print("== 阶段 4 验收 ==")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        config.MIGRATIONS = HERE / "palace" / "migrations"
        config.DATA = tmp
        config.RAW = tmp / "raw"
        config.DB = tmp / "palace.db"

        con = db.connect(config.DB)
        db.apply_migrations(con)
        con.close()

        store = raw.RawStore()
        t0 = int(time.time()) - 7200

        # 第一段：间隔 1 分钟
        store.append(session_id="s1", session_name="测试会话", turn=1, speaker="user",
                     content="我想聊聊记忆宫殿的重建。", produced_at=t0)
        store.append(session_id="s1", session_name="测试会话", turn=2, speaker="assistant",
                     content="好，先说目标。", produced_at=t0 + 30)
        store.append(session_id="s1", session_name="测试会话", turn=3, speaker="user",
                     content="目标是永久记忆。这个很重要。", produced_at=t0 + 60)

        # 第二段：间隔 2 小时（>45 分钟必切）
        store.append(session_id="s1", session_name="测试会话", turn=4, speaker="user",
                     content="换个话题，明天吃什么？", produced_at=t0 + 7200)
        store.append(session_id="s1", session_name="测试会话", turn=5, speaker="assistant",
                     content="清淡点，别辣。", produced_at=t0 + 7260)

        r1 = sl.slice_all(version=1)
        check("切出 2 段情节", r1["created"] == 2, str(r1))

        r2 = sl.slice_all(version=1)
        check("重复切分幂等", r2["created"] == 0 and r2["skipped"] == 2, str(r2))

        eps = sl.list_episodes()
        check("情节数为 2", len(eps) == 2, f"实际 {len(eps)}")
        check("按时间倒序", eps[0]["start_turn"] == 4 and eps[1]["start_turn"] == 1)

        first = [e for e in eps if e["start_turn"] == 1][0]
        check("主题取自首条发言", "记忆宫殿" in first["topic"], first["topic"])
        check("经过有摘要", "永久记忆" in (first["summary"] or ""), (first["summary"] or "")[:40])
        check("结果有内容", bool(first["outcome"]))
        check("重要标记提升权重", first["weight"] > 0.5, str(first["weight"]))
        ranges = json.loads(first["raw_ranges"])
        check("出处区间完整", ranges and ranges[0]["start_turn"] == 1 and ranges[0]["end_turn"] == 3)
        check("未决问题留空或为问句", first["open_questions"] == "", first["open_questions"])

        # 规则升级：redo 会自动把版本号 +1（避免 UNIQUE 冲突）
        r3 = sl.slice_all(version=2, redo=True)
        check("v2 重切新增 2 条", r3["created"] == 2, str(r3))
        eps2 = sl.list_episodes()
        check("默认只看到最新版 2 条", len(eps2) == 2 and all(e["version"] >= 2 for e in eps2),
              str([e["version"] for e in eps2]))

        con = db.connect(readonly=True)
        old = con.execute("SELECT COUNT(*) AS n FROM episodes WHERE version=1 AND status='superseded'").fetchone()["n"]
        total = con.execute("SELECT COUNT(*) AS n FROM episodes").fetchone()["n"]
        con.close()
        check("旧版本被标 superseded 且不删", old == 2, f"superseded={old}")
        check("库里共 4 条（2 旧 + 2 新）", total == 4, f"total={total}")

    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 项: {FAILED}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
