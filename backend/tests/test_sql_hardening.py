"""
Hardening regression tests:
- validator blocks dangerous file/OS/sleep functions a bare SELECT could smuggle
- enforce_row_limit actually CLAMPS instead of trusting/skipping
- find_unknown_tables flags invented (hallucinated) tables
"""
import pytest

from app.sql_validator import (
    validate_select_only, enforce_row_limit, find_unknown_tables,
    SQLValidationError,
)


@pytest.mark.parametrize("sql", [
    "SELECT pg_sleep(10)",
    "SELECT * FROM pg_read_file('/etc/passwd')",
    "SELECT load_file('/etc/passwd')",
    "SELECT benchmark(100000000, md5('x'))",
    "SELECT * FROM generate_series(1, 1000000000)",
    "SELECT * FROM t WHERE x = xp_cmdshell('dir')",
    "SELECT * FROM users INTO OUTFILE '/tmp/x'",
    "COPY users TO '/tmp/x'",
])
def test_dangerous_functions_and_forms_blocked(sql):
    with pytest.raises(SQLValidationError):
        validate_select_only(sql)


def test_plain_select_still_allowed():
    assert validate_select_only("SELECT id, name FROM users WHERE id = 5") == \
        "SELECT id, name FROM users WHERE id = 5"


def test_column_named_like_a_function_is_not_a_false_positive():
    # "sleep_hours" / "file_load" have no word boundary across the underscore.
    validate_select_only("SELECT sleep_hours, file_load FROM records")


def test_row_limit_clamps_oversized_existing_limit():
    out = enforce_row_limit("SELECT * FROM t LIMIT 100000000", 500)
    assert out == "SELECT * FROM t LIMIT 500"


def test_row_limit_keeps_small_existing_limit():
    assert enforce_row_limit("SELECT * FROM t LIMIT 10", 500) == "SELECT * FROM t LIMIT 10"


def test_row_limit_appends_when_absent():
    assert enforce_row_limit("SELECT * FROM t", 500) == "SELECT * FROM t LIMIT 500"


def test_row_limit_not_fooled_by_literal_containing_limit_word():
    # Old substring bug: 'no limit' made it skip adding a cap. Must still cap.
    out = enforce_row_limit("SELECT * FROM t WHERE note = 'no limit here'", 500)
    assert out.endswith("LIMIT 500")


def test_row_limit_mysql_offset_syntax_clamps_count():
    out = enforce_row_limit("SELECT * FROM t LIMIT 20, 100000", 500)
    assert out == "SELECT * FROM t LIMIT 20, 500"


def test_find_unknown_tables_flags_invented_table():
    known = {"users", "orders"}
    assert find_unknown_tables("SELECT * FROM invoices", known) == {"invoices"}


def test_find_unknown_tables_passes_real_tables():
    known = {"users", "orders"}
    assert find_unknown_tables("SELECT * FROM users u JOIN orders o ON u.id = o.user_id", known) == set()


def test_find_unknown_tables_ignores_cte_names():
    known = {"users"}
    sql = "WITH recent AS (SELECT * FROM users) SELECT * FROM recent"
    assert find_unknown_tables(sql, known) == set()


def test_find_unknown_tables_handles_schema_qualifier():
    known = {"users"}
    assert find_unknown_tables("SELECT * FROM public.users", known) == set()
