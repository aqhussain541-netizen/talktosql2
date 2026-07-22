from sqlalchemy import inspect
from sqlalchemy.engine import Engine


def fetch_schema(engine: Engine) -> dict:
    """
    Introspects the client DB structure only — table names, column names, types,
    nullability, and foreign keys. Never touches actual row data.
    Returns a dict shaped like:
    {
        "employees": {
            "columns": [{"name": "id", "type": "INTEGER", "nullable": False}, ...],
            "foreign_keys": [{"column": "dept_id", "references": "departments.id"}]
        },
        ...
    }

    "nullable" comes straight from SQLAlchemy's Inspector, which already
    normalizes this across every dialect this app supports (Postgres/MySQL/
    SQLite/MSSQL/Snowflake/BigQuery) — no per-database branching needed here.
    Defaults to True (assume nullable) on the rare column where the dialect
    driver doesn't report it, since app/sql_validator.py's null-safe-ranking
    check treats "nullable" as the reason to guard a ranking query, and
    silently skipping that guard on an unknown case would be the unsafe
    direction to default toward.
    """
    inspector = inspect(engine)
    schema = {}
    for table_name in inspector.get_table_names():
        columns = [
            {"name": col["name"], "type": str(col["type"]), "nullable": col.get("nullable", True)}
            for col in inspector.get_columns(table_name)
        ]
        fks = []
        for fk in inspector.get_foreign_keys(table_name):
            for local_col, remote_col in zip(fk.get("constrained_columns", []), fk.get("referred_columns", [])):
                fks.append({"column": local_col, "references": f"{fk['referred_table']}.{remote_col}"})

        # The real declared primary key (may be empty for a PK-less table, or
        # multi-column for a composite key — relationship_analyzer.py only acts
        # on the single-column case, same "safer to under-suggest" posture as
        # everything else there). Lets join detection recognize a foreign key
        # column that names the real PK (e.g. "product_sku" -> products.sku)
        # instead of only ever assuming the target's PK is literally "id".
        try:
            pk_constraint = inspector.get_pk_constraint(table_name)
            primary_key = list(pk_constraint.get("constrained_columns") or [])
        except Exception:
            primary_key = []

        schema[table_name] = {"columns": columns, "foreign_keys": fks, "primary_key": primary_key}
    return schema


def schema_to_prompt_string(schema: dict, relevant_tables: list[str] | None = None,
                             blocked_columns: dict[str, list[str]] | None = None) -> str:
    """
    Converts the schema dict into a compact text block for the LLM prompt.

    - relevant_tables: if provided, only these tables are included (schema-linking /
      RAG step for large DBs — keeps the prompt small and reduces hallucinated joins).
    - blocked_columns: {"employees": ["salary", "national_id"]} — these columns are
      OMITTED from the prompt entirely, so the LLM doesn't even know they exist.
      This is a first line of defense; the real enforcement still happens in
      sql_validator.py and at the DB role level.
    """
    blocked_columns = blocked_columns or {}
    lines = []
    tables = relevant_tables if relevant_tables else list(schema.keys())

    for table in tables:
        if table not in schema:
            continue
        blocked = set(blocked_columns.get(table, []))
        cols = [c for c in schema[table]["columns"] if c["name"] not in blocked]
        col_str = ", ".join(f"{c['name']} {c['type']}" for c in cols)
        lines.append(f"TABLE {table} ({col_str})")

        for fk in schema[table]["foreign_keys"]:
            lines.append(f"  FK: {table}.{fk['column']} -> {fk['references']}")

    return "\n".join(lines)


def find_relevant_tables(question: str, schema: dict, max_tables: int = 8) -> list[str]:
    """
    MVP-level schema linking: naive keyword overlap between the question and
    table/column names. Good enough for small-to-medium schemas.
    Phase 2 upgrade path: replace this with embedding similarity search
    (e.g. store table/column embeddings in Chroma/pgvector, retrieve top-k).
    """
    question_lower = question.lower()
    scored = []
    for table, meta in schema.items():
        score = 0
        if table.lower() in question_lower:
            score += 5
        for col in meta["columns"]:
            if col["name"].lower() in question_lower:
                score += 2
        scored.append((score, table))

    scored.sort(reverse=True)
    top = [t for score, t in scored if score > 0][:max_tables]

    # Fallback: if nothing matched by keyword, send everything (small DB assumption for MVP)
    return top if top else list(schema.keys())
