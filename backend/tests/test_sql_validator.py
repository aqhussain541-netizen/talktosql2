"""Tests for app/sql_validator.py — the last line of defense before any SQL
touches the customer's real database. These are the highest-stakes tests in
this suite: a regression here means a customer's DB could be modified or dropped."""
import pytest
from app.sql_validator import (
    validate_select_only, SQLValidationError, enforce_row_limit,
    check_no_blocked_tables, contains_aggregate, has_where_clause,
    enforce_null_safe_ranking,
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


# --------------------------------------------------------------------------
# enforce_null_safe_ranking — Layer 2 of the NULL-ranking defense-in-depth
# fix (Layer 1 is the prompt rule in app/sql_generator.py). Reproduces the
# real production bug ("Who has the highest salary?" -> a NULL-salary row)
# and proves the general fix: a ranking query that orders by a nullable
# column with a row cap (LIMIT/TOP/FETCH FIRST) gets an explicit
# `IS NOT NULL` guard injected; a RANK/DENSE_RANK/ROW_NUMBER window, or a
# shape too complex to safely rewrite as text, is rejected instead so it
# routes to SQL Repair (see app/main.py's _validate_and_authorize).
# --------------------------------------------------------------------------

_NULLABLE_SALARY_SCHEMA = {
    "employees": {
        "columns": [
            {"name": "id", "type": "INTEGER", "nullable": False},
            {"name": "name", "type": "TEXT", "nullable": False},
            {"name": "salary", "type": "REAL", "nullable": True},
            {"name": "department_id", "type": "INTEGER", "nullable": False},
        ],
        "foreign_keys": [], "primary_key": ["id"],
    },
}

_NOT_NULL_SALARY_SCHEMA = {
    "employees": {
        "columns": [
            {"name": "id", "type": "INTEGER", "nullable": False},
            {"name": "salary", "type": "REAL", "nullable": False},
        ],
        "foreign_keys": [], "primary_key": ["id"],
    },
}


def test_reproduces_reported_bug_shape_and_fixes_it():
    # The exact reported bug: "Who has the highest salary?" -> a NULL row.
    sql = "SELECT name, salary FROM employees ORDER BY salary DESC LIMIT 1"
    fixed = enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA)
    assert "salary IS NOT NULL" in fixed
    assert fixed.index("WHERE") < fixed.index("ORDER BY")


def test_fixes_the_ascending_mirror_image_too():
    # "Lowest salary" -- the ASC direction is exactly as vulnerable as DESC
    # (just on different databases) -- the fix must not be direction-specific.
    sql = "SELECT name, salary FROM employees ORDER BY salary ASC LIMIT 1"
    fixed = enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA)
    assert "salary IS NOT NULL" in fixed


def test_no_explicit_direction_still_fixed():
    # ORDER BY with no ASC/DESC (SQL default ASC) is just as vulnerable.
    sql = "SELECT name, salary FROM employees ORDER BY salary LIMIT 1"
    fixed = enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA)
    assert "salary IS NOT NULL" in fixed


def test_rewrite_extends_existing_where_clause():
    sql = "SELECT name, salary FROM employees WHERE department_id = 2 ORDER BY salary DESC LIMIT 1"
    fixed = enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA)
    assert "department_id = 2 AND salary IS NOT NULL" in fixed
    assert fixed.count("WHERE") == 1


def test_top_n_syntax_is_rewritten():
    sql = "SELECT TOP 1 name, salary FROM employees ORDER BY salary DESC"
    fixed = enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA)
    assert "salary IS NOT NULL" in fixed


def test_fetch_first_syntax_is_rewritten():
    sql = "SELECT name, salary FROM employees ORDER BY salary DESC OFFSET 0 ROWS FETCH FIRST 1 ROWS ONLY"
    fixed = enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA)
    assert "salary IS NOT NULL" in fixed


def test_qualified_column_name_is_detected():
    sql = "SELECT e.name, e.salary FROM employees e ORDER BY e.salary DESC LIMIT 1"
    fixed = enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA)
    assert "salary IS NOT NULL" in fixed


def test_case_insensitive_detection():
    sql = "select name, salary from employees order by Salary desc limit 1"
    fixed = enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA)
    assert "IS NOT NULL" in fixed.upper()


def test_already_guarded_query_is_left_unchanged():
    sql = "SELECT name, salary FROM employees WHERE salary IS NOT NULL ORDER BY salary DESC LIMIT 1"
    assert enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA) == sql


def test_not_null_column_is_left_unchanged():
    # Schema says salary can NEVER be NULL -- nothing to guard against.
    sql = "SELECT name, salary FROM employees ORDER BY salary DESC LIMIT 1"
    assert enforce_null_safe_ranking(sql, _NOT_NULL_SALARY_SCHEMA) == sql


def test_unresolvable_column_is_left_unchanged():
    # A computed alias/expression, not a real schema column -- no false positive.
    sql = "SELECT name, (salary * 1.1) AS projected FROM employees ORDER BY projected DESC LIMIT 1"
    assert enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA) == sql


def test_no_row_cap_at_all_is_left_unchanged():
    # A full listing ("show employees by salary") is not "isolate the top row"
    # -- adding a guard here would silently drop legitimate NULL-salary rows
    # from what's meant to be a complete listing.
    sql = "SELECT name, salary FROM employees ORDER BY salary DESC"
    assert enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA) == sql


def test_plain_max_aggregate_is_left_unchanged():
    # MAX()/MIN() already ignore NULLs per the SQL standard -- not this pattern.
    sql = "SELECT MAX(salary) FROM employees"
    assert enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA) == sql


def test_empty_schema_is_noop():
    sql = "SELECT name, salary FROM employees ORDER BY salary DESC LIMIT 1"
    assert enforce_null_safe_ranking(sql, {}) == sql


def test_no_nullable_columns_anywhere_is_noop():
    schema = {"employees": {"columns": [{"name": "id", "type": "INTEGER", "nullable": False}],
                             "foreign_keys": [], "primary_key": ["id"]}}
    sql = "SELECT id FROM employees ORDER BY id DESC LIMIT 1"
    assert enforce_null_safe_ranking(sql, schema) == sql


def test_rank_window_isolated_to_one_row_is_rejected():
    # Exactly WIN-03's real shape: "the employee with the highest salary
    # per department, via a ranking window function" -- isolates one row
    # per partition through an outer `WHERE rnk = 1`.
    sql = ("SELECT name, department_id, salary FROM "
           "(SELECT name, department_id, salary, RANK() OVER (PARTITION BY department_id ORDER BY salary DESC) AS rnk "
           "FROM employees) WHERE rnk = 1")
    with pytest.raises(SQLValidationError):
        enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA)


def test_dense_rank_window_isolated_to_one_row_is_rejected():
    sql = ("SELECT name, salary FROM "
           "(SELECT name, salary, DENSE_RANK() OVER (ORDER BY salary DESC) AS rnk FROM employees) "
           "WHERE rnk = 1")
    with pytest.raises(SQLValidationError):
        enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA)


def test_row_number_window_isolated_to_one_row_is_rejected():
    sql = ("SELECT name, salary FROM "
           "(SELECT name, salary, ROW_NUMBER() OVER (ORDER BY salary DESC) AS rn FROM employees) "
           "WHERE rn = 1")
    with pytest.raises(SQLValidationError):
        enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA)


def test_window_function_error_message_names_the_column():
    sql = ("SELECT name, salary FROM "
           "(SELECT name, salary, RANK() OVER (ORDER BY salary DESC) AS rnk FROM employees) "
           "WHERE rnk = 1")
    with pytest.raises(SQLValidationError, match="salary"):
        enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA)


def test_window_function_already_guarded_is_not_rejected():
    sql = ("SELECT name, salary FROM "
           "(SELECT name, salary, RANK() OVER (ORDER BY salary DESC) AS rnk FROM employees "
           "WHERE salary IS NOT NULL) WHERE rnk = 1")
    # Should not raise -- NULLs are already excluded before ranking.
    result = enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA)
    assert result == sql


def test_window_function_ordered_by_non_nullable_column_is_not_rejected():
    sql = "SELECT id FROM (SELECT id, RANK() OVER (ORDER BY id DESC) AS rnk FROM employees) WHERE rnk = 1"
    result = enforce_null_safe_ranking(sql, _NOT_NULL_SALARY_SCHEMA)
    assert result == sql


def test_full_listing_window_rank_is_not_rejected():
    # "Rank employees by salary within their department" (WIN-01's real
    # shape) -- every row is returned WITH its rank as an extra column, not
    # isolated down to one "the answer" row. A NULL salary is right there,
    # visible, in that same row -- not the hidden-answer bug class, so this
    # must NOT be rejected even though salary is nullable and unguarded.
    sql = "SELECT name, department_id, salary, RANK() OVER (PARTITION BY department_id ORDER BY salary DESC) AS rnk FROM employees"
    result = enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA)
    assert result == sql


def test_full_listing_row_number_is_not_rejected():
    sql = "SELECT customer_id, order_date, ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY order_date) AS seq FROM orders"
    schema = {"orders": {"columns": [{"name": "order_date", "type": "TEXT", "nullable": True}],
                         "foreign_keys": [], "primary_key": []}}
    result = enforce_null_safe_ranking(sql, schema)
    assert result == sql


def test_window_rank_isolated_via_top_n_style_filter_is_rejected():
    # `<= N` (not just `= 1`) also isolates specific top positions, e.g.
    # "top 3 by salary via a ranking window function".
    sql = ("SELECT name, salary FROM "
           "(SELECT name, salary, RANK() OVER (ORDER BY salary DESC) AS rnk FROM employees) "
           "WHERE rnk <= 3")
    with pytest.raises(SQLValidationError):
        enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA)


def test_group_by_with_nullable_order_column_and_limit_is_rejected():
    # GROUP BY/HAVING queries' ORDER BY key is often an aggregate expression,
    # not a bare nullable column -- too structurally complex to safely
    # auto-rewrite as plain text, so this is rejected rather than guessed at.
    sql = ("SELECT department_id, salary FROM employees "
           "GROUP BY department_id ORDER BY salary DESC LIMIT 1")
    with pytest.raises(SQLValidationError):
        enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA)


def test_multiple_order_by_clauses_with_nullable_column_is_rejected():
    # The FIRST (leftmost) ORDER BY is the nullable-column one -- a second
    # ORDER BY elsewhere in the text makes this too ambiguous to safely
    # splice a WHERE into via plain text.
    sql = ("SELECT name, salary FROM "
           "(SELECT name, salary FROM employees ORDER BY salary DESC) sub "
           "ORDER BY name LIMIT 1")
    with pytest.raises(SQLValidationError):
        enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA)


def test_reject_error_message_explains_the_fix():
    sql = ("SELECT department_id, salary FROM employees "
           "GROUP BY department_id ORDER BY salary DESC LIMIT 1")
    with pytest.raises(SQLValidationError, match="IS NOT NULL"):
        enforce_null_safe_ranking(sql, _NULLABLE_SALARY_SCHEMA)
