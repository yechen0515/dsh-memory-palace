"""旧数据 stage：把旧格式转成待导入的 JSONL，不碰主库。

产物（都在 import/stage/）：
  raw_entries.jsonl   —— 要写进原料的对话条目
  episodes.jsonl      —— 要入库的情节
  observations.jsonl  —— 要入库的观察
  stats.json / report.md

每条带 key（幂等键），供后续 commit 去重。
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime
from pathlib import Path

from . import config, importer as imp

STAGE_DIR = config.IMPORT / "stage"

NEW_SECTION = re.compile(r"^##\s+(用户|助手|系统|user|assistant|system)\s*$")
REFINED_TITLE = re.compile(r"^#\s+(\d{4}-\d{2}-\d{2})\s*·\s*(.+)$")
CARD_SPLIT = re.compile(r"^###\s*卡片\s*(\d+)[:：]\s*(.+)$", re.M)


def _epoch_iso(s: str) -> int | None:
    s = (s or "").strip()
    if not s:
        return None
    try:
        return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def _key(*parts) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:16]


def _date_from_name(path: Path) -> str:
    m = re.search(r"(\d{4}-\d{2}-\d{2})", path.name)
    return m.group(1) if m else ""


def _fallback_ts(path: Path) -> int | None:
    """解析不出时间时，用文件名里的日期（正午），绝不回落成"现在"。"""
    d = _date_from_name(path)
    return _epoch_iso(d + "T12:00:00+08:00") if d else None


# ── 解析器 ────────────────────────────────────────────
def parse_old_raw(text: str) -> list[dict]:
    """旧格式：### <epoch> [user|assistant]"""
    out: list[dict] = []
    cur = None
    for line in text.splitlines():
        m = imp.RAW_HEADER.match(line.strip())
        if m:
            if cur and cur["content"].strip():
                out.append(cur)
            cur = {"produced_at": int(float(m.group(1))), "speaker": m.group(2), "content": ""}
        elif cur is not None:
            cur["content"] += line + "\n"
    if cur and cur["content"].strip():
        out.append(cur)
    for o in out:
        o["content"] = o["content"].strip()
    return out


def parse_new_raw(text: str) -> dict:
    """新格式（DSH bridge）：frontmatter + ## 用户 / ## 助手"""
    fm: dict[str, str] = {}
    body = text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end > 0:
            for line in text[3:end].splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    fm[k.strip()] = v.strip()
            body = text[end + 4 :]
    entries: list[dict] = []
    cur_speaker = None
    buf: list[str] = []
    for line in body.splitlines():
        m = NEW_SECTION.match(line.strip())
        if m:
            if cur_speaker and "".join(buf).strip():
                entries.append({"speaker": cur_speaker, "content": "\n".join(buf).strip()})
            cur_speaker = {"用户": "user", "助手": "assistant", "系统": "system"}.get(
                m.group(1), m.group(1)
            )
            buf = []
        elif cur_speaker is not None:
            buf.append(line)
    if cur_speaker and "".join(buf).strip():
        entries.append({"speaker": cur_speaker, "content": "\n".join(buf).strip()})
    conv = fm.get("对话ID", "")
    session_id = re.sub(r"-turn-\d+$", "", conv) or _key(text)
    return {
        "session_id": session_id,
        "turn": int(fm.get("turn") or 0),
        "produced_at": _epoch_iso(fm.get("生成时间", "")),
        "entries": [e for e in entries if e["content"]],
    }


def parse_refined(text: str) -> dict:
    """精炼产物：frontmatter + L2 + L3 卡片"""
    fm: dict[str, str] = {}
    body = text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end > 0:
            for line in text[3:end].splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    fm[k.strip()] = v.strip()
            body = text[end + 4 :]

    date = title = ""
    m = REFINED_TITLE.search(body)
    if m:
        date, title = m.group(1), m.group(2).strip()
    else:
        m2 = re.search(r"^#\s+(.+)$", body, re.M)
        if m2:
            title = m2.group(1).strip()
    # 兜底：标题里残留的日期前缀去掉
    title = re.sub(r"^\d{4}-\d{2}-\d{2}\s*·\s*", "", title or "").strip()

    def section(name: str) -> str:
        mm = re.search(rf"^##\s*{name}.*?$(.*?)(?=^##\s|\Z)", body, re.M | re.S)
        return (mm.group(1).strip() if mm else "")

    l2 = section("L2")
    l3 = section("L3")

    cards = []
    if l3:
        parts = CARD_SPLIT.split(l3)
        # parts: [pre, no1, title1, block1, no2, title2, block2, ...]
        for i in range(1, len(parts) - 2, 3):
            no, ctitle, block = parts[i], parts[i + 1].strip(), parts[i + 2]
            fields = {}
            for line in block.splitlines():
                lm = re.match(r"^-\s*(类型|主题|内容|关联)\s*[:：]\s*(.*)$", line.strip())
                if lm:
                    fields[lm.group(1)] = lm.group(2).strip()
            ctype = fields.get("类型") or "Fact"
            content = fields.get("内容") or ctitle
            cards.append(
                {
                    "no": int(no),
                    "title": ctitle,
                    "type": ctype,
                    "topic": fields.get("主题", ""),
                    "content": content,
                    "key": _key("ob", fm.get("对话ID", ""), no),
                }
            )

    return {
        "conv_id": fm.get("对话ID", ""),
        "created_at": _epoch_iso(fm.get("生成时间", "")),
        "model": fm.get("生成模型", ""),
        "topics": fm.get("主题域", ""),
        "title": title,
        "date": date,
        "l2": l2,
        "cards": cards,
    }


def parse_jsonl_conversations(path: Path) -> list[dict]:
    """从 trajectory 里抽出对话对（prompt + assistantTexts）。"""
    pairs: list[dict] = []
    session_id = ""
    pending = None
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                t = ev.get("type")
                session_id = session_id or ev.get("traceId") or ev.get("sessionId") or path.stem
                ts = _epoch_iso(ev.get("ts", ""))
                data = ev.get("data") or {}
                if t == "prompt.submitted":
                    p = data.get("prompt")
                    if isinstance(p, str) and p.strip():
                        pending = {"produced_at": ts, "user": p.strip()}
                elif t == "model.completed" and pending:
                    at = data.get("assistantTexts")
                    texts = [x for x in at if isinstance(x, str)] if isinstance(at, list) else []
                    if texts:
                        pairs.append(
                            {
                                "session_id": session_id,
                                "produced_at": pending["produced_at"] or ts,
                                "user": pending["user"],
                                "assistant": "\n".join(texts).strip(),
                            }
                        )
                    pending = None
    except OSError:
        pass
    return pairs


# ── stage 主流程 ──────────────────────────────────────
def stage(source: Path | None = None, limit: int = 0) -> dict:
    src = Path(source or imp.OLD_ROOT)
    data = src / "data"
    STAGE_DIR.mkdir(parents=True, exist_ok=True)
    for f in STAGE_DIR.glob("*.jsonl"):
        f.unlink()

    stats = {
        "raw_entries": 0, "episodes": 0, "observations": 0,
        "sources": {}, "dup": {}, "skipped_no_time": 0,
        "samples": [], "started_at": int(time.time()),
    }
    raw_fh = (STAGE_DIR / "raw_entries.jsonl").open("w", encoding="utf-8")
    ep_fh = (STAGE_DIR / "episodes.jsonl").open("w", encoding="utf-8")
    ob_fh = (STAGE_DIR / "observations.jsonl").open("w", encoding="utf-8")

    def emit(fh, obj):
        fh.write(json.dumps(obj, ensure_ascii=False) + "\n")

    def bump(name):
        stats["sources"][name] = stats["sources"].get(name, 0) + 1

    try:
        # ── A 对话原文 ──
        n = 0
        files = list(imp._iter_files(data / "00_对话原文", ("*.md",)))
        files.sort(key=lambda p: p.name)
        for p in files:
            if limit and n >= limit:
                break
            text = imp._read(p)
            if not text:
                continue
            if text.lstrip().startswith("---") and "来源: deepseek-harness" in text:
                parsed = parse_new_raw(text)
                if not parsed["entries"]:
                    continue
                produced_at = parsed["produced_at"] or _fallback_ts(p)
                if produced_at is None:
                    stats["skipped_no_time"] += 1
                    continue
                date = time.strftime("%Y-%m-%d", time.localtime(produced_at))
                base_turn = parsed["turn"] or 1
                for i, e in enumerate(parsed["entries"]):
                    obj = {
                        "key": _key("raw", "A_new", parsed["session_id"], base_turn, i),
                        "origin": "A_new",
                        "session_id": parsed["session_id"],
                        "session_name": f"DSH {parsed['session_id'][-6:]}",
                        "date": date,
                        "turn": base_turn * 10 + i,
                        "speaker": e["speaker"],
                        "produced_at": produced_at,
                        "content": e["content"],
                    }
                    emit(raw_fh, obj)
                    stats["raw_entries"] += 1
                    bump("A_new")
            else:
                entries = parse_old_raw(text)
                if not entries:
                    continue
                first_ts = entries[0]["produced_at"]
                date = time.strftime("%Y-%m-%d", time.localtime(first_ts))
                stem = p.stem
                for i, e in enumerate(entries, start=1):
                    obj = {
                        "key": _key("raw", "A_old", stem, i),
                        "origin": "A_old",
                        "session_id": stem,
                        "session_name": stem,
                        "date": date,
                        "turn": i,
                        "speaker": e["speaker"],
                        "produced_at": e["produced_at"],
                        "content": e["content"],
                    }
                    emit(raw_fh, obj)
                    stats["raw_entries"] += 1
                    bump("A_old")
            n += 1

        # ── B 精炼产物 ──
        groups: dict[str, list[Path]] = {}
        for p in imp._iter_files(data / "01_精炼产物", ("*.md",)):
            text = imp._read(p)
            m = re.search(r"^对话ID:\s*(\S+)", text, re.M)
            if not m:
                continue
            groups.setdefault(m.group(1), []).append(p)

        dup_groups = dup_files = 0
        for cid, paths in groups.items():
            if len(paths) > 1:
                dup_groups += 1
                dup_files += len(paths) - 1
            paths.sort(key=lambda p: p.stat().st_size, reverse=True)
            text = imp._read(paths[0])
            r = parse_refined(text)
            if not r["conv_id"]:
                continue
            created = r["created_at"] or int(time.time())
            date = r["date"] or time.strftime("%Y-%m-%d", time.localtime(created))
            ep_key = _key("ep", "B", r["conv_id"])
            sess_name = re.sub(r"^\[|\]$", "", (r["topics"] or r["title"] or "旧精炼")).strip()
            emit(
                ep_fh,
                {
                    "key": ep_key,
                    "origin": "B_refined",
                    "session_id": r["conv_id"],
                    "session_name": sess_name[:40],
                    "date": date,
                    "start_turn": 1,
                    "end_turn": max(1, len(r["cards"])),
                    "started_at": created,
                    "ended_at": created,
                    "topic": (r["title"] or r["topics"] or "旧记忆")[:80],
                    "summary": (r["l2"] or "")[:2000],
                    "outcome": "",
                    "open_questions": "",
                    "weight": 0.6,
                    "raw_ranges": [],
                    "source_file": paths[0].name,
                },
            )
            stats["episodes"] += 1
            bump("B_refined")

            for c in r["cards"]:
                stmt = (c["content"] or c["title"]).strip()
                if not stmt:
                    continue
                emit(
                    ob_fh,
                    {
                        "key": c["key"],
                        "origin": "B_refined",
                        "statement": stmt[:200],
                        "confidence": 0.8 if c["type"] in ("Decision", "Fact") else 0.7,
                        "episode_key": ep_key,
                        "source_file": paths[0].name,
                    },
                )
                stats["observations"] += 1
                bump("B_cards")

        stats["dup"] = {"B_groups": dup_groups, "B_extra_files": dup_files}

        # ── C 日记 .md ──
        cdir = data / "10_openclaw导入_原文"
        list_c = [p for p in imp._iter_files(cdir, ()) if p.suffix.lower() == ".md"]
        list_c.sort(key=lambda p: p.name)
        for j, p in enumerate(list_c):
            if limit and j >= limit:
                break
            text = imp._read(p)
            if len(text) < 200:
                continue
            lines = [l.strip() for l in text.splitlines() if l.strip() and not l.startswith("#")]
            summary = " ".join(lines)[:2000]
            date_m = re.search(r"(\d{4}-\d{2}-\d{2})", p.name)
            date = date_m.group(1) if date_m else time.strftime("%Y-%m-%d")
            title = next((l.strip("# ").strip() for l in text.splitlines() if l.startswith("#")), p.stem)
            emit(
                ep_fh,
                {
                    "key": _key("ep", "C_diary", p.name),
                    "origin": "C_diary",
                    "session_id": f"openclaw-diary-{p.stem}",
                    "session_name": "OpenClaw 日记",
                    "date": date,
                    "start_turn": 1,
                    "end_turn": 1,
                    "started_at": _epoch_iso(date + "T00:00:00+08:00") or int(time.time()),
                    "ended_at": _epoch_iso(date + "T23:59:59+08:00") or int(time.time()),
                    "topic": title[:80],
                    "summary": summary,
                    "outcome": "",
                    "open_questions": "",
                    "weight": 0.55,
                    "raw_ranges": [],
                    "source_file": p.name,
                },
            )
            stats["episodes"] += 1
            bump("C_diary")

        # ── C jsonl 对话 ──
        list_j = [p for p in imp._iter_files(cdir, ()) if p.suffix.lower() == ".jsonl"]
        for j, p in enumerate(list_j):
            if limit and j >= limit:
                break
            pairs = parse_jsonl_conversations(p)
            for idx, pair in enumerate(pairs, start=1):
                produced_at = pair["produced_at"] or _fallback_ts(p)
                if produced_at is None:
                    stats["skipped_no_time"] += 1
                    continue
                date = time.strftime("%Y-%m-%d", time.localtime(produced_at))
                sid = f"openclaw-{pair['session_id'][:12]}"
                for k, (who, txt) in enumerate(
                    (("user", pair["user"]), ("assistant", pair["assistant"])), start=0
                ):
                    emit(
                        raw_fh,
                        {
                            "key": _key("raw", "C_jsonl", p.name, idx, who),
                            "origin": "C_jsonl",
                            "session_id": sid,
                            "session_name": "OpenClaw 会话",
                            "date": date,
                            "turn": idx * 10 + k,
                            "speaker": who,
                            "produced_at": produced_at,
                            "content": txt,
                        },
                    )
                    stats["raw_entries"] += 1
                    bump("C_jsonl")
    finally:
        raw_fh.close()
        ep_fh.close()
        ob_fh.close()

    stats["elapsed_sec"] = round(time.time() - stats["started_at"], 1)
    (STAGE_DIR / "stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    (STAGE_DIR / "report.md").write_text(render_stage_report(stats), encoding="utf-8")
    return stats


def render_stage_report(s: dict) -> str:
    lines = [
        "# 旧数据 stage 报告",
        "",
        f"- 用时 {s['elapsed_sec']} 秒",
        f"- 待导入原料条目：**{s['raw_entries']}**",
        f"- 待导入情节：**{s['episodes']}**",
        f"- 待导入观察：**{s['observations']}**",
        f"- 因缺时间戳跳过：**{s.get('skipped_no_time', 0)}**（不猜时间）",
        "",
        "## 来源分布",
    ]
    for k, v in sorted(s["sources"].items(), key=lambda kv: -kv[1]):
        lines.append(f"- {k}: {v}")
    d = s.get("dup", {})
    lines += [
        "",
        "## 去重",
        f"- B 精炼产物重复组：{d.get('B_groups', 0)} 组，多余文件 {d.get('B_extra_files', 0)}（每组只取最大的一份）",
        "",
        "## 产物",
        f"- `{STAGE_DIR / 'raw_entries.jsonl'}`",
        f"- `{STAGE_DIR / 'episodes.jsonl'}`",
        f"- `{STAGE_DIR / 'observations.jsonl'}`",
        "",
        "> stage 只写这些 JSONL，主库一行未动。下一步 commit 才会入库。",
    ]
    return "\n".join(lines)

