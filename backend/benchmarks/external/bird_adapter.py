"""
BIRD adapter -- converts a small sample into this suite's internal entry
shape, built against BIRD's DOCUMENTED format (Li et al., 2023, "Can LLM
Already Serve as a Database Interface? A BIg Bench for Large-Scale Database
Grounded Text-to-SQLs", https://github.com/AlibabaResearch/DAMO-ConvAI/tree/main/bird,
dataset released under CC BY-SA 4.0 per that repo's README) -- each real
BIRD example is {"db_id", "question", "evidence", "SQL"}, where "evidence"
is an external-knowledge hint clarifying an ambiguous term (e.g. "high GPA
refers to gpa > 3.5") that the gold SQL relies on but the question text
alone doesn't spell out.

IMPORTANT -- THIS SAMPLE IS SYNTHETIC, NOT REAL BIRD DATA
----------------------------------------------------------
Unlike Spider and WikiSQL, no real BIRD data was reachable from this
environment at all: BIRD's actual dev.json/dev.sqlite files (33.4GB per the
official README) are hosted via a Google-Drive link linked from
bird-bench.github.io, and every path tried against that GitHub Pages site
returned 403 (only the plain bird/README.md file inside the repo itself is
served over raw.githubusercontent.com). So external/samples/bird_sample.json
and bird_sample_schema.json are hand-authored by this suite, in BIRD's exact
documented shape (including the evidence field, which Spider/WikiSQL don't
have), against a small invented schema (school_finance_synthetic: schools/
students/payments) -- format-accurate, but NOT a substitute for testing
against real BIRD questions. has_execution_data=False for the same reason
as Spider: schema-only, zero real rows, so result_correctness would be
meaningless to compute here.

If real BIRD data becomes reachable later, this adapter's load() function
is the only thing that needs to change (point it at the real dev.json +
its real per-database schema/sqlite files) -- the rest of the benchmark
pipeline (run_benchmark.py, report.py) already treats "source": "bird"
generically.
"""
import json

from benchmarks.external.common import (
    SAMPLES_DIR, FIXTURE_CACHE_DIR, make_entry,
    spider_table_entry_to_schema, build_empty_sqlite,
)


def load():
    with open(SAMPLES_DIR / "bird_sample.json") as f:
        questions = json.load(f)
    with open(SAMPLES_DIR / "bird_sample_schema.json") as f:
        table_entry = json.load(f)

    ddl_statements, schema_text = spider_table_entry_to_schema(table_entry)
    db_id = table_entry["db_id"]
    path = FIXTURE_CACHE_DIR / "bird" / f"{db_id}.db"
    build_empty_sqlite(ddl_statements, path)

    entries = []
    for i, q in enumerate(questions):
        evidence = q.get("evidence", "")
        question_text = q["question"] if not evidence else f'{q["question"]} (Note: {evidence})'
        entries.append(make_entry(
            id=f"BIRD-{i + 1:02d}",
            category=q["category"],
            question=question_text,
            expected_sql=q["SQL"],
            source="bird",
            db_path=path,
            schema_text=schema_text,
            has_execution_data=False,
        ))
    return entries


if __name__ == "__main__":
    entries = load()
    print(f"Loaded {len(entries)} BIRD (synthetic sample) entries.")
    for e in entries:
        print(f"  {e['id']:<10} [{e['category']:<14}] {e['question']}")
