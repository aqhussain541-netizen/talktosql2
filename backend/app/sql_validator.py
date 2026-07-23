import re
import sqlparse
from sqlparse.sql import Statement

BLOCKED_KEYWORDS = {
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE",
    "CREATE", "GRANT", "REVOKE", "EXEC", "EXECUTE", "MERGE",
    # Deliberately NOT here: "REPLACE" — SQLite/MySQL's write statement is
    # always "REPLACE INTO ...", which the "INTO" entry below already blocks
    # on its own. REPLACE is also a completely safe, ordinary read-only
    # string function (REPLACE(col, '$', '')) with no write form of its own
    # in Postgres/MSSQL/Snowflake/BigQuery — blocking the bare keyword only
    # produced false positives on legitimate SELECTs that clean up messy
    # text/currency-formatted values, with zero actual security benefit since
    # "INTO" already covers the one write statement this could have caught.
    #
    # Read-that-writes / statement forms that a bare "must start with SELECT"
    # check doesn't stop on its own:
    "INTO",        # SELECT ... INTO <newtable> / INTO OUTFILE / INTO DUMPFILE = a write
                   # (also covers "REPLACE INTO ..." / "INSERT INTO ..." forms)
    "COPY",        # Postgres COPY ... TO/FROM (incl. COPY ... TO PROGRAM = RCE)
    "CALL", "DO", "VACUUM", "ANALYZE", "SET", "RESET", "LOCK",
    "WAITFOR",     # MSSQL time-delay DoS
    "DBLINK",      # cross-DB / SSRF-ish
    "ATTACH", "DETACH",  # SQLite
}

# Functions that let a *read-only-looking* SELECT exfiltrate files, run
# commands, or hold a connection open (resource-exhaustion DoS). The first
# token can legitimately be SELECT, so the keyword check above never catches
# these — they must be blocked by name. Checked with a word boundary, so a
# column like "sleep_hours" or "file_load_id" is NOT a false positive (there's
# no boundary across the underscore).
BLOCKED_FUNCTIONS = {
    # Postgres — file/OS access + sleep
    "pg_sleep", "pg_sleep_for", "pg_read_file", "pg_read_binary_file",
    "pg_ls_dir", "pg_stat_file", "lo_import", "lo_export", "pg_ls_logdir",
    "pg_terminate_backend", "pg_cancel_backend", "dblink", "dblink_exec",
    # MySQL — sleep/DoS + file access
    "sleep", "benchmark", "load_file",
    # MSSQL — command exec / remote data
    "xp_cmdshell", "openrowset", "opendatasource", "xp_dirtree", "xp_fileexist",
    # generic huge-cartesian DoS helper
    "generate_series",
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

    # A SELECT can still smuggle file-read / OS-exec / sleep functions past the
    # "starts with SELECT" gate (e.g. SELECT pg_read_file('/etc/passwd')), so
    # block those by name too — this is NOT covered by the read-only DB role
    # alone (some of these are readable by ordinary roles).
    for func in BLOCKED_FUNCTIONS:
        if re.search(rf"\b{func}\b", sql, re.IGNORECASE):
            raise SQLValidationError(f"Blocked function detected: {func}")

    if ";" in sql:
        raise SQLValidationError("Statement chaining (;) is not allowed.")

    return sql


_LIMIT_RE = re.compile(r"\bLIMIT\s+(\d+)\s*(?:,\s*(\d+))?", re.IGNORECASE)


def enforce_row_limit(sql: str, max_rows: int) -> str:
    """
    Guarantees the query returns at most `max_rows`. Previous version did a
    naive `if "LIMIT" in sql` substring check, which (a) matched incidental
    text like a string literal 'no limit' and skipped adding a cap, and
    (b) blindly trusted an existing `LIMIT 100000000`. This parses the real
    LIMIT clause with a word boundary and CLAMPS the row count down to the cap
    instead of trusting whatever the LLM wrote.
    """
    sql = sql.rstrip(";")
    m = _LIMIT_RE.search(sql)
    if not m:
        return f"{sql} LIMIT {max_rows}"
    # MySQL "LIMIT offset, count": the row count is the second number.
    if m.group(2) is not None:
        count = int(m.group(2))
        if count > max_rows:
            return sql[:m.start()] + f"LIMIT {m.group(1)}, {max_rows}" + sql[m.end():]
        return sql
    # "LIMIT count" (optionally "... OFFSET n", which we leave untouched).
    if int(m.group(1)) > max_rows:
        return sql[:m.start()] + f"LIMIT {max_rows}" + sql[m.end():]
    return sql


_TABLE_REF_RE = re.compile(r"\b(?:FROM|JOIN)\s+([`\"\[]?[\w.]+[`\"\]]?)", re.IGNORECASE)
_CTE_NAME_RE = re.compile(r"([`\"\[]?\w+[`\"\]]?)\s+AS\s*\(", re.IGNORECASE)

# --------------------------------------------------------------------------
# NULL-safe ranking (Layer 2 of a defense-in-depth fix; Layer 1 is the
# NULL-safe-ranking rule in app/sql_generator.py's DEFAULT_SYSTEM_PROMPT).
#
# A query that isolates "the" highest/lowest/top-N row of some column — via
# ORDER BY + a row cap (LIMIT / TOP / FETCH FIRST ... ROWS ONLY), or a
# RANK()/DENSE_RANK()/ROW_NUMBER() window filtered down to one row — relies
# on the database's default NULL sort order to mean "the extreme value".
# That order is IMPLEMENTATION-DEFINED per the SQL standard whenever no
# explicit NULLS FIRST/LAST is given: it is NOT guaranteed the same across
# PostgreSQL, MySQL, SQLite, SQL Server, and Snowflake. The exact same query
# text can silently return a meaningless NULL row as "the answer" on one
# database and be correct on another — this is what happened in production
# ("Who has the highest salary?" -> a NULL-salary row).
#
# Layer 1 (the prompt) is a best-effort instruction — a model can still omit
# it. This is the deterministic backstop, in the same spirit as
# enforce_row_limit/_enforce_blocked_columns above: it does not trust the
# LLM's raw SQL, it checks it.
#
# Deliberately dialect-agnostic: everything here works off the SQL TEXT and
# the schema's "nullable" flag (collected once, dialect-agnostically, by
# SQLAlchemy's Inspector in app/schema_fetcher.py) — there is no
# per-database branch anywhere in this section.
# --------------------------------------------------------------------------

_ORDER_BY_ANY_RE = re.compile(r"\bORDER\s+BY\b", re.IGNORECASE)
_ORDER_BY_FIRST_KEY_RE = re.compile(
    r"""\bORDER\s+BY\s+([`"\[]?[\w]+[`"\]]?(?:\.[`"\[]?[\w]+[`"\]]?)?)""", re.IGNORECASE
)
_ROW_CAP_RE = re.compile(
    r"\bLIMIT\s+\d+\b"
    r"|\bSELECT\s+(?:DISTINCT\s+)?TOP\s*\(?\s*\d+\s*\)?"
    r"|\bFETCH\s+(?:FIRST|NEXT)\s+\d+\s+ROWS?\s+ONLY\b",
    re.IGNORECASE,
)
_WINDOW_RANK_FUNC_RE = re.compile(r"\b(RANK|DENSE_RANK|ROW_NUMBER)\s*\(\s*\)\s*OVER\s*\(", re.IGNORECASE)
_GROUP_BY_OR_HAVING_RE = re.compile(r"\bGROUP\s+BY\b|\bHAVING\b", re.IGNORECASE)


def _nullable_column_names(full_schema: dict) -> set:
    """Flat, lowercased set of column names that are nullable in ANY table of
    the schema. Deliberately not table-qualified — like the rest of this
    file (see _enforce_blocked_columns), this works on raw SQL text without
    resolving table aliases, so it takes the same conservative, whole-schema
    approach: a column named "salary" anywhere nullable is treated as
    "salary" being a column that needs the guard, wherever it's ordered by."""
    names = set()
    for meta in (full_schema or {}).values():
        for col in meta.get("columns", []):
            if col.get("nullable", True):
                names.add(col["name"].lower())
    return names


def _already_null_guarded(sql: str, column: str) -> bool:
    """True if the SQL already excludes NULLs on this exact column somewhere
    (e.g. `salary IS NOT NULL`) — avoids adding a redundant guard."""
    return bool(re.search(rf"\b{re.escape(column)}\b\s+IS\s+NOT\s+NULL", sql, re.IGNORECASE))


_WINDOW_ALIAS_RE = re.compile(r"^\s*AS\s+([`\"\[]?\w+[`\"\]]?)", re.IGNORECASE)
_RANK_ISOLATION_RE_TEMPLATE = r"\b{alias}\b\s*(?:=|<=)\s*\d+"


def _find_window_rank_calls(sql: str):
    """Yields (FUNC_NAME, over_clause_text, alias_or_None) for every
    RANK()/DENSE_RANK()/ROW_NUMBER() OVER (...) call in `sql`. The OVER(...)
    content is extracted with a balanced-paren scan (not pure regex) because
    a PARTITION BY/ORDER BY clause inside it may itself contain parentheses.
    `alias` is whatever immediately follows as `AS <alias>` (the name the
    outer query would filter on to isolate one row, e.g. `rnk`/`rn`), or
    None if the window expression isn't aliased at all."""
    calls = []
    for m in _WINDOW_RANK_FUNC_RE.finditer(sql):
        open_idx = m.end() - 1  # the "(" that opens OVER(...)
        depth = 0
        for i in range(open_idx, len(sql)):
            if sql[i] == "(":
                depth += 1
            elif sql[i] == ")":
                depth -= 1
                if depth == 0:
                    over_clause = sql[open_idx + 1:i]
                    alias_match = _WINDOW_ALIAS_RE.match(sql[i + 1:i + 40])
                    alias = _strip_ident(alias_match.group(1)) if alias_match else None
                    calls.append((m.group(1).upper(), over_clause, alias))
                    break
    return calls


def _isolates_one_ranked_row(sql: str, alias: str | None) -> bool:
    """True when the query actually isolates a specific ranked position (e.g.
    `WHERE rnk = 1`, `WHERE rn <= 3`) rather than just displaying the window
    function's output alongside every row (e.g. "rank everyone by salary
    within their department"). Only the FORMER is the reported bug's shape
    (a window rank silently substituting for ORDER BY ... LIMIT to isolate
    "the" answer) — a full listing shows the NULL row's own value right
    there in the same row, so there's nothing hidden for the guard to fix."""
    if not alias:
        return False
    return bool(re.search(_RANK_ISOLATION_RE_TEMPLATE.format(alias=re.escape(alias)), sql, re.IGNORECASE))


def _inject_is_not_null(sql: str, column: str) -> str:
    """Adds `<column> IS NOT NULL` to the query's WHERE clause — extending an
    existing one with AND, or inserting a new WHERE right before ORDER BY if
    there isn't one. Only ever called for the "simple ranking query" shape
    enforce_null_safe_ranking has already confirmed (single ORDER BY, no
    GROUP BY/HAVING, no window function) — a plain single-SELECT WHERE lives
    directly before ORDER BY in that shape, so this splice is safe there."""
    order_by_start = _ORDER_BY_ANY_RE.search(sql).start()
    where_match = re.search(r"\bWHERE\b", sql[:order_by_start], re.IGNORECASE)
    if where_match:
        return f"{sql[:order_by_start]}AND {column} IS NOT NULL {sql[order_by_start:]}"
    return f"{sql[:order_by_start]}WHERE {column} IS NOT NULL {sql[order_by_start:]}"


def enforce_null_safe_ranking(sql: str, full_schema: dict) -> str:
    """
    Detects a ranking query that orders by a nullable column with no existing
    NULL exclusion, and either:
      - REWRITES it (returns corrected SQL) when the shape is simple and
        confidently safe to splice as plain text: a single ORDER BY, a row
        cap (LIMIT/TOP/FETCH FIRST), no GROUP BY/HAVING, no window function.
        This is exactly the reported bug's shape
        (`SELECT name, salary FROM employees ORDER BY salary DESC LIMIT 1`).
      - REJECTS it (raises SQLValidationError) when it's a RANK()/
        DENSE_RANK()/ROW_NUMBER() window ordered by a nullable column AND
        the query actually isolates one ranked position (e.g. `WHERE rnk =
        1`) — a window rank used to isolate "the" answer is the exact same
        bug class as ORDER BY ... LIMIT 1, just spelled differently. A
        window rank that's simply displayed alongside every row (e.g. "rank
        everyone by salary within their department", no isolating filter) is
        deliberately left alone: the NULL row's own value is right there in
        that same row, so there's nothing hidden the way there is when only
        one row is surfaced as "the" answer. Also rejects a ranking shape
        too structurally complex to safely rewrite as plain text (more than
        one ORDER BY, or a GROUP BY/HAVING present, where the ordered-by
        expression is often an aggregate rather than a bare column). The
        caller (app/main.py's _validate_and_authorize, called from
        _authorize_filter_execute) already routes SQLValidationError into
        the existing one-shot SQL Repair retry exactly the way a blocked
        keyword or an unknown table already does — no new plumbing needed
        for the "reject" path.

    Only acts when the ordered-by column is POSITIVELY known to be nullable
    from the real schema (full_schema, as returned by
    app/schema_fetcher.py::fetch_schema — dialect-agnostic, see its
    docstring). An identifier that can't be resolved against the schema at
    all (a computed alias, an expression, a typo) is left untouched rather
    than guessed at, so this never rejects or rewrites a query over a false
    positive — the trade-off is that a nullable ranking measure hidden behind
    an alias/expression isn't covered; see benchmarks/README.md or the audit
    for this known limitation.
    """
    nullable = _nullable_column_names(full_schema)
    if not nullable:
        return sql  # nothing in the schema is even nullable -- nothing to check

    # RANK()/DENSE_RANK()/ROW_NUMBER() windows that isolate one ranked
    # position are always rejected rather than rewritten (see docstring) --
    # checked first, independently of whether a row cap is present, since
    # this pattern is usually filtered via an outer `WHERE rnk = 1` rather
    # than LIMIT/TOP/FETCH.
    window_calls = _find_window_rank_calls(sql)
    isolating_window_calls = []
    for func_name, over_clause, alias in window_calls:
        if not _isolates_one_ranked_row(sql, alias):
            continue  # a full listing, not "the answer" -- see docstring
        isolating_window_calls.append((func_name, over_clause, alias))
        key_match = _ORDER_BY_FIRST_KEY_RE.search(over_clause)
        if not key_match:
            continue
        column = _strip_ident(key_match.group(1))
        if column in nullable and not _already_null_guarded(sql, column):
            raise SQLValidationError(
                f"{func_name}() ranks rows by '{column}', which can be NULL — a database's "
                f"default NULL sort order isn't guaranteed the same across databases, so a "
                f"NULL row could be misidentified as the top/bottom result. Exclude it "
                f"explicitly (e.g. `WHERE {column} IS NOT NULL`) before ranking."
            )

    if not _ROW_CAP_RE.search(sql):
        return sql  # no LIMIT/TOP/FETCH FIRST at all -- not this pattern

    key_match = _ORDER_BY_FIRST_KEY_RE.search(sql)
    if not key_match:
        return sql
    column = _strip_ident(key_match.group(1))
    if column not in nullable or _already_null_guarded(sql, column):
        return sql

    is_simple_shape = (
        len(_ORDER_BY_ANY_RE.findall(sql)) == 1
        and not isolating_window_calls
        and not _GROUP_BY_OR_HAVING_RE.search(sql)
    )
    if is_simple_shape:
        return _inject_is_not_null(sql, column)

    raise SQLValidationError(
        f"Ranking query orders by '{column}' (which can be NULL) together with a row limit — "
        f"a database's default NULL sort order isn't guaranteed the same across databases, so "
        f"a NULL row could be misidentified as the top/bottom result. This query's structure "
        f"(multiple ORDER BY clauses, a GROUP BY/HAVING, or a window function) is too complex "
        f"to safely auto-correct — exclude NULLs on '{column}' explicitly "
        f"(e.g. `WHERE {column} IS NOT NULL`) before ranking."
    )


def _strip_ident(raw: str) -> str:
    """Normalise an identifier: drop surrounding quotes/brackets and any
    schema/database qualifier (schema.table -> table), lowercased."""
    name = raw.strip('`"[]')
    if "." in name:
        name = name.split(".")[-1]
    return name.strip('`"[]').lower()


def referenced_base_tables(sql: str) -> set:
    """Best-effort set of base-table names a query reads from (the identifier
    right after FROM/JOIN). Subqueries — FROM (SELECT ...) — are skipped
    because a '(' isn't captured. CTE names (WITH x AS (...)) are excluded so
    they aren't mistaken for missing base tables."""
    cte_names = {_strip_ident(m.group(1)) for m in _CTE_NAME_RE.finditer(sql)}
    tables = set()
    for m in _TABLE_REF_RE.finditer(sql):
        name = _strip_ident(m.group(1))
        if name and name not in cte_names:
            tables.add(name)
    return tables


def find_unknown_tables(sql: str, known_tables) -> set:
    """
    Anti-hallucination guard: which FROM/JOIN base tables in `sql` do NOT exist
    in the real schema. A non-empty result means the LLM invented a table — the
    query must not run as-is (the caller routes it to SQL Repair with the real
    schema instead of executing garbage that returns a plausible-but-wrong
    answer or a raw DB error).
    """
    known = {str(t).lower() for t in known_tables}
    return {t for t in referenced_base_tables(sql) if t not in known}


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


_STAR_RE = re.compile(r"\bSELECT\s+\*|\b\w+\s*\.\s*\*", re.IGNORECASE)


def _enforce_blocked_columns(sql: str, blocked_columns: dict, full_schema=None) -> None:
    """
    SQL-LEVEL enforcement of column-block access rules — the missing gate.

    Blocked COLUMNS are otherwise only stripped from the schema before the LLM
    (prompt-omission), which is NOT enforcement: a stored/re-run query (a saved
    dashboard tile), or an LLM that happens to guess a real column name, could
    still smuggle a blocked column past every existing check. check_no_blocked_tables
    covers whole-table blocks; this is its per-column counterpart and now runs on
    the chat path too, not just refresh.

    `blocked_columns` is {table_name: [column, ...]} from
    access_rules.get_blocked_columns (the specific-column "block" rules for the
    caller's group). `full_schema` is accepted for forward-compat (alias/precision
    work) but the check is deliberately conservative and doesn't require it.

    Fail-safe / reject-on-suspicion. For a tile refresh this keeps the old snapshot
    (honest) rather than ever returning a newly-blocked column:
      - Only tables that are BOTH referenced by the query AND have blocked columns
        are considered — a block on a table this query never touches can't cause a
        false rejection. "Referenced" is detected by scanning the WHOLE SQL for the
        table name as a word-boundary token (exactly like check_no_blocked_tables),
        NOT just the identifier right after FROM/JOIN — otherwise a comma/implicit
        join (SELECT ... FROM a, blocked_table) would slip a blocked table past the
        gate entirely.
      - For each such table, if any of its blocked columns appears anywhere in the
        SQL as a word-boundary token (case-insensitive, same style as the
        capability loop), reject. This can over-reject a same-named unblocked
        column elsewhere in the query — that's the intended conservative direction.
      - Reject SELECT * / alias.* ONLY when at least one referenced table has
        blocked columns (a star from such a query could expose the blocked column).
        A star on a query touching NO blocked-column table is left alone, so normal
        chat SELECT * queries on unrestricted tables are never over-rejected.
    """
    if not blocked_columns:
        return

    # Scan the whole SQL for each blocked-column table as a bounded token — the
    # same whole-string approach check_no_blocked_tables uses — so an implicit
    # comma join or a table appearing anywhere but right after FROM/JOIN is still
    # caught (referenced_base_tables only sees the first table after FROM/JOIN).
    relevant = {
        table: cols
        for table, cols in blocked_columns.items()
        if re.search(rf"\b{re.escape(table)}\b", sql, re.IGNORECASE)
    }
    if not relevant:
        return

    for table, cols in relevant.items():
        for col in cols:
            if re.search(rf"\b{re.escape(col)}\b", sql, re.IGNORECASE):
                raise SQLValidationError(
                    f"Query references a column this account isn't permitted to access: {table}.{col}"
                )

    # A star projection on a query that touches a blocked-column table would
    # smuggle the blocked column through without ever naming it — reject it.
    if _STAR_RE.search(sql):
        raise SQLValidationError(
            "SELECT * isn't permitted on a query that reads a table with restricted "
            "columns — list the specific columns you need instead."
        )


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
