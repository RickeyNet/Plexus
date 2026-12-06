#!/bin/bash
# ═══════════════════════════════════════════════════════════════════════
# Plexus Backup Script
#
# Backs up:
#   1. PostgreSQL database (pg_dump)
#   2. /app/state volume (netcontrol.key, session.key, floor plans)
#
# Losing netcontrol.key permanently breaks decryption of stored device
# credentials, so the state volume is just as important as the database.
#
# Usage:
#   bash deploy/backup.sh                  # backup to default destination
#   BACKUP_DEST=/mnt/nas/plexus backup.sh  # override destination
#
# Schedule via /etc/cron.d/plexus (see deploy/plexus.cron).
# ═══════════════════════════════════════════════════════════════════════

set -euo pipefail

# ── Config ────────────────────────────────────────────────────────────
BACKUP_DEST="${BACKUP_DEST:-/var/backups/plexus}"
RETENTION_DAYS="${RETENTION_DAYS:-30}"

# Compose project name = directory name unless overridden via COMPOSE_PROJECT_NAME.
# Volume names are <project>_<volume>.
PROJECT="${COMPOSE_PROJECT_NAME:-$(basename "$(cd "$(dirname "$0")/.." && pwd)")}"
STATE_VOLUME="${PROJECT}_plexus-db"

POSTGRES_CONTAINER="${POSTGRES_CONTAINER:-plexus-postgres}"
POSTGRES_USER="${POSTGRES_USER:-plexus}"
POSTGRES_DB="${POSTGRES_DB:-plexus}"

DATE="$(date +%Y%m%d-%H%M%S)"

# ── Run ───────────────────────────────────────────────────────────────
# The dump holds password hashes and the archive holds the encryption key:
# both are for the user that runs the backup, and so is a folder made here.
# Files an earlier version left readable by others are narrowed too.
umask 077
mkdir -p "${BACKUP_DEST}"
find "${BACKUP_DEST}" -maxdepth 1 -type f \
    \( -name 'db-*.sql.gz' -o -name 'state-*.tar.gz' \) \
    -exec chmod go-rwx {} + 2>/dev/null || true

echo "[$(date -Iseconds)] Plexus backup starting → ${BACKUP_DEST}"

# 1. Database dump
DB_FILE="${BACKUP_DEST}/db-${DATE}.sql.gz"
docker exec "${POSTGRES_CONTAINER}" pg_dump -U "${POSTGRES_USER}" "${POSTGRES_DB}" \
    | gzip > "${DB_FILE}"
echo "  db   → ${DB_FILE} ($(du -h "${DB_FILE}" | cut -f1))"

# 2. State volume (encryption + session keys). The container writes the
# archive as root: it gets the same narrow mode there and is handed to the
# user that runs the backup (where Docker allows the chown).
STATE_FILE="${BACKUP_DEST}/state-${DATE}.tar.gz"
docker run --rm \
    -v "${STATE_VOLUME}:/src:ro" \
    -v "${BACKUP_DEST}:/dest" \
    alpine \
    sh -c 'umask 077 && tar czf "$1" -C /src . && { chown "$2" "$1" || true; }' \
    sh "/dest/state-${DATE}.tar.gz" "$(id -u):$(id -g)"
echo "  keys → ${STATE_FILE} ($(du -h "${STATE_FILE}" | cut -f1))"

# 3. Prune old backups
find "${BACKUP_DEST}" -maxdepth 1 -type f \
    \( -name 'db-*.sql.gz' -o -name 'state-*.tar.gz' \) \
    -mtime +"${RETENTION_DAYS}" -delete

echo "[$(date -Iseconds)] Plexus backup complete (retention: ${RETENTION_DAYS}d)"
