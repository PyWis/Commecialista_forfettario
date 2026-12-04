"""Configurazione letta esclusivamente da variabili d'ambiente."""
import os
from datetime import timedelta

SEGRETI_NON_VALIDI = {"", "CAMBIAMI", "changeme", "dev"}


def _bool(nome, default=False):
    v = os.environ.get(nome)
    if v is None:
        return default
    return v.strip().lower() in {"1", "true", "yes", "si", "sì", "on"}


def carica_config(debug: bool) -> dict:
    """Costruisce la configurazione. In produzione (debug spento) i segreti sono obbligatori."""
    segreto = os.environ.get("SECRET_KEY", "")
    db_url = os.environ.get("DATABASE_URL", "")
    base_url = os.environ.get("BASE_URL", "").rstrip("/")

    if debug:
        segreto = segreto or "solo-sviluppo-non-usare-in-produzione"
        db_url = db_url or "sqlite:///forfe-dev.db"
        base_url = base_url or "http://127.0.0.1:5000"

    return {
        "SECRET_KEY": segreto,
        "SQLALCHEMY_DATABASE_URI": db_url,
        "SQLALCHEMY_ENGINE_OPTIONS": {"pool_pre_ping": True},
        "BASE_URL": base_url,
        "STUDIO_NOME": os.environ.get("STUDIO_NOME", "Studio"),
        "UPLOAD_DIR": os.environ.get("UPLOAD_DIR", "uploads"),
        "TIMEZONE": os.environ.get("TZ", "Europe/Rome") or "Europe/Rome",
        # Email
        "MAIL_SERVER": os.environ.get("MAIL_SERVER", ""),
        "MAIL_PORT": int(os.environ.get("MAIL_PORT", "587") or 587),
        "MAIL_USE_TLS": _bool("MAIL_USE_TLS", True),
        "MAIL_USERNAME": os.environ.get("MAIL_USERNAME", ""),
        "MAIL_PASSWORD": os.environ.get("MAIL_PASSWORD", ""),
        "MAIL_DEFAULT_SENDER": os.environ.get("MAIL_DEFAULT_SENDER", ""),
        # Sessione e cookie
        "SESSION_COOKIE_SECURE": not debug,
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": "Lax",
        "REMEMBER_COOKIE_SECURE": not debug,
        "REMEMBER_COOKIE_HTTPONLY": True,
        "PERMANENT_SESSION_LIFETIME": timedelta(hours=8),
        "MAX_CONTENT_LENGTH": 25 * 1024 * 1024,
        # Fatturazione elettronica: manuale | http | simulato (vedi app/fatturapa/sdi.py)
        "SDI_PROVIDER": os.environ.get("SDI_PROVIDER", "manuale"),
        "SDI_HTTP_URL": os.environ.get("SDI_HTTP_URL", ""),
        "SDI_HTTP_TOKEN": os.environ.get("SDI_HTTP_TOKEN", ""),
        "SDI_WEBHOOK_SECRET": os.environ.get("SDI_WEBHOOK_SECRET", ""),
        "DEMO": _bool("DEMO", False),
        # Licenza: chiave pubblica Ed25519 del fornitore (base64). Vuota = licenze non attive.
        "LICENZA_CHIAVE_PUBBLICA": os.environ.get("LICENZA_CHIAVE_PUBBLICA", ""),
        "DOCUMENTI_MAX_MB": int(os.environ.get("DOCUMENTI_MAX_MB", "20") or 20),
        # Sicurezza applicativa
        "LOGIN_MAX_TENTATIVI": 5,
        "LOGIN_BLOCCO_MINUTI": 15,
        "INVITO_VALIDITA_ORE": 72,
        "RESET_VALIDITA_ORE": 2,
        "PASSWORD_MIN": 12,
    }


def verifica_produzione(cfg: dict) -> None:
    """Rifiuta l'avvio in produzione con configurazione insicura o incompleta."""
    errori = []
    if cfg["SECRET_KEY"] in SEGRETI_NON_VALIDI or len(cfg["SECRET_KEY"]) < 32:
        errori.append("SECRET_KEY mancante, di esempio o troppo corta (minimo 32 caratteri)")
    if not cfg["SQLALCHEMY_DATABASE_URI"]:
        errori.append("DATABASE_URL mancante")
    if not cfg["BASE_URL"].startswith("https://"):
        errori.append("BASE_URL mancante o non https://")
    if cfg.get("SDI_PROVIDER") == "http" and len(cfg.get("SDI_WEBHOOK_SECRET", "")) < 32:
        errori.append("SDI_WEBHOOK_SECRET obbligatorio (min. 32 caratteri) con SDI_PROVIDER=http")
    if errori:
        raise RuntimeError("Configurazione non valida: " + "; ".join(errori))
