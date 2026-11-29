"""LLM 客户端：一个函数，严格失败，不兜底。

纪律（来自旧系统的伤）：
- 失败就抛错，绝不用原文/截断当结果写库
- 超时 60 秒，重试 2 次（指数退避）
- key 只从文件或环境变量读，不落日志
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import config

KEY_FILE = config.DATA / "llm_key.txt"

# 运行时配置：环境变量 > data/settings.json > 内置默认
_s = config.load_settings().get("llm", {}) if isinstance(config.load_settings(), dict) else {}
ENDPOINT = os.environ.get("PALACE_LLM_ENDPOINT") or _s.get("base_url") or config.LLM_ENDPOINT
MODEL = os.environ.get("PALACE_LLM_MODEL") or _s.get("model") or config.LLM_MODEL


def has_key() -> bool:
    """有没有配 key（不抛异常，供状态展示用）。"""
    import os

    if os.environ.get("PALACE_LLM_KEY"):
        return True
    return KEY_FILE.exists() and KEY_FILE.read_text(encoding="utf-8").strip() != ""


def api_key() -> str:
    import os

    if os.environ.get("PALACE_LLM_KEY"):
        return os.environ["PALACE_LLM_KEY"].strip()
    for p in (KEY_FILE,):
        if p.exists():
            return p.read_text(encoding="utf-8").strip()
    raise RuntimeError("没有 LLM key（放 data/llm_key.txt 或设 PALACE_LLM_KEY）")


def _strip_fence(text: str) -> str:
    t = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    return m.group(1).strip() if m else t


def chat_json(system: str, user: str, *, timeout: int | None = None, retries: int = 2):
    """调 LLM，返回解析后的 JSON。失败抛异常，不返回兜底内容。"""
    key = api_key()
    payload = json.dumps(
        {
            "model": MODEL,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
        },
        ensure_ascii=False,
    ).encode("utf-8")

    last_err: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(
            ENDPOINT,
            data=payload,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout or config.LLM_TIMEOUT_SECONDS) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            content = body["choices"][0]["message"]["content"]
            return json.loads(_strip_fence(content))
        except (urllib.error.URLError, TimeoutError, OSError, KeyError, json.JSONDecodeError) as e:
            last_err = e
            if attempt < retries:
                time.sleep(2 * (attempt + 1))
                continue
            raise RuntimeError(f"LLM 调用失败: {type(e).__name__}: {e}") from e
    raise RuntimeError(f"LLM 调用失败: {last_err}")


def usage_last(body: dict) -> dict:
    return body.get("usage", {}) if isinstance(body, dict) else {}
