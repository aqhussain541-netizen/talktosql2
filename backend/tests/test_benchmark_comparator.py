"""
Regression tests for benchmarks/comparator.py -- the execution-result
comparison logic the benchmark suite's "result correctness" grading depends
on. Pure functions, no LLM/network/database dependency, so this runs as part
of the normal pytest suite even though the rest of benchmarks/ (which needs
a live LLM call) deliberately does not -- see backend/pytest.ini's
testpaths=tests, which is why nothing else under benchmarks/ gets collected.
"""
from benchmarks.comparator import results_match, normalize_row


def test_identical_rows_match():
    assert results_match([(1, "a")], [(1, "a")])


def test_different_column_order_still_matches():
    # A generated query that selects the same columns in a different order
    # is not wrong -- the question didn't specify a column order.
    assert results_match([("Ravi", 95000)], [(95000, "Ravi")])


def test_different_row_order_matches_when_order_does_not_matter():
    assert results_match([(1,), (2,), (3,)], [(3,), (1,), (2,)], order_matters=False)


def test_different_row_order_fails_when_order_matters():
    # Ranking questions ("top 3") -- sequence IS the answer.
    assert not results_match([(1,), (2,), (3,)], [(3,), (1,), (2,)], order_matters=True)


def test_same_order_passes_when_order_matters():
    assert results_match([(1,), (2,), (3,)], [(1,), (2,), (3,)], order_matters=True)


def test_wrong_values_do_not_match():
    assert not results_match([(1, "a")], [(1, "b")])


def test_missing_rows_do_not_match():
    assert not results_match([(1,), (2,)], [(1,)])


def test_extra_rows_do_not_match():
    assert not results_match([(1,)], [(1,), (2,)])


def test_duplicate_rows_are_counted_not_collapsed():
    # A multiset comparison -- two identical rows in expected must also
    # appear twice in actual, not just "at least once".
    assert results_match([(1,), (1,), (2,)], [(1,), (1,), (2,)])
    assert not results_match([(1,), (1,), (2,)], [(1,), (2,), (2,)])


def test_none_values_normalize_consistently():
    assert results_match([(None, 1)], [(1, None)])


def test_float_rounding_tolerance():
    # 1999.0 vs a float that differs only in the noise past 2 decimal
    # places should still match -- two equivalent but differently-shaped
    # aggregate expressions can produce this kind of harmless difference.
    assert results_match([(1999.0,)], [(1999.0000001,)])


def test_float_real_difference_does_not_match():
    assert not results_match([(1999.0,)], [(2500.0,)])


def test_empty_results_match():
    assert results_match([], [])


def test_normalize_row_sorts_columns():
    assert normalize_row((3, 1, 2)) == ("1", "2", "3")
