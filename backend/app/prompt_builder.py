import datetime


def build_messages(system_prompt: str, semantic_context: str, question: str, now: datetime.datetime | None = None) -> list[dict]:
    """
    The Prompt Builder: the single, testable place where the final prompt sent to
    the LLM gets assembled. Everything upstream (schema-linking, relationship
    analysis, business glossary, table descriptions) feeds INTO semantic_context
    (see app/semantic_layer.py::build_semantic_context) — this function's only job
    is combining that with the system prompt and the user's actual question in a
    fixed, predictable shape:

        System Prompt
        +
        Dynamic Schema Context (glossary + table purposes + schema + relationships,
                                  already filtered to the relevant/linked tables)
        +
        Current date (UTC)
        +
        User Question

    Kept deliberately dumb/pure (no DB calls, no LLM calls) so it's trivial to
    unit-test and to see exactly what the model receives for a given question.

    `now`: the timestamp the model is told is "right now", so a relative-date
    question ("this month", "last 7 days") is anchored to the real server
    clock instead of the model's own training-data notion of the current
    date — see DEFAULT_SYSTEM_PROMPT's date-grounding rule in
    app/sql_generator.py for the instruction that tells it to actually use
    this. Defaults to the real current time (UTC, matching every other
    timestamp in this codebase); callers that need a deterministic prompt for
    testing pass a fixed value instead.
    """
    if now is None:
        now = datetime.datetime.utcnow()
    current_date_line = f"CURRENT DATE (UTC): {now.strftime('%Y-%m-%d %H:%M:%S')}"

    user_prompt = f"""{semantic_context}

{current_date_line}

QUESTION:
{question}
"""
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
