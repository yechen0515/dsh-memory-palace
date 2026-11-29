"""情节切分：原料 → 情节（按事件，起因-经过-结果）。

一期用确定性规则（不调 LLM）：
  - 相邻两条间隔超过 45 分钟 → 切开
  - 单段超过 20 轮 → 切开
  - 切分规则有版本号，规则变了就生成新版本，旧版标 superseded（D03）
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

from . import config, db, raw

GAP_SECONDS = 45 * 60
MAX_TURNS = 20
RULE_VERSION = 1

MARKERS = ("重要", "记住", "必须", "铁则", "决定", "定了", "不要", "一定")


def _episode_id(session_id: str, start: int, end: int, version: int) -> str:
    key = f"{session_id}|{start}|{end}|v{version}".encode("utf-8")
    return "ep_" + hashlib.sha1(key).hexdigest()[:16]


def _topic(entries: list[raw.Entry], session_name: str) -> str:
    for e in entries:
        if e.speaker == "user" and e.content.strip():
            first = re.split(r"[。！？\n]", e.content.strip())[0].strip()
            if first:
                return first[:24]
    return f"{session_name}（无用户发言）"


def _summary(entries: list[raw.Entry]) -> str:
    users = [e.content.strip() for e in entries if e.speaker == "user" and e.content.strip()]
    if not users:
        return ""
    first = users[0].replace("\n", " ")[:90]
    if len(users) > 1:
        last = users[-1].replace("\n", " ")[:60]
        if last != first:
            return f"{first} …… 最后说到：{last}"
    return first


def _outcome(entries: list[raw.Entry]) -> str:
    for e in reversed(entries):
        if e.speaker == "assistant" and e.content.strip():
            return e.content.strip().replace("\n", " ")[:120]
    return ""


def _open_questions(entries: list[raw.Entry]) -> str:
    for e in reversed(entries):
        for line in reversed([l.strip() for l in e.content.splitlines() if l.strip()]):
            if line.endswith(("？", "?")):
                return line[:80]
    return ""


def _weight(entries: list[raw.Entry]) -> float:
    w = 0.5
    text = "\n".join(e.content for e in entries)
    if any(m in text for m in MARKERS):
        w += 0.15
    if len(entries) >= 6:
        w += 0.1
    return round(min(w, 0.95), 2)


def group_entries(entries: list[raw.Entry]) -> list[list[raw.Entry]]:
    """按时间间隔与长度分组。"""
    groups: list[list[raw.Entry]] = []
    cur: list[raw.Entry] = []
    for e in entries:
        if cur:
            gap = e.produced_at - cur[-1].produced_at
            if gap > GAP_SECONDS or len(cur) >= MAX_TURNS:
                groups.append(cur)
                cur = []
        cur.append(e)
    if cur:
        groups.append(cur)
    return groups


def _session_from_file(path: Path) -> tuple[str, str]:
    text = path.read_text(encoding="utf-8")
    m = re.search(r"- 会话：(\S+) · (.+)", text)
    if m:
        return m.group(1), m.group(2).strip()
    return path.stem.split("_")[0], path.stem


def slice_file(path: Path, *, version: int = RULE_VERSION, redo: bool = False) -> dict:
    """切一个原料文件，写入 episodes。幂等。"""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(path)

    store = raw.RawStore()
    entries = store.entries(path)
    # 去重：原料可能因重复采集/重复导入出现同一 sha 的条目，只保留第一次
    if entries:
        seen_sha = set()
        uniq = []
        for e in entries:
            if e.sha in seen_sha:
                continue
            seen_sha.add(e.sha)
            uniq.append(e)
        # 排序：按产生时间、再按 turn，保证切段时 turn 单调递增（旧数据有乱序）
        entries = sorted(uniq, key=lambda e: (e.produced_at, e.turn))
    if not entries:
        return {"file": path.name, "created": 0, "skipped": 0, "groups": 0}

    session_id, session_name = _session_from_file(path)
    date_str = path.name.split("_")[0]
    now = int(time.time())

    groups = group_entries(entries)
    created = skipped = 0
    con = db.connect()
    try:
        # 确保会话存在（原料可能先于会话表建立）
        con.execute(
            "INSERT OR IGNORE INTO sessions(id,name,first_at,last_at,turn_count,created_at) VALUES (?,?,?,?,?,?)",
            (session_id, session_name, entries[0].produced_at, entries[-1].produced_at, len(entries), now),
        )
        for g in groups:
            # 旧数据 turn 可能乱序：用段内 min/max，避免出现 end < start 的坏段
            start, end = min(e.turn for e in g), max(e.turn for e in g)
            exists = con.execute(
                "SELECT id FROM episodes WHERE session_id=? AND start_turn=? AND end_turn=? AND version=?",
                (session_id, start, end, version),
            ).fetchone()
            if exists and not redo:
                skipped += 1
                continue

            # redo：版本号自增（UNIQUE 含 version，同号再插会冲突）
            if redo:
                maxv = con.execute(
                    "SELECT MAX(version) AS v FROM episodes WHERE session_id=? AND start_turn=? AND end_turn=?",
                    (session_id, start, end),
                ).fetchone()["v"]
                target_version = max(int(maxv or 0), version) + 1
            else:
                target_version = version

            eid = _episode_id(session_id, start, end, target_version)

            # 新版本落库前，把同区间更旧的版本标 superseded（D03：只增不删）
            con.execute(
                "UPDATE episodes SET status='superseded', valid_to=? "
                "WHERE session_id=? AND start_turn=? AND end_turn=? AND version<? AND status='current'",
                (now, session_id, start, end, target_version),
            )

            con.execute(
                """INSERT INTO episodes(
                     id,session_id,date,start_turn,end_turn,started_at,ended_at,
                     topic,summary,outcome,open_questions,weight,version,status,
                     raw_ranges,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'current',?,?)""",
                (
                    eid, session_id, date_str, start, end,
                    g[0].produced_at, g[-1].produced_at,
                    _topic(g, session_name), _summary(g), _outcome(g), _open_questions(g),
                    _weight(g), target_version,
                    json.dumps([{"path": path.name, "start_turn": start, "end_turn": end}], ensure_ascii=False),
                    now,
                ),
            )
            created += 1
        con.commit()
    finally:
        con.close()

    # 向量不在这里算：切分是纯本地操作，嵌入统一走 `palace embed`（批量、可重跑）
    return {"file": path.name, "created": created, "skipped": skipped, "groups": len(groups)}


def slice_all(
    *, version: int = RULE_VERSION, redo: bool = False, limit: int = 100000, include_refined: bool = False
) -> dict:
    """切片。

    默认只切 pending（当天的）；include_refined=True 时把 refined 里的历史文件也过一遍
    —— 换切片规则做迁移时才需要，日常不要开（会把历史全重切一遍）。
    """
    store = raw.RawStore()
    files = list(store.list_files())
    if include_refined:
        hist = Path(config.RAW_REFINED).glob("*.md") if hasattr(config, "RAW_REFINED") else []
        have = {str(f) for f in files}
        files += [f for f in hist if str(f) not in have]
    files = files[:limit]
    total = {"files": 0, "created": 0, "skipped": 0}
    for f in files:
        r = slice_file(f, version=version, redo=redo)
        total["files"] += 1
        total["created"] += r["created"]
        total["skipped"] += r["skipped"]
    return total


def list_episodes(limit: int = 50) -> list[dict]:
    if not config.DB.exists():
        return []
    con = db.connect(readonly=True)
    try:
        rows = con.execute(
            """SELECT id, session_id, date, start_turn, end_turn, started_at, ended_at,
                      topic, summary, outcome, open_questions, weight, version, status,
                      raw_ranges
               FROM episodes WHERE status='current'
               ORDER BY started_at DESC LIMIT ?""",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        con.close()

