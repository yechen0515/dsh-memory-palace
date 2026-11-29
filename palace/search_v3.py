"""v3 检索：卡片 + 维度路由。

和 v2 的区别：
- 检索单位是卡片（cards），不是四张表各扫一遍
- 先判层（时间/关键词/人物），只走相关的路，不做全量打分
- 关键词：2 字用 LIKE，3 字以上用 FTS5 trigram；卡片量小，LIKE 也够快
- 语义：只用候选集内的卡片向量（没向量时明说降级）

返回永远带 diag：走了哪些路、缺哪些路。
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Iterable

from . import config, db, people, redirects

# 中文分词：有 jieba 就用，没有退化成"按标点切"
try:  # pragma: no cover
    import jieba

    _HAS_JIEBA = True
except Exception:  # pragma: no cover
    _HAS_JIEBA = False

# 问句形状的词，不该拿去匹配
STOPWORDS = set(
    """的 了 吗 呢 啊 吧 呀 我 你 他 她 它 我们 你们 他们
为什么 什么 怎么 怎样 如何 哪些 哪个 几个 多久 多少 什么时候 哪里
是不是 有没有 能不能 会不会 可不可以 帮我 帮我看看 推算 一下
告诉 说说 讲讲 看看 现在 之前 之后 之间 发生 事情 那些 这些
和 与 跟 对 在 到 从 把 被 让 因为 所以 但是 然后 还有 一个 一些
已经 这个 那个 开始 可以 时候 多久了 我们俩 大概 样子 一起 大量
"""
    .split()
)


# ── 小工具 ────────────────────────────────────────────
# 停用字：用来把长句切成实义片段（"写东西"要留在同一段里）
STOPCHARS = "的了是我你他她们和与就对在到从把被让那些已经这个开始可以东西时候之间发生事情"


def _segments(q: str) -> list[str]:
    # 先洗掉标点空白，免得 n-gram 里混进 "，什" 这种
    q = re.sub(r"[^\u4e00-\u9fffa-zA-Z0-9]", "", q or "")
    parts = re.split(f"[{STOPCHARS}]+", q)
    return [p for p in parts if p]


def _ngrams(seg: str, lo: int = 2, hi: int = 3, limit: int = 4) -> list[str]:
    out: list[str] = []
    for n in range(hi, lo - 1, -1):
        for i in range(len(seg) - n + 1):
            out.append(seg[i:i + n])
            if len(out) >= limit:
                return out
    return out


def split_terms(q: str) -> list[str]:
    """把问句拆成实词：jieba 分词 + 停用词。

    不做 n-gram 兜底了——"昨晚为""晚为什"这种半截词在全文索引里到处撞，
    噪音比召回多。长句漏掉的组合交给语义路。
    """
    q = (q or "").strip()
    if not q:
        return []
    out: list[str] = []
    if _HAS_JIEBA:
        raw = list(jieba.cut_for_search(q))
    else:
        raw = re.split(r"[\s,，。、；;:：!！?？]+", q)
    for w in raw:
        w = (w or "").strip()
        if not w or w in STOPWORDS or len(w) < 2:
            continue
        if w not in out:
            out.append(w)
    return out[:12]


def parse_time_filter(q: str) -> tuple[str | None, str | None]:
    """从查询里识别时间词 → (start, end) YYYY-MM-DD。"""
    today = time.localtime()
    y, m, d = today.tm_year, today.tm_mon, today.tm_mday

    def fmt(yy, mm, dd):
        return f"{yy:04d}-{mm:02d}-{dd:02d}"

    def shift(days: int):
        t = time.localtime(time.time() + days * 86400)
        return fmt(t.tm_year, t.tm_mon, t.tm_mday)

    if "今天" in q or "今日" in q or "今晚" in q:
        return shift(0), shift(0)
    if "昨天" in q or "昨日" in q or "昨晚" in q:
        return shift(-1), shift(-1)
    if "前天" in q:
        return shift(-2), shift(-2)
    if "本周" in q or "这周" in q:
        start = time.localtime(time.time() - today.tm_wday * 86400)
        return fmt(start.tm_year, start.tm_mon, start.tm_mday), shift(0)
    if "上周" in q:
        start = time.localtime(time.time() - (today.tm_wday + 7) * 86400)
        end = time.localtime(time.time() - (today.tm_wday + 1) * 86400)
        return fmt(start.tm_year, start.tm_mon, start.tm_mday), fmt(end.tm_year, end.tm_mon, end.tm_mday)
    m1 = re.search(r"(\d{4})-(\d{2})-(\d{2})", q)
    if m1:
        return m1.group(0), m1.group(0)
    m2 = re.search(r"(\d{1,2})月(\d{1,2})[日号]", q)
    if m2:
        s = fmt(y, int(m2.group(1)), int(m2.group(2)))
        return s, s
    return None, None


_VEC_CACHE: dict = {}


def _vector_matrix(con):
    """进程内缓存：card_id 列表 + 归一化后的向量矩阵（numpy），一次矩阵乘算完。"""
    try:
        n = con.execute("SELECT COUNT(*) FROM embeddings WHERE kind='card'").fetchone()[0]
    except Exception:
        return [], None
    key = (str(config.DB), n)
    if key in _VEC_CACHE:
        return _VEC_CACHE[key]
    from . import embed

    ids: list[str] = []
    rows: list = []
    for r in con.execute("SELECT id, vec FROM embeddings WHERE kind='card' AND model=?", (embed.MODEL,)):
        ids.append(r["id"])
        rows.append(embed.from_blob(r["vec"]))
    mat = None
    if rows:
        try:
            import numpy as np

            mat = np.asarray(rows, dtype=np.float32)
            norms = np.linalg.norm(mat, axis=1, keepdims=True)
            mat = mat / (norms + 1e-9)
        except Exception:
            mat = None
    _VEC_CACHE.clear()
    _VEC_CACHE[key] = (ids, mat, rows if mat is None else None)
    return _VEC_CACHE[key]


def _day_bounds(from_s: str, to_s: str) -> tuple[int, int]:
    lo = int(time.mktime(time.strptime(from_s, "%Y-%m-%d")))
    hi = int(time.mktime(time.strptime(to_s, "%Y-%m-%d"))) + 86400
    return lo, hi


_ALIAS_CACHE: dict[str, str] | None = None


def load_aliases() -> dict[str, str]:
    """别名 → 规范名。数据在 data/people.json。"""
    global _ALIAS_CACHE
    if _ALIAS_CACHE is not None:
        return _ALIAS_CACHE
    mapping: dict[str, str] = {}
    try:
        data = json.loads((config.DATA / "people_aliases.json").read_text(encoding="utf-8"))
        for canon, aliases in data.items():
            for a in aliases:
                mapping[a] = canon
    except Exception:
        pass
    _ALIAS_CACHE = mapping
    return mapping


_TERM_CACHE: dict[str, list[str]] | None = None


def load_terms() -> dict[str, list[str]]:
    """概念同义词。data/terms.json，agent→智能体 这种。"""
    global _TERM_CACHE
    if _TERM_CACHE is not None:
        return _TERM_CACHE
    try:
        _TERM_CACHE = json.loads((config.DATA / "terms.json").read_text(encoding="utf-8"))
    except Exception:
        _TERM_CACHE = {}
    return _TERM_CACHE


def expand_aliases(q: str, terms: list[str]) -> list[str]:
    """问句里用了别名，就补上规范名一起查。"""
    extra: list[str] = []
    for alias, canon in load_aliases().items():
        if alias in q and canon not in terms and canon not in extra:
            extra.append(canon)
    return extra


def _load_card(con, cache: dict, cid: str):
    """按 id 取卡；被去重折掉的卡沿 dup_of 跳到继承人（见 palace/redirects.py）。

    候选里出现被折掉的卡很常见：FTS 和向量表都还留着它的行，链接也还挂在它身上。
    直接返回它，等于把"已经被更好的版本取代的说法"当真；跳过去才对。
    """
    target = redirects.resolve_or_self(con, cid)
    card = cache.get(target)
    if card is not None:
        return card
    row = con.execute("SELECT * FROM cards WHERE id=?", (target,)).fetchone()
    if row is None:
        return None
    card = _row_to_card(row)
    if target != cid:
        card["resolved_from"] = cid
        card["matched"].append("redirected")
    cache[target] = card
    return card


def _row_to_card(r) -> dict:
    d = dict(r)
    refs = json.loads(d["raw_ref"] or "[]")
    ref0 = refs[0] if refs else {}
    if ref0.get("raw_ref_confidence") is not None:
        trace_conf = float(ref0["raw_ref_confidence"])
    elif ref0.get("matched_by") == "strict-fingerprint":
        trace_conf = 0.7
    elif ref0.get("status") == "diary":
        trace_conf = 0.0
    elif ref0.get("file") or ref0.get("path"):
        trace_conf = 0.5  # 旧格式，轮次可能错位
    else:
        trace_conf = 0.0
    out = {
        "id": d["id"],
        "kind": d["kind"],
        "title": d["title"],
        "body": d["body"],
        "time": d["happened_from"],
        "time_str": time.strftime("%Y-%m-%d %H:%M", time.localtime(d["happened_from"])) if d["happened_from"] else "",
        "context": d["context_tag"],
        "tod": d["context_tod"],
        "participants": json.loads(d["participants"] or "[]"),
        "result": d["event_result"],
        "raw_ref": refs,
        "quote": (d.get("quote") if isinstance(d, dict) else None) or "",
          "trace_confidence": trace_conf,
        "source": d["source_type"],
        "confidence": d["confidence"],
        "importance": d["importance"],
        "strength": d.get("strength") if isinstance(d, dict) else None,
        "interpretation": d["interpretation"],
        "score": 0.0,
        "matched": [],
    }
    return out


def _fts_ids(con, term: str, limit: int = 300) -> set[str]:
    """3 字以上用 trigram FTS。词里有引号会被拼坏，直接放弃走 LIKE。"""
    if len(term) < 3 or not term.isprintable():
        return set()
    try:
        rows = con.execute(
            "SELECT rowid FROM cards_fts WHERE cards_fts MATCH ? LIMIT ?", (f'"{term}"', limit)
        ).fetchall()
        ids = {r[0] for r in rows}
        if not ids:
            return set()
        rows = con.execute(
            f"SELECT id FROM cards WHERE rowid IN ({','.join('?' * len(ids))}) AND status='current'",
            tuple(ids),
        ).fetchall()
        return {r[0] for r in rows}
    except Exception:
        return set()


# ── 主入口 ────────────────────────────────────────────
def search(query: str, *, limit: int = 8, fast: bool = False) -> dict:
    """检索。

    fast=True 时跳过语义路（不调远程 embedding），只走关键词/时间/人物/主题/边——
    给每轮对话前的自动预检索用：几十毫秒出结果，赶得上这一轮。
    """
    q = (query or "").strip()
    terms = split_terms(q)
    # ③b 停用词：这些词在库里到处都是，参与打分只会把无关卡片顶上来
    _STOP = {
        "上次", "那个", "这个", "这次", "那次", "问题", "解决", "办法", "怎么", "如何",
        "后来", "最后", "事情", "东西", "一下", "现在", "目前", "到底", "究竟", "能不能",
        "有没有", "是不是", "什么", "为什么", "哪个", "哪些", "然后", "而且", "关于",
    }
    _GENERIC = {
        "完全", "存在", "关键", "关键词", "东西", "方面", "情况", "时候", "可能", "应该",
        "需要", "觉得", "认为", "知道", "看到", "一般", "通常", "其实", "真的", "非常",
        "特别", "比较", "有点", "一些", "所有", "任何", "每个", "各种", "怎么样", "如何",
        "告诉", "帮", "搞", "弄", "做", "用", "要", "想", "能", "会", "说", "看",
    }
    _kept = [t for t in terms if t not in _STOP]
    if _kept:
        terms = _kept
    for extra in expand_aliases(q, terms):
        if extra not in terms:
            terms.append(extra)
    # 同义词扩展：只用来找，不当原词算满分；每个词最多扩 3 个
    ext: list[str] = []
    for t in terms:
        for w in load_terms().get(t, [])[:3]:
            if w not in terms and w not in ext:
                ext.append(w)
    date_from, date_to = parse_time_filter(q)
    diag = {
        "routes_used": [],
        "routes_degraded": [],
        "search_mode": "cards",
        "time_filter": [date_from, date_to] if date_from else None,
        "semantic_ready": False,
    }
    if not config.DB.exists():
        return {"query": q, "results": [], "diag": diag, "hint": "数据库不存在"}

    con = db.connect(readonly=True)
    cards: dict[str, dict] = {}
    try:
        # ① 时间路
        if date_from:
            lo, hi = _day_bounds(date_from, date_to)
            for r in con.execute(
                "SELECT * FROM cards WHERE status='current' AND happened_from>=? AND happened_from<? ORDER BY happened_from",
                (lo, hi),
            ):
                card = _row_to_card(r)
                card["score"] = 3.0
                card["matched"].append("time")
                cards[card["id"]] = card
            diag["routes_used"].append("time")

        # ② 关键词路：FTS 优先，短词/无命中用 LIKE
        if terms or ext:
            # ③ 词的稀有度（df）：太常见的词（问题/解决/上次）不该和专名同权
            _df_cache: dict[str, int] = {}

            def _idf_weight(t: str) -> float:
                df = _df_cache.get(t)
                if df is None:
                    try:
                        df = con.execute(
                            "SELECT COUNT(*) FROM cards_fts WHERE cards_fts MATCH ?", ('"' + t + '"',)
                        ).fetchone()[0]
                    except Exception:
                        df = 500
                    _df_cache[t] = df
                if df <= 0:
                    return 1.2
                return 0.2 + 0.8 * min(1.0, 200.0 / df)

            for t in terms + ext:
                weight = (2.0 if t in terms else 0.6) * _idf_weight(t)
                ids = _fts_ids(con, t)
                if ids:
                    for cid in ids:
                        card = _load_card(con, cards, cid)
                        if card is None:
                            continue
                        card["score"] += weight
                        if t not in _GENERIC:
                            card["_kw"] = card.get("_kw", 0.0) + weight
                        card["matched"].append("fts:" + t)
                else:
                    pat = f"%{t}%"
                    for r in con.execute(
                        """SELECT * FROM cards WHERE status='current'
                           AND (title LIKE ? OR body LIKE ? OR event_process LIKE ?
                                OR event_result LIKE ? OR event_cause LIKE ?)
                           LIMIT 400""",
                        (pat, pat, pat, pat, pat),
                    ):
                        card = cards.get(r["id"])
                        if card is None:
                            card = _row_to_card(r)
                            cards[card["id"]] = card
                        card["score"] += weight
                        if t not in _GENERIC:
                            card["_kw"] = card.get("_kw", 0.0) + weight
                        card["matched"].append("kw:" + t)
            if any(m.startswith(("fts:", "kw:")) for c in cards.values() for m in c["matched"]):
                diag["routes_used"].append("keyword")

        # ③ 人物路：查询点名了人，先收紧到参与者里有的卡
        person_hits = [p for p in people.person_names() if p in q]
        if person_hits:
            for card in cards.values():
                names = {x.get("who") for x in card["participants"]}
                if names & set(person_hits):
                    card["score"] += 1.0
                    card["matched"].append("person")
            diag["routes_used"].append("person")

        # ③d 档案卡直取：问身体/作息/项目/财务，直接端出对应档案
        PROFILE_TRIGGERS = {
            "身体档案": ["身体", "体重", "BMI", "体脂", "健康", "体检", "减脂", "膝盖", "内脏脂肪"],
            "作息档案": ["作息", "睡眠", "睡觉", "熬夜", "宵禁", "晚睡"],
            "项目档案": ["项目", "多久", "进度", "里程碑", "做到哪", "到哪了"],
            "财务档案": ["财务", "负债", "工资", "还款", "存款", "预算", "欠"],
        }
        for r in con.execute("SELECT * FROM cards WHERE kind='topic' AND title LIKE '%档案' AND status='current'"):
            triggers = PROFILE_TRIGGERS.get(r["title"], [])
            if any(t in q for t in triggers):
                card = cards.get(r["id"])
                if card is None:
                    card = _row_to_card(r)
                    cards[r["id"]] = card
                card["score"] += 7.0
                card["matched"].append("profile")
                if "profile" not in diag["routes_used"]:
                    diag["routes_used"].append("profile")

        # ③c 主题卡直取：问句里出现了主题名，直接把那张主题卡端出来
        topic_hit = False
        for r in con.execute("SELECT * FROM cards WHERE kind='topic' AND status='current'"):
            if r["title"] and r["title"] in q:
                card = cards.get(r["id"])
                if card is None:
                    card = _row_to_card(r)
                    cards[r["id"]] = card
                card["score"] += 6.0
                card["matched"].append("topic")
                topic_hit = True
        if topic_hit:
            diag["routes_used"].append("topic")

        # ③b 关系卡直取：问「你怎么看我 / 对我什么印象」这类，直接把对人的认识端出来
        if any(k in q for k in ("怎么看我", "对我", "我这个人", "什么印象", "怎样的人", "什么人", "认识我")):
            wanted = set(people.person_names())
            for r in con.execute("SELECT * FROM cards WHERE kind='relation' AND status='current'"):
                title = str(r["title"] or "")
                if wanted and not any(n and n in title for n in wanted):
                    continue
                card = cards.get(r["id"])
                if card is None:
                    card = _row_to_card(r)
                    cards[r["id"]] = card
                card["score"] += 6.0
                card["matched"].append("relation")
            diag["routes_used"].append("relation")

        # ④ 语义路：有候选就在候选里算，没有候选才全量取 top
        #    fast 模式跳过（见下），避免远程 embedding 的 4 秒延迟
        try:
            from . import embed

            if embed.ready() and not fast:
                qv = embed.embed_query(q)
                ids, mat, raw_rows = _vector_matrix(con)
                scored = []
                if mat is not None and ids:
                    try:
                        import numpy as np

                        qvec = np.asarray(qv, dtype=np.float32)
                        qvec = qvec / (np.linalg.norm(qvec) + 1e-9)
                        sims = mat @ qvec  # 一次矩阵乘
                        for i in np.argsort(-sims)[:30]:
                            cos = float(sims[i])
                            if cos >= 0.25:
                                scored.append((ids[int(i)], cos))
                    except Exception:
                        scored = []
                if not scored and raw_rows:
                    # 没有 numpy 时的回退
                    for cid, v in zip(ids, raw_rows):
                        cos = embed.cosine(qv, v)
                        if cos >= 0.25:
                            scored.append((cid, cos))
                scored.sort(key=lambda x: -x[1])
                if scored:
                    diag["routes_used"].append("semantic")
                    diag["semantic_ready"] = True
                    diag["search_mode"] = "hybrid"
                for cid, cos in scored[:20]:
                    card = _load_card(con, cards, cid)
                    if card is None:
                        continue
                    card["score"] += max(0.0, cos - 0.25) * 10
                    card["matched"].append(f"sem:{cos:.2f}")
        except Exception as e:
            diag["semantic_error"] = f"{type(e).__name__}: {e}"
        if not diag["semantic_ready"]:
            diag["routes_degraded"].append("semantic")
    finally:
        con.close()

    # ⑤ 排序：关键词分 + 多词命中奖励 + 分量 + 新鲜度
    now = time.time()
    for card in cards.values():
        kw_n = len(
            {
                m.split(":", 1)[1]
                for m in card["matched"]
                if m.startswith(("kw:", "fts:")) and m.split(":", 1)[1] in terms
            }
        )
        if kw_n >= 2:
            card["score"] += (kw_n - 1) * 1.5  # 多词同时命中，比单词命中更可信
        age_days = (now - (card["time"] or now)) / 86400
        fresh = max(0.0, 1.0 - age_days / 120.0) * 0.5
        card["score"] += (card["importance"] or 0.5) * 0.5 + (card.get("strength") or 0.5) * 0.6 + fresh
        if card.get("trace_confidence", 1) <= 0.0:
            card["score"] *= 0.7  # 无源卡降权：记忆还在，但说不出出处

    # ④ 分数归一化（PALACE_BLEND=1 时生效）
    import os as _os

    if _os.environ.get("PALACE_BLEND", "1") == "1":
        for c in cards.values():
            _sem = 0.0
            for m in c["matched"]:
                if m.startswith("sem:"):
                    try:
                        _sem = max(_sem, float(m.split(":", 1)[1]))
                    except Exception:
                        pass
            _kw = float(c.get("_kw") or 0.0)
            _prior = (c.get("importance") or 0.5) * 0.5 + (c.get("strength") or 0.5) * 0.6
            # 自适应权重：问句里有没有"专名"（英文/数字）决定关键词该占多重
            import re as _re_b

            _has_specific = bool(_re_b.search(r"[A-Za-z]{2,}|\d", q))
            _default = "0.45,0.45,0.10" if _has_specific else "0.85,0.05,0.10"
            _ws = _os.environ.get("PALACE_BLEND_WEIGHTS", _default).split(",")
            _w_sem, _w_kw, _w_pri = (float(x) for x in _ws[:3])
            _conf = (
                _w_sem * min(1.0, _sem / 0.80)
                + _w_kw * min(1.0, _kw / 3.0)
                + _w_pri * min(1.0, _prior / 1.5)
            )
            c["_blend"] = round(_conf, 4)
            c["score"] = _conf * 10.0

    # ④c RRF 融合（PALACE_BLEND=rrf）
    if _os.environ.get("PALACE_BLEND", "0") == "rrf" and cards:
        _list = list(cards.values())
        _add_rank = {c["id"]: i for i, c in enumerate(sorted(_list, key=lambda x: -x["score"]))}
        _sem_val = {}
        for c in _list:
            _s = 0.0
            for m in c["matched"]:
                if m.startswith("sem:"):
                    try:
                        _s = max(_s, float(m.split(":", 1)[1]))
                    except Exception:
                        pass
            _sem_val[c["id"]] = _s
        _sem_rank = {
            cid: i for i, cid in enumerate(sorted(_sem_val, key=lambda x: -_sem_val[x]))
        }
        for c in _list:
            c["_rrf"] = 1.0 / (20 + _add_rank[c["id"]]) + 1.0 / (20 + _sem_rank[c["id"]])
            c["score"] = c["_rrf"] * 1000

    # ① 相关性下限：关键词太弱、语义也不够近的，不硬留
    _kept = []
    for c in cards.values():
        _kw = float(c.get("_kw") or 0.0)
        _sem = 0.0
        for m in c["matched"]:
            if m.startswith("sem:"):
                try:
                    _sem = max(_sem, float(m.split(":", 1)[1]))
                except Exception:
                    pass
        # 时间路命中的卡没有关键词/语义分，但不该被相关性下限筛掉
        # （「本周都做了啥」这类问句全靠它）
        _is_time = any(m == "time" for m in c["matched"])
        if _is_time or _kw >= 1.0 or _sem >= 0.55:
            _kept.append(c)
    if not _kept and cards:
        diag["relevance_floor_dropped"] = len(cards)
    # ⑤b 时间路优先：问句带「本周/上周/昨天」这类词时，区间内的卡先出。
    # 区间内仍按分数排，同分按时间倒序。不这么做的后果实测过：问「本周都做了啥」，
    # 第一名是九月的婚礼请柬——「做/啥」这种高频词把旧卡顶了上去。
    if diag.get("time_filter"):
        _kept.sort(
            key=lambda c: (
                any(m == "time" for m in c["matched"]),
                round(c["score"], 3),
                c.get("time") or 0,
            ),
            reverse=True,
        )
        results = _kept[:limit]
    else:
        results = sorted(_kept, key=lambda c: c["score"], reverse=True)[:limit]

    # ⑥ 扩散：从最靠前的几条沿关联边跳一跳（只跳一跳）
    if results and results[0]["score"] > 0:
        try:
            con2 = db.connect(readonly=True)
            try:
                top = results[:3]
                top_ids = [c["id"] for c in top]
                marks = ",".join("?" * len(top_ids))
                edge_rows = con2.execute(
                    f"""SELECT from_id, to_id, kind, strength FROM card_links
                        WHERE from_id IN ({marks}) OR to_id IN ({marks})
                        ORDER BY strength DESC LIMIT 40""",
                    (*top_ids, *top_ids),
                ).fetchall()
                seen = {c["id"] for c in results}
                base = {c["id"]: c["score"] for c in top}
                added = 0
                for e in edge_rows:
                    a, b = e["from_id"], e["to_id"]
                    src, dst = (a, b) if a in base else (b, a)
                    if dst in seen or src not in base:
                        continue
                    target = redirects.resolve_or_self(con2, dst)
                    if target in seen:
                        continue
                    row = con2.execute("SELECT * FROM cards WHERE id=?", (target,)).fetchone()
                    if not row:
                        continue
                    card = _row_to_card(row)
                    card["score"] = max(0.3, base[src] * 0.5 * float(e["strength"] or 0.5))
                    card["matched"].append(f"linked:{e['kind']}")
                    card["linked_from"] = src
                    results.append(card)
                    seen.add(target)
                    added += 1
                    if added >= 6:
                        break
                if added:
                    diag["routes_used"].append("links")
            finally:
                con2.close()
        except Exception as e:
            diag["link_error"] = f"{type(e).__name__}: {e}"

    results = sorted(results, key=lambda c: c["score"], reverse=True)[: max(limit, 8)]
    diag["terms"] = terms + ext

    # ⑥b 回血：被命中的卡 strength +0.1、记命中时间（7 天内不再衰减）
    #     读路径默认不写库（检索不该改数据）；要回血就设 PALACE_TOUCH_HITS=1。
    if results and os.environ.get("PALACE_TOUCH_HITS", "0") == "1":
        try:
            w = db.connect()
            now2 = int(time.time())
            for c in results[:6]:
                w.execute(
                    "UPDATE cards SET hits=COALESCE(hits,0)+1, last_hit_at=?, "
                    "strength=MIN(1.0, COALESCE(strength,0.5)+0.1) WHERE id=?",
                    (now2, c["id"]),
                )
            w.commit()
            w.close()
        except Exception:
            pass

    # ⑦ 合成层（最小版）：时长、计数类问题，检索给不了答案，这里算
    computed: list[str] = []
    if any(w in q for w in ("多久", "多长时间", "到现在", "时间跨度", "多少天")):
        # 优先用 L3 卡（档案卡/主题卡）的起点；它们的时间就是被明确设定的起点
        l3_times = [c["time"] for c in results if c.get("time") and c["kind"] in ("topic", "relation")]
        ev_times = [c["time"] for c in results if c.get("time")]
        times = l3_times or ev_times
        if times:
            first = min(times)
            days = (now - first) / 86400
            basis = "L3 档案/主题卡起点" if l3_times else "最早相关事件卡"
            computed.append(
                f"以{basis}计：{time.strftime('%Y-%m-%d', time.localtime(first))}，距今 {days:.0f} 天（约 {days/30:.1f} 个月）"
            )
    if any(w in q for w in ("几个", "多少", "几次", "哪些")):
        kinds = {}
        for c in results:
            kinds[c["kind"]] = kinds.get(c["kind"], 0) + 1
        # 实体识别：从结果卡里抽系统/人的名字（名单在 data/people.json）
        names = tuple(people.ai_names())
        entities = set()
        for c in results[:12]:
            blob = (" ".join([c.get("title") or "", c.get("body") or "", c.get("interpretation") or ""])).lower()
            for n in names:
                if n.lower() in blob:
                    entities.add(n if n[0].isupper() or n[0].isascii() is False else n.lower())
        # 大小写归一：同一个系统只留一个
        merged = {}
        for e in entities:
            merged.setdefault(e.lower(), e)
        ent = "、".join(sorted(merged.values())) if merged else "未识别出具体实体"
        computed.append(
            f"检索到 {len(results)} 张卡（" + "、".join(f"{k} {v}" for k, v in kinds.items()) + f"）；提到的实体：{ent}。计数仍需人工确认。"
        )

    used = "/".join(diag["routes_used"]) or "无"
    missing = "/".join(diag["routes_degraded"]) or "无"
    hint = f"这轮走了 {used}；缺 {missing}" if results else "没找到；换个说法或指定日期"
    return {"query": q, "results": results, "diag": diag, "hint": hint, "computed": computed}
