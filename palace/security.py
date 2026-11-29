"""口令保护：危险操作（恢复）需要口令。

存储：data/security.json
算法：PBKDF2-HMAC-SHA256，20 万次迭代，随机盐
环境变量 PALACE_PASSPHRASE 可直接提供口令（自动化/测试用）
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path

from . import config

SEC_FILE = config.DATA / "security.json"
ITERATIONS = 200_000
MIN_LEN = 6


def _load() -> dict:
    if not SEC_FILE.exists():
        return {}
    try:
        return json.loads(SEC_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def _hash(passphrase: str, salt_hex: str) -> str:
    salt = bytes.fromhex(salt_hex)
    return hashlib.pbkdf2_hmac(
        "sha256", passphrase.encode("utf-8"), salt, ITERATIONS
    ).hex()


def local_restore_ok() -> bool:
    """本机恢复是否可用：条件只有一个——security.json 就在本机。

    能读到这个文件的人，本来就能直接读写库，所以不设额外门槛；
    调用方必须用 --local / allow_local 明确表态，不能默认走这条路。
    """
    return SEC_FILE.exists()


def has_passphrase() -> bool:
    return bool(_load().get("passphrase_hash"))


def set_passphrase(passphrase: str, force: bool = False) -> dict:
    if not passphrase or len(passphrase) < MIN_LEN:
        raise ValueError(f"口令至少 {MIN_LEN} 位")
    if has_passphrase() and not force:
        raise RuntimeError("已经设置过口令；要重设加 force")
    salt = secrets.token_hex(16)
    data = {
        "algo": "pbkdf2-sha256",
        "iterations": ITERATIONS,
        "salt": salt,
        "passphrase_hash": _hash(passphrase, salt),
        "updated_at": int(__import__("time").time()),
    }
    SEC_FILE.parent.mkdir(parents=True, exist_ok=True)
    SEC_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "set": True}


def check_passphrase(passphrase: str) -> bool:
    if not passphrase:
        return False
    doc = _load()
    salt = doc.get("salt")
    expected = doc.get("passphrase_hash")
    if not salt or not expected:
        return False
    return hmac.compare_digest(_hash(passphrase, salt), expected)


def require(passphrase: str) -> None:
    if not has_passphrase():
        raise RuntimeError("还没有设置口令：先跑 palace passphrase --set --value <口令>")
    env = os.environ.get("PALACE_PASSPHRASE")
    if env and not passphrase:
        passphrase = env
    if not check_passphrase(passphrase):
        raise PermissionError("口令不正确")


# ── 管理口令（WebUI 管理页用；和恢复口令分开存）─────────
ADMIN_MIN_LEN = 6


def has_admin() -> bool:
    return bool(_load().get("admin_hash"))


def set_admin(password: str, force: bool = False) -> dict:
    if not password or len(password) < ADMIN_MIN_LEN:
        raise ValueError(f"管理口令至少 {ADMIN_MIN_LEN} 位")
    if has_admin() and not force:
        raise RuntimeError("已经设置过管理口令；要重设加 force")
    doc = _load()
    salt = secrets.token_hex(16)
    doc.update(
        {
            "admin_algo": "pbkdf2-sha256",
            "admin_iterations": ITERATIONS,
            "admin_salt": salt,
            "admin_hash": _hash(password, salt),
            "admin_updated_at": int(__import__("time").time()),
        }
    )
    SEC_FILE.parent.mkdir(parents=True, exist_ok=True)
    SEC_FILE.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "set": True}


def check_admin(password: str) -> bool:
    if not password:
        return False
    doc = _load()
    salt = doc.get("admin_salt")
    expected = doc.get("admin_hash")
    if not salt or not expected:
        return False
    return hmac.compare_digest(_hash(password, salt), expected)


def generate_password(groups: int = 4, size: int = 4) -> str:
    """生成强口令：字母数字，四组，连字符分隔。"""
    alphabet = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "-".join("".join(secrets.choice(alphabet) for _ in range(size)) for _ in range(groups))


# ── 切换口令（v2 D16：主机↔备份库，只能手动 + 口令）─────
SWITCH_MIN_LEN = 6


def has_switch() -> bool:
    return bool(_load().get("switch_hash"))


def set_switch(password: str, force: bool = False) -> dict:
    if not password or len(password) < SWITCH_MIN_LEN:
        raise ValueError(f"切换口令至少 {SWITCH_MIN_LEN} 位")
    if has_switch() and not force:
        raise RuntimeError("已经设置过切换口令；要重设加 force")
    doc = _load()
    salt = secrets.token_hex(16)
    doc.update(
        {
            "switch_algo": "pbkdf2-sha256",
            "switch_iterations": ITERATIONS,
            "switch_salt": salt,
            "switch_hash": _hash(password, salt),
            "switch_updated_at": int(__import__("time").time()),
        }
    )
    SEC_FILE.parent.mkdir(parents=True, exist_ok=True)
    SEC_FILE.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "set": True}


def check_switch(password: str) -> bool:
    if not password:
        return False
    doc = _load()
    salt = doc.get("switch_salt")
    expected = doc.get("switch_hash")
    if not salt or not expected:
        return False
    return hmac.compare_digest(_hash(password, salt), expected)


# ── 切换口令失败锁定（v2 六：连错 3 次锁 5 分钟）───
FAIL_FILE = config.DATA / "switch-fails.json"
LOCK_SECONDS = 300
MAX_FAILS = 3


def _fails_load() -> dict:
    try:
        return json.loads(FAIL_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"count": 0, "until": 0}


def switch_locked_seconds() -> int:
    import time

    d = _fails_load()
    return max(0, int(d.get("until", 0)) - int(time.time()))


def record_switch_fail() -> dict:
    import time

    d = _fails_load()
    d["count"] = int(d.get("count", 0)) + 1
    if d["count"] >= MAX_FAILS:
        d["count"] = 0
        d["until"] = int(time.time()) + LOCK_SECONDS
    try:
        FAIL_FILE.parent.mkdir(parents=True, exist_ok=True)
        FAIL_FILE.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return d


def clear_switch_fails() -> None:
    try:
        FAIL_FILE.unlink(missing_ok=True)
    except OSError:
        pass
