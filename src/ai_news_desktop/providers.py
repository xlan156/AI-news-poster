"""Official BYOK endpoints, protocol metadata, and fallback recommendations."""

from dataclasses import dataclass


VERIFIED_AT = "2026-11-10"


@dataclass(frozen=True)
class Model:
    id: str
    name: str
    tier: str
    description: str
    capabilities: tuple[str, ...] = ("text",)


@dataclass(frozen=True)
class Provider:
    name: str
    base_url: str
    docs: str
    models: tuple[Model, ...] = ()
    default_model: str = ""
    adapter: str = "openai_compatible"
    discovery: str = ""
    regions: tuple[tuple[str, str, str], ...] = ()
    default_region: str = ""
    legacy: bool = False

    def endpoint(self, region: str = "") -> str:
        if self.regions:
            region = region or self.default_region
            for region_id, _, url in self.regions:
                if region_id == region:
                    return url
            raise ValueError("无效的服务商地域。")
        if region:
            raise ValueError("此服务商没有地域预设。")
        return self.base_url


QWEN_REGIONS = (
    ("singapore", "新加坡（国际）", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"),
    ("beijing", "中国大陆（北京）", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
    ("virginia", "美国（弗吉尼亚）", "https://dashscope-us.aliyuncs.com/compatible-mode/v1"),
    ("hong_kong", "中国香港", "https://cn-hongkong.dashscope.aliyuncs.com/compatible-mode/v1"),
)

PROVIDERS = {
    "openai": Provider(
        "OpenAI", "https://api.openai.com/v1", "https://developers.openai.com/api/docs/models",
        (
            Model("gpt-6-luna", "GPT-6 Luna", "快速", "低成本摘要和分类", ("text", "reasoning", "structured")),
            Model("gpt-6-sol", "GPT-6 Sol", "均衡", "日常新闻分析和长文摘要", ("text", "reasoning", "structured")),
            Model("gpt-6-astra", "GPT-6 Astra", "高能力", "复杂原文与技术推理", ("text", "reasoning")),
        ), "gpt-6-luna", discovery="openai",
    ),
    "anthropic": Provider(
        "Anthropic", "https://api.anthropic.com/v1", "https://platform.claude.com/docs/en/models/overview",
        (
            Model("claude-haiku-5-5", "Claude Haiku 5.5", "快速", "低延迟摘要和信息提取", ("text", "reasoning")),
            Model("claude-sonnet-5-5", "Claude Sonnet 5.5", "均衡", "日常新闻与长文分析", ("text", "reasoning")),
            Model("claude-opus-5-5", "Claude Opus 5.5", "高能力", "深入技术分析", ("text", "reasoning")),
        ), "claude-sonnet-5-5", adapter="anthropic", discovery="anthropic",
    ),
    "deepseek": Provider(
        "DeepSeek", "https://api.deepseek.com", "https://api-docs.deepseek.com/quick_start/pricing/",
        (
            Model("deepseek-flash", "DeepSeek V4.1 Flash", "快速", "低成本日常新闻摘要", ("text", "reasoning", "json")),
            Model("deepseek-v4-pro", "DeepSeek V4 Pro", "高能力", "长文与技术分析", ("text", "reasoning", "json")),
        ), "deepseek-flash", discovery="deepseek",
    ),
    "qwen": Provider(
        "Qwen", QWEN_REGIONS[0][2], "https://www.alibabacloud.com/help/en/model-studio/text-generation-model",
        (
            Model("qwen-flash", "Qwen Flash", "快速", "低成本批量摘要", ("text", "reasoning")),
            Model("qwen-plus", "Qwen Plus", "均衡", "日常新闻摘要和解读", ("text", "reasoning")),
            Model("qwen-max", "Qwen Max", "高能力", "复杂中文长文分析"),
        ), "qwen-plus", regions=QWEN_REGIONS, default_region="singapore",
    ),
    "gemini": Provider(
        "Google Gemini", "https://generativelanguage.googleapis.com/v1beta", "https://ai.google.dev/gemini-api/docs/models",
        (
            Model("gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite", "快速", "低成本摘要", ("text", "reasoning", "structured")),
            Model("gemini-3.8-flash", "Gemini 3.8 Flash", "均衡", "日常新闻解读", ("text", "reasoning", "structured")),
            Model("gemini-3.1-pro-preview", "Gemini 3.1 Pro Preview", "高能力", "复杂原文分析（预览版）", ("text", "reasoning", "structured")),
        ), "gemini-3.8-flash", adapter="gemini", discovery="gemini",
    ),
    "openrouter": Provider(
        "OpenRouter", "https://openrouter.ai/api/v1", "https://openrouter.ai/models",
        (
            Model("deepseek/deepseek-v4.1-flash-1017", "DeepSeek V4.1 Flash", "快速", "低成本新闻摘要", ("text", "reasoning")),
            Model("openai/gpt-6-luna", "GPT-6 Luna", "均衡", "日常摘要和分类", ("text", "reasoning", "structured")),
            Model("anthropic/claude-opus-5.5", "Claude Opus 5.5", "高能力", "深入技术解读", ("text", "reasoning")),
        ), "openai/gpt-6-luna", discovery="openrouter",
    ),
    "compatible": Provider("Custom OpenAI-Compatible", "", ""),
    # Also used by Free API and retained for existing BYOK connections.
    "groq": Provider("Groq（旧版连接）", "https://api.groq.com/openai/v1", "https://console.groq.com/docs/models", legacy=True),
}


def public_providers(saved: dict) -> list[dict]:
    return [
        {"id": provider_id, "name": provider.name, "base_url": provider.base_url,
         "docs": provider.docs, "default_model": provider.default_model,
         "default_region": provider.default_region, "custom": provider_id == "compatible",
         "regions": [{"id": region, "name": name, "base_url": url} for region, name, url in provider.regions]}
        for provider_id, provider in PROVIDERS.items() if not provider.legacy or provider_id in saved
    ]
