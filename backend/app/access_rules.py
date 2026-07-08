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


def _ensure_column_in_select(sql: str, table_name: str, column_name: str) -> str:
    """
    Makes sure `column_name` is present in the query's SELECT list so it survives
    into the outer wrapping query. If the query already does SELECT *, nothing
    to do. Otherwise, naively appends the column to the select list if it isn't
    already referenced there.

    Limitation (MVP): uses simple regex on the first top-level FROM, not a full
    SQL parser — works for the flat, single-statement SELECTs this system
    generates and validates, but won't handle exotic subquery-in-FROM cases.
    """
    if _is_select_star(sql):
        return sql

    match = re.search(r"\bFROM\b", sql, re.IGNORECASE)
    if not match:
        return sql

    select_part = sql[:match.start()]
    rest = sql[match.start():]

    already_present = re.search(r"(?:^|[\s,.])" + re.escape(column_name) + r"\b", select_part, re.IGNORECASE)
    if already_present:
        return sql

    return f"{select_part.rstrip()}, {table_name}.{column_name} {rest}"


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
            escaped_value = match_value.replace("'", "''")
            condition = f"LOWER({table_name}.{match_column}) = LOWER('{escaped_value}')"
            sql = _inject_where(sql, condition)
        return sql

    filters = []
    for table_name, match_column, match_value in mappings:
        sql = _ensure_column_in_select(sql, table_name, match_column)
        escaped_value = match_value.replace("'", "''")  # basic SQL-safe escaping
        filters.append(f"LOWER({match_column}) = LOWER('{escaped_value}')")

    where_clause = " AND ".join(filters)
    wrapped = f"SELECT * FROM ({sql.rstrip(';')}) AS restricted_result WHERE {where_clause}"
    return wrapped
