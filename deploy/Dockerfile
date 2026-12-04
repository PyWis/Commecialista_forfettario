# Immagine dell'applicazione Flask (build context = radice del repository)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Dipendenze prima del codice: la cache di Docker evita reinstallazioni a ogni modifica
COPY requirements.txt .
RUN pip install -r requirements.txt gunicorn

COPY . .

# Utente non privilegiato
RUN useradd --create-home --uid 10001 forfe \
 && mkdir -p /app/uploads \
 && chown -R forfe:forfe /app/uploads
USER forfe

EXPOSE 8000

# 'wsgi:app' = file wsgi.py nella radice che espone l'oggetto Flask "app"
CMD ["gunicorn", "wsgi:app", \
     "--bind", "0.0.0.0:8000", \
     "--workers", "3", \
     "--timeout", "60", \
     "--forwarded-allow-ips", "*", \
     "--access-logfile", "-"]
