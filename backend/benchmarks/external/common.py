"""
Shared conversion helpers for the external-benchmark-dataset adapters
(spider_adapter.py, wikisql_adapter.py, bird_adapter.py).

None of this touches app/. These adapters exist purely to turn a public
text-to-SQL dataset's own format into the same entry shape dataset.py's
DATASET already uses (id/category/question/expected_sql/expects_clarification
/order_matters), plus a few fields the synthetic dataset never needed
because it only ever has one shared fixture:

    source              -- "spider" | "bird" | "wikisql"
    has_execution_data  -- True only when db_path points at a SQLite file
                            with REAL row data trustworthy enough to grade
                            result_correctness by comparing what the
                            expected and generated SQL actually return.
                            False means the fixture has the real schema but
                            NO real rows (Spider, BIRD -- see each adapter's
                            docstring for why) -- comparing two queries
                            against empty tables would silently score every
                            syntactically plausible query as "correct" just
                            because both sides returned zero rows, so
                            result_correctness is left None instead (the
                            same "don't fabricate a comparison" principle
                            run_benchmark.py already applies to
                            expects_clarification questions). SQL validity
                            and execution-against-the-real-schema are still
                            measured either way.
    db_path             -- this entry's own SQLite fixture. External
                            questions span many source databases, unlike
                            the synthetic dataset's one shared fixture, so
                            each entry carries its own path instead of
                            relying on a single module-level engine.
    schema_text         -- the schema description to pass to generate_sql,
                            built from the real column/table names of this
                            entry's own database (not the synthetic
                            fixture's SCHEMA_TEXT).

Fixture databases are (re)built on demand under external/_fixture_cache/
(gitignored, not committed) the first time an adapter's load() runs, from
committed source data in external/samples/ -- a small, fixed slice of each
dataset's own real (or, for BIRD, clearly-labeled synthetic) files. Building
fixtures here does no network I/O.
"""
import re
import sqlite3
from pathlib import Path

EXTERNAL_DIR = Path(__file__).parent
SAMPLES_DIR = EXTERNAL_DIR / "samples"
FIXTURE_CACHE_DIR = EXTERNAL_DIR / "_fixture_cache"

# Spider/BIRD tables.json column_types -> SQLite storage type.
_SPIDER_TYPE_MAP = {
    "text": "TEXT", "number": "REAL", "time": "TEXT", "others": "TEXT", "boolean": "INTEGER",
}


def sanitize_identifier(name: str) -> str:
    """Turns an arbitrary human column header ("School/Club Team", "No.")
    into a valid SQL identifier ("School_Club_Team", "No") while staying
    recognizable -- used for WikiSQL, whose real headers are free text."""
    cleaned = re.sub(r"[^0-9a-zA-Z_]+", "_", name.strip()).strip("_")
    if not cleaned:
        cleaned = "col"
    if cleaned[0].isdigit():
        cleaned = f"c_{cleaned}"
    return cleaned


def dedupe_identifiers(names):
    """Appends _2, _3, ... to any repeated sanitized identifier so a table
    never ends up with two identical column names."""
    seen = {}
    out = []
    for n in names:
        if n not in seen:
            seen[n] = 1
            out.append(n)
        else:
            seen[n] += 1
            out.append(f"{n}_{seen[n]}")
    return out


def make_entry(id, category, question, expected_sql, source, db_path, schema_text,
               has_execution_data=True, expects_clarification=False, order_matters=False):
    return {
        "id": id, "category": category, "question": question,
        "expected_sql": expected_sql, "expects_clarification": expects_clarification,
        "order_matters": order_matters, "source": source, "db_path": str(db_path),
        "schema_text": schema_text, "has_execution_data": has_execution_data,
    }


def spider_table_entry_to_schema(table_entry):
    """Converts one Spider/BIRD-style tables.json entry (column_names_original
    grouped by table index via a leading table-index tag, column_types,
    foreign_keys as column-index pairs) into:
      - a list of CREATE TABLE DDL statements (no rows -- schema only)
      - a human-readable SCHEMA_TEXT block in the same shape
        fixture_schema.SCHEMA_TEXT uses, so generate_sql sees the same kind
        of input it would for the synthetic dataset or a real connection.

    This is shared between spider_adapter.py and bird_adapter.py -- BIRD's
    documented dataset format uses the identical tables.json schema shape
    Spider does.
    """
    table_names = table_entry["table_names_original"]
    col_defs = [[] for _ in table_names]
    for (t_idx, col_name), col_type in zip(table_entry["column_names_original"], table_entry["column_types"]):
        if t_idx < 0:
            continue  # the "*" placeholder column, not a real column
        col_defs[t_idx].append((col_name, _SPIDER_TYPE_MAP.get(col_type, "TEXT")))

    flat_columns = table_entry["column_names_original"]  # index -> (t_idx, col_name)
    fk_pairs = table_entry.get("foreign_keys", [])

    ddl_statements = []
    schema_lines = ["DATABASE SCHEMA:"]
    for t_idx, tname in enumerate(table_names):
        cols = col_defs[t_idx]
        col_sql = ", ".join(f'"{c}" {t}' for c, t in cols)
        ddl_statements.append(f'CREATE TABLE "{tname}" ({col_sql});')
        schema_lines.append(f"TABLE {tname} ({', '.join(f'{c} {t}' for c, t in cols)})")

    for from_idx, to_idx in fk_pairs:
        from_t, from_c = flat_columns[from_idx]
        to_t, to_c = flat_columns[to_idx]
        schema_lines.append(f"  FK: {table_names[from_t]}.{from_c} -> {table_names[to_t]}.{to_c}")

    return ddl_statements, "\n".join(schema_lines) + "\n"


def build_empty_sqlite(ddl_statements, path: Path) -> Path:
    """Builds a schema-only fixture (real table/column structure, zero
    rows) -- used where no real row data is reachable (Spider, BIRD)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(str(path))
    for stmt in ddl_statements:
        conn.execute(stmt)
    conn.commit()
    conn.close()
    return path


def build_populated_sqlite(table_name, columns, rows, path: Path) -> Path:
    """Builds a single-table SQLite fixture WITH real data.
    columns: list of (col_name, sql_type). rows: list of row
    tuples/lists in the same column order. Used by wikisql_adapter.py,
    where real row data is actually available."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(str(path))
    col_sql = ", ".join(f'"{c}" {t}' for c, t in columns)
    conn.execute(f'CREATE TABLE "{table_name}" ({col_sql})')
    placeholders = ", ".join("?" for _ in columns)
    conn.executemany(f'INSERT INTO "{table_name}" VALUES ({placeholders})', rows)
    conn.commit()
    conn.close()
    return path
