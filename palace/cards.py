"""成卡：情节（粗段）→ 事件切分 → 三道闸 → 写 cards(kind='event')。

这是整条流水线里唯一"无中生有"的一步：没有它，库里只有原文和观察，永远没有卡片。

用法：
    python -m palace.cli cards                # 预览（dry-run，不写库）
    python -m palace.cli cards --apply        # 真写
    python -m palace.cli cards --apply --limit 20   # 只跑 20 个情节
    python -m palace.cli cards --apply --all  # 忽略进度，从头算（会重复花钱，慎用）

进度按 owner 存 `PALACE_HOME/dist/`，跑过的情节不会再花一次钱。
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import Counter

from . import config, db, llm
from . import eventcut, eventfilter


def progress_path():
    """进度文件：按 owner 分开（多个库共用一份会互相覆盖）。

    兼容老部署：如果 dist/ 下已经有一份不带 owner 后缀的进度文件，
    就沿用它，避免已跑完的情节被重跑一遍——那是真金白银。
    """
    dist = config.HOME / "dist"
    per_owner = dist / f"rebuild-v4-progress-{config.OWNER}.json"
    legacy = dist / "rebuild-v4-progress.json"
    if not per_owner.exists() and legacy.exists():
        return legacy
    return per_owner


def load_progress() -> set[str]:
    try:
        data = json.loads(progress_path().read_text(encoding="utf-8"))
        return set(data.get("done") or [])
    except (OSError, ValueError):
        return set()


def save_progress(done: set[str]) -> None:
    try:
        p = progress_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps({"done": sorted(done), "at": int(time.time())}, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError:
        pass


def make_card(ep: dict, event: dict, verdict: dict) -> dict:
    """把一个"过了三道闸"的事件变成 cards 行。"""
    first = event["entries"][0]
    last = event["entries"][-1]
    try:
        first_range = json.loads(ep["raw_ranges"])[0] if ep.get("raw_ranges") else {}
    except (ValueError, TypeError, IndexError):
        first_range = {}
    raw_ranges = [
        {
            "path": first_range.get("path") or "",
            "start_turn": event["start"],
            "end_turn": event["end"],
        }
    ]
    now = int(time.time())
    name = str(verdict.get("event_name") or event["name"])[:80]
    quote = str(verdict.get("quote") or "")[:500]
    body = " ".join((e.content or "").strip().replace("\n", " ")[:120] for e in event["entries"][:3])
    dedupe_key = hashlib.sha256(f"{ep['id']}|{name}|{quote}".encode("utf-8")).hexdigest()[:32]
    return {
        "id": "ev_" + hashlib.sha256(dedupe_key.encode("utf-8")).hexdigest()[:16],
        "kind": "event",
        "title": name,
        "body": body[:500],
        "quote": quote,
        "status": "current",
        "version": 1,
        "happened_from": first.produced_at,
        "happened_to": last.produced_at,
        "raw_ref": json.dumps(raw_ranges, ensure_ascii=False),
        "confidence": float(verdict.get("confidence") or 0.5),
        "interpretation": str(verdict.get("reason") or "")[:300],
        "importance": float(verdict.get("confidence") or 0.5),
        "strength": 0.5,
        "dedupe_key": dedupe_key,
        "created_at": now,
        "updated_at": now,
        "created_by": "cards",
        "source_type": "firsthand",
    }


def _write(cards: list[dict]) -> int:
    """写卡片。返回真正写进去的条数（重复的 id 会被忽略）。"""
    if not cards:
        return 0
    written = 0
    con = db.connect()
    try:
        cols = ",".join(cards[0].keys())
        ph = ",".join("?" * len(cards[0]))
        for c in cards:
            try:
                cur = con.execute(f"INSERT OR IGNORE INTO cards({cols}) VALUES ({ph})", tuple(c.values()))
                written += cur.rowcount
            except Exception as e:  # noqa: BLE001
                print(f"   写卡失败 {c['id']}: {e}")
        con.commit()
    finally:
        con.close()
    return written


def run(*, apply: bool = False, limit: int = 0, ignore_progress: bool = False) -> int:
    if not llm.has_key():
        print("没有 LLM key：成卡要调模型判事件边界和三条闸。")
        print(f"  放一个 key 到 {config.DATA / 'llm_key.txt'}（或设 PALACE_LLM_KEY）再跑。")
        return 2

    con = db.connect(readonly=True)
    try:
        rows = con.execute(
            "SELECT * FROM episodes WHERE status='current' ORDER BY date, start_turn"
        ).fetchall()
    finally:
        con.close()

    done = set() if ignore_progress else load_progress()
    todo = [dict(r) for r in rows if dict(r)["id"] not in done]
    if limit:
        todo = todo[:limit]

    print(f"情节 {len(rows)} 个，已完成 {len(done)} 个，本轮处理 {len(todo)} 个")
    if not todo:
        print("没有要处理的（新原料会先被切片成情节，再进这里）")
        return 0

    stats = Counter()
    t0 = time.time()
    buffer: list[dict] = []
    written = 0

    for ep in todo:
        entries = eventcut.load_episode_entries(ep)
        if not entries:
            stats["无原文"] += 1
            done.add(ep["id"])
            continue
        events = eventcut.cut_events(entries)
        stats["事件"] += len(events)
        for ev in events:
            res = eventfilter.judge(ev)
            if not res.get("worthy"):
                stats["不成卡"] += 1
                continue
            if not eventfilter.check_quote(str(res.get("quote") or ""), ev):
                stats["引文未匹配"] += 1
            buffer.append(make_card(ep, ev, res))
            if len(buffer) >= 50:
                if apply:
                    written += _write(buffer)
                stats["成卡"] += len(buffer)
                buffer.clear()
        done.add(ep["id"])
        stats["已处理情节"] += 1

        if stats["已处理情节"] % 20 == 0:
            if apply:
                save_progress(done)
            elapsed = time.time() - t0
            speed = stats["已处理情节"] / max(1e-6, elapsed)
            print(
                f"  进度 {stats['已处理情节']}/{len(todo)} | 事件 {stats['事件']} | "
                f"成卡 {stats['成卡']} | {speed * 60:.1f} 情节/分"
            )

    if buffer:
        if apply:
            written += _write(buffer)
        stats["成卡"] += len(buffer)

    if apply:
        save_progress(done)

    print("\n=== 完成 ===")
    print(f"  处理情节: {stats['已处理情节']}")
    print(f"  事件: {stats['事件']}")
    print(f"  成卡: {stats['成卡']}")
    if written:
        print(f"  实际写入: {written}（重复 id 会被忽略）")
    if stats["引文未匹配"]:
        print(f"  引文未在原文中匹配: {stats['引文未匹配']}（LLM 引文可能不准，已按原样记录）")
    if stats["无原文"]:
        print(f"  无原文跳过: {stats['无原文']}")
    print(f"  耗时: {(time.time() - t0) / 60:.1f} 分钟")
    if not apply:
        print("  （dry-run，未写库；加 --apply 真写）")
    return 0
