"""旧数据导入：扫描（只读）。

扫三类来源，出报告：能导多少、重复多少、要花多少 token。
绝不写主库；只写 import/reports/ 下的报告文件。

用法：
    palace import scan                 # 扫默认旧宫殿
    palace import scan --source <旧数据目录>
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from . import config

OLD_ROOT = Path(os.environ.get("PALACE_OLD_SOURCE", "")) if os.environ.get("PALACE_OLD_SOURCE") else None

# 校准值：6000 字输入 → 3401 tokens；输出 317 tokens（8 条观察）
CHARS_PER_INPUT_TOKEN = 1.765
OUTPUT_TOKENS_PER_6000_CHARS = 317
GAP_SECONDS = 45 * 60
MAX_TURNS = 20

# 价格（元/百万 tokens，deepseek-chat 官方现价）
PRICE_INPUT = 1.0
PRICE_OUTPUT = 2.0

RAW_HEADER = re.compile(r"^###\s+([\d.]+)\s+\[(\w+)\]\s*$")
FM_FIELD = re.compile(r"^(对话ID|生成时间|生成模型|版本|主题域|L1路径):\s*(.+)$")


def _iter_files(root: Path, patterns=("*.md",), suffix=None):
    """遍历文件，跳过备份目录与超长路径错误。"""
    if not root.exists():
        return
    for dirpath, dirnames, filenames in os.walk(root, onerror=lambda e: None):
        dirnames[:] = [d for d in dirnames if d not in ("backups", "backup_20260814", "backup_20261115_preA")]
        for fn in filenames:
            p = Path(dirpath) / fn
            if not patterns:
                yield p
                continue
            if suffix:
                if p.suffix.lower() != suffix:
                    continue
            elif not any(p.match(pat) for pat in patterns):
                continue
            yield p


def _read(path: Path, limit: int | None = None) -> str:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            return fh.read() if limit is None else fh.read(limit)
    except OSError:
        return ""


def scan_raw_dir(root: Path) -> dict:
    """A：对话原文（旧格式 ### epoch [speaker]，另有少量新格式）"""
    out = {
        "files": 0, "turns": 0, "chars": 0, "episodes": 0,
        "old_format_files": 0, "new_format_files": 0, "unparsable": 0, "samples": [],
    }
    for p in _iter_files(root, ("*.md",)):
        text = _read(p)
        if not text:
            continue
        out["files"] += 1
        out["chars"] += len(text)
        turns = []
        for line in text.splitlines():
            m = RAW_HEADER.match(line.strip())
            if m:
                turns.append(float(m.group(1)))
        if not turns:
            if "## 用户" in text or "## 助手" in text:
                out["new_format_files"] += 1
            else:
                out["unparsable"] += 1
                if len(out["samples"]) < 5:
                    out["samples"].append({"file": p.name, "reason": "未识别到 ### 时间戳 [speaker]"})
            continue
        out["old_format_files"] += 1
        out["turns"] += len(turns)
        # 按 45 分钟间隔 / 20 轮上限估情节数
        ep, cur = 0, 0
        prev = None
        for t in turns:
            if cur and (t - prev > GAP_SECONDS or cur >= MAX_TURNS):
                ep += 1
                cur = 0
            cur += 1
            prev = t
        if cur:
            ep += 1
        out["episodes"] += ep
    return out


def scan_refined_dir(root: Path) -> dict:
    """B：精炼产物（带 frontmatter）"""
    out = {
        "files": 0, "chars": 0, "conv_ids": set(), "dup_groups": 0, "dup_files": 0,
        "with_l2": 0, "with_l3": 0, "with_l4": 0, "cards": 0, "episodes": 0,
        "parse_fail": 0, "samples": [],
    }
    ids: dict[str, int] = {}
    for p in _iter_files(root, ("*.md",)):
        text = _read(p)
        if not text:
            continue
        out["files"] += 1
        out["chars"] += len(text)
        fm = {}
        for line in text.splitlines()[:20]:
            m = FM_FIELD.match(line.strip())
            if m:
                fm[m.group(1)] = m.group(2).strip()
        cid = fm.get("对话ID")
        if not cid:
            out["parse_fail"] += 1
            if len(out["samples"]) < 5:
                out["samples"].append({"file": p.name, "reason": "缺 frontmatter 对话ID"})
            continue
        out["conv_ids"].add(cid)
        ids[cid] = ids.get(cid, 0) + 1
        if "## L2" in text:
            out["with_l2"] += 1
        if "## L3" in text:
            out["with_l3"] += 1
        if "## L4" in text:
            out["with_l4"] += 1
        out["cards"] += len(re.findall(r"^###\s*卡片\s*\d+", text, re.M))
        out["episodes"] += 1  # 一个精炼产物 ≈ 一个情节
    out["dup_groups"] = sum(1 for v in ids.values() if v > 1)
    out["dup_files"] = sum(v - 1 for v in ids.values() if v > 1)
    out["conv_ids"] = len(out["conv_ids"])
    return out


def _classify_jsonl(path: Path, sample_lines: int = 400) -> dict:
    """抽样判断 trajectory 文件里有多少可回收的对话文本。

    真正的对话文本在：
      prompt.submitted.data.prompt          -> 用户输入
      model.completed.data.assistantTexts   -> 助手回答
    其余（messages/systemPrompt）是重复上下文，不计入。
    """
    stats = {"type_counts": {}, "text_chars": 0, "total_chars": 0, "lines": 0}
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if i >= sample_lines:
                    break
                stats["lines"] += 1
                stats["total_chars"] += len(line)
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                t = ev.get("type", "?")
                stats["type_counts"][t] = stats["type_counts"].get(t, 0) + 1
                data = ev.get("data") or {}
                if t == "prompt.submitted":
                    p = data.get("prompt")
                    if isinstance(p, str):
                        stats["text_chars"] += len(p)
                elif t == "model.completed":
                    at = data.get("assistantTexts")
                    if isinstance(at, list):
                        stats["text_chars"] += sum(len(x) for x in at if isinstance(x, str))
                    elif isinstance(at, str):
                        stats["text_chars"] += len(at)
    except OSError:
        return stats
    return stats


def scan_openclaw_dir(root: Path) -> dict:
    """C：OpenClaw 归档（md 日记 / json 索引 / jsonl trajectory / txt）"""
    out = {
        "md": {"files": 0, "chars": 0, "episodes": 0},
        "json": {"files": 0, "chars": 0},
        "jsonl": {"files": 0, "chars": 0, "sampled_lines": 0, "sample_text_chars": 0, "ratio": None, "types": {}},
        "txt": {"files": 0, "chars": 0},
        "unreadable": 0,
    }
    for p in _iter_files(root, ()):
        try:
            size = p.stat().st_size
        except OSError:
            out["unreadable"] += 1
            continue
        suffix = p.suffix.lower()
        if suffix == ".md":
            text = _read(p)
            out["md"]["files"] += 1
            out["md"]["chars"] += len(text)
            out["md"]["episodes"] += max(1, len(text) // 6000) if text else 0
        elif suffix == ".json":
            out["json"]["files"] += 1
            out["json"]["chars"] += size
        elif suffix == ".jsonl":
            out["jsonl"]["files"] += 1
            out["jsonl"]["chars"] += size
            if out["jsonl"]["sampled_lines"] < 1200:
                st = _classify_jsonl(p)
                out["jsonl"]["sampled_lines"] += st["lines"]
                out["jsonl"]["sample_text_chars"] += st["text_chars"]
                for k, v in st["type_counts"].items():
                    out["jsonl"]["types"][k] = out["jsonl"]["types"].get(k, 0) + v
        elif suffix == ".txt":
            out["txt"]["files"] += 1
            out["txt"]["chars"] += size
        else:
            out["unreadable"] += 1
    if out["jsonl"]["sampled_lines"]:
        out["jsonl"]["ratio"] = round(out["jsonl"]["sample_text_chars"] / out["jsonl"]["sampled_lines"], 2)
    return out


def _cost(chars: int) -> dict:
    in_tokens = chars / CHARS_PER_INPUT_TOKEN
    out_tokens = (chars / 6000) * OUTPUT_TOKENS_PER_6000_CHARS
    return {
        "input_tokens": int(in_tokens),
        "output_tokens": int(out_tokens),
        "yuan": round(in_tokens / 1e6 * PRICE_INPUT + out_tokens / 1e6 * PRICE_OUTPUT, 2),
    }


def scan(source: Path | None = None) -> dict:
    src = Path(source or OLD_ROOT)
    data = src / "data"
    t0 = time.time()

    a = scan_raw_dir(data / "00_对话原文")
    b = scan_refined_dir(data / "01_精炼产物")
    c = scan_openclaw_dir(data / "10_openclaw导入_原文")

    # C 的 jsonl 可回收文本：按抽样比例外推
    jsonl_est_chars = 0
    if c["jsonl"]["ratio"] is not None and c["jsonl"]["files"]:
        # 抽样比例是"每个抽样行的可回收字符"，按文件总行数外推
        sample_files = 0
        sample_lines = c["jsonl"]["sampled_lines"]
        if sample_lines:
            est_lines_total = 0
            for p in _iter_files(data / "10_openclaw导入_原文", ("*.jsonl",)):
                try:
                    est_lines_total += sum(1 for _ in p.open("rb"))
                except OSError:
                    continue
            jsonl_est_chars = int(est_lines_total * c["jsonl"]["ratio"])
            sample_files = c["jsonl"]["files"]

    cost_a = _cost(a["chars"])
    cost_c_md = _cost(c["md"]["chars"])
    cost_c_jsonl = _cost(jsonl_est_chars)

    report = {
        "scanned_at": int(t0),
        "source": str(src),
        "elapsed_sec": round(time.time() - t0, 1),
        "A_raw": {
            "files": a["files"], "chars": a["chars"], "turns": a["turns"],
            "old_format_files": a["old_format_files"], "new_format_files": a["new_format_files"],
            "episodes": a["episodes"],
            "unparsable": a["unparsable"], "samples": a["samples"],
            "cost": cost_a,
        },
        "B_refined": {
            "files": b["files"], "chars": b["chars"], "conversations": b["conv_ids"],
            "dup_groups": b["dup_groups"], "dup_files": b["dup_files"],
            "with_l2": b["with_l2"], "with_l3": b["with_l3"], "with_l4": b["with_l4"],
            "cards": b["cards"], "episodes": b["episodes"], "parse_fail": b["parse_fail"],
            "samples": b["samples"], "cost": {"yuan": 0.0, "note": "直接解析，不调 LLM"},
        },
        "C_openclaw": {
            "md_files": c["md"]["files"], "md_chars": c["md"]["chars"], "md_episodes": c["md"]["episodes"],
            "json_files": c["json"]["files"], "json_chars": c["json"]["chars"],
            "jsonl_files": c["jsonl"]["files"], "jsonl_chars": c["jsonl"]["chars"],
            "jsonl_est_recoverable_chars": jsonl_est_chars,
            "txt_files": c["txt"]["files"], "txt_chars": c["txt"]["chars"],
            "unreadable": c["unreadable"],
            "types": dict(sorted(c["jsonl"]["types"].items(), key=lambda kv: kv[1], reverse=True)[:12]),
            "cost_md": cost_c_md,
            "cost_jsonl": cost_c_jsonl,
        },
        "totals": {
            "conservative_yuan": round(cost_a["yuan"] + cost_c_md["yuan"], 2),
            "full_yuan": round(cost_a["yuan"] + cost_c_md["yuan"] + cost_c_jsonl["yuan"], 2),
            "input_tokens_conservative": cost_a["input_tokens"] + cost_c_md["input_tokens"],
            "input_tokens_full": cost_a["input_tokens"] + cost_c_md["input_tokens"] + cost_c_jsonl["input_tokens"],
        },
        "prices": {"input_yuan_per_m": PRICE_INPUT, "output_yuan_per_m": PRICE_OUTPUT,
                   "calibration": f"{CHARS_PER_INPUT_TOKEN} 字符/token"},
    }
    return report


def render_markdown(r: dict) -> str:
    a, b, c, t = r["A_raw"], r["B_refined"], r["C_openclaw"], r["totals"]
    lines = [
        "# 旧数据导入扫描报告",
        "",
        f"- 扫描时间：{time.strftime('%Y-%m-%d %H:%M', time.localtime(r['scanned_at']))}",
        f"- 来源：`{r['source']}`",
        f"- 耗时：{r['elapsed_sec']} 秒",
        "",
        "## A 对话原文",
        f"- 文件 {a['files']} 个，{a['chars']:,} 字符",
        f"- 旧格式 {a['old_format_files']} 个（含轮次 {a['turns']}），新格式 {a['new_format_files']} 个",
        f"- 预计切成 **{a['episodes']} 个情节**",
        f"- 无法解析 {a['unparsable']} 个",
        f"- 提炼成本：输入 {a['cost']['input_tokens']:,} tokens，输出 {a['cost']['output_tokens']:,} tokens → **¥{a['cost']['yuan']}**",
        "",
        "## B 精炼产物",
        f"- 文件 {b['files']} 个，{b['chars']:,} 字符",
        f"- 对话 {b['conversations']} 个；重复 {b['dup_groups']} 组（多出 {b['dup_files']} 份）",
        f"- 含 L2 {b['with_l2']} / L3 {b['with_l3']} / L4 {b['with_l4']}，卡片 {b['cards']} 张",
        f"- 可解析成 **{b['episodes']} 个情节**，成本 **¥0**（直接解析）",
        f"- 解析失败 {b['parse_fail']} 个",
        "",
        "## C OpenClaw 归档",
        f"- 日记 .md：{c['md_files']} 个，{c['md_chars']:,} 字符，约 {c['md_episodes']} 个情节 → **¥{c['cost_md']['yuan']}**",
        f"- 索引 .json：{c['json_files']} 个，{c['json_chars']:,} 字符（不导）",
        f"- 会话 .jsonl：{c['jsonl_files']} 个，{c['jsonl_chars']:,} 字符",
        f"  - 抽样可回收 {c['jsonl_est_recoverable_chars']:,} 字符 → **¥{c['cost_jsonl']['yuan']}**",
        f"  - 事件类型 Top：{', '.join(f'{k}×{v}' for k, v in list(c['types'].items())[:8])}",
        f"- 文本 .txt：{c['txt_files']} 个，{c['txt_chars']:,} 字符",
        "",
        "## 成本合计",
        f"- **稳妥（A + B + C 日记）**：约 **¥{t['conservative_yuan']}**",
        f"- **全量（再加 jsonl 会话）**：约 **¥{t['full_yuan']}**",
        f"- 价格按 deepseek-chat：输入 ¥{r['prices']['input_yuan_per_m']}/百万，输出 ¥{r['prices']['output_yuan_per_m']}/百万",
        f"- 嵌入：¥0（BGE-M3 免费）",
        "",
        "> 注意：jsonl 的回收比例是抽样外推，误差可能较大。",
    ]
    if a["samples"]:
        lines += ["", "## A 解析失败样本", "```", json.dumps(a["samples"][:3], ensure_ascii=False, indent=1), "```"]
    if b["samples"]:
        lines += ["", "## B 解析失败样本", "```", json.dumps(b["samples"][:3], ensure_ascii=False, indent=1), "```"]
    return "\n".join(lines)


def write_report(r: dict) -> dict:
    out_dir = config.IMPORT / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M", time.localtime(r["scanned_at"]))
    jp = out_dir / f"scan-{stamp}.json"
    mp = out_dir / f"scan-{stamp}.md"
    jp.write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
    mp.write_text(render_markdown(r), encoding="utf-8")
    return {"json": str(jp), "md": str(mp)}
