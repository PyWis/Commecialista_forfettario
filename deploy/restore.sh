#!/usr/bin/env bash
# Ripristino del database (e opzionalmente dei documenti) da un backup.
# Uso:  ./restore.sh /srv/forfe-backups/db-AAAAMMGG-HHMMSS.dump [/srv/forfe-backups/uploads-....tar.gz]
# ATTENZIONE: sostituisce TUTTI i dati attuali.
set -euo pipefail

DUMP="${1:?Indicare il file .dump}"
UPLOADS="${2:-}"
DEPLOY_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DEPLOY_DIR"
# shellcheck disable=SC1091
set -a; . ./.env; set +a

[ -f "$DUMP" ] || { echo "File non trovato: $DUMP" >&2; exit 1; }
if [ -n "$UPLOADS" ] && [ ! -f "$UPLOADS" ]; then echo "File non trovato: $UPLOADS" >&2; exit 1; fi

read -r -p "Sostituire tutti i dati di $DOMAIN con $DUMP? Scrivi RIPRISTINA: " ok
[ "$ok" = "RIPRISTINA" ] || { echo "Annullato."; exit 1; }

docker compose stop app
docker compose exec -T db dropdb -U "$POSTGRES_USER" --if-exists "$POSTGRES_DB"
docker compose exec -T db createdb -U "$POSTGRES_USER" "$POSTGRES_DB"
docker compose exec -T db pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner < "$DUMP"

if [ -n "$UPLOADS" ]; then
  # Svuota la cartella documenti nel container e la ricrea dall'archivio
  docker compose run --rm --no-deps -T --entrypoint sh app \
    -c 'find /app/uploads -mindepth 1 -delete; tar -C /app/uploads -xzf -' < "$UPLOADS"
fi

docker compose start app
echo "Ripristino completato."
