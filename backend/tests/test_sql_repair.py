"""Tests for app/sql_repair.py — using a fake Groq client so these run without
a real API key/network call, same pattern as the glossary_generator tests."""
import json
import pytest
from app.sql_repair import repair_sql, SqlRepairError
import app.sql_repair as sql_repair_module


class _FakeMessage:
    def __init__(self, content):
        self.content = content


class _FakeChoice:
    def __init__(self, content):
        self.message = _FakeMessage(content)


class _FakeResponse:
    def __init__(self, content):
        self.choices = [_FakeChoice(content)]


def _install_fake_groq(monkeypatch, response_json: dict):
    # repair_sql now goes through app.llm_provider.generate_completion (provider-
    # aware) rather than instantiating a Groq client directly, so patch that —
    # it returns a dict whose "content" is the raw model string.
    def fake_generate_completion(**kwargs):
        return {"content": json.dumps(response_json)}

    monkeypatch.setattr(sql_repair_module, "generate_completion", fake_generate_completion)
    monkeypatch.setattr(sql_repair_module.settings, "GROQ_API_KEY", "test-dummy-key")


def test_successful_repair_returns_corrected_sql(monkeypatch):
    _install_fake_groq(monkeypatch, {
        "repaired": True,
        "sql": "SELECT customer_name FROM customers",
        "reason": "customername does not exist; corrected to customer_name",
    })
    result = repair_sql(
        question="show customer names",
        failed_sql="SELECT customername FROM customers",
        error_message="no such column: customername",
        semantic_context="TABLE customers (id, customer_name)",
    )
    assert result["repaired"] is True
    assert result["sql"] == "SELECT customer_name FROM customers"


def test_repair_can_decline_when_unfixable(monkeypatch):
    _install_fake_groq(monkeypatch, {
        "repaired": False, "sql": "", "reason": "cannot determine the correct column from schema",
    })
    result = repair_sql(
        question="show something",
        failed_sql="SELECT bogus_col FROM customers",
        error_message="no such column: bogus_col",
        semantic_context="TABLE customers (id, name)",
    )
    assert result["repaired"] is False


def test_missing_api_key_raises_before_calling_llm(monkeypatch):
    monkeypatch.setattr(sql_repair_module.settings, "GROQ_API_KEY", "")
    with pytest.raises(SqlRepairError):
        repair_sql("q", "SELECT 1", "error", "context")
