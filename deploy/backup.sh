#!/bin/bash
# Daily backup of app_data.db (users, saved connections + encrypted passwords,
# glossary, relationships, audit logs — everything that isn't the customer's
# own database). Run via cron; see the crontab line at the bottom of this file.
set -euo pipefail

# ---- Adjust these two paths for your server ----
DB_PATH="/opt/textsql/backend/app_data.db"
BACKUP_DIR="/opt/textsql/backups"
# -------------------------------------------------

TIMESTAMP=$(date +%Y%m%d_%H%M%S)
mkdir -p "$BACKUP_DIR"

# Use SQLite's own backup command rather than `cp` — this is safe to run even
# while the app is live and writing to the DB (cp on a live SQLite file can
# copy it mid-write and produce a corrupt backup; sqlite3 .backup takes a
# proper consistent snapshot).
sqlite3 "$DB_PATH" ".backup '${BACKUP_DIR}/app_data_${TIMESTAMP}.db'"

# Compress to save space
gzip "${BACKUP_DIR}/app_data_${TIMESTAMP}.db"

# Keep the last 30 days of backups, delete anything older
find "$BACKUP_DIR" -name "app_data_*.db.gz" -mtime +30 -delete

echo "[$(date)] Backup complete: app_data_${TIMESTAMP}.db.gz"

# ---- Crontab entry (run: crontab -e) ----
# Daily at 3 AM server time:
# 0 3 * * * /opt/textsql/backend/backup.sh >> /opt/textsql/backups/backup.log 2>&1
#
# IMPORTANT: this backs up your app's OWN database (users/connections/logs) —
# it does NOT back up the customer's actual insurance/claims database. That's
# the customer's own DB and their own backup responsibility (or a separate
# conversation if you're hosting it for them too).
