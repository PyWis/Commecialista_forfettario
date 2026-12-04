"""Modalità demo pubblica (DEMO=1): accessi pronti, niente 2FA obbligatoria, azioni sugli account bloccate.

Mai attivarla su un'installazione con dati reali: gli accessi demo hanno una password pubblica.
"""
import os
import shutil

import click
from flask import current_app, flash, redirect, request, url_for
from sqlalchemy import select, text

from .estensioni import db
from .models import Forfettario, Ruolo, Utente
from .sicurezza import imposta_password

STUDIO_EMAIL = "studio@example.com"
CLIENTE_EMAIL = "cliente@example.com"

# Azioni che permetterebbero a un visitatore di escludere gli altri dagli accessi demo
BLOCCATE = {
    ("auth.account", "POST"), ("auth.account_2fa", "POST"), ("auth.account_2fa_disattiva", "POST"),
    ("auth.login_attiva_2fa", "POST"), ("auth.imposta_password_da_link", "POST"),
    ("auth.password_dimenticata", "POST"), ("studio.utente_azione", "POST"), ("studio.accesso_cliente", "POST"),
    ("studio.invita_cliente", "POST"), ("studio.utenti", "POST"), ("studio.installa_licenza", "POST"),
}


def password_demo() -> str:
    return os.environ.get("DEMO_PASSWORD") or "ForfeDemo-2026"


def attiva(app) -> None:
    @app.before_request
    def _blocca_in_demo():
        if (request.endpoint, request.method) in BLOCCATE:
            flash("Questa funzione è disattivata nella demo pubblica.", "info")
            return redirect(request.referrer or url_for("home"))
        return None

    @app.context_processor
    def _demo():
        return {"demo": {"studio": STUDIO_EMAIL, "cliente": CLIENTE_EMAIL, "password": password_demo()}}


def prepara() -> str:
    """Crea gli accessi demo (idempotente): titolare dello studio e cliente sul primo forfettario."""
    from .cli import _studio
    s = _studio()
    f = db.session.scalars(select(Forfettario).where(Forfettario.studio_id == s.id).order_by(Forfettario.id)).first()
    if f is None:
        raise click.ClickException("Nessun forfettario: esegui prima «flask dati-demo».")
    for email, nome, ruolo, fid in ((STUDIO_EMAIL, "Studio Demo", Ruolo.STUDIO_ADMIN, None),
                                    (CLIENTE_EMAIL, f.nome, Ruolo.CLIENTE, f.id)):
        u = db.session.scalars(select(Utente).where(Utente.email == email)).first()
        if u is None:
            u = Utente(studio_id=s.id, email=email, nome=nome, ruolo=ruolo, forfettario_id=fid, attivo=True)
            db.session.add(u)
        imposta_password(u, password_demo())
        u.totp_attivo, u.totp_secret, u.tentativi_falliti = False, None, 0
    db.session.commit()
    return f.nome


def azzera() -> None:
    """Svuota il database (solo PostgreSQL) e i file caricati: poi vanno rieseguiti migrazioni e dati demo."""
    if not current_app.config.get("DEMO"):
        raise click.ClickException("Comando consentito solo con DEMO=1.")
    if db.engine.dialect.name != "postgresql":
        raise click.ClickException("L'azzeramento automatico è previsto solo su PostgreSQL.")
    with db.engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    cartella = current_app.config["UPLOAD_DIR"]
    if os.path.isdir(cartella):
        for nome in os.listdir(cartella):
            p = os.path.join(cartella, nome)
            shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)


def registra_comandi(app) -> None:
    @app.cli.command("demo-prepara")
    def demo_prepara():
        """(Solo demo) Crea o ripristina gli accessi demo con la password pubblica."""
        if not current_app.config.get("DEMO"):
            raise click.ClickException("Comando consentito solo con DEMO=1.")
        nome = prepara()
        click.echo(f"Accessi demo pronti: {STUDIO_EMAIL} (studio) e {CLIENTE_EMAIL} ({nome}).")

    @app.cli.command("demo-azzera")
    @click.option("--si", is_flag=True, help="Conferma: cancella TUTTI i dati")
    def demo_azzera(si):
        """(Solo demo) Cancella tutti i dati: usato dal reset notturno della demo."""
        if not si:
            raise click.ClickException("Aggiungi --si per confermare.")
        azzera()
        click.echo("Database e file della demo azzerati.")

