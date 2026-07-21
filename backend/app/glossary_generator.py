import json
from app.config import settings
from app.llm_provider import generate_completion, LLMProviderError, extract_json_text

GENERATOR_SYSTEM_PROMPT = """You are a database business-glossary assistant. You are given a database
schema (table names, column names, types, and known foreign keys). Your job is to find columns whose
name is NOT self-explanatory to a business user — abbreviations, internal codes, domain jargon, or
ambiguous short names — and propose a plain-business-language "glossary term" for each one.

Rules:
- Only propose terms for genuinely unclear names. Skip obvious ones like "id", "created_at", "name",
  "email" — a business user already understands those without help.
- Prefer column-level terms over whole-table terms when a specific column is what's actually unclear.
- "synonyms" should be realistic alternate phrasings a business user might type in a question.
- Do not invent tables/columns that are not in the schema provided.
- Return STRICT JSON ONLY, no markdown fences, no commentary, in this exact shape:

{"suggestions": [
  {"term": "TPA", "synonyms": "third party administrator, insurer", "table_name": "providers",
   "column_name": "provider_name", "description": "The third-party administrator handling a claim"}
]}

If nothing in the schema needs a glossary entry, return {"suggestions": []}.
"""


class GlossaryGenerationError(Exception):
    pass


CLARIFICATION_RESOLVER_PROMPT = """You are a database business-glossary assistant. A user's question could not be
confidently mapped to a database schema by another system, which asked for clarification instead of guessing.
Your job: figure out if a SINGLE business-glossary term would have resolved the ambiguity, and propose it.

Rules:
- Only propose a term if you can confidently map it to a real table or column in the schema provided.
- The term should be the word/phrase from the question that didn't have an obvious schema match (e.g. "purchase",
  "revenue", "invoice") — not a column name that's already self-explanatory.
- If you cannot determine a confident mapping, return {"suggested": false}.
- Return STRICT JSON ONLY, no markdown fences, no commentary:
  {"suggested": true, "term": "purchase", "synonyms": "bought, buy, purchased items",
   "table_name": "order_items", "column_name": null,
   "description": "What a customer purchased — join orders -> order_items -> products"}
  or: {"suggested": false}
"""


def suggest_term_from_unresolved_question(question: str, schema: dict, model: str = None, provider: str = None) -> dict | None:
    """
    Closes the loop on the most common real-world glossary gap: a question uses
    a business verb/concept ("purchase", "revenue") that never literally appears
    in any column name, so the LLM (correctly, per its instructions) asks for
    clarification rather than guessing. Rather than requiring an admin to
    manually notice this happened and hand-author a glossary term from scratch,
    this drafts a candidate for them to review — same "suggested, never
    auto-confirmed" discipline as every other AI-assisted piece in this system.

    Returns a dict shaped like BusinessGlossaryTerm fields, or None if the model
    couldn't confidently propose one (or the API call fails) — caller should
    treat None as "nothing to suggest," not an error.
    """
    lines = []
    for table, meta in schema.items():
        col_str = ", ".join(c["name"] for c in meta.get("columns", []))
        lines.append(f"TABLE {table} ({col_str})")
    schema_text = "\n".join(lines)

    try:
        response = generate_completion(
            messages=[
                {"role": "system", "content": CLARIFICATION_RESOLVER_PROMPT},
                {"role": "user", "content": f"DATABASE SCHEMA:\n{schema_text}\n\nUNRESOLVED QUESTION:\n{question}"},
            ],
            provider=provider,
            model=model,
            temperature=0,
            max_tokens=300,
            response_format={"type": "json_object"},
        )
        parsed = json.loads(extract_json_text(response["content"]))
    except (LLMProviderError, json.JSONDecodeError):
        return None  # best-effort — a failure here should never break the chat response itself

    if not parsed.get("suggested"):
        return None

    term = (parsed.get("term") or "").strip()
    table_name = parsed.get("table_name")
    column_name = parsed.get("column_name")
    if not term or table_name not in schema:
        return None
    if column_name and column_name not in [c["name"] for c in schema[table_name]["columns"]]:
        return None

    return {
        "term": term,
        "synonyms": (parsed.get("synonyms") or "").strip() or None,
        "table_name": table_name,
        "column_name": column_name or None,
        "description": (parsed.get("description") or "").strip() or None,
    }


def generate_glossary_suggestions(schema: dict, model: str = None, provider: str = None, max_tables: int = 40,
                                   profile: dict | None = None) -> list[dict]:
    """
    Calls the LLM once against the schema to propose business-glossary candidates.
    Returns a list of dicts shaped like BusinessGlossaryTerm fields (minus id/connection_id/status) —
    the caller is responsible for deduping against existing terms and inserting with status="suggested".
    Never auto-confirms anything — that stays a human decision (see main.py review endpoint).

    profile: an optional schema_profiler.profile_schema() result. When a column has
    sample_values recorded there (only present if an admin already opted into
    include_sample_values=True on that profiling run — sensitive-looking columns are
    never included, see schema_profiler.SENSITIVE_NAME_PATTERNS), a few of those values
    are shown alongside the column so the LLM has a real signal to disambiguate a truly
    cryptic name like "p1" or "c1" instead of just guessing from the name alone. Without
    a profile (the default), behavior is identical to before this parameter existed.
    """
    # Keep the prompt bounded on very wide schemas — same spirit as schema-linking
    # for the main query flow, just simpler (first N tables) since this runs once
    # per connection, not per question.
    table_names = list(schema.keys())[:max_tables]
    profile = profile or {}
    lines = []
    for table in table_names:
        meta = schema[table]
        col_parts = []
        table_profile_cols = (profile.get(table) or {}).get("columns", {})
        for c in meta.get("columns", []):
            part = f"{c['name']} {c['type']}"
            samples = table_profile_cols.get(c["name"], {}).get("sample_values")
            if samples:
                part += f" [sample values: {', '.join(samples[:3])}]"
            col_parts.append(part)
        lines.append(f"TABLE {table} ({', '.join(col_parts)})")
        for fk in meta.get("foreign_keys", []):
            lines.append(f"  FK: {table}.{fk['column']} -> {fk['references']}")
    schema_text = "\n".join(lines)

    try:
        response = generate_completion(
            messages=[
                {"role": "system", "content": GENERATOR_SYSTEM_PROMPT},
                {"role": "user", "content": f"DATABASE SCHEMA:\n{schema_text}"},
            ],
            provider=provider,
            model=model,
            temperature=0,
            max_tokens=1500,
            response_format={"type": "json_object"},
        )
        raw = response["content"]
    except LLMProviderError as e:
        raise GlossaryGenerationError(f"LLM call failed: {e}")

    try:
        parsed = json.loads(extract_json_text(raw))
        suggestions = parsed.get("suggestions", [])
    except (json.JSONDecodeError, AttributeError) as e:
        raise GlossaryGenerationError(f"LLM returned unparseable output: {e}")

    # Validate + sanitize each suggestion against the real schema before it ever
    # reaches the DB — an LLM hallucinating a table/column name is a real risk here.
    valid = []
    for s in suggestions:
        table_name = s.get("table_name")
        column_name = s.get("column_name")
        term = (s.get("term") or "").strip()
        if not term or table_name not in schema:
            continue
        if column_name and column_name not in [c["name"] for c in schema[table_name]["columns"]]:
            continue
        valid.append({
            "term": term,
            "synonyms": (s.get("synonyms") or "").strip() or None,
            "table_name": table_name,
            "column_name": column_name or None,
            "description": (s.get("description") or "").strip() or None,
        })
    return valid
