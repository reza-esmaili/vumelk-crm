#!/bin/sh
# Daily backup of the database and uploaded files; keeps 14 days.
#   /srv/vumelk-crm/docker/backup.sh            (from cron, as root)
set -e
cd "$(dirname "$0")/.."
setting() { grep -E "^$1=" .env | tail -1 | cut -d= -f2- | tr -d '\r"'; }
DATA=$(setting DATA_DIR); DATA=${DATA:-./data}
ROOT=$(setting BACKUP_DIR); ROOT=${ROOT:-/var/backups/vumelk-crm}
OUT=$ROOT/$(date +%F)
mkdir -p "$OUT"
docker compose exec -T db pg_dump -U crm -Fc vumelk_crm > "$OUT/db.dump"
tar -C "$DATA" -czf "$OUT/files.tgz" media private
find "$ROOT" -mindepth 1 -maxdepth 1 -type d -mtime +14 -exec rm -rf {} +
echo "backup: $OUT"
