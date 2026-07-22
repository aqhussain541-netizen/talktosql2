"""
Unifies the synthetic dataset (dataset.py, 211 hand-written questions
against the local fixture_schema.py fixture) and the external public-
benchmark adapters (external/spider_adapter.py, external/bird_adapter.py,
external/wikisql_adapter.py) behind one entry point, so run_benchmark.py
can run any combination of them through the exact same pipeline and
report.py can produce Synthetic / Public / Combined comparison reports
from the results.

Every entry this returns -- synthetic or external -- carries the same
shape (see dataset.py's module docstring), including "source" and
"has_execution_data", so nothing downstream needs to know which dataset an
entry came from except when it explicitly wants to (report.py's by-source
breakdown).
"""
from sqlalchemy import create_engine

from app.query_executor import execute_query, QueryExecutionError

from benchmarks.dataset import DATASET
from benchmarks.fixture_schema import build_fixture as build_synthetic_fixture
from benchmarks.external import spider_adapter, bird_adapter, wikisql_adapter

SOURCES = ["synthetic", "spider", "bird", "wikisql"]
_ADAPTERS = {"spider": spider_adapter, "bird": bird_adapter, "wikisql": wikisql_adapter}


def expand_sources(requested):
    """"public" means every external dataset (spider+bird+wikisql, i.e.
    everything that ISN'T the synthetic dataset); "all" means literally
    everything. De-dupes while preserving the order sources were asked for."""
    expanded = []
    for s in requested:
        if s == "all":
            expanded += SOURCES
        elif s == "public":
            expanded += ["spider", "bird", "wikisql"]
        else:
            expanded.append(s)
    seen = set()
    out = []
    for s in expanded:
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


def load_entries(sources=None):
    """Returns (entries, resolved_sources) for the requested source list
    (default: synthetic only, matching this suite's original behavior
    before external-dataset support existed)."""
    resolved = expand_sources(sources or ["synthetic"])
    entries = []
    for s in resolved:
        if s == "synthetic":
            entries += DATASET
        elif s in _ADAPTERS:
            entries += _ADAPTERS[s].load()
        else:
            raise ValueError(
                f"Unknown benchmark source: {s!r} (expected one of "
                f"{SOURCES + ['public', 'all']})"
            )
    return entries, resolved


def verify_entries(entries):
    """Executes every non-None expected_sql against its own fixture (the
    shared synthetic fixture for entries with db_path=None, each external
    entry's own db_path otherwise) and returns a list of (id, error)
    failures. The same principle dataset.verify_dataset() already applies
    to the synthetic dataset alone, generalized here to cover whatever mix
    of sources a run actually requested -- a wrong "expected" answer, from
    any source, would silently make a correct model response look wrong."""
    failures = []
    engines = {}
    synthetic_path = None
    for e in entries:
        if e["expected_sql"] is None:
            continue
        db_path = e.get("db_path")
        if db_path is None:
            if synthetic_path is None:
                synthetic_path = build_synthetic_fixture()
            key = str(synthetic_path)
        else:
            key = str(db_path)
        if key not in engines:
            engines[key] = create_engine(f"sqlite:///{key}")
        try:
            execute_query(engines[key], e["expected_sql"])
        except QueryExecutionError as ex:
            failures.append((e["id"], str(ex)))
    return failures


if __name__ == "__main__":
    import sys
    sources = sys.argv[1:] or ["all"]
    entries, resolved = load_entries(sources)
    print(f"Loaded {len(entries)} entries from sources: {resolved}")
    failures = verify_entries(entries)
    if failures:
        print(f"{len(failures)} entries FAILED verification:")
        for id_, err in failures:
            print(f"  {id_}: {err}")
        sys.exit(1)
    print("All expected_sql entries executed cleanly.")
