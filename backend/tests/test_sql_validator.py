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
