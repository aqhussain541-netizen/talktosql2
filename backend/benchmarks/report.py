#!/usr/bin/env python3
"""
Turns a results file from run_benchmark.py into the summary report:
Accuracy %, Execution success %, Clarification accuracy %, average latency,
average token usage -- overall and broken down per category, so a future
roadmap change's effect on (say) just the null_handling category is visible
even if the overall number barely moves.

METRIC DEFINITIONS (fixed here so every future run is comparable):
- Accuracy %: of questions where SQL was expected (clarification_expected
  is False), the fraction where result_correctness is True. A question
  where the model wrongly asked for clarification, or where the SQL was
  blocked/errored, counts as NOT accurate here -- this is the "did it get
  the right answer" number.
- Execution success %: of questions where SQL was expected, the fraction
  where the generated SQL actually ran without error -- REGARDLESS of
  whether the result was correct. Distinguishes "it ran" from "it was
  right", the same distinction QueryLog.status makes in production
  (status=ok vs status=error/blocked).
- Clarification accuracy %: of questions where clarification was expected
  (ambiguous / no schema match / destructive / off-topic), the fraction
  where the model actually returned needs_clarification=True.
- Over-clarification rate: of questions where SQL WAS expected, the
  fraction where the model asked for clarification anyway (a false
  positive in the other direction -- not one of the four requested
  metrics, but cheap to compute from the same data and directly relevant
  to judging few-shot/prompt changes).
- Average latency / average token usage: plain means over every question
  that got as far as making an LLM call (has a non-null value).

Usage: python3 -m benchmarks.report benchmarks/results/run_<label>.json
"""
import argparse
import json
import sys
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

    accuracy = _pct(sum(1 for r in sql_expected if r["result_correctness"] is True), len(sql_expected))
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
        "accuracy_pct": accuracy,
        "execution_success_pct": execution_success,
        "clarification_accuracy_pct": clarification_accuracy,
        "over_clarification_pct": over_clarification,
        "avg_latency_ms": _mean(all_latencies),
        "avg_token_usage": _mean(all_tokens),
    }


def summarize_by_category(results: list[dict]) -> dict:
    categories = sorted(set(r["category"] for r in results))
    return {cat: summarize([r for r in results if r["category"] == cat]) for cat in categories}


def print_report(results: list[dict]):
    overall = summarize(results)
    by_category = summarize_by_category(results)

    print("=" * 72)
    print("BENCHMARK REPORT")
    print("=" * 72)
    print(f"Total questions: {overall['total_questions']}  "
          f"({overall['sql_expected_count']} expecting SQL, "
          f"{overall['clarification_expected_count']} expecting clarification)")
    print()
    print(f"Accuracy (correct result, of SQL-expected questions): {overall['accuracy_pct']}%")
    print(f"Execution success (ran without error, of SQL-expected):  {overall['execution_success_pct']}%")
    print(f"Clarification accuracy (of clarification-expected):      {overall['clarification_accuracy_pct']}%")
    print(f"Over-clarification (asked for clarification when SQL was expected): {overall['over_clarification_pct']}%")
    print(f"Average latency: {overall['avg_latency_ms']} ms")
    print(f"Average token usage (input+output): {overall['avg_token_usage']}")
    print()
    print("-" * 72)
    print("BY CATEGORY")
    print("-" * 72)
    header = f"{'category':<24}{'accuracy':>10}{'exec ok':>10}{'clarif':>10}{'lat(ms)':>10}{'tokens':>9}"
    print(header)
    for cat, s in by_category.items():
        print(
            f"{cat:<24}"
            f"{_fmt(s['accuracy_pct']):>10}"
            f"{_fmt(s['execution_success_pct']):>10}"
            f"{_fmt(s['clarification_accuracy_pct']):>10}"
            f"{_fmt(s['avg_latency_ms']):>10}"
            f"{_fmt(s['avg_token_usage']):>9}"
        )
    print("=" * 72)

    return {"overall": overall, "by_category": by_category}


def _fmt(v):
    return "n/a" if v is None else str(v)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("results_path", help="Path to a run_*.json file produced by run_benchmark.py")
    parser.add_argument("--json-out", default=None, help="Also write the report as JSON to this path.")
    args = parser.parse_args()

    with open(args.results_path) as f:
        results = json.load(f)

    report = print_report(results)

    if args.json_out:
        with open(args.json_out, "w") as f:
            json.dump(report, f, indent=2)
        print(f"\nReport also written to {args.json_out}")


if __name__ == "__main__":
    main()
