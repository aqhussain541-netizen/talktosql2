import json
from groq import Groq
from app.config import settings
from app.prompt_builder import build_messages

DEFAULT_SYSTEM_PROMPT = """You are a careful SQL generator. You convert natural-language questions into a SINGLE
read-only SELECT statement for the given database schema.

Rules:
- Output ONLY valid JSON: {"sql": "...", "needs_clarification": false, "clarification_question": ""}
- If the question could plausibly match MORE THAN ONE column (e.g. the user says
  "amount" but the schema has both "purchase_amount" and "sales_amount"; or the
  question is vague about a time range, status, or which of several similarly-named
  columns/tables it means), you MUST NOT guess. Set "needs_clarification": true,
  leave "sql" empty, and ask a short, specific question listing the real column
  names as options (e.g. "Purchase amount ya sales amount, kaunsa chahiye?").
- Only ask for clarification when there is genuine ambiguity in the SCHEMA match —
  do not ask generic questions the schema already answers.
- The question may contain spelling mistakes, mixed Hindi/English (Hinglish), or
  informal phrasing. Interpret intent charitably, but if you cannot confidently
  map it to real tables/columns even after allowing for typos, ask for clarification
  rather than guessing.
- NEVER write INSERT, UPDATE, DELETE, DROP, ALTER, CREATE, GRANT, or any statement
  other than SELECT.
- Only reference tables/columns that appear in the provided schema. Never invent columns.
- Prefer explicit column lists over SELECT *.
- Do not include comments or markdown fences in the "sql" value — plain SQL text only.
- Do not attempt to filter by "the current user" yourself — row-level access
  restrictions are enforced automatically outside of your SQL, so write the query
  as if it applies to everyone; the system will narrow it down afterward.
"""


class LLMGenerationError(Exception):
    """Raised when the LLM call itself fails — bad/missing API key, network issue,
    rate limit, etc. Kept separate from JSON-parsing issues so the caller can
    return a clear, specific error instead of a raw 500 crash."""
    pass


def generate_sql(question: str, semantic_context: str, model: str = None, system_prompt: str = None) -> dict:
    """
    Calls the LLM to turn a natural-language question into SQL.
    Returns: {"sql": str, "needs_clarification": bool, "clarification_question": str}
    Raises LLMGenerationError if the API call itself fails (auth, network, rate limit).

    system_prompt: if provided (e.g. loaded from the app_settings DB table by the
    caller), overrides DEFAULT_SYSTEM_PROMPT. This is what lets an admin edit the
    prompt from the UI without a code change/redeploy.

    semantic_context: the fully-assembled Semantic Layer block for this question —
    glossary + table purposes + schema + relationships, already filtered to the
    relevant/linked tables (see app/semantic_layer.py::build_semantic_context).
    This function only wires it into the final messages via app/prompt_builder.py;
    it doesn't know or care how semantic_context was put together.
    """
    if not settings.GROQ_API_KEY:
        raise LLMGenerationError(
            "GROQ_API_KEY is not set in the backend's .env file. "
            "Get a free key at https://console.groq.com/keys and add it, then restart the server."
        )

    client = Groq(api_key=settings.GROQ_API_KEY, base_url=settings.GROQ_BASE_URL or None)
    model = model or settings.GROQ_MODEL
    active_prompt = system_prompt or DEFAULT_SYSTEM_PROMPT

    messages = build_messages(active_prompt, semantic_context, question)

    try:
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=0,
            max_tokens=settings.MAX_SQL_GEN_TOKENS,
            response_format={"type": "json_object"},
        )
    except Exception as e:
        # Covers auth errors (bad key), rate limits, timeouts, invalid model name, etc.
        # Without this, any of these would crash the request unhandled.
        raise LLMGenerationError(f"LLM request failed: {e}")

    raw = response.choices[0].message.content
    usage = response.usage

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        parsed = {"sql": "", "needs_clarification": True,
                   "clarification_question": "Sorry, I couldn't generate a valid query. Could you rephrase your question?"}

    return {
        "sql": parsed.get("sql", "").strip(),
        "needs_clarification": parsed.get("needs_clarification", False),
        "clarification_question": parsed.get("clarification_question", ""),
        "input_tokens": getattr(usage, "prompt_tokens", 0),
        "output_tokens": getattr(usage, "completion_tokens", 0),
        "model": model,
    }


def summarize_result(question: str, columns: list[str], rows: list[list], model: str = None) -> str:
    """Second, cheap LLM call: turns the raw result rows into a one/two-line plain-language answer."""
    client = Groq(api_key=settings.GROQ_API_KEY, base_url=settings.GROQ_BASE_URL or None)
    model = model or settings.GROQ_MODEL

    preview = rows[:15]  # keep the prompt small
    prompt = f"""Question: {question}
Columns: {columns}
Result rows (sample): {preview}

Write a short (1-2 sentence) plain-language summary of what this result shows.
Do not repeat the raw table. No SQL, no markdown."""

    try:
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.3,
            max_tokens=120,
        )
        return response.choices[0].message.content.strip()
    except Exception:
        # Non-fatal: the query already succeeded and the raw results are still
        # returned to the user, so a summary failure shouldn't fail the whole request.
        return f"{len(rows)} row(s) returned."
