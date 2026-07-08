"""Tests for app/sql_cost_estimator.py — pre-execution risk detection."""
from app.sql_cost_estimator import estimate_risk


def test_missing_where_on_huge_table_flagged_high_risk():
    # Exact scenario from the user's message: SELECT * on a 5-billion-row table
    sql = "SELECT * FROM transactions LIMIT 500"
    result = estimate_risk(sql, known_tables=["transactions"], row_counts={"transactions": 5_200_000_000})
    assert result["risk"] == "high"
    assert any("transactions" in w for w in result["warnings"])


def test_missing_where_on_small_table_not_flagged():
    sql = "SELECT * FROM settings"
    result = estimate_risk(sql, known_tables=["settings"], row_counts={"settings": 12})
    assert result["risk"] != "high"


def test_where_clause_present_is_not_flagged_even_on_huge_table():
    sql = "SELECT * FROM transactions WHERE customer_id = 42"
    result = estimate_risk(sql, known_tables=["transactions"], row_counts={"transactions": 5_200_000_000})
    assert result["risk"] != "high"


def test_unknown_row_counts_does_not_false_positive_on_size():
    # No row_counts data available (e.g. MSSQL/SQLite) — should NOT guess/flag on size,
    # only on join-shape issues.
    sql = "SELECT * FROM transactions"
    result = estimate_risk(sql, known_tables=["transactions"], row_counts={})
    assert result["risk"] != "high"


def test_comma_join_without_where_flagged_as_cartesian_risk():
    sql = "SELECT * FROM orders, customers"
    result = estimate_risk(sql, known_tables=["orders", "customers"], row_counts={})
    assert result["risk"] == "high"
    assert any("cartesian" in w.lower() for w in result["warnings"])


def test_join_without_on_clause_flagged():
    sql = "SELECT * FROM orders JOIN customers"
    result = estimate_risk(sql, known_tables=["orders", "customers"], row_counts={})
    assert result["risk"] == "high"


def test_proper_join_with_on_clause_not_flagged():
    sql = "SELECT * FROM orders JOIN customers ON orders.customer_id = customers.id WHERE customers.id = 1"
    result = estimate_risk(sql, known_tables=["orders", "customers"], row_counts={})
    assert result["risk"] != "high"
