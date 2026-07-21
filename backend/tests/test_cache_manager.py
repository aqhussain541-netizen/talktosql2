"""
Regression tests for a growth bug: query_cache rows were never deleted once
expired — only checked-and-ignored at read time — so the table grew forever
with real usage, with the only cleanup path being an admin manually clicking
"Clear cache". Both get_cached (on a stale hit) and set_cache (opportunistic
sweep on every real write) must now actually delete expired rows.

Plus ALWAYS-FRESH cache semantics: set_cache stores the RAW SQL (not rows) and
get_cached returns {raw_sql, sql, from_cache} for re-running, never stored rows.
"""
import datetime

from app.cache_manager import get_cached, set_cache
from app.models import QueryCache
from app.config import settings


def test_get_cached_deletes_expired_row_instead_of_just_ignoring_it(db_session):
    set_cache(db_session, connection_id=1, user_id=1, question="how many rows",
              sql="SELECT 1", raw_sql="SELECT 1")
    entry = db_session.query(QueryCache).filter(QueryCache.question_text == "how many rows").first()
    assert entry is not None

    # Force it to look expired.
    entry.created_at = datetime.datetime.utcnow() - datetime.timedelta(minutes=settings.CACHE_TTL_MINUTES + 5)
    db_session.commit()

    result = get_cached(db_session, connection_id=1, user_id=1, question="how many rows")
    assert result is None

    still_there = db_session.query(QueryCache).filter(QueryCache.id == entry.id).first()
    assert still_there is None, "expired cache row should have been deleted, not just ignored"


def test_set_cache_sweeps_other_expired_rows_for_the_same_connection(db_session):
    set_cache(db_session, connection_id=2, user_id=1, question="old question",
              sql="SELECT 1", raw_sql="SELECT 1")
    old_entry = db_session.query(QueryCache).filter(QueryCache.question_text == "old question").first()
    old_entry.created_at = datetime.datetime.utcnow() - datetime.timedelta(minutes=settings.CACHE_TTL_MINUTES + 5)
    db_session.commit()

    # A totally different (uncached) question being cached should sweep the
    # stale row above as a side effect, not just add itself.
    set_cache(db_session, connection_id=2, user_id=1, question="new question",
              sql="SELECT 2", raw_sql="SELECT 2")

    remaining = db_session.query(QueryCache).filter(QueryCache.connection_id == 2).all()
    texts = {r.question_text for r in remaining}
    assert "old question" not in texts
    assert "new question" in texts


def test_set_cache_stores_and_get_cached_returns_raw_sql(db_session):
    """Round-trip: the RAW sql is stored and handed back for re-running; the
    final filtered sql is preserved separately for admin display/audit."""
    set_cache(db_session, connection_id=3, user_id=7, question="show sales",
              sql="SELECT * FROM sales WHERE org = 1", raw_sql="SELECT * FROM sales")

    cached = get_cached(db_session, connection_id=3, user_id=7, question="show sales")
    assert cached is not None
    assert cached["raw_sql"] == "SELECT * FROM sales"
    assert cached["sql"] == "SELECT * FROM sales WHERE org = 1"
    assert cached["from_cache"] is True


def test_get_cached_returns_none_when_raw_sql_missing(db_session):
    """A pre-migration row (raw_generated_sql NULL) must be treated as a MISS —
    without the raw SQL there's nothing safe to re-run, so it's never served."""
    entry = QueryCache(
        connection_id=4, question_hash="", question_text="legacy q",
        generated_sql="SELECT 1", raw_generated_sql=None,
        result_json='{"columns": [], "rows": []}',
    )
    # Recompute the hash the way the module does so the lookup finds it.
    from app.cache_manager import _hash_question
    entry.question_hash = _hash_question(4, 9, "legacy q")
    db_session.add(entry)
    db_session.commit()

    assert get_cached(db_session, connection_id=4, user_id=9, question="legacy q") is None


def test_get_cached_does_not_return_stored_rows(db_session):
    """Rows are no longer kept at rest, and get_cached never returns a rows key —
    the caller must re-run the SQL to get fresh, re-authorized rows."""
    set_cache(db_session, connection_id=5, user_id=2, question="rowcheck",
              sql="SELECT 1", raw_sql="SELECT 1")

    # result_json is written empty — no rows persisted.
    import json
    entry = db_session.query(QueryCache).filter(QueryCache.question_text == "rowcheck").first()
    assert json.loads(entry.result_json) == {"columns": [], "rows": []}

    cached = get_cached(db_session, connection_id=5, user_id=2, question="rowcheck")
    assert "rows" not in cached
    assert "columns" not in cached
