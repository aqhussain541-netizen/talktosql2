"""
Learning Store — consolidates the Feedback Loop's raw signal (QueryLog.feedback,
QueryLog.corrected_sql) into a clean, exportable shape for whatever comes next:
prompt tuning, glossary/relationship review priorities, or actual model
fine-tuning data. This module doesn't change system behavior by itself — it's
the raw material a human (or a future automated pipeline) acts on.
"""
from sqlalchemy.orm import Session


def get_positive_examples(db: Session, connection_id: int = None, limit: int = 200) -> list[dict]:
    """
    Confirmed-good question->SQL pairs (👍 feedback on a successful query) —
    the strongest signal available that a given phrasing was handled correctly.
    Good candidates for few-shot examples in the system prompt, or fine-tuning
    data if that's ever pursued.
    """
    from app.models import QueryLog, ChatSession

    query = db.query(QueryLog).filter(QueryLog.feedback == "up", QueryLog.status == "ok")
    if connection_id is not None:
        query = query.join(ChatSession, QueryLog.session_id == ChatSession.id).filter(ChatSession.connection_id == connection_id)
    rows = query.order_by(QueryLog.created_at.desc()).limit(limit).all()
    return [{"question": r.question, "sql": r.generated_sql, "created_at": r.created_at.isoformat()} for r in rows]


def get_negative_examples(db: Session, connection_id: int = None, limit: int = 200) -> list[dict]:
    """
    👎-flagged responses, with the user-supplied correction when they provided
    one. This is the actual worklist: each entry is either "the LLM got this
    wrong and here's the right answer" (corrected_sql present — highest value,
    a near-ready glossary/relationship/prompt fix) or "the LLM got this wrong,
    no correction given" (still useful to know WHAT kind of question fails,
    even without knowing the fix).
    """
    from app.models import QueryLog, ChatSession

    query = db.query(QueryLog).filter(QueryLog.feedback == "down")
    if connection_id is not None:
        query = query.join(ChatSession, QueryLog.session_id == ChatSession.id).filter(ChatSession.connection_id == connection_id)
    rows = query.order_by(QueryLog.created_at.desc()).limit(limit).all()
    return [
        {"question": r.question, "generated_sql": r.generated_sql, "corrected_sql": r.corrected_sql,
         "has_correction": bool(r.corrected_sql), "created_at": r.created_at.isoformat()}
        for r in rows
    ]


def export_training_data(db: Session, connection_id: int = None) -> list[dict]:
    """
    Combines positive examples and user-corrected negative examples into one
    consistent {"question", "sql", "source"} shape — ready to hand to a prompt
    few-shot section or a fine-tuning job. Negative examples WITHOUT a
    correction are deliberately excluded here (there's no verified-correct SQL
    to learn from) — use get_negative_examples separately to review those.
    """
    examples = []
    for ex in get_positive_examples(db, connection_id):
        examples.append({"question": ex["question"], "sql": ex["sql"], "source": "positive_feedback"})
    for ex in get_negative_examples(db, connection_id):
        if ex["corrected_sql"]:
            examples.append({"question": ex["question"], "sql": ex["corrected_sql"], "source": "user_correction"})
    return examples


def get_stats(db: Session, connection_id: int = None) -> dict:
    from app.models import QueryLog, ChatSession

    base = db.query(QueryLog)
    if connection_id is not None:
        base = base.join(ChatSession, QueryLog.session_id == ChatSession.id).filter(ChatSession.connection_id == connection_id)

    total = base.count()
    positive = base.filter(QueryLog.feedback == "up").count()
    negative = base.filter(QueryLog.feedback == "down").count()
    corrected = base.filter(QueryLog.feedback == "down", QueryLog.corrected_sql.isnot(None)).count()
    return {
        "total_queries": total,
        "positive_feedback": positive,
        "negative_feedback": negative,
        "negative_with_correction": corrected,
        "no_feedback": total - positive - negative,
    }
