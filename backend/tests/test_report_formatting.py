"""
Pure formatting helpers for Scheduled Reports delivery (app/report_formatting.py):
CSV escaping, HTML table escaping, WhatsApp summary truncation.
"""
import csv
import io

from app.report_formatting import to_csv, to_html_table, to_whatsapp_summary


def test_csv_basic_round_trip():
    columns = ["id", "name"]
    rows = [[1, "foo"], [2, "bar"]]
    out = to_csv(columns, rows)
    parsed = list(csv.reader(io.StringIO(out)))
    assert parsed[0] == ["id", "name"]
    assert parsed[1] == ["1", "foo"]
    assert parsed[2] == ["2", "bar"]


def test_csv_escapes_commas_quotes_newlines():
    columns = ["a", "b"]
    rows = [["hello, world", 'she said "hi"'], ["line1\nline2", "plain"]]
    out = to_csv(columns, rows)
    # Round-trips back to the exact original strings despite the special chars.
    parsed = list(csv.reader(io.StringIO(out)))
    assert parsed[1] == ["hello, world", 'she said "hi"']
    assert parsed[2] == ["line1\nline2", "plain"]


def test_csv_handles_none():
    out = to_csv(["x"], [[None]])
    parsed = list(csv.reader(io.StringIO(out)))
    assert parsed[1] == [""]


def test_html_table_escapes_markup():
    out = to_html_table(["c"], [["<script>alert(1)</script>"]])
    assert "<script>alert(1)</script>" not in out
    assert "&lt;script&gt;" in out


def test_html_table_has_headers_and_rows():
    out = to_html_table(["id", "name"], [[1, "foo"]])
    assert "<th" in out and "id" in out and "name" in out
    assert "<td" in out and "foo" in out


def test_whatsapp_summary_includes_row_count_and_preview():
    columns = ["id", "amount"]
    rows = [[1, 100], [2, 200]]
    out = to_whatsapp_summary(columns, rows, summary=None)
    assert "2 row(s)." in out
    assert "id=1" in out
    assert "amount=200" in out


def test_whatsapp_summary_truncates():
    columns = ["c"]
    rows = [[f"value-{i}" * 50] for i in range(100)]
    out = to_whatsapp_summary(columns, rows, summary=None, max_chars=200)
    assert len(out) <= 200
    assert out.endswith("…")


def test_whatsapp_summary_prepends_summary_text():
    out = to_whatsapp_summary(["c"], [[1]], summary="Here is your report", max_chars=500)
    assert out.startswith("Here is your report")
