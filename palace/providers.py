"""国内常用模型的预设：用户只需要选一个，然后填 key。

预设里带三样东西：给用户看的名字、API 地址、默认模型名、去哪拿 key。
模型名会过时——所以 quickstart 会真的发一次请求验证；验证失败会提示改设置，
而不是让人对着一坨报错发呆。
"""

from __future__ import annotations

# 精炼/成卡用的对话模型
LLM_PRESETS: dict[str, dict] = {
    "deepseek": {
        "label": "DeepSeek（推荐，便宜）",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "key_url": "https://platform.deepseek.com/api_keys",
    },
    "qwen": {
        "label": "阿里云百炼（通义千问）",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
        "key_url": "https://bailian.console.aliyun.com/",
    },
    "zhipu": {
        "label": "智谱 GLM",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4-flash",
        "key_url": "https://open.bigmodel.cn/usercenter/apikeys",
    },
    "moonshot": {
        "label": "月之暗面 Kimi",
        "base_url": "https://api.moonshot.cn/v1",
        "model": "moonshot-v1-8k",
        "key_url": "https://platform.moonshot.cn/console/api-keys",
    },
    "hunyuan": {
        "label": "腾讯混元",
        "base_url": "https://api.hunyuan.cloud.tencent.com/v1",
        "model": "hunyuan-turbos-latest",
        "key_url": "https://console.cloud.tencent.com/hunyuan/api-key",
    },
    "qianfan": {
        "label": "百度千帆（文心）",
        "base_url": "https://qianfan.baidubce.com/v2",
        "model": "ernie-4.5-turbo-128k",
        "key_url": "https://console.bce.baidu.com/qianfan/ais/console/applicationConsole/application",
    },
    "minimax": {
        "label": "MiniMax",
        "base_url": "https://api.minimax.chat/v1",
        "model": "MiniMax-Text-01",
        "key_url": "https://platform.minimaxi.com/user-center/basic-information/interface-key",
    },
    "stepfun": {
        "label": "阶跃星辰 Step",
        "base_url": "https://api.stepfun.com/v1",
        "model": "step-5-preview",
        "key_url": "https://platform.stepfun.com/interface-key",
    },
    "siliconflow": {
        "label": "硅基流动（一个 key 多用，含向量）",
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "deepseek-ai/DeepSeek-V3",
        "key_url": "https://cloud.siliconflow.cn/account/ak",
    },
}

# 向量：API 或本地/自建（OpenAI 兼容）
EMBED_PRESETS: dict[str, dict] = {
    "siliconflow": {
        "label": "硅基流动 · BAAI/bge-m3（推荐，几分钱/天）",
        "base_url": "https://api.siliconflow.cn/v1/embeddings",
        "model": "BAAI/bge-m3",
        "needs_key": True,
        "key_url": "https://cloud.siliconflow.cn/account/ak",
    },
    "qwen": {
        "label": "阿里云百炼 · text-embedding-v3",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings",
        "model": "text-embedding-v3",
        "needs_key": True,
        "key_url": "https://bailian.console.aliyun.com/",
    },
    "zhipu": {
        "label": "智谱 · embedding-3",
        "base_url": "https://open.bigmodel.cn/api/paas/v4/embeddings",
        "model": "embedding-3",
        "needs_key": True,
        "key_url": "https://open.bigmodel.cn/usercenter/apikeys",
    },
    "local": {
        "label": "本地/自建（Ollama、llama.cpp、vLLM 等，不用 key）",
        "base_url": "http://127.0.0.1:11434/v1/embeddings",
        "model": "bge-m3",
        "needs_key": False,
        "key_url": "",
    },
    "skip": {
        "label": "先跳过（只用关键词搜；以后配好了跑一次 daily 会补上）",
        "base_url": "",
        "model": "",
        "needs_key": False,
        "key_url": "",
    },
}


def llm_choices() -> list[tuple[str, dict]]:
    return list(LLM_PRESETS.items())


def embed_choices() -> list[tuple[str, dict]]:
    return list(EMBED_PRESETS.items())


def llm(key: str) -> dict:
    return LLM_PRESETS.get(key, {})


def embed(key: str) -> dict:
    return EMBED_PRESETS.get(key, {})
