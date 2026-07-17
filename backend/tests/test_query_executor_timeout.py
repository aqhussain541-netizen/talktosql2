"""
Regression test for a critical bug: execute_query used to run the worker
thread inside a `with ThreadPoolExecutor() as pool:` block, so raising
QueryTimeoutError still blocked on pool.shutdown(wait=True) until the real
(slow) query finished — the advertised hard timeout never actually cut the
caller off early for any dialect relying on the wall-clock fallback
(SQLite, MSSQL). Must return at ~hard_cap, not at the real query's duration.
"""
import time
from unittest.mock import patch

from app import query_executor
from app.config import settings


def test_execute_query_returns_at_hard_cap_not_at_real_query_duration():
    real_duration = settings.QUERY_HARD_TIMEOUT_SECONDS + 8

    def slow_run_query(engine, sql, timeout_seconds):
        time.sleep(real_duration)
        return {"columns": [], "rows": [], "row_count": 0}

    with patch.object(query_executor, "_run_query", slow_run_query):
        start = time.time()
        try:
            query_executor.execute_query(engine=None, sql="SELECT 1", timeout_seconds=1)
            assert False, "expected QueryTimeoutError"
        except query_executor.QueryTimeoutError:
            elapsed = time.time() - start

    # Must return close to the hard cap, nowhere near the real query's
    # duration — a generous margin (hard_cap + 3s) still catches the old
    # wait=True bug (which would take ~real_duration, i.e. hard_cap + 8s).
    assert elapsed < settings.QUERY_HARD_TIMEOUT_SECONDS + 3, (
        f"execute_query took {elapsed:.1f}s to return — should cut off at "
        f"~{settings.QUERY_HARD_TIMEOUT_SECONDS}s, not wait for the real "
        f"{real_duration}s query"
    )
