import re
from sqlalchemy import text
from sqlalchemy.engine import Engine

# Column names that look sensitive enough that we NEVER include their actual
# values in a sample, even when include_sample_values=True was explicitly
# requested — this is a safety net, not the primary access control (access_rules.py
# and blocked_columns already exist for that). Profiling runs at the connection
# level, not per-role, so it must not leak something a specific role's column
# rule would otherwise hide.
SENSITIVE_NAME_PATTERNS = re.compile(
    r"(password|passwd|secret|token|api_?key|private_?key|ssn|social_security|"
    r"national_id|credit_card|card_number|cvv|pin\b|salary|wage|compensation|"
    r"date_of_birth|\bdob\b|iban|bank_account)",
    re.IGNORECASE,
)


def _is_sensitive_column(column_name: str) -> bool:
    return bool(SENSITIVE_NAME_PATTERNS.search(column_name))


LOOKUP_COLUMN_PATTERNS = ("id", "code", "name", "label", "type", "status", "description", "value", "key")


def _looks_like_lookup_columns(columns: list[str]) -> bool:
    """
    A real lookup/reference table (status codes, categories, country list) tends
    to be ALL id/code/name/label-style columns — not a mix that includes a
    business measure (amount, salary) or an identifier for another entity
    (patient_ssn, customer_id pointing elsewhere). Requiring nearly every column
    to look lookup-shaped is what stops a small transactional table (which might
    also happen to have few rows/columns, especially in a test/dev DB) from
    being misclassified just because of its size.
    """
    if not columns:
        return False
    matches = sum(1 for c in columns if any(p in c.lower() for p in LOOKUP_COLUMN_PATTERNS))
    return matches >= len(columns) - 1  # allow at most one non-lookup-shaped column


def _profile_table(engine: Engine, table: str, columns: list[str], sample_rows: int,
                    include_sample_values: bool) -> dict:
    """
    Reads at most `sample_rows` rows from the table ONCE (not one query per
    column) and computes null%/distinct/sample stats from that in Python. This
    is deliberately a SAMPLE, not an exact full-table aggregate — running
    COUNT(*)/COUNT(col)/DISTINCT on every column of a multi-billion-row table
    would be exactly the kind of expensive full-table-scan the SQL Cost
    Estimator elsewhere in this system is trying to protect against. Traded
    accuracy for safety/speed here, and that trade-off is stated plainly in
    what gets returned (row_count_sampled, not row_count).
    """
    quoted_cols = ", ".join(columns)
    with engine.connect() as conn:
        rows = conn.execute(text(f"SELECT {quoted_cols} FROM {table} LIMIT :n"), {"n": sample_rows}).fetchall()

    n = len(rows)
    col_stats = {}
    for i, col in enumerate(columns):
        values = [r[i] for r in rows]
        non_null = [v for v in values if v is not None]
        null_pct = round(100 * (n - len(non_null)) / n, 1) if n else 0.0
        distinct_values = set(non_null)

        stat = {
            "null_pct_sampled": null_pct,
            "distinct_count_sampled": len(distinct_values),
        }
        if include_sample_values and not _is_sensitive_column(col) and distinct_values:
            stat["sample_values"] = [str(v) for v in list(distinct_values)[:5]]
        col_stats[col] = stat

    # Lookup-table heuristic: small sampled row count, few columns, and — if we
    # got fewer rows than the sample limit — we actually saw the WHOLE table,
    # which makes this a much more confident signal than just "looks small".
    saw_whole_table = n < sample_rows
    is_lookup_table = saw_whole_table and n <= 200 and len(columns) <= 4 and _looks_like_lookup_columns(columns)

    return {
        "row_count_sampled": n,
        "saw_whole_table": saw_whole_table,
        "is_lookup_table": is_lookup_table,
        "columns": col_stats,
    }


def profile_schema(engine: Engine, schema: dict, sample_rows: int = 1000,
                    include_sample_values: bool = False, max_tables: int = 100) -> dict:
    """
    Profiles up to `max_tables` tables from the schema. Returns:
    {table_name: {"row_count_sampled": int, "saw_whole_table": bool,
                  "is_lookup_table": bool, "columns": {col: {...}}}}

    include_sample_values defaults to False — sample values are the one part of
    this feature with real data-exposure risk (this runs connection-wide, not
    scoped per role the way blocked_columns is), so an admin has to explicitly
    opt in per profiling run. Even then, SENSITIVE_NAME_PATTERNS columns are
    never included.

    A single table erroring out (e.g. a permission issue on one view) does not
    abort the whole run — it's recorded with an "error" key and profiling
    continues for the rest.
    """
    results = {}
    for table in list(schema.keys())[:max_tables]:
        columns = [c["name"] for c in schema[table].get("columns", [])]
        if not columns:
            continue
        try:
            results[table] = _profile_table(engine, table, columns, sample_rows, include_sample_values)
        except Exception as e:
            results[table] = {"error": str(e)}
    return results


def lookup_table_names(profile: dict) -> list[str]:
    """Convenience accessor: which tables the profiler flagged as lookup/reference tables."""
    return [t for t, p in profile.items() if p.get("is_lookup_table")]
