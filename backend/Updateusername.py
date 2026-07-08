import sqlite3

conn = sqlite3.connect("app_data.db")
cursor = conn.cursor()

# Users dekhne ke liye
cursor.execute("SELECT * FROM users")
print(cursor.fetchall())

# Admin banane ke liye (email replace karo)
email = "khatnit12@gmail.com"

cursor.execute(
    'UPDATE users SET "group" = ? WHERE email = ?',
    ("admin", email)
)

conn.commit()

print("Rows updated:", cursor.rowcount)

conn.close()
