"""
Regression tests for a growth bug: query_cache rows were never deleted once
expired — only checked-and-ignored at read time — so the table grew forever
with real usage, with the only cleanup path being an admin manually clicking
"Clear cache". Both get_cached (on a stale hit) and set_cache (opportunistic
sweep on every real write) must now actually delete expired rows.
"""
import datetime

from app.cache_manager import get_cached, set_cache
from app.models import QueryCache
from app.config import settings


def test_get_cached_deletes_expired_row_instead_of_just_ignoring_it(db_session):
    set_cache(db_session, connection_id=1, user_id=1, question="how many rows",
              sql="SELECT 1", columns=["n"], rows=[[1]])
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
              sql="SELECT 1", columns=["n"], rows=[[1]])
    old_entry = db_session.query(QueryCache).filter(QueryCache.question_text == "old question").first()
    old_entry.created_at = datetime.datetime.utcnow() - datetime.timedelta(minutes=settings.CACHE_TTL_MINUTES + 5)
    db_session.commit()

    # A totally different (uncached) question being cached should sweep the
    # stale row above as a side effect, not just add itself.
    set_cache(db_session, connection_id=2, user_id=1, question="new question",
              sql="SELECT 2", columns=["n"], rows=[[2]])

    remaining = db_session.query(QueryCache).filter(QueryCache.connection_id == 2).all()
    texts = {r.question_text for r in remaining}
    assert "old question" not in texts
    assert "new question" in texts
