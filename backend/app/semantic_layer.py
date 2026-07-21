import json
from app.config import settings
from app.llm_provider import generate_completion, LLMProviderError, extract_json_text

DESCRIBER_SYSTEM_PROMPT = """You are a database documentation assistant. You are given a database schema
(table names, columns, and known foreign keys/relationships). For EACH table, write one short sentence
describing its business purpose — what real-world thing one row represents and how it relates to other
tables. Write for a business analyst, not a DBA: skip technical implementation detail, focus on what the
table means and its role in the bigger picture.

Rules:
- One sentence per table, plain language, no jargon.
- Use the relationships provided to describe how a table connects to others where relevant.
- Do not invent tables that are not in the schema provided.
- Return STRICT JSON ONLY, no markdown fences, no commentary, in this exact shape:

{"descriptions": [
  {"table_name": "claims", "description": "One row per insurance claim submitted by a patient against a provider, tracking its status through processing."}
]}
"""


class SemanticLayerError(Exception):
    pass


def generate_table_descriptions(schema: dict, model: str = None, provider: str = None, max_tables: int = 40) -> list[dict]:
    """
    One LLM call per connection (not per question) to draft a business-purpose
    description for each table. Returns [{"table_name":..., "description":...}, ...],
    validated against the real schema — a hallucinated table name is dropped, same
    validation discipline as glossary_generator.py.
    """
    table_names = list(schema.keys())[:max_tables]
    lines = []
    for table in table_names:
        meta = schema[table]
        col_str = ", ".join(c["name"] for c in meta.get("columns", []))
        lines.append(f"TABLE {table} ({col_str})")
        for fk in meta.get("foreign_keys", []):
            lines.append(f"  FK: {table}.{fk['column']} -> {fk['references']}")
    schema_text = "\n".join(lines)

    try:
        response = generate_completion(
            messages=[
                {"role": "system", "content": DESCRIBER_SYSTEM_PROMPT},
                {"role": "user", "content": f"DATABASE SCHEMA:\n{schema_text}"},
            ],
            provider=provider,
            model=model,
            temperature=0,
            max_tokens=2000,
            response_format={"type": "json_object"},
        )
        raw = response["content"]
    except LLMProviderError as e:
        raise SemanticLayerError(f"LLM call failed: {e}")

    try:
        parsed = json.loads(extract_json_text(raw))
        descriptions = parsed.get("descriptions", [])
    except (json.JSONDecodeError, AttributeError) as e:
        raise SemanticLayerError(f"LLM returned unparseable output: {e}")

    valid = []
    for d in descriptions:
        table_name = d.get("table_name")
        desc = (d.get("description") or "").strip()
        if not desc or table_name not in schema:
            continue
        valid.append({"table_name": table_name, "description": desc})
    return valid


def build_semantic_context(schema_text: str, relationship_lines: list[str],
                            glossary_text: str, table_description_lines: list[str],
                            metric_lines: list[str] = None) -> str:
    """
    The Semantic Layer proper: combines everything the LLM needs to understand
    the data model — not just column names, but what tables mean (descriptions),
    how they connect (relationships), domain vocabulary (glossary), and the
    canonical formulas for named business metrics/KPIs — into one ordered block.
    Order matters: glossary, table meaning, and metric definitions come BEFORE
    the raw schema so the LLM resolves ambiguous business language and reuses the
    agreed aggregate formula before it starts reasoning about columns, and
    relationships come right after the schema so join paths are adjacent to the
    tables they connect.
    """
    sections = []
    if glossary_text:
        sections.append(glossary_text)
    if table_description_lines:
        sections.append("TABLE PURPOSES:\n" + "\n".join(table_description_lines))
    if metric_lines:
        sections.append(
            "BUSINESS METRICS (canonical formulas — use these exact definitions instead of writing your own aggregate):\n"
            + "\n".join(metric_lines)
        )
    sections.append("DATABASE SCHEMA:\n" + schema_text)
    if relationship_lines:
        sections.append("KNOWN RELATIONSHIPS (not declared as DB constraints, admin-confirmed):\n" + "\n".join(relationship_lines))
    return "\n\n".join(sections)
