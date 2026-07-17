import hashlib
import json
import datetime
from sqlalchemy.orm import Session
from app.models import QueryCache
from app.config import settings


def _hash_question(connection_id: int, user_id: int, question: str) -> str:
    """
    IMPORTANT: user_id is part of the cache key, not just connection_id+question.
    Two different users can ask the identically-worded question and get
    DIFFERENT correct answers (row-level filters, column blocks, capability
    rules) — caching only by connection+question would let one user's cached
    result leak to another user who should see something more restricted.
    """
    normalized = question.strip().lower()
    return hashlib.sha256(f"{connection_id}:{user_id}:{normalized}".encode()).hexdigest()


def get_cached(db: Session, connection_id: int, user_id: int, question: str) -> dict | None:
    """Returns a cached {sql, columns, rows, row_count, summary} if present and not expired, else None."""
    q_hash = _hash_question(connection_id, user_id, question)
    entry = db.query(QueryCache).filter(QueryCache.question_hash == q_hash).order_by(QueryCache.id.desc()).first()

    if not entry:
        return None

    age_minutes = (datetime.datetime.utcnow() - entry.created_at).total_seconds() / 60
    if age_minutes > settings.CACHE_TTL_MINUTES:
        # Opportunistic cleanup: we already fetched this stale row, so delete
        # it now rather than leaving it to accumulate forever — the only
        # other deletion path was an admin manually clicking "Clear cache".
        db.delete(entry)
        db.commit()
        return None

    result = json.loads(entry.result_json)
    return {
        "sql": entry.generated_sql,
        "columns": result["columns"],
        "rows": result["rows"],
        "row_count": len(result["rows"]),
        "summary": entry.summary_text or f"{len(result['rows'])} row(s) returned.",
        "from_cache": True,
    }


def set_cache(db: Session, connection_id: int, user_id: int, question: str, sql: str, columns: list, rows: list, summary: str = ""):
    # Opportunistic cleanup: every real (uncached) query is exactly when
    # we're about to write a new row anyway, so piggyback a bounded sweep of
    # this connection's own expired rows here — this is what actually keeps
    # query_cache from growing forever, rather than relying on an admin
    # remembering to click "Clear cache" (see clear_cache below).
    cutoff = datetime.datetime.utcnow() - datetime.timedelta(minutes=settings.CACHE_TTL_MINUTES)
    db.query(QueryCache).filter(
        QueryCache.connection_id == connection_id, QueryCache.created_at < cutoff
    ).delete(synchronize_session=False)

    q_hash = _hash_question(connection_id, user_id, question)
    entry = QueryCache(
        connection_id=connection_id,
        question_hash=q_hash,
        question_text=question,
        generated_sql=sql,
        result_json=json.dumps({"columns": columns, "rows": rows}, default=str),
        summary_text=summary,
    )
    db.add(entry)
    db.commit()


def clear_cache(db: Session, connection_id: int | None = None):
    """Admin 'Clear cache' button. If connection_id is None, clears cache for all connections."""
    query = db.query(QueryCache)
    if connection_id is not None:
        query = query.filter(QueryCache.connection_id == connection_id)
    query.delete()
    db.commit()
