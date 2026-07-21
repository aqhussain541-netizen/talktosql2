import json
import re
import time
from typing import Any

import httpx
from groq import Groq

from app.config import settings


class LLMProviderError(Exception):
    pass


# Defense-in-depth: strip anything key-shaped out of a provider error string
# before it can propagate to the client (a 502 body) or the audit log
# (QueryLog.error_message / LLMCallLog.response_text). The per-org API key must
# never survive in an error message even if a provider echoes it back in a URL,
# header dump, or JSON body. Belt-and-suspenders alongside sending every key in
# a header rather than a URL query string.
# Prefix patterns: keep group 1 (the harmless prefix like "key=" or
# "Authorization: Bearer "), replace the secret value that follows.
_SECRET_PREFIX_PATTERNS = [
    re.compile(r"(?i)(key=)[^&\s\"']+"),                                  # ...?key=SECRET
    re.compile(r"(?i)(x-goog-api-key['\"]?\s*[:=]\s*['\"]?)[^\s,'\"}]+"),
    re.compile(r"(?i)(authorization['\"]?\s*[:=]\s*['\"]?(?:bearer\s+)?)[^\s,'\"}]+"),
    re.compile(r"(?i)(x-api-key['\"]?\s*[:=]\s*['\"]?)[^\s,'\"}]+"),
]
# Whole-match patterns: the entire match IS the secret — replace all of it.
_SECRET_WHOLE_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{6,}"),    # OpenAI / OpenRouter-style keys
    re.compile(r"AIza[A-Za-z0-9_\-]{10,}"),  # Google API keys
    re.compile(r"gsk_[A-Za-z0-9_\-]{6,}"),   # Groq keys
]


def _redact_secrets(text: str) -> str:
    if not text:
        return text
    redacted = text
    for pattern in _SECRET_PREFIX_PATTERNS:
        redacted = pattern.sub(r"\1[REDACTED]", redacted)
    for pattern in _SECRET_WHOLE_PATTERNS:
        redacted = pattern.sub("[REDACTED]", redacted)
    return redacted


_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```$", re.DOTALL)


def extract_json_text(raw: str) -> str:
    """Strip a wrapping ```json ... ``` (or bare ``` ... ```) markdown fence
    from an LLM response that is supposed to be a raw JSON object.

    Every provider is instructed (and where supported, structurally forced via
    response_format/JSON mode) to output ONLY JSON — but some models still wrap
    an otherwise-correct answer in a code fence anyway. Found via real-world
    testing: Gemini returned a perfectly correct SQL answer fenced in
    ```json ... ```, which a strict json.loads() rejected outright, silently
    discarding a right answer as "couldn't generate a valid query." This is a
    defensive step BEFORE parsing, not a replacement for provider-side JSON
    mode (see the gemini branch of _generate_once) — it's cheap, provider-
    agnostic insurance for whichever model does this.
    """
    if raw is None:
        return raw
    text = raw.strip()
    m = _JSON_FENCE_RE.match(text)
    if m:
        return m.group(1).strip()
    return text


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


def _generate_once(provider_name: str, *, messages: list[dict], model: str, temperature: float, max_tokens: int, response_format: dict | None = None, api_key: str | None = None) -> dict[str, Any]:
    # api_key: when provided (a per-organization LLM override, see resolve_org_llm),
    # it is used instead of the global env key for this provider. When falsy, the
    # behavior is byte-for-byte identical to the global-key-only path — each
    # provider branch falls back to _require_api_key(provider_name). The key is
    # only ever passed as a function argument / request header, never placed into
    # `messages`, so it can never reach prompt_text logging.
    if provider_name == "groq":
        client = Groq(api_key=api_key or _require_api_key(provider_name), base_url=settings.GROQ_BASE_URL or None)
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
        key = api_key or _require_api_key(provider_name)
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
        key = api_key or _require_api_key(provider_name)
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
        key = api_key or _require_api_key(provider_name)
        parts = []
        for message in messages:
            if message.get("role") == "system":
                parts.append({"text": f"System: {message.get('content', '')}"})
            else:
                parts.append({"text": f"{message.get('role', 'user').title()}: {message.get('content', '')}"})
        effective_max_tokens = max_tokens
        if response_format:
            # Gemini's own structured-output mode — without this it only has the
            # prompt's "output only JSON" instruction to go on, and readily wraps
            # its (often perfectly correct) answer in a ```json ... ``` fence,
            # which then fails a strict json.loads() and gets silently discarded
            # by the caller as "couldn't generate a valid query" — throwing away
            # a right answer because of a formatting quirk, not a real failure.
            #
            # Found via live testing: some Gemini model versions ("flash-latest"
            # resolves to a reasoning-capable model at the time of writing) spend
            # a variable, often large chunk of maxOutputTokens on internal
            # "thinking" tokens BEFORE the visible answer — e.g. ~580 of a 600
            # budget for a trivial single-table COUNT query — leaving only a
            # handful of tokens for the actual JSON, which then gets cut off
            # mid-string and fails to parse. Attempting to disable thinking via
            # generationConfig.thinkingConfig returned 400 Invalid Argument on
            # this model version, so instead we give JSON-mode calls a generous
            # token floor: raising the cap costs nothing extra (Gemini bills only
            # tokens actually generated, and the model still stops on its own),
            # it just removes the truncation risk regardless of how much a given
            # model version spends on thinking.
            effective_max_tokens = max(max_tokens, 3000)
        generation_config = {"temperature": temperature, "maxOutputTokens": effective_max_tokens}
        if response_format:
            generation_config["responseMimeType"] = "application/json"
        payload = {"contents": [{"parts": parts}], "generationConfig": generation_config}
        # Send the key in a header, NOT the URL query string — httpx embeds the
        # full URL in HTTPStatusError messages, so a "?key=..." would leak the
        # (possibly per-org) key into error strings that reach the client and
        # the audit log. The Gemini API accepts x-goog-api-key as an equivalent.
        response = httpx.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            json=payload,
            timeout=60,
        )
        response.raise_for_status()
        body = response.json()
        usage = body.get("usageMetadata") or {}
        return {
            "content": _provider_response_to_text(provider_name, body),
            "usage": {
                "prompt_tokens": usage.get("promptTokenCount", 0),
                "completion_tokens": usage.get("candidatesTokenCount", 0),
            },
            "model": model,
            "provider": provider_name,
        }

    if provider_name == "openrouter":
        key = api_key or _require_api_key(provider_name)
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


def generate_completion(*, messages: list[dict], provider: str | None = None, model: str | None = None, temperature: float = 0, max_tokens: int = 600, response_format: dict | None = None, api_key: str | None = None) -> dict[str, Any]:
    primary_provider, _ = resolve_provider_and_model(provider, model)
    providers_to_try = [primary_provider]
    # Fallback suppression: when an explicit api_key is supplied (a per-org LLM
    # override is active), we must NEVER attempt the platform's global
    # LLM_FALLBACK_PROVIDER — an org's query must not silently fall back onto
    # the platform's own key/provider. Only the global-key path (api_key is
    # None) keeps today's cross-provider fallback behavior exactly.
    if not api_key:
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
                api_key=api_key,
            )
            result["latency_ms"] = int((time.perf_counter() - start) * 1000)
            return result
        except Exception as exc:
            if primary_error is None:
                primary_error = exc
    if primary_error is None:
        raise LLMProviderError("LLM request failed without an error message.")
    raise LLMProviderError(_redact_secrets(str(primary_error)))


def resolve_org_llm(org) -> tuple[str | None, str | None, str | None]:
    """Resolve a per-organization LLM override into (provider, model, api_key).

    Returns the org's own provider/model/decrypted-API-key ONLY when the org
    has BOTH llm_provider AND llm_api_key_encrypted set — a half-configured
    override (provider but no key, or vice versa) never activates and falls
    through to the global default (returns all-None). The decrypt happens
    inside this helper so the plaintext key never lands in a variable the
    caller might log; the caller passes it straight through as a function
    argument to generate_completion(..., api_key=...).
    """
    if org is not None and getattr(org, "llm_provider", None) and getattr(org, "llm_api_key_encrypted", None):
        from app import security
        try:
            return org.llm_provider, org.llm_model, security.decrypt(org.llm_api_key_encrypted)
        except Exception:
            # Ciphertext undecryptable (e.g. ENCRYPTION_KEY rotated) — fall back
            # to the global default rather than 500-ing every query for this org.
            # The exception is swallowed deliberately: it can only reference the
            # ciphertext, never the plaintext key, but we don't propagate it.
            import logging
            logging.getLogger("app.llm_provider").warning(
                "org llm key undecryptable; falling back to global provider",
                extra={"event": "org_llm_key_decrypt_failed"},
            )
    return None, None, None
