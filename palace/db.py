"""数据库访问：唯一入口。连接参数、迁移、自检都在这里。"""

from __future__ import annotations

import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Iterable

from . import config


def connect(
    path: Path | None = None,
    *,
    readonly: bool = False,
    timeout: float | None = None,
    create: bool = False,
) -> sqlite3.Connection:
    """打开连接。读路径用 readonly=True，绝不在查询时建库。

    create=True 才允许新建库文件（只有 init/setup 这类明确要建库的地方该这么用）。
    没设 PALACE_HOME 时一律不许建：宁可报错，也不要在默认目录里冒出一个空库
    ——那会把"路径配错了"伪装成"表不存在"。
    """
    db_path = Path(path) if path else config.current_db()
    if readonly:
        if not db_path.exists():
            raise FileNotFoundError(f"数据库不存在: {db_path}")
        uri = f"file:{db_path.as_posix()}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=timeout or config.SQLITE_TIMEOUT_S)
    else:
        # 运行时判断：环境变量可能在 import 之后才被设置（测试的隔离目录、包装脚本），
        # 只看 import 时算出来的 HOME_EXPLICIT 会误杀。
        explicit = bool(os.environ.get("PALACE_HOME")) or config.HOME_EXPLICIT
        if not db_path.exists() and not create and not explicit:
            raise FileNotFoundError(
                f"数据库不存在，且没有设置 PALACE_HOME：{db_path}\n"
                "  要么显式设置 PALACE_HOME 指向你的数据目录，"
                "要么跑 `palace setup` / `palace init` 建库。"
            )
        db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(db_path), timeout=timeout or config.SQLITE_TIMEOUT_S)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute(f"PRAGMA busy_timeout={config.BUSY_TIMEOUT_MS}")
    if not readonly:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
    return con


def _migration_files() -> list[Path]:
    if not config.MIGRATIONS.exists():
        return []
    return sorted(p for p in config.MIGRATIONS.glob("*.sql") if p.is_file())


def current_version(con: sqlite3.Connection) -> int:
    try:
        row = con.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()
        return int(row["v"] or 0)
    except sqlite3.OperationalError:
        return 0


def apply_migrations(con: sqlite3.Connection, *, verbose: bool = False) -> list[str]:
    """按文件名顺序应用未执行的迁移。幂等。"""
    applied: list[str] = []
    files = _migration_files()
    if not files:
        msg = (
            f"找不到迁移文件（{config.MIGRATIONS}）。"
            "正常情况下它们应该跟着包一起装（palace/migrations/*.sql）；"
            "源码安装请用 pip install -e .，或确认 palace/migrations/ 目录在。"
        )
        print(msg, file=sys.stderr, flush=True)
        if current_version(con) == 0:
            raise FileNotFoundError(msg)  # 空库还没迁移：不能假装"已是最新"
        return applied
    have = current_version(con)
    for f in files:
        try:
            ver = int(f.stem.split("_", 1)[0])
        except ValueError:
            continue
        if ver <= have:
            continue
        sql = f.read_text(encoding="utf-8")
        with con:  # 一个迁移一个事务
            con.executescript(sql)
            con.execute(
                "INSERT OR REPLACE INTO schema_version(version, applied_at) VALUES (?, ?)",
                (ver, int(time.time())),
            )
        applied.append(f.name)
        if verbose:
            # 必须走 stderr：stdout 是 JSON-RPC 通道，往里写日志会让客户端首连失败
            print(f"  迁移 {f.name} -> v{ver}", file=sys.stderr, flush=True)
    return applied


def integrity_check(con: sqlite3.Connection) -> str:
    return con.execute("PRAGMA integrity_check").fetchone()[0]


def foreign_key_violations(con: sqlite3.Connection) -> list[sqlite3.Row]:
    return con.execute("PRAGMA foreign_key_check").fetchall()


def table_counts(con: sqlite3.Connection) -> dict[str, int]:
    tables = [
        r["name"]
        for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    out: dict[str, int] = {}
    for t in tables:
        out[t] = con.execute(f"SELECT COUNT(*) AS n FROM {t}").fetchone()["n"]
    return out


def wal_size(db_path: Path | None = None) -> int:
    p = Path(db_path or config.DB)
    w = p.with_suffix(p.suffix + "-wal")
    return w.stat().st_size if w.exists() else 0
