"""Tests for app/glossary_generator.py — LLM-assisted glossary term suggestion."""
import json
from app import glossary_generator as gg


def _install_fake_llm(monkeypatch, content: str):
    def fake_generate_completion(**kwargs):
        return {"content": content, "raw_prompt": kwargs}
    monkeypatch.setattr(gg, "generate_completion", fake_generate_completion)
    return fake_generate_completion


def test_generate_glossary_suggestions_without_profile_omits_sample_values(monkeypatch):
    captured = {}

    def fake_generate_completion(**kwargs):
        captured["messages"] = kwargs["messages"]
        return {"content": '{"suggestions": []}'}
    monkeypatch.setattr(gg, "generate_completion", fake_generate_completion)

    schema = {"inv": {"columns": [{"name": "p1", "type": "REAL"}], "foreign_keys": []}}
    gg.generate_glossary_suggestions(schema)

    prompt = captured["messages"][1]["content"]
    assert "p1 REAL" in prompt
    assert "sample values" not in prompt


def test_generate_glossary_suggestions_includes_sample_values_when_profiled(monkeypatch):
    captured = {}

    def fake_generate_completion(**kwargs):
        captured["messages"] = kwargs["messages"]
        return {"content": '{"suggestions": []}'}
    monkeypatch.setattr(gg, "generate_completion", fake_generate_completion)

    schema = {"inv": {"columns": [{"name": "p1", "type": "REAL"}], "foreign_keys": []}}
    profile = {"inv": {"columns": {"p1": {"sample_values": ["45.0", "12.5", "199.0"]}}}}
    gg.generate_glossary_suggestions(schema, profile=profile)

    prompt = captured["messages"][1]["content"]
    assert "sample values: 45.0, 12.5, 199.0" in prompt


def test_generate_glossary_suggestions_ignores_profile_entries_for_unknown_columns(monkeypatch):
    # A profile with a stale/renamed column shouldn't crash the prompt builder —
    # it just never gets a sample-values annotation for that column.
    captured = {}

    def fake_generate_completion(**kwargs):
        captured["messages"] = kwargs["messages"]
        return {"content": '{"suggestions": []}'}
    monkeypatch.setattr(gg, "generate_completion", fake_generate_completion)

    schema = {"inv": {"columns": [{"name": "p1", "type": "REAL"}], "foreign_keys": []}}
    profile = {"inv": {"columns": {"some_other_col": {"sample_values": ["x"]}}}}
    gg.generate_glossary_suggestions(schema, profile=profile)

    prompt = captured["messages"][1]["content"]
    assert "p1 REAL" in prompt
    assert "sample values" not in prompt


def test_generate_glossary_suggestions_still_validates_against_real_schema(monkeypatch):
    # Sample-value hints must not loosen the existing hallucination guard —
    # a suggestion for a nonexistent column is still dropped.
    def fake_generate_completion(**kwargs):
        return {"content": json.dumps({"suggestions": [
            {"term": "Price", "table_name": "inv", "column_name": "nonexistent_col"},
            {"term": "Price", "table_name": "inv", "column_name": "p1", "synonyms": "cost, unit price"},
        ]})}
    monkeypatch.setattr(gg, "generate_completion", fake_generate_completion)

    schema = {"inv": {"columns": [{"name": "p1", "type": "REAL"}], "foreign_keys": []}}
    profile = {"inv": {"columns": {"p1": {"sample_values": ["45.0", "12.5"]}}}}
    results = gg.generate_glossary_suggestions(schema, profile=profile)

    assert len(results) == 1
    assert results[0]["column_name"] == "p1"
