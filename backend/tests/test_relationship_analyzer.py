"""Tests for app/relationship_analyzer.py — naming-convention join detection."""
from app.relationship_analyzer import analyze_relationships


def _schema(**tables):
    return {name: {"columns": [{"name": c, "type": "TEXT"} for c in cols], "foreign_keys": []}
            for name, cols in tables.items()}


def test_detects_simple_fk_style_column():
    schema = _schema(
        claims=["id", "patient_id", "amount"],
        patients=["id", "name"],
    )
    results = analyze_relationships(schema)
    assert any(r["from_table"] == "claims" and r["from_column"] == "patient_id"
               and r["to_table"] == "patients" and r["to_column"] == "id" for r in results)


def test_does_not_suggest_for_unrelated_column():
    schema = _schema(
        claims=["id", "patient_id", "amount"],
        patients=["id", "name"],
        departments=["id", "label"],
    )
    results = analyze_relationships(schema)
    # no "department_id" column exists anywhere, so departments should never appear as a target
    assert not any(r["to_table"] == "departments" for r in results)


def test_skips_columns_already_declared_as_real_fk():
    schema = {
        "claims": {"columns": [{"name": "id", "type": "INT"}, {"name": "patient_id", "type": "INT"}],
                   "foreign_keys": [{"column": "patient_id", "references": "patients.id"}]},
        "patients": {"columns": [{"name": "id", "type": "INT"}], "foreign_keys": []},
    }
    results = analyze_relationships(schema)
    # already a declared FK — analyzer shouldn't re-suggest it as a NEW candidate
    assert not any(r["from_column"] == "patient_id" for r in results)


def test_no_suggestions_when_no_id_column_on_target_table():
    # target table exists but has no "id" column — analyzer should safely skip
    # rather than guess the wrong PK column
    schema = _schema(
        claims=["id", "patient_id"],
        patients=["patient_number", "name"],  # no "id" column
    )
    results = analyze_relationships(schema)
    assert results == []


def test_empty_schema_returns_no_suggestions():
    assert analyze_relationships({}) == []


# --- Pattern B: matches a target table's REAL primary key, not just "_id" ---
# Regression for a real gap found via live testing: a messy real-world schema
# had "orders.product_sku" referring to "products.sku" — Pattern A alone (which
# only recognizes "_id" suffixed columns) found zero candidates for this,
# meaning the LLM never got a relationship hint for a completely legitimate
# foreign key, just because it doesn't follow the "_id" convention.

def _schema_with_pk(**tables):
    """Like _schema() but each table's spec is (columns, primary_key_list)."""
    return {
        name: {
            "columns": [{"name": c, "type": "TEXT"} for c in cols],
            "foreign_keys": [],
            "primary_key": pk,
        }
        for name, (cols, pk) in tables.items()
    }


def test_detects_fk_naming_non_id_primary_key():
    schema = _schema_with_pk(
        orders=(["order_id", "product_sku", "amt"], ["order_id"]),
        products=(["sku", "product_name"], ["sku"]),
    )
    results = analyze_relationships(schema)
    assert any(r["from_table"] == "orders" and r["from_column"] == "product_sku"
               and r["to_table"] == "products" and r["to_column"] == "sku" for r in results)


def test_pattern_a_still_wins_for_id_named_targets_with_real_pk_metadata():
    # A table WITH real primary_key metadata that happens to be "id" must still
    # be found via Pattern A exactly as before — no regression from preferring
    # real PK data in _primary_key_column.
    schema = _schema_with_pk(
        claims=(["id", "patient_id", "amount"], ["id"]),
        patients=(["id", "name"], ["id"]),
    )
    results = analyze_relationships(schema)
    assert any(r["from_table"] == "claims" and r["from_column"] == "patient_id"
               and r["to_table"] == "patients" and r["to_column"] == "id" for r in results)


def test_pattern_b_does_not_fire_without_real_pk_metadata():
    # A schema dict with no "primary_key" key at all (e.g. a stale cached
    # schema from before this field existed) must not gain any new Pattern-B
    # suggestions — behavior is unchanged from before this feature existed.
    schema = _schema(
        orders=["order_id", "product_sku", "amt"],
        products=["sku", "product_name"],
    )
    results = analyze_relationships(schema)
    assert not any(r["to_table"] == "products" for r in results)


def test_pattern_b_does_not_double_suggest_with_pattern_a():
    # A column ending in "_id" is handled by Pattern A only, even if the
    # target's real PK also happens to be named "id" — Pattern B explicitly
    # skips "id"-named PKs so the two never produce duplicate suggestions.
    schema = _schema_with_pk(
        claims=(["id", "patient_id"], ["id"]),
        patients=(["id", "name"], ["id"]),
    )
    results = analyze_relationships(schema)
    matches = [r for r in results if r["from_column"] == "patient_id" and r["to_table"] == "patients"]
    assert len(matches) == 1


# --- Pattern A abbreviation fallback: "cust_id" -> "Customers" ---
# Regression for a real gap found via live testing: "cust_id" doesn't
# singularize/pluralize to "customers" (it's a truncated abbreviation of
# "customer", not a plural form), so the exact singular/plural check alone
# found zero candidates for an extremely common real-world naming style
# (cust_id, emp_id, dept_id), even though the target table is unambiguous.

def test_detects_abbreviated_id_column():
    schema = _schema_with_pk(
        orders=(["order_id", "cust_id", "amt"], ["order_id"]),
        Customers=(["CustID", "Full_Name"], ["CustID"]),
    )
    results = analyze_relationships(schema)
    assert any(r["from_table"] == "orders" and r["from_column"] == "cust_id"
               and r["to_table"] == "Customers" for r in results)


def test_abbreviated_id_column_gets_medium_confidence():
    schema = _schema_with_pk(
        orders=(["order_id", "cust_id", "amt"], ["order_id"]),
        Customers=(["CustID", "Full_Name"], ["CustID"]),
    )
    results = analyze_relationships(schema)
    match = next(r for r in results if r["from_column"] == "cust_id")
    assert match["confidence"] == "medium"


def test_abbreviation_fallback_skipped_when_ambiguous():
    # Two tables' names start with the same prefix — safer to suggest nothing
    # than to guess which one "cust_id" meant.
    schema = _schema_with_pk(
        orders=(["order_id", "cust_id", "amt"], ["order_id"]),
        Customs=(["id", "duty_rate"], ["id"]),
        Customers=(["CustID", "Full_Name"], ["CustID"]),
    )
    results = analyze_relationships(schema)
    assert not any(r["from_column"] == "cust_id" for r in results)


def test_abbreviation_fallback_requires_minimum_base_length():
    # A 2-character base is too short to safely prefix-match — avoids noisy
    # false positives on short, generic column names.
    schema = _schema_with_pk(
        orders=(["order_id", "ct_id", "amt"], ["order_id"]),
        Customers=(["CustID", "Full_Name"], ["CustID"]),
    )
    results = analyze_relationships(schema)
    assert not any(r["from_column"] == "ct_id" for r in results)
