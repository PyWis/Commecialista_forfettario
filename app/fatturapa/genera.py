"""Generazione dell'XML FatturaPA (FPR12) per un contribuente in regime forfettario.

Regole applicate:
- RegimeFiscale RF19 (forfettario), IVA 0 con Natura N2.2 e riferimento normativo;
- imposta di bollo 2 € (bollo virtuale) se le operazioni senza IVA superano 77,47 €;
  se addebitata al cliente compare anche come riga "Rimborso imposta di bollo" (Natura N1);
- rivalsa INPS 4% (solo gestione separata, se scelta) come riga separata, anch'essa N2.2;
- cliente privato: CodiceDestinatario 0000000; estero: XXXXXXX; altrimenti codice SDI o PEC.
"""
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from lxml import etree

from ..utils import ZERO, money
from . import NS

D = Decimal
SOGLIA_BOLLO = D("77.47")
IMPORTO_BOLLO = D("2.00")
# Max 100 caratteri (vincolo dello schema)
RIF_FORFETTARIO = "Operazione senza IVA - regime forfettario art. 1, commi 54-89, L. 190/2014"
CAUSALE_FORFETTARIO = ("Operazione effettuata ai sensi dell'art. 1, commi da 54 a 89, della Legge n. 190/2014 "
                       "(regime forfettario): non soggetta a IVA né a ritenuta d'acconto (art. 1, c. 67).")
RIF_BOLLO = "Escluso ex art. 15 DPR 633/72"


@dataclass
class Sede:
    indirizzo: str
    cap: str
    comune: str
    provincia: str = ""
    nazione: str = "IT"


@dataclass
class Soggetto:
    denominazione: str = ""
    nome: str = ""
    cognome: str = ""
    piva: str = ""            # per esteri: identificativo IVA del paese
    cf: str = ""
    nazione: str = "IT"
    sede: Sede | None = None


@dataclass
class Riga:
    descrizione: str
    importo: Decimal
    natura: str = "N2.2"


@dataclass
class DatiFattura:
    cedente: Soggetto
    cessionario: Soggetto
    numero: str
    data: date
    righe: list[Riga]
    tipo_documento: str = "TD01"
    codice_destinatario: str = "0000000"
    pec_destinatario: str = ""
    progressivo_invio: str = "00001"
    bollo_virtuale: bool = False
    causale: str = ""
    iban: str = ""
    scadenza_pagamento: date | None = None
    avvisi: list[str] = field(default_factory=list)

    @property
    def totale(self) -> Decimal:
        return money(sum((r.importo for r in self.righe), ZERO))


def calcola_righe(descrizione: str, compenso: Decimal, rivalsa_inps: bool,
                  bollo_addebitato: bool) -> tuple[list[Riga], Decimal, Decimal, bool]:
    """Dal compenso: righe della fattura, rivalsa, bollo addebitato, obbligo di bollo virtuale."""
    compenso = money(compenso)
    rivalsa = money(compenso * D("0.04")) if rivalsa_inps else ZERO
    righe = [Riga(descrizione or "Prestazione professionale", compenso)]
    if rivalsa:
        righe.append(Riga("Rivalsa INPS 4% (art. 1, comma 212, L. 662/1996)", rivalsa))
    soggetto_bollo = compenso + rivalsa > SOGLIA_BOLLO
    bollo = IMPORTO_BOLLO if soggetto_bollo and bollo_addebitato else ZERO
    if bollo:
        righe.append(Riga("Rimborso imposta di bollo assolta in modo virtuale", bollo, "N1"))
    return righe, rivalsa, bollo, soggetto_bollo


def controlla(d: DatiFattura) -> list[str]:
    """Controlli bloccanti prima della generazione, con messaggi comprensibili."""
    err = []
    c, k = d.cedente, d.cessionario
    if not c.piva:
        err.append("Manca la partita IVA del forfettario (anagrafica).")
    if not (c.denominazione or (c.nome and c.cognome)):
        err.append("Manca nome e cognome (o denominazione) del forfettario.")
    for chi, s in (("forfettario", c), ("cliente", k)):
        if s.sede is None or not (s.sede.indirizzo and s.sede.cap and s.sede.comune):
            err.append(f"Indirizzo del {chi} incompleto (indirizzo, CAP e comune sono obbligatori).")
        elif s.sede.nazione == "IT" and (len(s.sede.cap) != 5 or not s.sede.cap.isdigit()):
            err.append(f"CAP del {chi} non valido.")
    if not k.piva and not k.cf:
        err.append("Il cliente deve avere partita IVA o codice fiscale.")
    if not (k.denominazione or (k.nome and k.cognome)):
        err.append("Manca la denominazione (o nome e cognome) del cliente.")
    if not d.numero:
        err.append("La fattura elettronica richiede il numero.")
    if not d.righe or d.totale == 0:
        err.append("La fattura non ha importi.")
    cd = d.codice_destinatario
    if len(cd) not in (6, 7):
        err.append("Il codice destinatario deve avere 7 caratteri (6 per la Pubblica Amministrazione).")
    return err


# Lo schema FatturaPA ammette solo caratteri Latin-1: si sostituiscono quelli tipografici più comuni
# (spesso incollati da Word) e si scartano gli altri, invece di produrre un file che verrebbe scartato.
_SOSTITUZIONI = str.maketrans({
    "\u2013": "-", "\u2014": "-", "\u2212": "-", "\u2018": "'", "\u2019": "'", "\u201a": "'",
    "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u2026": "...", "\u20ac": "EUR", "\u2022": "-",
    "\u00a0": " ", "\u2009": " ", "\u202f": " ", "\t": " ", "\r": " ", "\n": " "})


def testo_latin1(s: str) -> str:
    s = str(s).translate(_SOSTITUZIONI)
    s = "".join(c for c in s if 0x20 <= ord(c) <= 0x7E or 0xA0 <= ord(c) <= 0xFF)
    return " ".join(s.split())


def _sub(parent, tag, text=None):
    el = etree.SubElement(parent, tag)
    if text is not None:
        el.text = testo_latin1(text)
    return el


def _imp(v: Decimal) -> str:
    return f"{money(v):.2f}"


def _anagrafica(parent, s: Soggetto):
    an = _sub(parent, "Anagrafica")
    if s.denominazione:
        _sub(an, "Denominazione", s.denominazione[:80])
    else:
        _sub(an, "Nome", s.nome[:60])
        _sub(an, "Cognome", s.cognome[:60])


def _sede(parent, sede: Sede):
    el = _sub(parent, "Sede")
    _sub(el, "Indirizzo", sede.indirizzo[:60])
    _sub(el, "CAP", sede.cap if sede.nazione == "IT" else "00000")
    _sub(el, "Comune", sede.comune[:60])
    if sede.nazione == "IT" and sede.provincia:
        _sub(el, "Provincia", sede.provincia.upper()[:2])
    _sub(el, "Nazione", sede.nazione.upper())


def genera_xml(d: DatiFattura) -> bytes:
    nsmap = {"p": NS, "ds": "http://www.w3.org/2000/09/xmldsig#",
             "xsi": "http://www.w3.org/2001/XMLSchema-instance"}
    root = etree.Element(f"{{{NS}}}FatturaElettronica", nsmap=nsmap, versione="FPR12")
    h = _sub(root, "FatturaElettronicaHeader")

    dt = _sub(h, "DatiTrasmissione")
    idt = _sub(dt, "IdTrasmittente")
    _sub(idt, "IdPaese", "IT")
    _sub(idt, "IdCodice", d.cedente.cf or d.cedente.piva)
    _sub(dt, "ProgressivoInvio", d.progressivo_invio)
    _sub(dt, "FormatoTrasmissione", "FPR12")
    _sub(dt, "CodiceDestinatario", d.codice_destinatario)
    if d.pec_destinatario and d.codice_destinatario == "0000000":
        _sub(dt, "PECDestinatario", d.pec_destinatario)

    cp = _sub(h, "CedentePrestatore")
    da = _sub(cp, "DatiAnagrafici")
    iva = _sub(da, "IdFiscaleIVA")
    _sub(iva, "IdPaese", "IT")
    _sub(iva, "IdCodice", d.cedente.piva)
    if d.cedente.cf:
        _sub(da, "CodiceFiscale", d.cedente.cf)
    _anagrafica(da, d.cedente)
    _sub(da, "RegimeFiscale", "RF19")
    _sede(cp, d.cedente.sede)

    cc = _sub(h, "CessionarioCommittente")
    da = _sub(cc, "DatiAnagrafici")
    k = d.cessionario
    if k.piva:
        iva = _sub(da, "IdFiscaleIVA")
        _sub(iva, "IdPaese", k.nazione.upper())
        _sub(iva, "IdCodice", k.piva)
    if k.cf and k.nazione == "IT":
        _sub(da, "CodiceFiscale", k.cf)
    _anagrafica(da, k)
    _sede(cc, k.sede)

    b = _sub(root, "FatturaElettronicaBody")
    dg = _sub(_sub(b, "DatiGenerali"), "DatiGeneraliDocumento")
    _sub(dg, "TipoDocumento", d.tipo_documento)
    _sub(dg, "Divisa", "EUR")
    _sub(dg, "Data", d.data.isoformat())
    _sub(dg, "Numero", d.numero)
    if d.bollo_virtuale:
        bo = _sub(dg, "DatiBollo")
        _sub(bo, "BolloVirtuale", "SI")
        _sub(bo, "ImportoBollo", _imp(IMPORTO_BOLLO))
    _sub(dg, "ImportoTotaleDocumento", _imp(d.totale))
    for i in range(0, len(d.causale or ""), 200):
        _sub(dg, "Causale", d.causale[i:i + 200])

    bs = _sub(b, "DatiBeniServizi")
    for n, r in enumerate(d.righe, 1):
        dl = _sub(bs, "DettaglioLinee")
        _sub(dl, "NumeroLinea", n)
        _sub(dl, "Descrizione", r.descrizione[:1000])
        _sub(dl, "PrezzoUnitario", _imp(r.importo))
        _sub(dl, "PrezzoTotale", _imp(r.importo))
        _sub(dl, "AliquotaIVA", "0.00")
        _sub(dl, "Natura", r.natura)
    for natura in sorted({r.natura for r in d.righe}, key=lambda x: (x != "N2.2", x)):
        rp = _sub(bs, "DatiRiepilogo")
        _sub(rp, "AliquotaIVA", "0.00")
        _sub(rp, "Natura", natura)
        _sub(rp, "ImponibileImporto", _imp(sum((r.importo for r in d.righe if r.natura == natura), ZERO)))
        _sub(rp, "Imposta", "0.00")
        _sub(rp, "RiferimentoNormativo", RIF_FORFETTARIO if natura == "N2.2" else RIF_BOLLO)

    if d.iban or d.scadenza_pagamento:
        pg = _sub(b, "DatiPagamento")
        _sub(pg, "CondizioniPagamento", "TP02")
        dp = _sub(pg, "DettaglioPagamento")
        _sub(dp, "ModalitaPagamento", "MP05")
        if d.scadenza_pagamento:
            _sub(dp, "DataScadenzaPagamento", d.scadenza_pagamento.isoformat())
        _sub(dp, "ImportoPagamento", _imp(d.totale))
        if d.iban:
            _sub(dp, "IBAN", d.iban.replace(" ", "").upper())

    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)


def nome_file(d: DatiFattura) -> str:
    return f"IT{d.cedente.cf or d.cedente.piva}_{d.progressivo_invio}.xml"


def progressivo(n: int) -> str:
    """Progressivo di invio alfanumerico (max 5 caratteri qui: 60 milioni di invii)."""
    cifre = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    s = ""
    while n:
        n, r = divmod(n, 36)
        s = cifre[r] + s
    return s.rjust(5, "0")
