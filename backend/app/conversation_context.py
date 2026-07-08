"""
Conversation Context — lets follow-up questions like "sirf Riyadh wale" or
"last month" resolve against the previous question/SQL in the same session,
instead of being treated as a standalone (and un-answerable-in-isolation) query.
"""


def build_context_block(recent_turns: list[dict], max_turns: int = 3) -> str:
    """
    recent_turns: list of {"question": str, "sql": str} dicts, OLDEST first,
    already limited by the caller to successful ("ok" status) turns only — a
    failed/blocked query shouldn't become context for interpreting a follow-up.

    Returns a formatted block to prepend to the prompt, or "" if there's no
    prior context (e.g. this is the first message in the session) — an empty
    conversation history should add nothing to the prompt, not an empty header.

    Deliberately only the last `max_turns` — including the entire session
    history would (a) grow the prompt unboundedly over a long conversation and
    (b) likely confuse the LLM with stale context from many questions ago that
    a "follow-up" almost never actually refers to.
    """
    if not recent_turns:
        return ""

    trimmed = recent_turns[-max_turns:]
    lines = ["CONVERSATION CONTEXT (previous questions in this session, most recent last — "
             "use this ONLY to resolve follow-up references like \"only the ones in Riyadh\" "
             "or \"last month\" to what they actually mean; do not repeat old filters unless "
             "the current question implies continuing them):"]
    for turn in trimmed:
        lines.append(f'- Q: "{turn["question"]}"')
        if turn.get("sql"):
            lines.append(f"  SQL: {turn['sql']}")
    return "\n".join(lines)


def get_recent_successful_turns(db, session_id: int, limit: int = 3) -> list[dict]:
    """
    Pulls the last `limit` successful (status == "ok") queries in a session
    from QueryLog, oldest first — ready to hand to build_context_block.
    Local import of QueryLog to avoid a circular import with models.py at
    module load time.
    """
    from app.models import QueryLog

    rows = (
        db.query(QueryLog)
        .filter(QueryLog.session_id == session_id, QueryLog.status == "ok")
        .order_by(QueryLog.created_at.desc())
        .limit(limit)
        .all()
    )
    rows.reverse()  # oldest first, matching build_context_block's expected order
    return [{"question": r.question, "sql": r.generated_sql} for r in rows]
