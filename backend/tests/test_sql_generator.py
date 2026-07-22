from app.sql_generator import format_result_for_chat


def test_format_result_for_chat_lists_small_row_results():
    columns = ["teacher_name", "amount"]
    rows = [["Amit Sharma", 45000], ["Priya Patel", 52000]]

    text = format_result_for_chat("show salary details", columns, rows)

    assert "Amit Sharma" in text
    assert "45000" in text
    assert "Priya Patel" in text
    assert "52000" in text


def test_format_result_for_chat_uses_hinglish_intro_for_hinglish_question():
    columns = ["teacher_name", "amount"]
    rows = [["Amit Sharma", 45000]]

    text = format_result_for_chat("salary details dikhao", columns, rows)

    assert "Yeh raha result" in text
    assert "Amit Sharma" in text


# --- generate_sql: markdown-fenced JSON regression (real bug found via live testing) ---
# Gemini returned this EXACT response (captured from a live audit log) for
# "total revenue from shipped orders" against a real database — a fenced but
# otherwise perfectly correct answer. Before extract_json_text(), this fell
# through json.loads() and was silently replaced with the generic "couldn't
# generate a valid query" fallback, discarding a right answer.

import app.sql_generator as sql_generator_module
from app.sql_generator import generate_sql

_REAL_GEMINI_FENCED_RESPONSE = (
    "```json\n"
    "{\n"
    '  "sql": "SELECT SUM(amt) AS total_revenue FROM orders WHERE LOWER(Status) = \'shipped\'",\n'
    '  "needs_clarification": false,\n'
    '  "clarification_question": ""\n'
    "}\n"
    "```"
)


def test_generate_sql_parses_markdown_fenced_gemini_response(monkeypatch):
    def fake_generate_completion(**kwargs):
        return {"content": _REAL_GEMINI_FENCED_RESPONSE, "usage": {}, "provider": "gemini", "model": "gemini-flash-latest"}

    monkeypatch.setattr(sql_generator_module, "generate_completion", fake_generate_completion)

    result = generate_sql("total revenue from shipped orders", "TABLE orders (amt, Status)")

    assert result["needs_clarification"] is False
    assert result["sql"] == "SELECT SUM(amt) AS total_revenue FROM orders WHERE LOWER(Status) = 'shipped'"
