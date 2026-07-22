#!/usr/bin/env python3
"""
Turns a results file from run_benchmark.py into the summary report:
Accuracy %, Execution success %, Clarification accuracy %, average latency,
average token usage -- overall and broken down per category, so a future
roadmap change's effect on (say) just the null_handling category is visible
even if the overall number barely moves.

METRIC DEFINITIONS (fixed here so every future run is comparable):
- Accuracy %: of GRADABLE SQL-expected questions (result_correctness is
  computable -- see has_execution_data below), the fraction where
  result_correctness is True. A question where the model wrongly asked for
  clarification, or where the SQL was blocked/errored, counts as NOT
  accurate here -- this is the "did it get the right answer" number.
- SQL validity %: of ALL SQL-expected questions, the fraction where the
  generated SQL passed validate_select_only (SELECT-only, no blocked
  keywords) -- this applies even to questions with no real row data
  (Spider/BIRD in this environment), since validity doesn't depend on rows.
- Execution accuracy % (dict key: execution_success_pct, kept stable from
  before external-dataset support existed): of all SQL-expected questions,
  the fraction where the generated SQL actually ran without error against
  its real schema -- REGARDLESS of whether the result was correct.
  Distinguishes "it ran" from "it was right", the same distinction
  QueryLog.status makes in production (status=ok vs status=error/blocked).
- Gradable / non-gradable: has_execution_data=False entries (Spider/BIRD
  here -- schema-only fixtures, no real rows reachable, see
  external/*_adapter.py) are EXCLUDED from the accuracy denominator, not
  counted as failures -- comparing two queries' results against empty
  tables would trivially "match" regardless of correctness, so counting
  that as either a pass or a fail would misrepresent the model. They still
  count in sql_validity_pct/execution_success_pct, which don't need rows.
- Clarification accuracy %: of questions where clarification was expected
  (ambiguous / no schema match / destructive / off-topic), the fraction
  where the model actually returned needs_clarification=True.
- Over-clarification rate: of questions where SQL WAS expected, the
  fraction where the model asked for clarification anyway (a false
  positive in the other direction -- not one of the requested metrics, but
  cheap to compute from the same data and directly relevant to judging
  few-shot/prompt changes).
- Failure categories: every non-correct, non-N/A result bucketed into WHY
  it failed (see categorize_failure()) -- validator_blocked / execution_error
  / wrong_result / missed_clarification / unexpected_clarification /
  llm_call_failed / unknown. Lets a report answer "is this regression
  mostly wrong answers, or mostly the model refusing to answer?" instead of
  just a lower accuracy number.
- Average latency / average token usage: plain means over every question
  that got as far as making an LLM call (has a non-null value).

REPORT SCOPES -- Synthetic / Public / Combined
------------------------------------------------
Every result carries a "source" field ("synthetic" | "spider" | "bird" |
"wikisql", added by benchmarks/loader.py -- see dataset.py and
external/*_adapter.py). print_scoped_reports() below splits whatever
results file it's given by that field and prints whichever of these three
sections actually apply:
    SYNTHETIC BENCHMARK REPORT  -- source == "synthetic" only
    PUBLIC BENCHMARK REPORT     -- source in {spider, bird, wikisql},
                                    plus a by-source breakdown
    COMBINED BENCHMARK REPORT   -- everything together (only shown when
                                    BOTH synthetic and public results are
                                    present in the same file)
A run_benchmark.py invocation with --source synthetic (the default)
produces only a Synthetic section; --source public only a Public section;
--source all produces all three in one report.

Usage: python3 -m benchmarks.report benchmarks/results/run_<label>.json
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path


def _pct(numerator, denominator):
    if denominator == 0:
        return None
    return round(100 * numerator / denominator, 1)


def _mean(values):
    values = [v for v in values if v is not None]
    if not values:
        return None
    return round(sum(values) / len(values), 1)


def summarize(results: list[dict]) -> dict:
    sql_expected = [r for r in results if not r["clarification_expected"]]
    clarification_expected = [r for r in results if r["clarification_expected"]]
    gradable = [r for r in sql_expected if r.get("has_execution_data", True) is not False]
    non_gradable_count = len(sql_expected) - len(gradable)

    accuracy = _pct(sum(1 for r in gradable if r["result_correctness"] is True), len(gradable))
    sql_validity = _pct(sum(1 for r in sql_expected if r["sql_validity"] is True), len(sql_expected))
    execution_success = _pct(sum(1 for r in sql_expected if r["execution_success"] is True), len(sql_expected))
    clarification_accuracy = _pct(sum(1 for r in clarification_expected if r["clarification_correct"] is True), len(clarification_expected))
    over_clarification = _pct(sum(1 for r in sql_expected if r["clarification_actual"] is True), len(sql_expected))

    all_latencies = [r["latency_ms"] for r in results]
    all_tokens = [
        (r["input_tokens"] or 0) + (r["output_tokens"] or 0)
        for r in results if r["input_tokens"] is not None
    ]

    return {
        "total_questions": len(results),
        "sql_expected_count": len(sql_expected),
        "clarification_expected_count": len(clarification_expected),
        "gradable_count": len(gradable),
        "non_gradable_count": non_gradable_count,
        "accuracy_pct": accuracy,
        "sql_validity_pct": sql_validity,
        "execution_success_pct": execution_success,
        "clarification_accuracy_pct": clarification_accuracy,
        "over_clarification_pct": over_clarification,
        "avg_latency_ms": _mean(all_latencies),
        "avg_token_usage": _mean(all_tokens),
    }


def summarize_by_category(results: list[dict]) -> dict:
    categories = sorted(set(r["category"] for r in results))
    return {cat: summarize([r for r in results if r["category"] == cat]) for cat in categories}


def summarize_by_source(results: list[dict]) -> dict:
    sources = sorted(set(r.get("source", "synthetic") for r in results))
    return {src: summarize([r for r in results if r.get("source", "synthetic") == src]) for src in sources}


def categorize_failure(r: dict):
    """Returns None if this result was fully correct (or correctly
    clarified, or is a non-gradable N/A that isn't the model's fault),
    otherwise one short label for WHY it failed."""
    if r["clarification_expected"]:
        return None if r["clarification_correct"] else "missed_clarification"
    error = r.get("error") or ""
    if error.startswith("LLM call failed"):
        return "llm_call_failed"
    if r["clarification_actual"] is True:
        return "unexpected_clarification"
    if r["sql_validity"] is False:
        return "validator_blocked"
    if r["execution_success"] is False:
        return "execution_error"
    if r["result_correctness"] is False:
        return "wrong_result"
    if r["result_correctness"] is None:
        return None  # has_execution_data=False -- not gradable, not a failure
    if r["result_correctness"] is True:
        return None
    return "unknown"


def failure_categories(results: list[dict]) -> dict:
    counts = Counter(categorize_failure(r) for r in results)
    counts.pop(None, None)
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))


def print_report(results: list[dict], title: str = "BENCHMARK REPORT"):
    overall = summarize(results)
    by_category = summarize_by_category(results)

    print("=" * 72)
    print(title)
    print("=" * 72)
    print(f"Total questions: {overall['total_questions']}  "
          f"({overall['sql_expected_count']} expecting SQL, "
          f"{overall['clarification_expected_count']} expecting clarification)")
    if overall["non_gradable_count"]:
        print(f"  -- {overall['non_gradable_count']} of those SQL-expected questions have no real "
              f"row data to grade result correctness against (schema-only fixture); "
              f"excluded from Accuracy, still counted in SQL Validity / Execution Accuracy.")
    print()
    print(f"Accuracy (correct result, of {overall['gradable_count']} gradable SQL-expected questions): {overall['accuracy_pct']}%")
    print(f"SQL Validity (passed validate_select_only, of SQL-expected):    {overall['sql_validity_pct']}%")
    print(f"Execution Accuracy (ran without error, of SQL-expected):        {overall['execution_success_pct']}%")
    print(f"Clarification accuracy (of clarification-expected):             {overall['clarification_accuracy_pct']}%")
    print(f"Over-clarification (asked for clarification when SQL was expected): {overall['over_clarification_pct']}%")
    print(f"Average latency: {overall['avg_latency_ms']} ms")
    print(f"Average tokens (input+output): {overall['avg_token_usage']}")
    print()
    print("-" * 72)
    print("BY CATEGORY")
    print("-" * 72)
    _print_group_table(by_category)
    print("=" * 72)

    return {"overall": overall, "by_category": by_category}


def _print_group_table(groups: dict):
    header = f"{'':<24}{'accuracy':>10}{'validity':>10}{'exec ok':>10}{'clarif':>10}{'lat(ms)':>10}{'tokens':>9}"
    print(header)
    for name, s in groups.items():
        print(
            f"{name:<24}"
            f"{_fmt(s['accuracy_pct']):>10}"
            f"{_fmt(s['sql_validity_pct']):>10}"
            f"{_fmt(s['execution_success_pct']):>10}"
            f"{_fmt(s['clarification_accuracy_pct']):>10}"
            f"{_fmt(s['avg_latency_ms']):>10}"
            f"{_fmt(s['avg_token_usage']):>9}"
        )


def _print_failure_categories(results: list[dict]):
    print("-" * 72)
    print("FAILURE CATEGORIES")
    print("-" * 72)
    fc = failure_categories(results)
    if not fc:
        print("  (none)")
    for cat, count in fc.items():
        print(f"  {cat:<28}{count}")
    return fc


def print_scoped_reports(results: list[dict]) -> dict:
    """Splits `results` by source and prints whichever of the Synthetic /
    Public / Combined sections actually apply -- see this module's
    docstring for exactly what each section covers."""
    synthetic_results = [r for r in results if r.get("source", "synthetic") == "synthetic"]
    public_results = [r for r in results if r.get("source", "synthetic") in ("spider", "bird", "wikisql")]

    report = {}

    if synthetic_results:
        report["synthetic"] = print_report(synthetic_results, title="SYNTHETIC BENCHMARK REPORT")
        report["synthetic"]["failure_categories"] = _print_failure_categories(synthetic_results)
        print()

    if public_results:
        report["public"] = print_report(public_results, title="PUBLIC BENCHMARK REPORT (Spider + BIRD + WikiSQL)")
        by_source = summarize_by_source(public_results)
        print("-" * 72)
        print("PUBLIC, BY SOURCE")
        print("-" * 72)
        _print_group_table(by_source)
        print("=" * 72)
        report["public"]["by_source"] = by_source
        report["public"]["failure_categories"] = _print_failure_categories(public_results)
        print()

    if synthetic_results and public_results:
        report["combined"] = print_report(results, title="COMBINED BENCHMARK REPORT (Synthetic + Public)")
        by_source = summarize_by_source(results)
        print("-" * 72)
        print("COMBINED, BY SOURCE")
        print("-" * 72)
        _print_group_table(by_source)
        print("=" * 72)
        report["combined"]["by_source"] = by_source
        report["combined"]["failure_categories"] = _print_failure_categories(results)

    if not synthetic_results and not public_results:
        # Defensive fallback -- should never happen with a real results file.
        report["overall"] = print_report(results, title="BENCHMARK REPORT")
        report["failure_categories"] = _print_failure_categories(results)

    return report


def _fmt(v):
    return "n/a" if v is None else str(v)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("results_path", help="Path to a run_*.json file produced by run_benchmark.py")
    parser.add_argument("--json-out", default=None, help="Also write the report as JSON to this path.")
    args = parser.parse_args()

    with open(args.results_path) as f:
        results = json.load(f)

    report = print_scoped_reports(results)

    if args.json_out:
        with open(args.json_out, "w") as f:
            json.dump(report, f, indent=2)
        print(f"\nReport also written to {args.json_out}")


if __name__ == "__main__":
    main()
