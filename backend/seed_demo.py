"""
Run this from inside the `backend` folder (same place you run `uvicorn` from):

    python seed_demo.py

It creates test.db with sample employees/departments/claims tables so you can
actually test the chat interface end-to-end. If your connection in the admin
UI used a different filename/path, edit DB_PATH below to match it exactly.
"""

import sqlite3
import os

DB_PATH = "test.db"  # must match the "database" field you entered in Admin > Add connection

if os.path.exists(DB_PATH):
    os.remove(DB_PATH)  # start fresh each time you run this

conn = sqlite3.connect(DB_PATH)
c = conn.cursor()

c.execute("""
CREATE TABLE departments (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    budget REAL
)
""")

c.execute("""
CREATE TABLE employees (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    dept_id INTEGER,
    salary REAL,
    manager_id INTEGER,
    FOREIGN KEY (dept_id) REFERENCES departments(id)
)
""")

c.execute("""
CREATE TABLE claims (
    id INTEGER PRIMARY KEY,
    patient_name TEXT NOT NULL,
    amount REAL,
    status TEXT,
    tpa_name TEXT,
    submitted_date TEXT
)
""")

c.executemany(
    "INSERT INTO departments (id, name, budget) VALUES (?, ?, ?)",
    [
        (1, "Underwriting", 500000),
        (2, "Claims Ops", 400000),
        (3, "NPHIES Integration", 350000),
        (4, "Support", 200000),
    ],
)

c.executemany(
    "INSERT INTO employees (id, name, dept_id, salary, manager_id) VALUES (?, ?, ?, ?, ?)",
    [
        (1, "Ahmed Rahman", 1, 18000, None),
        (2, "Fatima Sultana", 2, 14200, 1),
        (3, "Omar Khalid", 1, 18800, 1),
        (4, "Sara Ali", 3, 13600, 1),
        (5, "Yousef Nasser", 4, 9800, 2),
    ],
)

c.executemany(
    "INSERT INTO claims (id, patient_name, amount, status, tpa_name, submitted_date) VALUES (?, ?, ?, ?, ?, ?)",
    [
        (1, "Patient A", 4200, "approved", "Bupa Arabia", "2026-05-02"),
        (2, "Patient B", 1500, "rejected", "Tawuniya", "2026-05-04"),
        (3, "Patient C", 8700, "approved", "Bupa Arabia", "2026-05-10"),
        (4, "Patient D", 2200, "pending", "MedGulf", "2026-06-01"),
        (5, "Patient E", 5300, "rejected", "Tawuniya", "2026-06-03"),
    ],
)

conn.commit()
conn.close()

print(f"Seeded {DB_PATH} with departments, employees, and claims tables.")
print("Now go to Admin > Connections and click 'Test' on your connection, "
      "then re-select it from the top bar dropdown so the schema sidebar refreshes.")
