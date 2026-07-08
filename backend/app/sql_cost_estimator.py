import re
from app.sql_validator import has_where_clause


class QueryRiskError(Exception):
    """Raised when a query is estimated too risky to run without confirmation —
    caller should surface this to the user rather than execute."""
    pass


def _referenced_tables(sql: str, known_tables: list[str]) -> list[str]:
    upper_sql = sql.upper()
    return [t for t in known_tables if re.search(rf"\b{re.escape(t.upper())}\b", upper_sql)]


def _has_explicit_join_condition(sql: str) -> bool:
    """A JOIN without an ON/USING clause is a red flag for an accidental
    cartesian product — this is a coarse heuristic, not a real SQL parser."""
    join_count = len(re.findall(r"\bJOIN\b", sql, re.IGNORECASE))
    if join_count == 0:
        return True  # no JOIN at all, not applicable
    on_count = len(re.findall(r"\bON\b", sql, re.IGNORECASE))
    using_count = len(re.findall(r"\bUSING\b", sql, re.IGNORECASE))
    return (on_count + using_count) >= join_count


def _has_comma_join_without_where(sql: str) -> bool:
    """Old-style `FROM a, b` comma joins with no WHERE at all are a classic
    accidental-cartesian-product pattern (every row of a × every row of b)."""
    from_match = re.search(r"\bFROM\b(.*?)(\bWHERE\b|\bGROUP BY\b|\bORDER BY\b|\bLIMIT\b|$)", sql, re.IGNORECASE | re.DOTALL)
    if not from_match:
        return False
    from_clause = from_match.group(1)
    has_comma_join = "," in from_clause and "JOIN" not in from_clause.upper()
    return has_comma_join and not has_where_clause(sql)


def estimate_risk(sql: str, known_tables: list[str], row_counts: dict[str, int] = None,
                   large_table_threshold: int = 1_000_000) -> dict:
    """
    Heuristic pre-execution risk check — NOT a real query planner/EXPLAIN, just
    fast, cheap red-flag detection before we let a query anywhere near the
    customer's database:

    - Missing WHERE clause on a table known to be large (row_counts, if available)
    - An accidental cartesian join (comma-join with no WHERE, or a JOIN with no ON/USING)

    row_counts is optional (best-effort per-dialect estimate, see
    query_executor.py::estimate_table_row_counts) — when unavailable for a table,
    this only falls back to the join-shape checks, not size-based blocking, since
    guessing at a table's size would be worse than not checking it at all.

    Returns {"risk": "low"|"medium"|"high", "warnings": [str, ...]}. Caller decides
    what to do with "high" (main.py blocks execution and asks the user to refine).
    """
    row_counts = row_counts or {}
    warnings = []
    risk = "low"

    if _has_comma_join_without_where(sql):
        warnings.append("Query joins multiple tables with a comma and no WHERE clause — this can produce a cartesian product (every row of one table matched with every row of another).")
        risk = "high"

    if not _has_explicit_join_condition(sql):
        warnings.append("Query has a JOIN with no ON/USING condition — this can produce a cartesian product.")
        risk = "high"

    referenced = _referenced_tables(sql, known_tables)
    if not has_where_clause(sql):
        large_referenced = [t for t in referenced if row_counts.get(t, 0) >= large_table_threshold]
        if large_referenced:
            names = ", ".join(large_referenced)
            approx = ", ".join(f"{t}~{row_counts[t]:,} rows" for t in large_referenced)
            warnings.append(f"No WHERE clause, and this touches a large table ({approx}) — this could scan the entire table.")
            risk = "high"
        elif referenced:
            risk = "medium" if risk == "low" else risk

    return {"risk": risk, "warnings": warnings}
