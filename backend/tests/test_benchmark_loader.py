"""
Regression tests for benchmarks/loader.py -- the module that combines the
synthetic dataset and the three external adapters behind one entry point
for run_benchmark.py. Pure logic plus fixture-building against committed
sample data, no network/LLM dependency.
"""
from benchmarks.loader import expand_sources, load_entries, verify_entries, SOURCES


def test_expand_sources_public_shorthand():
    assert expand_sources(["public"]) == ["spider", "bird", "wikisql"]


def test_expand_sources_all_shorthand():
    assert expand_sources(["all"]) == SOURCES


def test_expand_sources_dedupes_preserving_order():
    assert expand_sources(["wikisql", "public", "wikisql"]) == ["wikisql", "spider", "bird"]


def test_expand_sources_passthrough_for_plain_names():
    assert expand_sources(["synthetic", "spider"]) == ["synthetic", "spider"]


def test_load_entries_defaults_to_synthetic_only():
    entries, resolved = load_entries()
    assert resolved == ["synthetic"]
    assert len(entries) == 213
    assert all(e["source"] == "synthetic" for e in entries)


def test_load_entries_combines_requested_sources():
    entries, resolved = load_entries(["synthetic", "wikisql"])
    assert resolved == ["synthetic", "wikisql"]
    sources_seen = {e["source"] for e in entries}
    assert sources_seen == {"synthetic", "wikisql"}
    assert len(entries) == 213 + 15


def test_load_entries_public_loads_all_three_external_adapters():
    entries, resolved = load_entries(["public"])
    assert resolved == ["spider", "bird", "wikisql"]
    assert len(entries) == 15 + 10 + 15
    assert all(e["source"] != "synthetic" for e in entries)


def test_load_entries_rejects_unknown_source():
    import pytest
    with pytest.raises(ValueError):
        load_entries(["not_a_real_source"])


def test_verify_entries_passes_on_real_datasets():
    entries, _ = load_entries(["all"])
    failures = verify_entries(entries)
    assert failures == []


def test_verify_entries_catches_a_broken_expected_sql():
    entries, _ = load_entries(["synthetic"])
    broken = dict(entries[0])
    broken["expected_sql"] = "SELECT * FROM this_table_does_not_exist"
    failures = verify_entries([broken])
    assert len(failures) == 1
    assert failures[0][0] == broken["id"]
