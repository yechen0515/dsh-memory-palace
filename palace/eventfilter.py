"""三道闸筛选：判断切出来的「事件」是否值得成卡。

三道闸（全过才算）：
① 状态变了：行为/认知/外部事实发生持久改变
② 有原话可引：能指回用户说的一句原话
③ 不是一次性操作：以后还会被想起

判否不是错误，是设计——库里全是"跑个测试""看个报错"这种卡，检索就会被淹没。
"""

from __future__ import annotations

from . import llm

SYSTEM = """你是记忆提炼员。判断下面这「一件事」是否值得记进长期记忆。

必须同时过三道闸：

① 状态变了：用户的行为/认知/外部事实发生了持久的改变
   （决定做什么、改变主意、购买/迁移、关系变化、明确表态）
   反例：改个变量、跑个测试、查个报错、纯问答

② 有原话可引：能指出用户（user）说过的一句原话
   反例：纯助手输出、纯系统消息

③ 不是一次性操作：以后还会被想起
   反例：临时确认、装个包、看一眼报错

注意：
- quote 必须是用户（user）说的原话，从下面【原文】里一字不改摘出来
- 拿不准就 confidence < 0.6 并标 uncertain: true，不要硬判

输出 JSON：
{"worthy": true/false, "event_name": "简短事件名", "quote": "用户的原话", "reason": "为什么过/不过三闸", "confidence": 0.0-1.0, "uncertain": false}"""


def judge(event: dict) -> dict:
    """对一个事件调 LLM 判三道闸。失败按「不成卡」处理，不写垃圾进库。"""
    lines = []
    for e in event["entries"]:
        who = "用户" if e.speaker == "user" else "助手"
        text = (e.content or "").strip().replace("\n", " ")[:300]
        lines.append(f"[{who}] {text}")
    prompt = f"事件名：{event['name']}\n\n【原文】\n" + "\n".join(lines)
    try:
        result = llm.chat_json(SYSTEM, prompt, timeout=60)
        return result if isinstance(result, dict) else {"worthy": False, "reason": "返回格式异常"}
    except Exception as e:
        return {"worthy": False, "reason": f"LLM 失败: {e}", "confidence": 0}


def check_quote(quote: str, event: dict) -> bool:
    """检查 quote 是否真的是事件原文里 user 说过的话（防止 LLM 编引文）。"""
    if not quote:
        return False
    user_texts = [(e.content or "") for e in event["entries"] if e.speaker == "user"]
    return any(quote in t for t in user_texts)
