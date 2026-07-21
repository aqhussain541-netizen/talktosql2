"""Tests for app/viz_planner.py."""
from app.viz_planner import plan_visualization


def test_single_value_is_kpi():
    result = plan_visualization(["total_revenue"], [[125000]])
    assert result["type"] == "kpi"


def test_single_row_multiple_columns_is_kpi_group():
    result = plan_visualization(["revenue", "profit", "customers"], [[125000, 30000, 450]])
    assert result["type"] == "kpi_group"


def test_date_plus_numeric_is_line():
    result = plan_visualization(
        ["month", "revenue"],
        [["2026-01-01", 1000], ["2026-02-01", 1500], ["2026-03-01", 1200]],
    )
    assert result["type"] == "line"
    assert result["x"] == "month"
    assert result["y"] == "revenue"


def test_category_plus_numeric_moderate_categories_is_bar():
    rows = [[f"region_{i}", i * 10] for i in range(8)]
    result = plan_visualization(["region", "sales"], rows)
    assert result["type"] == "bar"


def test_category_plus_numeric_few_categories_is_pie():
    result = plan_visualization(["status", "count"], [["approved", 80], ["pending", 15], ["rejected", 5]])
    assert result["type"] == "pie"


def test_too_many_columns_falls_back_to_table():
    result = plan_visualization(["a", "b", "c", "d"], [[1, 2, 3, 4], [5, 6, 7, 8]])
    assert result["type"] == "table"


def test_too_many_categories_falls_back_to_table():
    rows = [[f"item_{i}", i] for i in range(50)]
    result = plan_visualization(["item", "value"], rows)
    assert result["type"] == "table"


def test_empty_rows_is_table():
    result = plan_visualization(["a", "b"], [])
    assert result["type"] == "table"


def test_two_numeric_columns_no_category_falls_back_to_table():
    # Two numeric columns with no category/date to group by shouldn't force a bar/line
    rows = [[1.5, 2.5], [3.5, 4.5], [5.5, 6.5]]
    result = plan_visualization(["value_a", "value_b"], rows)
    assert result["type"] == "table"


def test_bar_has_positional_indices():
    rows = [[f"region_{i}", i * 10] for i in range(8)]
    result = plan_visualization(["region", "sales"], rows)
    assert result["type"] == "bar"
    assert result["x_index"] == 0
    assert result["y_index"] == 1


def test_line_has_positional_indices():
    result = plan_visualization(
        ["month", "revenue"],
        [["2026-01-01", 1000], ["2026-02-01", 1500], ["2026-03-01", 1200]],
    )
    assert result["type"] == "line"
    assert result["x_index"] == 0
    assert result["y_index"] == 1


def test_pie_has_positional_indices():
    result = plan_visualization(["status", "count"], [["approved", 80], ["pending", 15], ["rejected", 5]])
    assert result["type"] == "pie"
    assert result["x_index"] == 0
    assert result["y_index"] == 1


def test_kpi_group_y_index_is_range():
    result = plan_visualization(["revenue", "profit", "customers"], [[125000, 30000, 450]])
    assert result["type"] == "kpi_group"
    assert result["y_index"] == list(range(3))
    assert result["x_index"] is None


def test_kpi_indices():
    result = plan_visualization(["total_revenue"], [[125000]])
    assert result["type"] == "kpi"
    assert result["y_index"] == 0
    assert result["x_index"] is None


def test_table_indices_are_none():
    result = plan_visualization(["a", "b", "c", "d"], [[1, 2, 3, 4], [5, 6, 7, 8]])
    assert result["type"] == "table"
    assert result["x_index"] is None
    assert result["y_index"] is None


def test_duplicate_column_names_give_unambiguous_indices():
    # A single-row group with duplicate column names must still map to distinct
    # positional indices, not collapse to one.
    result = plan_visualization(["total", "total"], [[10, 20]])
    assert result["type"] == "kpi_group"
    assert result["y_index"] == [0, 1]


def test_pie_with_negative_value_downgrades_to_bar():
    # Pie can't show negatives — should fall back to a bar chart.
    result = plan_visualization(["account", "balance"], [["a", 100], ["b", -50], ["c", 30]])
    assert result["type"] == "bar"
    assert result["x_index"] == 0
    assert result["y_index"] == 1


def test_numeric_column_with_some_nulls_still_numeric():
    # None values within an otherwise-numeric column shouldn't demote it.
    rows = [[f"region_{i}", (None if i % 2 else i * 10)] for i in range(8)]
    result = plan_visualization(["region", "sales"], rows)
    assert result["type"] == "bar"
    assert result["y_index"] == 1


def test_single_all_text_column_is_table():
    rows = [["alpha"], ["beta"], ["gamma"]]
    result = plan_visualization(["name"], rows)
    assert result["type"] == "table"
    assert result["x_index"] is None
    assert result["y_index"] is None
