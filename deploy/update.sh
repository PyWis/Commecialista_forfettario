#!/usr/bin/env bash
# Aggiornamento a una nuova versione rilasciata (tag git).
# Uso:  ./update.sh v1.2.0
set -euo pipefail

VERSIONE="${1:?Indicare il tag della versione, es. v1.2.0}"
DEPLOY_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DEPLOY_DIR"

echo "1/5 Backup prima dell'aggiornamento"
./backup.sh

echo "2/5 Scarico la versione $VERSIONE"
git -C .. fetch --tags origin
git -C .. checkout "$VERSIONE"

echo "3/5 Build dell'immagine"
sed -i "s/^APP_VERSION=.*/APP_VERSION=${VERSIONE#v}/" .env
docker compose build app

echo "4/5 Migrazioni del database"
docker compose run --rm app flask db upgrade

echo "5/5 Riavvio"
docker compose up -d
docker compose ps

DOMAIN="$(grep '^DOMAIN=' .env | cut -d= -f2)"
echo "Aggiornato a $VERSIONE. Verifica: https://$DOMAIN/healthz"
