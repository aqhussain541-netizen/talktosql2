"""
Spider adapter -- converts a slice of the real Spider dataset (Yu et al.,
EMNLP 2018, "Spider: A Large-Scale Human-Labeled Dataset for Complex and
Cross-Domain Semantic Parsing and Text-to-SQL Task", research-use dataset,
https://github.com/taoyds/spider) into this suite's internal entry shape.

WHAT'S REAL AND WHAT ISN'T
--------------------------
external/samples/spider_sample.json and spider_sample_tables.json are a
small, fixed slice of Spider's OWN real files (evaluation_examples/examples/
dev.json and tables.json, fetched directly from the taoyds/spider GitHub
repo) -- 15 real questions with their real gold SQL, across 2 real Spider
databases (concert_singer, pets_1), plus those 2 databases' real schema
definitions (real table/column names, types, foreign keys).

What is NOT available in this environment: the actual per-database SQLite
files with real row data. Spider ships those separately via a Google Drive
link (yale-lily.github.io), which this sandbox's network policy blocks
entirely (403). Without real rows, this adapter builds a SCHEMA-ONLY
fixture -- real tables, real columns, real foreign keys, zero rows -- so a
generated query can still be checked for SQL validity and for whether it
actually executes against the real schema (catches hallucinated tables/
columns), but has_execution_data=False on every entry here: comparing two
queries' results against empty tables would trivially "match" (both return
nothing) regardless of whether the generated SQL is actually correct, so
result_correctness is deliberately left None rather than fabricating that
comparison.
"""
import json

from benchmarks.external.common import (
    SAMPLES_DIR, FIXTURE_CACHE_DIR, make_entry,
    spider_table_entry_to_schema, build_empty_sqlite,
)

# Hand-assigned category per question -- Spider's own dataset has no
# category labels in our taxonomy, and with only 15 fixed questions here
# it's more honest to assign each by inspection than to guess with a
# keyword heuristic.
_CATEGORY_BY_INDEX = [
    "aggregation", "aggregation", "aggregation", "aggregation",
    "join", "ranking", "group_by", "text_search",
    "aggregation", "group_by", "multi_table_reasoning", "aggregation",
    "ranking", "join", "having",
]


def load():
    with open(SAMPLES_DIR / "spider_sample.json") as f:
        questions = json.load(f)
    with open(SAMPLES_DIR / "spider_sample_tables.json") as f:
        table_defs = json.load(f)
    tables_by_db = {t["db_id"]: t for t in table_defs}

    # One schema-only fixture per referenced db_id, cached by db_id so the
    # (up to) 8 questions per database share one file instead of rebuilding
    # it per question.
    fixture_paths = {}
    schema_texts = {}
    for db_id, table_entry in tables_by_db.items():
        ddl_statements, schema_text = spider_table_entry_to_schema(table_entry)
        path = FIXTURE_CACHE_DIR / "spider" / f"{db_id}.db"
        build_empty_sqlite(ddl_statements, path)
        fixture_paths[db_id] = path
        schema_texts[db_id] = schema_text

    entries = []
    for i, q in enumerate(questions):
        db_id = q["db_id"]
        entries.append(make_entry(
            id=f"SPIDER-{i + 1:02d}",
            category=_CATEGORY_BY_INDEX[i],
            question=q["question"],
            expected_sql=q["query"],
            source="spider",
            db_path=fixture_paths[db_id],
            schema_text=schema_texts[db_id],
            has_execution_data=False,
        ))
    return entries


if __name__ == "__main__":
    entries = load()
    print(f"Loaded {len(entries)} Spider entries across "
          f"{len(set(e['db_path'] for e in entries))} databases.")
    for e in entries:
        print(f"  {e['id']:<12} [{e['category']:<22}] {e['question']}")
