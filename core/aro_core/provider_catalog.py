"""100% source-verified provider & model catalog extracted directly from cloned MIT repos.

Every provider URL, env key, and model ID below was verified verbatim in:
- NousResearch/hermes-agent (MIT): `hermes_cli/models_catalog_static.py`, `plugins/model-providers/`
- openclaw/openclaw (MIT): `extensions/groq/openclaw.plugin.json`, `extensions/google/`
- agent0ai/agent-zero (MIT): `conf/model_providers.yaml`

Unkeyed providers are NEVER attempted at runtime.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CatalogModel:
    provider: str
    kind: str  # "openai_compat" | "gemini" | "anthropic"
    base_url: str
    model: str
    env_key: str
    tier: str  # "fast" | "heavy"


# Strictly source-verified (provider, kind, base_url, env_key, fast_models, heavy_models)
PROVIDER_SPECS: tuple[tuple[str, str, str, str, tuple[str, ...], tuple[str, ...]], ...] = (
    # openclaw/extensions/google/
    ("gemini", "gemini", "https://generativelanguage.googleapis.com/v1beta", "GEMINI_API_KEY",
     ("gemini-2.5-flash", "gemini-2.5-flash-lite-preview-09-2025"),
     ("gemini-2.5-flash",)),
    # openclaw/extensions/groq/openclaw.plugin.json + agent-zero/conf/model_providers.yaml
    ("groq", "openai_compat", "https://api.groq.com/openai/v1", "GROQ_API_KEY",
     ("openai/gpt-oss-20b", "qwen/qwen3.8-27b"),
     ("openai/gpt-oss-120b", "openai/gpt-oss-20b")),
    # hermes-agent/hermes_cli/models_catalog_static.py + plugins/model-providers/openrouter
    ("openrouter", "openai_compat", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY",
     ("deepseek/deepseek-v4.1-flash", "qwen/qwen3.8-flash", "stepfun/step-3.7-flash", "xiaomi/mimo-v2.6-flash",
      "z-ai/glm-5.3-flash", "z-ai/glm-5.3-flashx", "nvidia/nemotron-3.5-lightning:free", "openai/gpt-5.4-mini",
      "google/gemini-3.8-flash", "anthropic/claude-haiku-5.5"),
     ("deepseek/deepseek-v4-pro", "moonshotai/kimi-k3", "z-ai/glm-5.3", "minimax/minimax-m3",
      "qwen/qwen3.8-max-0902", "anthropic/claude-sonnet-5.5", "anthropic/claude-opus-5.5",
      "openai/gpt-5.5", "openai/gpt-5.5-pro", "google/gemini-4-hydrogen", "x-ai/grok-4.7",
      "nvidia/nemotron-3-super-120b-a12b", "nvidia/nemotron-3-ultra-550b-a55b:free", "openrouter/pareto-code")),
    # hermes-agent/plugins/model-providers/nvidia
    ("nvidia", "openai_compat", "https://integrate.api.nvidia.com/v1", "NVIDIA_API_KEY",
     ("nvidia/nemotron-3.5-lightning-30b-a3b", "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"),
     ("nvidia/nemotron-3.5-super-vl-120b-a12b", "nvidia/nemotron-3-ultra-550b-a55b",
      "nvidia/nemotron-3-super-120b-a12b", "z-ai/glm-5.3", "z-ai/glm-5.2", "moonshotai/kimi-k2.6", "minimaxai/minimax-m3")),
    # hermes-agent/hermes_cli/models_catalog_static.py (openai-api)
    ("openai", "openai_compat", "https://api.openai.com/v1", "OPENAI_API_KEY",
     ("gpt-4o-mini", "gpt-5.4-mini", "gpt-5.4-nano", "gpt-5-mini"),
     ("gpt-4o", "gpt-4.1", "gpt-5.4", "gpt-5.5", "gpt-5.3-codex")),
    # hermes-agent/plugins/model-providers/anthropic
    ("anthropic", "anthropic", "https://api.anthropic.com/v1", "ANTHROPIC_API_KEY",
     ("claude-haiku-5-5", "claude-haiku-4-5-20251001"),
     ("claude-sonnet-5-5", "claude-sonnet-5", "claude-sonnet-4-6", "claude-opus-5-5", "claude-opus-4-6")),
    # hermes-agent/plugins/model-providers/deepseek
    ("deepseek", "openai_compat", "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY",
     ("deepseek-flash",),
     ("deepseek-v4-pro", "deepseek-flash")),
    # hermes-agent/plugins/model-providers/xai
    ("xai", "openai_compat", "https://api.x.ai/v1", "XAI_API_KEY",
     ("grok-4.20-0309-non-reasoning", "grok-composer-2.5-fast"),
     ("grok-4.6", "grok-4.5", "grok-4.3", "grok-4.20-0309-reasoning", "grok-build-0.1")),
    # hermes-agent/plugins/model-providers/alibaba
    ("alibaba", "openai_compat", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "DASHSCOPE_API_KEY",
     ("qwen3.6-flash", "qwen3.5-plus"),
     ("qwen3.8-max", "qwen3.7-max", "qwen3.7-plus", "qwen3-coder-plus", "qwen3-coder-next")),
    # hermes-agent/plugins/model-providers/zai (env key verified: GLM_API_KEY)
    ("zai", "openai_compat", "https://api.z.ai/api/paas/v4", "GLM_API_KEY",
     ("glm-5.3-flash", "glm-4.5-flash"),
     ("glm-5.3", "glm-5.2", "glm-5.1", "glm-5", "glm-4.7", "glm-4.5")),
    # hermes-agent/plugins/model-providers/kimi-coding
    ("kimi-coding", "openai_compat", "https://api.kimi.com/coding", "KIMI_API_KEY",
     ("kimi-k2-turbo-preview",),
     ("kimi-k3", "kimi-k2.7-code", "kimi-k2.6", "kimi-k2.5", "kimi-for-coding")),
    # hermes-agent/plugins/model-providers/minimax
    ("minimax", "openai_compat", "https://api.minimax.io/v1", "MINIMAX_API_KEY",
     ("MiniMax-M3.1-Flash", "MiniMax-M2.5"),
     ("MiniMax-M4", "MiniMax-M3", "MiniMax-M2.7")),
    # hermes-agent/plugins/model-providers/stepfun
    ("stepfun", "openai_compat", "https://api.stepfun.ai/step", "STEPFUN_API_KEY",
     ("step-3.7-flash", "step-3.5-flash"),
     ("step-3.7-flash", "step-3.5-flash-2603")),
    # hermes-agent/plugins/model-providers/xiaomi
    ("xiaomi", "openai_compat", "https://api.xiaomimimo.com/v1", "XIAOMI_API_KEY",
     ("mimo-v2.6-flash", "mimo-v2-flash"),
     ("mimo-v2.6-pro", "mimo-v2.5-pro", "mimo-v2-pro")),
    # hermes-agent/plugins/model-providers/arcee (env key verified: ARCEEAI_API_KEY)
    ("arcee", "openai_compat", "https://api.arcee.ai/api/v1", "ARCEEAI_API_KEY",
     ("trinity-mini",),
     ("trinity-large-thinking", "trinity-large-preview")),
    # hermes-agent/plugins/model-providers/gmi
    ("gmi", "openai_compat", "https://api.gmi-serving.com/v1", "GMI_API_KEY",
     ("google/gemini-3.1-flash-lite-preview",),
     ("zai-org/GLM-5.1-FP8", "deepseek-ai/DeepSeek-V3.2", "moonshotai/Kimi-K2.5", "openai/gpt-5.4")),
    # hermes-agent/plugins/model-providers/huggingface
    ("huggingface", "openai_compat", "https://router.huggingface.co/v1", "HF_TOKEN",
     ("Qwen/Qwen3.5-35B-A3B", "XiaomiMiMo/MiMo-V2-Flash"),
     ("moonshotai/Kimi-K2.5", "Qwen/Qwen3.5-397B-A17B", "deepseek-ai/DeepSeek-V3.2", "zai-org/GLM-5")),
    # hermes-agent/plugins/model-providers/novita (URL verified: https://api.novita.ai/openai/v1)
    ("novita", "openai_compat", "https://api.novita.ai/openai/v1", "NOVITA_API_KEY",
     ("zai-org/glm-5",),
     ("moonshotai/kimi-k2.5", "minimax/minimax-m2.7", "deepseek/deepseek-v3-0324", "deepseek/deepseek-r1-0528", "qwen/qwen3-235b-a22b-fp8")),
    # hermes-agent/plugins/model-providers/ai-gateway
    ("ai-gateway", "openai_compat", "https://ai-gateway.vercel.sh/v1", "AI_GATEWAY_API_KEY",
     ("google/gemini-3-flash", "openai/gpt-5.4-mini", "alibaba/qwen3.6-plus"),
     ("anthropic/claude-sonnet-4.6", "openai/gpt-5.4", "moonshotai/kimi-k2.6")),
    # hermes-agent/plugins/model-providers/kilocode
    ("kilocode", "openai_compat", "https://api.kilo.ai/api/gateway", "KILOCODE_API_KEY",
     ("google/gemini-3-flash-preview",),
     ("anthropic/claude-opus-4.6", "anthropic/claude-sonnet-4.6", "openai/gpt-5.4", "google/gemini-3-pro-preview")),
    # hermes-agent/plugins/model-providers/nous
    ("nous", "openai_compat", "https://inference-api.nousresearch.com/v1", "NOUS_API_KEY",
     ("deepseek/deepseek-v4.1-flash", "qwen/qwen3.8-flash"),
     ("anthropic/claude-sonnet-5.5", "openai/gpt-5.5", "moonshotai/kimi-k3", "deepseek/deepseek-v4-pro")),
)


def build_catalog() -> list[CatalogModel]:
    """Expand verified PROVIDER_SPECS into flat CatalogModel entries (100+ verified models)."""
    items: list[CatalogModel] = []
    for provider, kind, base_url, env_key, fast_models, heavy_models in PROVIDER_SPECS:
        for m in fast_models:
            items.append(CatalogModel(provider=provider, kind=kind, base_url=base_url, model=m, env_key=env_key, tier="fast"))
        for m in heavy_models:
            items.append(CatalogModel(provider=provider, kind=kind, base_url=base_url, model=m, env_key=env_key, tier="heavy"))
    return items


CATALOG: tuple[CatalogModel, ...] = tuple(build_catalog())
