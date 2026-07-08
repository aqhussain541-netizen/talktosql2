"""Tests for app/schema_retriever.py — the RAG stage that scales the pipeline
to schemas with far too many tables to send to the LLM in full."""
from app.schema_retriever import retrieve_relevant_tables


def _schema(**tables):
    return {name: {"columns": [{"name": c, "type": "TEXT"} for c in cols]} for name, cols in tables.items()}


def test_matches_table_named_directly_in_question():
    schema = _schema(customers=["id", "name"], products=["id", "title"])
    result = retrieve_relevant_tables("show me all customers", schema, max_tables=5)
    assert "customers" in result


def test_uses_confirmed_description_to_match_business_language():
    # "revenue" doesn't appear anywhere in the raw schema — only in the
    # confirmed Semantic Layer description — so this only passes if the
    # description enrichment is actually being used.
    schema = _schema(orders=["id", "customer_id", "total"], hr_employees=["id", "salary"])
    descriptions = {"orders": "Tracks customer orders and revenue collected", "hr_employees": "Employee salary records, HR only"}
    result = retrieve_relevant_tables("what is our revenue this month", schema, table_descriptions=descriptions, max_tables=1)
    assert result == ["orders"]


def test_excludes_unrelated_tables_from_top_results():
    schema = _schema(
        customers=["id", "name"], orders=["id", "customer_id", "total"],
        hr_employees=["id", "salary"], payroll_logs=["id", "amount"],
    )
    descriptions = {
        "customers": "Registered customer records",
        "orders": "Customer orders and revenue",
        "hr_employees": "Employee salary, HR only",
        "payroll_logs": "Payroll disbursement history",
    }
    result = retrieve_relevant_tables("show top customers by revenue", schema, table_descriptions=descriptions, max_tables=2)
    assert "hr_employees" not in result
    assert "payroll_logs" not in result


def test_fallback_never_returns_more_than_max_tables_on_large_schema():
    # This is the actual regression guard for the old dangerous behavior
    # ("if nothing matches, send the ENTIRE schema") — at real enterprise scale
    # (thousands of tables) that fallback is not viable.
    schema = _schema(**{f"table_{i}": ["id"] for i in range(50)})
    result = retrieve_relevant_tables("completely unrelated gibberish question", schema, max_tables=8)
    assert len(result) <= 8


def test_glossary_synonym_bridges_plural_singular_gap():
    # Regression guard for a real bug found during testing: the original
    # word-level TF-IDF scored "bills" (question) vs "bill" (glossary term)
    # as ZERO similarity because they're different tokens — switching to
    # character n-grams fixes this without needing a stemmer.
    schema = _schema(invoices=["id", "total"], employees=["id", "name"])
    glossary = {"invoices": ["bill invoice receipt"]}
    result = retrieve_relevant_tables("show me all bills", schema, glossary_terms_by_table=glossary, max_tables=1)
    assert result == ["invoices"]


def test_empty_schema_returns_empty_list():
    assert retrieve_relevant_tables("anything", {}, max_tables=8) == []
