import json
import datetime
from sqlalchemy.orm import Session
from app.models import SchemaCache
from app.config import settings


def get_schema(db: Session, connection_id: int, engine, force_refresh: bool = False) -> dict:
    """
    Returns the schema for a connection, using the cache when it's fresh.

    Why this matters: fetch_schema() runs a real introspection query against the
    customer's live database (information_schema lookups, or dialect-equivalent).
    On a large enterprise schema (thousands of tables), doing that on EVERY chat
    message adds real latency and load to the customer's DB for something that
    rarely changes minute-to-minute. Caching it (with a sane TTL, or an explicit
    admin-triggered refresh after a schema change) is the correct trade-off.

    force_refresh=True bypasses the cache entirely — used by the "Refresh schema"
    admin action after the customer alters their DB structure.
    """
    from app.schema_fetcher import fetch_schema  # local import: avoids a circular import at module load time

    cached = db.query(SchemaCache).get(connection_id)
    if cached and not force_refresh:
        age_minutes = (datetime.datetime.utcnow() - cached.fetched_at).total_seconds() / 60
        if age_minutes < settings.METADATA_CACHE_TTL_MINUTES:
            return json.loads(cached.schema_json)

    schema = fetch_schema(engine)
    schema_json = json.dumps(schema)
    if cached:
        cached.schema_json = schema_json
        cached.fetched_at = datetime.datetime.utcnow()
    else:
        db.add(SchemaCache(connection_id=connection_id, schema_json=schema_json))
    db.commit()
    return schema


def get_row_counts(db: Session, connection_id: int, engine, force_refresh: bool = False) -> dict:
    """
    Cached approximate row counts (see query_executor.estimate_table_row_counts)
    for the SQL Cost Estimator. Cached alongside the schema with the same TTL —
    row counts drift slowly enough in practice that reusing the schema cache's
    freshness window is a reasonable simplification rather than a separate TTL.
    """
    from app.query_executor import estimate_table_row_counts

    cached = db.query(SchemaCache).get(connection_id)
    if cached and cached.row_counts_json and not force_refresh:
        age_minutes = (datetime.datetime.utcnow() - cached.fetched_at).total_seconds() / 60
        if age_minutes < settings.METADATA_CACHE_TTL_MINUTES:
            return json.loads(cached.row_counts_json)

    counts = estimate_table_row_counts(engine)
    counts_json = json.dumps(counts)
    if cached:
        cached.row_counts_json = counts_json
    else:
        # Shouldn't normally happen (get_schema is always called first in practice),
        # but handle it defensively rather than assuming call order.
        db.add(SchemaCache(connection_id=connection_id, schema_json="{}", row_counts_json=counts_json))
    db.commit()
    return counts


def invalidate(db: Session, connection_id: int):
    """Called when a connection is deleted, or when an admin wants to force a
    clean re-fetch on the next query without waiting for the TTL to expire."""
    cached = db.query(SchemaCache).get(connection_id)
    if cached:
        db.delete(cached)
        db.commit()
