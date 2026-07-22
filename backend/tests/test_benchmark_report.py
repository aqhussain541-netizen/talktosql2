"""
Regression tests for benchmarks/report.py's external-dataset-support
additions: the gradable/non-gradable accuracy split (has_execution_data),
failure-category classification, per-source grouping, and the Synthetic/
Public/Combined scoped report sections. Pure functions operating on
hand-built result dicts -- no LLM/network/database dependency, consistent
with test_benchmark_comparator.py.
"""
from benchmarks.report import (
    summarize, summarize_by_source, categorize_failure, failure_categories,
    print_scoped_reports,
)


def _result(**overrides):
    base = {
        "id": "X-01", "category": "aggregation", "question": "q?",
        "source": "synthetic", "has_execution_data": True,
        "expected_sql": "SELECT 1", "generated_sql": "SELECT 1",
        "sql_validity": True, "execution_success": True, "result_correctness": True,
        "clarification_expected": False, "clarification_actual": False, "clarification_correct": True,
        "input_tokens": 10, "output_tokens": 5, "latency_ms": 100,
        "model_used": "m", "provider_used": "p", "error": None,
    }
    base.update(overrides)
    return base


# --------------------------------------------------------------- categorize_failure

def test_categorize_failure_none_for_correct_result():
    assert categorize_failure(_result()) is None


def test_categorize_failure_wrong_result():
    r = _result(result_correctness=False)
    assert categorize_failure(r) == "wrong_result"


def test_categorize_failure_validator_blocked():
    r = _result(sql_validity=False, execution_success=False, result_correctness=False,
                 error="Blocked by validator: DROP is not allowed")
    assert categorize_failure(r) == "validator_blocked"


def test_categorize_failure_execution_error():
    r = _result(execution_success=False, result_correctness=False, error="Execution failed: no such table")
    assert categorize_failure(r) == "execution_error"


def test_categorize_failure_missed_clarification():
    r = _result(clarification_expected=True, clarification_actual=False, clarification_correct=False,
                 result_correctness=None, sql_validity=None, execution_success=None)
    assert categorize_failure(r) == "missed_clarification"


def test_categorize_failure_none_when_clarification_correctly_given():
    r = _result(clarification_expected=True, clarification_actual=True, clarification_correct=True,
                 result_correctness=None, sql_validity=None, execution_success=None)
    assert categorize_failure(r) is None


def test_categorize_failure_unexpected_clarification():
    r = _result(clarification_actual=True, clarification_correct=False,
                 result_correctness=None, sql_validity=None, execution_success=None)
    assert categorize_failure(r) == "unexpected_clarification"


def test_categorize_failure_llm_call_failed():
    r = _result(sql_validity=None, execution_success=None, result_correctness=None,
                 clarification_actual=None, clarification_correct=None,
                 error="LLM call failed: 429 Too Many Requests")
    assert categorize_failure(r) == "llm_call_failed"


def test_categorize_failure_none_for_non_gradable_result():
    # has_execution_data=False -- result_correctness is None by design, not a failure.
    r = _result(has_execution_data=False, result_correctness=None)
    assert categorize_failure(r) is None


def test_failure_categories_counts_and_excludes_none():
    results = [
        _result(),  # correct -- not counted
        _result(result_correctness=False),
        _result(result_correctness=False),
        _result(sql_validity=False, execution_success=False, result_correctness=False,
                error="Blocked by validator: x"),
    ]
    counts = failure_categories(results)
    assert counts == {"wrong_result": 2, "validator_blocked": 1}


# --------------------------------------------------------------- summarize()

def test_summarize_excludes_non_gradable_from_accuracy_denominator():
    results = [
        _result(id="A", result_correctness=True),
        _result(id="B", has_execution_data=False, result_correctness=None),
    ]
    s = summarize(results)
    assert s["sql_expected_count"] == 2
    assert s["gradable_count"] == 1
    assert s["non_gradable_count"] == 1
    assert s["accuracy_pct"] == 100.0  # 1/1 gradable, not 1/2


def test_summarize_still_counts_non_gradable_in_validity_and_execution():
    results = [
        _result(id="A", has_execution_data=False, result_correctness=None,
                 sql_validity=True, execution_success=True),
        _result(id="B", has_execution_data=False, result_correctness=None,
                 sql_validity=False, execution_success=False),
    ]
    s = summarize(results)
    assert s["sql_validity_pct"] == 50.0
    assert s["execution_success_pct"] == 50.0
    assert s["accuracy_pct"] is None  # zero gradable questions -- not 0%, genuinely N/A


def test_summarize_by_source_groups_correctly():
    results = [
        _result(id="A", source="synthetic"),
        _result(id="B", source="spider", has_execution_data=False, result_correctness=None),
        _result(id="C", source="wikisql"),
    ]
    by_source = summarize_by_source(results)
    assert set(by_source.keys()) == {"synthetic", "spider", "wikisql"}
    assert by_source["synthetic"]["total_questions"] == 1
    assert by_source["spider"]["gradable_count"] == 0


# --------------------------------------------------------------- print_scoped_reports()

def test_print_scoped_reports_synthetic_only(capsys):
    results = [_result(id="A", source="synthetic")]
    report = print_scoped_reports(results)
    assert "synthetic" in report
    assert "public" not in report
    assert "combined" not in report


def test_print_scoped_reports_public_only(capsys):
    results = [_result(id="A", source="spider", has_execution_data=False, result_correctness=None)]
    report = print_scoped_reports(results)
    assert "public" in report
    assert "synthetic" not in report
    assert "combined" not in report
    assert "by_source" in report["public"]


def test_print_scoped_reports_combined_when_both_present(capsys):
    results = [
        _result(id="A", source="synthetic"),
        _result(id="B", source="bird", has_execution_data=False, result_correctness=None),
    ]
    report = print_scoped_reports(results)
    assert "synthetic" in report
    assert "public" in report
    assert "combined" in report
    assert report["combined"]["overall"]["total_questions"] == 2
