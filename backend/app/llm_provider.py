import json
import time
from typing import Any

import httpx
from groq import Groq

from app.config import settings


class LLMProviderError(Exception):
    pass


def _normalize_provider(provider: str | None) -> str:
    value = (provider or settings.DEFAULT_LLM_PROVIDER or "groq").strip().lower()
    aliases = {
        "grok": "groq",
        "grok-llm": "groq",
        "anthropic": "claude",
        "openai": "openai",
        "claude": "claude",
        "gemini": "gemini",
        "google": "gemini",
        "openrouter": "openrouter",
        "or": "openrouter",
        "groq": "groq",
    }
    if value in aliases:
        return aliases[value]
    if value.startswith("gpt") or value.startswith("o1") or value.startswith("o3"):
        return "openai"
    if value.startswith("claude"):
        return "claude"
    if value.startswith("gemini"):
        return "gemini"
    if value.startswith("openrouter") or "/" in value:
        return "openrouter"
    return value


def resolve_provider_and_model(provider: str | None = None, model: str | None = None) -> tuple[str, str]:
    if model is None and provider:
        candidate = provider.strip().lower()
        if candidate and candidate not in {"groq", "openai", "claude", "gemini", "openrouter", "or", "grok", "grok-llm", "anthropic", "google"}:
            if not candidate.startswith(("gpt", "o1", "o3", "claude", "gemini", "openrouter")) and "/" not in candidate and "-" in candidate:
                return "groq", provider.strip()

    provider_name = _normalize_provider(provider)
    if provider_name == "groq":
        resolved_model = model or settings.GROQ_MODEL or settings.GROK_MODEL or "llama-3.3-70b-versatile"
    elif provider_name == "openai":
        resolved_model = model or settings.OPENAI_MODEL or "gpt-4.1-mini"
    elif provider_name == "claude":
        resolved_model = model or settings.CLAUDE_MODEL or "claude-3-5-sonnet-latest"
    elif provider_name == "gemini":
        resolved_model = model or settings.GEMINI_MODEL or "gemini-2.5-flash"
    elif provider_name == "openrouter":
        resolved_model = model or settings.OPENROUTER_MODEL or "openai/gpt-4o-mini"
    else:
        resolved_model = model or settings.GROQ_MODEL or settings.GROK_MODEL or "llama-3.3-70b-versatile"
    return provider_name, resolved_model


def _require_api_key(provider_name: str) -> str:
    if provider_name == "groq":
        key = settings.GROQ_API_KEY or settings.GROK_API_KEY
    elif provider_name == "openai":
        key = settings.OPENAI_API_KEY
    elif provider_name == "claude":
        key = settings.CLAUDE_API_KEY
    elif provider_name == "gemini":
        key = settings.GEMINI_API_KEY
    elif provider_name == "openrouter":
        key = settings.OPENROUTER_API_KEY
    else:
        key = settings.GROQ_API_KEY or settings.GROK_API_KEY
    if not key:
        raise LLMProviderError(f"API key is not configured for provider '{provider_name}'.")
    return key


def _provider_response_to_text(provider_name: str, payload: Any) -> str:
    if provider_name == "claude":
        parts = payload.get("content") or []
        text_parts = []
        for part in parts:
            if isinstance(part, dict) and part.get("text"):
                text_parts.append(part["text"])
        return "".join(text_parts)
    if provider_name == "gemini":
        candidates = payload.get("candidates") or []
        for candidate in candidates:
            content = candidate.get("content") or {}
            parts = content.get("parts") or []
            texts = []
            for part in parts:
                if isinstance(part, dict) and part.get("text"):
                    texts.append(part["text"])
            if texts:
                return "".join(texts)
        return ""
    if provider_name == "openrouter" or provider_name == "openai":
        choices = payload.get("choices") or []
        if not choices:
            return ""
        message = choices[0].get("message") or {}
        if isinstance(message, dict):
            content = message.get("content") or ""
            if isinstance(content, list):
                return "".join(part.get("text", "") for part in content if isinstance(part, dict))
            return str(content)
    return str(payload)


def _generate_once(provider_name: str, *, messages: list[dict], model: str, temperature: float, max_tokens: int, response_format: dict | None = None) -> dict[str, Any]:
    if provider_name == "groq":
        client = Groq(api_key=_require_api_key(provider_name), base_url=settings.GROQ_BASE_URL or None)
        kwargs = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if response_format:
            kwargs["response_format"] = response_format
        response = client.chat.completions.create(**kwargs)
        usage = getattr(response, "usage", None)
        return {
            "content": response.choices[0].message.content,
            "usage": {
                "prompt_tokens": getattr(usage, "prompt_tokens", 0),
                "completion_tokens": getattr(usage, "completion_tokens", 0),
            },
            "model": model,
            "provider": provider_name,
        }

    if provider_name == "openai":
        key = _require_api_key(provider_name)
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if response_format:
            payload["response_format"] = response_format
        response = httpx.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json=payload,
            timeout=60,
        )
        response.raise_for_status()
        body = response.json()
        usage = body.get("usage") or {}
        return {
            "content": _provider_response_to_text(provider_name, body),
            "usage": {
                "prompt_tokens": usage.get("prompt_tokens", 0),
                "completion_tokens": usage.get("completion_tokens", 0),
            },
            "model": model,
            "provider": provider_name,
        }

    if provider_name == "claude":
        key = _require_api_key(provider_name)
        system_message = next((m for m in messages if m.get("role") == "system"), None)
        user_messages = [m for m in messages if m.get("role") != "system"]
        payload = {
            "model": model,
            "max_tokens": max_tokens,
            "messages": [{"role": m["role"], "content": m["content"]} for m in user_messages],
            "temperature": temperature,
        }
        if system_message:
            payload["system"] = system_message.get("content", "")
        response = httpx.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json=payload,
            timeout=60,
        )
        response.raise_for_status()
        body = response.json()
        usage = body.get("usage") or {}
        return {
            "content": _provider_response_to_text(provider_name, body),
            "usage": {
                "input_tokens": usage.get("input_tokens", 0),
                "output_tokens": usage.get("output_tokens", 0),
            },
            "model": model,
            "provider": provider_name,
        }

    if provider_name == "gemini":
        key = _require_api_key(provider_name)
        parts = []
        for message in messages:
            if message.get("role") == "system":
                parts.append({"text": f"System: {message.get('content', '')}"})
            else:
                parts.append({"text": f"{message.get('role', 'user').title()}: {message.get('content', '')}"})
        payload = {"contents": [{"parts": parts}]}
        response = httpx.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}",
            json=payload,
            timeout=60,
        )
        response.raise_for_status()
        body = response.json()
        return {
            "content": _provider_response_to_text(provider_name, body),
            "usage": {"prompt_tokens": 0, "completion_tokens": 0},
            "model": model,
            "provider": provider_name,
        }

    if provider_name == "openrouter":
        key = _require_api_key(provider_name)
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if response_format:
            payload["response_format"] = response_format
        response = httpx.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json=payload,
            timeout=60,
        )
        response.raise_for_status()
        body = response.json()
        usage = body.get("usage") or {}
        return {
            "content": _provider_response_to_text(provider_name, body),
            "usage": {
                "prompt_tokens": usage.get("prompt_tokens", 0),
                "completion_tokens": usage.get("completion_tokens", 0),
            },
            "model": model,
            "provider": provider_name,
        }

    raise LLMProviderError(f"Unsupported provider '{provider_name}'.")


def generate_completion(*, messages: list[dict], provider: str | None = None, model: str | None = None, temperature: float = 0, max_tokens: int = 600, response_format: dict | None = None) -> dict[str, Any]:
    primary_provider, _ = resolve_provider_and_model(provider, model)
    providers_to_try = [primary_provider]
    fallback_provider = _normalize_provider(settings.LLM_FALLBACK_PROVIDER)
    if fallback_provider and fallback_provider not in providers_to_try:
        providers_to_try.append(fallback_provider)

    primary_error: Exception | None = None
    start = time.perf_counter()
    for provider_name in providers_to_try:
        try:
            _, provider_model = resolve_provider_and_model(provider_name, model)
            result = _generate_once(
                provider_name,
                messages=messages,
                model=provider_model,
                temperature=temperature,
                max_tokens=max_tokens,
                response_format=response_format,
            )
            result["latency_ms"] = int((time.perf_counter() - start) * 1000)
            return result
        except Exception as exc:
            if primary_error is None:
                primary_error = exc
    if primary_error is None:
        raise LLMProviderError("LLM request failed without an error message.")
    raise LLMProviderError(str(primary_error))
