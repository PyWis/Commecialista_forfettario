"""Flussi principali: clienti, attività, fatture, incassi, import/export, registro."""
import io
import re
import json
from datetime import date
from decimal import Decimal

from app.estensioni import db
from app.importa import csv_fatture
from app.models import Attivita, Committente, Fattura, Forfettario, Incasso, Registro

from .conftest import login


def _ultimo(model):
    return db.session.query(model).order_by(model.id.desc()).first()


def test_flusso_completo_cliente(client, dati):
    u = dati["A"]["utente"]
    fid = dati["A"]["f"].id
    login(client, u)

    r = client.post(f"/f/{fid}/clienti", data={"tipo": "it", "azienda": "Acme", "piva": "12345678901"})
    assert "non è valida" in r.get_data(as_text=True)
    r = client.post(f"/f/{fid}/clienti", data={"tipo": "it", "azienda": "Acme", "piva": "11111111115"})
    assert r.status_code == 302
    c = _ultimo(Committente)
    assert c.forfettario_id == fid and c.azienda == "Acme"

    r = client.post(f"/f/{fid}/attivita", data={"nome": "Sito web", "committente_id": c.id,
                                                 "completamento": 20, "importo": "3.000,00"})
    a = _ultimo(Attivita)
    assert r.status_code == 302 and a.importo == Decimal("3000.00")

    # acconto incassato subito
    r = client.post(f"/f/{fid}/attivita/{a.id}/fatture", data={
        "numero": "2", "data": "2025-03-01", "importo": "1000", "incassata": "y", "data_incasso": "2025-03-10"})
    assert r.status_code == 302
    fa = _ultimo(Fattura)
    assert fa.incassato == Decimal("1000") and not a.chiusa

    # numero duplicato nello stesso anno
    r = client.post(f"/f/{fid}/attivita/{a.id}/fatture", data={"numero": "2", "data": "2025-05-01", "importo": "500"})
    assert r.status_code == 400 and "Esiste già la fattura numero 2 del 2025" in r.get_data(as_text=True)

    # saldo, chiude l'attività
    r = client.post(f"/f/{fid}/attivita/{a.id}/fatture", data={"numero": "3", "data": "2025-05-01",
                                                                 "importo": "2000", "chiudi": "y"})
    saldo = _ultimo(Fattura)
    db.session.refresh(a)
    assert a.chiusa and a.fatturato == Decimal("3000")

    # incasso superiore al residuo
    r = client.post(f"/f/{fid}/fatture/{saldo.id}/incassi", data={"data": "2025-06-01", "importo": "2500"})
    assert r.status_code == 400 and "supera" in r.get_data(as_text=True)
    r = client.post(f"/f/{fid}/fatture/{saldo.id}/incassi", data={"data": "2025-06-01", "importo": "2000"})
    assert r.status_code == 302

    pagina = client.get(f"/f/{fid}/?anno=2025").get_data(as_text=True)
    assert "3.400 €" in pagina  # 400 (dati iniziali) + 1000 + 2000

    # committente con attività: non eliminabile
    client.post(f"/f/{fid}/clienti/{c.id}/elimina")
    assert db.session.get(Committente, c.id) is not None

    azioni = {r.azione for r in db.session.query(Registro).filter_by(forfettario_id=fid)}
    assert {"crea", "login"} <= azioni or "crea" in azioni


def test_tutte_le_pagine_si_aprono(client, dati):
    """Smoke test: ogni pagina risponde 200 per lo studio, con i valori proposti nei moduli."""
    login(client, dati["admin"])
    a = dati["A"]
    fid = a["f"].id
    for url in ["/studio/", "/studio/?tutti=1", "/studio/forfettari/nuovo", f"/studio/forfettari/{fid}",
                "/studio/utenti", "/studio/registro", f"/studio/registro?forfettario={fid}", "/account",
                f"/f/{fid}/", f"/f/{fid}/?anno=2025", f"/f/{fid}/clienti", f"/f/{fid}/clienti/{a['committente'].id}",
                f"/f/{fid}/attivita", f"/f/{fid}/attivita?stato=tutte", f"/f/{fid}/attivita/{a['attivita'].id}",
                f"/f/{fid}/fatture", f"/f/{fid}/fatture?filtro=scadute", f"/f/{fid}/fatture/{a['fattura'].id}",
                f"/f/{fid}/incassi", f"/f/{fid}/impostazioni",
                f"/f/{fid}/fatture-elettroniche", f"/f/{fid}/fatture-elettroniche?direzione=ricevuta&anno=2025",
                f"/f/{fid}/fisco", f"/f/{fid}/fisco?anno=2025", f"/f/{fid}/fisco/lm-2025",
                f"/f/{fid}/documenti", f"/f/{fid}/messaggi"]:
        r = client.get(url)
        assert r.status_code == 200, url
    pagina = client.get(f"/f/{fid}/attivita/{a['attivita'].id}").get_data(as_text=True)
    # numero proposto: il successivo dell'anno in corso (la fattura n. 1 della fixture è di un altro anno)
    assert re.search(r'id="numero"[^>]* value="\d+"', pagina)
    pagina = client.get(f"/f/{fid}/fatture/{a['fattura'].id}").get_data(as_text=True)
    assert 'value="600,00"' in pagina  # residuo proposto come importo dell'incasso


def test_esporta_e_reimporta(client, dati):
    login(client, dati["admin"])
    fid = dati["A"]["f"].id
    r = client.get(f"/f/{fid}/esporta.json")
    backup = r.get_data()
    p = json.loads(backup)
    assert p["versione"] == 2 and len(p["clienti"]) == 1 and p["attivita"][0]["fatture"][0]["incassi"]

    nuovo = Forfettario(studio_id=dati["studio"].id, nome="Vuoto", coefficiente=Decimal(78), inps=Decimal(26))
    db.session.add(nuovo)
    db.session.commit()
    r = client.post(f"/f/{nuovo.id}/importa", data={"file": (io.BytesIO(backup), "backup.json")},
                    content_type="multipart/form-data")
    assert r.status_code == 302
    fa = db.session.query(Fattura).filter_by(forfettario_id=nuovo.id).one()
    assert fa.importo == Decimal("1000") and fa.incassato == Decimal("400")
    assert fa.attivita.committente.forfettario_id == nuovo.id
    assert all(i.forfettario_id == nuovo.id for i in fa.incassi)

    # una seconda importazione nello stesso archivio è rifiutata (niente duplicati)
    client.post(f"/f/{nuovo.id}/importa", data={"file": (io.BytesIO(backup), "backup.json")},
                content_type="multipart/form-data")
    assert db.session.query(Fattura).filter_by(forfettario_id=nuovo.id).count() == 1


def test_import_formato_v1(client, dati):
    v1 = {"clienti": [{"id": "x1", "azienda": "Vecchio cliente", "piva": "12345678903"}],
          "attivita": [
              {"id": "a1", "nome": "Incassata", "clienteId": "x1", "importo": 500, "stato": "incassata",
               "fatturatoAnno": 2023, "incassatoAnno": 2024},
              {"id": "a2", "nome": "Aperta", "clienteId": "x1", "importo": 200, "stato": "attiva"}]}
    login(client, dati["admin"])
    nuovo = Forfettario(studio_id=dati["studio"].id, nome="Da v1", coefficiente=Decimal(78), inps=Decimal(26))
    db.session.add(nuovo)
    db.session.commit()
    client.post(f"/f/{nuovo.id}/importa", data={"file": (io.BytesIO(json.dumps(v1).encode()), "v1.json")},
                content_type="multipart/form-data")
    fa = db.session.query(Fattura).filter_by(forfettario_id=nuovo.id).one()
    assert fa.stimata and fa.data == date(2023, 12, 31)
    assert fa.incassi[0].data == date(2024, 12, 31) and fa.incassi[0].stimata
    assert db.session.query(Attivita).filter_by(forfettario_id=nuovo.id, chiusa=False).count() == 1


def test_import_file_non_valido(client, dati):
    login(client, dati["admin"])
    nuovo = Forfettario(studio_id=dati["studio"].id, nome="X", coefficiente=Decimal(78), inps=Decimal(26))
    db.session.add(nuovo)
    db.session.commit()
    r = client.post(f"/f/{nuovo.id}/importa", data={"file": (io.BytesIO(b"non json"), "x.json")},
                    content_type="multipart/form-data", follow_redirects=True)
    assert "non è un JSON valido" in r.get_data(as_text=True)


def test_csv_neutralizza_formule(dati):
    dati["A"]["committente"].azienda = "=HYPERLINK(\"http://x\")"
    csv = csv_fatture([dati["A"]["fattura"]])
    assert "'=HYPERLINK" in csv and "1000,00" in csv


def test_portafoglio_ordinato_per_rischio(client, dati):
    oggi = date.today()
    f = dati["B"]["f"]
    a = dati["B"]["attivita"]
    fa = Fattura(forfettario_id=f.id, numero="99", data=oggi, importo=Decimal("90000"))
    a.fatture.append(fa)
    fa.incassi.append(Incasso(forfettario_id=f.id, data=oggi, importo=Decimal("90000")))
    db.session.commit()
    login(client, dati["staff"])
    pagina = client.get("/studio/").get_data(as_text=True)
    tabella = pagina[pagina.index('<table class="data">'):]
    assert tabella.index("Forfettario B") < tabella.index("Forfettario A")
    assert "Soglia superata" in pagina or "Oltre 100.000" in pagina
