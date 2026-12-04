"""Login, verifica in due passaggi, inviti, reset password, blocco tentativi, configurazione."""
import re

import pyotp
import pytest

from app import create_app
from app.config import carica_config, verifica_produzione
from app.estensioni import db
from app.models import Ruolo, Utente
from app.sicurezza import crea_token

from .conftest import PASSWORD, login


def _posta(app):
    return app.extensions.get("posta_inviata", [])


def test_studio_deve_attivare_2fa_al_primo_accesso(app, client, dati):
    u = Utente(studio_id=dati["studio"].id, email="nuovo@studio.test", nome="Nuovo",
               ruolo=Ruolo.STUDIO_STAFF, password_hash=dati["admin"].password_hash)
    db.session.add(u)
    db.session.commit()
    r = client.post("/login", data={"email": u.email, "password": PASSWORD})
    assert r.headers["Location"].endswith("/login/attiva-2fa")
    assert client.get("/studio/").status_code == 302  # non ancora autenticato
    client.get("/login/attiva-2fa")
    with client.session_transaction() as s:
        segreto = s["totp_provvisorio"]
    r = client.post("/login/attiva-2fa", data={"codice": pyotp.TOTP(segreto).now()})
    assert r.headers["Location"].endswith("/studio/")
    assert client.get("/studio/").status_code == 200
    db.session.refresh(u)
    assert u.totp_attivo and u.totp_secret == segreto


def test_codice_2fa_errato_e_riuso_rifiutati(client, dati):
    u = dati["admin"]
    client.post("/login", data={"email": u.email, "password": PASSWORD})
    assert client.post("/login/codice", data={"codice": "000000"}).status_code == 200
    assert client.get("/studio/").status_code == 302
    codice = pyotp.TOTP(u.totp_secret).now()
    assert client.post("/login/codice", data={"codice": codice}).status_code == 302
    client.post("/logout")
    client.post("/login", data={"email": u.email, "password": PASSWORD})
    client.post("/login/codice", data={"codice": codice})  # stesso codice: rifiutato
    assert client.get("/studio/").status_code == 302


def test_blocco_dopo_troppi_tentativi(client, dati):
    u = dati["A"]["utente"]
    for _ in range(5):
        assert client.post("/login", data={"email": u.email, "password": "sbagliata"}).status_code == 401
    r = client.post("/login", data={"email": u.email, "password": PASSWORD})
    assert r.status_code == 429


def test_messaggio_uguale_per_email_inesistente(client, dati):
    r1 = client.post("/login", data={"email": "nessuno@test.it", "password": "x"})
    r2 = client.post("/login", data={"email": dati["A"]["utente"].email, "password": "x"})
    assert r1.status_code == r2.status_code == 401


def test_invito_cliente_e_link_monouso(app, client, dati):
    login(client, dati["admin"])
    f = dati["B"]["f"]
    dati["B"]["utente"].ruolo  # B ha già un utente: creiamo un nuovo forfettario senza accesso
    r = client.post("/studio/forfettari/nuovo", data={
        "nome": "Nuovo Cliente", "aliquota": "15", "coefficiente": "78", "inps": "26,07",
        "giorni_pagamento": 30, "attivo": "y"})
    nuovo_id = int(r.headers["Location"].rstrip("/").split("/")[-1])
    client.post(f"/studio/forfettari/{nuovo_id}/invita", data={"email": "nuovo.cliente@test.it"})
    mail = _posta(app)[-1]
    assert mail["a"] == "nuovo.cliente@test.it"
    link = re.search(r"https://forfe\.test(/imposta-password/\S+)", mail["testo"]).group(1)
    client.post("/logout")

    anonimo = app.test_client()
    assert anonimo.get(link).status_code == 200
    r = anonimo.post(link, data={"password": "corta", "conferma": "corta"})
    assert "almeno" in r.get_data(as_text=True)
    r = anonimo.post(link, data={"password": "una frase segreta lunga", "conferma": "una frase segreta lunga"})
    assert r.status_code == 302
    assert anonimo.get(link).status_code == 400  # già usato
    r = anonimo.post("/login", data={"email": "nuovo.cliente@test.it", "password": "una frase segreta lunga"})
    assert r.headers["Location"].endswith(f"/f/{nuovo_id}/")
    assert f.id != nuovo_id


def test_reset_password(app, client, dati):
    u = dati["A"]["utente"]
    client.post("/password-dimenticata", data={"email": "inesistente@test.it"})
    assert _posta(app) == []
    client.post("/password-dimenticata", data={"email": u.email})
    assert _posta(app)[-1]["a"] == u.email
    token = crea_token(u, "reset")
    r = client.post(f"/imposta-password/{token}", data={"password": "nuova password lunga", "conferma": "nuova password lunga"})
    assert r.status_code == 302
    assert login(client, u, "nuova password lunga").status_code == 302
    assert client.get(f"/f/{dati['A']['f'].id}/").status_code == 200


def test_cambio_password_chiude_le_altre_sessioni(app, dati):
    u = dati["A"]["utente"]
    c1, c2 = app.test_client(), app.test_client()
    login(c1, u)
    login(c2, u)
    fid = dati["A"]["f"].id
    r = c1.post("/account", data={"attuale": PASSWORD, "password": "password nuova lunga", "conferma": "password nuova lunga"})
    assert r.status_code == 302
    assert c1.get(f"/f/{fid}/").status_code == 200   # sessione corrente rinnovata
    assert c2.get(f"/f/{fid}/").status_code == 302   # altra sessione chiusa


def test_csrf_attivo(tmp_path):
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'c.db'}",
                      "SECRET_KEY": "k" * 48})
    with app.app_context():
        db.create_all()
        assert app.test_client().post("/login", data={"email": "a@b.it", "password": "x"}).status_code == 400


def test_configurazione_di_produzione_rifiuta_segreti_di_esempio():
    cfg = carica_config(debug=False)
    cfg.update(SECRET_KEY="CAMBIAMI", SQLALCHEMY_DATABASE_URI="postgresql://x", BASE_URL="https://a.it")
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        verifica_produzione(cfg)
    cfg.update(SECRET_KEY="s" * 40, BASE_URL="http://a.it")
    with pytest.raises(RuntimeError, match="BASE_URL"):
        verifica_produzione(cfg)
    cfg.update(BASE_URL="https://a.it")
    verifica_produzione(cfg)


def test_healthz_e_intestazioni(client, app):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json == {"stato": "ok"}
    r = client.get("/login")
    assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    assert r.headers["X-Frame-Options"] == "DENY"


def test_comando_crea_admin(app):
    runner = app.test_cli_runner()
    r = runner.invoke(args=["crea-admin", "--email", "Capo@Studio.it", "--nome", "Capo"])
    assert r.exit_code == 0, r.output
    assert "https://forfe.test/imposta-password/" in r.output
    u = db.session.query(Utente).filter_by(email="capo@studio.it").one()
    assert u.ruolo == Ruolo.STUDIO_ADMIN and u.password_hash is None
    r = runner.invoke(args=["crea-admin", "--email", "capo@studio.it", "--nome", "Capo"])
    assert r.exit_code != 0
