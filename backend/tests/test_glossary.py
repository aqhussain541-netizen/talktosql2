"""Tests for app/glossary.py — business term matching against a question."""
from app.glossary import match_glossary_terms, glossary_to_prompt_string, matched_table_names


class FakeTerm:
    """Lightweight stand-in for a BusinessGlossaryTerm ORM row, so these tests
    don't need a real DB session."""
    def __init__(self, term, synonyms=None, table_name="providers", column_name=None, description=None):
        self.term = term
        self.synonyms = synonyms
        self.table_name = table_name
        self.column_name = column_name
        self.description = description


def test_matches_exact_term():
    terms = [FakeTerm("TPA")]
    matched = match_glossary_terms("what is the TPA for this claim?", terms)
    assert len(matched) == 1


def test_matches_case_insensitively():
    terms = [FakeTerm("TPA")]
    matched = match_glossary_terms("tpa ka naam batao", terms)
    assert len(matched) == 1


def test_matches_synonym_not_just_canonical_term():
    terms = [FakeTerm("TPA", synonyms="third party administrator, insurer")]
    matched = match_glossary_terms("who is the insurer on this claim?", terms)
    assert len(matched) == 1


def test_does_not_match_unrelated_question():
    terms = [FakeTerm("TPA")]
    matched = match_glossary_terms("how many claims were filed last month?", terms)
    assert matched == []


def test_word_boundary_prevents_partial_word_match():
    # "TPA" should not match inside an unrelated longer word like "STPART"
    terms = [FakeTerm("tpa")]
    matched = match_glossary_terms("show me the stpart report", terms)
    assert matched == []


def test_glossary_to_prompt_string_includes_column_when_present():
    terms = [FakeTerm("TPA", table_name="providers", column_name="provider_name", description="the insurer")]
    text = glossary_to_prompt_string(terms)
    assert "providers.provider_name" in text
    assert "the insurer" in text


def test_glossary_to_prompt_string_whole_table_when_no_column():
    terms = [FakeTerm("TPA", table_name="providers", column_name=None)]
    text = glossary_to_prompt_string(terms)
    assert "whole table" in text


def test_glossary_to_prompt_string_empty_when_no_matches():
    assert glossary_to_prompt_string([]) == ""


def test_matched_table_names_dedupes():
    terms = [FakeTerm("TPA", table_name="providers"), FakeTerm("Insurer", table_name="providers")]
    assert matched_table_names(terms) == ["providers"]
