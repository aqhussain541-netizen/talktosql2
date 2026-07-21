"""
Pure formatting helpers for Scheduled Reports delivery. No FastAPI, no DB, no
network — just turn an already-fetched, already-access-controlled result
(columns + rows) into the artifacts the senders attach/embed. Kept pure so it's
trivially unit-testable and can't accidentally reach out anywhere.
"""
from html import escape as _html_escape


def to_csv(columns, rows) -> str:
    """RFC-4180-ish CSV. A field is quoted (and inner quotes doubled) whenever it
    contains a comma, a double-quote, or a newline/carriage-return — the standard
    CSV escaping, done with the stdlib csv module so edge cases are handled
    correctly rather than hand-rolled."""
    import csv
    import io

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([_stringify(c) for c in (columns or [])])
    for row in rows or []:
        writer.writerow([_stringify(v) for v in row])
    return buf.getvalue()


def to_html_table(columns, rows) -> str:
    """A minimal, self-contained HTML table for the email body. Every cell value
    is HTML-escaped — result data is untrusted and must never be able to inject
    markup into the email."""
    head = "".join(f"<th style=\"text-align:left;padding:4px 8px;border-bottom:2px solid #ccc;\">{_html_escape(_stringify(c))}</th>" for c in (columns or []))
    body_rows = []
    for row in rows or []:
        cells = "".join(f"<td style=\"padding:4px 8px;border-bottom:1px solid #eee;\">{_html_escape(_stringify(v))}</td>" for v in row)
        body_rows.append(f"<tr>{cells}</tr>")
    return (
        "<table style=\"border-collapse:collapse;font-family:Arial,Helvetica,sans-serif;font-size:13px;\">"
        f"<thead><tr>{head}</tr></thead>"
        f"<tbody>{''.join(body_rows)}</tbody>"
        "</table>"
    )


def to_whatsapp_summary(columns, rows, summary, max_chars: int = 1200) -> str:
    """A compact plain-text summary for WhatsApp, which can't render a wide table.
    Leads with the row count, then lists the first few rows as `col=val` pairs,
    truncating to max_chars with an ellipsis so a big result can't produce a
    giant message."""
    columns = columns or []
    rows = rows or []
    lines = []
    if summary:
        lines.append(_stringify(summary))
    lines.append(f"{len(rows)} row(s).")
    preview_count = min(len(rows), 5)
    if preview_count:
        lines.append("Top:")
        for row in rows[:preview_count]:
            pairs = ", ".join(
                f"{_stringify(col)}={_stringify(val)}"
                for col, val in zip(columns, row)
            )
            lines.append(f"- {pairs}")
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    return text


def _stringify(value) -> str:
    if value is None:
        return ""
    return str(value)
