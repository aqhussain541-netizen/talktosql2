"""Regression guard: SQL Repair must NEVER trigger on a genuine DB-level
permission error — no SQL rewrite fixes an access-control problem."""
from app.main import _looks_like_permission_error


def test_detects_permission_denied():
    assert _looks_like_permission_error("permission denied for table salaries") is True


def test_detects_access_denied():
    assert _looks_like_permission_error("Access denied for user 'readonly'@'%' to database 'hr'") is True


def test_detects_insufficient_privilege():
    assert _looks_like_permission_error("ERROR: insufficient privilege to access relation") is True


def test_case_insensitive():
    assert _looks_like_permission_error("PERMISSION DENIED") is True


def test_genuine_column_typo_not_flagged_as_permission_error():
    # This is the actual repair-eligible case — must NOT be caught here
    assert _looks_like_permission_error("no such column: customername") is False


def test_syntax_error_not_flagged_as_permission_error():
    assert _looks_like_permission_error("syntax error near 'SELCT'") is False
