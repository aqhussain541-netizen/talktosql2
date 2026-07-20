import re
import datetime

DATE_PATTERNS = (
    re.compile(r"^\d{4}-\d{2}-\d{2}"),           # 2026-07-07, 2026-07-07T...
    re.compile(r"^\d{2}/\d{2}/\d{4}$"),           # 07/07/2026
)


def _is_date_like(value) -> bool:
    if isinstance(value, (datetime.date, datetime.datetime)):
        return True
    if isinstance(value, str):
        return any(p.match(value) for p in DATE_PATTERNS)
    return False


def _is_numeric(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _column_kind(values: list) -> str:
    """Classifies a column as 'date', 'numeric', or 'categorical' by sampling
    its actual values (up to the first 20 non-null ones) — more reliable than
    trusting the DB's declared column type, which the schema dict doesn't
    even carry through to this point anyway (this works purely off result rows)."""
    sample = [v for v in values[:20] if v is not None]
    if not sample:
        return "categorical"
    if all(_is_date_like(v) for v in sample):
        return "date"
    if all(_is_numeric(v) for v in sample):
        return "numeric"
    return "categorical"


def plan_visualization(columns: list[str], rows: list[list], max_categories_for_chart: int = 20) -> dict:
    """
    Heuristic (not LLM-based — keeps this fast and free) chart-type picker:

    - 1 row, 1 column                          -> "kpi"      (a single headline number)
    - 1 row, multiple columns                   -> "kpi_group" (a few headline numbers side by side)
    - a date/time column + exactly one numeric   -> "line"    (trend over time)
    - one categorical + one numeric, few rows    -> "bar"
    - one categorical + one numeric, very few
      categories AND values look like shares
      of a whole                                 -> "pie"
    - anything else (too many rows/columns,
      no clean category+measure shape)           -> "table"  (the safe default)

    Returns {"type": ..., "x": col|None, "y": col|None, "x_index": ..., "y_index": ..., "reason": str}
    — x/y name which columns to plot for chart types (None for "table"); x_index/y_index
    give the positional column index/indices so the frontend can address columns
    unambiguously even when two columns share a name.
    """
    if not rows or not columns:
        return {"type": "table", "x": None, "y": None, "x_index": None, "y_index": None, "reason": "No rows to visualize."}

    n_rows = len(rows)
    n_cols = len(columns)

    if n_rows == 1:
        if n_cols == 1:
            return {"type": "kpi", "x": None, "y": columns[0], "x_index": None, "y_index": 0, "reason": "Single value — headline number."}
        return {"type": "kpi_group", "x": None, "y": columns, "x_index": None, "y_index": list(range(n_cols)), "reason": "Single row, multiple values — a few headline numbers."}

    # Index columns positionally (not by name) so duplicate column names still
    # resolve to unambiguous positions for both classification and x/y indexing.
    col_indices = {}
    for i, col in enumerate(columns):
        col_indices.setdefault(col, i)
    col_values = {col: [row[i] for row in rows] for i, col in enumerate(columns)}
    col_kinds = {col: _column_kind(vals) for col, vals in col_values.items()}

    date_cols = [c for c, k in col_kinds.items() if k == "date"]
    numeric_cols = [c for c, k in col_kinds.items() if k == "numeric"]
    categorical_cols = [c for c, k in col_kinds.items() if k == "categorical"]

    if len(date_cols) == 1 and len(numeric_cols) == 1 and n_cols == 2:
        x, y = date_cols[0], numeric_cols[0]
        return {"type": "line", "x": x, "y": y, "x_index": col_indices[x], "y_index": col_indices[y], "reason": "Date column + one numeric column — trend over time."}

    if len(categorical_cols) == 1 and len(numeric_cols) == 1 and n_cols == 2:
        x, y = categorical_cols[0], numeric_cols[0]
        x_index, y_index = col_indices[x], col_indices[y]
        n_categories = len(set(col_values[x]))
        if n_categories <= 6:
            # Pie can't represent negatives or non-numeric values — downgrade to
            # a bar chart if any y value fails that (the numeric classification
            # above only samples the first 20 rows).
            y_vals = col_values[y]
            pie_ok = all(_is_numeric(v) and v >= 0 for v in y_vals)
            if pie_ok:
                return {"type": "pie", "x": x, "y": y, "x_index": x_index, "y_index": y_index, "reason": "Few categories with one measure — good fit for a share-of-whole view."}
            return {"type": "bar", "x": x, "y": y, "x_index": x_index, "y_index": y_index, "reason": "One category column + one measure (with negative/non-numeric values) — comparison across categories."}
        if n_categories <= max_categories_for_chart:
            return {"type": "bar", "x": x, "y": y, "x_index": x_index, "y_index": y_index, "reason": "One category column + one measure — comparison across categories."}

    return {"type": "table", "x": None, "y": None, "x_index": None, "y_index": None, "reason": "Shape doesn't cleanly fit a single chart — showing as a table."}
