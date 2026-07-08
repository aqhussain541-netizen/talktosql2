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
