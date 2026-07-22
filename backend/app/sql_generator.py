import json
import re
from app.config import settings
from app.llm_provider import generate_completion, LLMProviderError, extract_json_text
from app.prompt_builder import build_messages


def _detect_language(question: str) -> str:
    # Whole-word matching only — plain substring containment (the previous
    # approach) false-positives constantly, e.g. "employee" contains "ye" and
    # "market" contains "ka", wrongly flagging ordinary English as Hinglish.
    words = set(re.findall(r"[a-z]+", question.lower()))
    roman_hinglish_markers = {
        "dikhao", "batao", "kya", "hai", "ka", "ki", "se", "mein", "wala", "waly",
        "yeh", "ye", "kaise", "kyun", "hoga", "ho", "ga", "gaya", "gai",
        "sab", "apna", "ap", "ham", "hum", "mujhe", "tum", "aap", "main", "aur",
        "dekh", "chahte", "chahiye", "kar", "karna", "karoge", "karo", "lat", "laga"
    }
    lowered = question.lower()
    if words & roman_hinglish_markers:
        return "hinglish"
    if any(char in lowered for char in ["ا", "ب", "ت", "ث", "ج", "ح", "خ", "د", "ذ", "ر", "ز", "س", "ش", "ص", "ض", "ط", "ظ", "ع", "غ", "ف", "ق", "ك", "ل", "م", "ن", "ه", "و", "ي"]):
        return "urdu"
    if any(char in lowered for char in ["ا", "ب", "ت", "ث", "ج", "ح", "خ", "د", "ذ", "ر", "ز", "س", "ش", "ص", "ض", "ط", "ظ", "ع", "غ", "ف", "ق", "ك", "ل", "م", "ن", "ه", "و", "ي"]):
        return "arabic"
    return "english"


def _format_intro(question: str, row_count: int) -> str:
    language = _detect_language(question)
    if language == "hinglish":
        return f"Yeh raha result ({row_count} entry):"
    if language == "urdu":
        return f"یہ نتیجہ ہے ({row_count} اندراج):"
    if language == "arabic":
        return f"إليك النتيجة ({row_count} إدخال):"
    return f"Here is the result ({row_count} entry):"


def _no_rows_message(question: str) -> str:
    if _detect_language(question) == "hinglish":
        return "Koi result nahi mila."
    if _detect_language(question) == "urdu":
        return "کوئی نتیجہ نہیں ملا۔"
    if _detect_language(question) == "arabic":
        return "لا توجد نتائج."
    return "No rows found."


def format_result_for_chat(question: str, columns: list[str], rows: list[list]) -> str:
    """Return a concrete, row-based answer for small result sets.

    This is used by the WhatsApp bridge (plain text, no table UI available)
    for questions like "show salary details" where the user wants the actual
    values, not a generic summary. If the result is tiny and the row values
    are simple, we return a compact row-based answer directly from the
    fetched rows, using the same language family as the user's question when
    possible. NOT used for the web app — the web UI already renders rows as
    a table, so repeating them as text there would just be noise (see
    summarize_result's `channel` param).
    """
    if not rows:
        return _no_rows_message(question)

    if len(rows) > 8:
        return f"{len(rows)} row(s) returned."

    intro = _format_intro(question, len(rows))
    headers = [col.replace("_", " ").strip() for col in columns]
    lines = [intro]
    for row in rows:
        entry = []
        for idx, value in enumerate(row):
            label = headers[idx] if idx < len(headers) else f"column{idx + 1}"
            entry.append(f"{label}: {value}")
        lines.append(" | ".join(entry))

    return "\n".join(lines)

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
- Never invent a filter as a fallback when a term in the question has NO real
  match anywhere in the schema (no table, no column, no obvious synonym). In
  particular, do not filter an identity/label column (like a "name" column)
  by a literal word from the question just because both are strings — that
  silently returns zero rows and looks like a bug, not "no data". A role, job
  title, category, or attribute word (e.g. "teacher", "manager") is not the
  same thing as a proper name, even though both are text. If nothing in the
  schema plausibly represents that concept, set "needs_clarification": true
  and say so explicitly (e.g. "Is database mein 'teacher' jaisa koi column ya
  role nahi mila — kya aapka matlab kisi employee ka naam hai, ya koi aur
  cheez?"), rather than guessing a WHERE clause that can't possibly match.
- The question may contain spelling mistakes, mixed Hindi/English (Hinglish), or
  informal phrasing. Interpret intent charitably, but if you cannot confidently
  map it to real tables/columns even after allowing for typos, ask for clarification
  rather than guessing.
- NEVER write INSERT, UPDATE, DELETE, DROP, ALTER, CREATE, GRANT, or any statement
  other than SELECT.
- Only reference tables/columns that appear in the provided schema. Never invent columns.
- Prefer explicit column lists over SELECT *.
- When the question asks for a single attribute of a specific named/identified
  entity (e.g. "show X's salary", "Ali ki salary dikhao"), ALWAYS include the
  entity's identifying column(s) (e.g. name, id, or whichever column the user
  filtered/searched by) in the SELECT list alongside the requested attribute —
  never return just the bare requested value with no label. For example, for
  "teacher ki salary dikhao" write `SELECT name, salary FROM teachers WHERE ...`,
  not `SELECT salary FROM teachers WHERE ...`. This applies regardless of the
  schema's actual table/column names — always include enough columns for the
  result to be self-explanatory on its own, without needing the question text.
- The same rule applies to ranking/superlative questions — "highest/lowest/
  top/most/least/biggest/smallest X" (e.g. "highest salary teacher",
  "sabse zyada salary wala employee"). These identify ONE specific record
  (via ORDER BY ... LIMIT 1, or MAX()/MIN() in a subquery), and the answer
  must say WHO/WHAT that record is, not just the bare number. Always include
  the identifying column(s) alongside the measure. Apply this consistently
  every time this pattern appears, regardless of how the entities/columns
  are named.
- NULL-safe ranking: whenever you isolate the single highest/lowest/top-N row
  by a column — via `ORDER BY ... LIMIT`, `TOP`, `FETCH FIRST ... ROWS ONLY`,
  or a `ROW_NUMBER`/`RANK`/`DENSE_RANK` window filtered down to one row —
  ALWAYS exclude rows where that column IS NULL first, e.g.
  `WHERE salary IS NOT NULL`, before ranking. A database's default sort order
  for NULL values is NOT guaranteed the same across every database, so
  leaving a nullable column unguarded can silently return a meaningless NULL
  row as "the answer" — the correct query is:
  `SELECT name, salary FROM employees WHERE salary IS NOT NULL ORDER BY salary DESC LIMIT 1`,
  never
  `SELECT name, salary FROM employees ORDER BY salary DESC LIMIT 1`
  (no NULL exclusion) and never `SELECT MAX(salary) FROM employees` (loses the
  identifying row). This applies to BOTH directions (highest AND lowest) and
  to every ranking construct listed above, not just `ORDER BY ... LIMIT`.
- Do not include comments or markdown fences in the "sql" value — plain SQL text only.
- Do not attempt to filter by "the current user" yourself — row-level access
  restrictions are enforced automatically outside of your SQL, so write the query
  as if it applies to everyone; the system will narrow it down afterward.
- Real-world data is often messy: the same category/status/label can appear with
  different casing or stray whitespace across rows (e.g. "Electronics",
  "electronics", "Electronic " all meaning the same thing). When grouping or
  aggregating by a free-text column (GROUP BY, COUNT/SUM ... GROUP BY, DISTINCT
  on a label-like column), normalize it with LOWER(TRIM(column)) — both in the
  GROUP BY/SELECT expression and in any equality filter on that column — so rows
  that differ only by case or surrounding whitespace are treated as one group/match
  instead of silently fragmenting into duplicates. Do not apply this to columns
  that are numeric, dates, or true unique identifiers (ids, emails, SKUs) where
  case/whitespace differences are meaningful or don't occur.
- If a column that holds a number for arithmetic (SUM, AVG, or any calculation)
  is declared as a TEXT/VARCHAR/CHAR type rather than a real numeric type, its
  values may be formatted as text — currency symbols ($, ₹, £, €), thousands-
  separator commas, or surrounding whitespace (e.g. "$1,299.00", " 499 "). A
  plain CAST on a value like that does not reliably error on every database —
  on some it silently returns 0, which corrupts the aggregate with no warning.
  Strip that formatting before casting: e.g.
  CAST(REPLACE(REPLACE(TRIM(column), '$', ''), ',', '') AS REAL). Only do this
  for columns that are actually TEXT-typed in the schema — never wrap a
  column that is already a native numeric/decimal type, where this is
  unnecessary and would be actively wrong for a legitimately negative value.
- NULL handling: a missing value is never equal or unequal to anything in SQL,
  including itself — `column = NULL` and `column != NULL` never match any row
  (not even a NULL one) and silently return zero rows or drop rows the
  question meant to include. Use `column IS NULL` for "missing/no value"
  (e.g. "customers with no phone number") and `column IS NOT NULL` for
  "has a value" (e.g. "customers with a phone number on file"). This matters
  most on a NOT-EQUAL / exclusion filter (e.g. "customers who do NOT have
  phone number X"): a plain `column != 'X'` silently excludes every row
  where that column is NULL, even though a missing value is not equal to
  'X' either — write `column IS NULL OR column != 'X'` when the question
  implies "not this specific value" should include the missing-value rows too.
- COUNT(*) counts every row in the group regardless of NULLs; COUNT(column)
  counts only the rows where that specific column is NOT NULL. Use COUNT(*)
  for "how many rows/records/customers/orders" in general, and
  COUNT(specific_column) only when the question is specifically about how
  many rows HAVE a value in that column (e.g. "how many customers have
  provided an email").
- Use COALESCE(column, 'fallback') only when the question explicitly asks to
  show a missing value as a readable placeholder (e.g. "show phone number,
  or 'not provided' if missing") — never wrap a column in COALESCE just
  because it might contain NULLs when the question didn't ask for a
  substitute value, since that can silently change what an aggregate or
  comparison means.
- A LEFT JOIN can produce NULLs on every column from the right-hand
  (joined) table for a left-side row with no match (e.g. a customer with no
  orders). Do not add an ordinary WHERE filter on a joined-table column
  unless the question intends to exclude those no-match rows — filtering on
  a joined column silently turns the LEFT JOIN into an INNER JOIN and drops
  exactly the rows a "which X have no Y" question is usually asking about.
  To find left-side rows with NO match, filter with
  `joined_table.some_column IS NULL` (after the LEFT JOIN), or use
  `NOT IN (SELECT ... WHERE ... IS NOT NULL)` / `NOT EXISTS` instead —
  whichever reads more naturally for the query at hand.
- The user prompt includes a line "CURRENT DATE (UTC): YYYY-MM-DD HH:MM:SS" —
  this is the real current date/time, injected fresh for every question. When
  a question uses a relative date/time expression ("today", "this month",
  "this year", "last 7 days", "last quarter", "yesterday"), you MUST compute
  it from that CURRENT DATE line, never from your own knowledge of what the
  current date might be — your training data has no reliable way to know the
  actual current date, and guessing produces a wrong date range with no error
  at all, which is worse than asking for clarification. If the CURRENT DATE
  line is missing for some reason, do not silently guess a date — set
  "needs_clarification": true and ask what date range is meant.

EXAMPLES (illustrating three of the rules above that are easy to get wrong —
apply the same PATTERN to whatever the real schema actually is; never copy
these literal table/column names):

Q: "highest salary employee"
A: {"sql": "SELECT name, salary FROM employees WHERE salary IS NOT NULL ORDER BY salary DESC LIMIT 1", "needs_clarification": false, "clarification_question": ""}
(Not SELECT MAX(salary) FROM employees — a superlative question must say WHO.
Not ORDER BY salary DESC LIMIT 1 without the IS NOT NULL guard either — a
NULL salary could otherwise sort as the "highest" or "lowest" value depending
on the database, and get returned as the answer instead of a real one.)

Q: "total revenue" (revenue is a TEXT column storing values like "$12,345.67")
A: {"sql": "SELECT SUM(CAST(REPLACE(REPLACE(TRIM(revenue), '$', ''), ',', '') AS REAL)) FROM sales", "needs_clarification": false, "clarification_question": ""}
(Strip currency formatting before casting a TEXT-typed numeric column.)

Q: "show me the teachers" (schema has no table or column that plausibly means "teacher")
A: {"sql": "", "needs_clarification": true, "clarification_question": "Is database mein 'teacher' jaisa koi column ya table nahi mila — kya aapka matlab kisi specific role/employee se hai?"}
(Nothing in the schema represents that concept — ask, don't guess a filter that can't match.)
"""


class LLMGenerationError(Exception):
    """Raised when the LLM call itself fails — bad/missing API key, network issue,
    rate limit, etc. Kept separate from JSON-parsing issues so the caller can
    return a clear, specific error instead of a raw 500 crash."""
    pass


def generate_sql(question: str, semantic_context: str, model: str = None, provider: str = None, system_prompt: str = None, call_sink: list | None = None, api_key: str | None = None) -> dict:
    """
    Calls the LLM to turn a natural-language question into SQL.
    Returns: {"sql": str, "needs_clarification": bool, "clarification_question": str}
    Raises LLMGenerationError if the API call itself fails (auth, network, rate limit).

    system_prompt: if provided (e.g. loaded from the app_settings DB table by the
    caller), overrides DEFAULT_SYSTEM_PROMPT. This is what lets an admin edit the
    prompt from the UI without a code change/redeploy.

    call_sink: optional list — when provided, exactly one metadata dict describing
    this LLM call (call_type/provider/model/prompt_text/response_text/tokens/
    latency_ms) is appended to it, including on failure (with zeroed counts and
    the error as response_text) so downstream call-counting stays accurate. The
    return value is unchanged whether or not it's provided.

    semantic_context: the fully-assembled Semantic Layer block for this question —
    glossary + table purposes + schema + relationships, already filtered to the
    relevant/linked tables (see app/semantic_layer.py::build_semantic_context).
    This function only wires it into the final messages via app/prompt_builder.py;
    it doesn't know or care how semantic_context was put together.
    """
    active_prompt = system_prompt or DEFAULT_SYSTEM_PROMPT

    messages = build_messages(active_prompt, semantic_context, question)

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
    except LLMProviderError as e:
        # Covers auth errors (bad key), rate limits, timeouts, invalid model name, etc.
        # Without this, any of these would crash the request unhandled.
        if call_sink is not None:
            call_sink.append({
                "call_type": "sql_generation",
                "provider": provider,
                "model": model,
                "prompt_text": json.dumps(messages),
                "response_text": f"LLM request failed: {e}",
                "input_tokens": 0,
                "output_tokens": 0,
                "latency_ms": 0,
            })
        raise LLMGenerationError(f"LLM request failed: {e}")

    raw = response["content"]
    usage = response.get("usage") or {}
    input_tokens = usage.get("prompt_tokens", usage.get("input_tokens", 0))
    output_tokens = usage.get("completion_tokens", usage.get("output_tokens", 0))

    if call_sink is not None:
        call_sink.append({
            "call_type": "sql_generation",
            "provider": response.get("provider") or provider,
            "model": response.get("model") or model,
            "prompt_text": json.dumps(messages),
            "response_text": raw,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "latency_ms": response.get("latency_ms", 0),
        })

    try:
        parsed = json.loads(extract_json_text(raw))
    except json.JSONDecodeError:
        parsed = {"sql": "", "needs_clarification": True,
                   "clarification_question": "Sorry, I couldn't generate a valid query. Could you rephrase your question?"}

    return {
        "sql": parsed.get("sql", "").strip(),
        "needs_clarification": parsed.get("needs_clarification", False),
        "clarification_question": parsed.get("clarification_question", ""),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "model": response.get("model") or model,
        "provider": response.get("provider"),
    }


def summarize_result(question: str, columns: list[str], rows: list[list], model: str = None, provider: str = None, channel: str = "web", call_sink: list | None = None, api_key: str | None = None) -> str:
    """Second, cheap LLM call: turns the raw result rows into a one/two-line plain-language answer.

    DEPRECATED / NO LONGER CALLED IN PRODUCTION. As of the "refreshable saved
    queries" change, no code path sends result rows to the LLM at all — this
    function (the only step that ever transmitted real row data) is not invoked
    by the query pipeline anymore. The plain-language summary is now computed
    deterministically instead: client-side (`summarizeResultClientSide` in
    src/App.jsx) for the web UI, and via `_deterministic_summary` in app/main.py
    for the WhatsApp reply. Kept only because the test suite still imports it;
    do not wire it back into the pipeline without a deliberate PRIVACY.md review.

    `channel` distinguishes the two callers: "whatsapp" (plain text is the
    only UI, so small results get the full row-by-row dump from
    format_result_for_chat) vs "web" (the table already shows every row, so
    the summary here should stay a short sentence, never repeat the rows).
    """
    if not rows:
        return _no_rows_message(question)

    if channel == "whatsapp" and len(rows) <= 8 and len(columns) <= 4:
        return format_result_for_chat(question, columns, rows)

    preview = rows[:15]  # keep the prompt small
    prompt = f"""Question: {question}
Columns: {columns}
Result rows (sample): {preview}

Write a short (1-2 sentence) plain-language summary of what this result shows.
Do not repeat the raw table. No SQL, no markdown."""

    try:
        response = generate_completion(
            messages=[{"role": "user", "content": prompt}],
            provider=provider,
            model=model,
            temperature=0.3,
            max_tokens=120,
            api_key=api_key,
        )
        if call_sink is not None:
            usage = response.get("usage") or {}
            call_sink.append({
                "call_type": "summary",
                "provider": response.get("provider") or provider,
                "model": response.get("model") or model,
                "prompt_text": prompt,
                "response_text": response["content"],
                "input_tokens": usage.get("prompt_tokens", usage.get("input_tokens", 0)),
                "output_tokens": usage.get("completion_tokens", usage.get("output_tokens", 0)),
                "latency_ms": response.get("latency_ms", 0),
            })
        return response["content"].strip()
    except LLMProviderError:
        # Non-fatal: the query already succeeded and the raw results are still
        # returned to the user, so a summary failure shouldn't fail the whole request.
        if call_sink is not None:
            call_sink.append({
                "call_type": "summary",
                "provider": provider,
                "model": model,
                "prompt_text": prompt,
                "response_text": f"{len(rows)} row(s) returned.",
                "input_tokens": 0,
                "output_tokens": 0,
                "latency_ms": 0,
            })
        return f"{len(rows)} row(s) returned."
