import threading
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine, URL
from app.config import settings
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
    return engine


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
