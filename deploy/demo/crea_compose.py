"""Genera il docker-compose della DEMO pubblica per il Docker Manager di Hostinger.

Il Docker Manager non costruisce immagini: si usa l'immagine ufficiale python:3.12-slim e al primo
avvio il container scarica da GitHub il commit indicato e installa le dipendenze in un volume
(«codice»). I segreti li genera la VPS al primo avvio (servizio «segreti»). Vedi docs/DEMO.md.

Uso:
    python deploy/demo/crea_compose.py --dominio demo.esempio.it --rete-proxy altro_progetto_default \\
        --commit $(git rev-parse HEAD) > demo.yml
"""
import argparse
import re
import textwrap

REPO = "PyWis/Commecialista_forfettario"

# Comune ad app e reset: segreti, codice del commit e virtualenv nel volume /opt/forfe
PREAMBOLO = """\
set -e
export SECRET_KEY="$$(cat /segreti/secret_key)"
export DATABASE_URL="postgresql+psycopg://forfe:$$(cat /segreti/db_password)@db:5432/forfe"
export PATH="/opt/forfe/venv/bin:$$PATH"
DIR=/opt/forfe/{nome_repo}-{commit}
"""

INSTALLA = """\
if [ ! -f "$$DIR/.pronto" ]; then
  echo "Scarico il commit {commit} e installo le dipendenze..."
  python -c "import io, tarfile, urllib.request; tarfile.open(fileobj=io.BytesIO(urllib.request.urlopen('https://codeload.github.com/{repo}/tar.gz/{commit}').read())).extractall('/opt/forfe', filter='data')"
  [ -x /opt/forfe/venv/bin/pip ] || python -m venv /opt/forfe/venv
  pip install --no-cache-dir -q -r "$$DIR/requirements.txt"
  touch "$$DIR/.pronto"
fi
"""

COMPOSE = """\
# DEMO pubblica di Forfé (dati fittizi, azzerati ogni notte). Generato da deploy/demo/crea_compose.py
# Codice: commit {commit} di github.com/{repo}, scaricato al primo avvio.
# I segreti li genera il servizio "segreti" nel volume "segreti": non compaiono qui.
name: {progetto}

x-env: &env
  FLASK_APP: wsgi:app
  DEMO: "1"
  DEMO_PASSWORD: ${{DEMO_PASSWORD:-ForfeDemo-2026}}
  BASE_URL: https://{dominio}
  STUDIO_NOME: ${{STUDIO_NOME:-Studio Demo}}
  SDI_PROVIDER: simulato
  UPLOAD_DIR: /opt/uploads
  TZ: Europe/Rome
  PYTHONUNBUFFERED: "1"
  PYTHONDONTWRITEBYTECODE: "1"

services:
  segreti:
    image: python:3.12-slim
    restart: "no"
    volumes:
      - segreti:/segreti
    command:
      - python
      - -c
      - |
        import os, secrets
        for nome, n in (("secret_key", 32), ("db_password", 24)):
            p = "/segreti/" + nome
            if not os.path.exists(p):
                with open(p, "w") as fh:
                    fh.write(secrets.token_hex(n))
            os.chmod(p, 0o444)

  db:
    image: postgres:16-alpine
    restart: unless-stopped
    depends_on:
      segreti:
        condition: service_completed_successfully
    environment:
      POSTGRES_USER: forfe
      POSTGRES_PASSWORD_FILE: /segreti/db_password
      POSTGRES_DB: forfe
    volumes:
      - db_data:/var/lib/postgresql/data
      - segreti:/segreti:ro
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U forfe -d forfe"]
      interval: 10s
      timeout: 5s
      retries: 10

  app:
    image: python:3.12-slim
    restart: unless-stopped
    depends_on:
      db:
        condition: service_healthy
    environment: *env
    command:
      - sh
      - -c
      - |
{preambolo}{installa}        cd "$$DIR"
        flask db upgrade
        flask demo-prepara 2>/dev/null || (flask dati-demo && flask demo-prepara)
        exec gunicorn wsgi:app --bind 0.0.0.0:8000 --workers 2 --timeout 60 --forwarded-allow-ips '*' --access-logfile -
    volumes:
      - codice:/opt/forfe
      - uploads:/opt/uploads
      - segreti:/segreti:ro
    networks:
      default: {{}}
      proxy:
        aliases: [{alias}]
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).status == 200 else 1)"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 300s

  # Reset notturno: alle 03:30 svuota tutto e ricrea dati e accessi demo
  reset:
    image: python:3.12-slim
    restart: unless-stopped
    depends_on:
      app:
        condition: service_healthy
    environment: *env
    volumes:
      - codice:/opt/forfe:ro
      - uploads:/opt/uploads
      - segreti:/segreti:ro
    command:
      - sh
      - -c
      - |
{preambolo}        cd "$$DIR"
        while true; do
          if [ "$$(date +%H%M)" = "0330" ]; then
            flask demo-azzera --si && flask db upgrade && flask dati-demo && flask demo-prepara || true
            sleep 70
          fi
          sleep 30
        done

networks:
  proxy:
    external: true
    name: {rete}

volumes:
  db_data:
  uploads:
  segreti:
  codice:
"""


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--dominio", required=True)
    p.add_argument("--rete-proxy", required=True, help="rete Docker del reverse proxy già presente sulla VPS")
    p.add_argument("--commit", required=True, help="commit completo (40 caratteri) del repository GitHub pubblico")
    p.add_argument("--alias", default="forfe-demo-app")
    p.add_argument("--progetto", default="forfe-demo")
    a = p.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", a.commit):
        p.error("--commit deve essere l'hash completo di 40 caratteri")
    v = {"repo": REPO, "nome_repo": REPO.split("/")[1], "commit": a.commit}
    preambolo = textwrap.indent(PREAMBOLO.format(**v), " " * 8)
    installa = textwrap.indent(INSTALLA.format(**v), " " * 8)
    print(COMPOSE.format(progetto=a.progetto, dominio=a.dominio, rete=a.rete_proxy, alias=a.alias,
                         preambolo=preambolo, installa=installa, **v), end="")


if __name__ == "__main__":
    main()
