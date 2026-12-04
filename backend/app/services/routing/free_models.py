"""User-selected model IDs allowed by the free-only routing policy.

Gemini and Groq do not expose account-specific free-tier eligibility here.
OpenRouter entries are restricted to the provider's explicit free variants.
"""

FREE_MODEL_IDS: dict[str, frozenset[str]] = {
    "gemini": frozenset({"gemini-3.8-flash", "gemini-3.5-flash-lite"}),
    "groq": frozenset({
        "llama-3.1-8b-instant", "llama-3.3-70b-versatile",
        "openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b",
    }),
    "openrouter": frozenset({
        "nvidia/nemotron-3-ultra-550b-a55b:free",
        "baidu/ernie-5.5-flash-preview:free",
        "nvidia/nemotron-3.5-super-vl:free",
        "nvidia/nemotron-3.5-lightning:free",
        "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
        "recursive/flint-v1.0:free",
        "scaledown/toolcall:free",
        "liquid/lfm-3-1.7b:free",
        "google/gemma-4-26b-a4b-it:free",
        "google/gemma-4-31b-it:free",
    }),
    "opencode": frozenset({
        "big-pickle",
        "deepseek-v4.1-flash-free",
        "flint-40b-free",
        "hy4-flash-free",
        "iceman-free",
        "mimo-v2.6-flash-free",
        "nemotron-3.5-lightning-free",
        "nemotron-3.5-super-vl-free",
        "seaglass-alpha-free",
        "tidepool-alpha-free",
    }),
}


def is_free_model_allowed(provider: str, model_id: str) -> bool:
    """Match exact provider IDs; Gemini may return its standard models/ prefix."""
    provider = provider.lower().strip()
    model_id = model_id.lower().strip()
    if provider == "gemini":
        model_id = model_id.removeprefix("models/")
    return model_id in FREE_MODEL_IDS.get(provider, frozenset())
