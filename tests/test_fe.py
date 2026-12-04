"""Fatturazione elettronica: generazione XML valida, lettura XML/P7M/ZIP, notifiche SDI, interfaccia web."""
import base64
import datetime as dt
import io
import zipfile
from datetime import date
from decimal import Decimal as D

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import pkcs7
from cryptography.x509.oid import NameOID
from lxml import etree

from app import servizi_fe
from app.estensioni import db
from app.fatturapa import genera, leggi, notifiche
from app.fatturapa.schema import valida
from app.models import Committente, Fattura, FatturaElettronica
from tests.conftest import login
from tests.test_api import ns_xml, prepara_fe


def _dati(**kw):
    righe, riv, bollo, _ = genera.calcola_righe("Sviluppo software", D("1000"), kw.pop("rivalsa", False),
                                                kw.pop("bollo", True))
    base = dict(
        cedente=genera.Soggetto(nome="Mario", cognome="Rossi", piva="01234567897", cf="RSSMRA80A01H501U",
                                sede=genera.Sede("Via Roma 1", "00100", "Roma", "RM", "IT")),
        cessionario=genera.Soggetto(denominazione="Alfa srl", piva="00743110157",
                                    sede=genera.Sede("Via Po 2", "20100", "Milano", "MI", "IT")),
        numero="7", data=date(2026, 3, 1), righe=righe, codice_destinatario="ABC1234", progressivo_invio="00001",
        bollo_virtuale=bollo > 0 or sum(r.importo for r in righe) > genera.SOGLIA_BOLLO,
        causale=genera.CAUSALE_FORFETTARIO)
    base.update(kw)
    return genera.DatiFattura(**base)


def test_xml_valido_e_regole_forfettario():
    xml = genera.genera_xml(_dati())
    assert valida(xml) == []
    root = etree.fromstring(xml)
    ns = {"x": root.nsmap[None]} if None in root.nsmap else {}
    t = lambda p: root.findtext(".//" + p, namespaces=ns)  # noqa: E731
    assert t("RegimeFiscale") == "RF19"
    assert t("Natura") == "N2.2" and t("AliquotaIVA") == "0.00"
    assert t("BolloVirtuale") == "SI" and t("ImportoBollo") == "2.00"
    assert t("ImportoTotaleDocumento") == "1002.00"
    assert "190/2014" in t("RiferimentoNormativo") and len(t("RiferimentoNormativo")) <= 100


def test_caratteri_tipografici_normalizzati():
    righe, *_ = genera.calcola_righe("Progetto “e‑commerce” – fase 2… 1.000 €\tok", D("100"), False, False)
    xml = genera.genera_xml(_dati(righe=righe))
    assert valida(xml) == []
    assert b'Progetto "ecommerce" - fase 2... 1.000 EUR ok' in xml or b'Progetto "e-commerce"' in xml


def test_sotto_soglia_niente_bollo():
    righe, _, bollo, soggetto = genera.calcola_righe("x", D("50"), False, True)
    assert bollo == 0 and not soggetto and sum(r.importo for r in righe) == D("50")


def test_xml_cliente_estero_e_privato():
    estero = _dati(cessionario=genera.Soggetto(denominazione="GmbH", piva="DE123456789", nazione="DE",
                                               sede=genera.Sede("Hauptstr. 1", "10115", "Berlin", "", "DE")),
                   codice_destinatario="XXXXXXX")
    assert valida(genera.genera_xml(estero)) == []
    privato = _dati(cessionario=genera.Soggetto(nome="Anna", cognome="Bianchi", cf="BNCNNA80A41H501X",
                                                sede=genera.Sede("Via Po 2", "20100", "Milano", "MI", "IT")),
                    codice_destinatario="0000000")
    assert valida(genera.genera_xml(privato)) == []


def test_controlli_bloccanti_comprensibili():
    d = _dati(cedente=genera.Soggetto(nome="Mario", cognome="Rossi", piva="", sede=genera.Sede("", "", "", "", "IT")))
    err = genera.controlla(d)
    assert any("partita IVA del forfettario" in e for e in err) and any("Indirizzo del forfettario" in e for e in err)


def _p7m(xml: bytes) -> bytes:
    k = ec.generate_private_key(ec.SECP256R1())
    nome = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test")])
    adesso = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(nome).issuer_name(nome).public_key(k.public_key())
            .serial_number(1).not_valid_before(adesso).not_valid_after(adesso + dt.timedelta(days=1))
            .sign(k, hashes.SHA256()))
    return (pkcs7.PKCS7SignatureBuilder().set_data(xml).add_signer(cert, k, hashes.SHA256())
            .sign(serialization.Encoding.DER, [pkcs7.PKCS7Options.Binary]))


def test_lettura_xml_p7m_base64_e_zip():
    xml = genera.genera_xml(_dati())
    doc = leggi.leggi_xml(xml)[0]
    assert (doc.numero, doc.importo, doc.cedente.piva, doc.cessionario.piva) == ("7", D("1002.00"), "01234567897", "00743110157")
    assert doc.bollo == D("2.00") and doc.cedente.regime == "RF19"
    p7m = _p7m(xml)
    assert leggi.estrai_da_p7m(p7m) == xml
    assert leggi.estrai_da_p7m(base64.b64encode(p7m)) == xml
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("IT01234567897_00001.xml.p7m", p7m)
        z.writestr("IT01234567897_00001_MT_001.xml", b"<metadati/>")
        z.writestr("rotto.xml", b"<non-xml")
    docs, errori = leggi.leggi_file(buf.getvalue(), "cassetto.zip")
    assert len(docs) == 1 and len(errori) == 1 and "rotto.xml" in errori[0]


def test_parser_sicuro_rifiuta_entita():
    bomba = b'<?xml version="1.0"?><!DOCTYPE a [<!ENTITY e SYSTEM "file:///etc/passwd">]><a>&e;</a>'
    with pytest.raises(leggi.ErroreLettura):
        leggi.leggi_xml(bomba)


def test_notifiche():
    n = notifiche.leggi_notifica(ns_xml("IT01234567897_00001.xml"))
    assert n.tipo == "NS" and n.stato == "scartata" and "00305" in n.descrizione
    ne = (b'<ns3:NotificaEsito xmlns:ns3="http://www.fatturapa.gov.it/sdi/messaggi/v1.0" versione="1.0">'
          b'<IdentificativoSdI>9</IdentificativoSdI><NomeFile>f.xml</NomeFile><EsitoCommittente>'
          b'<IdentificativoFattura><NumeroFattura>1</NumeroFattura></IdentificativoFattura><Esito>EC02</Esito>'
          b'</EsitoCommittente></ns3:NotificaEsito>')
    assert notifiche.leggi_notifica(ne).stato == "rifiutata"


# ------------------------------------------------------------------ integrazione
def test_import_emessa_crea_fattura_e_committente(dati):
    prepara_fe(dati)
    f = dati["A"]["f"]
    xml = genera.genera_xml(_dati(numero="55", data=date(2025, 5, 5)))
    es = servizi_fe.importa(f, xml, "IT01234567897_00099.xml")
    db.session.commit()
    assert es.emesse == 1 and not es.errori
    fa = db.session.query(Fattura).filter_by(forfettario_id=f.id, numero="55").one()
    assert fa.importo == D("1002.00") and fa.bollo == D("2.00")
    assert fa.attivita.committente.piva == "00743110157" and fa.attivita.committente.comune == "Milano"
    assert db.session.query(Committente).filter_by(forfettario_id=f.id).count() == 2
    # stesso file: duplicato; fattura ricevuta (il forfettario è cessionario): resta in archivio
    assert servizi_fe.importa(f, xml, "x.xml").duplicate == 1
    ricevuta = genera.genera_xml(_dati(
        cedente=genera.Soggetto(denominazione="Fornitore spa", piva="00743110157",
                                sede=genera.Sede("Via X 1", "20100", "Milano", "MI", "IT")),
        cessionario=genera.Soggetto(nome="Mario", cognome="Rossi", piva="01234567897",
                                    sede=genera.Sede("Via Roma 1", "00100", "Roma", "RM", "IT"))))
    es = servizi_fe.importa(f, ricevuta, "r.xml")
    assert es.ricevute == 1 and es.create[0].fattura_id is None


def test_import_in_anno_chiuso_rifiutato(dati):
    prepara_fe(dati)
    from app import servizi
    servizi.dati_anno(dati["A"]["f"], 2025, crea=True).chiuso = True
    db.session.commit()
    es = servizi_fe.importa(dati["A"]["f"], genera.genera_xml(_dati(data=date(2025, 5, 5))), "x.xml")
    assert es.emesse == 0 and "chiuso" in es.errori[0]


def test_web_emissione_invio_manuale_e_zip(client, dati):
    prepara_fe(dati)
    login(client, dati["A"]["utente"])
    fid, cid = dati["A"]["f"].id, dati["A"]["committente"].id
    r = client.post(f"/f/{fid}/fatture-elettroniche/nuova", data={
        "committente_id": cid, "tipo_documento": "TD01", "descrizione": "Consulenza", "compenso": "1.000,00",
        "data": "2026-03-10", "attivita_id": "0", "rivalsa_inps": "y", "bollo_addebitato": "y"})
    assert r.status_code == 302, r.get_data(as_text=True)[:2000]
    fe = db.session.query(FatturaElettronica).one()
    assert fe.importo == D("1042.00") and fe.stato == "generata"
    pagina = client.get(f"/f/{fid}/fatture-elettroniche/{fe.id}").get_data(as_text=True)
    assert "Scarica XML" in pagina and "portale AdE" in pagina
    assert client.post(f"/f/{fid}/fatture-elettroniche/{fe.id}/segna-inviata").status_code == 302
    db.session.expire_all()
    assert db.session.get(FatturaElettronica, fe.id).stato == "inviata"
    # la fattura trasmessa non si modifica né si elimina
    fa_id = fe.fattura_id
    client.post(f"/f/{fid}/fatture/{fa_id}/elimina")
    assert db.session.get(Fattura, fa_id) is not None
    # ricevuta caricata dalla pagina
    rc = (b'<ns3:RicevutaConsegna xmlns:ns3="http://www.fatturapa.gov.it/sdi/messaggi/v1.0" versione="1.0">'
          b'<IdentificativoSdI>42</IdentificativoSdI><NomeFile>' + fe.nome_file.encode() +
          b'</NomeFile><DataOraRicezione>2026-03-10T10:00:00</DataOraRicezione></ns3:RicevutaConsegna>')
    client.post(f"/f/{fid}/fatture-elettroniche/{fe.id}/notifica", data={"file": (io.BytesIO(rc), "rc.xml")},
                content_type="multipart/form-data")
    db.session.expire_all()
    assert db.session.get(FatturaElettronica, fe.id).stato == "consegnata"
    z = client.get(f"/f/{fid}/fatture-elettroniche/archivio.zip?anno=2026")
    assert zipfile.ZipFile(io.BytesIO(z.data)).namelist() == [f"emesse/{fe.nome_file}"]


def test_web_isolamento_fe(client, dati):
    prepara_fe(dati)
    fa = servizi_fe.crea_fattura(dati["A"]["f"], servizi_fe.NuovaFattura(dati["A"]["committente"].id, "x", D("100"),
                                                                         date(2026, 3, 1)))
    fe = servizi_fe.genera_per_fattura(fa)
    db.session.commit()
    login(client, dati["B"]["utente"])
    fid_b = dati["B"]["f"].id
    assert client.get(f"/f/{fid_b}/fatture-elettroniche/{fe.id}/xml").status_code == 404
    assert client.get(f"/f/{dati['A']['f'].id}/fatture-elettroniche/{fe.id}/xml").status_code in (403, 404)
