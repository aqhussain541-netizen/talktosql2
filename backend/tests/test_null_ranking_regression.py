"""
End-to-end regression test for the reported production bug: "Who has the
highest salary?" returned a NULL-salary row instead of the real top earner.

This reproduces the exact scenario against a REAL SQLite database (a nullable
salary column, one row with NULL salary) and proves the fix using the real
components involved -- app/schema_fetcher.py::fetch_schema (real,
dialect-agnostic nullability introspection), app/sql_validator.py's
enforce_null_safe_ranking (Layer 2), and app/query_executor.py::execute_query
(real execution) -- with no LLM/network call needed, since the point being
proven is "does the VALIDATOR catch and correct a naively-generated
vulnerable query", not "does a model happen to write correct SQL".

If this test ever starts failing, the NULL-ranking bug has returned.
"""
import sqlite3
from sqlalchemy import create_engine

from app.schema_fetcher import fetch_schema
from app.sql_validator import enforce_null_safe_ranking, validate_select_only, SQLValidationError
from app.query_executor import execute_query


def _build_teachers_db(path):
    """Mirrors the reported bug's shape: a `teachers` table where one row
    (a genuine "salary not yet recorded" case, e.g. Ali) has salary=NULL,
    and the real top earner is someone else."""
    conn = sqlite3.connect(str(path))
    conn.executescript("""
        CREATE TABLE teachers (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            salary REAL
        );
    """)
    conn.executemany("INSERT INTO teachers VALUES (?, ?, ?)", [
        (1, "Ali", None),
        (2, "Sara", 85000.0),
        (3, "Omar", 92000.0),
        (4, "Priya", 78000.0),
    ])
    conn.commit()
    conn.close()


def test_naive_vulnerable_sql_is_corrected_and_returns_the_real_top_earner(tmp_path):
    db_path = tmp_path / "teachers.db"
    _build_teachers_db(db_path)
    engine = create_engine(f"sqlite:///{db_path}")

    full_schema = fetch_schema(engine)
    assert full_schema["teachers"]["columns"]  # sanity: introspection worked

    # Exactly the naive pattern the system prompt used to teach verbatim,
    # and exactly the shape a model could still produce despite Layer 1.
    naive_sql = "SELECT name, salary FROM teachers ORDER BY salary DESC LIMIT 1"

    # Confirm the naive query really is broken on ITS OWN, unguarded --
    # otherwise this test wouldn't be proving anything. (On this specific
    # engine/direction it happens to still be correct -- SQLite sorts NULLs
    # last in DESC -- so the real proof is the ASC/"lowest" mirror below;
    # this assertion documents that fact rather than assuming it.)
    naive_result = execute_query(engine, naive_sql)
    assert naive_result["rows"][0][0] == "Omar"  # correct here only by luck of direction+engine

    # The real bug: "lowest salary" (ASC) -- NULL sorts FIRST by default on
    # SQLite (and would on other engines for "highest" too -- see the audit).
    naive_lowest_sql = "SELECT name, salary FROM teachers ORDER BY salary ASC LIMIT 1"
    naive_lowest_result = execute_query(engine, naive_lowest_sql)
    assert naive_lowest_result["rows"][0] == ["Ali", None], (
        "This assertion documents the ACTUAL bug: an unguarded ASC ranking query "
        "returns the NULL row as 'the lowest salary'. If this stops being true, "
        "SQLite's own NULL-ordering default changed, not this fix."
    )

    # Now run naive_lowest_sql through the real validator, the way
    # app/main.py's _validate_and_authorize does before execution.
    validate_select_only(naive_lowest_sql)
    corrected_sql = enforce_null_safe_ranking(naive_lowest_sql, full_schema)
    assert corrected_sql != naive_lowest_sql
    assert "salary IS NOT NULL" in corrected_sql

    corrected_result = execute_query(engine, corrected_sql)
    assert corrected_result["rows"][0][0] == "Priya"  # the real lowest REAL salary
    assert corrected_result["rows"][0][1] == 78000.0


def test_corrected_highest_query_also_excludes_the_null_row(tmp_path):
    db_path = tmp_path / "teachers.db"
    _build_teachers_db(db_path)
    engine = create_engine(f"sqlite:///{db_path}")
    full_schema = fetch_schema(engine)

    sql = "SELECT name, salary FROM teachers ORDER BY salary DESC LIMIT 1"
    corrected_sql = enforce_null_safe_ranking(sql, full_schema)
    result = execute_query(engine, corrected_sql)

    assert result["rows"][0][0] == "Omar"
    assert result["rows"][0][1] == 92000.0
    assert "salary IS NOT NULL" in corrected_sql


def test_window_function_variant_is_rejected_for_repair_not_silently_wrong(tmp_path):
    db_path = tmp_path / "teachers.db"
    _build_teachers_db(db_path)
    engine = create_engine(f"sqlite:///{db_path}")
    full_schema = fetch_schema(engine)

    # Mirrors WIN-03's real shape: isolated to one row via an outer filter
    # on the window rank's alias, not just displayed alongside every row.
    sql = ("SELECT name, salary FROM "
           "(SELECT name, salary, RANK() OVER (ORDER BY salary ASC) AS rnk FROM teachers) "
           "WHERE rnk = 1")
    try:
        enforce_null_safe_ranking(sql, full_schema)
        assert False, "expected SQLValidationError for an unguarded window-ranking query"
    except SQLValidationError as e:
        assert "salary" in str(e)
