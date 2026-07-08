"""
Run this from inside the `backend` folder (same place as app_data.db), while
the backend does NOT need to be stopped:

    python export_logs.py

It creates `debug_log_export.txt` with every query that's been run — question,
generated SQL, status, error messages, user, timestamps. Send that file here
so the exact failure can be diagnosed instead of guessing from screenshots.
"""

import sqlite3
import datetime

DB_PATH = "app_data.db"
OUTPUT_PATH = "debug_log_export.txt"

conn = sqlite3.connect(DB_PATH)
conn.row_factory = sqlite3.Row
c = conn.cursor()

lines = []
lines.append(f"=== Debug log export — generated {datetime.datetime.now().isoformat()} ===\n")

# Users + roles (so it's clear who ran what)
lines.append("--- USERS ---")
for row in c.execute("SELECT id, name, email, \"group\" FROM users"):
    lines.append(f"  #{row['id']}  {row['name']} <{row['email']}>  role={row['group']}")
lines.append("")

# Connections
lines.append("--- CONNECTIONS ---")
for row in c.execute("SELECT id, name, db_type, database FROM connections"):
    lines.append(f"  #{row['id']}  {row['name']} ({row['db_type']}, db={row['database']})")
lines.append("")

# Access rules
lines.append("--- ACCESS RULES ---")
try:
    for row in c.execute("SELECT connection_id, table_name, column_name, rule_type, applies_to_group FROM access_rules"):
        lines.append(f"  conn#{row['connection_id']}  {row['table_name']}.{row['column_name']}  {row['rule_type']}  group={row['applies_to_group']}")
except sqlite3.OperationalError as e:
    lines.append(f"  (couldn't read: {e})")
lines.append("")

# Role capabilities
lines.append("--- ROLE CAPABILITIES ---")
try:
    for row in c.execute("SELECT connection_id, \"group\", table_name, can_view_reports, can_bulk_list, can_export FROM role_capabilities"):
        lines.append(f"  conn#{row['connection_id']}  group={row['group']}  table={row['table_name']}  "
                      f"reports={bool(row['can_view_reports'])}  bulk_list={bool(row['can_bulk_list'])}  export={bool(row['can_export'])}")
except sqlite3.OperationalError as e:
    lines.append(f"  (couldn't read: {e})")
lines.append("")

# User overrides
lines.append("--- USER OVERRIDES ---")
try:
    for row in c.execute("SELECT user_id, connection_id, table_name, can_view_reports, can_bulk_list, can_export FROM user_capability_overrides"):
        lines.append(f"  user#{row['user_id']}  conn#{row['connection_id']}  table={row['table_name']}  "
                      f"reports={row['can_view_reports']}  bulk_list={row['can_bulk_list']}  export={row['can_export']}")
except sqlite3.OperationalError as e:
    lines.append(f"  (couldn't read: {e})")
lines.append("")

# Identity mappings
lines.append("--- IDENTITY MAPPINGS ---")
try:
    for row in c.execute("SELECT user_id, connection_id, table_name, match_column, match_value FROM user_identity_map"):
        lines.append(f"  user#{row['user_id']}  conn#{row['connection_id']}  {row['table_name']}.{row['match_column']} = {row['match_value']}")
except sqlite3.OperationalError as e:
    lines.append(f"  (couldn't read: {e})")
lines.append("")

# The actual query history — the important part
lines.append("--- QUERY LOG (most recent last) ---")
try:
    for row in c.execute("""
        SELECT q.id, q.session_id, q.user_id, u.name AS user_name, u."group" AS user_group,
               q.question, q.generated_sql, q.status, q.error_message, q.row_count, q.created_at
        FROM queries q
        LEFT JOIN users u ON u.id = q.user_id
        ORDER BY q.created_at ASC
    """):
        lines.append(f"[{row['created_at']}] user={row['user_name']} (role={row['user_group']})")
        lines.append(f"  question: {row['question']}")
        lines.append(f"  status:   {row['status']}")
        if row['generated_sql']:
            lines.append(f"  sql:      {row['generated_sql']}")
        if row['error_message']:
            lines.append(f"  error:    {row['error_message']}")
        lines.append(f"  rows:     {row['row_count']}")
        lines.append("")
except sqlite3.OperationalError as e:
    lines.append(f"  (couldn't read: {e})")

conn.close()

with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
    f.write("\n".join(lines))

print(f"Written to {OUTPUT_PATH} — attach/paste this file's contents.")
