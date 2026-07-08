"""Tests for app/conversation_context.py."""
from app.conversation_context import build_context_block, get_recent_successful_turns


def test_empty_history_returns_empty_string():
    assert build_context_block([]) == ""


def test_includes_prior_questions_and_sql():
    turns = [
        {"question": "top customers", "sql": "SELECT * FROM customers ORDER BY revenue DESC LIMIT 10"},
        {"question": "sirf Riyadh wale", "sql": "SELECT * FROM customers WHERE city='Riyadh' LIMIT 10"},
    ]
    block = build_context_block(turns)
    assert "top customers" in block
    assert "sirf Riyadh wale" in block
    assert "Riyadh" in block


def test_limits_to_max_turns():
    turns = [{"question": f"question {i}", "sql": f"SELECT {i}"} for i in range(10)]
    block = build_context_block(turns, max_turns=3)
    # Only the last 3 (7, 8, 9) should appear
    assert "question 9" in block
    assert "question 7" in block
    assert "question 0" not in block


def test_handles_turn_without_sql():
    turns = [{"question": "hello", "sql": None}]
    block = build_context_block(turns)
    assert "hello" in block


def test_get_recent_successful_turns_only_includes_ok_status(db_session):
    from app.models import QueryLog
    import datetime

    session_id = 99999
    db_session.add(QueryLog(session_id=session_id, user_id=1, question="good query", generated_sql="SELECT 1", status="ok"))
    db_session.add(QueryLog(session_id=session_id, user_id=1, question="blocked query", generated_sql="DROP TABLE x", status="blocked"))
    db_session.add(QueryLog(session_id=session_id, user_id=1, question="errored query", generated_sql="SELECT bad_col", status="error"))
    db_session.commit()

    turns = get_recent_successful_turns(db_session, session_id, limit=5)
    questions = [t["question"] for t in turns]
    assert "good query" in questions
    assert "blocked query" not in questions
    assert "errored query" not in questions
