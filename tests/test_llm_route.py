"""The model route: OpenRouter by default, with the provider list sent on every call."""
from __future__ import annotations

from types import SimpleNamespace

from vpsmon import config, llm


def _fake(seen):
    async def acompletion(**kw):
        seen.append(kw)
        msg = SimpleNamespace(content="ok", tool_calls=None)
        usage = SimpleNamespace(prompt_tokens=5, completion_tokens=1, prompt_tokens_details=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)], usage=usage)
    return acompletion


def test_defaults_are_openrouter_qwen():
    c = config.LLM()
    assert c.model == "openai/qwen/qwen3.8-27b" and c.base_url == "https://openrouter.ai/api/v1"
    assert c.providers == ["Modal", "River"] and c.allow_fallbacks is False


async def test_openrouter_calls_name_the_providers(cfg, monkeypatch):
    seen = []
    monkeypatch.setattr(llm.litellm, "acompletion", _fake(seen))
    cfg.llm = config.LLM()
    config.save(cfg)
    await llm.complete([{"role": "user", "content": "hi"}])
    assert seen[-1]["extra_body"] == {"provider": {"order": ["Modal", "River"], "allow_fallbacks": False}}
    assert seen[-1]["api_base"] == "https://openrouter.ai/api/v1" and seen[-1]["model"] == "openai/qwen/qwen3.8-27b"
    await llm.complete([{"role": "user", "content": "hi"}], providers=["Alibaba"])
    assert seen[-1]["extra_body"]["provider"]["order"] == ["Alibaba"]
    cfg.llm.providers = []                                     # empty: OpenRouter picks
    config.save(cfg)
    await llm.complete([{"role": "user", "content": "hi"}])
    assert "extra_body" not in seen[-1]


async def test_other_routes_get_no_provider_field(cfg, monkeypatch):
    seen = []
    monkeypatch.setattr(llm.litellm, "acompletion", _fake(seen))
    cfg.llm = config.LLM(model="anthropic/claude-opus-5-5", base_url=None)
    config.save(cfg)
    await llm.complete([{"role": "user", "content": "hi"}])
    assert "extra_body" not in seen[-1]
    await llm.complete([{"role": "user", "content": "hi"}], model="ollama/qwen3", base_url="http://localhost:11434")
    assert "extra_body" not in seen[-1]
