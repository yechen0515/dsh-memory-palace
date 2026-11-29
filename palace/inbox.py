"""收件箱：把采集插件写下的本子（outbox-*.jsonl）变成原料文件。

为什么要有这一层：采集插件是 JS，它不方便直接维护原料的哈希链；所以它只负责
“把每条消息原样追加一行 jsonl”，落盘由 Python 这边按既有格式写（同一套 append 逻辑）。

这样同机使用时**不需要中转站、不需要第二个常驻进程**：
插件写 jsonl → `palace inbox`（或 daily 第一步）落成原料 → 切片 → 成卡。
"""

from __future__ import annotations

import json
import os

from . import config


def _state_path():
    return config.DATA / "inbox-state.json"


def _load_state() -> dict:
    try:
        doc = json.loads(_state_path().read_text(encoding="utf-8-sig"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(state: dict) -> None:
    try:
        _state_path().write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def drain(limit: int = 0) -> dict:
    """把还没读的 jsonl 行落成原料。幂等：按文件字节偏移记录进度。"""
    from .raw import RawStore

    jdir = config.DATA / "collector-outbox"
    stats = {"files": 0, "drained": 0, "skipped": 0, "failed": 0, "left": 0}
    if not jdir.exists():
        return stats

    state = _load_state()
    stores: dict[str, RawStore] = {}

    for path in sorted(jdir.glob("*.jsonl")):
        stats["files"] += 1
        try:
            size = path.stat().st_size
        except OSError:
            continue
        off = int(state.get(path.name, 0))
        if size <= off:
            continue
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            fh.seek(off)
            while True:
                start = fh.tell()
                line = fh.readline()
                if not line:
                    break
                if not line.endswith("\n"):
                    # 半行：可能正在写，留着下次
                    break
                end = fh.tell()
                line = line.strip()
                if not line:
                    state[path.name] = end
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    state[path.name] = end  # 坏行直接跳过，不堵住后面的
                    continue

                owner = str(rec.get("owner") or config.OWNER)
                if owner not in stores:
                    stores[owner] = RawStore(
                        root=config.raw_for(owner) / getattr(config, "RAW_PENDING_NAME", "pending"),
                        db_path=config.db_for(owner),
                    )
                try:
                    r = stores[owner].append(
                        session_id=str(rec.get("session_id") or "unknown"),
                        session_name=str(rec.get("session_name") or ""),
                        turn=int(rec.get("turn") or 0),
                        speaker=str(rec.get("speaker") or "user"),
                        content=str(rec.get("content") or ""),
                        model=rec.get("model"),
                        date_str=None,
                        summary="",
                    )
                except Exception as e:  # noqa: BLE001
                    stats["failed"] += 1
                    print(f"  [失败] {path.name}@{start}: {type(e).__name__}: {e}")
                    state[path.name] = end
                    continue

                if r.get("skipped"):
                    stats["skipped"] += 1
                else:
                    stats["drained"] += 1
                state[path.name] = end
                if limit and stats["drained"] >= limit:
                    _save_state(state)
                    return stats

    _save_state(state)
    # 还剩多少没读：给日报/状态用
    for path in sorted(jdir.glob("*.jsonl")):
        try:
            stats["left"] += max(0, path.stat().st_size - int(state.get(path.name, 0)))
        except OSError:
            pass
    return stats


def run(limit: int = 0) -> int:
    s = drain(limit=limit)
    if not s["files"]:
        print("收件箱是空的（采集插件还没写过东西）")
        return 0
    print(
        f"收件箱：文件 {s['files']} 个 → 落成原料 {s['drained']} 条，"
        f"跳过 {s['skipped']}，失败 {s['failed']}"
    )
    if s["left"]:
        print(f"  还有约 {s['left']} 字节没读（下次再跑会接着读）")
    return 0
