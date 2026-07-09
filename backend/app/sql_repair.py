import json
from groq import Groq
from app.config import settings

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


def repair_sql(question: str, failed_sql: str, error_message: str, semantic_context: str, model: str = None) -> dict:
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
    if not settings.GROQ_API_KEY:
        raise SqlRepairError("GROQ_API_KEY is not set — cannot attempt SQL repair.")

    client = Groq(api_key=settings.GROQ_API_KEY, base_url=settings.GROQ_BASE_URL or None)
    model = model or settings.GROQ_MODEL

    user_prompt = f"""{semantic_context}

ORIGINAL QUESTION:
{question}

SQL THAT FAILED:
{failed_sql}

DATABASE ERROR:
{error_message}
"""

    try:
        response = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": REPAIR_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0,
            max_tokens=settings.MAX_SQL_GEN_TOKENS,
            response_format={"type": "json_object"},
        )
        raw = response.choices[0].message.content
    except Exception as e:
        raise SqlRepairError(f"LLM call failed during repair: {e}")

    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, AttributeError) as e:
        raise SqlRepairError(f"LLM returned unparseable repair output: {e}")

    return {
        "repaired": bool(parsed.get("repaired", False)),
        "sql": (parsed.get("sql") or "").strip(),
        "reason": parsed.get("reason", ""),
    }
