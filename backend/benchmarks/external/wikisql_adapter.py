"""
WikiSQL adapter -- converts a slice of the real WikiSQL dataset (Zhong,
Xiong & Socher, 2017, "Seq2SQL", Salesforce Research,
https://github.com/salesforce/WikiSQL) into this suite's internal entry
shape.

WHAT'S REAL AND WHAT ISN'T
--------------------------
external/samples/wikisql_sample.jsonl and wikisql_sample_tables.jsonl are a
small, fixed slice of WikiSQL's OWN real dev split (fetched directly from
the salesforce/WikiSQL GitHub repo's data.tar.bz2) -- 15 real questions
across 14 real Wikipedia tables, WITH their real row data (WikiSQL's own
dev.tables.jsonl embeds each table's actual rows, not just its schema).

has_execution_data=True on every entry here -- unlike Spider/BIRD, real
row data really is available, so result_correctness genuinely means
something.

One real quirk of WikiSQL's OFFICIAL pre-built dev.db/train.db/test.db
files: they rename every column to col0, col1, ... colN, discarding the
real header text. This adapter does NOT reuse those anonymized .db files --
it rebuilds one SQLite table per referenced table_id directly from the real
header names + real rows in *.tables.jsonl (via sanitize_identifier(), since
real headers like "School/Club Team" or "No." aren't valid SQL identifiers
as-is), so the fixture a real LLM sees looks like a normal, readably-named
table rather than col0/col1/col2.

WikiSQL's question column is not free-form SQL -- it's a structured
{sel, agg, conds} object (single table, one SELECT column, optional
aggregate, AND-only WHERE). This adapter converts that structure into real
SQL text via the dataset's own documented op-code tables:
    agg_ops  = ['', 'MAX', 'MIN', 'COUNT', 'SUM', 'AVG']
    cond_ops = ['=', '>', '<']
(confirmed against real sample rows: e.g. agg=3 on "How many schools did
player number 3 play at?" is COUNT; a "less than" condition consistently
uses op index 2 in the real data inspected while building this sample.)

TWO REAL-DATA QUIRKS THIS ADAPTER CORRECTS FOR (found while verifying the
15 picked questions actually produce their real, non-fabricated answer
against the real row data -- not just "executes without error"):

1. Condition VALUES in the real WikiSQL annotations are often lowercased
   ("michigan state") while the actual cell text is not ("Michigan State")
   -- WikiSQL's own official evaluator does case-insensitive condition
   matching. Text conditions here are compiled with `COLLATE NOCASE` to
   match that, matching WikiSQL's own semantics rather than a stricter
   SQLite default that would wrongly treat many real gold examples as
   unanswerable.
2. Columns typed "real" sometimes store thousands-separated text
   ("21,500") rather than a bare number -- SQLite's numeric affinity
   conversion silently truncates that at the comma (21). Row values for
   "real"-typed columns are comma-stripped and coerced to float at
   insertion time so aggregates over them are computed correctly.
"""
import json

from benchmarks.external.common import (
    SAMPLES_DIR, FIXTURE_CACHE_DIR, make_entry,
    sanitize_identifier, dedupe_identifiers, build_populated_sqlite,
)

AGG_OPS = ["", "MAX", "MIN", "COUNT", "SUM", "AVG"]
COND_OPS = ["=", ">", "<"]

# Hand-assigned category per question, same reasoning as spider_adapter.py:
# WikiSQL is structurally single-table SELECT [AGG] FROM t WHERE conds --
# there's no JOIN/GROUP BY/HAVING/window/ranking shape possible at all, so
# only "aggregation" (an agg function is applied) and "text_search" (a
# plain lookup by a text condition) genuinely apply; forcing the other 12
# categories onto this dataset would be dishonest, see README.
_CATEGORY_BY_INDEX = [
    "text_search", "aggregation", "aggregation", "aggregation",
    "aggregation", "aggregation", "text_search", "text_search",
    "aggregation", "text_search", "text_search", "aggregation",
    "aggregation", "aggregation", "text_search",
]


def _sql_literal(value):
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    return str(value)


def _table_schema(table):
    sanitized = dedupe_identifiers([sanitize_identifier(h) for h in table["header"]])
    sql_types = ["REAL" if t == "real" else "TEXT" for t in table["types"]]
    return sanitized, sql_types


def _clean_cell(value, sql_type):
    """Real-typed WikiSQL cells are sometimes thousands-separated text
    ("21,500") rather than a bare number -- strip separators so SQLite's
    numeric affinity conversion stores the real value (21500) instead of
    silently truncating at the comma (21). Left as-is if it doesn't parse
    as a number after stripping (a handful of "real"-typed columns do
    still contain the odd non-numeric cell)."""
    if sql_type == "REAL" and isinstance(value, str):
        candidate = value.replace(",", "").strip()
        try:
            return float(candidate)
        except ValueError:
            return value
    return value


def _clean_rows(rows, sql_types):
    return [[_clean_cell(v, t) for v, t in zip(row, sql_types)] for row in rows]


def _table_name_for(table_id):
    return f"t_{sanitize_identifier(table_id)}"


def _wikisql_query_to_sql(sql_struct, table_name, col_names):
    sel_col = col_names[sql_struct["sel"]]
    agg = AGG_OPS[sql_struct["agg"]]
    select_expr = f'"{sel_col}"' if not agg else f'{agg}("{sel_col}")'
    where_parts = []
    for col_idx, op_idx, value in sql_struct["conds"]:
        clause = f'"{col_names[col_idx]}" {COND_OPS[op_idx]} {_sql_literal(value)}'
        if isinstance(value, str):
            clause += " COLLATE NOCASE"  # matches WikiSQL's own case-insensitive condition matching
        where_parts.append(clause)
    sql = f'SELECT {select_expr} FROM "{table_name}"'
    if where_parts:
        sql += " WHERE " + " AND ".join(where_parts)
    return sql


def _schema_text(table_name, col_names, sql_types, original_headers, page_title):
    cols_desc = ", ".join(f"{c} {t}" for c, t in zip(col_names, sql_types))
    header_map = ", ".join(f'"{o}" -> {c}' for o, c in zip(original_headers, col_names))
    return (
        "DATABASE SCHEMA:\n"
        f"TABLE {table_name} ({cols_desc})\n"
        "NOTES:\n"
        f"- Source: Wikipedia table {page_title!r} (WikiSQL dataset)\n"
        f"- Original column headers, sanitized to valid SQL identifiers above: {header_map}\n"
    )


def load():
    with open(SAMPLES_DIR / "wikisql_sample.jsonl") as f:
        questions = [json.loads(line) for line in f]
    tables = {}
    with open(SAMPLES_DIR / "wikisql_sample_tables.jsonl") as f:
        for line in f:
            t = json.loads(line)
            tables[t["id"]] = t

    fixture_paths = {}
    schema_texts = {}
    for table_id, table in tables.items():
        col_names, sql_types = _table_schema(table)
        table_name = _table_name_for(table_id)
        path = FIXTURE_CACHE_DIR / "wikisql" / f"{table_name}.db"
        clean_rows = _clean_rows(table["rows"], sql_types)
        build_populated_sqlite(table_name, list(zip(col_names, sql_types)), clean_rows, path)
        fixture_paths[table_id] = path
        schema_texts[table_id] = _schema_text(
            table_name, col_names, sql_types, table["header"], table.get("page_title", "")
        )

    entries = []
    for i, q in enumerate(questions):
        table_id = q["table_id"]
        table = tables[table_id]
        col_names, _sql_types = _table_schema(table)
        table_name = _table_name_for(table_id)
        expected_sql = _wikisql_query_to_sql(q["sql"], table_name, col_names)
        entries.append(make_entry(
            id=f"WIKISQL-{i + 1:02d}",
            category=_CATEGORY_BY_INDEX[i],
            question=q["question"],
            expected_sql=expected_sql,
            source="wikisql",
            db_path=fixture_paths[table_id],
            schema_text=schema_texts[table_id],
            has_execution_data=True,
        ))
    return entries


if __name__ == "__main__":
    entries = load()
    print(f"Loaded {len(entries)} WikiSQL entries across "
          f"{len(set(e['db_path'] for e in entries))} tables.")
    for e in entries:
        print(f"  {e['id']:<12} [{e['category']:<12}] {e['question'][:70]:<70} -> {e['expected_sql']}")
