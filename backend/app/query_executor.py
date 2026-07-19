import concurrent.futures
from sqlalchemy import text
from sqlalchemy.engine import Engine
from app.config import settings


class QueryExecutionError(Exception):
    pass


class QueryTimeoutError(QueryExecutionError):
    pass


_TIMEOUT_MARKERS = (
    "statement timeout", "canceling statement", "max_execution_time",
    "max_statement_time", "hyt00", "interrupted", "query interrupted",
)


def _run_query(engine: Engine, sql: str, timeout_seconds: int) -> dict:
    # The real DB-side statement timeout is now installed once, per connection,
    # inside db_connector.get_engine (per-dialect: Postgres/MySQL/MSSQL/SQLite).
    # See db_connector.get_engine for the per-dialect timeout hooks.
    with engine.connect() as conn:
        result = conn.execute(text(sql))
        columns = list(result.keys())
        # Bounded fetch: never pull an unbounded result set into memory. Fetch
        # one more than MAX_ROWS so we can tell whether the result was truncated.
        fetched = result.fetchmany(settings.MAX_ROWS + 1)

    truncated = len(fetched) > settings.MAX_ROWS
    if truncated:
        fetched = fetched[:settings.MAX_ROWS]
    rows = [list(row) for row in fetched]

    return {"columns": columns, "rows": rows, "row_count": len(rows), "truncated": truncated}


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
    Returns {"columns": [...], "rows": [[...], ...], "row_count": int,
    "truncated": bool} — `truncated` is True when the result exceeded MAX_ROWS
    and only the first MAX_ROWS were kept.

    Timeout strategy (dialect-agnostic, since a customer's DB type isn't
    known/fixed for this product):
    - Every dialect (Postgres/MySQL/MSSQL/SQLite) now has a REAL DB-side
      statement timeout, installed once per connection in
      db_connector.get_engine — so the customer's database itself aborts a
      runaway query rather than letting it keep consuming DB resources after
      the API has moved on.
    - On top of that, a hard wall-clock cutoff via a worker thread is the
      UNIVERSAL fallback, so the API request never hangs indefinitely even if
      a particular driver/dialect fails to honor its statement timeout.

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
        # If the DB-side statement timeout fired, surface it as a timeout for a
        # clearer message rather than a generic execution error.
        if any(marker in str(e).lower() for marker in _TIMEOUT_MARKERS):
            raise QueryTimeoutError(
                f"Query was aborted by the database's statement timeout "
                f"(~{timeout_seconds}s). Narrow the question (add filters/date range) and try again."
            )
        raise QueryExecutionError(str(e))
