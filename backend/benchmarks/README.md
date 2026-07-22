# SQL-generation benchmark suite

A standing tool for measuring the accuracy of `app.sql_generator.generate_sql`
against a fixed, curated dataset — meant to be re-run after every future
roadmap change to see whether it actually moved the numbers, not just
whether it seemed like a good idea.

**This directory does not modify any application code.** Everything here
imports from `app/` (`generate_sql`, `validate_select_only`, `execute_query`)
and calls it exactly the way `chat_query` does, but nothing under `app/` was
edited to build this. It runs against a synthetic fixture database, never a
customer's real database, and pytest never collects anything from this
directory (`pytest.ini`'s `testpaths = tests` — the one exception is
`tests/test_benchmark_comparator.py`, a pure-function unit test with no
LLM/network dependency, which is a normal part of the `tests/` suite).

## What's in here

| File | Purpose |
|---|---|
| `fixture_schema.py` | Builds a small, realistic, fully-deterministic SQLite database (8 tables: departments, employees, customers, categories, products, orders, order_items, reviews) with real NULLs, real dates, real multi-table relationships — everything the dataset needs to have a genuine right answer. |
| `dataset.py` | 211 questions across all 14 required categories. Every `expected_sql` is checked to actually execute against the fixture via `verify_dataset()` — run `python3 -m benchmarks.dataset` any time to re-check this. |
| `comparator.py` | Execution-based correctness — compares what two queries **return**, not their SQL text (the same principle Spider/BIRD-style text-to-SQL benchmarks use). Column order and row order are both treated as insignificant unless the question is a ranking question, where row order **is** the answer. |
| `run_benchmark.py` | The runner. Calls the real `generate_sql` for each question, validates and executes the result against the fixture, and records everything. |
| `report.py` | Turns a results file into the summary report (accuracy, execution success, clarification accuracy, latency, tokens — overall and per category). |
| `results/` | Where run outputs land (`run_<label>.json`). Not gitignored — keep a run here any time you want a permanent baseline to diff future runs against. |

## Running it

From inside `backend/`:

```bash
# Full run against whatever provider this deployment defaults to
python3 -m benchmarks.run_benchmark --label baseline_2026_07

# Quick sanity check, 10 questions
python3 -m benchmarks.run_benchmark --limit 10

# One category only
python3 -m benchmarks.run_benchmark --category ranking

# A specific provider/model, and a delay between calls for a rate-limited one
python3 -m benchmarks.run_benchmark --provider gemini --model gemini-2.5-flash --delay 2

# Zero LLM calls at all -- verifies the harness itself (scoring/aggregation
# logic), useful after touching comparator.py or run_benchmark.py, costs
# nothing and needs no network
python3 -m benchmarks.run_benchmark --mock

# Then, for any run:
python3 -m benchmarks.report benchmarks/results/run_baseline_2026_07.json
```

## What "every future roadmap change" actually means here

Run this once now as your baseline (see the honest note below on why that
didn't happen in the sandbox this was built in), save the result under a
clear label, then after implementing the next roadmap item, run it again and
diff the two reports — overall AND per-category. A change aimed at
`null_handling` should move that category's numbers; if it doesn't, or if
some other category regressed, that's exactly the signal this tool exists
to surface before it reaches a real user.

## Honest limitations

- **No full live run has been completed against your production provider.**
  This was built in a sandboxed environment where Groq and OpenRouter (this
  product's actual default/fallback providers) are network-blocked entirely,
  and the one reachable provider (Gemini) is on a free tier whose quota was
  already partly used up earlier in this project's development and ran out
  again partway through a 6-question smoke test here. What **is** verified:
  a full 211-question **mock** run (feeding each question its own expected
  answer back, with zero network calls) scores 100% across every category,
  proving the grading/aggregation logic itself is correct end-to-end; a
  6-question **live** run against real Gemini got 3 genuine successes before
  hitting that quota wall, proving the real pipeline wiring works
  end-to-end too. Run the real, full benchmark yourself against your actual
  provider to get your first real baseline numbers.
- **Execution-result comparison, not semantic proof.** Two queries that
  happen to return the same rows on this fixture are treated as equivalent,
  even in the rare case they'd diverge on a different dataset (e.g. an
  aggregate that's only accidentally equal here). This is the same
  trade-off standard text-to-SQL execution-accuracy benchmarks make, not a
  gap unique to this implementation.
- **The "ambiguous" category is a judgment call.** These 15 questions were
  chosen because the schema genuinely supports 2+ concrete readings (e.g.
  "top customers" — by order count or by total spend?), matching the
  system prompt's own definition of when to ask for clarification. A model
  that reasonably resolves genuine vagueness without asking isn't
  necessarily wrong in the real world; this benchmark holds it to the
  stricter standard the product's own prompt asks for.
- **One fixed schema.** 8 tables, ~110 rows. Real customer schemas are
  bigger, messier, and less consistently named — this benchmark measures
  the SQL-generation pipeline's reasoning, not schema-linking/retrieval at
  scale (that's a different, larger effort if it's ever wanted).
