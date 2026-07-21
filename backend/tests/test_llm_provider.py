import json
from app.llm_provider import resolve_provider_and_model, extract_json_text, _generate_once


def test_resolve_provider_and_model_uses_requested_provider():
    provider, model = resolve_provider_and_model("openai")

    assert provider == "openai"
    assert model == "gpt-4.1-mini"


def test_resolve_provider_and_model_preserves_explicit_model_name():
    provider, model = resolve_provider_and_model("llama-3.3-70b-versatile")

    assert provider == "groq"
    assert model == "llama-3.3-70b-versatile"


# --- extract_json_text: markdown-fence stripping ---
# Regression for a real bug found via live testing: Gemini returned a
# perfectly correct SQL answer wrapped in a ```json ... ``` fence, which a
# strict json.loads() rejected outright — silently discarding a right answer
# as "couldn't generate a valid query."

def test_extract_json_text_strips_json_fence():
    raw = '```json\n{"sql": "SELECT 1", "needs_clarification": false}\n```'
    assert extract_json_text(raw) == '{"sql": "SELECT 1", "needs_clarification": false}'
    assert json.loads(extract_json_text(raw))["sql"] == "SELECT 1"


def test_extract_json_text_strips_bare_fence_no_language_tag():
    raw = '```\n{"ok": true}\n```'
    assert extract_json_text(raw) == '{"ok": true}'


def test_extract_json_text_leaves_unfenced_json_untouched():
    raw = '{"sql": "SELECT 1"}'
    assert extract_json_text(raw) == '{"sql": "SELECT 1"}'


def test_extract_json_text_handles_none():
    assert extract_json_text(None) is None


def test_extract_json_text_trims_surrounding_whitespace():
    raw = '  \n```json\n{"a": 1}\n```\n  '
    assert extract_json_text(raw) == '{"a": 1}'


# --- Gemini branch: response_format wires into native JSON mode ---

def test_gemini_generate_once_sets_response_mime_type_when_json_requested(monkeypatch):
    captured = {}

    class _FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": '{"sql": "SELECT 1"}'}]}}]}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["payload"] = json
        return _FakeResponse()

    monkeypatch.setattr("app.llm_provider.httpx.post", fake_post)
    monkeypatch.setattr("app.llm_provider.settings.GEMINI_API_KEY", "test-key")

    result = _generate_once(
        "gemini", messages=[{"role": "user", "content": "hi"}], model="gemini-flash-latest",
        temperature=0, max_tokens=100, response_format={"type": "json_object"},
    )

    assert captured["payload"]["generationConfig"]["responseMimeType"] == "application/json"
    assert result["content"] == '{"sql": "SELECT 1"}'


def test_gemini_generate_once_omits_response_mime_type_when_not_requested(monkeypatch):
    captured = {}

    class _FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": "hello"}]}}]}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["payload"] = json
        return _FakeResponse()

    monkeypatch.setattr("app.llm_provider.httpx.post", fake_post)
    monkeypatch.setattr("app.llm_provider.settings.GEMINI_API_KEY", "test-key")

    _generate_once(
        "gemini", messages=[{"role": "user", "content": "hi"}], model="gemini-flash-latest",
        temperature=0, max_tokens=100, response_format=None,
    )

    assert "responseMimeType" not in captured["payload"]["generationConfig"]
