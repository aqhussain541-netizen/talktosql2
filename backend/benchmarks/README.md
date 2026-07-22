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
| `dataset.py` | 213 synthetic questions across all 14 required categories. Every `expected_sql` is checked to actually execute against the fixture via `verify_dataset()` — run `python3 -m benchmarks.dataset` any time to re-check this. |
| `external/` | Adapters that convert three public text-to-SQL benchmark datasets (Spider, BIRD, WikiSQL) into this suite's own entry format — see "External public benchmarks" below. |
| `loader.py` | Combines `dataset.py`'s synthetic entries with whichever `external/` adapters are requested into one list, behind `load_entries(sources)` — this is what `run_benchmark.py`'s `--source` flag drives. |
| `comparator.py` | Execution-based correctness — compares what two queries **return**, not their SQL text (the same principle Spider/BIRD-style text-to-SQL benchmarks use). Column order and row order are both treated as insignificant unless the question is a ranking question, where row order **is** the answer. |
| `run_benchmark.py` | The runner. Calls the real `generate_sql` for each question, validates and executes the result against that question's own fixture, and records everything. |
| `report.py` | Turns a results file into the summary report — Accuracy, SQL Validity, Execution Accuracy, Clarification Accuracy, average latency/tokens, and a Failure Categories breakdown, both overall and per category — plus, when the results file spans more than one dataset, separate **Synthetic / Public / Combined** report sections (see below). |
| `results/` | Where run outputs land (`run_<label>.json`). Not gitignored — keep a run here any time you want a permanent baseline to diff future runs against. Fixture `.db` files themselves (`benchmark_fixture.db`, `external/_fixture_cache/`) ARE gitignored — they're rebuilt fresh from code/sample data every run. |

## External public benchmarks (Spider / BIRD / WikiSQL)

`external/` adds three adapters that convert a slice of well-known public
text-to-SQL benchmarks into the exact entry shape `dataset.py` already uses,
so they run through the identical `run_benchmark.py` → `report.py` pipeline.
**What's real data varies per dataset** — this environment's network policy
allows plain `raw.githubusercontent.com` file fetches but blocks GitHub
Pages sites and Hugging Face, which is where each dataset actually hosts
its row-level data:

| Dataset | Questions | Real data? | `has_execution_data` | Why |
|---|---|---|---|---|
| **Spider** | 15 (`SPIDER-01`..`15`, 2 real databases: `concert_singer`, `pets_1`) | Real questions + real gold SQL + real schema (fetched from `taoyds/spider`'s GitHub repo) | `False` | Spider's actual per-database SQLite files with real rows are hosted via a Yale Google Drive link (`yale-lily.github.io`), blocked (403) from this environment. Fixtures are schema-only (real tables/columns/FKs, zero rows) — still enough to check SQL validity and whether the generated SQL executes against the real schema, just not enough to grade whether the *answer* is right. |
| **WikiSQL** | 15 (`WIKISQL-01`..`15`, 14 real Wikipedia tables) | Real questions + real `{sel, agg, conds}` + real row data (fetched from `salesforce/WikiSQL`'s GitHub repo) | `True` | WikiSQL's real dev-split data, including actual rows, is a plain repo file and downloads fine. Fixtures are rebuilt with the **real header names** (`sanitize_identifier()`), not WikiSQL's own official `.db` files, which anonymize every column to `col0..colN`. Two real-data quirks this adapter corrects for — see `wikisql_adapter.py`'s docstring — condition values are sometimes lowercased relative to the real cell text (fixed with `COLLATE NOCASE`, matching WikiSQL's own case-insensitive evaluator) and "real"-typed cells sometimes contain thousands-separated text like `"21,500"` (comma-stripped before insertion so aggregates compute correctly). |
| **BIRD** | 10 (`BIRD-01`..`10`, synthetic `school_finance_synthetic` db) | **Synthetic, NOT real BIRD data** — BIRD's actual data (33.4GB) is Google-Drive-gated via `bird-bench.github.io`, and every path tried returned 403; only `bird/README.md` is reachable in the `AlibabaResearch/DAMO-ConvAI` repo | `False` | Hand-authored in BIRD's exact documented shape (`db_id`/`question`/`evidence`/`SQL`, including the `evidence` external-knowledge-hint field Spider/WikiSQL don't have), against an invented schema — format-accurate, not a substitute for real BIRD questions. If real BIRD data becomes reachable later, only `bird_adapter.py`'s `load()` needs to change. |

Every entry, real or schema-only, was individually verified to actually
execute against its own fixture before being committed (`loader.verify_entries()`,
also exercised by `tests/test_benchmark_loader.py` and
`tests/test_benchmark_external.py`) — and every WikiSQL entry's answer was
checked against the real row data, not just "ran without error" (see that
adapter's real-answer spot-checks in `test_benchmark_external.py`).

### Running a subset

```bash
python3 -m benchmarks.run_benchmark --source synthetic            # default, unchanged from before
python3 -m benchmarks.run_benchmark --source public --mock         # spider + bird + wikisql only
python3 -m benchmarks.run_benchmark --source spider bird wikisql   # same, spelled out
python3 -m benchmarks.run_benchmark --source all --label combined_2026_07
```

`report.py` then looks at each result's `source` field and prints whichever
of **Synthetic / Public / Combined** sections actually apply to that
results file — a `--source all` run produces all three in one report,
each with its own Accuracy/SQL Validity/Execution Accuracy/Clarification
Accuracy/latency/tokens/Failure Categories breakdown (Public also gets a
by-source sub-breakdown: Spider vs. BIRD vs. WikiSQL).

**Accuracy is computed only over gradable questions.** Spider/BIRD entries
have `has_execution_data=False` — comparing two queries against an empty
schema-only fixture would trivially "match" (both return nothing)
regardless of whether the generated SQL is actually correct, so those
entries are excluded from the Accuracy denominator entirely rather than
counted as either a pass or a fail. They still count toward SQL Validity
and Execution Accuracy, which don't need real rows to be meaningful.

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
