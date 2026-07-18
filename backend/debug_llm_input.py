"""One-off diagnostic: dumps the exact LLM input for the same question under
two conditions — a fresh session (no prior turns, like a first-ever WhatsApp
message) vs. a session with one prior successful turn (like a web session
where the user already asked a broader question first) — to a log file."""
from app.conversation_context import build_context_block
from app.sql_generator import generate_sql, DEFAULT_SYSTEM_PROMPT
from app.prompt_builder import build_messages

schema_text = "TABLES:\nsalary(id INTEGER, teacher_name TEXT, amount REAL)\n"
question = "highest salary"

log_lines = []

def run_case(label, recent_turns):
    context_block = build_context_block(recent_turns)
    semantic_context = schema_text
    if context_block:
        semantic_context = f"{context_block}\n\n{semantic_context}"

    messages = build_messages(DEFAULT_SYSTEM_PROMPT, semantic_context, question)
    result = generate_sql(question, semantic_context, model="llama-3.1-8b-instant", provider="groq", system_prompt=DEFAULT_SYSTEM_PROMPT)

    log_lines.append(f"=== {label} ===")
    log_lines.append("--- USER MESSAGE SENT TO LLM ---")
    log_lines.append(messages[1]["content"])
    log_lines.append("--- GENERATED SQL ---")
    log_lines.append(result["sql"])
    log_lines.append("")

# Case 1: fresh session, no prior turns (like a brand-new WhatsApp chat)
run_case("FRESH SESSION (no prior turns) — simulates first WhatsApp message", [])

# Case 2: session with one prior successful turn (like a web session where
# the user asked a broader question first)
prior_turns = [{"question": "sab ki salary dikhao", "sql": "SELECT id, teacher_name, amount FROM salary LIMIT 500"}]
run_case("SESSION WITH PRIOR TURN — simulates web session after an earlier query", prior_turns)

output = "\n".join(log_lines)
with open("llm_input_debug.log", "w", encoding="utf-8") as f:
    f.write(output)

print(output)
