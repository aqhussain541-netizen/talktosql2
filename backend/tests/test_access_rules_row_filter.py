"""
Regression tests for a reliability bug in row-level filtering: the naive
"is this column already in the SELECT list" text-presence check used to
wrongly assume an ALIASED identity column (e.g. "SELECT e.email AS
contact_email FROM employees e") already survives into the outer wrapping
query under its real name — it doesn't, the outer column is named
`contact_email`, not `email` — so the injected WHERE clause referenced a
column that doesn't exist, and every restricted user got a DB error instead
of correctly narrowed rows. _ensure_column_in_select now always injects its
own controlled alias instead of trying to detect/reuse the LLM's own
(possibly-aliased) reference.
"""
import random

from app.access_rules import apply_row_level_filters
from app.models import AccessRule, User, UserIdentityMap


def _setup_identity_mapping(db_session, table_name="employees", match_column="email", match_value="fatima@company.sa"):
    user = User(email=f"rowfilter_{random.randint(100000, 999999)}@example.com", name="Row Filter User", password_hash="unused")
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    mapping = UserIdentityMap(
        user_id=user.id, connection_id=1, table_name=table_name,
        match_column=match_column, match_value=match_value,
    )
    db_session.add(mapping)
    db_session.commit()

    rule = AccessRule(connection_id=1, table_name=table_name, column_name="*", rule_type="own_row", applies_to_group="user")
    return user, rule


def test_row_filter_works_on_plain_unaliased_query(db_session):
    user, rule = _setup_identity_mapping(db_session)
    sql = "SELECT email, name FROM employees"
    result = apply_row_level_filters(sql, [rule], db_session, user.id, connection_id=1)
    assert "__row_filter_0" in result
    assert "fatima@company.sa" in result.lower() or "fatima@company.sa" in result


def test_row_filter_works_when_identity_column_is_aliased(db_session):
    """The actual regression case: the identity column appears in the SELECT
    list only under a different alias — the old code would filter on the
    raw column name, which doesn't exist in the wrapped result set."""
    user, rule = _setup_identity_mapping(db_session)
    sql = "SELECT e.email AS contact_email, e.name FROM employees e"
    result = apply_row_level_filters(sql, [rule], db_session, user.id, connection_id=1)

    # Must filter on our own guaranteed alias, never on the bare "email"
    # column (which the outer wrapped query would not have — that's exactly
    # the bug: the old code produced `WHERE LOWER(email) = ...` here).
    assert "__row_filter_0" in result
    assert "WHERE LOWER(email)" not in result
    assert "WHERE LOWER(TRIM(email))" not in result
    # The original aliased select is preserved, plus our own injected column.
    assert "AS contact_email" in result
    assert "employees.email AS __row_filter_0" in result


def test_row_filter_select_star_uses_real_column_name_directly(db_session):
    user, rule = _setup_identity_mapping(db_session)
    sql = "SELECT * FROM employees"
    result = apply_row_level_filters(sql, [rule], db_session, user.id, connection_id=1)
    # SELECT * genuinely exposes the real column name in the outer query —
    # no injected alias needed or added.
    assert "__row_filter_0" not in result
    assert "WHERE LOWER(TRIM(email))" in result


# --- Whitespace tolerance: identity match must not be defeated by stray
# leading/trailing spaces in either the stored column value or the admin-
# configured match_value — a common real-world data-entry artifact. Fails
# safe either way if unhandled (denies access rather than leaking another
# user's rows), but should not need an admin to notice and manually clean
# the data just for a legitimate user to see their own rows.

def test_row_filter_condition_trims_both_sides_on_wrapped_query(db_session):
    user, rule = _setup_identity_mapping(db_session, match_value=" fatima@company.sa ")
    sql = "SELECT email, name FROM employees"
    result = apply_row_level_filters(sql, [rule], db_session, user.id, connection_id=1)
    assert "LOWER(TRIM(__row_filter_0)) = LOWER(TRIM(' fatima@company.sa '))" in result


def test_row_filter_condition_trims_both_sides_on_scalar_aggregate(db_session):
    user, rule = _setup_identity_mapping(db_session, match_value=" fatima@company.sa ")
    sql = "SELECT SUM(salary) FROM employees"
    result = apply_row_level_filters(sql, [rule], db_session, user.id, connection_id=1)
    assert "LOWER(TRIM(employees.email)) = LOWER(TRIM(' fatima@company.sa '))" in result
