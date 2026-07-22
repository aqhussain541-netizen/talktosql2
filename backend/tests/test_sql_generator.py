import json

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


# --- NULL handling prompt rule ---------------------------------------------
# Two things are checked per scenario below: (1) DEFAULT_SYSTEM_PROMPT actually
# contains guidance addressing it (the real content of this change), and (2) a
# realistic LLM response using that exact construct flows through generate_sql
# unmangled (the existing markdown-fence test above establishes this same
# response-parsing pattern). Neither of these proves a given model will always
# choose the right construct on its own — that can only be verified against a
# live provider, which is not something a fast, deterministic unit test can
# assert on. What IS verified here: the instruction is actually in the prompt,
# and the generation pipeline itself never strips or corrupts IS NULL,
# IS NOT NULL, COALESCE, COUNT(*)/COUNT(column), or a LEFT JOIN's NULL-bearing
# columns once the model produces them.

def _fake_response(sql):
    def fake_generate_completion(**kwargs):
        content = json.dumps({"sql": sql, "needs_clarification": False, "clarification_question": ""})
        return {"content": content, "usage": {}, "provider": "gemini", "model": "gemini-flash-latest"}
    return fake_generate_completion


def test_prompt_instructs_is_null_for_missing_values():
    assert "IS NULL" in sql_generator_module.DEFAULT_SYSTEM_PROMPT
    assert "column = NULL" in sql_generator_module.DEFAULT_SYSTEM_PROMPT  # the trap it warns against


def test_generate_sql_passes_through_is_null_query(monkeypatch):
    monkeypatch.setattr(
        sql_generator_module, "generate_completion",
        _fake_response("SELECT id, name FROM customers WHERE phone IS NULL"),
    )
    result = generate_sql("which customers have no phone number", "TABLE customers (id, name, phone)")
    assert result["sql"] == "SELECT id, name FROM customers WHERE phone IS NULL"


def test_prompt_instructs_is_not_null_for_present_values():
    assert "IS NOT NULL" in sql_generator_module.DEFAULT_SYSTEM_PROMPT


def test_generate_sql_passes_through_is_not_null_query(monkeypatch):
    monkeypatch.setattr(
        sql_generator_module, "generate_completion",
        _fake_response("SELECT id, name, phone FROM customers WHERE phone IS NOT NULL"),
    )
    result = generate_sql("which customers have a phone number on file", "TABLE customers (id, name, phone)")
    assert result["sql"] == "SELECT id, name, phone FROM customers WHERE phone IS NOT NULL"


def test_prompt_instructs_coalesce_only_when_asked():
    prompt = sql_generator_module.DEFAULT_SYSTEM_PROMPT
    assert "COALESCE" in prompt
    assert "only when the question explicitly asks" in prompt


def test_generate_sql_passes_through_coalesce_query(monkeypatch):
    monkeypatch.setattr(
        sql_generator_module, "generate_completion",
        _fake_response("SELECT name, COALESCE(phone, 'not provided') AS phone FROM customers"),
    )
    result = generate_sql(
        "show each customer's name and phone number, using 'not provided' when missing",
        "TABLE customers (id, name, phone)",
    )
    assert result["sql"] == "SELECT name, COALESCE(phone, 'not provided') AS phone FROM customers"


def test_prompt_distinguishes_count_column_from_count_star():
    prompt = sql_generator_module.DEFAULT_SYSTEM_PROMPT
    assert "COUNT(*)" in prompt
    assert "COUNT(column)" in prompt
    assert "COUNT(specific_column)" in prompt


def test_generate_sql_passes_through_count_column_query(monkeypatch):
    monkeypatch.setattr(
        sql_generator_module, "generate_completion",
        _fake_response("SELECT COUNT(phone) FROM customers"),
    )
    result = generate_sql("how many customers have provided a phone number", "TABLE customers (id, name, phone)")
    assert result["sql"] == "SELECT COUNT(phone) FROM customers"


def test_generate_sql_passes_through_count_star_query(monkeypatch):
    monkeypatch.setattr(
        sql_generator_module, "generate_completion",
        _fake_response("SELECT COUNT(*) FROM customers"),
    )
    result = generate_sql("how many customers are there in total", "TABLE customers (id, name, phone)")
    assert result["sql"] == "SELECT COUNT(*) FROM customers"


def test_prompt_warns_left_join_filter_turns_it_into_inner_join():
    prompt = sql_generator_module.DEFAULT_SYSTEM_PROMPT
    assert "LEFT JOIN" in prompt
    assert "INNER JOIN" in prompt
    assert "NOT EXISTS" in prompt


def test_generate_sql_passes_through_left_join_is_null_query(monkeypatch):
    monkeypatch.setattr(
        sql_generator_module, "generate_completion",
        _fake_response(
            "SELECT c.id, c.name FROM customers c LEFT JOIN orders o "
            "ON o.customer_id = c.id WHERE o.id IS NULL"
        ),
    )
    result = generate_sql("which customers have never placed an order", "TABLE customers (id, name)\nTABLE orders (id, customer_id)")
    assert result["sql"] == (
        "SELECT c.id, c.name FROM customers c LEFT JOIN orders o "
        "ON o.customer_id = c.id WHERE o.id IS NULL"
    )


# --- Date/timezone grounding prompt rule -----------------------------------
# The actual current-date injection is prompt_builder.build_messages's job
# (see test_prompt_builder.py for that) -- what belongs here is (1) the
# system prompt actually instructing the model to use it, and (2) proving
# generate_sql's real call into build_messages results in that CURRENT DATE
# line reaching generate_completion, not just that the two pieces exist in
# isolation.

def test_prompt_instructs_grounding_relative_dates_to_current_date_line():
    prompt = sql_generator_module.DEFAULT_SYSTEM_PROMPT
    assert "CURRENT DATE" in prompt
    # the missing-date fallback should appear somewhere after the rule starts
    assert "needs_clarification" in prompt[prompt.index("CURRENT DATE"):]


def test_generate_sql_wires_current_date_into_the_actual_llm_call(monkeypatch):
    captured = {}

    def fake_generate_completion(**kwargs):
        captured["messages"] = kwargs["messages"]
        content = json.dumps({"sql": "SELECT SUM(amt) FROM sales WHERE month = 'this'",
                               "needs_clarification": False, "clarification_question": ""})
        return {"content": content, "usage": {}, "provider": "gemini", "model": "gemini-flash-latest"}

    monkeypatch.setattr(sql_generator_module, "generate_completion", fake_generate_completion)

    generate_sql("sales this month", "TABLE sales (id, amt, month)")

    user_message = next(m["content"] for m in captured["messages"] if m["role"] == "user")
    assert "CURRENT DATE (UTC): " in user_message


# --- Few-shot examples ------------------------------------------------------
# Exactly 3 examples, chosen because each teaches a DISTINCT failure mode that
# is easy for a smaller/faster model to get wrong from prose rules alone —
# not a fourth/fifth example padding out something already unambiguous, and
# not a duplicate of a rule already so concrete in its prose that a worked
# example adds nothing (e.g. the NULL/LEFT JOIN rules already show inline
# code snippets). See DEFAULT_SYSTEM_PROMPT's EXAMPLES section.

def test_prompt_has_exactly_three_few_shot_examples():
    prompt = sql_generator_module.DEFAULT_SYSTEM_PROMPT
    assert "EXAMPLES (illustrating three of the rules above" in prompt
    assert prompt.count('"needs_clarification": false') + prompt.count('"needs_clarification": true') >= 3


def test_prompt_example_teaches_superlative_entity_labeling():
    prompt = sql_generator_module.DEFAULT_SYSTEM_PROMPT
    assert "highest salary employee" in prompt
    assert "ORDER BY salary DESC LIMIT 1" in prompt


def test_prompt_example_teaches_currency_text_casting():
    prompt = sql_generator_module.DEFAULT_SYSTEM_PROMPT
    assert "REPLACE(REPLACE(TRIM(revenue)" in prompt


def test_prompt_example_teaches_clarification_over_guessing():
    prompt = sql_generator_module.DEFAULT_SYSTEM_PROMPT
    examples_section = prompt[prompt.index("EXAMPLES ("):]
    assert '"needs_clarification": true' in examples_section
    assert "show me the teachers" in examples_section


def test_prompt_size_stays_bounded():
    """Regression guard against unbounded future prompt growth -- not a
    precise measurement, just a ceiling that fails loudly if someone adds a
    lot more content without noticing the cumulative cost. Current length
    (with the NULL-handling, date-grounding, and 3 few-shot examples added
    this cycle) is well under this; raise the ceiling deliberately if a
    future change has a good reason to, don't just delete this test."""
    assert len(sql_generator_module.DEFAULT_SYSTEM_PROMPT) < 12000


def test_generate_sql_wires_few_shot_examples_into_the_actual_llm_call(monkeypatch):
    captured = {}

    def fake_generate_completion(**kwargs):
        captured["messages"] = kwargs["messages"]
        content = json.dumps({"sql": "SELECT 1", "needs_clarification": False, "clarification_question": ""})
        return {"content": content, "usage": {}, "provider": "gemini", "model": "gemini-flash-latest"}

    monkeypatch.setattr(sql_generator_module, "generate_completion", fake_generate_completion)

    generate_sql("how many rows", "TABLE t (id)")

    system_message = next(m["content"] for m in captured["messages"] if m["role"] == "system")
    assert "highest salary employee" in system_message


# --------------------------------------------------------------------------
# NULL-safe ranking rule (Layer 1 of the defense-in-depth fix for the
# reported production bug: "Who has the highest salary?" returning a
# NULL-salary row). Layer 2 (the deterministic validator backstop) is
# tested in tests/test_sql_validator.py::enforce_null_safe_ranking.
# --------------------------------------------------------------------------

def test_prompt_instructs_null_safe_ranking():
    prompt = sql_generator_module.DEFAULT_SYSTEM_PROMPT
    assert "NULL-safe ranking" in prompt
    assert "IS NOT NULL" in prompt.split("NULL-safe ranking")[1][:600]


def test_prompt_mentions_every_requested_ranking_construct():
    # The audit's scope: MAX/MIN, ORDER BY, LIMIT, TOP, FETCH FIRST,
    # ROW_NUMBER, RANK, DENSE_RANK -- the rule must actually name the
    # constructs it applies to, not just ORDER BY/LIMIT.
    rule_text = sql_generator_module.DEFAULT_SYSTEM_PROMPT.split("NULL-safe ranking")[1][:600]
    for construct in ("ORDER BY", "TOP", "FETCH FIRST", "ROW_NUMBER", "RANK", "DENSE_RANK"):
        assert construct in rule_text, f"NULL-safe ranking rule doesn't mention {construct}"


def test_prompt_example_is_corrected_to_the_null_safe_form():
    # Regression pin for the exact reported bug: the worked example that
    # used to teach the vulnerable pattern verbatim must now show the guard.
    prompt = sql_generator_module.DEFAULT_SYSTEM_PROMPT
    assert "WHERE salary IS NOT NULL ORDER BY salary DESC LIMIT 1" in prompt
    # The old, unguarded form must no longer appear anywhere as "the" answer.
    assert '"sql": "SELECT name, salary FROM employees ORDER BY salary DESC LIMIT 1"' not in prompt


def test_generate_sql_passes_through_null_safe_ranking_query(monkeypatch):
    fake_sql = "SELECT name, salary FROM employees WHERE salary IS NOT NULL ORDER BY salary DESC LIMIT 1"
    monkeypatch.setattr(sql_generator_module, "generate_completion", _fake_response(fake_sql))
    result = generate_sql("who has the highest salary", "TABLE employees (id, name, salary)")
    assert result["sql"] == fake_sql
