"""
Regression tests for the external-benchmark-dataset adapters
(benchmarks/external/*.py) and the identifier-sanitizing helpers in
benchmarks/external/common.py -- pure conversion logic plus fixture-building
against local, already-committed sample files (benchmarks/external/samples/),
no network/LLM dependency, so this runs as part of the normal pytest suite
the same way test_benchmark_comparator.py does.

These tests exist to catch the exact class of bug this suite already found
once while building it: a schema-only fixture that "executes without
error" is not the same as a fixture whose real answer is correct -- see
wikisql_adapter.py's case-insensitive matching and comma-stripping fixes,
both pinned here as regressions.
"""
from sqlalchemy import create_engine

from app.query_executor import execute_query
from app.sql_validator import validate_select_only

from benchmarks.external.common import sanitize_identifier, dedupe_identifiers
from benchmarks.external import spider_adapter, wikisql_adapter, bird_adapter


def test_sanitize_identifier_replaces_invalid_characters():
    assert sanitize_identifier("School/Club Team") == "School_Club_Team"
    assert sanitize_identifier("No.") == "No"


def test_sanitize_identifier_handles_leading_digit():
    assert sanitize_identifier("2000 Total") == "c_2000_Total"


def test_sanitize_identifier_never_returns_empty():
    assert sanitize_identifier("///") == "col"


def test_dedupe_identifiers_appends_suffix_for_repeats():
    assert dedupe_identifiers(["name", "name", "name"]) == ["name", "name_2", "name_3"]


def test_spider_adapter_loads_15_entries_with_required_fields():
    entries = spider_adapter.load()
    assert len(entries) == 15
    for e in entries:
        assert e["source"] == "spider"
        assert e["has_execution_data"] is False
        assert e["db_path"]
        assert e["schema_text"]
        assert e["expected_sql"]
        assert e["expects_clarification"] is False


def test_spider_entries_execute_cleanly_against_schema_only_fixture():
    # Real Spider gold SQL, real schema, zero rows -- validity/execution
    # against the real schema is meaningful even without real data.
    entries = spider_adapter.load()
    engines = {}
    for e in entries:
        validate_select_only(e["expected_sql"])  # must not be blocked
        if e["db_path"] not in engines:
            engines[e["db_path"]] = create_engine(f"sqlite:///{e['db_path']}")
        execute_query(engines[e["db_path"]], e["expected_sql"])  # must not raise


def test_wikisql_adapter_loads_15_entries_with_real_execution_data():
    entries = wikisql_adapter.load()
    assert len(entries) == 15
    for e in entries:
        assert e["source"] == "wikisql"
        assert e["has_execution_data"] is True


def test_wikisql_real_answers_are_correct_not_just_executable():
    # Spot-check against the real WikiSQL row data -- pins the actual
    # correct answers, not just "the query ran without error".
    entries = {e["id"]: e for e in wikisql_adapter.load()}
    engines = {eid: create_engine(f"sqlite:///{e['db_path']}") for eid, e in entries.items()}

    def result_of(entry_id):
        e = entries[entry_id]
        return execute_query(engines[entry_id], e["expected_sql"])["rows"]

    assert result_of("WIKISQL-01") == [["Guard-Forward"]]
    assert result_of("WIKISQL-08") == [["North Carolina"]]
    assert result_of("WIKISQL-15") == [["Ryan Jeffrey"]]


def test_wikisql_condition_matching_is_case_insensitive():
    # Regression pin: WikiSQL's own gold conditions are sometimes
    # lowercased ("michigan state") while the real cell text isn't
    # ("Michigan State") -- without COLLATE NOCASE this silently returns
    # NULL/empty instead of the real answer.
    entries = {e["id"]: e for e in wikisql_adapter.load()}
    e = entries["WIKISQL-14"]
    assert "COLLATE NOCASE" in e["expected_sql"]
    engine = create_engine(f"sqlite:///{e['db_path']}")
    rows = execute_query(engine, e["expected_sql"])["rows"]
    assert rows == [[10.0]]


def test_wikisql_comma_formatted_numbers_are_parsed_correctly():
    # Regression pin: a "real"-typed cell stored as "21,500" must be
    # treated as 21500, not truncated at the comma to 21.
    entries = {e["id"]: e for e in wikisql_adapter.load()}
    e = entries["WIKISQL-06"]
    engine = create_engine(f"sqlite:///{e['db_path']}")
    rows = execute_query(engine, e["expected_sql"])["rows"]
    assert rows == [[21500.0]]


def test_bird_adapter_loads_10_synthetic_entries():
    entries = bird_adapter.load()
    assert len(entries) == 10
    for e in entries:
        assert e["source"] == "bird"
        assert e["has_execution_data"] is False
        assert e["expected_sql"]


def test_bird_entries_execute_cleanly_against_schema_only_fixture():
    entries = bird_adapter.load()
    engine = create_engine(f"sqlite:///{entries[0]['db_path']}")
    for e in entries:
        validate_select_only(e["expected_sql"])
        execute_query(engine, e["expected_sql"])
