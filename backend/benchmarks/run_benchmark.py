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
  validate_select_only, and execute_query from the real application code
  and calls them exactly as chat_query does, but never edits them.
- Does not touch any customer database. Every question runs against the
  synthetic fixture database in fixture_schema.py, rebuilt fresh on every
  invocation.
- Does not change any application configuration or behavior as a side
  effect of running -- it is a read-only consumer of the pipeline, the same
  relationship export_query_log.py has to a customer's app_data.db.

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
from app.sql_validator import validate_select_only, SQLValidationError
from app.query_executor import execute_query, QueryExecutionError

from benchmarks.fixture_schema import build_fixture, SCHEMA_TEXT
from benchmarks.dataset import DATASET, verify_dataset
from benchmarks.comparator import results_match

RESULTS_DIR = Path(__file__).parent / "results"


def _mock_generate_sql(question, schema_text, model=None, provider=None, **kwargs):
    """--mock mode: no network call at all. Looks up the dataset entry for
    this exact question and echoes back its own expected_sql (or a
    clarification response), so the harness's scoring/reporting logic can be
    verified completely independent of any live provider being reachable."""
    entry = next((e for e in DATASET if e["question"] == question), None)
    if entry is None:
        return {"sql": "", "needs_clarification": True, "clarification_question": "unknown",
                "input_tokens": 0, "output_tokens": 0, "model": "mock", "provider": "mock"}
    if entry["expects_clarification"]:
        return {"sql": "", "needs_clarification": True, "clarification_question": "mock clarification",
                "input_tokens": 10, "output_tokens": 5, "model": "mock", "provider": "mock"}
    return {"sql": entry["expected_sql"], "needs_clarification": False, "clarification_question": "",
            "input_tokens": 50, "output_tokens": 20, "model": "mock", "provider": "mock"}


def run_one(entry, engine, generate_fn, provider, model):
    result = {
        "id": entry["id"], "category": entry["category"], "question": entry["question"],
        "expected_sql": entry["expected_sql"], "generated_sql": None,
        "sql_validity": None, "execution_success": None, "result_correctness": None,
        "clarification_expected": entry["expects_clarification"], "clarification_actual": None,
        "clarification_correct": None, "input_tokens": None, "output_tokens": None,
        "latency_ms": None, "model_used": None, "provider_used": None, "error": None,
    }

    start = time.perf_counter()
    try:
        generation = generate_fn(entry["question"], SCHEMA_TEXT, model=model, provider=provider)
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

    try:
        generated_result = execute_query(engine, generated_sql)
        result["execution_success"] = True
    except QueryExecutionError as e:
        result["execution_success"] = False
        result["result_correctness"] = False
        result["error"] = f"Execution failed: {e}"
        return result

    try:
        expected_result = execute_query(engine, entry["expected_sql"])
    except QueryExecutionError as e:
        # Should never happen -- dataset.verify_dataset() checks this ahead
        # of time -- but never let a bad "expected" answer crash the run.
        result["error"] = f"expected_sql itself failed to execute (dataset bug): {e}"
        return result

    result["result_correctness"] = results_match(
        expected_result["rows"], generated_result["rows"], order_matters=entry["order_matters"]
    )
    return result


def run_benchmark(limit=None, category=None, provider=None, model=None, mock=False, delay=0.0):
    dataset_failures = verify_dataset()
    if dataset_failures:
        print("REFUSING TO RUN: the dataset itself has broken expected_sql entries:", file=sys.stderr)
        for id_, err in dataset_failures:
            print(f"  {id_}: {err}", file=sys.stderr)
        sys.exit(1)

    fixture_path = build_fixture()
    engine = create_engine(f"sqlite:///{fixture_path}")

    entries = DATASET
    if category:
        entries = [e for e in entries if e["category"] == category]
    if limit:
        entries = entries[:limit]

    generate_fn = _mock_generate_sql if mock else generate_sql

    results = []
    for i, entry in enumerate(entries):
        if i > 0 and delay:
            time.sleep(delay)
        r = run_one(entry, engine, generate_fn, provider, model)
        results.append(r)
        status = "OK" if (r["result_correctness"] or r["clarification_correct"]) else "MISS"
        print(f"[{i+1}/{len(entries)}] {entry['id']:<10} {status:<5} {entry['question'][:60]}")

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
    args = parser.parse_args()

    results = run_benchmark(limit=args.limit, category=args.category, provider=args.provider,
                            model=args.model, mock=args.mock, delay=args.delay)
    path = save_results(results, label=args.label)
    print(f"\nSaved {len(results)} results to {path}")
    print("Run `python3 -m benchmarks.report <path>` to generate the summary report.")


if __name__ == "__main__":
    main()
