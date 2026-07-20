import threading
import time
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import Engine, URL
from app.config import settings
from app.logging_config import logger
from app.security import decrypt

DRIVER_MAP = {
    "postgresql": "postgresql+psycopg2",
    "mysql": "mysql+pymysql",
    "sqlite": "sqlite",
    "mssql": "mssql+pyodbc",  # requires ODBC driver installed on the host
}


def build_connection_url(db_type: str, host: str, port: int, database: str,
                          username: str, encrypted_password: str) -> URL:
    """
    Builds a SQLAlchemy connection URL from stored (encrypted) connection
    details. Returns a `URL` object (create_engine accepts these directly)
    rather than an f-string-interpolated str — a real password containing
    `@ : / # %` etc. (very plausible for a strong, admin-chosen password)
    would corrupt a hand-built URL string's structure, at best breaking the
    connection and at worst misparsing credentials/host. URL.create()
    percent-encodes username/password correctly regardless of content.
    """
    if db_type not in DRIVER_MAP:
        raise ValueError(f"Unsupported db_type: {db_type}")

    if db_type == "sqlite":
        return URL.create("sqlite", database=database)

    password = decrypt(encrypted_password)
    driver = DRIVER_MAP[db_type]
    return URL.create(driver, username=username, password=password, host=host, port=port, database=database)


def get_engine(db_type: str, host: str, port: int, database: str,
               username: str, encrypted_password: str) -> Engine:
    """
    Returns a SQLAlchemy engine for the CLIENT's database (not the app's own metadata DB).

    Security notes for production:
    - The DB user in `username` should be a dedicated READ-ONLY role created on the
      client database (GRANT SELECT only). This app never issues GRANT/CREATE/DROP.
    - pool_pre_ping avoids stale connections after long idle periods.

    NOTE: this always builds a brand-new engine (and connection pool). Most
    callers should use get_cached_engine() below instead, which reuses one
    pooled engine per connection_id across requests — this raw version stays
    around for one-off uses (the "Test connection" button) where a short-lived
    engine is actually what you want.
    """
    url = build_connection_url(db_type, host, port, database, username, encrypted_password)
    is_sqlite = db_type == "sqlite"
    engine = create_engine(
        url,
        pool_pre_ping=True,
        pool_recycle=1800,
        # SQLite has no real connection pool concept (file-based, single
        # writer) — pool_size/max_overflow only apply to real server DBs.
        **({} if is_sqlite else {"pool_size": settings.DB_POOL_SIZE, "max_overflow": settings.DB_MAX_OVERFLOW}),
    )

    # Real DB-SIDE statement timeout, baked into every connection this engine
    # opens. This is what actually stops a runaway query from continuing to
    # consume the CUSTOMER database's resources after the API has already given
    # up on it (query_executor's wall-clock cutoff only frees the API thread —
    # it can't reach into the DB). Clamped to the same 30s enterprise ceiling
    # as the wall-clock cap. Every branch is wrapped so a failure to install
    # the timeout logs but never prevents the connection from being usable.
    stmt_timeout_s = min(max(settings.QUERY_TIMEOUT_SECONDS, 1), 30)
    stmt_timeout_ms = stmt_timeout_s * 1000

    if is_sqlite:
        @event.listens_for(engine, "connect")
        def _set_sqlite_connect(dbapi_conn, connection_record):  # noqa: ANN001
            # This app only ever SELECTs from a customer DB — never writes. SQLite
            # has no server-side role system, so a writable file is otherwise fully
            # writable. `PRAGMA query_only=ON` makes every connection reject writes
            # at the engine level, so even a bug or an injection can't modify the
            # customer's SQLite database. Real enforcement, not just a warning.
            try:
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA query_only=ON")
                cur.close()
            except Exception as e:
                logger.warning(f"sqlite: failed to set query_only=ON: {e}")

            # SQLite has no server-side statement timeout. Its C-level progress
            # handler is the real equivalent: SQLite calls it every N VM ops
            # while executing, and if it returns non-zero the query is aborted
            # (raises OperationalError "interrupted"). sqlite3.Connection doesn't
            # accept arbitrary attributes, so the current deadline lives in a
            # per-connection mutable holder on this connection's record.info —
            # the handler reads it via closure, and the before_cursor_execute
            # listener below refreshes it per statement.
            try:
                holder = {"deadline": None}
                connection_record.info["_qf_deadline_holder"] = holder

                def _progress_handler():
                    deadline = holder["deadline"]
                    if deadline is not None and time.monotonic() > deadline:
                        return 1
                    return 0
                dbapi_conn.set_progress_handler(_progress_handler, 1000)
            except Exception as e:
                logger.warning(f"sqlite: failed to install progress handler: {e}")

        @event.listens_for(engine, "before_cursor_execute")
        def _set_sqlite_deadline(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
            try:
                holder = conn.connection.info.get("_qf_deadline_holder")
                if holder is not None:
                    holder["deadline"] = time.monotonic() + stmt_timeout_s
            except Exception as e:
                logger.warning(f"sqlite: failed to refresh statement deadline: {e}")
    else:
        @event.listens_for(engine, "connect")
        def _set_statement_timeout(dbapi_conn, _record):  # noqa: ANN001
            try:
                if db_type == "postgresql":
                    cursor = dbapi_conn.cursor()
                    cursor.execute(f"SET statement_timeout = {stmt_timeout_ms}")
                    cursor.close()
                elif db_type == "mysql":
                    cursor = dbapi_conn.cursor()
                    try:
                        # MySQL 5.7.8+ : milliseconds, SELECT-only (fine — the
                        # validator only lets SELECT through).
                        cursor.execute(f"SET SESSION MAX_EXECUTION_TIME = {stmt_timeout_ms}")
                    except Exception:
                        # MariaDB uses a different name and unit (seconds, float).
                        cursor.execute(f"SET SESSION max_statement_time = {stmt_timeout_s}")
                    finally:
                        cursor.close()
                elif db_type == "mssql":
                    # pyodbc exposes a per-connection query timeout attribute
                    # (seconds). Driver variants differ, so guard defensively.
                    try:
                        dbapi_conn.timeout = stmt_timeout_s
                    except Exception as e:
                        logger.warning(f"mssql: failed to set connection timeout: {e}")
            except Exception as e:
                logger.warning(f"{db_type}: failed to set statement timeout: {e}")

    return engine


def _is_permission_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(s in msg for s in (
        "permission denied", "denied to user", "access denied", "not allowed",
        "read-only", "read only", "insufficient privilege", "must be owner",
    ))


def probe_read_only(engine: Engine, db_type: str) -> tuple[str, str]:
    """
    Best-effort check of whether the connection's credentials are actually
    read-only. Returns (verdict, human_message) where verdict is one of
    "read_only" | "writable" | "unknown".

    SQLite is always "read_only" — get_engine() enforces PRAGMA query_only.
    For server DBs it attempts a ZERO-ROW write (`DELETE ... WHERE 1=0`) inside
    a transaction that is ALWAYS rolled back: a read-only role is denied
    (verdict read_only), a privileged role succeeds (writable → warn the admin
    to switch to a read-only user). No row is ever touched and nothing is
    committed. If it can't be determined (no tables, odd error), returns
    "unknown" and still recommends a read-only user — fail safe, never falsely
    reassure.
    """
    if db_type == "sqlite":
        return "read_only", "Read-only enforced (writes are blocked)."
    try:
        tables = [t for t in inspect(engine).get_table_names()]
    except Exception:
        tables = []
    if not tables:
        return "unknown", "Couldn't verify read-only access — for safety, use a database user with SELECT-only permission."

    quoted = engine.dialect.identifier_preparer.quote(tables[0])
    try:
        with engine.connect() as conn:
            trans = conn.begin()
            try:
                conn.exec_driver_sql(f"DELETE FROM {quoted} WHERE 1=0")
            finally:
                trans.rollback()
        # The write was accepted (then rolled back) → these credentials CAN write.
        return "writable", ("⚠️ These credentials can MODIFY the database. This app only needs to read. "
                            "Strongly recommended: connect with a SELECT-only (read-only) database user.")
    except Exception as e:
        if _is_permission_error(e):
            return "read_only", "Appears read-only (write was denied by the database). Good."
        return "unknown", "Couldn't verify read-only access — for safety, use a database user with SELECT-only permission."


_engine_cache: dict[int, tuple[Engine, tuple]] = {}
_engine_cache_lock = threading.Lock()


def get_cached_engine(connection_id: int, db_type: str, host: str, port: int, database: str,
                       username: str, encrypted_password: str) -> Engine:
    """
    Returns a pooled engine reused across requests for the same connection_id,
    instead of creating (and leaking, until GC) a brand-new connection pool on
    every single /chat/query call. Keyed by connection_id, but also checks the
    connection's own fields haven't changed (e.g. an admin edited host/creds)
    so a stale cached engine never silently keeps using old credentials.
    """
    cache_key = (db_type, host, port, database, username, encrypted_password)
    with _engine_cache_lock:
        cached = _engine_cache.get(connection_id)
        if cached and cached[1] == cache_key:
            return cached[0]
        if cached:
            cached[0].dispose()
        engine = get_engine(db_type, host, port, database, username, encrypted_password)
        _engine_cache[connection_id] = (engine, cache_key)
        return engine


def invalidate_cached_engine(connection_id: int) -> None:
    """Call when a connection is deleted so its pool doesn't linger holding open sockets."""
    with _engine_cache_lock:
        cached = _engine_cache.pop(connection_id, None)
        if cached:
            cached[0].dispose()


def test_connection(db_type: str, host: str, port: int, database: str,
                     username: str, encrypted_password: str) -> tuple[bool, str]:
    """Used by the 'Test' button in the admin UI. Returns (success, message)."""
    try:
        engine = get_engine(db_type, host, port, database, username, encrypted_password)
        with engine.connect() as conn:
            conn.exec_driver_sql("SELECT 1")
        return True, "Connected successfully"
    except Exception as e:
        return False, str(e)
