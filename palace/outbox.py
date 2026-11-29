"""出箱队列：断网时原料先存本地，联网后补传。

存储：data/outbox/pending.jsonl（只追加）+ acked.txt（已确认的 id）
不依赖数据库，主库挂了也能继续采集。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from . import config

PENDING = "pending.jsonl"
ACKED = "acked.txt"


class Outbox:
    def __init__(self, root: Path | None = None):
        self.root = Path(root or (config.DATA / "outbox"))
        self.root.mkdir(parents=True, exist_ok=True)
        self.pending_path = self.root / PENDING
        self.acked_path = self.root / ACKED

    # ── 写入 ──
    def enqueue(self, env: dict) -> dict:
        with self.pending_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(env, ensure_ascii=False) + "\n")
        return env

    # ── 读取 ──
    def _acked(self) -> set[str]:
        if not self.acked_path.exists():
            return set()
        return {line.strip() for line in self.acked_path.read_text(encoding="utf-8").splitlines() if line.strip()}

    def pending(self, limit: int = 200) -> list[dict]:
        if not self.pending_path.exists():
            return []
        acked = self._acked()
        out: list[dict] = []
        seen: set[str] = set()
        for line in self.pending_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                env = json.loads(line)
            except json.JSONDecodeError:
                continue
            eid = env.get("id", "")
            if eid and (eid in acked or eid in seen):
                continue
            seen.add(eid)
            out.append(env)
            if len(out) >= limit:
                break
        return out

    # ── 确认 ──
    def ack(self, ids: list[str]) -> None:
        if not ids:
            return
        with self.acked_path.open("a", encoding="utf-8") as fh:
            for i in ids:
                fh.write(i + "\n")

    def stats(self) -> dict:
        return {
            "pending": len(self.pending(limit=100000)),
            "acked": len(self._acked()),
            "path": str(self.root),
            "size_mb": round(self.size_mb(), 2),
            "over_limit": self.over_limit(),
        }

    # ── 容量（v2 3.3：至少保留 7 天，500 MB 上限告警）──
    MAX_MB = 500.0

    def size_mb(self) -> float:
        total = 0
        for p in (self.pending_path, self.acked_path):
            try:
                total += p.stat().st_size
            except OSError:
                pass
        return total / 1024 / 1024

    def over_limit(self) -> bool:
        return self.size_mb() > self.MAX_MB

    def check(self) -> dict:
        """给 health 用：容量与积压是否异常。"""
        size = self.size_mb()
        return {
            "ok": size <= self.MAX_MB,
            "size_mb": round(size, 2),
            "limit_mb": self.MAX_MB,
            "pending": len(self.pending(limit=100000)),
            "detail": f"{size:.1f} MB / 上限 {self.MAX_MB:.0f} MB",
        }

    # ── 清理 ──
    def compact(self) -> dict:
        """把已确认的从 pending 里剔掉，避免文件无限增长。"""
        acked = self._acked()
        if not self.pending_path.exists():
            return {"kept": 0, "dropped": 0}
        kept, dropped = [], 0
        for line in self.pending_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                env = json.loads(line)
            except json.JSONDecodeError:
                continue
            if env.get("id") in acked:
                dropped += 1
            else:
                kept.append(line)
        tmp = self.pending_path.with_suffix(".tmp")
        tmp.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
        tmp.replace(self.pending_path)
        return {"kept": len(kept), "dropped": dropped, "at": int(time.time())}

