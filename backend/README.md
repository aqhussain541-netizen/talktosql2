# Text-to-SQL Backend (Phase 1 MVP)

## Setup

```bash
python -m venv venv
venv\Scripts\activate        # Windows
# or: source venv/bin/activate   # Mac/Linux

pip install -r requirements.txt
```

Copy `.env.example` to `.env` and fill in:
- `ENCRYPTION_KEY` — generate with:
  `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
- `GROQ_API_KEY` — from https://console.groq.com/keys

## Run

```bash
uvicorn app.main:app --reload --port 8000
```

Visit `http://localhost:8000/docs` for interactive Swagger UI — every endpoint
can be tested from the browser before the frontend is wired up.

## What's implemented (Phase 1 MVP)

- `db_connector.py`   — connects to Postgres / MySQL / SQLite (SQL Server needs ODBC driver)
- `schema_fetcher.py` — introspects schema only (no row data), naive keyword-based
                         schema linking (upgrade path: embeddings, in schema_fetcher docstring)
- `sql_generator.py`  — Groq LLM call, forces JSON output, supports clarifying questions
- `sql_validator.py`  — SELECT-only gate, blocks destructive keywords and statement chaining
- `access_rules.py`   — column blocklist (stripped from LLM prompt) + basic row-level filter
- `query_executor.py` — runs with statement timeout + row limit
- `cache_manager.py`  — question-hash based cache with TTL
- `main.py`           — FastAPI endpoints wiring all of the above + audit logging

## Security notes (read before connecting a real production DB)

1. The DB user/password you enter for a connection should be a dedicated
   **read-only** role created on the client database (`GRANT SELECT` only).
   This app enforces SELECT-only at the application layer, but the database
   role is the real backstop.
2. Row-level security here is a simple query-wrapping approach for the MVP.
   For production, prefer native database RLS (Postgres `CREATE POLICY`,
   SQL Server Row-Level Security) — see comments in `access_rules.py`.
3. `ENCRYPTION_KEY` must be set in `.env` and kept the same across restarts,
   or previously saved connection passwords become undecryptable.

## Not yet built (see roadmap discussed in chat)

- Auth/login endpoints (users table exists, but no signup/JWT flow yet)
- Frontend wiring (pairs with the sql-chat-prototype.jsx UI already built)
- Semantic/embedding-based schema linking (Phase 2)
- Excel/PDF export, scheduled reports (Phase 3)
