"""一键上手：终端向导 + 安装执行器（GUI 也复用这里的 perform_install）。

终端版对完全不懂电脑的人：每一步解释"这是什么、去哪拿、不填会怎样"。
窗口版（quickstart_gui）只负责收集同样三样东西，安装逻辑完全一样。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from . import providers

DEFAULT_HOME = Path(os.path.expanduser("~")) / ".dsh" / "palace"


def _say(msg: str = "") -> None:
    print(msg)


def _ask(prompt: str, default: str = "") -> str:
    hint = f"（直接回车 = {default}）" if default else ""
    try:
        got = input(f"{prompt}{hint}\n> ").strip()
    except EOFError:
        got = ""
    return got or default


def _choose(title: str, items: list[tuple[str, dict]], default: str) -> str:
    _say(f"\n{title}")
    keys = [k for k, _ in items]
    for i, (k, v) in enumerate(items, 1):
        mark = "  ← 默认" if k == default else ""
        _say(f"  {i}. {v.get('label', k)}{mark}")
    while True:
        got = _ask("输入编号", str(keys.index(default) + 1) if default in keys else "1")
        if got.isdigit() and 1 <= int(got) <= len(keys):
            return keys[int(got) - 1]
        _say("  没看懂这个输入，输入上面的数字就行。")


# ---------------------------------------------------------------- 连接测试


def probe_llm(base_url: str, model: str, key: str) -> tuple[bool, str]:
    """真发一次最小请求，验证 key 和模型名。返回 (成功, 给人看的原因)。"""
    body = json.dumps(
        {"model": model, "messages": [{"role": "user", "content": "回复一个字：好"}], "max_tokens": 4},
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            doc = json.loads(resp.read().decode("utf-8"))
        if doc.get("choices"):
            return True, "通了"
        return False, f"返回里没有回复内容：{str(doc)[:120]}"
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:160]
        except OSError:
            pass
        if e.code == 401:
            return False, "key 不对（或这个 key 没开通这个模型）"
        if e.code == 404:
            return False, f"地址或模型名不对（404）。服务器说：{detail}"
        if e.code == 429:
            return False, "调用太频繁或余额不足（429）"
        return False, f"HTTP {e.code}：{detail}"
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return False, f"连不上这个地址（{type(e).__name__}）。检查网络，或者地址填错了"


def probe_embed(base_url: str, model: str, key: str) -> tuple[bool, str]:
    body = json.dumps({"model": model, "input": ["测试"]}, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(base_url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            doc = json.loads(resp.read().decode("utf-8"))
        data = doc.get("data")
        if isinstance(data, list) and data and data[0].get("embedding"):
            return True, f"通了，向量维度 {len(data[0]['embedding'])}"
        return False, f"返回格式不认识：{str(doc)[:120]}"
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return False, "key 不对（或没开通这个向量模型）"
        if e.code == 404:
            return False, "地址或模型名不对（404）"
        return False, f"HTTP {e.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return False, f"连不上。本地模型要先启动服务（{type(e).__name__}）"


# ---------------------------------------------------------------- 安装执行器


def perform_install(
    *,
    llm_provider: str,
    llm_key: str = "",
    llm_model: str | None = None,
    embed_mode: str = "skip",
    embed_key: str = "",
    embed_base: str | None = None,
    embed_model: str | None = None,
    home: str | None = None,
    schedule: bool = True,
    log: Callable[[str], None] = print,
) -> dict:
    """真正干活的入口：写配置、建目录、建库、可选注册定时。返回结果摘要。"""
    preset = providers.llm(llm_provider)
    if not preset:
        raise ValueError(f"不认识的模型预设：{llm_provider}")

    home_p = Path(home or DEFAULT_HOME).expanduser().resolve()
    data = home_p / "data"
    data.mkdir(parents=True, exist_ok=True)

    model = llm_model or preset["model"]
    settings: dict = {
        "llm": {"provider": llm_provider, "base_url": preset["base_url"], "model": model},
        "embed": {},
    }

    epreset: dict = {}
    if embed_mode and embed_mode != "skip":
        epreset = providers.embed(embed_mode)
        if not epreset:
            raise ValueError(f"不认识的向量预设：{embed_mode}")
        base = embed_base or epreset["base_url"]
        emodel = embed_model or epreset["model"]
        settings["embed"] = {"provider": embed_mode, "base_url": base, "model": emodel}
        if epreset.get("needs_key") and embed_key:
            (data / "embed_key.txt").write_text(embed_key.strip() + "\n", encoding="utf-8")

    (data / "settings.json").write_text(
        json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if llm_key:
        (data / "llm_key.txt").write_text(llm_key.strip() + "\n", encoding="utf-8")

    log(f"配置写入：{data / 'settings.json'}")
    log(f"精炼模型：{preset['label']}（{model}）")
    if epreset:
        log(f"向量：{settings['embed']['model']} @ {settings['embed']['base_url']}")
    else:
        log("向量：已跳过（只用关键词搜索）")

    # 建库/建目录/口令/定时，全部交给 setup（子进程，环境干净）
    env = {**os.environ, "PALACE_HOME": str(home_p), "PYTHONIOENCODING": "utf-8"}
    setup_cmd = [sys.executable, "-m", "palace.cli", "setup"]
    if schedule:
        setup_cmd.append("--schedule")
    r = subprocess.run(
        setup_cmd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    for line in (r.stdout or "").splitlines():
        log("  " + line)
    if r.returncode != 0:
        tail = "\n".join((r.stderr or "").splitlines()[-8:])
        raise RuntimeError(f"setup 失败（exit {r.returncode}）：\n{tail}")

    return {"ok": True, "home": str(home_p), "schedule": bool(schedule), "embed": bool(epreset)}


# ---------------------------------------------------------------- 终端向导


def run(
    *,
    llm_provider: str | None = None,
    llm_key: str | None = None,
    llm_model: str | None = None,
    embed_mode: str | None = None,
    embed_key: str | None = None,
    embed_base: str | None = None,
    embed_model: str | None = None,
    home: str | None = None,
    assume_yes: bool = False,
    schedule: bool = True,
) -> int:
    interactive = sys.stdin.isatty() and not (llm_key and embed_mode and home)

    _say("=" * 56)
    _say("记忆宫殿 · 三分钟装好")
    _say("=" * 56)
    _say(
        "\n这个工具是给 AI 用的“长期记忆”：它会把你们的对话存成一个个小卡片，\n"
        "以后 AI 能翻回来说“我们之前聊过这个”。\n\n"
        "你只需要准备三样东西，其他的我来配。"
    )

    # ---------- 1. 精炼模型 ----------
    _say("\n" + "-" * 56)
    _say("第 1 样：精炼用的 AI 模型")
    _say("“精炼”就是把聊天精简成卡片。这一步要调用一家模型服务，按用量收费，一般一天几分钱。")
    if not llm_provider:
        llm_provider = (
            _choose("选一家（不确定就选第 1 个 DeepSeek）：", providers.llm_choices(), "deepseek")
            if interactive
            else "deepseek"
        )
    preset = providers.llm(llm_provider)
    if not preset:
        _say(f"没有这个预设：{llm_provider}")
        return 2
    _say(f"\n你选了：{preset['label']}")
    _say(f"  API 地址：{preset['base_url']}")
    _say(f"  模型名  ：{preset['model']}")
    if preset.get("key_url"):
        _say(f"  Key 去哪拿：{preset['key_url']}")
        _say("  （打开上面网址，注册 → 找 API Keys → 新建 → 复制那一长串）")

    if not llm_key and interactive:
        _say("\n把复制到的 key 粘贴到这里，然后按回车：")
        llm_key = input("> ").strip()
    model = llm_model or preset["model"]

    if llm_key:
        _say("\n正在试一下这个 key 能不能用……")
        ok, why = probe_llm(preset["base_url"], model, llm_key)
        _say(("  ✅ " if ok else "  ⚠️ ") + why)
        if not ok and interactive and not assume_yes:
            _say("  可以先去把 key 搞定再继续；也可以先装好、以后再改。")
            if _ask("  继续吗？输入 y 继续，直接回车也继续", "y").lower() not in ("y", "yes", "是", ""):
                return 1
    else:
        _say("\n没填 key：装完也能用，但没有“精炼成卡片”这一步。以后跑 quickstart 补上即可。")

    # ---------- 2. 向量 ----------
    _say("\n" + "-" * 56)
    _say("第 2 样：向量（让 AI 能“按意思”找记忆，而不是只按关键词）")
    if not embed_mode:
        embed_mode = (
            _choose("选一个（不确定就选第 1 个，最省事）：", providers.embed_choices(), "siliconflow")
            if interactive
            else "siliconflow"
        )
    epreset = providers.embed(embed_mode) if embed_mode != "skip" else {}
    if embed_mode == "skip" or not epreset:
        _say("\n跳过向量：记忆照样能用，只是只能用关键词搜。")
        epreset = {}
    else:
        _say(f"\n你选了：{epreset['label']}")
        _say(f"  API 地址：{epreset['base_url']}")
        _say(f"  模型名  ：{epreset['model']}")
        if epreset.get("needs_key"):
            if epreset.get("key_url"):
                _say(f"  Key 去哪拿：{epreset['key_url']}")
            if not embed_key and interactive:
                if _ask("直接用第 1 步那个 key 吗？", "y").lower() in ("y", "yes", "是", ""):
                    embed_key = llm_key or ""
                else:
                    _say("粘贴向量服务的 key，然后回车：")
                    embed_key = input("> ").strip()
        else:
            _say("\n本地模型不需要 key —— 但要先启动服务（例如 Ollama：ollama pull bge-m3）。")
            if interactive:
                embed_base = _ask("本地向量地址", embed_base or epreset["base_url"])
                embed_model = _ask("本地模型名", embed_model or epreset["model"])
            epreset = dict(epreset, base_url=embed_base or epreset["base_url"])
            epreset["model"] = embed_model or epreset["model"]

        _say("\n正在试一下向量服务……")
        ok, why = probe_embed(epreset["base_url"], epreset["model"], embed_key or "")
        _say(("  ✅ " if ok else "  ⚠️ ") + why)
        if not ok:
            _say("  不影响安装：没有向量就退化成关键词搜索，以后配好了再跑 daily 会补上。")

    # ---------- 3. 存放位置 ----------
    _say("\n" + "-" * 56)
    _say("第 3 样：记忆库放哪")
    _say("这是存你全部对话原文和卡片的地方。默认放在用户目录下，不用改。")
    _say("注意：这一整个文件夹就是你的“记忆本体”，**别删、要备份**。")
    if not home:
        home = _ask("\n存放目录", str(DEFAULT_HOME)) if interactive else str(DEFAULT_HOME)

    _say("\n" + "=" * 56)
    _say("开始安装……")
    try:
        res = perform_install(
            llm_provider=llm_provider,
            llm_key=llm_key or "",
            llm_model=model,
            embed_mode=embed_mode,
            embed_key=embed_key or "",
            embed_base=embed_base,
            embed_model=embed_model,
            home=home,
            schedule=schedule,
            log=_say,
        )
    except Exception as e:  # noqa: BLE001
        _say(f"\n出错了：{e}")
        _say("把上面这段发给作者，能定位。")
        return 1

    _say("\n" + "=" * 56)
    _say("装好了。现在这样用：")
    _say(f"  1) 记忆库在：{res['home']}")
    _say("  2) 重开一次 DSH（关掉再打开），AI 就会多出三个记忆工具")
    _say("  3) 之后每天自动整理；想立刻整理：")
    _say(f"     set PALACE_HOME={res['home']}")
    _say("     python -m palace.cli daily")
    _say("\n不想要了：删掉上面那个目录就行（先备份！）")
    return 0
