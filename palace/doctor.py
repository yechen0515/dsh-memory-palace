"""环境体检：装之前/装之后都能跑，逐项告诉你缺什么、怎么补。

跟 `palace check` 的区别：
  check  → 库对不对（哈希链、外键、schema）
  doctor → 环境行不行（Python、SQLite 能力、目录权限、key、定时任务、图形界面）
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

from . import config

OK, WARN, FAIL = "OK", "WARN", "FAIL"


def _free_gb(p: Path) -> float:
    try:
        return shutil.disk_usage(str(p)).free / 1024**3
    except OSError:
        return 0.0


def _writable(p: Path) -> bool:
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe = p / ".palace-write-test"
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def run(net: bool = False) -> int:
    rows: list[tuple[str, str, str, str]] = []  # (状态, 项目, 结果, 怎么修)

    # ---- 1. Python ----
    v = sys.version_info
    ver = f"{v.major}.{v.minor}.{v.micro}"
    if (v.major, v.minor) < (3, 10):
        rows.append((FAIL, "Python 版本", ver, "需要 3.10 或更新：https://www.python.org/downloads/windows/"))
    elif (v.major, v.minor) >= (3, 14):
        rows.append((WARN, "Python 版本", f"{ver}（很新，未充分测试）", "出问题可先用 3.12"))
    else:
        rows.append((OK, "Python 版本", ver, ""))
    rows.append((OK, "系统", f"{os.name} · {sys.platform}", ""))

    # ---- 2. SQLite 能力 ----
    rows.append((OK, "SQLite", sqlite3.sqlite_version, ""))
    try:
        con = sqlite3.connect(":memory:")
        opts = {r[0] for r in con.execute("PRAGMA compile_options")}
        has_fts = any("FTS5" in o for o in opts)
        has_json = any("JSON1" in o for o in opts) or True  # 3.38+ 默认内置
        con.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
        con.close()
        rows.append((OK if has_fts else FAIL, "FTS5 全文索引", "可用" if has_fts else "不可用",
                     "" if has_fts else "换官方 python.org 的安装包（自带 FTS5）"))
    except sqlite3.Error as e:
        rows.append((FAIL, "FTS5 全文索引", f"不可用：{e}", "换官方 python.org 的安装包"))

    try:
        con = sqlite3.connect(":memory:")
        con.execute("PRAGMA journal_mode=WAL").fetchone()
        con.close()
        rows.append((OK, "WAL 模式", "可用", ""))
    except sqlite3.Error as e:
        rows.append((WARN, "WAL 模式", f"不可用：{e}", "并发写会退化，单用户仍可用"))

    # ---- 3. 目录 ----
    home = config.HOME
    explicit = bool(os.environ.get("PALACE_HOME"))
    rows.append((OK if explicit else WARN, "PALACE_HOME",
                 f"{home}" if explicit else f"未设置（用默认 {home}）",
                 "" if explicit else "建议显式设置，免得连错库"))
    if _writable(home):
        free = _free_gb(home)
        rows.append((OK if free >= 1 else WARN, "数据目录可写",
                     f"是，剩余 {free:.1f} GB",
                     "" if free >= 1 else "空间不足 1 GB，建议清理或换盘"))
    else:
        rows.append((FAIL, "数据目录可写", f"否：{home}", "换一个有写权限的目录，或修目录权限"))

    # ---- 4. 库 ----
    db_path = config.DB
    if db_path.exists():
        try:
            con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
            integ = con.execute("PRAGMA integrity_check").fetchone()[0]
            schema = con.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
            cards = con.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
            con.close()
            rows.append((OK if integ == "ok" else FAIL, "数据库", f"{db_path.name} · {integ}",
                         "" if integ == "ok" else "跑 palace check 看细节，必要时从备份恢复"))
            rows.append((OK if schema >= config.SCHEMA_VERSION else WARN, "schema 版本",
                         f"v{schema}（代码要 v{config.SCHEMA_VERSION}）",
                         "" if schema >= config.SCHEMA_VERSION else "跑一次 palace setup 补迁移"))
            rows.append((OK, "卡片数", f"{cards}", ""))
        except sqlite3.Error as e:
            rows.append((FAIL, "数据库", f"打不开：{e}", "确认文件没被别的进程锁住"))
    else:
        rows.append((WARN, "数据库", "还没建（首次安装正常）", "跑 palace setup 或 quickstart"))

    # ---- 5. key ----
    from . import embed, llm

    rows.append((OK if llm.has_key() else WARN, "精炼 key",
                 "有" if llm.has_key() else "没有",
                 "" if llm.has_key() else "没有就只能存原料，不会成卡（data/llm_key.txt）"))
    rows.append((OK if embed.has_key() else WARN, "向量 key",
                 "有" if embed.has_key() else "没有",
                 "" if embed.has_key() else "没有就退化成关键词检索（data/embed_key.txt 或本地端点）"))

    # ---- 6. 可选依赖 ----
    for mod, why in (("numpy", "向量聚类/去重"), ("jieba", "中文分词")):
        try:
            __import__(mod)
            rows.append((OK, f"可选依赖 {mod}", "已装", ""))
        except ImportError:
            rows.append((WARN, f"可选依赖 {mod}", "未装（不影响启动）", f"要用「{why}」再 pip install {mod}"))

    # ---- 7. 图形向导 ----
    try:
        import tkinter  # noqa: F401

        rows.append((OK, "图形向导", "可用（tkinter 在）", ""))
    except ImportError:
        rows.append((WARN, "图形向导", "不可用，只能用命令行版", "Linux 装 python3-tk；或直接用 palace quickstart"))

    # ---- 8. 定时任务 ----
    if os.name == "nt":
        has = shutil.which("schtasks") is not None
        rows.append((OK if has else WARN, "定时任务", "schtasks 可用" if has else "找不到 schtasks",
                     "" if has else "手动把 palace daily 加进任务计划"))
    else:
        has = shutil.which("crontab") is not None
        rows.append((OK if has else WARN, "定时任务", "crontab 可用" if has else "找不到 crontab",
                     "" if has else "用 systemd timer 或其他调度"))

    # ---- 9. 时间 ----
    rows.append((OK, "本机时间", time.strftime("%Y-%m-%d %H:%M:%S %Z"), ""))

    # ---- 10. 网络（可选） ----
    if net:
        from . import quickstart

        key = llm.api_key() if llm.has_key() else ""
        if key:
            ok, why = quickstart.probe_llm(llm.ENDPOINT, llm.MODEL, key)
            rows.append((OK if ok else FAIL, "精炼服务", why, "" if ok else "检查网络/地址/key"))
        ekey = embed.api_key() if embed.has_key() else ""
        ok, why = quickstart.probe_embed(embed.ENDPOINT, embed.MODEL, ekey)
        rows.append((OK if ok else WARN, "向量服务", why, "" if ok else "不影响使用，只是没有语义检索"))

    # ---- 输出 ----
    import unicodedata

    def dwidth(s: str) -> int:
        return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in s)

    width = max(dwidth(r[1]) for r in rows) + 2
    print("=" * 72)
    print(" 记忆宫殿 · 环境体检")
    print("=" * 72)
    for level, name, detail, fix in rows:
        mark = {"OK": "✅", "WARN": "⚠️ ", "FAIL": "❌"}[level]
        pad = " " * max(1, width - dwidth(name))
        print(f" {mark} {name}{pad}{detail}")
        if fix and level != OK:
            print(f"     ↳ {fix}")
    fails = sum(1 for r in rows if r[0] == FAIL)
    warns = sum(1 for r in rows if r[0] == WARN)
    print("-" * 72)
    print(f"  {len(rows)} 项检查：{len(rows)-fails-warns} 正常，{warns} 提醒，{fails} 不通过")
    if fails:
        print("  把上面标 ❌ 的项处理掉再装。")
    elif warns:
        print("  能用，但标 ⚠️ 的项建议处理（不处理也能跑）。")
    else:
        print("  环境没问题，可以装。")
    return 1 if fails else 0
