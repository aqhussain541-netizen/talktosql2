"""
Embedding Generator — optional upgrade path over the TF-IDF retriever in
schema_retriever.py. Real neural embeddings genuinely help with unanticipated
synonyms (e.g. "invoice" ~ "bill") that TF-IDF's exact-token-overlap can't
catch, and that the Business Glossary hasn't been curated to cover yet.

HONEST NOTE ON THIS IMPLEMENTATION: sentence-transformers depends on torch,
which is a substantial dependency (roughly 1GB+ installed). In the environment
this was built in, installing/running it hit real resource constraints (disk
space, a crash importing torch) that made it impossible to verify a live model
actually runs end-to-end here. Rather than claim a level of verification that
didn't happen, this module is written so that:
  - It NEVER breaks the app if the dependency is missing or fails to load —
    every entry point degrades to "embeddings unavailable" and the caller
    (schema_retriever.py) falls back to the already-thoroughly-tested TF-IDF path.
  - The caching/ranking logic around it (get_or_create_embeddings, cosine
    ranking) IS tested here, using deterministic fake vectors — that part of
    the code is verified; the actual sentence-transformers model call is not,
    and you should smoke-test EMBEDDINGS_ENABLED=true in your own environment
    before relying on it in production.
"""
import json
import numpy as np

_model = None
_model_load_failed = False


def _get_model():
    """Lazy-loads the embedding model on first use. Returns None (not an
    exception) if the dependency isn't installed or fails to load for any
    reason — callers treat None as "embeddings unavailable, fall back"."""
    global _model, _model_load_failed
    if _model is not None:
        return _model
    if _model_load_failed:
        return None
    try:
        from sentence_transformers import SentenceTransformer
        _model = SentenceTransformer("all-MiniLM-L6-v2")
        return _model
    except Exception:
        _model_load_failed = True
        return None


def embeddings_available() -> bool:
    return _get_model() is not None


def embed_texts(texts: list[str]) -> list[list[float]] | None:
    """Returns a list of embedding vectors (one per input text), or None if
    the embedding model isn't available — callers must handle the None case."""
    model = _get_model()
    if model is None:
        return None
    vectors = model.encode(texts, convert_to_numpy=True, normalize_embeddings=True)
    return vectors.tolist()


def cosine_rank(query_vector: list[float], candidate_vectors: dict[str, list[float]], top_k: int = 8) -> list[str]:
    """
    Ranks candidate_vectors (name -> vector) by cosine similarity to
    query_vector, returns the top_k names. Vectors are assumed pre-normalized
    (embed_texts already normalizes), so cosine similarity reduces to a dot
    product — this function itself has no dependency on the embedding model
    and is fully testable with synthetic vectors.
    """
    if not candidate_vectors:
        return []
    query = np.array(query_vector)
    names = list(candidate_vectors.keys())
    matrix = np.array([candidate_vectors[n] for n in names])
    scores = matrix @ query
    ranked = sorted(zip(scores.tolist(), names), reverse=True)
    return [name for _, name in ranked[:top_k]]


def serialize_vector(vector: list[float]) -> str:
    return json.dumps(vector)


def deserialize_vector(vector_json: str) -> list[float]:
    return json.loads(vector_json)
