"""
Run this from inside the `backend` folder (same place as app_data.db):

    python promote_admin.py your@email.com

This updates an existing signed-up user's group/role to admin directly in the
app's own SQLite metadata database, so you don't have to delete and re-signup.

Sets role='org_admin' (admin of their own organization) — the multi-org
equivalent of the old single-tenant "admin". Use the app's super_admin-only
Organizations panel instead if you need platform-wide (cross-org) access.
"""

import sys
import sqlite3

if len(sys.argv) != 2:
    print("Usage: python promote_admin.py your@email.com")
    sys.exit(1)

email = sys.argv[1]

conn = sqlite3.connect("app_data.db")
c = conn.cursor()

c.execute("SELECT id, name, email, \"group\", role FROM users WHERE email = ?", (email,))
row = c.fetchone()

if not row:
    print(f"No user found with email: {email}")
    print("Existing users:")
    for r in c.execute("SELECT id, email, \"group\" FROM users"):
        print(" -", r)
else:
    user_id, name, found_email, group, role = row
    c.execute("UPDATE users SET \"group\" = 'admin', role = 'org_admin' WHERE id = ?", (user_id,))
    conn.commit()
    print(f"Promoted {name} ({found_email}) from group='{group}'/role='{role}' to group='admin'/role='org_admin'.")
    print("Log out and log back in on the frontend so the new role takes effect.")

conn.close()
