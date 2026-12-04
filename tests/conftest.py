"""Fixture comuni. Di default SQLite; con TEST_DATABASE_URL i test girano su PostgreSQL."""
import os
from datetime import date
from decimal import Decimal

import pyotp
import pytest
from flask import g
from flask.testing import FlaskClient

from app import create_app
from app.estensioni import db
from app.models import Attivita, Committente, Fattura, Forfettario, Incasso, Ruolo, Studio, Utente
from app.sicurezza import hash_password

PASSWORD = "una password lunga e sicura"


class ClientIsolato(FlaskClient):
    """Le richieste di test riusano il contesto applicativo della fixture: qui si azzera ciò che in
    produzione vive solo per una richiesta (utente in cache, forfettario corrente, oggetti ORM)."""

    def open(self, *args, **kwargs):
        for k in ("_login_user", "forfettario", "fid"):
            g.pop(k, None)
        db.session.expire_all()
        try:
            return super().open(*args, **kwargs)
        finally:
            for k in ("_login_user", "forfettario", "fid"):
                g.pop(k, None)
            db.session.rollback()
            db.session.expire_all()


@pytest.fixture
def app(tmp_path):
    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'test.db'}"
    app = create_app({
        "TESTING": True, "WTF_CSRF_ENABLED": False, "SQLALCHEMY_DATABASE_URI": url,
        "SECRET_KEY": "k" * 48, "BASE_URL": "https://forfe.test", "SESSION_COOKIE_SECURE": False,
        "REMEMBER_COOKIE_SECURE": False,
    })
    app.test_client_class = ClientIsolato
    with app.app_context():
        db.drop_all()
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture
def dati(app):
    """Uno studio con titolare e collaboratore, due forfettari (A e B) con il proprio utente e dati."""
    s = Studio(nome="Studio Test")
    db.session.add(s)
    db.session.flush()
    admin = Utente(studio_id=s.id, email="admin@studio.test", nome="Titolare", ruolo=Ruolo.STUDIO_ADMIN,
                   password_hash=hash_password(PASSWORD), totp_secret=pyotp.random_base32(), totp_attivo=True)
    staff = Utente(studio_id=s.id, email="staff@studio.test", nome="Collaboratore", ruolo=Ruolo.STUDIO_STAFF,
                   password_hash=hash_password(PASSWORD), totp_secret=pyotp.random_base32(), totp_attivo=True)
    db.session.add_all([admin, staff])
    out = {"studio": s, "admin": admin, "staff": staff}
    for nome in ("A", "B"):
        f = Forfettario(studio_id=s.id, nome=f"Forfettario {nome}", aliquota=15, coefficiente=Decimal("78"),
                        inps=Decimal("26.07"), giorni_pagamento=30)
        db.session.add(f)
        db.session.flush()
        u = Utente(studio_id=s.id, email=f"cliente{nome.lower()}@test.it", nome=f"Cliente {nome}",
                   ruolo=Ruolo.CLIENTE, forfettario_id=f.id, password_hash=hash_password(PASSWORD))
        c = Committente(forfettario_id=f.id, tipo="it", azienda=f"Committente di {nome}", piva="12345678903")
        a = Attivita(forfettario_id=f.id, committente=c, nome=f"Lavoro {nome}", importo=Decimal("1000"),
                     completamento=50, creata=date(2025, 1, 10))
        fa = Fattura(forfettario_id=f.id, numero="1", data=date(2025, 1, 15), importo=Decimal("1000"))
        a.fatture.append(fa)
        fa.incassi.append(Incasso(forfettario_id=f.id, data=date(2025, 2, 1), importo=Decimal("400")))
        db.session.add_all([u, c, a])
        db.session.flush()
        out[nome] = {"f": f, "utente": u, "committente": c, "attivita": a, "fattura": fa, "incasso": fa.incassi[0]}
    db.session.commit()
    return out


def login(client, utente, password=PASSWORD):
    """Accesso completo, inclusa la verifica in due passaggi se attiva (esce prima dall'utente precedente)."""
    client.post("/logout")
    r = client.post("/login", data={"email": utente.email, "password": password})
    if utente.totp_attivo:
        utente.totp_ultimo = None  # consente più accessi nello stesso test
        db.session.commit()
        r = client.post("/login/codice", data={"codice": pyotp.TOTP(utente.totp_secret).now()})
    return r


@pytest.fixture
def client(app):
    return app.test_client()
