"""常驻检索服务：stdin / stdout 一行一个 JSON。

为什么要有它：每次检索单独起 Python 进程要重新加载 jieba（1.66 秒）。
常驻进程加载一次，之后每个请求只要几十毫秒。

协议：
  请求  {"id": 1, "method": "search", "params": {"q": "...", "limit": 3, "fast": true}}
  响应  {"id": 1, "ok": true, "result": {...}}
        {"id": 1, "ok": false, "error": "..."}

方法：
  ping            健康检查 + 预热状态
  search          卡片检索（fast=true 跳过语义）
  brief           会话启动摘要
  health          库健康

启动：python -m palace.serve
"""

from __future__ import annotations

import json
import sys
import time

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))

from palace import config, db  # noqa: E402

_warm = {"jieba": False, "vectors": False}


def _warmup() -> None:
    """预热：分词器和向量矩阵各加载一次。"""
    try:
        from palace import search_v3

        search_v3.search("预热", limit=1, fast=True)
        _warm["jieba"] = True
    except Exception as e:  # pragma: no cover
        print(f"[serve] jieba 预热失败: {e}", file=sys.stderr)


def _method_ping(params: dict) -> dict:
    return {
        "ok": True,
        "warm": dict(_warm),
        "db": str(config.DB),
        "mode": config.db_mode(),
    }


def _method_search(params: dict) -> dict:
    from palace.search_v3 import search

    q = str(params.get("q") or "").strip()
    if not q:
        raise ValueError("q 不能为空")
    limit = int(params.get("limit") or 5)
    fast = bool(params.get("fast", True))
    t0 = time.time()
    r = search(q, limit=max(1, min(limit, 30)), fast=fast)
    r["elapsed_ms"] = round((time.time() - t0) * 1000, 1)
    return r


def _method_brief(params: dict) -> dict:
    """和 `palace.cli brief --json` 同源的摘要。"""
    from palace import people  # noqa: F401  （保持与 CLI 一致的行为）

    days = int(params.get("days") or 7)
    con = db.connect(readonly=True)
    try:
        now = int(time.time())
        since = now - days * 86400
        rows = con.execute(
            "SELECT title, interpretation, happened_from FROM cards "
            "WHERE kind='event' AND status='current' AND happened_from >= ? "
            "ORDER BY happened_from DESC LIMIT 30",
            (since,),
        ).fetchall()
        rels = con.execute(
            "SELECT title, interpretation FROM cards WHERE kind='relation' AND status='current' LIMIT 6"
        ).fetchall()
        notes = con.execute(
            "SELECT date, body, open_loops FROM day_notes ORDER BY date DESC LIMIT 3"
        ).fetchall()
        total = con.execute("SELECT COUNT(*) FROM cards WHERE status='current'").fetchone()[0]
        today = con.execute("SELECT COUNT(*) FROM cards WHERE created_at >= ?", (now - 86400,)).fetchone()[0]
    finally:
        con.close()
    return {
        "ok": True,
        "generated_at": now,
        "days": days,
        "cards_total": total,
        "added_last_24h": today,
        "recent_events": [
            {
                "title": r["title"],
                "interpretation": (r["interpretation"] or "")[:200],
                "time": time.strftime("%Y-%m-%d %H:%M", time.localtime(r["happened_from"])) if r["happened_from"] else "",
            }
            for r in rows
        ],
        "relations": [{"title": r["title"], "interpretation": (r["interpretation"] or "")[:200]} for r in rels],
        "day_notes": [
            {"date": n["date"], "open_loops": n["open_loops"] or "", "body": (n["body"] or "")[:300]} for n in notes
        ],
    }


def _method_health(params: dict) -> dict:
    from palace import health

    r = health.run_health(write=False)
    return {"ok": r["ok"], "checks": [{"name": c["name"], "ok": c["ok"], "detail": c["detail"]} for c in r["checks"]]}


def _method_raw(params: dict) -> dict:
    """在「最近尚未精炼」的原始对话里搜。

    只扫最近 days 天的文件（默认 3 天）：更早的对话已经加工成卡片了，
    从原料再捞一遍是重复且慢（全库 310 文件要 390ms，最近 3 天只要 ~30ms）。
    """
    import datetime
    import re

    q = str(params.get("q") or "").strip()
    if not q:
        raise ValueError("q 不能为空")
    limit = int(params.get("limit") or 3)
    days = int(params.get("days") or 3)
    cutoff = (datetime.datetime.now() - datetime.timedelta(days=days)).strftime("%Y-%m-%d")
    # 拆词：整句在原文里通常不存在，必须用关键词（「数位屏那件事怎么定的」拆出「数位屏」）
    stop = {
        "什么", "怎么", "为什么", "哪个", "那些", "这个", "那个", "我们", "你们", "他们",
        "最后", "还是", "已经", "可以", "一下", "时候", "事情", "发生", "说说", "看看",
        "怎样", "如何", "是不是", "有没有", "怎么定", "定了",
    }
    try:
        import jieba

        terms = [w.strip() for w in jieba.cut(q) if len(w.strip()) >= 2]
    except Exception:
        terms = [p for p in re.split(r"[\s，。？！、,.?!；;：:]+", q) if len(p) >= 2]
    terms = [t for t in dict.fromkeys(terms) if t not in stop][:8] or [q]
    hits = []
    t0 = time.time()
    scanned = 0
    from palace import raw as rawmod

    for f in sorted(rawmod.list_pending(), reverse=True):
        # 文件名形如 2026-11-22_xxx.md，日期在前 10 位
        date_part = f.name[:10]
        if date_part < cutoff:
            continue
        scanned += 1
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lines = text.splitlines()
        best = None
        best_score = 0
        for i, ln in enumerate(lines):
            score = sum(1 for t in terms if t in ln)
            if score > best_score:
                best_score = score
                best = i
        if best is None:
            continue
        snippet = " ".join(lines[max(0, best - 1) : best + 2])
        snippet = re.sub(r"<!--.*?-->", "", snippet)
        snippet = re.sub(r"^#+\s*", "", snippet.strip())
        snippet = re.sub(r"\s+", " ", snippet).strip()
        hits.append({"file": f.name, "snippet": snippet[:220], "date": date_part, "score": best_score})
        if len(hits) >= limit:
            break
    return {
        "ok": True,
        "q": q,
        "hits": hits,
        "scanned_files": scanned,
        "days": days,
        "elapsed_ms": round((time.time() - t0) * 1000, 1),
    }


def _method_recall(params: dict) -> dict:
    """卡片 + 原料一起查，且过滤掉「只命中泛词」的不相关卡片。"""
    t0 = time.time()
    q = str(params.get("q") or "").strip()
    if not q:
        raise ValueError("q 不能为空")
    limit = int(params.get("limit") or 3)

    # 只靠这些词命中的卡片一律当噪音（它们几乎出现在每句话里）
    GENERIC = {
        "那件", "那件事", "那些事", "这件事", "这些事", "一件事", "什么事情", "发生什么",
        "最后", "还是", "我们", "你们", "他们", "什么", "怎么", "这个", "那个", "时候",
        "已经", "可以", "一下", "事情", "发生", "怎么定", "定了", "怎样", "如何", "是不是",
        "有没有", "现在", "今天", "昨天", "刚才", "之前", "然后", "因为", "的", "？", "。",
        " ", "啊", "呢", "吧", "吗", "测试", "试一下", "看看", "查一下", "在吗", "继续",
        "好的", "收到", "谢谢", "开始", "做完", "干嘛", "话说", "对了", "那个事",
    }

    # 主词：查询里最长的几个实词。卡片必须命中其中之一，否则是噪音。
    try:
        import jieba

        all_terms = [w.strip() for w in jieba.cut(q) if len(w.strip()) >= 2]
    except Exception:
        all_terms = [p for p in re.split(r"[\s，。？！、,.?!；;：:]+", q) if len(p) >= 2]
    main_terms = sorted([t for t in dict.fromkeys(all_terms) if t not in GENERIC], key=len, reverse=True)[:3]

    # 泛问不注入：查询里没有具体名词（拆完只剩泛词），检索只会给噪音
    if not main_terms:
        return {
            "ok": True,
            "q": q,
            "cards": [],
            "raw": [],
            "skipped": "query-too-generic",
            "elapsed_ms": round((time.time() - t0) * 1000, 1),
        }
    if not main_terms:
        main_terms = [t for t in dict.fromkeys(all_terms) if t not in GENERIC][:3] or [q]

    def relevant(card: dict) -> bool:
        """命中主词才算相关；只命中泛词/边的，一律当噪音。"""
        for m in card.get("matched") or []:
            if m.startswith("kw:") or m.startswith("fts:"):
                term = m.split(":", 1)[1]
                if term in main_terms:
                    return True
                # 主词被包含在命中词里也算（如主词「数位屏」命中「数位屏」）
                if any(len(mt) >= 3 and mt in term for mt in main_terms):
                    return True
            elif m.startswith("sem:"):
                try:
                    if float(m[4:]) >= 0.55:
                        return True
                except ValueError:
                    pass
        return False

    cards = []
    cards_v3 = []
    dropped = 0
    try:
        r = _method_search({"q": q, "limit": limit * 3, "fast": bool(params.get("fast", True))})
        # 2026-11-25：把过滤前的 v3 候选也带出去，给 MCP 合并用（评测显示过滤会误杀正确答案）
        for x in r.get("results", []):
            cards_v3.append(
                {
                    "title": x.get("title"),
                    "time": (x.get("time_str") or "")[:10],
                    "kind": x.get("kind"),
                    "score": x.get("score"),
                    "body": (x.get("body") or "")[:160],
                }
            )
        for x in r.get("results", []):
            if not relevant(x):
                dropped += 1
                continue
            cards.append(
                {
                    "title": x.get("title"),
                    "time": (x.get("time_str") or "")[:10],
                    "why": (x.get("interpretation") or x.get("body") or "")[:140],
                    "kind": x.get("kind"),
                }
            )
            if len(cards) >= limit:
                break
    except Exception:
        cards = []

    raw_hits = []
    try:
        rr = _method_raw({"q": q, "limit": int(params.get("rawLimit") or 2)})
        raw_hits = [
            {"file": h.get("file"), "snippet": (h.get("snippet") or "")[:220]} for h in rr.get("hits", [])
        ]
    except Exception:
        raw_hits = []

    return {
        "ok": True,
        "q": q,
        "cards": cards,
        "cards_v3": cards_v3[: limit * 3],
        "raw": raw_hits,
        "dropped_noise": dropped,
        "elapsed_ms": round((time.time() - t0) * 1000, 1),
    }


METHODS = {
    "ping": _method_ping,
    "search": _method_search,
    "brief": _method_brief,
    "health": _method_health,
    "raw": _method_raw,
    "recall": _method_recall,
}


def main() -> int:
    _warmup()
    print(
        f"[serve] 就绪 · 库 {config.DB} · 模式 {config.db_mode()} · 预热 {_warm}",
        file=sys.stderr,
    )
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            print(json.dumps({"ok": False, "error": "JSON 解析失败"}), flush=True)
            continue
        rid = req.get("id")
        method = req.get("method")
        params = req.get("params") or {}
        fn = METHODS.get(method)
        if fn is None:
            print(json.dumps({"id": rid, "ok": False, "error": f"未知方法 {method}"}, ensure_ascii=False), flush=True)
            continue
        t0 = time.time()
        try:
            result = fn(params)
            out = {"id": rid, "ok": True, "result": result, "ms": round((time.time() - t0) * 1000, 1)}
        except Exception as e:
            out = {"id": rid, "ok": False, "error": f"{type(e).__name__}: {e}"}
        print(json.dumps(out, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
