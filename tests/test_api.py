"""API REST v1: autenticazione con chiave, ambito e fatturazione elettronica end-to-end."""
import base64
import hashlib
import hmac
import json
from datetime import date

import pytest
from lxml import etree

from app.api import crea_chiave
from app.estensioni import db
from app.fatturapa import NS
from app.models import ChiaveApi, FatturaElettronica, Registro


def prepara_fe(dati):
    """Dati anagrafici minimi per emettere fatture elettroniche dal forfettario A."""
    f, c = dati["A"]["f"], dati["A"]["committente"]
    f.partita_iva, f.codice_fiscale = "01234567897", "RSSMRA80A01H501U"
    f.nome, f.indirizzo, f.cap, f.comune, f.provincia = "Mario Rossi", "Via Roma 1", "00100", "Roma", "RM"
    f.rivalsa_inps = True
    c.indirizzo, c.cap, c.comune, c.provincia, c.codice_destinatario = "Via Po 2", "10100", "Torino", "TO", "ABC1234"
    db.session.commit()


def chiave(utente, scrittura=True, forfettario_id=None):
    _, token = crea_chiave(utente, "test", scrittura, forfettario_id)
    db.session.commit()
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def h_admin(dati):
    return chiave(dati["admin"])


def test_senza_chiave_o_chiave_errata(client, dati):
    r = client.get("/api/v1/forfettari")
    assert r.status_code == 401 and r.json["errore"]["codice"] == "non_autenticato"
    r = client.get("/api/v1/forfettari", headers={"Authorization": "Bearer forfe_falsa"})
    assert r.status_code == 401


def test_chiave_salvata_solo_come_hash(dati):
    _, token = crea_chiave(dati["admin"], "x", False, None)
    db.session.commit()
    k = db.session.query(ChiaveApi).one()
    assert token not in (k.hash, k.prefisso) and k.hash == hashlib.sha256(token.encode()).hexdigest()
    assert token.startswith(k.prefisso)


def test_chiave_revocata_o_utente_disattivato(client, dati):
    h = chiave(dati["admin"])
    k = db.session.query(ChiaveApi).one()
    k.attiva = False
    db.session.commit()
    assert client.get("/api/v1/me", headers=h).status_code == 401
    k.attiva = True
    dati["admin"].attivo = False
    db.session.commit()
    assert client.get("/api/v1/me", headers=h).status_code == 401


def test_ambito_studio_cliente_e_chiave_limitata(client, dati):
    a, b = dati["A"]["f"].id, dati["B"]["f"].id
    h = chiave(dati["admin"])
    assert {x["id"] for x in client.get("/api/v1/forfettari", headers=h).json["dati"]} == {a, b}

    h_cli = chiave(dati["A"]["utente"])
    assert [x["id"] for x in client.get("/api/v1/forfettari", headers=h_cli).json["dati"]] == [a]
    assert client.get(f"/api/v1/forfettari/{b}", headers=h_cli).status_code == 404
    assert client.get(f"/api/v1/forfettari/{b}/fatture", headers=h_cli).status_code == 404

    h_lim = chiave(dati["staff"], forfettario_id=b)
    assert [x["id"] for x in client.get("/api/v1/forfettari", headers=h_lim).json["dati"]] == [b]
    assert client.get(f"/api/v1/forfettari/{a}/fatture-elettroniche", headers=h_lim).status_code == 404


def test_sola_lettura(client, dati):
    h = chiave(dati["admin"], scrittura=False)
    fid = dati["A"]["f"].id
    assert client.get(f"/api/v1/forfettari/{fid}/fatture", headers=h).status_code == 200
    r = client.post(f"/api/v1/forfettari/{fid}/fatture-elettroniche", headers=h, json={})
    assert r.status_code == 403 and r.json["errore"]["codice"] == "sola_lettura"


def test_csrf_non_richiesto_per_api(app, dati):
    app.config["WTF_CSRF_ENABLED"] = True
    c = app.test_client()
    h = chiave(dati["admin"])
    r = c.post(f"/api/v1/forfettari/{dati['A']['f'].id}/committenti", headers=h,
               json={"tipo": "privato", "nome": "Anna", "cognome": "Bianchi", "cf": "RSSMRA80A01H501U"})
    assert r.status_code == 201, r.json


def test_crea_committente_validato(client, dati, h_admin):
    fid = dati["A"]["f"].id
    r = client.post(f"/api/v1/forfettari/{fid}/committenti", headers=h_admin,
                    json={"tipo": "it", "azienda": "Alfa srl", "piva": "12345678900"})
    assert r.status_code == 422 and r.json["errore"]["dettagli"]
    r = client.post(f"/api/v1/forfettari/{fid}/committenti", headers=h_admin, json={
        "tipo": "it", "azienda": "Alfa srl", "piva": "00743110157", "codice_destinatario": "m5uxcr1",
        "sede": {"indirizzo": "Via Verdi 3", "cap": "20100", "comune": "Milano", "provincia": "mi"}})
    assert r.status_code == 201
    assert r.json["codice_destinatario"] == "M5UXCR1" and r.json["sede"]["provincia"] == "MI"


def test_emissione_fattura_elettronica_completa(client, dati, h_admin):
    prepara_fe(dati)
    fid, cid = dati["A"]["f"].id, dati["A"]["committente"].id
    r = client.post(f"/api/v1/forfettari/{fid}/fatture-elettroniche", headers=h_admin, json={
        "committente_id": cid, "descrizione": "Consulenza informatica", "compenso": "1000",
        "data": "2026-03-10"})
    assert r.status_code == 201, r.json
    fe = r.json
    assert fe["stato"] == "generata" and fe["direzione"] == "emessa"
    assert fe["fattura"]["importo"] == "1042.00"           # 1000 + rivalsa 40 + bollo 2
    assert fe["fattura"]["rivalsa"] == "40.00" and fe["fattura"]["bollo"] == "2.00"
    assert fe["nome_file"] == "ITRSSMRA80A01H501U_00001.xml" and fe["fattura"]["numero"] == "1"

    xml = client.get(fe["xml_url"], headers=h_admin)
    assert xml.status_code == 200 and xml.mimetype == "application/xml"
    root = etree.fromstring(xml.data)
    assert root.findtext(".//RegimeFiscale") == "RF19"
    assert root.findtext(".//CodiceDestinatario") == "ABC1234"
    assert root.findtext(".//ImportoTotaleDocumento") == "1042.00"
    assert etree.QName(root).namespace == NS

    # numero duplicato
    r = client.post(f"/api/v1/forfettari/{fid}/fatture-elettroniche", headers=h_admin, json={
        "committente_id": cid, "descrizione": "Altra", "compenso": "10", "data": "2026-04-01", "numero": "1"})
    assert r.status_code == 422 and "Esiste già" in r.json["errore"]["messaggio"]
    assert db.session.query(Registro).filter(Registro.azione == "crea", Registro.oggetto == "fatturaelettronica").count() == 1


def test_dati_mancanti_spiegati(client, dati, h_admin):
    fid, cid = dati["A"]["f"].id, dati["A"]["committente"].id
    r = client.post(f"/api/v1/forfettari/{fid}/fatture-elettroniche", headers=h_admin, json={
        "committente_id": cid, "descrizione": "X", "compenso": "100", "data": "2026-03-10"})
    assert r.status_code == 422
    assert any("partita IVA del forfettario" in d for d in r.json["errore"]["dettagli"])
    assert db.session.query(FatturaElettronica).count() == 0   # nessun dato parziale


def test_invio_simulato_e_notifiche(app, client, dati, h_admin):
    prepara_fe(dati)
    app.config["SDI_PROVIDER"] = "simulato"
    fid, cid = dati["A"]["f"].id, dati["A"]["committente"].id
    r = client.post(f"/api/v1/forfettari/{fid}/fatture-elettroniche", headers=h_admin, json={
        "committente_id": cid, "descrizione": "Sito web", "compenso": "500", "data": "2026-03-10", "invia": True})
    assert r.status_code == 201, r.json
    assert r.json["stato"] == "consegnata" and r.json["identificativo_sdi"]
    assert r.json["notifiche"][0]["tipo"] == "RC"
    # già inviata: non si può reinviare
    r2 = client.post(f"/api/v1/forfettari/{fid}/fatture-elettroniche/{r.json['id']}/invia", headers=h_admin)
    assert r2.status_code == 409


def test_invio_manuale_spiega_cosa_fare(client, dati, h_admin):
    prepara_fe(dati)
    fid, cid = dati["A"]["f"].id, dati["A"]["committente"].id
    fe = client.post(f"/api/v1/forfettari/{fid}/fatture-elettroniche", headers=h_admin, json={
        "committente_id": cid, "descrizione": "X", "compenso": "100", "data": "2026-03-10"}).json
    r = client.post(f"/api/v1/forfettari/{fid}/fatture-elettroniche/{fe['id']}/invia", headers=h_admin)
    assert r.status_code == 409 and "Fatture e Corrispettivi" in r.json["errore"]["messaggio"]


def ns_xml(nome_file, ident="111"):
    return (f'<?xml version="1.0"?><ns3:NotificaScarto xmlns:ns3="http://www.fatturapa.gov.it/sdi/messaggi/v1.0" '
            f'versione="1.0"><IdentificativoSdI>{ident}</IdentificativoSdI><NomeFile>{nome_file}</NomeFile>'
            f'<DataOraRicezione>2026-03-10T10:00:00.000+01:00</DataOraRicezione><ListaErrori><Errore>'
            f'<Codice>00305</Codice><Descrizione>IdFiscaleIVA del cessionario non valido</Descrizione></Errore>'
            f'</ListaErrori><MessageId>1</MessageId></ns3:NotificaScarto>').encode()


def test_scarto_e_rigenerazione(client, dati, h_admin):
    prepara_fe(dati)
    fid, cid = dati["A"]["f"].id, dati["A"]["committente"].id
    fe = client.post(f"/api/v1/forfettari/{fid}/fatture-elettroniche", headers=h_admin, json={
        "committente_id": cid, "descrizione": "X", "compenso": "100", "data": "2026-03-10"}).json
    r = client.post(f"/api/v1/forfettari/{fid}/fatture-elettroniche/{fe['id']}/notifiche", headers=h_admin,
                    data=ns_xml(fe["nome_file"]), content_type="application/xml")
    assert r.status_code == 200 and r.json["stato"] == "scartata" and "00305" in r.json["errore"]
    # rigenera con nuovo progressivo (nome file diverso), stesso numero di fattura
    r = client.post(f"/api/v1/forfettari/{fid}/fatture/{fe['fattura_id']}/fattura-elettronica", headers=h_admin)
    assert r.status_code == 201 and r.json["nome_file"] != fe["nome_file"] and r.json["numero"] == "1"


def test_import_xml_idempotente_e_isolato(client, dati, h_admin):
    prepara_fe(dati)
    fid, cid = dati["A"]["f"].id, dati["A"]["committente"].id
    fe = client.post(f"/api/v1/forfettari/{fid}/fatture-elettroniche", headers=h_admin, json={
        "committente_id": cid, "descrizione": "X", "compenso": "100", "data": "2026-03-10"}).json
    xml = client.get(fe["xml_url"], headers=h_admin).data
    # nello stesso forfettario: già presente
    r = client.post(f"/api/v1/forfettari/{fid}/fatture-elettroniche/import?nome=f.xml", headers=h_admin,
                    data=xml, content_type="application/xml")
    assert r.status_code == 200 and r.json["duplicate"] == 1
    # nel forfettario B: non lo riguarda
    r = client.post(f"/api/v1/forfettari/{dati['B']['f'].id}/fatture-elettroniche/import", headers=h_admin,
                    data=xml, content_type="application/xml")
    assert r.json["errori"] and "non riguarda" in r.json["errori"][0]


def test_webhook_sdi_firma(app, client, dati, h_admin):
    prepara_fe(dati)
    fid, cid = dati["A"]["f"].id, dati["A"]["committente"].id
    fe = client.post(f"/api/v1/forfettari/{fid}/fatture-elettroniche", headers=h_admin, json={
        "committente_id": cid, "descrizione": "X", "compenso": "100", "data": "2026-03-10"}).json
    assert client.post("/api/v1/sdi/notifiche", data=b"x").status_code == 503   # non configurato
    segreto = "s" * 40
    app.config["SDI_WEBHOOK_SECRET"] = segreto
    corpo = json.dumps({"xml_base64": base64.b64encode(ns_xml(fe["nome_file"])).decode()}).encode()
    r = client.post("/api/v1/sdi/notifiche", data=corpo, content_type="application/json",
                    headers={"X-Forfe-Firma": "sha256=" + "0" * 64})
    assert r.status_code == 401
    firma = "sha256=" + hmac.new(segreto.encode(), corpo, hashlib.sha256).hexdigest()
    r = client.post("/api/v1/sdi/notifiche", data=corpo, content_type="application/json",
                    headers={"X-Forfe-Firma": firma})
    assert r.status_code == 200 and r.json["stato"] == "scartata"


def test_scadenze_riepilogo_openapi(client, dati, h_admin):
    fid = dati["A"]["f"].id
    r = client.get(f"/api/v1/forfettari/{fid}/scadenze?anno=2026", headers=h_admin)
    assert r.status_code == 200 and r.json["anno"] == 2026
    assert any(s["codice"] == "1792" for s in r.json["dati"])   # saldo imposta 2025
    r = client.get(f"/api/v1/forfettari/{fid}/riepilogo?anno=2025", headers=h_admin)
    assert r.status_code == 200 and r.json["fiscale"]["ricavi"] == "400.00"
    spec = client.get("/api/v1/openapi.json").json
    assert spec["openapi"].startswith("3.1") and "/forfettari/{fid}/fatture-elettroniche" in spec["paths"]


def test_errori_json(client, dati, h_admin):
    r = client.get("/api/v1/inesistente", headers=h_admin)
    assert r.status_code == 404 and r.is_json
    r = client.post(f"/api/v1/forfettari/{dati['A']['f'].id}/fatture-elettroniche", headers=h_admin,
                    data="non json", content_type="text/plain")
    assert r.status_code == 400 and r.json["errore"]["codice"] == "json_non_valido"


_ = date
