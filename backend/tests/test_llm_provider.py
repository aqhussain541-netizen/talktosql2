from app.llm_provider import resolve_provider_and_model


def test_resolve_provider_and_model_uses_requested_provider():
    provider, model = resolve_provider_and_model("openai")

    assert provider == "openai"
    assert model == "gpt-4.1-mini"


def test_resolve_provider_and_model_preserves_explicit_model_name():
    provider, model = resolve_provider_and_model("llama-3.3-70b-versatile")

    assert provider == "groq"
    assert model == "llama-3.3-70b-versatile"
