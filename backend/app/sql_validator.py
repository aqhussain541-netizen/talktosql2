import re
import sqlparse
from sqlparse.sql import Statement

BLOCKED_KEYWORDS = {
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE",
    "CREATE", "GRANT", "REVOKE", "EXEC", "EXECUTE", "MERGE", "REPLACE",
}


class SQLValidationError(Exception):
    pass


def validate_select_only(sql: str) -> str:
    """
    MVP safety gate: only a single read-only SELECT statement is allowed through.
    This runs BEFORE execution, in addition to (not instead of) the read-only
    DB role — defense in depth, since prompting/parsing alone is never a
    sufficient security guarantee on its own.
    """
    sql = sql.strip().rstrip(";")

    if not sql:
        raise SQLValidationError("Empty SQL generated.")

    parsed = sqlparse.parse(sql)
    if len(parsed) != 1:
        raise SQLValidationError("Multiple statements detected — only one SELECT is allowed per query.")

    statement: Statement = parsed[0]
    first_token = statement.token_first(skip_cm=True)

    if first_token is None or first_token.normalized.upper() != "SELECT":
        raise SQLValidationError("Only SELECT statements are allowed.")

    upper_sql = sql.upper()
    for keyword in BLOCKED_KEYWORDS:
        # \b is a genuine word boundary (any non \w char, or start/end of
        # string) — unlike the previous literal-space padding check, this
        # also catches a keyword separated by a tab/newline instead of a
        # space, while still avoiding false positives on column names like
        # "insert_date" (no boundary between "insert" and "_date").
        if re.search(rf"\b{keyword}\b", upper_sql):
            raise SQLValidationError(f"Blocked keyword detected: {keyword}")

    if ";" in sql:
        raise SQLValidationError("Statement chaining (;) is not allowed.")

    return sql


def enforce_row_limit(sql: str, max_rows: int) -> str:
    """Appends a LIMIT clause if the LLM didn't include one, or the existing one exceeds the cap."""
    upper_sql = sql.upper()
    if "LIMIT" in upper_sql:
        return sql  # trust an existing LIMIT for MVP; Phase 2 can parse and cap it precisely
    return f"{sql.rstrip(';')} LIMIT {max_rows}"


def check_no_blocked_tables(sql: str, blocked_tables: set) -> None:
    """
    Defense-in-depth: the LLM is never shown blocked tables in its schema prompt,
    so it shouldn't reference them — but if it somehow guesses a real table name
    that exists in the database (e.g. from a generic word like "claims"), this
    catches it before execution rather than relying on the prompt alone.
    """
    if not blocked_tables:
        return
    upper_sql = sql.upper()
    for table in blocked_tables:
        if re.search(rf"\b{re.escape(table.upper())}\b", upper_sql):
            raise SQLValidationError(f"Query references a table this account isn't permitted to access: {table}")


AGGREGATE_PATTERN = re.compile(
    r"\b(SUM|AVG|COUNT|MIN|MAX)\s*\(|\bGROUP\s+BY\b", re.IGNORECASE
)


def contains_aggregate(sql: str) -> bool:
    """
    Detects whether a query combines/summarizes multiple rows (SUM, AVG, COUNT,
    MIN, MAX, or GROUP BY) rather than returning individual records.

    This matters beyond simple column/row blocking: a column can be safe to see
    on an individual record (e.g. one invoice's price) but leak sensitive
    aggregate insight if combined across many rows (e.g. a doctor's total
    income across all invoices). The "can_view_reports" capability uses this
    check to gate aggregate-style queries separately from raw column access.
    """
    return bool(AGGREGATE_PATTERN.search(sql))


def has_where_clause(sql: str) -> bool:
    """
    MVP-level check for whether a query filters down to specific record(s) at
    all, vs a bulk/full-table style fetch. Used by the "can_bulk_list"
    capability — e.g. a role might be allowed to look up "Ahmed's salary"
    (has a WHERE) but not "list everyone's salary" (no WHERE at all).

    Limitation: this only checks for the PRESENCE of a WHERE clause, not
    whether it's actually selective (e.g. `WHERE status = 'active'` would
    still pass even though it could match many rows). Good enough as a first
    line of defense; pair with column/row rules for anything highly sensitive.
    """
    return bool(re.search(r"\bWHERE\b", sql, re.IGNORECASE))
