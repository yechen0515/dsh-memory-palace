"""原料层：对话落盘、哈希链、封存。

文件：data/raw/YYYY-MM-DD_<会话名>.md
每条：HTML 注释（机器读）+ 人读区块
链式：每条记录上一条的哈希，任何篡改后面全对不上

字段语义（两处写入路径必须一致）：
  raw_files.hash_tail   = 文件最后一条的 hash
  raw_files.sha256      = 同上（最后一条的 hash）
  raw_files.prev_sha256 = 最后一条的前一条的 hash（首条为空）
"""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterator

from . import config, db

BLOCK_RE = re.compile(
    r"<!--\s*turn=(?P<turn>\d+)\s+sha=(?P<sha>[0-9a-f]{8,64})\s+prev=(?P<prev>[0-9a-f]*)\s+"
    r"at=(?P<at>\d+)\s+speaker=(?P<speaker>\w+)(?:\s+model=(?P<model>[^\s]+))?\s*-->"
)

BAD_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]')

# 人读名：注释里存机器码，标题里给人看
SPEAKER_DISPLAY = {"user": "你", "assistant": "她", "system": "系统"}


def safe_name(name: str, fallback: str = "session") -> str:
    """会话名 -> 合法文件名。"""
    s = BAD_CHARS.sub("_", (name or "").strip())
    s = re.sub(r"\s+", " ", s).strip(" ._")
    return s[:40] or fallback


def day_path(date_str: str, session_name: str, root: Path | None = None) -> Path:
    return Path(root or config.RAW_PENDING) / f"{date_str}_{safe_name(session_name)}.md"


def _canonical(content: str) -> str:
    """换行统一成 \\n。

    为什么：Windows 文本模式写入会把 \\n 再翻成 \\r\\n。内容里若本来就带 \\r\\n，
    落盘后会变成 \\r\\r\\n，解析回来就成了两个换行——内容变了，哈希当然对不上。
    """
    return (content or "").replace("\r\n", "\n").replace("\r", "\n")


def entry_hash(session_id: str, turn: int, speaker: str, produced_at: int, content: str) -> str:
    payload = f"{session_id}|{turn}|{speaker}|{produced_at}|{_canonical(content)}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:32]


@dataclass
class Entry:
    turn: int
    speaker: str
    model: str | None
    produced_at: int
    content: str
    sha: str
    prev: str


def _header(date_str: str, session_id: str, session_name: str, summary: str) -> str:
    who = config.OWNER_NAMES.get(config.OWNER, config.OWNER.title())
    return (
        f"# {date_str} · {who}\n\n"
        f"- 会话：{session_id} · {session_name}\n"
        f"- 摘要：{summary or '（待生成）'}\n"
        f"- 状态：开放\n\n"
        f"---\n\n"
    )


def _block(date_str: str, e: Entry) -> str:
    hhmm = datetime.fromtimestamp(e.produced_at).strftime("%H:%M")
    model = f"（{e.model}）" if e.model else ""
    who = SPEAKER_DISPLAY.get(e.speaker, e.speaker)
    return (
        f"<!-- turn={e.turn} sha={e.sha} prev={e.prev} at={e.produced_at} "
        f"speaker={e.speaker}{(' model=' + e.model) if e.model else ''} -->\n"
        f"## {hhmm} · {who}{model}\n\n"
        f"{e.content.strip()}\n\n"
    )


def parse_entries(text: str) -> list[Entry]:
    """从文件内容解析条目。"""
    out: list[Entry] = []
    matches = list(BLOCK_RE.finditer(text))
    for i, m in enumerate(matches):
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[start:end]
        # 去掉注释后紧跟的 "## HH:MM · 说话人" 行
        body = re.sub(r"^\s*##[^\n]*\n+", "", body)
        out.append(
            Entry(
                turn=int(m.group("turn")),
                speaker=m.group("speaker"),
                model=m.group("model"),
                produced_at=int(m.group("at")),
                content=body.strip(),
                sha=m.group("sha"),
                prev=m.group("prev") or "",
            )
        )
    return out


class RawStore:
    def __init__(self, root: Path | None = None, db_path: Path | None = None):
        self.root = Path(root or config.RAW_PENDING)
        self.root.mkdir(parents=True, exist_ok=True)
        self.db_path = Path(db_path or config.DB)

    # ── 追加 ──────────────────────────────────────────────
    def append(
        self,
        *,
        session_id: str,
        session_name: str,
        turn: int,
        speaker: str,
        content: str,
        produced_at: int | None = None,
        model: str | None = None,
        date_str: str | None = None,
        summary: str = "",
    ) -> dict:
        if not content.strip():
            raise ValueError("内容为空")
        content = _canonical(content)
        produced_at = int(produced_at or time.time())
        date_str = date_str or datetime.fromtimestamp(produced_at).strftime("%Y-%m-%d")

        con = db.connect(self.db_path)
        try:
            # P2 修复：同一会话同一天固定一个文件——会话改名不换文件
            path = self._file_for(con, session_id, date_str, session_name)

            row = con.execute(
                "SELECT hash_tail, entry_count, sealed_at FROM raw_files WHERE path=?", (str(path),)
            ).fetchone()
            if row and row["sealed_at"]:
                raise PermissionError(f"文件已封存，不能追加：{path.name}")
            prev = (row["hash_tail"] if row else "") or ""
            count = row["entry_count"] if row else 0

            # P1 修复：幂等键 = (回合, 说话人)。
            # 同一轮里 user 和 assistant 共用同一个 turn 号，只按 turn 判重
            # 会把晚到的助手那条当成重复直接丢掉。
            if path.exists():
                text = path.read_text(encoding="utf-8")
                for e in parse_entries(text):
                    if e.turn == turn and e.speaker == speaker:
                        return {"skipped": True, "reason": "turn_speaker_exists", "path": str(path)}

            sha = entry_hash(session_id, turn, speaker, produced_at, content)
            entry = Entry(turn, speaker, model, produced_at, content, sha, prev)

            new_file = not path.exists()
            pos = path.stat().st_size if path.exists() else 0
            with path.open("a", encoding="utf-8") as fh:
                if new_file:
                    fh.write(_header(date_str, session_id, session_name, summary))
                fh.write(_block(date_str, entry))
            count += 1

            try:
                # 登记会话
                con.execute(
                    """INSERT INTO sessions(id,name,summary,first_at,last_at,turn_count,created_at)
                       VALUES (?,?,?,?,?,1,?)
                       ON CONFLICT(id) DO UPDATE SET
                         last_at=excluded.last_at,
                         turn_count=sessions.turn_count+1,
                         summary=COALESCE(NULLIF(excluded.summary,''), sessions.summary),
                         prev_names=CASE
                           WHEN sessions.name <> excluded.name
                                AND instr(sessions.prev_names, sessions.name) = 0
                           THEN json_insert(sessions.prev_names, '$[#]', sessions.name)
                           ELSE sessions.prev_names END,
                         name=excluded.name""",
                    (session_id, session_name, summary, produced_at, produced_at, int(time.time())),
                )
                # 登记文件（链尾 + 条目数）
                con.execute(
                    """INSERT INTO raw_files(path,session_id,date,sha256,prev_sha256,hash_tail,entry_count)
                       VALUES (?,?,?,?,?,?,?)
                       ON CONFLICT(path) DO UPDATE SET
                         hash_tail=excluded.hash_tail,
                         entry_count=excluded.entry_count,
                         sha256=excluded.sha256""",
                    (str(path), session_id, date_str, sha, prev or None, sha, count),
                )
                con.commit()
            except Exception:
                # 库写失败：把文件回滚到追加前，避免留下"文件有、库里没有"的孤儿条目
                try:
                    with path.open("r+b") as fh:
                        fh.truncate(pos)
                except OSError:
                    pass
                raise
        finally:
            con.close()

        return {"skipped": False, "path": str(path), "sha": sha, "prev": prev, "turn": turn}

    def _file_for(self, con, session_id: str, date_str: str, session_name: str) -> Path:
        """P2 修复：同一会话同一天固定一个文件。

        会话改名后 day_path 会算出新文件名，结果一个会话一天裂成两个文件、
        哈希链各起一个新头。这里先查库里已经登记的路径，有就沿用；
        没有才按会话名新建。同名不同会话撞车时再加 session_id 后缀。
        """
        row = con.execute(
            "SELECT path FROM raw_files WHERE session_id=? AND date=? ORDER BY rowid DESC LIMIT 1",
            (session_id, date_str),
        ).fetchone()
        if row:
            p = Path(row["path"])
            if p.exists():
                return p

        path = day_path(date_str, session_name, self.root)
        if path.exists():
            text_head = path.read_text(encoding="utf-8")[:400]
            m = re.search(r"- 会话：(\S+)", text_head)
            if m and m.group(1) != session_id:
                path = day_path(date_str, f"{session_name}-{session_id[-6:]}", self.root)
        return path

    # ── 批量追加（导入用）────────────────────────────────
    def append_many(self, items: list[dict], commit_every: int = 500) -> dict:
        """批量写入原料。items 需含：
        session_id / session_name / date / turn / speaker / content / produced_at / model
        按 (session, 日期, 名字) 分组，一组一个文件；库操作按批提交。
        """
        groups: dict[tuple[str, str, str], list[dict]] = {}
        for it in items:
            it["content"] = _canonical(it.get("content") or "")
            key = (it["session_id"], it["date"], it["session_name"])
            groups.setdefault(key, []).append(it)

        stats = {"files": 0, "entries": 0, "skipped": 0}
        con = db.connect(self.db_path)
        try:
            for (sid, date_str, sname), rows in groups.items():
                path = day_path(date_str, sname, self.root)
                if path.exists():
                    # 已有文件：沿用现有链尾
                    row = con.execute(
                        "SELECT hash_tail, entry_count, sealed_at FROM raw_files WHERE path=?",
                        (str(path),),
                    ).fetchone()
                    prev = (row["hash_tail"] if row else "") or ""
                    count = row["entry_count"] if row else 0
                    if row and row["sealed_at"]:
                        stats["skipped"] += len(rows)
                        continue
                else:
                    prev, count = "", 0

                rows.sort(key=lambda r: (r["produced_at"], r["turn"]))
                new_file = not path.exists()
                times = [r["produced_at"] for r in rows]
                old_tail = prev  # 本批开始前的链尾
                with path.open("a", encoding="utf-8") as fh:
                    if new_file:
                        fh.write(_header(date_str, sid, sname, ""))
                    for r in rows:
                        sha = entry_hash(sid, int(r["turn"]), r["speaker"], int(r["produced_at"]), r["content"])
                        fh.write(
                            _block(
                                date_str,
                                Entry(int(r["turn"]), r["speaker"], r.get("model"),
                                      int(r["produced_at"]), r["content"], sha, prev),
                            )
                        )
                        prev = sha
                        count += 1
                        stats["entries"] += 1
                stats["files"] += 1

                con.execute(
                    """INSERT INTO sessions(id,name,summary,first_at,last_at,turn_count,created_at)
                       VALUES (?,?,'',?,?,?,?)
                       ON CONFLICT(id) DO UPDATE SET
                         first_at=MIN(COALESCE(sessions.first_at, excluded.first_at), excluded.first_at),
                         last_at=MAX(COALESCE(sessions.last_at, excluded.last_at), excluded.last_at),
                         turn_count=sessions.turn_count+excluded.turn_count""",
                    (sid, sname, min(times), max(times), len(rows), int(time.time())),
                )
                con.execute(
                    """INSERT INTO raw_files(path,session_id,date,sha256,prev_sha256,hash_tail,entry_count)
                       VALUES (?,?,?,?,?,?,?)
                       ON CONFLICT(path) DO UPDATE SET
                         hash_tail=excluded.hash_tail,
                         entry_count=excluded.entry_count,
                         sha256=excluded.sha256,
                         prev_sha256=excluded.prev_sha256""",
                    (str(path), sid, date_str, prev, old_tail or None, prev, count),
                )
                con.commit()
            con.commit()
        finally:
            con.close()
        return stats

    # ── 读取与校验 ────────────────────────────────────────
    def entries(self, path: Path) -> list[Entry]:
        return parse_entries(Path(path).read_text(encoding="utf-8"))

    def verify(self, path: Path) -> tuple[bool, list[str]]:
        """校验哈希链。返回 (是否完好, 问题列表)。"""
        path = Path(path)
        errors: list[str] = []
        text = path.read_text(encoding="utf-8")
        entries = parse_entries(text)
        if not entries:
            return True, []
        # 会话 ID 从表头取
        m = re.search(r"- 会话：(\S+)", text)
        session_id = m.group(1) if m else ""
        prev = ""
        for e in entries:
            if e.prev != prev:
                errors.append(f"turn {e.turn}: 前链不符（应为 {prev or '空'}，实为 {e.prev or '空'}）")
            calc = entry_hash(session_id, e.turn, e.speaker, e.produced_at, e.content)
            if calc != e.sha:
                errors.append(f"turn {e.turn}: 内容哈希不符")
            prev = e.sha
        return (len(errors) == 0), errors

    def seal(self, path: Path) -> dict:
        path = Path(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        con = db.connect(self.db_path)
        try:
            con.execute(
                "UPDATE raw_files SET sealed_at=? WHERE path=?", (int(time.time()), str(path))
            )
            con.commit()
        finally:
            con.close()
        return {"path": str(path), "file_sha256": digest}

    def list_files(self) -> list[Path]:
        return sorted(self.root.glob("*.md"))

# ── 原料分区：待精炼 / 已精炼 ────────────────────────────
REFINED_MARK = "- 已精炼："


def is_refined(path: Path) -> bool:
    """文件头里有没有已精炼标记。"""
    try:
        head = path.read_text(encoding="utf-8", errors="replace")[:2000]
    except OSError:
        return False
    return REFINED_MARK in head


def mark_refined(path: Path) -> Path:
    """给文件打「已精炼」标记并移到 refined/ 区，返回新路径。

    只改文件头元数据、不碰内容条目——哈希链不受影响。
    """
    import datetime as _dt

    path = Path(path)
    if not path.exists():
        return path
    text = path.read_text(encoding="utf-8")
    if REFINED_MARK in text[:2000]:
        # 已经有标记：若还在根目录/待精炼区，移过去
        if path.parent.name != config.RAW_REFINED_NAME:
            return _move_to_refined(path)
        return path
    stamp = _dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    if "- 状态：开放" in text:
        text = text.replace("- 状态：开放", f"- 状态：开放\n{REFINED_MARK}{stamp}", 1)
    else:
        text = f"{REFINED_MARK}{stamp}\n" + text
    path.write_text(text, encoding="utf-8")
    return _move_to_refined(path)


def _move_to_refined(path: Path) -> Path:
    target = config.RAW_REFINED / path.name
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target.unlink()
    path.replace(target)
    try:
        con = db.connect()
        try:
            con.execute("UPDATE raw_files SET path=? WHERE path=?", (str(target), str(path)))
            con.commit()
        finally:
            con.close()
    except Exception:
        pass
    return target


def list_pending(root: Path | None = None) -> list[Path]:
    """待精炼区的原料文件（搜索原料时只查这里）。"""
    base = Path(root or config.RAW_PENDING)
    if not base.exists():
        # 兼容旧布局：还没分区时退回根目录
        return sorted((root or config.RAW).glob("*.md"))
    return sorted(base.glob("*.md"))

