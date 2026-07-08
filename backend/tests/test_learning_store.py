"""Tests for app/learning_store.py."""
from app.learning_store import get_positive_examples, get_negative_examples, export_training_data, get_stats


def _seed(db_session, session_id, question, sql, status, feedback=None, corrected_sql=None):
    from app.models import QueryLog
    log = QueryLog(session_id=session_id, user_id=1, question=question, generated_sql=sql,
                    status=status, feedback=feedback, corrected_sql=corrected_sql)
    db_session.add(log)
    db_session.commit()
    return log


def test_positive_examples_only_includes_up_feedback_ok_status(db_session):
    sid = 1001
    _seed(db_session, sid, "good q", "SELECT 1", "ok", feedback="up")
    _seed(db_session, sid, "no feedback q", "SELECT 2", "ok", feedback=None)
    _seed(db_session, sid, "down feedback q", "SELECT 3", "ok", feedback="down")

    examples = get_positive_examples(db_session)
    questions = [e["question"] for e in examples]
    assert "good q" in questions
    assert "no feedback q" not in questions
    assert "down feedback q" not in questions


def test_negative_examples_includes_correction_flag(db_session):
    sid = 1002
    _seed(db_session, sid, "wrong q with fix", "SELECT bad", "error", feedback="down", corrected_sql="SELECT good")
    _seed(db_session, sid, "wrong q no fix", "SELECT bad2", "error", feedback="down", corrected_sql=None)

    examples = get_negative_examples(db_session)
    by_question = {e["question"]: e for e in examples}
    assert by_question["wrong q with fix"]["has_correction"] is True
    assert by_question["wrong q no fix"]["has_correction"] is False


def test_export_training_data_includes_positive_and_corrected_negative_only(db_session):
    sid = 1003
    _seed(db_session, sid, "positive example", "SELECT 1", "ok", feedback="up")
    _seed(db_session, sid, "corrected example", "SELECT bad", "error", feedback="down", corrected_sql="SELECT fixed")
    _seed(db_session, sid, "uncorrected negative", "SELECT bad2", "error", feedback="down", corrected_sql=None)

    exported = export_training_data(db_session)
    questions_and_sources = {e["question"]: e["source"] for e in exported}
    assert questions_and_sources.get("positive example") == "positive_feedback"
    assert questions_and_sources.get("corrected example") == "user_correction"
    # uncorrected negative has no verified-correct SQL to learn from — must be excluded
    assert "uncorrected negative" not in questions_and_sources


def test_get_stats_counts_correctly(db_session):
    sid = 1004
    _seed(db_session, sid, "q1", "SELECT 1", "ok", feedback="up")
    _seed(db_session, sid, "q2", "SELECT 2", "ok", feedback="up")
    _seed(db_session, sid, "q3", "SELECT 3", "error", feedback="down", corrected_sql="SELECT fixed")
    _seed(db_session, sid, "q4", "SELECT 4", "ok", feedback=None)

    stats = get_stats(db_session)
    assert stats["positive_feedback"] >= 2
    assert stats["negative_feedback"] >= 1
    assert stats["negative_with_correction"] >= 1
