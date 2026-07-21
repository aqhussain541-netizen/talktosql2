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
    Prefers the database's own declared primary key (schema_fetcher.fetch_schema
    populates "primary_key" via a real inspector.get_pk_constraint() call) when
    it's a single column — this is what lets a target table whose real PK isn't
    named "id" (e.g. products.sku) still be recognized. Falls back to the "id"
    naming-convention assumption for a schema dict with no "primary_key" data
    (stale cached schema fetched before this field existed, or a composite/no-PK
    table) — tables using neither convention just show up with 0 suggestions
    for that table, not a wrong guess. (Safer to under-suggest than over-suggest.)
    """
    real_pk = table_meta.get("primary_key") or []
    if len(real_pk) == 1:
        return real_pk[0]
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

    Two patterns detected, tried in order for each candidate column:
    A) a column named "<something>_id" (e.g. "patient_id") where a table
       matching "<something>" (singular, plural, or a truncated abbreviation —
       e.g. "cust_id" -> "Customers" — of it) exists — the large majority
       of real-world naming conventions, independent of what that target
       table's real PK is actually called (see _primary_key_column). The
       abbreviation fallback only fires when exactly one table's name starts
       with the column's prefix, so an ambiguous abbreviation is safely
       skipped rather than guessing the wrong table.
    B) a column named "<something>_<targetpk>" where <targetpk> is another
       table's REAL declared primary key column (from schema_fetcher's
       inspector.get_pk_constraint), for a PK that ISN'T literally "id" — e.g.
       "product_sku" referring to products.sku. This only ever fires when real
       PK metadata is present (a schema fetched before this existed just yields
       no Pattern-B matches, unchanged from before). "id"-named PKs are left to
       Pattern A so the two never double-suggest the same relationship.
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
            if match:
                base = match.group(1).lower()
                if base == "" or (base == table.lower()):
                    continue  # e.g. a table's own "xxx_id" self-reference pattern, skip for MVP

                candidates = [base, _singularize(base), _pluralize(base)]
                target_table = None
                for cand in candidates:
                    if cand in table_names_lower and table_names_lower[cand] != table:
                        target_table = table_names_lower[cand]
                        break

                via_abbreviation = False
                if not target_table and len(base) >= 3:
                    # Abbreviation fallback: "cust_id" -> "Customers" even though
                    # "cust" isn't a plural/singular form of "customer", just a
                    # truncated prefix of it — a very common real-world naming
                    # style (cust_id, emp_id, dept_id) that the exact singular/
                    # plural check above can't catch. Only fires when exactly ONE
                    # other table's singular name starts with this base, so an
                    # ambiguous prefix (matching two tables) is safely skipped
                    # rather than guessing which one was meant.
                    abbrev_matches = [
                        t for t_lower, t in table_names_lower.items()
                        if t != table and _singularize(t_lower).startswith(base) and _singularize(t_lower) != base
                    ]
                    if len(abbrev_matches) == 1:
                        target_table = abbrev_matches[0]
                        via_abbreviation = True

                if not target_table:
                    continue

                pk_col = _primary_key_column(schema[target_table])
                if not pk_col:
                    continue

                confidence = "high" if _singularize(base) == _singularize(target_table.lower()) else "medium"
                if via_abbreviation:
                    reason = (f'"{col_name}" looks like an abbreviated reference to "{target_table}.{pk_col}" '
                               f'(the column\'s "{base}" prefix matches "{target_table}", no FK constraint declared in the DB).')
                else:
                    reason = f'"{col_name}" looks like it refers to "{target_table}.{pk_col}" by naming convention (no FK constraint declared in the DB).'
                suggestions.append({
                    "from_table": table, "from_column": col_name,
                    "to_table": target_table, "to_column": pk_col,
                    "confidence": confidence,
                    "reason": reason,
                })
                continue

            # Pattern B: match the target's actual (non-"id") primary key name.
            col_lower = col_name.lower()
            for other_table, other_meta in schema.items():
                if other_table == table:
                    continue
                pk_col = _primary_key_column(other_meta)
                if not pk_col or pk_col.lower() == "id":
                    continue  # "id"-named PKs are Pattern A's job
                suffix = f"_{pk_col.lower()}"
                if not col_lower.endswith(suffix):
                    continue
                base = col_lower[: -len(suffix)]
                if base == "" or base == table.lower():
                    continue
                if base not in {other_table.lower(), _singularize(other_table.lower()), _pluralize(other_table.lower())}:
                    continue

                confidence = "high" if _singularize(base) == _singularize(other_table.lower()) else "medium"
                suggestions.append({
                    "from_table": table, "from_column": col_name,
                    "to_table": other_table, "to_column": pk_col,
                    "confidence": confidence,
                    "reason": f'"{col_name}" looks like it refers to "{other_table}.{pk_col}" — matches that table\'s actual primary key column name (no FK constraint declared in the DB).',
                })
                break  # one suggestion per column

    return suggestions
