"""合并重定向：去重时被折掉的卡，指向它的“继承人”。

库里的做法：卡片去重不删卡，把被并掉的标 `status='superseded'` 并记 `dup_of=留存卡`。
检索按 id 取卡时可能恰好取到那张被折掉的——它已经不是现在的说法了。这里沿 `dup_of`
往上跳，找到最终还活着的卡。

纪律：
- 最多跳 `MAX_HOPS` 跳。实测本库最长链 8 跳（1 跳 1603 条、2 跳 560、…、8 跳 2 条），
  所以上限给到 10：既兜住真实数据，又不会在异常数据上跑飞
- 遇到环立刻停（理论上不该有，但不靠运气）
- 链尽头是 archived 就算「已退役」，是 superseded 而没指针就算「断链」——
  这两种都返回 None，但体检时要分开报，否则“退役”会被误当成故障
"""

from __future__ import annotations

import sqlite3

MAX_HOPS = 10


def _walk(con: sqlite3.Connection, card_id: str, max_hops: int = MAX_HOPS) -> tuple[str, str | None]:
    """沿 dup_of 走到头，返回 (结局, 卡片id)。

    结局：current / retired / stale / broken / cycle / too_long
    """
    if not card_id:
        return ("broken", None)
    seen = {card_id}
    cur_id = card_id
    for _ in range(max_hops):
        row = con.execute("SELECT status, dup_of FROM cards WHERE id=?", (cur_id,)).fetchone()
        if row is None:
            return ("broken", None)
        status = row["status"] if isinstance(row, sqlite3.Row) else row[0]
        nxt = row["dup_of"] if isinstance(row, sqlite3.Row) else row[1]
        if not nxt:
            if status == "current":
                return ("current", cur_id)
            if status == "archived":
                return ("retired", None)
            return ("stale", cur_id)
        if nxt in seen:
            return ("cycle", None)
        seen.add(nxt)
        cur_id = nxt
    return ("too_long", None)


def resolve(con: sqlite3.Connection, card_id: str | None, *, max_hops: int = MAX_HOPS) -> str | None:
    """返回这张卡最终应该被当成哪张卡；只有走到现行卡才算数，否则 None。"""
    kind, cid = _walk(con, card_id or "", max_hops)
    return cid if kind == "current" else None


def resolve_or_self(con: sqlite3.Connection, card_id: str) -> str:
    """解析失败也返回原 id（读路径用：宁可拿到旧卡，也不要突然少一条结果）。"""
    return resolve(con, card_id) or card_id


def load_card(con: sqlite3.Connection, card_id: str) -> sqlite3.Row | None:
    """按 id 取卡，自动沿 dup_of 跳到现行卡。"""
    target = resolve_or_self(con, card_id)
    row = con.execute("SELECT * FROM cards WHERE id=?", (target,)).fetchone()
    if row is None and target != card_id:
        row = con.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
    return row


def stats(con: sqlite3.Connection) -> dict:
    """体检：多少重定向、链多深、多少走到现行卡、多少已退役、多少是真断的。"""
    total = con.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
    dup = con.execute("SELECT COUNT(*) FROM cards WHERE dup_of IS NOT NULL").fetchone()[0]
    dangling = con.execute(
        "SELECT COUNT(*) FROM cards a WHERE a.dup_of IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM cards b WHERE b.id=a.dup_of)"
    ).fetchone()[0]
    chains = con.execute(
        "SELECT COUNT(*) FROM cards a JOIN cards b ON b.id=a.dup_of "
        "WHERE a.dup_of IS NOT NULL AND b.dup_of IS NOT NULL"
    ).fetchone()[0]
    counts = {"current": 0, "retired": 0, "stale": 0, "broken": 0, "cycle": 0, "too_long": 0}
    for r in con.execute("SELECT id FROM cards WHERE dup_of IS NOT NULL"):
        kind, _cid = _walk(con, r[0])
        counts[kind] = counts.get(kind, 0) + 1
    return {
        "cards": total,
        "redirects": dup,
        "chains": chains,
        "dangling": dangling,
        "to_current": counts["current"],
        "retired": counts["retired"],
        "stale": counts["stale"],
        "broken": counts["broken"],
        "cycle": counts["cycle"],
        "too_long": counts["too_long"],
    }
