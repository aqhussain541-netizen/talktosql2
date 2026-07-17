import concurrent.futures
from sqlalchemy import text
from sqlalchemy.engine import Engine
from app.config import settings


class QueryExecutionError(Exception):
    pass


class QueryTimeoutError(QueryExecutionError):
    pass


def _run_query(engine: Engine, sql: str, timeout_seconds: int) -> dict:
    with engine.connect() as conn:
        dialect = engine.dialect.name

        # Dialect-specific session-level timeouts: these actually cancel the
        # query server-side, not just the API's wait for it.
        if dialect == "postgresql":
            conn.exec_driver_sql(f"SET statement_timeout = {timeout_seconds * 1000}")
        elif dialect == "mysql":
            # max_execution_time is milliseconds and only applies to SELECT —
            # fine here since sql_validator.py only ever lets SELECT through.
            conn.exec_driver_sql(f"SET SESSION max_execution_time = {timeout_seconds * 1000}")
        # mssql: no reliable session-level SQL statement for this: SQL Server's
        # query governor cost limit isn't a time-based timeout, and setting it
        # requires sysadmin. Relying on the thread-based wall-clock cutoff below
        # for this dialect (and any other one not listed here) instead.

        result = conn.execute(text(sql))
        columns = list(result.keys())
        rows = [list(row) for row in result.fetchall()]

    return {"columns": columns, "rows": rows, "row_count": len(rows)}


def estimate_table_row_counts(engine: Engine) -> dict:
    """
    Best-effort APPROXIMATE row counts per table, read from the database's own
    system catalogs — deliberately NOT a live `SELECT COUNT(*)` per table, since
    that itself would be an expensive full-table-scan on the exact large tables
    we're trying to protect against. Used by sql_cost_estimator.py to flag a
    missing-WHERE query against a genuinely huge table before running it.

    Returns {} (unknown) for dialects without a cheap approximate-count catalog —
    the cost estimator degrades gracefully to join-shape checks only in that case,
    rather than guessing.
    """
    dialect = engine.dialect.name
    counts = {}
    try:
        with engine.connect() as conn:
            if dialect == "postgresql":
                rows = conn.exec_driver_sql(
                    "SELECT relname, reltuples::bigint FROM pg_class "
                    "JOIN pg_namespace ON pg_namespace.oid = pg_class.relnamespace "
                    "WHERE relkind = 'r' AND nspname NOT IN ('pg_catalog', 'information_schema')"
                ).fetchall()
                counts = {r[0]: max(r[1], 0) for r in rows}
            elif dialect == "mysql":
                rows = conn.exec_driver_sql(
                    "SELECT table_name, table_rows FROM information_schema.tables WHERE table_schema = DATABASE()"
                ).fetchall()
                counts = {r[0]: (r[1] or 0) for r in rows}
            # sqlite/mssql: no cheap approximate-count catalog readily available
            # in a dialect-agnostic way here — return {} (unknown) rather than guess.
    except Exception:
        # Never let a row-count estimation failure break the actual query flow —
        # this is a nice-to-have safety enhancement, not a critical path.
        return {}
    return counts


def execute_query(engine: Engine, sql: str, timeout_seconds: int = None) -> dict:
    """
    Executes a validated, read-only SQL statement against the client DB.
    Returns {"columns": [...], "rows": [[...], ...], "row_count": int}

    Timeout strategy (dialect-agnostic, since a customer's DB type isn't
    known/fixed for this product):
    - Postgres/MySQL: a real session-level timeout is set first, so the DB
      itself cancels the query server-side.
    - Any dialect (including MSSQL, SQLite, or one not explicitly handled
      above): a hard wall-clock cutoff via a worker thread, so the API request
      itself never hangs indefinitely even if the underlying DB keeps running
      the query in the background. This is a safety net for the API/user
      experience, NOT a guarantee that the client DB's own resources are freed —
      for dialects without a native timeout, a genuinely stuck query can still
      consume DB-side resources after this function has already returned an
      error to the user. Flagging this limitation rather than hiding it.

    Always runs through a connection using the read-only role configured on
    db_connector.get_engine — this function does not grant any extra privileges.
    """
    timeout_seconds = timeout_seconds or settings.QUERY_TIMEOUT_SECONDS
    # 30s is a hard enterprise ceiling — never let a caller-supplied
    # timeout_seconds or a misconfigured setting push the wall-clock cutoff past it.
    hard_cap = min(max(timeout_seconds, settings.QUERY_HARD_TIMEOUT_SECONDS), 30)

    # Deliberately NOT a `with ThreadPoolExecutor() as pool:` block — the
    # context manager's __exit__ calls shutdown(wait=True), which blocks
    # until the worker thread actually finishes even after we've already
    # given up on it below. That silently defeated this entire timeout for
    # any dialect relying on the wall-clock fallback (SQLite, MSSQL): the
    # caller would still block for the query's real duration, not hard_cap.
    # shutdown(wait=False) lets this function return on time while the
    # abandoned thread finishes (or the DB eventually kills it) in the
    # background — same "can't guarantee DB-side resources are freed"
    # limitation already documented above, now actually bounded API-side.
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    future = pool.submit(_run_query, engine, sql, timeout_seconds)
    try:
        result = future.result(timeout=hard_cap)
        pool.shutdown(wait=False)
        return result
    except concurrent.futures.TimeoutError:
        pool.shutdown(wait=False)
        raise QueryTimeoutError(
            f"Query timed out after {hard_cap}s. It may still be running on the "
            f"database server — narrow the question (add filters/date range) and try again."
        )
    except Exception as e:
        pool.shutdown(wait=False)
        raise QueryExecutionError(str(e))
