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
