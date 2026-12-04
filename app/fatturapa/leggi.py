"""Lettura di fatture elettroniche: XML, XML firmato (.p7m, anche in base64) e archivi ZIP.

Un file FatturaPA può contenere più documenti (lotto): ogni FatturaElettronicaBody diventa
un DocumentoLetto con i dati comuni dell'intestazione.
"""
import base64
import io
import zipfile
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from asn1crypto import cms
from lxml import etree

from ..utils import ZERO, money
from .schema import parser_sicuro

MAX_FILE_ZIP = 2000
MAX_TOTALE_ZIP = 60 * 1024 * 1024     # protezione da "zip bomb"


class ErroreLettura(ValueError):
    pass


@dataclass
class SoggettoLetto:
    denominazione: str = ""
    piva: str = ""
    paese: str = ""
    cf: str = ""
    regime: str = ""
    indirizzo: str = ""
    cap: str = ""
    comune: str = ""
    provincia: str = ""
    nazione: str = ""


@dataclass
class DocumentoLetto:
    xml: bytes
    indice: int
    nome_file: str
    cedente: SoggettoLetto
    cessionario: SoggettoLetto
    codice_destinatario: str
    pec_destinatario: str
    tipo_documento: str
    numero: str
    data: date
    importo: Decimal
    bollo: Decimal
    descrizioni: list[str]
    aliquote_iva: list[Decimal] = field(default_factory=list)

    @property
    def nota_credito(self) -> bool:
        return self.tipo_documento == "TD04"


def _x(el, path: str) -> str:
    """Testo del primo elemento che corrisponde (percorso per nomi locali, namespace ignorati)."""
    if el is None:
        return ""
    passi = "/".join(f"*[local-name()='{p}']" for p in path.split("/"))
    r = el.xpath(passi)
    return (r[0].text or "").strip() if r else ""


def _el(el, path: str):
    if el is None:
        return None
    passi = "/".join(f"*[local-name()='{p}']" for p in path.split("/"))
    r = el.xpath(passi)
    return r[0] if r else None


def _tutti(el, path: str) -> list:
    passi = "/".join(f"*[local-name()='{p}']" for p in path.split("/"))
    return el.xpath(passi)


def _dec(s: str) -> Decimal:
    try:
        return money(Decimal(s)) if s else ZERO
    except InvalidOperation:
        return ZERO


def _soggetto(el) -> SoggettoLetto:
    da = _el(el, "DatiAnagrafici")
    den = _x(da, "Anagrafica/Denominazione") or " ".join(
        x for x in (_x(da, "Anagrafica/Nome"), _x(da, "Anagrafica/Cognome")) if x)
    return SoggettoLetto(
        denominazione=den, piva=_x(da, "IdFiscaleIVA/IdCodice"), paese=_x(da, "IdFiscaleIVA/IdPaese"),
        cf=_x(da, "CodiceFiscale").upper(), regime=_x(da, "RegimeFiscale"),
        indirizzo=" ".join(x for x in (_x(el, "Sede/Indirizzo"), _x(el, "Sede/NumeroCivico")) if x),
        cap=_x(el, "Sede/CAP"), comune=_x(el, "Sede/Comune"), provincia=_x(el, "Sede/Provincia"),
        nazione=_x(el, "Sede/Nazione"))


def estrai_da_p7m(dati: bytes) -> bytes:
    """Contenuto di una busta CAdES (.p7m). La firma NON viene verificata: serve solo il documento."""
    grezzo = dati.strip()
    if not grezzo.startswith(b"0"):  # non DER: probabilmente base64
        try:
            grezzo = base64.b64decode(b"".join(grezzo.split()), validate=False)
        except ValueError as e:
            raise ErroreLettura("File .p7m non leggibile.") from e
    try:
        info = cms.ContentInfo.load(grezzo)
        contenuto = info["content"]["encap_content_info"]["content"].native
    except Exception as e:  # noqa: BLE001  (asn1crypto solleva eccezioni di vari tipi)
        raise ErroreLettura("File .p7m non leggibile.") from e
    if not contenuto:
        raise ErroreLettura("Il file .p7m non contiene il documento (firma separata).")
    return contenuto


def leggi_xml(xml: bytes, nome_file: str = "") -> list[DocumentoLetto]:
    try:
        root = etree.fromstring(xml, parser_sicuro())
    except etree.XMLSyntaxError as e:
        raise ErroreLettura(f"{nome_file or 'File'}: XML non valido ({e.msg}).") from e
    if etree.QName(root).localname != "FatturaElettronica":
        raise ErroreLettura(f"{nome_file or 'File'}: non è una fattura elettronica.")
    h = _el(root, "FatturaElettronicaHeader")
    cedente = _soggetto(_el(h, "CedentePrestatore"))
    cessionario = _soggetto(_el(h, "CessionarioCommittente"))
    cod_dest = _x(h, "DatiTrasmissione/CodiceDestinatario")
    pec = _x(h, "DatiTrasmissione/PECDestinatario")
    docs = []
    for i, body in enumerate(_tutti(root, "FatturaElettronicaBody")):
        dg = _el(body, "DatiGenerali/DatiGeneraliDocumento")
        tipo = _x(dg, "TipoDocumento")
        try:
            data = date.fromisoformat(_x(dg, "Data"))
        except ValueError as e:
            raise ErroreLettura(f"{nome_file}: data del documento non valida.") from e
        importo = _dec(_x(dg, "ImportoTotaleDocumento"))
        riepiloghi = _tutti(body, "DatiBeniServizi/DatiRiepilogo")
        if not importo:
            importo = money(sum((_dec(_x(r, "ImponibileImporto")) + _dec(_x(r, "Imposta")) for r in riepiloghi), ZERO))
        aliquote = [_dec(_x(r, "AliquotaIVA")) for r in riepiloghi]
        descr = [_x(dl, "Descrizione") for dl in _tutti(body, "DatiBeniServizi/DettaglioLinee")]
        docs.append(DocumentoLetto(
            xml=xml, indice=i, nome_file=nome_file, cedente=cedente, cessionario=cessionario,
            codice_destinatario=cod_dest, pec_destinatario=pec, tipo_documento=tipo or "TD01",
            numero=_x(dg, "Numero"), data=data, importo=abs(importo), bollo=_dec(_x(dg, "DatiBollo/ImportoBollo")),
            descrizioni=[d for d in descr if d], aliquote_iva=aliquote))
    if not docs:
        raise ErroreLettura(f"{nome_file or 'File'}: nessun documento nel file.")
    return docs


def leggi_file(dati: bytes, nome: str) -> tuple[list[DocumentoLetto], list[str]]:
    """Legge XML, P7M o ZIP. Restituisce (documenti, errori per i file non leggibili)."""
    nome_l = nome.lower()
    if nome_l.endswith(".zip") or dati[:4] == b"PK\x03\x04":
        return _leggi_zip(dati)
    try:
        if nome_l.endswith(".p7m"):
            dati = estrai_da_p7m(dati)
            nome = nome[:-4]
        return leggi_xml(dati, nome), []
    except ErroreLettura as e:
        return [], [str(e)]


def _leggi_zip(dati: bytes) -> tuple[list[DocumentoLetto], list[str]]:
    docs, errori = [], []
    try:
        z = zipfile.ZipFile(io.BytesIO(dati))
    except zipfile.BadZipFile:
        return [], ["Archivio ZIP non valido."]
    voci = [i for i in z.infolist() if not i.is_dir()]
    if len(voci) > MAX_FILE_ZIP or sum(i.file_size for i in voci) > MAX_TOTALE_ZIP:
        return [], ["Archivio troppo grande: dividilo in più parti."]
    for info in voci:
        nome = info.filename.rsplit("/", 1)[-1]
        nl = nome.lower()
        if "_mt_" in nl or not (nl.endswith(".xml") or nl.endswith(".p7m")):
            continue  # metadati SDI e altri file
        d, e = leggi_file(z.read(info), nome)
        docs += d
        errori += e
    return docs, errori
