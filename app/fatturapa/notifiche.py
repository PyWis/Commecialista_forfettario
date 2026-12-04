"""Ricevute e notifiche del Sistema di Interscambio (SDI) per le fatture emesse."""
from dataclasses import dataclass
from datetime import datetime

from lxml import etree

from .leggi import ErroreLettura, _el, _tutti, _x
from .schema import parser_sicuro

# elemento radice -> (sigla, nuovo stato della fattura)
TIPI = {
    "RicevutaConsegna": ("RC", "consegnata"),
    "NotificaScarto": ("NS", "scartata"),
    "NotificaMancataConsegna": ("MC", "non_consegnata"),
    "AttestazioneTrasmissioneFattura": ("AT", "non_consegnata"),
    "NotificaEsito": ("NE", None),          # dipende dall'esito EC01/EC02
    "NotificaDecorrenzaTermini": ("DT", "decorrenza"),
    "RicevutaImpossibilitaRecapito": ("AT", "non_consegnata"),
}
DESCRIZIONI = {
    "RC": "Ricevuta di consegna: la fattura è stata recapitata al cliente.",
    "NS": "Notifica di scarto: lo SDI ha rifiutato il file. Correggi e reinvia entro 5 giorni con lo stesso numero.",
    "MC": "Mancata consegna: la fattura è emessa ed è disponibile al cliente nel suo cassetto fiscale. "
          "Comunicaglielo (meglio inviandogli una copia).",
    "AT": "Attestazione di avvenuta trasmissione con impossibilità di recapito.",
    "NE": "Esito del committente (Pubblica Amministrazione).",
    "DT": "Decorrenza termini: la PA non ha risposto entro 15 giorni.",
}


@dataclass
class NotificaLetta:
    tipo: str
    stato: str | None
    identificativo_sdi: str
    nome_file: str
    data_ora: datetime | None
    descrizione: str
    xml: bytes


def _data_ora(s: str) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def leggi_notifica(xml: bytes) -> NotificaLetta:
    try:
        root = etree.fromstring(xml, parser_sicuro())
    except etree.XMLSyntaxError as e:
        raise ErroreLettura("Notifica SDI non leggibile.") from e
    nome = etree.QName(root).localname
    if nome not in TIPI:
        raise ErroreLettura(f"Tipo di notifica non riconosciuto: {nome}.")
    sigla, stato = TIPI[nome]
    descr = DESCRIZIONI.get(sigla, "")
    if sigla == "NS":
        errori = [f"{_x(e, 'Codice')} {_x(e, 'Descrizione')}".strip() for e in _tutti(root, "ListaErrori/Errore")]
        if errori:
            descr += " Errori: " + "; ".join(errori)
    if sigla == "NE":
        esito = _x(root, "EsitoCommittente/Esito")
        stato = {"EC01": "accettata", "EC02": "rifiutata"}.get(esito)
        descr = f"Esito del committente: {'accettata' if esito == 'EC01' else 'rifiutata' if esito == 'EC02' else esito}. " \
                + _x(root, "EsitoCommittente/Descrizione")
    data = _x(root, "DataOraConsegna") or _x(root, "DataOraRicezione")
    return NotificaLetta(sigla, stato, _x(root, "IdentificativoSdI"), _x(root, "NomeFile"), _data_ora(data),
                         descr.strip(), xml)


_ = _el  # riesportato per comodità dei test
