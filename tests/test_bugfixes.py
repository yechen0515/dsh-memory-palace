"""bug 清单回归测试（4 条会伤数据的）。

1. slice --redo 同版本不再崩
2. 同名会话同一天不互相吞数据（静默丢数据）
3. derive 返回空观察时，旧观察不能消失
4. stage 缺时间戳时不回落成"现在"
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

from palace import config, db, derive, raw, slice as sl, stage as st  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")
    if not cond:
        FAILED.append(name)


def _init(tmp: Path):
    config.MIGRATIONS = HERE / "palace" / "migrations"
    config.DATA = tmp
    config.RAW = tmp / "raw"
    config.RAW_PENDING = config.RAW / "pending"
    config.RAW_REFINED = config.RAW / "refined"
    config.RAW_PENDING.mkdir(parents=True, exist_ok=True)
    config.RAW_REFINED.mkdir(parents=True, exist_ok=True)
    config.DB = tmp / "palace.db"
    config.IMPORT = tmp / "import"
    st.STAGE_DIR = config.IMPORT / "stage"
    con = db.connect(config.DB)
    db.apply_migrations(con)
    con.close()


def test_redo(tmp: Path):
    print("\n[1] slice --redo 同版本")
    _init(tmp)
    store = raw.RawStore()
    t0 = int(time.time()) - 7200
    store.append(session_id="s1", session_name="重测会话", turn=1, speaker="user",
                 content="第一段", produced_at=t0)
    store.append(session_id="s1", session_name="重测会话", turn=2, speaker="assistant",
                 content="第一段回答", produced_at=t0 + 60)
    store.append(session_id="s1", session_name="重测会话", turn=3, speaker="user",
                 content="第二段", produced_at=t0 + 7200)

    r1 = sl.slice_all(version=1)
    check("首次切分成功", r1["created"] == 2, str(r1))

    crashed = None
    try:
        r2 = sl.slice_all(version=1, redo=True)
    except Exception as e:  # 测试 #1 就是这里崩
        crashed = f"{type(e).__name__}: {e}"
        r2 = {}
    check("同版本 redo 不崩", crashed is None, crashed or str(r2))

    eps = sl.list_episodes()
    check("当前版本仍是 2 条", len(eps) == 2, f"实际 {len(eps)}")
    check("新版本号 = 2", all(e["version"] == 2 for e in eps), str([e["version"] for e in eps]))

    con = db.connect(readonly=True)
    old = con.execute(
        "SELECT COUNT(*) AS n FROM episodes WHERE version=1 AND status='superseded'"
    ).fetchone()["n"]
    total = con.execute("SELECT COUNT(*) AS n FROM episodes").fetchone()["n"]
    con.close()
    check("旧版标 superseded 且保留", old == 2, f"superseded={old}")
    check("库里共 4 条（2 旧 + 2 新）", total == 4, f"total={total}")


def test_same_name_sessions(tmp: Path):
    print("\n[2] 同名会话同一天")
    _init(tmp)
    store = raw.RawStore()
    t = int(time.time())
    d = time.strftime("%Y-%m-%d", time.localtime(t))

    r1 = store.append(session_id="session-aaaaaa", session_name="OpenClaw 会话",
                      turn=1, speaker="user", content="A 会话说的话", produced_at=t, date_str=d)
    r2 = store.append(session_id="session-bbbbbb", session_name="OpenClaw 会话",
                      turn=1, speaker="user", content="B 会话说的话", produced_at=t + 1, date_str=d)
    check("第二个会话没被跳过", not r2.get("skipped"), str(r2))
    check("两个会话落在不同文件", r1["path"] != r2["path"], f"{Path(r1['path']).name} vs {Path(r2['path']).name}")

    # 直接读文本会受到规范化/编码影响；用解析后的条目判断更准
    got = []
    for f in config.RAW.rglob("*.md"):
        try:
            got += [e.content for e in store.entries(f)]
        except Exception:
            pass
    check("两条内容都在", any("A 会话说的话" in g for g in got) and any("B 会话说的话" in g for g in got))
    check("两个文件链都完好", all(store.verify(p)[0] for p in config.RAW.rglob("*.md")))


def test_derive_empty(tmp: Path):
    print("\n[3] derive 返回空观察时旧观察不能消失")
    _init(tmp)
    now = int(time.time())
    con = db.connect()
    con.execute("INSERT INTO sessions(id,name,created_at) VALUES ('s1','测试',?)", (now,))
    con.execute(
        "INSERT INTO episodes(id,session_id,date,start_turn,end_turn,started_at,ended_at,"
        "topic,summary,weight,created_at) VALUES ('e1','s1','2026-11-16',1,2,?,?,"
        "'话题','摘要',0.5,?)",
        (now - 60, now, now),
    )
    con.execute(
        "INSERT INTO observations(id,statement,source_episodes,confidence,version,status,created_at) "
        "VALUES ('ob_old','旧观察还在','[\"e1\"]',0.8,1,'current',?)",
        (now,),
    )
    con.commit()
    con.close()

    ep = {
        "id": "e1", "topic": "话题", "summary": "摘要", "outcome": "",
        "raw_ranges": "[]",
    }

    # LLM 正常返回空数组
    orig = derive.llm.chat_json
    derive.llm.chat_json = lambda system, user: {"observations": []}
    try:
        r = derive.observe_episode(ep, apply=True)
    finally:
        derive.llm.chat_json = orig
    check("空返回时写入 0 条", r["inserted"] == 0, str(r))
    con = db.connect(readonly=True)
    cur = con.execute("SELECT COUNT(*) AS n FROM observations WHERE status='current'").fetchone()["n"]
    con.close()
    check("旧观察仍然是 current（没被清空）", cur == 1, f"current={cur}")

    # 重跑相同情节（id 相同 → 被 INSERT OR IGNORE 吃掉）
    derive.llm.chat_json = lambda system, user: {
        "observations": [{"statement": "旧观察还在", "confidence": 0.8}]
    }
    try:
        r2 = derive.observe_episode(ep, apply=True)
    finally:
        derive.llm.chat_json = orig
    con = db.connect(readonly=True)
    cur2 = con.execute("SELECT COUNT(*) AS n FROM observations WHERE status='current'").fetchone()["n"]
    con.close()
    check("重复内容再次运行也不清空", cur2 == 1, f"current={cur2}")


def test_stage_no_time(tmp: Path):
    print("\n[4] stage 缺时间戳不回落成现在")
    _init(tmp)
    src = tmp / "old"
    rawdir = src / "data" / "00_对话原文"
    rawdir.mkdir(parents=True)
    # 新格式但缺生成时间，文件名带日期 → 应该用文件名日期
    (rawdir / "2026-07-01_test.md").write_text(
        "---\n对话ID: dsh-session-x-turn-1\n来源: deepseek-harness\nturn: 1\n---\n\n"
        "# 2026-07-01 · 测试\n\n## 用户\n\n你好\n\n## 助手\n\n在\n",
        encoding="utf-8",
    )
    # 完全无时间来源的 jsonl → 应跳过并计数
    cdir = src / "data" / "10_openclaw导入_原文"
    cdir.mkdir(parents=True)
    (cdir / "x.trajectory.jsonl").write_text(
        json.dumps({"type": "prompt.submitted", "data": {"prompt": "无时间的话"}}, ensure_ascii=False)
        + "\n"
        + json.dumps({"type": "model.completed", "data": {"assistantTexts": ["无时间的答"]}}, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )

    s = st.stage(source=src)
    entries = [
        json.loads(line)
        for line in (st.STAGE_DIR / "raw_entries.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    a_new = [e for e in entries if e["origin"] == "A_new"]
    check("缺时间但文件名有日期 → 用文件名日期", len(a_new) == 2, f"{len(a_new)} 条")
    if a_new:
        d = time.strftime("%Y-%m-%d", time.localtime(a_new[0]["produced_at"]))
        check("日期 = 2026-07-01", d == "2026-07-01", d)
    check("无时间来源被跳过并计数", s.get("skipped_no_time", 0) >= 1, str(s.get("skipped_no_time")))


def main() -> int:
    print("== bug 清单回归 ==")
    for fn in (test_redo, test_same_name_sessions, test_derive_empty, test_stage_no_time):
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
