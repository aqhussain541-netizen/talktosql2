def build_messages(system_prompt: str, semantic_context: str, question: str) -> list[dict]:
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
        User Question

    Kept deliberately dumb/pure (no DB calls, no LLM calls) so it's trivial to
    unit-test and to see exactly what the model receives for a given question.
    """
    user_prompt = f"""{semantic_context}

QUESTION:
{question}
"""
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
