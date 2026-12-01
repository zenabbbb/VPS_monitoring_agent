"""One interface to any LLM provider, through LiteLLM (pinned version).

Model names use LiteLLM's 'provider/model' form. The default is Qwen3.8 27B through OpenRouter
(openai/qwen/qwen3.8-27b with base URL https://openrouter.ai/api/v1); others work too, e.g. anthropic/claude-opus-5-5,
openai/gpt-5, ollama/qwen3. Tool calls come back in one (OpenAI) format.

OpenRouter: the request names the providers that may serve the model (settings: llm.providers, default Modal and
River), with fallback to others off unless allowed, so a provider that mangles tool calls is never used silently.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass

os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")  # 10i: no download at start; pinned map from the package
import litellm  # noqa: E402

from . import config, secrets_store

litellm.drop_params = True          # ignore params a provider does not support
litellm.suppress_debug_info = True
litellm.telemetry = False

DEFAULT_CONTEXT = 128_000


@dataclass
class Reply:
    message: dict          # assistant message in OpenAI format
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int = 0  # part of prompt_tokens served from the provider's prompt cache (much cheaper)


def context_window(model: str | None = None) -> int:
    """The memory agent's window (settings, else LiteLLM's model info), or another model's from LiteLLM."""
    cfg = config.load()
    if model is None and cfg.llm.context_window:
        return cfg.llm.context_window
    try:
        info = litellm.get_model_info(model or cfg.llm.model)
        return int(info.get("max_input_tokens") or info.get("max_tokens") or DEFAULT_CONTEXT)
    except Exception:
        return DEFAULT_CONTEXT


def _is_anthropic(model: str) -> bool:
    return model.startswith(("anthropic/", "claude", "bedrock/anthropic", "vertex_ai/claude"))


def _with_cache(messages: list[dict], model: str) -> list[dict]:
    """Anthropic prompt caching on the system prompt and the latest message (cheaper long loops)."""
    if not _is_anthropic(model) or not messages:
        return messages
    out = [dict(m) for m in messages]
    for idx in {0, len(out) - 1}:
        m = out[idx]
        if isinstance(m.get("content"), str) and m["content"]:
            m["content"] = [{"type": "text", "text": m["content"], "cache_control": {"type": "ephemeral"}}]
    return out


def is_openrouter(model: str, base_url: str | None) -> bool:
    return model.startswith("openrouter/") or "openrouter.ai" in (base_url or "")


def provider_routing(providers: list[str] | None, allow_fallbacks: bool) -> dict | None:
    """OpenRouter's provider routing for the request body, or None (OpenRouter picks)."""
    names = [p.strip() for p in (providers or []) if p and p.strip()]
    return {"order": names, "allow_fallbacks": bool(allow_fallbacks)} if names else None


async def complete(messages: list[dict], tools: list[dict] | None = None, max_tokens: int = 16000,
                   model: str | None = None, api_key: str | None = None, base_url: str | None = None,
                   providers: list[str] | None = None) -> Reply:
    cfg = config.load()
    model = model or cfg.llm.model
    kwargs = dict(model=model, messages=_with_cache(messages, model), max_tokens=max_tokens, num_retries=3,
                  timeout=600)
    key = api_key if api_key is not None else secrets_store.get("llm_api_key")
    if key:
        kwargs["api_key"] = key
    base = base_url if base_url is not None else cfg.llm.base_url
    if base:
        kwargs["api_base"] = base
    if is_openrouter(model, base):
        route = provider_routing(providers if providers is not None else cfg.llm.providers, cfg.llm.allow_fallbacks)
        if route:
            kwargs["extra_body"] = {"provider": route}
    if tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = "auto"
    resp = await litellm.acompletion(**kwargs)
    msg = resp.choices[0].message
    out: dict = {"role": "assistant", "content": msg.content or ""}
    calls = getattr(msg, "tool_calls", None) or []
    if calls:
        out["tool_calls"] = [{"id": c.id, "type": "function",
                              "function": {"name": c.function.name, "arguments": c.function.arguments or "{}"}}
                             for c in calls]
    usage = getattr(resp, "usage", None)
    pt = int(getattr(usage, "prompt_tokens", 0) or 0)
    ct = int(getattr(usage, "completion_tokens", 0) or 0)
    details = getattr(usage, "prompt_tokens_details", None)
    cached = int((getattr(details, "cached_tokens", 0) if details is not None else 0) or 0)
    cached = cached or int(getattr(usage, "cache_read_input_tokens", 0) or 0)
    if not pt:
        try:
            pt = litellm.token_counter(model=model, messages=messages)
        except Exception:
            pt = len(json.dumps(messages)) // 4
    return Reply(out, pt, ct, min(cached, pt))


async def ping(model: str, api_key: str | None, base_url: str | None, providers: list[str] | None = None) -> None:
    await complete([{"role": "user", "content": "Reply with the word ok."}], max_tokens=5,
                   model=model, api_key=api_key or "", base_url=base_url or "", providers=providers)
