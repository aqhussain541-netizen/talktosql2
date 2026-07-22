"""
Execution-based result comparison -- the standard approach for evaluating
text-to-SQL systems (the same principle Spider/BIRD-style benchmarks use):
compare what two queries actually RETURN, not their SQL text. Two queries
that are worded completely differently (a JOIN vs a subquery, different
column order, different alias names) can be equally correct if they return
the same data -- comparing SQL strings would falsely fail all of those.

This module has no dependency on app/ and is never imported by app/ or
tests/ -- it's used only by run_benchmark.py.
"""
from collections import Counter


def _normalize_cell(value) -> str:
    """Turns one cell value into a comparable string. Floats are rounded to
    2 decimal places so e.g. 1999.0 vs 1999.00000001 (a plausible floating
    point rounding difference between two differently-shaped but equivalent
    aggregate expressions) don't count as a mismatch."""
    if value is None:
        return "NULL"
    if isinstance(value, float):
        return f"{round(value, 2)}"
    return str(value)


def normalize_row(row, order_independent_columns: bool = True) -> tuple:
    """A row as a tuple of normalized cell strings. When
    order_independent_columns is True (the default), the cells are sorted
    within the row -- this makes the comparison tolerant of the generated
    query selecting the same columns in a different order than the expected
    query (e.g. "name, salary" vs "salary, name"), which is a real, harmless
    difference a text-based SQL comparison would wrongly penalize."""
    cells = [_normalize_cell(v) for v in row]
    return tuple(sorted(cells)) if order_independent_columns else tuple(cells)


def results_match(expected_rows, actual_rows, order_matters: bool = False) -> bool:
    """
    The core correctness check.

    order_matters=False (the default): rows are compared as a MULTISET --
    two result sets match if they contain the same rows the same number of
    times, regardless of what order the database happened to return them
    in (GROUP BY/aggregate row order is not guaranteed by SQL semantics
    unless there's an explicit ORDER BY, so penalizing a harmless order
    difference would be wrong).

    order_matters=True (used for ranking/window-function questions, where
    row order IS the actual meaning of the answer -- "top 3" implies a
    sequence): rows are compared as an ORDERED list instead.

    Column order within each row is always treated as insignificant (see
    normalize_row) -- which specific columns are non-negotiable, but which
    order the model chose to SELECT them in is not something the question
    itself specified.
    """
    if order_matters:
        expected_norm = [normalize_row(r) for r in expected_rows]
        actual_norm = [normalize_row(r) for r in actual_rows]
        return expected_norm == actual_norm

    expected_counter = Counter(normalize_row(r) for r in expected_rows)
    actual_counter = Counter(normalize_row(r) for r in actual_rows)
    return expected_counter == actual_counter
