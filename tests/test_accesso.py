"""Isolamento dei dati: è il requisito più importante della piattaforma.

Un cliente deve vedere SOLO i propri dati, anche manipolando gli id negli URL.
"""
from decimal import Decimal

import pytest

from app.estensioni import db
from app.models import Attivita, Forfettario, Incasso, Ruolo, Studio, Utente
from app.sicurezza import hash_password

from .conftest import PASSWORD, login

PAGINE_F = ["/", "/clienti", "/attivita", "/fatture", "/incassi", "/impostazioni", "/esporta.json",
            "/fatture.csv", "/incassi.csv"]


def test_anonimo_rimandato_al_login(client, dati):
    fid = dati["A"]["f"].id
    for url in ["/studio/", f"/f/{fid}/", f"/f/{fid}/fatture", "/account"]:
        r = client.get(url)
        assert r.status_code == 302 and "/login" in r.headers["Location"], url


def test_cliente_vede_solo_i_propri_dati(client, dati):
    login(client, dati["A"]["utente"])
    a, b = dati["A"]["f"].id, dati["B"]["f"].id
    for p in PAGINE_F:
        assert client.get(f"/f/{a}{p}").status_code == 200, p
        assert client.get(f"/f/{b}{p}").status_code == 404, p
    assert "Committente di B" not in client.get(f"/f/{a}/clienti").get_data(as_text=True)
    assert client.get("/studio/").status_code == 403
    assert client.get(f"/studio/forfettari/{a}").status_code == 403


def test_id_di_altro_cliente_sotto_il_proprio_prefisso(client, dati):
    """IDOR: id di B usati sotto /f/<A>/ devono dare 404 e non modificare nulla."""
    login(client, dati["A"]["utente"])
    a = dati["A"]["f"].id
    b = dati["B"]
    assert client.get(f"/f/{a}/fatture/{b['fattura'].id}").status_code == 404
    assert client.get(f"/f/{a}/attivita/{b['attivita'].id}").status_code == 404
    assert client.get(f"/f/{a}/clienti/{b['committente'].id}").status_code == 404
    assert client.post(f"/f/{a}/incassi/{b['incasso'].id}/elimina").status_code == 404
    assert client.post(f"/f/{a}/fatture/{b['fattura'].id}/elimina").status_code == 404
    assert client.post(f"/f/{a}/attivita/{b['attivita'].id}/elimina").status_code == 404
    assert client.post(f"/f/{a}/fatture/{b['fattura'].id}/incassi",
                       data={"data": "2025-03-01", "importo": "10"}).status_code == 404
    assert db.session.get(Incasso, b["incasso"].id) is not None
    assert db.session.get(Attivita, b["attivita"].id) is not None


def test_cliente_non_puo_usare_committente_di_altri(client, dati):
    login(client, dati["A"]["utente"])
    a = dati["A"]["f"].id
    prima = db.session.query(Attivita).count()
    client.post(f"/f/{a}/attivita", data={"nome": "Furbata", "committente_id": dati["B"]["committente"].id,
                                          "completamento": 0, "importo": "100"})
    assert db.session.query(Attivita).count() == prima


def test_cliente_non_modifica_parametri_fiscali(client, dati):
    login(client, dati["A"]["utente"])
    f = dati["A"]["f"]
    r = client.post(f"/f/{f.id}/impostazioni", data={"aliquota": "5", "coefficiente": "10", "inps": "0",
                                                      "giorni_pagamento": 30})
    assert r.status_code == 403
    db.session.refresh(f)
    assert f.aliquota == 15


def test_studio_vede_tutti_i_suoi_clienti(client, dati):
    login(client, dati["staff"])
    for k in ("A", "B"):
        assert client.get(f"/f/{dati[k]['f'].id}/").status_code == 200
    pagina = client.get("/studio/").get_data(as_text=True)
    assert "Forfettario A" in pagina and "Forfettario B" in pagina


def test_solo_il_titolare_gestisce_utenti_e_registro(client, dati):
    login(client, dati["staff"])
    assert client.get("/studio/utenti").status_code == 403
    assert client.get("/studio/registro").status_code == 403
    client.post("/logout")
    login(client, dati["admin"])
    assert client.get("/studio/utenti").status_code == 200
    assert client.get("/studio/registro").status_code == 200


def test_studio_non_vede_clienti_di_altri_studi(client, dati):
    altro = Studio(nome="Altro studio")
    db.session.add(altro)
    db.session.flush()
    f = Forfettario(studio_id=altro.id, nome="Estraneo", coefficiente=Decimal(78), inps=Decimal(26))
    db.session.add(f)
    db.session.commit()
    login(client, dati["admin"])
    assert client.get(f"/f/{f.id}/").status_code == 404
    assert client.get(f"/studio/forfettari/{f.id}").status_code == 404
    assert "Estraneo" not in client.get("/studio/").get_data(as_text=True)


def test_cliente_di_forfettario_disattivato_non_accede(client, dati):
    dati["A"]["f"].attivo = False
    db.session.commit()
    r = login(client, dati["A"]["utente"])
    assert r.status_code == 401


def test_revoca_accesso_chiude_la_sessione(app, dati):
    c_cliente, c_studio = app.test_client(), app.test_client()
    login(c_cliente, dati["A"]["utente"])
    fid = dati["A"]["f"].id
    assert c_cliente.get(f"/f/{fid}/").status_code == 200
    login(c_studio, dati["admin"])
    assert c_studio.post(f"/studio/forfettari/{fid}/accesso/revoca").status_code == 302
    assert c_cliente.get(f"/f/{fid}/").status_code == 302  # sessione non più valida


@pytest.mark.parametrize("ruolo", [Ruolo.STUDIO_STAFF, Ruolo.CLIENTE])
def test_vincolo_db_ruolo_cliente(app, dati, ruolo):
    """Il database rifiuta un cliente senza forfettario e un utente studio legato a un forfettario."""
    from sqlalchemy.exc import IntegrityError
    u = Utente(studio_id=dati["studio"].id, email=f"x-{ruolo}@t.it", nome="x", ruolo=ruolo,
               forfettario_id=None if ruolo == Ruolo.CLIENTE else dati["A"]["f"].id,
               password_hash=hash_password(PASSWORD))
    db.session.add(u)
    with pytest.raises(IntegrityError):
        db.session.commit()
    db.session.rollback()
