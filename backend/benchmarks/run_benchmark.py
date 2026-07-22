#!/usr/bin/env python3
"""
Benchmark runner — the tool this whole directory exists to support. Run it
against a real LLM provider (whatever this deployment's DEFAULT_LLM_PROVIDER
or --provider/--model resolve to) to measure the SQL-generation pipeline
against the 200+ question dataset in dataset.py, and use the SAME command
again after any future roadmap change to see whether it actually moved the
numbers.

WHAT THIS DOES NOT DO
----------------------
- Does not modify anything under app/. It imports generate_sql,
  validate_select_only, enforce_null_safe_ranking, and execute_query from
  the real application code and calls them exactly as
  app/main.py::_validate_and_authorize does, but never edits them.
- Does not touch any customer database. Every question runs against either
  the synthetic fixture database in fixture_schema.py (rebuilt fresh every
  invocation) or, for an external-dataset question (--source spider/bird/
  wikisql), that question's own fixture built by its adapter under
  external/_fixture_cache/ -- never a real customer database either way.
- Does not change any application configuration or behavior as a side
  effect of running -- it is a read-only consumer of the pipeline, the same
  relationship export_query_log.py has to a customer's app_data.db.

EXTERNAL DATASETS (--source)
-----------------------------
By default this runs the synthetic dataset only (dataset.py, 213
questions), exactly as before external-dataset support existed. Pass
--source to run some mix of the external adapters instead or as well:
    --source synthetic              (default)
    --source spider bird wikisql    (only the public datasets)
    --source public                 (shorthand for spider+bird+wikisql)
    --source all                    (synthetic + every public dataset)
See benchmarks/external/*_adapter.py and benchmarks/README.md for what's
real data vs. a labeled synthetic sample per dataset, and why (Spider/BIRD
don't have real row data reachable in every environment -- their entries
run with has_execution_data=False, so result_correctness is left None for
them rather than comparing two queries against empty tables).

NULL-SAFE RANKING (Layer 2 of a defense-in-depth fix)
-------------------------------------------------------
Every generated query that passes validate_select_only is also run through
app/sql_validator.py::enforce_null_safe_ranking before execution -- the
same deterministic check app/main.py applies in production, which catches
a ranking query (ORDER BY .../LIMIT/TOP/FETCH FIRST, or a RANK/DENSE_RANK/
ROW_NUMBER window isolated to one row) that orders by a column the real
schema says can be NULL, with no existing NULL exclusion. This means a REAL
model run through this harness gets the exact same protection production
does: a naive/regressed generation that reverts to an unguarded ranking
pattern is silently corrected (`result["executed_sql"]` differs from
`result["generated_sql"]` when this happens) rather than scored as if the
raw generation had run unmodified. dataset.py's RANK-16/RANK-17/RANK-06/
WIN-03 entries specifically seed a NULL in employees.salary to exercise
this -- see benchmarks/fixture_schema.py and the audit this fix came from.

HOW CORRECTNESS IS MEASURED
----------------------------
For a question with an expected_sql: both the expected and the generated
SQL are EXECUTED against the fixture, and their RESULT SETS are compared
(see comparator.py) -- not their SQL text. Two differently-worded queries
that return the same data both count as correct; a query that runs without
error but returns the wrong data does not.

For a question with expects_clarification=True (ambiguous / no schema
match / destructive or off-topic): correctness means generate_sql actually
returned needs_clarification=True. Only "clarification accuracy" applies
here, not the SQL-execution-correctness pipeline (there's no SQL to run).

USAGE
-----
    python3 -m benchmarks.run_benchmark                     # full run
    python3 -m benchmarks.run_benchmark --limit 10           # quick smoke test
    python3 -m benchmarks.run_benchmark --category ranking   # one category only
    python3 -m benchmarks.run_benchmark --provider gemini --model gemini-2.5-flash
    python3 -m benchmarks.run_benchmark --mock                # no LLM calls at all;
                                                                # feeds each expected_sql
                                                                # back as if the model had
                                                                # generated it, to verify
                                                                # the HARNESS itself end
                                                                # to end with zero cost/
                                                                # network dependency
    python3 -m benchmarks.run_benchmark --delay 3              # seconds between LLM
                                                                # calls, for providers
                                                                # with a low rate limit
    python3 -m benchmarks.run_benchmark --source public --mock # spider+bird+wikisql only
    python3 -m benchmarks.run_benchmark --source all --label combined_2026_07
                                                                # synthetic + every public
                                                                # dataset in one run/results
                                                                # file -- report.py will then
                                                                # print Synthetic, Public, AND
                                                                # Combined sections for it

Run from inside backend/ (so the `app` package resolves the same way it
does for pytest and every other script in this repo).
"""
import argparse
import datetime
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import create_engine

from app.sql_generator import generate_sql, LLMGenerationError
from app.sql_validator import validate_select_only, enforce_null_safe_ranking, SQLValidationError
from app.query_executor import execute_query, QueryExecutionError
from app.schema_fetcher import fetch_schema

from benchmarks.fixture_schema import build_fixture, SCHEMA_TEXT
from benchmarks.comparator import results_match
from benchmarks.loader import load_entries, verify_entries

RESULTS_DIR = Path(__file__).parent / "results"


def _make_mock_generate_sql(entries):
    """--mock mode: no network call at all. Looks up the entry for this
    exact question (across whichever sources this run loaded) and echoes
    back its own expected_sql (or a clarification response), so the
    harness's scoring/reporting logic can be verified completely
    independent of any live provider being reachable."""
    by_question = {e["question"]: e for e in entries}

    def _mock_generate_sql(question, schema_text, model=None, provider=None, **kwargs):
        entry = by_question.get(question)
        if entry is None:
            return {"sql": "", "needs_clarification": True, "clarification_question": "unknown",
                    "input_tokens": 0, "output_tokens": 0, "model": "mock", "provider": "mock"}
        if entry["expects_clarification"]:
            return {"sql": "", "needs_clarification": True, "clarification_question": "mock clarification",
                    "input_tokens": 10, "output_tokens": 5, "model": "mock", "provider": "mock"}
        return {"sql": entry["expected_sql"], "needs_clarification": False, "clarification_question": "",
                "input_tokens": 50, "output_tokens": 20, "model": "mock", "provider": "mock"}

    return _mock_generate_sql


def run_one(entry, engine, full_schema, schema_text, generate_fn, provider, model):
    result = {
        "id": entry["id"], "category": entry["category"], "question": entry["question"],
        "source": entry.get("source", "synthetic"), "has_execution_data": entry.get("has_execution_data", True),
        "expected_sql": entry["expected_sql"], "generated_sql": None, "executed_sql": None,
        "sql_validity": None, "execution_success": None, "result_correctness": None,
        "clarification_expected": entry["expects_clarification"], "clarification_actual": None,
        "clarification_correct": None, "input_tokens": None, "output_tokens": None,
        "latency_ms": None, "model_used": None, "provider_used": None, "error": None,
    }

    start = time.perf_counter()
    try:
        generation = generate_fn(entry["question"], schema_text, model=model, provider=provider)
    except LLMGenerationError as e:
        result["error"] = f"LLM call failed: {e}"
        result["latency_ms"] = int((time.perf_counter() - start) * 1000)
        return result
    result["latency_ms"] = int((time.perf_counter() - start) * 1000)

    result["input_tokens"] = generation.get("input_tokens")
    result["output_tokens"] = generation.get("output_tokens")
    result["model_used"] = generation.get("model")
    result["provider_used"] = generation.get("provider")
    result["clarification_actual"] = generation["needs_clarification"]
    result["clarification_correct"] = (generation["needs_clarification"] == entry["expects_clarification"])

    if entry["expects_clarification"]:
        # No SQL is expected for this question -- validity/execution/result
        # correctness genuinely don't apply, left as None rather than a
        # misleading True/False.
        return result

    if generation["needs_clarification"]:
        # The model asked for clarification on a question that DOES have a
        # real answer -- this counts against clarification_correct above
        # (already recorded), and there's no generated SQL to validate here.
        return result

    generated_sql = generation["sql"]
    result["generated_sql"] = generated_sql

    try:
        validate_select_only(generated_sql)
        result["sql_validity"] = True
    except SQLValidationError as e:
        result["sql_validity"] = False
        result["execution_success"] = False
        result["result_correctness"] = False
        result["error"] = f"Blocked by validator: {e}"
        return result

    # NULL-safe ranking (Layer 2 of the defense-in-depth fix for the
    # reported production bug -- see app/sql_validator.py). Applied here,
    # not just in the real app, so a REAL model run through this harness
    # actually exercises the same protection production gets: a naive
    # unguarded ranking query is silently corrected before execution (the
    # rewrite path) exactly as app/main.py's _validate_and_authorize does,
    # or -- for a shape too complex to safely auto-correct (see that
    # function's docstring) -- scored as a miss here, the harness's
    # equivalent of "this would have gone to SQL Repair in production".
    try:
        executed_sql = enforce_null_safe_ranking(generated_sql, full_schema)
    except SQLValidationError as e:
        result["sql_validity"] = False
        result["execution_success"] = False
        result["result_correctness"] = False
        result["error"] = f"Blocked by NULL-safe-ranking validator: {e}"
        return result
    result["executed_sql"] = executed_sql

    try:
        generated_result = execute_query(engine, executed_sql)
        result["execution_success"] = True
    except QueryExecutionError as e:
        result["execution_success"] = False
        result["result_correctness"] = False
        result["error"] = f"Execution failed: {e}"
        return result

    try:
        expected_result = execute_query(engine, entry["expected_sql"])
    except QueryExecutionError as e:
        # Should never happen -- loader.verify_entries() checks this ahead
        # of time -- but never let a bad "expected" answer crash the run.
        result["error"] = f"expected_sql itself failed to execute (dataset bug): {e}"
        return result

    if not entry.get("has_execution_data", True):
        # Schema-only fixture (Spider/BIRD in this environment -- see
        # external/*_adapter.py): both queries just ran against empty
        # tables, so "they returned the same (empty) rows" would be true
        # for almost ANY syntactically plausible query, not just a correct
        # one. Deliberately left None rather than reporting a comparison
        # that isn't actually trustworthy -- execution_success above still
        # reflects whether the SQL was valid against the real schema.
        result["result_correctness"] = None
        return result

    result["result_correctness"] = results_match(
        expected_result["rows"], generated_result["rows"], order_matters=entry["order_matters"]
    )
    return result


def run_benchmark(limit=None, category=None, provider=None, model=None, mock=False, delay=0.0, sources=None):
    entries, resolved_sources = load_entries(sources)

    failures = verify_entries(entries)
    if failures:
        print("REFUSING TO RUN: some entries have broken expected_sql:", file=sys.stderr)
        for id_, err in failures:
            print(f"  {id_}: {err}", file=sys.stderr)
        sys.exit(1)

    if category:
        entries = [e for e in entries if e["category"] == category]
    if limit:
        entries = entries[:limit]

    generate_fn = _make_mock_generate_sql(entries) if mock else generate_sql

    # One shared engine for the synthetic fixture (db_path=None), rebuilt
    # once for this run; external entries each carry their own db_path
    # (already-built by their adapter's load()), cached here by path so
    # entries sharing a database don't rebuild/reopen it per question.
    # full_schema (per engine) feeds enforce_null_safe_ranking (Layer 2) --
    # introspected once per engine via the exact same dialect-agnostic
    # fetch_schema() the real app uses, then cached alongside its engine.
    synthetic_engine = None
    engine_cache = {}
    schema_cache = {}

    def resolve_engine(entry):
        nonlocal synthetic_engine
        db_path = entry.get("db_path")
        if db_path is None:
            if synthetic_engine is None:
                fixture_path = build_fixture()
                synthetic_engine = create_engine(f"sqlite:///{fixture_path}")
            return synthetic_engine
        key = str(db_path)
        if key not in engine_cache:
            engine_cache[key] = create_engine(f"sqlite:///{key}")
        return engine_cache[key]

    def resolve_schema(engine):
        key = id(engine)
        if key not in schema_cache:
            schema_cache[key] = fetch_schema(engine)
        return schema_cache[key]

    results = []
    for i, entry in enumerate(entries):
        if i > 0 and delay:
            time.sleep(delay)
        engine = resolve_engine(entry)
        full_schema = resolve_schema(engine)
        schema_text = entry.get("schema_text") or SCHEMA_TEXT
        r = run_one(entry, engine, full_schema, schema_text, generate_fn, provider, model)
        results.append(r)
        if r["clarification_expected"]:
            status = "OK" if r["clarification_correct"] else "MISS"
        elif r["result_correctness"] is None:
            status = "N/A"  # has_execution_data=False -- not gradable, see run_one
        else:
            status = "OK" if r["result_correctness"] else "MISS"
        print(f"[{i+1}/{len(entries)}] {entry['id']:<12} {status:<5} [{entry.get('source','synthetic'):<9}] {entry['question'][:55]}")

    return results


def save_results(results, label=None):
    RESULTS_DIR.mkdir(exist_ok=True)
    label = label or datetime.datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    path = RESULTS_DIR / f"run_{label}.json"
    with open(path, "w") as f:
        json.dump(results, f, indent=2, default=str)
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--limit", type=int, default=None, help="Only run the first N questions (after --category filtering).")
    parser.add_argument("--category", default=None, choices=[
        "aggregation", "join", "nested_query", "date_filtering", "null_handling",
        "ranking", "group_by", "having", "window_function", "text_search",
        "ambiguous", "clarification_required", "invalid", "multi_table_reasoning",
    ], help="Only run questions in this category.")
    parser.add_argument("--provider", default=None, help="LLM provider override (default: this deployment's DEFAULT_LLM_PROVIDER).")
    parser.add_argument("--model", default=None, help="Model override.")
    parser.add_argument("--mock", action="store_true", help="No LLM calls -- verify the harness itself using each question's own expected answer.")
    parser.add_argument("--delay", type=float, default=0.0, help="Seconds to sleep between questions (use for rate-limited providers).")
    parser.add_argument("--label", default=None, help="Label for the results file (default: UTC timestamp).")
    parser.add_argument("--source", nargs="+", default=None,
                         choices=["synthetic", "spider", "bird", "wikisql", "public", "all"],
                         help="Which dataset(s) to run (default: synthetic only, i.e. this suite's "
                              "original, now 213-question, dataset). 'public' = spider+bird+wikisql. "
                              "'all' = synthetic+public. Pass multiple names to mix specific ones, "
                              "e.g. --source synthetic wikisql.")
    args = parser.parse_args()

    results = run_benchmark(limit=args.limit, category=args.category, provider=args.provider,
                            model=args.model, mock=args.mock, delay=args.delay, sources=args.source)
    path = save_results(results, label=args.label)
    print(f"\nSaved {len(results)} results to {path}")
    print("Run `python3 -m benchmarks.report <path>` to generate the summary report.")


if __name__ == "__main__":
    main()
