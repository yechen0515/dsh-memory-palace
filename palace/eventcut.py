"""事件切分：把「按条数切的粗段」改成「按事件切的段」。

原理：一个情节（粗段）里可能混着几件事。让 LLM 按条号判事件边界，再切成细段。
切成的事件交给 `eventfilter` 过三道闸，过了才成卡（见 `cards`）。

这层只做切分，不判断值不值得记。
"""

from __future__ import annotations

import json
from pathlib import Path

from . import config, llm, raw

SYSTEM = """你是事件切分员。下面是一段连续对话，每条前面有编号。

请判断这段对话包含几个「独立事件」，以及每个事件的起止条号。

事件的定义：
- 围绕一个目标/话题的连续对话
- 话题明显切换（从 A 事转到 B 事）= 新事件
- 纯寒暄/过渡（如"好的""继续"）不单独成事件，并入相邻事件

判断原则：
- 宁少勿多：2-3 条能算一件的，不要切成两件
- 一条对话里只有一件事 → 返回一个事件（1 到 N）
- 事件边界要干净：新事件的开始通常是用户提出的新问题/新指令

输出 JSON：
{"events": [{"start": 1, "end": 5, "name": "简短事件名（10字内）"}, {"start": 6, "end": 20, "name": "..."}]}"""


def find_raw_file(name: str) -> Path | None:
    """在 pending / refined / 原料根目录里找原文文件。"""
    for d in (config.RAW_PENDING, config.RAW_REFINED, config.RAW):
        p = d / name
        if p.exists():
            return p
    return None


def load_episode_entries(ep: dict) -> list[raw.Entry]:
    """从情节的 raw_ranges 读回该段原始条目。"""
    try:
        ranges = json.loads(ep.get("raw_ranges") or "[]")
    except (TypeError, ValueError):
        return []
    store = raw.RawStore()
    out = []
    for rg in ranges:
        path = find_raw_file(str(rg.get("path") or ""))
        if not path:
            continue
        try:
            entries = store.entries(path)
        except Exception:
            continue
        start = int(rg.get("start_turn") or 0)
        end = int(rg.get("end_turn") or 10**9)
        for e in entries:
            if start <= e.turn <= end:
                out.append(e)
    # 按时间排序（旧数据 turn 乱序）
    out.sort(key=lambda e: (e.produced_at, e.turn))
    return out


def build_prompt(entries: list[raw.Entry]) -> str:
    lines = []
    for i, e in enumerate(entries, 1):
        who = "用户" if e.speaker == "user" else "助手"
        text = (e.content or "").strip().replace("\n", " ")[:200]
        lines.append(f"{i}. [{who}] {text}")
    return "对话如下：\n\n" + "\n".join(lines)


def cut_events(entries: list[raw.Entry], timeout: int = 90) -> list[dict]:
    """调 LLM 判事件边界。失败返回单事件（整段）。"""
    if not entries:
        return []
    prompt = build_prompt(entries)
    try:
        result = llm.chat_json(SYSTEM, prompt, timeout=timeout)
    except Exception as e:
        print(f"    LLM 失败（保留整段）：{e}")
        return [{"start": 1, "end": len(entries), "name": "（未切）", "entries": entries}]

    evs = result.get("events") or []
    out = []
    for ev in evs:
        try:
            s = max(1, int(ev.get("start") or 1))
            e = min(len(entries), int(ev.get("end") or len(entries)))
        except (TypeError, ValueError):
            continue
        if s > e:
            s, e = e, s
        out.append(
            {
                "start": s,
                "end": e,
                "name": str(ev.get("name") or f"事件{s}-{e}"),
                "entries": entries[s - 1 : e],
            }
        )
    if not out:
        return [{"start": 1, "end": len(entries), "name": "（未切）", "entries": entries}]

    # 后处理①：单条事件并入相邻（一句话不单独成事件）
    merged = []
    for ev in out:
        size = ev["end"] - ev["start"] + 1
        if merged and size <= 1:
            prev = merged[-1]
            prev["end"] = ev["end"]
            prev["entries"] = prev["entries"] + ev["entries"]
            prev["name"] = prev["name"] + "+" + ev["name"]
        else:
            merged.append(ev)
    out = merged

    # 后处理②：事件数超过上限就按大小合并相邻的（保大的并小的）
    max_events = config.MAX_EVENTS_PER_EPISODE
    while len(out) > max_events:
        sizes = [(ev["end"] - ev["start"] + 1, i) for i, ev in enumerate(out)]
        sizes.sort()
        _, i = sizes[0]
        j = i - 1 if i > 0 else i + 1
        a, b = min(i, j), max(i, j)
        nxt = out[a]
        nxt["end"] = out[b]["end"]
        nxt["entries"] = nxt["entries"] + out[b]["entries"]
        nxt["name"] = nxt["name"] + "+" + out[b]["name"]
        out.pop(b)

    return out
