#!/usr/bin/env bash
# Backup notturno: dump del database + archivio dei documenti caricati,
# poi copia cifrata fuori dal server con restic.
# Uso (da cron, come root):  /srv/forfe/deploy/backup.sh
set -euo pipefail

DEPLOY_DIR="$(cd "$(dirname "$0")" && pwd)"
BACKUP_DIR="${BACKUP_DIR:-/srv/forfe-backups}"
KEEP_LOCAL_DAYS="${KEEP_LOCAL_DAYS:-14}"
RESTIC_ENV="${RESTIC_ENV:-/etc/forfe/restic.env}"
STAMP="$(date +%Y%m%d-%H%M%S)"

cd "$DEPLOY_DIR"
# shellcheck disable=SC1091
set -a; . ./.env; set +a

umask 077
mkdir -p "$BACKUP_DIR"

echo "[$(date -Is)] Dump database"
docker compose exec -T db pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc \
  > "$BACKUP_DIR/db-$STAMP.dump"

# Verifica minima: il dump deve essere leggibile
docker compose exec -T db pg_restore --list < "$BACKUP_DIR/db-$STAMP.dump" > /dev/null

echo "[$(date -Is)] Archivio documenti"
docker compose exec -T app tar -C /app/uploads -czf - . \
  > "$BACKUP_DIR/uploads-$STAMP.tar.gz"

echo "[$(date -Is)] Pulizia copie locali più vecchie di $KEEP_LOCAL_DAYS giorni"
find "$BACKUP_DIR" -maxdepth 1 -type f \( -name 'db-*.dump' -o -name 'uploads-*.tar.gz' \) \
  -mtime +"$KEEP_LOCAL_DAYS" -print -delete

if [ ! -f "$RESTIC_ENV" ]; then
  echo "ATTENZIONE: $RESTIC_ENV assente, nessuna copia fuori dal server" >&2
  exit 2
fi

echo "[$(date -Is)] Copia cifrata remota (restic)"
# shellcheck disable=SC1090
set -a; . "$RESTIC_ENV"; set +a
restic backup "$BACKUP_DIR" --tag forfe --host "$DOMAIN"
restic forget --tag forfe --keep-daily 14 --keep-weekly 8 --keep-monthly 12 --prune

echo "[$(date -Is)] Backup completato"
