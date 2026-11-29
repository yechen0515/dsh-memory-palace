"""给测试提供隔离的临时 PALACE_HOME（原来缺这个，13 个用例全报 fixture 'tmp' not found）。"""
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture()
def tmp(tmp_path, monkeypatch):
    """一个干净的 PALACE_HOME，测试结束后丢弃。"""
    home = tmp_path / "palace_home"
    (home / "data").mkdir(parents=True)
    monkeypatch.setenv("PALACE_HOME", str(home))
    monkeypatch.setenv("PALACE_OWNER", "default")
    # 让 config 的模块级常量跟着改
    from palace import config

    monkeypatch.setattr(config, "HOME", home, raising=False)
    # 测试用的是隔离目录，对本进程来说它就是"显式指定的家"
    monkeypatch.setattr(config, "HOME_EXPLICIT", True, raising=False)
    monkeypatch.setattr(config, "DATA", home / "data", raising=False)
    monkeypatch.setattr(config, "DB", home / "data" / "default.db", raising=False)
    monkeypatch.setattr(config, "RAW_ROOT", home / "data" / "raw", raising=False)
    monkeypatch.setattr(config, "RAW", home / "data" / "raw" / "default", raising=False)
    monkeypatch.setattr(config, "BACKUPS", home / "data" / "backups", raising=False)
    monkeypatch.setattr(config, "LOGS", home / "data" / "logs", raising=False)
    monkeypatch.setattr(config, "RAW_PENDING", home / "data" / "raw" / "default" / "pending", raising=False)
    monkeypatch.setattr(config, "RAW_REFINED", home / "data" / "raw" / "default" / "refined", raising=False)
    # 迁移文件在包里（palace/migrations），不是包根——2026-11-29 搬进去的
    monkeypatch.setattr(config, "MIGRATIONS", ROOT / "palace" / "migrations", raising=False)
    (home / "data" / "raw" / "default" / "pending").mkdir(parents=True, exist_ok=True)
    (home / "data" / "raw" / "default" / "refined").mkdir(parents=True, exist_ok=True)
    return home
