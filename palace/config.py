"""配置：唯一来源。代码里不许再出现盘符路径或 URL 字面量。

一个库一个 AI（D01）：每个 owner 一个库，物理分开。
  PALACE_OWNER=<名字>  → data/<名字>.db + data/raw/<名字>/
不设时：有现成库就用第一个，否则用 "default"。
多库场景（采集/加工两库）用 PALACE_OWNERS=a,b 指定。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

NAME = "记忆宫殿"
# 仅用于展示；真实的库版本以 schema_version 表为准（见 db.current_version）
# 改 migrations/ 时记得一起改这里，否则 describe 会显示旧号
SCHEMA_VERSION = 11

# 成卡：一个情节最多切出几个事件（超过就按大小合并相邻的，防一张卡被切碎）
MAX_EVENTS_PER_EPISODE = 5

# 根目录：优先环境变量；没设时用 ~/.palace（旧部署的目录若存在则用它）
_home_env = os.environ.get("PALACE_HOME")
# 有没有显式指定数据目录。没指定时只允许读，不允许"顺手建一个新库"——
# 2026-11-28 就是常驻进程没带这个变量，落到默认目录新建了一个空库，
# 消费端每 30 秒崩一次、看了一晚上日志。
HOME_EXPLICIT = bool(_home_env)
if _home_env:
    HOME = Path(_home_env).resolve()
else:
    # 不用任何"作者机器"路径做兜底：静默指到别人目录比报错更糟。
    # 想沿用旧部署目录，自己设 PALACE_LEGACY_HOME。
    _legacy = os.environ.get("PALACE_LEGACY_HOME")
    HOME = Path(_legacy).resolve() if _legacy else (Path.home() / ".palace").resolve()
    sys.stderr.write(
        f"[palace] 警告：没有设置 PALACE_HOME，使用默认目录 {HOME}；"
        "在这个状态下不会新建库（防止连错库），请显式设置 PALACE_HOME。\n"
    ) if sys.stderr is not None else None

DATA = HOME / "data"
_KNOWN_NON_OWNER = {"palace"}


def _detect_owners() -> tuple[str, ...]:
    """data/ 下已有的 owner 库。代码里不写死任何 owner 名。"""
    if not DATA.exists():
        return ()
    found = []
    for p in DATA.glob("*.db"):
        stem = p.stem
        if stem in _KNOWN_NON_OWNER or stem.endswith("-backup"):
            continue
        found.append(stem)
    return tuple(sorted(found))


# 谁在用这个库（D01）
OWNERS = tuple(
    x.strip() for x in os.environ.get("PALACE_OWNERS", "").split(",") if x.strip()
) or _detect_owners()
OWNER = (
    os.environ.get("PALACE_OWNER") or (OWNERS[0] if OWNERS else "default")
).strip().lower()
OWNER_NAMES: dict[str, str] = {}

RAW_ROOT = DATA / "raw"
RAW_PENDING_NAME = "pending"
RAW_REFINED_NAME = "refined"
RAW = RAW_ROOT / OWNER
RAW_PENDING = RAW / RAW_PENDING_NAME
RAW_REFINED = RAW / RAW_REFINED_NAME
BACKUPS = DATA / "backups"
LOGS = DATA / "logs"
DB = DATA / f"{OWNER}.db"
BACKUP_DB = DATA / f"{OWNER}-backup.db"
MODE_FILE = DATA / "db_mode.txt"
SETTINGS_FILE = DATA / "settings.json"


def load_settings() -> dict:
    """运行时配置（模型地址/模型名/向量方式）。坏了就当空的，不拦启动。"""
    try:
        import json

        doc = json.loads(SETTINGS_FILE.read_text(encoding="utf-8-sig"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(doc: dict) -> None:
    import json

    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(
        json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def current_db() -> Path:
    """当前写库：正常是 {owner}.db；备份库模式下是 {owner}-backup.db。"""
    try:
        mode = MODE_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        mode = ""
    if mode == "backup" and BACKUP_DB.exists():
        return BACKUP_DB
    return DB


def db_mode() -> str:
    try:
        m = MODE_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        m = ""
    return m if m in ("master", "backup") else "master"
# 迁移文件位置：优先包内 palace/migrations（wheel 装出来只有这一份），
# 再退回包根的 migrations/（源码/插件安装的老布局）。
# 以前只认包根，结果 `pip install .` 装完包里没有 SQL，建库直接失败。
_MIG_CANDS = [
    Path(__file__).resolve().parent / "migrations",
    Path(__file__).resolve().parent.parent / "migrations",
]
MIGRATIONS = next((p for p in _MIG_CANDS if p.exists()), _MIG_CANDS[0])
IMPORT = HOME / "import"

# 运行参数
BUSY_TIMEOUT_MS = 30_000
SQLITE_TIMEOUT_S = 30.0
HEARTBEAT_SECONDS = 30
TICK_BUDGET_SECONDS = 8 * 60
LLM_TIMEOUT_SECONDS = 60
EMBED_TIMEOUT_SECONDS = 30

# LLM（key 在 data/llm_key.txt 或环境变量 PALACE_LLM_KEY）
LLM_ENDPOINT = os.environ.get("PALACE_LLM_ENDPOINT", "https://api.deepseek.com/v1/chat/completions")
LLM_MODEL = os.environ.get("PALACE_LLM_MODEL", "deepseek-chat")
LLM_KEY_FILE = DATA / "llm_key.txt"


def db_for(owner: str) -> Path:
    """某个主人的库路径。当前主人跟随 DB（测试会覆盖 DB，别写死）。"""
    if owner == OWNER:
        return DB
    return DATA / f"{owner}.db"


def raw_for(owner: str) -> Path:
    if owner == OWNER:
        return RAW
    return RAW_ROOT / owner


def ensure_dirs() -> None:
    for p in (DATA, RAW, RAW_PENDING, RAW_REFINED, RAW_ROOT, BACKUPS, LOGS, MIGRATIONS, IMPORT):
        p.mkdir(parents=True, exist_ok=True)


def describe() -> str:
    """启动时打印实际生效值，避免"改了配置不生效"。"""
    return "\n".join(
        [
            f"主人     : {OWNER_NAMES.get(OWNER, OWNER)}（{OWNER}）",
            f"根目录   : {HOME}",
            f"数据库   : {DB}",
            f"原料目录 : {RAW}",
            f"备份目录 : {BACKUPS}",
            f"迁移目录 : {MIGRATIONS}",
            f"schema   : v{SCHEMA_VERSION}",
            f"python   : {sys.version.split()[0]}",
        ]
    )


if __name__ == "__main__":
    print(describe())
