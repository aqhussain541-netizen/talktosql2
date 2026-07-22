import re
from sqlalchemy import func
from sqlalchemy.orm import Session
from app.models import AccessRule, UserIdentityMap
from app.sql_validator import AGGREGATE_PATTERN


def get_blocked_columns(db: Session, connection_id: int, user_group: str) -> dict[str, list[str]]:
    """
    Returns {table_name: [blocked_column, ...]} for rules of type "block" with a
    SPECIFIC column name (not "*") that apply to this user's access group. These
    columns are stripped from the schema before it ever reaches the LLM.
    Whole-table blocks (column_name == "*") are handled separately by
    get_blocked_tables — see below.
    """
    rules = db.query(AccessRule).filter(
        AccessRule.connection_id == connection_id,
        AccessRule.rule_type == "block",
        AccessRule.applies_to_group == user_group,
    ).all()

    blocked: dict[str, list[str]] = {}
    for rule in rules:
        if rule.column_name != "*":
            blocked.setdefault(rule.table_name, [])
            blocked[rule.table_name].append(rule.column_name)
    return blocked


def get_blocked_tables(db: Session, connection_id: int, user_group: str) -> set[str]:
    """
    Returns table names that are ENTIRELY hidden from this group — e.g. a "user"
    can query "employees" (their own salary) but the whole "claims"/"revenue"
    table never appears in their schema at all, so the LLM can't reference it
    and a question like "hospital revenue dikhao" gets a clarification/"I don't
    have that data" response instead of any result.

    A rule counts as a whole-table block when column_name == "*".
    """
    rules = db.query(AccessRule).filter(
        AccessRule.connection_id == connection_id,
        AccessRule.rule_type == "block",
        AccessRule.applies_to_group == user_group,
        AccessRule.column_name == "*",
    ).all()
    return {rule.table_name for rule in rules}


def get_row_level_rules(db: Session, connection_id: int, user_group: str) -> list[AccessRule]:
    """Returns 'own_row' type rules — these get turned into a mandatory WHERE filter."""
    return db.query(AccessRule).filter(
        AccessRule.connection_id == connection_id,
        AccessRule.rule_type == "own_row",
        AccessRule.applies_to_group == user_group,
    ).all()


class MissingIdentityMappingError(Exception):
    """Raised when a row-level rule applies to a table but the current user has
    no identity mapping telling us which row(s) in the CLIENT database are theirs."""
    pass


def get_identity_mapping(db: Session, user_id: int, connection_id: int, table_name: str):
    """
    Looks up how this app user maps to a row in the client's database for a
    given table — e.g. "user #5 = employees where email = 'fatima@company.sa'".
    Returns (match_column, match_value) or None if no mapping is set up.

    Table-name matching is case-insensitive: the Access Rule and Identity
    Mapping forms are separate UI forms, and different databases/tools can
    report a table's name with different casing (e.g. "Employees" vs
    "employees") — comparing case-insensitively avoids a silent mismatch
    between the two that would otherwise deny legitimate access.
    """
    mapping = db.query(UserIdentityMap).filter(
        UserIdentityMap.user_id == user_id,
        UserIdentityMap.connection_id == connection_id,
        func.lower(UserIdentityMap.table_name) == table_name.lower(),
    ).first()
    if not mapping:
        return None
    return mapping.match_column, mapping.match_value


def _is_select_star(sql: str) -> bool:
    return bool(re.match(r"^\s*SELECT\s+\*\s+FROM", sql, re.IGNORECASE))


def _is_scalar_aggregate(sql: str) -> bool:
    """
    True for queries like "SELECT SUM(salary) FROM employees" — an aggregate
    with no GROUP BY, which collapses the whole table into ONE output row.

    These need different handling than normal row-level wrapping: if we wrap
    "SELECT SUM(salary) FROM employees" in an outer query and filter by name
    afterward, the SUM has already been computed over EVERYONE before the
    filter ever runs — either leaking the true company-wide total, or (since
    SQLite allows selecting a non-aggregated column without GROUP BY) pairing
    the aggregate with an arbitrary, unrelated row's name and filtering
    unpredictably. The fix is to push the identity filter into the WHERE
    clause so it applies BEFORE aggregation, not after.
    """
    has_agg = bool(AGGREGATE_PATTERN.search(sql)) and "GROUP BY" not in sql.upper()
    return has_agg


def _escape_sql_literal(value: str) -> str:
    """
    Escapes a value for interpolation into a single-quoted SQL string
    literal. Doubling `'` alone is NOT sufficient on MySQL: with its default
    sql_mode (NO_BACKSLASH_ESCAPES unset), backslash is itself a string
    escape character, so a match_value ending in a lone `\\` would make the
    literal's closing quote get backslash-escaped away, letting the string
    "swallow" and re-interpret whatever SQL follows as part of the literal —
    a real injection path via admin-supplied Identity Mapping match_value.
    Escaping backslashes first (so a literal `\\` becomes `\\\\`) closes
    that gap for MySQL while remaining a correct no-op for Postgres/SQLite,
    where backslash has no special meaning in a plain string literal.
    """
    return value.replace("\\", "\\\\").replace("'", "''")


def _inject_where(sql: str, condition: str) -> str:
    """Adds `condition` to the query's WHERE clause (creating one if needed),
    applied before any GROUP BY / ORDER BY / LIMIT."""
    where_match = re.search(r"\bWHERE\b", sql, re.IGNORECASE)
    if where_match:
        return sql[:where_match.end()] + f" {condition} AND" + sql[where_match.end():]

    clause_match = re.search(r"\b(GROUP\s+BY|ORDER\s+BY|LIMIT)\b", sql, re.IGNORECASE)
    if clause_match:
        return f"{sql[:clause_match.start()]}WHERE {condition} {sql[clause_match.start():]}"
    return f"{sql.rstrip(';')} WHERE {condition}"


def _ensure_column_in_select(sql: str, table_name: str, column_name: str, filter_alias: str) -> tuple[str, str]:
    """
    Guarantees `column_name` is retrievable from the OUTER wrapping query,
    returning (possibly-rewritten sql, the column name to filter on in that
    outer query).

    Always appends a fresh `table_name.column_name AS filter_alias` rather
    than trying to detect whether the column is "already present" in the
    LLM's own SELECT list. That presence check used to be a naive regex
    text-search — which wrongly treats "SELECT e.email AS contact_email ..."
    as already exposing `email`, when the outer wrapping query's real column
    name is `contact_email`. The caller then filtered on `email`, a column
    that doesn't exist in the wrapped result set, and every restricted user
    got a DB error instead of their (correctly narrowed) rows. Always
    injecting our own controlled alias sidesteps that regardless of what
    aliasing the LLM's own query happens to use — the minor cost is an
    occasional duplicate column in the result when the LLM's query already
    selected the same column unaliased.

    If the query is SELECT *, the real column name already survives into the
    outer query unaliased — no rewrite needed.

    Limitation (MVP): uses simple regex on the first top-level FROM, not a full
    SQL parser — works for the flat, single-statement SELECTs this system
    generates and validates, but won't handle exotic subquery-in-FROM cases.
    """
    if _is_select_star(sql):
        return sql, column_name

    match = re.search(r"\bFROM\b", sql, re.IGNORECASE)
    if not match:
        return sql, column_name

    select_part = sql[:match.start()]
    rest = sql[match.start():]
    return f"{select_part.rstrip()}, {table_name}.{column_name} AS {filter_alias} {rest}", filter_alias


def apply_row_level_filters(sql: str, rules: list[AccessRule], db: Session,
                             user_id: int, connection_id: int) -> str:
    """
    Enforces row-level restrictions using each user's identity mapping (not
    their raw app user_id, which has no meaning inside the client's database).

    Two strategies depending on query shape:
    - Scalar aggregates ("SELECT SUM(x) FROM t", no GROUP BY): inject the
      identity condition into the WHERE clause so filtering happens BEFORE
      aggregation — see _is_scalar_aggregate for why this matters.
    - Everything else (row listings, grouped aggregates): wrap in an outer
      query and filter on the (now unqualified) identity column, ensuring
      that column is present in the inner SELECT list first.

    Safety default: if a row-level rule exists for a table but this user has no
    identity mapping for it, we DENY rather than silently skip the restriction —
    an ungoverned row-level rule is worse than an error message.

    NOTE: this MVP version only handles the common single-table case cleanly.
    For multi-table joins, the recommended production approach is native
    database Row-Level Security (Postgres RLS policies) rather than query
    rewriting.
    """
    if not rules:
        return sql

    mappings = []
    for rule in rules:
        mapping = get_identity_mapping(db, user_id, connection_id, rule.table_name)
        if not mapping:
            raise MissingIdentityMappingError(
                f"No identity mapping configured for this user on table '{rule.table_name}'. "
                f"An admin needs to link your account to a row in that table before you can query it."
            )
        mappings.append((rule.table_name, mapping[0], mapping[1]))

    if _is_scalar_aggregate(sql):
        for table_name, match_column, match_value in mappings:
            escaped_value = _escape_sql_literal(match_value)
            # TRIM alongside LOWER: an identity match_value or a stored column
            # value can carry stray leading/trailing whitespace (a common
            # real-world data-entry artifact — see e.g. schema_fetcher/
            # relationship_analyzer's own case/whitespace handling for the same
            # class of issue). Without it, a legitimate user can be silently
            # denied their own rows just because the DB has "user@x.com " with
            # a trailing space stored somewhere. Fails safe either way (denies
            # rather than leaks), but this makes the common case actually work.
            condition = f"LOWER(TRIM({table_name}.{match_column})) = LOWER(TRIM('{escaped_value}'))"
            sql = _inject_where(sql, condition)
        return sql

    filters = []
    for idx, (table_name, match_column, match_value) in enumerate(mappings):
        filter_alias = f"__row_filter_{idx}"
        sql, effective_column = _ensure_column_in_select(sql, table_name, match_column, filter_alias)
        escaped_value = _escape_sql_literal(match_value)
        filters.append(f"LOWER(TRIM({effective_column})) = LOWER(TRIM('{escaped_value}'))")

    where_clause = " AND ".join(filters)
    wrapped = f"SELECT * FROM ({sql.rstrip(';')}) AS restricted_result WHERE {where_clause}"
    return wrapped
