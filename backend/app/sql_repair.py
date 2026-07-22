import json
from app.config import settings
from app.llm_provider import generate_completion, LLMProviderError, extract_json_text

REPAIR_SYSTEM_PROMPT = """You are a SQL repair assistant. You are given a SQL SELECT statement that failed
to execute against the real database, the exact database error message, and the schema. Fix the SQL so it
executes correctly, using ONLY tables/columns that actually exist in the schema provided.

Rules:
- Fix ONLY what the error indicates is wrong (e.g. a misspelled column name) — do not
  redesign the query's logic or change what it's asking for.
- The corrected query MUST remain a single read-only SELECT statement.
- If you cannot determine a safe fix from the schema and error message alone, return
  {"repaired": false, "sql": "", "reason": "short explanation"} rather than guessing.
- Return STRICT JSON ONLY, no markdown fences, no commentary, in this exact shape:
  {"repaired": true, "sql": "SELECT ...", "reason": "short explanation of what was fixed"}
"""


class SqlRepairError(Exception):
    pass


def repair_sql(question: str, failed_sql: str, error_message: str, semantic_context: str, model: str = None, provider: str = None, call_sink: list | None = None, api_key: str | None = None) -> dict:
    """
    Attempts ONE repair pass when a validated, security-approved SQL statement
    still fails at actual execution against the customer's DB (e.g. "no such
    column: customername" because the LLM guessed a plausible but wrong column
    name). This is deliberately narrow in scope:

    - Only ever called after the query already PASSED sql_validator.py (SELECT-only,
      no blocked keywords/tables) — repair never sees or touches a security-blocked
      query. A blocked DROP/UPDATE/unauthorized-table query is a boundary, not a bug,
      and must never get an automatic retry.
    - The repaired SQL is re-validated through sql_validator.py again before
      execution by the caller (main.py) — repair does not bypass that gate.
    - Only attempted once per question, not looped — an LLM that can't fix it in
      one guided attempt with the exact error message should surface the error
      to the user rather than retry indefinitely (cost + latency control).

    Returns: {"repaired": bool, "sql": str, "reason": str}
    """
    user_prompt = f"""{semantic_context}

ORIGINAL QUESTION:
{question}

SQL THAT FAILED:
{failed_sql}

DATABASE ERROR:
{error_message}
"""

    messages = [
        {"role": "system", "content": REPAIR_SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]

    try:
        response = generate_completion(
            messages=messages,
            provider=provider,
            model=model,
            temperature=0,
            max_tokens=settings.MAX_SQL_GEN_TOKENS,
            response_format={"type": "json_object"},
            api_key=api_key,
        )
        raw = response["content"]
    except LLMProviderError as e:
        if call_sink is not None:
            call_sink.append({
                "call_type": "repair",
                "provider": provider,
                "model": model,
                "prompt_text": json.dumps(messages),
                "response_text": f"LLM call failed during repair: {e}",
                "input_tokens": 0,
                "output_tokens": 0,
                "latency_ms": 0,
            })
        raise SqlRepairError(f"LLM call failed during repair: {e}")

    if call_sink is not None:
        usage = response.get("usage") or {}
        call_sink.append({
            "call_type": "repair",
            "provider": response.get("provider") or provider,
            "model": response.get("model") or model,
            "prompt_text": json.dumps(messages),
            "response_text": raw,
            "input_tokens": usage.get("prompt_tokens", usage.get("input_tokens", 0)),
            "output_tokens": usage.get("completion_tokens", usage.get("output_tokens", 0)),
            "latency_ms": response.get("latency_ms", 0),
        })

    try:
        parsed = json.loads(extract_json_text(raw))
    except (json.JSONDecodeError, AttributeError) as e:
        raise SqlRepairError(f"LLM returned unparseable repair output: {e}")

    return {
        "repaired": bool(parsed.get("repaired", False)),
        "sql": (parsed.get("sql") or "").strip(),
        "reason": parsed.get("reason", ""),
    }
