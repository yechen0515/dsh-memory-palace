"""人物与实体名单：从 data/people.json 读，代码里不再写死。

格式：
{
  "people": { "规范名": ["别名1", "别名2"], ... },
  "ai_names": ["系统1", "系统2", ...]
}

没有这个文件时，名单为空——检索退化为纯关键词/语义，不会报错。
这样代码本身不含任何个人名字，发布版和自用版共用同一份代码。
"""

from __future__ import annotations

import json

from . import config

_CACHE: dict | None = None


def load() -> dict:
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    doc: dict = {}
    try:
        # utf-8-sig：Windows 记事本/PowerShell 写的 JSON 常带 BOM，带 BOM 会解析失败
        doc = json.loads((config.DATA / "people.json").read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        doc = {}
    people = doc.get("people") if isinstance(doc, dict) else {}
    ai_names = doc.get("ai_names") if isinstance(doc, dict) else []
    _CACHE = {
        "people": people if isinstance(people, dict) else {},
        "ai_names": [str(x) for x in ai_names] if isinstance(ai_names, list) else [],
        "self": str(doc.get("self")) if isinstance(doc, dict) and doc.get("self") else "",
    }
    return _CACHE


def person_names() -> list[str]:
    """所有人物名与别名（规范名 + 别名，去重保序）。"""
    out: list[str] = []
    for canonical, aliases in load()["people"].items():
        out.append(str(canonical))
        if isinstance(aliases, list):
            out.extend(str(a) for a in aliases if a)
    return list(dict.fromkeys(out))


def self_name() -> str:
    """这个库的主人（AI 自己）叫什么。

    优先级：data/people.json 的 "self" → owner 的显示名 → owner.title()。
    原来直接用 owner.title()，于是库里出现了英文的 owner 名，
    和 persons 表里的中文名对不上，关系层按人聚合就劈成两半。
    """
    doc = load()
    raw = doc.get("self") if isinstance(doc, dict) else None
    if raw:
        return str(raw)
    from . import config

    return config.OWNER_NAMES.get(config.OWNER, config.OWNER.title())


def aliases() -> dict[str, list[str]]:
    """规范名 → 别名列表。"""
    return {str(k): [str(a) for a in v] for k, v in load()["people"].items() if isinstance(v, list)}


def ai_names() -> list[str]:
    return list(load()["ai_names"])
