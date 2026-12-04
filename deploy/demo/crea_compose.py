"""Genera il docker-compose della DEMO pubblica per il Docker Manager di Hostinger.

Il codice si prende da GitHub, fissato a un commit (--commit), oppure, se il repository è privato,
si incorpora nel compose (--incorpora: tar.gz in base64 dentro il Dockerfile inline; file grande).

Uso:
    python deploy/demo/crea_compose.py --dominio demo.esempio.it --rete-proxy altro_progetto_default \
        --commit $(git rev-parse HEAD) > demo.yml

I segreti li genera la VPS al primo avvio (servizio "segreti"). Vedi docs/DEMO.md.
"""
import argparse
import base64
import io
import pathlib
import tarfile
import textwrap

RADICE = pathlib.Path(__file__).resolve().parents[2]
INCLUSI = ["app", "migrations", "wsgi.py", "requirements.txt"]


def _filtro(t: tarfile.TarInfo):
    return None if "__pycache__" in t.name or t.name.endswith(".pyc") else t


def archivio() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for nome in INCLUSI:
            tar.add(RADICE / nome, arcname=nome, filter=_filtro)
    return buf.getvalue()


REPO = "PyWis/Commecialista_forfettario"

DOCKERFILE = """\
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
{sorgente} \\
 && pip install -r requirements.txt \\
 && useradd --create-home --uid 10001 forfe && mkdir -p /app/uploads && chown -R forfe:forfe /app/uploads
USER forfe
"""

COMPOSE = """\
# DEMO pubblica di Forfé (dati fittizi, azzerati ogni notte). Generato da deploy/demo/crea_compose.py
# I segreti (SECRET_KEY, password del database) li genera il servizio "segreti" al primo avvio,
# nel volume "segreti": non compaiono né qui né nell'Environment del progetto.
name: {progetto}

x-env: &env
  FLASK_APP: wsgi:app
  DEMO: "1"
  DEMO_PASSWORD: ${{DEMO_PASSWORD:-ForfeDemo-2026}}
  BASE_URL: https://{dominio}
  STUDIO_NOME: ${{STUDIO_NOME:-Studio Demo}}
  SDI_PROVIDER: simulato
  UPLOAD_DIR: /app/uploads
  TZ: Europe/Rome

x-build: &build
  context: .
  dockerfile_inline: |
{dockerfile}
services:
  segreti:
    build: *build
    image: forfe-demo:{versione}
    user: "0"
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
    build: *build
    image: forfe-demo:{versione}
    restart: unless-stopped
    depends_on:
      db:
        condition: service_healthy
    environment: *env
    command:
      - sh
      - -c
      - |
        export SECRET_KEY="$$(cat /segreti/secret_key)"
        export DATABASE_URL="postgresql+psycopg://forfe:$$(cat /segreti/db_password)@db:5432/forfe"
        flask db upgrade && (flask demo-prepara || (flask dati-demo && flask demo-prepara)) &&
        exec gunicorn wsgi:app --bind 0.0.0.0:8000 --workers 2 --timeout 60 --forwarded-allow-ips '*' --access-logfile -
    volumes:
      - uploads:/app/uploads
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
      start_period: 40s

  # Reset notturno: alle 03:30 svuota tutto e ricrea dati e accessi demo
  reset:
    build: *build
    image: forfe-demo:{versione}
    restart: unless-stopped
    depends_on:
      app:
        condition: service_healthy
    environment: *env
    volumes:
      - uploads:/app/uploads
      - segreti:/segreti:ro
    command:
      - sh
      - -c
      - |
        export SECRET_KEY="$$(cat /segreti/secret_key)"
        export DATABASE_URL="postgresql+psycopg://forfe:$$(cat /segreti/db_password)@db:5432/forfe"
        while true; do
          if [ "$$(date +%H%M)" = "0330" ]; then
            flask demo-azzera --si && flask db upgrade && flask dati-demo && flask demo-prepara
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
"""


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--dominio", required=True)
    p.add_argument("--rete-proxy", required=True, help="rete Docker del reverse proxy già presente sulla VPS")
    p.add_argument("--alias", default="forfe-demo-app")
    p.add_argument("--progetto", default="forfe-demo")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--commit", help="commit di GitHub da cui scaricare il codice (repository pubblico)")
    g.add_argument("--incorpora", action="store_true", help="incorpora il codice locale nel compose")
    a = p.parse_args()
    if a.incorpora:
        b64 = "\n".join(textwrap.wrap(base64.b64encode(archivio()).decode(), 76))
        sorgente = f"COPY <<'FINE_CODICE' /opt/codice.tgz.b64\n{b64}\nFINE_CODICE\nRUN base64 -d /opt/codice.tgz.b64 | tar -xz -C /app"
        versione = "locale"
    else:
        sorgente = (f"ADD https://codeload.github.com/{REPO}/tar.gz/{a.commit} /opt/codice.tgz\n"
                    "RUN tar -xzf /opt/codice.tgz -C /app --strip-components=1")
        versione = a.commit[:12]
    df = textwrap.indent(DOCKERFILE.format(sorgente=sorgente), "    ")
    print(COMPOSE.format(progetto=a.progetto, dominio=a.dominio, dockerfile=df, rete=a.rete_proxy,
                         alias=a.alias, versione=versione), end="")


if __name__ == "__main__":
    main()
