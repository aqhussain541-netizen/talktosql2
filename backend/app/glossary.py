import re
from sqlalchemy.orm import Session
from app.models import BusinessGlossaryTerm


def list_terms(db: Session, connection_id: int) -> list[BusinessGlossaryTerm]:
    return db.query(BusinessGlossaryTerm).filter(
        BusinessGlossaryTerm.connection_id == connection_id
    ).order_by(BusinessGlossaryTerm.term).all()


def _term_variants(gt: BusinessGlossaryTerm) -> list[str]:
    """A glossary row's canonical term plus its comma-separated synonyms, all lowercased."""
    variants = [gt.term.strip().lower()]
    if gt.synonyms:
        variants += [s.strip().lower() for s in gt.synonyms.split(",") if s.strip()]
    return variants


def match_glossary_terms(question: str, terms: list[BusinessGlossaryTerm]) -> list[BusinessGlossaryTerm]:
    """
    Naive but effective MVP matching: word-boundary substring match of each term/synonym
    against the question. Good enough for short business phrases ("TPA", "claim status",
    "doctor income"); Phase 3 upgrade path is embedding-based fuzzy matching for typos
    and paraphrases the way find_relevant_tables() is already flagged for.
    """
    question_lower = question.lower()
    matched = []
    for gt in terms:
        for variant in _term_variants(gt):
            if not variant:
                continue
            # word-boundary check so "tpa" doesn't match inside an unrelated longer word
            if re.search(rf"\b{re.escape(variant)}\b", question_lower):
                matched.append(gt)
                break
    return matched


def glossary_to_prompt_string(matched: list[BusinessGlossaryTerm]) -> str:
    """
    Renders matched glossary entries as a compact block to inject into the LLM prompt,
    telling it exactly which real table/column a business term refers to instead of
    leaving it to guess or triggering a false "needs_clarification".
    """
    if not matched:
        return ""
    lines = ["BUSINESS GLOSSARY (use these mappings — they are authoritative for this question):"]
    for gt in matched:
        target = f"{gt.table_name}.{gt.column_name}" if gt.column_name else f"{gt.table_name} (whole table)"
        note = f" — {gt.description}" if gt.description else ""
        lines.append(f'- "{gt.term}" means {target}{note}')
    return "\n".join(lines)


def matched_table_names(matched: list[BusinessGlossaryTerm]) -> list[str]:
    """Table names referenced by matched glossary terms — used to force these tables
    into schema-linking even if the naive keyword matcher in find_relevant_tables()
    would otherwise miss them (e.g. question says "TPA" but table is "providers")."""
    return list({gt.table_name for gt in matched})
