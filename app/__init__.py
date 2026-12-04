"""Forfé — gestionale per commercialisti e clienti in regime forfettario."""
from flask import Flask, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import text
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import carica_config, verifica_produzione
from .estensioni import csrf, db, login_manager, migrate
from .utils import fmt_aliquota, fmt_compatto, fmt_data, fmt_euro, fmt_pct

__version__ = "1.0.0"


def create_app(config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.update(carica_config(debug=app.debug))
    if config:
        app.config.update(config)
    if not (app.debug or app.testing):
        verifica_produzione(app.config)

    # Dietro Caddy: schema https e IP reale del client dagli header del proxy (un solo livello)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    db.init_app(app)
    migrate.init_app(app, db, compare_type=True)
    login_manager.init_app(app)
    csrf.init_app(app)

    from . import models  # noqa: F401  (registra i modelli per Alembic)
    from . import sicurezza  # noqa: F401  (registra user_loader)
    from .viste_auth import bp as auth_bp
    from .viste_forfettario import bp as f_bp
    from . import viste_fe, viste_fisco, viste_v2  # noqa: F401  (rotte aggiuntive del blueprint f)
    from .viste_studio import bp as studio_bp
    from .api import bp as api_bp
    app.register_blueprint(auth_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(studio_bp)
    app.register_blueprint(f_bp)

    from .cli import registra_comandi
    registra_comandi(app)
    if app.config.get("DEMO"):
        from . import demo
        demo.attiva(app)
        demo.registra_comandi(app)

    app.jinja_env.filters.update(euro=fmt_euro, euro0=lambda v: fmt_euro(v, 0), pct=fmt_pct, aliq=fmt_aliquota, k=fmt_compatto, data=fmt_data)
    app.jinja_env.globals.update(versione=__version__)

    @app.route("/marchio/logo")
    def logo_studio():
        from .models import Studio
        st = (db.session.get(Studio, current_user.studio_id) if current_user.is_authenticated
              else db.session.scalars(db.select(Studio).order_by(Studio.id)).first())
        if st is None or not st.logo:
            return "", 404
        return st.logo, 200, {"Content-Type": st.logo_mime or "image/png", "Cache-Control": "private, max-age=300"}

    @app.route("/")
    def home():
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login"))
        if current_user.is_studio:
            return redirect(url_for("studio.portafoglio"))
        return redirect(url_for("f.dashboard", fid=current_user.forfettario_id))

    @app.route("/healthz")
    def healthz():
        try:
            db.session.execute(text("SELECT 1"))
        except Exception:  # noqa: BLE001
            app.logger.exception("Health check: database non raggiungibile")
            return {"stato": "errore"}, 503
        return {"stato": "ok"}

    @app.after_request
    def _intestazioni(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'self'")
        if resp.mimetype == "text/html":
            resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    for codice, titolo, testo in [
        (400, "Richiesta non valida", "La richiesta non è valida. Ricarica la pagina e riprova."),
        (405, "Metodo non consentito", "Operazione non consentita su questa pagina."),
        (403, "Accesso non consentito", "Non hai i permessi per questa pagina."),
        (404, "Pagina non trovata", "La pagina non esiste o non hai accesso."),
        (413, "File troppo grande", "Il file supera la dimensione massima consentita."),
        (500, "Errore", "Si è verificato un errore. Riprova; se continua, contatta l'assistenza."),
    ]:
        def gestore(e, codice=codice, titolo=titolo, testo=testo):
            if codice == 500:
                db.session.rollback()
            if request.path.startswith("/api/"):
                return {"errore": {"codice": str(codice), "messaggio": testo}}, codice
            return render_template("errore.html", codice=codice, titolo=titolo, testo=testo), codice
        app.register_error_handler(codice, gestore)

    return app
