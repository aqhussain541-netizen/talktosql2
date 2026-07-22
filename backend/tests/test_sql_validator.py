"""Tests for app/sql_validator.py — the last line of defense before any SQL
touches the customer's real database. These are the highest-stakes tests in
this suite: a regression here means a customer's DB could be modified or dropped."""
import pytest
from app.sql_validator import (
    validate_select_only, SQLValidationError, enforce_row_limit,
    check_no_blocked_tables, contains_aggregate, has_where_clause,
)


def test_allows_simple_select():
    assert validate_select_only("SELECT * FROM claims") == "SELECT * FROM claims"


def test_blocks_insert():
    with pytest.raises(SQLValidationError):
        validate_select_only("INSERT INTO claims (id) VALUES (1)")


def test_blocks_update():
    with pytest.raises(SQLValidationError):
        validate_select_only("UPDATE claims SET amount = 0")


def test_blocks_delete():
    with pytest.raises(SQLValidationError):
        validate_select_only("DELETE FROM claims")


def test_blocks_drop():
    with pytest.raises(SQLValidationError):
        validate_select_only("DROP TABLE claims")


def test_blocks_multiple_statements():
    with pytest.raises(SQLValidationError):
        validate_select_only("SELECT * FROM claims; DROP TABLE claims;")


def test_blocks_empty_sql():
    with pytest.raises(SQLValidationError):
        validate_select_only("   ")


# --- REPLACE: dual-use keyword — a write statement (SQLite/MySQL "REPLACE
# INTO") vs. an ordinary read-only string function (REPLACE(col, from, to)).
# Regression for a real false positive found via live testing: a legitimately
# generated SELECT that cleans up messy currency-formatted text
# (CAST(REPLACE(col, '$', '') AS REAL)) was rejected outright, discarding a
# correct answer with no way for the LLM to ever produce a working query for
# that case. "INTO" is already separately blocked, so it alone stops the one
# genuine write form ("REPLACE INTO ...") with no loss of coverage.

def test_allows_replace_string_function_in_select():
    sql = "SELECT SUM(CAST(REPLACE(price_text, '$', '') AS REAL)) FROM products"
    assert validate_select_only(sql) == sql


def test_still_blocks_replace_into_via_the_into_keyword():
    with pytest.raises(SQLValidationError):
        validate_select_only("REPLACE INTO claims (id, amount) VALUES (1, 0)")


def test_check_no_blocked_tables_raises_on_blocked_table():
    with pytest.raises(SQLValidationError):
        check_no_blocked_tables("SELECT * FROM salaries", blocked_tables={"salaries"})


def test_check_no_blocked_tables_allows_non_blocked_table():
    check_no_blocked_tables("SELECT * FROM claims", blocked_tables={"salaries"})  # should not raise


def test_enforce_row_limit_adds_limit_when_missing():
    result = enforce_row_limit("SELECT * FROM claims", max_rows=500)
    assert "LIMIT 500" in result.upper()


def test_enforce_row_limit_respects_existing_limit():
    result = enforce_row_limit("SELECT * FROM claims LIMIT 10", max_rows=500)
    assert result == "SELECT * FROM claims LIMIT 10"


def test_contains_aggregate_detects_sum():
    assert contains_aggregate("SELECT SUM(amount) FROM claims") is True


def test_contains_aggregate_detects_group_by():
    assert contains_aggregate("SELECT provider_id, COUNT(*) FROM claims GROUP BY provider_id") is True


def test_contains_aggregate_false_for_plain_select():
    assert contains_aggregate("SELECT amount FROM claims WHERE id = 1") is False


def test_has_where_clause_true():
    assert has_where_clause("SELECT * FROM claims WHERE id = 1") is True


def test_has_where_clause_false_for_bulk_query():
    assert has_where_clause("SELECT * FROM claims") is False


# --- Blocked-column gate (_enforce_blocked_columns) ---
# Regression pins for the comma/implicit-join bypass: the gate must scan the
# WHOLE SQL for a blocked table (like check_no_blocked_tables), not just the
# identifier right after FROM/JOIN, or a comma join smuggles blocked columns.

from app.sql_validator import _enforce_blocked_columns

_BLOCKED = {"employees": ["salary"]}


def test_blocked_column_named_directly_is_rejected():
    with pytest.raises(SQLValidationError):
        _enforce_blocked_columns("SELECT e.salary FROM employees e", _BLOCKED)


def test_blocked_column_via_explicit_join_is_rejected():
    with pytest.raises(SQLValidationError):
        _enforce_blocked_columns(
            "SELECT o.id, e.salary FROM orders o JOIN employees e ON o.emp_id=e.id", _BLOCKED)


def test_blocked_column_via_comma_join_is_rejected():
    # The bypass the reviewer found: employees is comma-joined, not first-after-FROM.
    with pytest.raises(SQLValidationError):
        _enforce_blocked_columns(
            "SELECT e.salary FROM orders o, employees e WHERE o.emp_id=e.id", _BLOCKED)


def test_star_over_comma_joined_blocked_table_is_rejected():
    # SELECT * on a query that reads a blocked-column table (via comma join) must reject.
    with pytest.raises(SQLValidationError):
        _enforce_blocked_columns(
            "SELECT * FROM orders o, employees e WHERE o.emp_id=e.id", _BLOCKED)


def test_alias_star_over_comma_joined_blocked_table_is_rejected():
    with pytest.raises(SQLValidationError):
        _enforce_blocked_columns("SELECT e.* FROM orders o, employees e", _BLOCKED)


def test_blocked_column_in_aggregate_is_rejected():
    with pytest.raises(SQLValidationError):
        _enforce_blocked_columns("SELECT SUM(salary) FROM employees", _BLOCKED)


def test_no_blocked_rules_is_noop():
    # No configured blocks -> never rejects, even a star.
    _enforce_blocked_columns("SELECT * FROM orders o, employees e", {})


def test_star_on_unblocked_table_is_allowed():
    # A star that touches NO blocked-column table must NOT be over-rejected.
    _enforce_blocked_columns("SELECT * FROM orders", _BLOCKED)


def test_query_not_touching_blocked_table_is_allowed():
    _enforce_blocked_columns("SELECT id, name FROM orders WHERE id = 1", _BLOCKED)
