import re


def _singularize(word: str) -> str:
    """Crude English singularizer — good enough for table-name matching, not linguistically perfect."""
    w = word.lower()
    if w.endswith("ies"):
        return w[:-3] + "y"
    if w.endswith("ses") or w.endswith("xes") or w.endswith("ches") or w.endswith("shes"):
        return w[:-2]
    if w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def _pluralize(word: str) -> str:
    w = word.lower()
    if w.endswith("y") and w[-2:-1] not in "aeiou":
        return w[:-1] + "ies"
    if w.endswith(("s", "x", "ch", "sh")):
        return w + "es"
    return w + "s"


def _primary_key_column(table_meta: dict) -> str | None:
    """
    schema_fetcher doesn't currently label a PK explicitly, so we assume the
    common convention: a column literally named "id". This is a real limitation —
    tables using a different PK naming convention won't be picked up by this
    heuristic and will just show up with 0 suggestions for that table, not a
    wrong guess. (Safer to under-suggest than over-suggest here.)
    """
    for col in table_meta.get("columns", []):
        if col["name"].lower() == "id":
            return col["name"]
    return None


def analyze_relationships(schema: dict) -> list[dict]:
    """
    Heuristic, naming-convention-based join detection for tables/columns that
    DON'T already have a declared FK constraint. Intentionally simple and
    deterministic (no LLM call) so results are reproducible and explainable —
    every suggestion comes with a "reason" an admin can sanity-check in one glance,
    and nothing here is ever used in a real query until an admin confirms it.

    Pattern detected: a column named "<something>_id" (e.g. "patient_id") where
    a table matching "<something>" (singular or plural, e.g. "patient"/"patients")
    exists and has an "id" primary key. This covers the large majority of
    real-world naming conventions without requiring FK constraints to exist.
    """
    # Build a lookup of already-declared FKs so we don't re-suggest what's known.
    declared = set()
    for table, meta in schema.items():
        for fk in meta.get("foreign_keys", []):
            declared.add((table, fk["column"]))

    table_names_lower = {t.lower(): t for t in schema.keys()}
    suggestions = []

    for table, meta in schema.items():
        for col in meta.get("columns", []):
            col_name = col["name"]
            if (table, col_name) in declared:
                continue  # already a real FK, nothing to infer
            match = re.match(r"^(.+)_id$", col_name, re.IGNORECASE)
            if not match:
                continue
            base = match.group(1).lower()
            if base == "" or (base == table.lower()):
                continue  # e.g. a table's own "xxx_id" self-reference pattern, skip for MVP

            candidates = [base, _singularize(base), _pluralize(base)]
            target_table = None
            for cand in candidates:
                if cand in table_names_lower and table_names_lower[cand] != table:
                    target_table = table_names_lower[cand]
                    break
            if not target_table:
                continue

            pk_col = _primary_key_column(schema[target_table])
            if not pk_col:
                continue

            confidence = "high" if _singularize(base) == _singularize(target_table.lower()) else "medium"
            suggestions.append({
                "from_table": table, "from_column": col_name,
                "to_table": target_table, "to_column": pk_col,
                "confidence": confidence,
                "reason": f'"{col_name}" looks like it refers to "{target_table}.{pk_col}" by naming convention (no FK constraint declared in the DB).',
            })

    return suggestions
