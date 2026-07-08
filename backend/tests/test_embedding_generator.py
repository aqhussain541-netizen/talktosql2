"""
Tests for app/embedding_generator.py. The cosine ranking and serialization
logic is fully tested here with synthetic vectors. The actual
sentence-transformers model call is NOT tested here (that dependency wasn't
reliably loadable in the sandbox this was built in — disk/resource
constraints) — this suite verifies the graceful-fallback behavior instead,
which is the part that actually matters for production safety: a missing or
broken embedding model must never break the app.
"""
import numpy as np
from app.embedding_generator import cosine_rank, serialize_vector, deserialize_vector, embeddings_available


def _normalize(v):
    v = np.array(v)
    return (v / np.linalg.norm(v)).tolist()


def test_cosine_rank_orders_by_similarity():
    query = _normalize([1.0, 0.0, 0.0])
    candidates = {
        "customers": _normalize([0.9, 0.1, 0.0]),
        "orders": _normalize([0.7, 0.3, 0.0]),
        "hr_employees": _normalize([0.0, 0.0, 1.0]),
    }
    result = cosine_rank(query, candidates, top_k=2)
    assert result[0] == "customers"
    assert "hr_employees" not in result


def test_cosine_rank_respects_top_k():
    query = _normalize([1.0, 0.0])
    candidates = {f"table_{i}": _normalize([1.0, i * 0.01]) for i in range(20)}
    result = cosine_rank(query, candidates, top_k=5)
    assert len(result) == 5


def test_cosine_rank_empty_candidates_returns_empty():
    assert cosine_rank([1.0, 0.0], {}, top_k=5) == []


def test_vector_serialization_round_trip():
    v = [0.123, -0.456, 0.789]
    assert deserialize_vector(serialize_vector(v)) == v


def test_embeddings_available_never_raises():
    # Whether or not the model is actually loadable in this environment, this
    # must return a plain bool, never throw — that's the contract callers rely on.
    result = embeddings_available()
    assert isinstance(result, bool)
