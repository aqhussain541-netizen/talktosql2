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
    """
    ALWAYS-FRESH cache lookup. Returns the cached SQL (NOT rows) for a repeat
    question so the caller can RE-RUN it against the live DB through the same
    authorize+execute gate — this cache never returns stored rows as
    authoritative anymore (result_json holds no rows at rest).

    Returns {raw_sql, sql, from_cache: True} where:
      - raw_sql = raw_generated_sql (the RAW pre-row-level-filter SQL to re-run)
      - sql     = generated_sql (the final filtered SQL, kept only for
                  admin display / audit continuity)
    Returns None (treated as a MISS) when there is no entry, it's expired, or
    raw_generated_sql is NULL/empty (a pre-migration row — never served, since
    without the raw SQL there's nothing safe to re-run).
    """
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

    # Pre-migration rows (or any row written without raw SQL) can't be re-run
    # safely, so treat them as a MISS rather than serving stale/replayed data.
    if not entry.raw_generated_sql:
        return None

    return {
        "raw_sql": entry.raw_generated_sql,
        "sql": entry.generated_sql,
        "from_cache": True,
    }


def set_cache(db: Session, connection_id: int, user_id: int, question: str, sql: str, raw_sql: str, summary: str = None):
    """
    Persist a repeat-question cache entry. ALWAYS-FRESH semantics: rows are NOT
    stored at rest — result_json is written empty ({"columns": [], "rows": []})
    and raw_sql (the RAW pre-row-level-filter SQL) is what a future hit re-runs.
    `sql` is the final filtered generated SQL, kept for admin display/audit only.
    """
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
        raw_generated_sql=raw_sql,
        result_json=json.dumps({"columns": [], "rows": []}),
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
