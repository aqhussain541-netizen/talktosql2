from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity


def _table_document(table: str, meta: dict, description: str = "", glossary_terms: list[str] = None) -> str:
    """
    Builds the "document" that represents a table for retrieval purposes —
    table name, its column names, its confirmed business-purpose description
    (Semantic Layer), and any confirmed glossary terms that point at it. This is
    what makes retrieval smarter than pure keyword overlap: a question using
    business language ("insurer") can now match a table ("providers") even
    though the word "insurer" never appears in the schema itself, because the
    glossary term/description text is folded into the table's document.
    """
    parts = [table, table.replace("_", " ")]
    for col in meta.get("columns", []):
        parts.append(col["name"])
        parts.append(col["name"].replace("_", " "))
    if description:
        parts.append(description)
    if glossary_terms:
        parts.extend(glossary_terms)
    return " ".join(parts)


def build_table_embeddings(
    schema: dict,
    table_descriptions: dict[str, str] = None,
    glossary_terms_by_table: dict[str, list[str]] = None,
) -> dict[str, list[float]] | None:
    """
    Computes one embedding vector per table (same enriched "document" text used
    by the TF-IDF path — name + columns + description + glossary terms) for
    caching. Returns None if the embedding model isn't available (see
    embedding_generator.py) — caller should treat that as "stick with TF-IDF."

    This is meant to be called from an admin-triggered action (like
    analyze-relationships or profile-schema), NOT on every chat query — running
    a transformer model per-query would add real latency for no benefit once
    the vectors are cached.
    """
    from app.embedding_generator import embed_texts

    table_descriptions = table_descriptions or {}
    glossary_terms_by_table = glossary_terms_by_table or {}
    table_names = list(schema.keys())
    if not table_names:
        return {}

    documents = [
        _table_document(t, schema[t], table_descriptions.get(t, ""), glossary_terms_by_table.get(t, []))
        for t in table_names
    ]
    vectors = embed_texts(documents)
    if vectors is None:
        return None
    return dict(zip(table_names, vectors))


def retrieve_relevant_tables(
    question: str,
    schema: dict,
    table_descriptions: dict[str, str] = None,
    glossary_terms_by_table: dict[str, list[str]] = None,
    table_embeddings: dict[str, list[float]] = None,
    max_tables: int = 8,
    min_score: float = 0.05,
) -> list[str]:
    """
    Schema Retriever (RAG stage). Two backends:

    1. Embeddings (used only if table_embeddings is provided AND the embedding
       model actually loads — see embedding_generator.py) — genuine semantic
       similarity, catches unanticipated synonyms ("invoice" ~ "bill") that
       TF-IDF's token-overlap can't. This is the enterprise-grade path, but
       depends on a heavy optional dependency (sentence-transformers/torch)
       that may not be installed/loadable in every environment.
    2. TF-IDF (default, always available, zero extra dependencies) — the
       fallback whenever embeddings aren't available or table_embeddings is
       empty/None. Thoroughly tested; the safe default for any deployment that
       hasn't explicitly opted into the embeddings dependency.

    Any failure in the embeddings path (model not loaded, empty cache, a
    runtime error) transparently falls through to TF-IDF — this function
    always returns a usable result either way, never raises because of the
    embeddings backend specifically.
    """
    table_descriptions = table_descriptions or {}
    glossary_terms_by_table = glossary_terms_by_table or {}

    table_names = list(schema.keys())
    if not table_names:
        return []

    if table_embeddings:
        try:
            from app.embedding_generator import embed_texts, cosine_rank
            usable_embeddings = {t: v for t, v in table_embeddings.items() if t in schema}
            if usable_embeddings:
                question_vec = embed_texts([question])
                if question_vec is not None:
                    ranked = cosine_rank(question_vec[0], usable_embeddings, top_k=max_tables)
                    if ranked:
                        return ranked
        except Exception:
            pass  # fall through to TF-IDF below — embeddings are a best-effort upgrade, never a hard dependency

    documents = [
        _table_document(t, schema[t], table_descriptions.get(t, ""), glossary_terms_by_table.get(t, []))
        for t in table_names
    ]

    vectorizer = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5))
    try:
        doc_vectors = vectorizer.fit_transform(documents + [question])
    except ValueError:
        # Happens if the vectorizer ends up with an empty vocabulary (e.g. a
        # question that's only stopwords/punctuation) — fall back safely.
        return sorted(table_names)[:max_tables]

    question_vector = doc_vectors[-1]
    table_vectors = doc_vectors[:-1]
    scores = cosine_similarity(question_vector, table_vectors)[0]

    ranked = sorted(zip(scores, table_names), reverse=True)
    top = [name for score, name in ranked if score >= min_score][:max_tables]

    return top if top else sorted(table_names)[:max_tables]
