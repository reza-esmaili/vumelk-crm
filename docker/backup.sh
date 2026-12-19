#!/bin/sh
# Daily backup of the database and uploaded files; keeps 14 days.
#   /srv/vumelk-crm/docker/backup.sh            (from cron)
# Needs only access to docker: both dumps are taken inside the containers.
set -e
cd "$(dirname "$0")/.."
setting() { grep -E "^$1=" .env | tail -1 | cut -d= -f2- | tr -d '\r"'; }
ROOT=$(setting BACKUP_DIR); ROOT=${ROOT:-/var/backups/vumelk-crm}
OUT=$ROOT/$(date +%F)
mkdir -p "$OUT"
docker compose exec -T db pg_dump -U crm -Fc vumelk_crm > "$OUT/db.dump"
docker compose exec -T web tar -C /data -czf - media private > "$OUT/files.tgz"
chmod 600 "$OUT"/*
find "$ROOT" -mindepth 1 -maxdepth 1 -type d -mtime +14 -exec rm -rf {} +
echo "backup: $OUT"
