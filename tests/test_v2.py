"""v1/v2 lato web: scadenzario, periodi chiusi, documenti, messaggi, avvisi, licenze, marchio, chiavi API."""
import io
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from app import licenza, servizi
from app.estensioni import db
from app.models import ChiaveApi, CodiceAteco, Documento, Fattura, Forfettario, Incasso, Messaggio, Studio, VersamentoF24
from tests.conftest import login

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


# ---------------- Fisco ----------------
def test_ateco_coefficiente_per_attivita(client, dati):
    f, a = dati["A"]["f"], dati["A"]["attivita"]
    login(client, dati["admin"])
    client.post(f"/f/{f.id}/fisco/ateco", data={"codice": "47.91.10", "coefficiente": "40", "descrizione": "Commercio"})
    ateco = db.session.query(CodiceAteco).one()
    assert ateco.principale                        # il primo diventa principale
    a.ateco_id = ateco.id
    db.session.commit()
    c = servizi.calcolo_fiscale(f, 2025)
    assert c.reddito == D("160.00")                # incasso 400 × 40%
    # il cliente non può gestire i codici ATECO
    login(client, dati["A"]["utente"])
    assert client.post(f"/f/{f.id}/fisco/ateco", data={"codice": "62.01", "coefficiente": "67"}).status_code == 403


def test_segna_pagata_e_versamenti(client, dati, monkeypatch):
    f = dati["A"]["f"]
    login(client, dati["A"]["utente"])
    from app import viste_fisco
    from app.utils import oggi
    scad = servizi.scadenze(f, 2026)
    saldo = next(s for s in scad if s.codice == "1792")
    lontana = (saldo.data - oggi()).days > viste_fisco.GIORNI_PAGA
    if lontana:     # scadenza lontana: rifiutata, la data del versamento deciderebbe la deduzione
        client.post(f"/f/{f.id}/fisco/scadenze/paga", data={"anno": 2026, "chiave": saldo.chiave})
        assert db.session.query(VersamentoF24).count() == 0
    monkeypatch.setattr(viste_fisco, "GIORNI_PAGA", 10_000)

    r = client.post(f"/f/{f.id}/fisco/scadenze/paga", data={"anno": 2026, "chiave": saldo.chiave})
    assert r.status_code == 302
    v = db.session.query(VersamentoF24).one()
    assert v.chiave == saldo.chiave and v.importo == saldo.importo
    assert next(s for s in servizi.scadenze(f, 2026) if s.chiave == saldo.chiave).saldata
    pagina = client.get(f"/f/{f.id}/fisco?anno=2026").get_data(as_text=True)
    assert "pagata" in pagina
    assert client.get(f"/f/{f.id}/fisco/lm-2025.csv").data.startswith("\ufeffRigo".encode())


# ---------------- Chiusura dei periodi ----------------
def test_anno_chiuso_blocca_modifiche(client, dati):
    f, fa = dati["A"]["f"], dati["A"]["fattura"]
    login(client, dati["admin"])
    assert client.post(f"/f/{f.id}/fisco/anno/{date.today().year}/chiudi").status_code == 302
    assert not servizi.anno_chiuso(f, date.today().year)          # l'anno in corso non si chiude
    client.post(f"/f/{f.id}/fisco/anno/2025/chiudi")
    assert servizi.anno_chiuso(f, 2025)

    login(client, dati["A"]["utente"])
    client.post(f"/f/{f.id}/fatture/{fa.id}", data={"numero": "1", "data": "2025-01-15", "importo": "2000"})
    client.post(f"/f/{f.id}/fatture/{fa.id}/incassi", data={"data": "2025-03-01", "importo": "100"})
    client.post(f"/f/{f.id}/fatture/{fa.id}/elimina")
    client.post(f"/f/{f.id}/incassi/{dati['A']['incasso'].id}/elimina")
    client.post(f"/f/{f.id}/attivita/{dati['A']['attivita'].id}/elimina")
    db.session.expire_all()
    fa = db.session.get(Fattura, fa.id)
    assert fa is not None and fa.importo == D("1000") and len(fa.incassi) == 1
    # nuove fatture con data nell'anno chiuso: rifiutate
    client.post(f"/f/{f.id}/attivita/{dati['A']['attivita'].id}/fatture",
                data={"numero": "9", "data": "2025-06-01", "importo": "10"})
    assert db.session.query(Fattura).filter_by(numero="9").count() == 0
    # anche dalle API
    from app.api import crea_chiave
    _, token = crea_chiave(dati["admin"], "t", True, None)
    db.session.commit()
    r = client.post(f"/api/v1/forfettari/{f.id}/fatture-elettroniche", headers={"Authorization": f"Bearer {token}"},
                    json={"committente_id": dati["A"]["committente"].id, "descrizione": "x", "compenso": "10",
                          "data": "2025-06-01"})
    assert r.status_code == 422 and "chiuso" in r.json["errore"]["messaggio"]
    # solo lo studio riapre
    assert client.post(f"/f/{f.id}/fisco/anno/2025/riapri").status_code == 403
    login(client, dati["admin"])
    client.post(f"/f/{f.id}/fisco/anno/2025/riapri")
    assert not servizi.anno_chiuso(f, 2025)


# ---------------- Documenti ----------------
@pytest.fixture
def upload(app, tmp_path):
    app.config["UPLOAD_DIR"] = str(tmp_path / "up")
    return tmp_path / "up"


def test_documenti_caricamento_isolamento_e_firma(client, dati, upload):
    fa, fb = dati["A"]["f"], dati["B"]["f"]
    login(client, dati["A"]["utente"])
    r = client.post(f"/f/{fa.id}/documenti", data={"file": (io.BytesIO(b"%PDF-1.4 test"), "../../F24 giugno.pdf"),
                                                    "categoria": "f24", "anno": "2026"},
                    content_type="multipart/form-data")
    assert r.status_code == 302
    d = db.session.query(Documento).one()
    assert d.nome == "F24 giugno.pdf" and "/" not in d.percorso and not d.visto_da_studio
    assert (upload / "documenti" / d.percorso).read_bytes() == b"%PDF-1.4 test"
    # estensione falsa o non ammessa
    r = client.post(f"/f/{fa.id}/documenti", data={"file": (io.BytesIO(b"MZ..."), "virus.pdf"), "categoria": "altro"},
                    content_type="multipart/form-data")
    assert r.status_code == 400 and "non corrisponde" in r.get_data(as_text=True)
    r = client.post(f"/f/{fa.id}/documenti", data={"file": (io.BytesIO(b"x"), "script.html"), "categoria": "altro"},
                    content_type="multipart/form-data")
    assert r.status_code == 400
    # download proprio sì, altrui no
    assert client.get(f"/f/{fa.id}/documenti/{d.id}").data == b"%PDF-1.4 test"
    login(client, dati["B"]["utente"])
    assert client.get(f"/f/{fb.id}/documenti/{d.id}").status_code == 404
    # lo studio vede il badge "nuovo" e poi il documento risulta visto
    login(client, dati["staff"])
    assert "nuovo" in client.get(f"/f/{fa.id}/documenti").get_data(as_text=True)
    db.session.expire_all()
    assert db.session.get(Documento, d.id).visto_da_studio


# ---------------- Messaggi ----------------
def test_messaggi_letti_e_notifiche(app, client, dati):
    f = dati["A"]["f"]
    dati["A"]["utente"].attivo = True
    db.session.commit()
    login(client, dati["A"]["utente"])
    client.post(f"/f/{f.id}/messaggi", data={"testo": "Ho pagato l'F24"})
    assert any("Messaggio da Forfettario A" in m["oggetto"] for m in app.extensions["posta_inviata"])
    login(client, dati["admin"])
    assert ">1</span>" in client.get(f"/f/{f.id}/").get_data(as_text=True)      # badge non letti
    client.get(f"/f/{f.id}/messaggi")
    assert db.session.query(Messaggio).one().letto
    login(client, dati["B"]["utente"])
    assert "Ho pagato" not in client.get(f"/f/{dati['B']['f'].id}/messaggi").get_data(as_text=True)


# ---------------- Avvisi ----------------
def test_avvisi_portafoglio_e_email(app, client, dati):
    from app import avvisi
    f = dati["A"]["f"]
    f.aliquota, f.inizio_attivita = 5, date(date.today().year - 6, 1, 1)
    oggi = date.today()
    fa = Fattura(forfettario_id=f.id, numero="99", data=oggi, importo=D("95000"))
    dati["A"]["attivita"].fatture.append(fa)
    fa.incassi.append(Incasso(forfettario_id=f.id, data=oggi, importo=D("95000")))
    db.session.add(Messaggio(forfettario_id=f.id, dallo_studio=False, testo="ciao"))
    db.session.commit()
    lista = avvisi.avvisi_studio(dati["studio"].id, oggi)
    tipi = {(a.tipo, a.livello) for a in lista if a.forfettario.id == f.id}
    assert ("aliquota", "urgente") in tipi and ("messaggi", "attenzione") in tipi
    assert any(t == "soglia" for t, _ in tipi)
    login(client, dati["staff"])
    pagina = client.get("/studio/?livello=urgente").get_data(as_text=True)
    assert "Aliquota 5% oltre i 5 anni" in pagina
    r = app.test_cli_runner().invoke(args=["invia-avvisi"])
    assert "Email inviate" in r.output
    assert any("avvisi sui clienti" in m["oggetto"] for m in app.extensions["posta_inviata"])


# ---------------- Licenze ----------------
def test_licenza_limita_solo_nuovi_clienti(app, client, dati):
    priv, pub = licenza.nuove_chiavi()
    app.config["LICENZA_CHIAVE_PUBBLICA"] = pub
    login(client, dati["admin"])
    # senza licenza installata: niente nuovi clienti, ma i dati restano accessibili
    r = client.get("/studio/forfettari/nuovo")
    assert r.status_code == 302
    assert client.get(f"/f/{dati['A']['f'].id}/esporta.json").status_code == 200
    # licenza falsificata
    altra_priv, _ = licenza.nuove_chiavi()
    falsa = licenza.emetti(altra_priv, {"studio": "X", "clienti": 99, "scadenza": "2099-01-01"})
    client.post("/studio/licenza", data={"licenza": falsa})
    assert db.session.get(Studio, dati["studio"].id).licenza is None
    # licenza valida per 2 clienti (già 2 attivi): limite raggiunto
    buona = licenza.emetti(priv, {"studio": "Studio Test", "clienti": 2, "scadenza": "2099-01-01"})
    client.post("/studio/licenza", data={"licenza": buona})
    st = licenza.stato(db.session.get(Studio, dati["studio"].id), date.today())
    assert st.licenza and not st.puo_aggiungere and "Raggiunto" in st.messaggio
    ampia = licenza.emetti(priv, {"studio": "Studio Test", "clienti": 10, "scadenza": "2099-01-01"})
    client.post("/studio/licenza", data={"licenza": ampia})
    assert client.get("/studio/forfettari/nuovo").status_code == 200
    # scaduta da più di 30 giorni
    s = db.session.get(Studio, dati["studio"].id)
    s.licenza = licenza.emetti(priv, {"studio": "S", "clienti": 10,
                                      "scadenza": (date.today() - timedelta(days=40)).isoformat()})
    db.session.commit()
    assert not licenza.stato(s, date.today()).puo_aggiungere
    assert client.get(f"/f/{dati['A']['f'].id}/").status_code == 200


def test_cli_licenza(app, tmp_path):
    r = app.test_cli_runner().invoke(args=["licenza-chiavi"])
    righe = [x for x in r.output.splitlines() if x and not x.startswith(("CHIAVE", "\\n"))]
    priv, pub = righe[0], righe[-1]
    p = tmp_path / "k"
    p.write_text(priv)
    r = app.test_cli_runner().invoke(args=["licenza-emetti", "--chiave-privata-file", str(p), "--studio", "Rossi",
                                           "--clienti", "30", "--scadenza", "2027-12-31"])
    lic = licenza.verifica(r.output.strip(), pub)
    assert lic.clienti == 30 and lic.studio == "Rossi"


# ---------------- Marchio ----------------
def test_marchio_logo_e_colore(client, dati):
    login(client, dati["admin"])
    r = client.post("/studio/marchio", data={"nome": "Studio Rossi & Associati", "colore": "#AA3300",
                                             "logo": (io.BytesIO(PNG), "logo.png")}, content_type="multipart/form-data")
    assert r.status_code == 302
    pagina = client.get("/studio/").get_data(as_text=True)
    assert "--accent: #aa3300" in pagina and "Studio Rossi &amp; Associati" in pagina
    assert client.get("/marchio/logo").data == PNG
    # un file che non è un'immagine viene rifiutato
    r = client.post("/studio/marchio", data={"nome": "S", "logo": (io.BytesIO(b"<svg/>"), "x.png")},
                    content_type="multipart/form-data")
    assert "PNG o un JPEG" in r.get_data(as_text=True)
    # solo il titolare
    login(client, dati["staff"])
    assert client.get("/studio/marchio").status_code == 403


# ---------------- Chiavi API ----------------
def test_chiavi_api_da_account(client, dati):
    login(client, dati["A"]["utente"])
    r = client.post("/account/chiavi", data={"nome": "Gestionale", "forfettario_id": "0", "scrittura": "y"})
    pagina = r.get_data(as_text=True)
    assert r.status_code == 200 and "Copia ora la chiave" in pagina and r.headers["Cache-Control"] == "no-store"
    k = db.session.query(ChiaveApi).one()
    assert k.forfettario_id == dati["A"]["f"].id           # il cliente ha sempre e solo i propri dati
    token = pagina.split('class="chiave-nuova">')[1].split("<")[0]
    assert client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    client.post(f"/account/chiavi/{k.id}/revoca")
    assert client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert db.session.query(Forfettario).count() == 2
