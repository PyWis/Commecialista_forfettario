"""Invio allo SDI tramite un intermediario.

L'invio diretto allo SDI richiede l'accreditamento di un canale (SDICoop/SFTP) presso l'Agenzia delle
Entrate: per uno studio si usa un intermediario (provider). Qui c'è un'interfaccia unica e tre adattatori:

- "manuale"  (predefinito) nessun invio automatico: si scarica l'XML e lo si carica sul portale
             «Fatture e Corrispettivi»; le ricevute (RC, NS...) si importano poi nella scheda della fattura.
- "http"     intermediario generico via HTTPS: POST JSON {nome_file, xml_base64} all'URL configurato con
             token Bearer; le notifiche tornano al webhook /api/v1/sdi/notifiche firmate HMAC-SHA256.
             Per un fornitore specifico basta un piccolo adattatore con la sua API (vedi docs/API.md).
- "simulato" solo per prove e demo: genera un identificativo e una ricevuta di consegna finta.

Configurazione: SDI_PROVIDER, SDI_HTTP_URL, SDI_HTTP_TOKEN, SDI_WEBHOOK_SECRET.
"""
import base64
import json
import secrets
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone

from flask import current_app


class ErroreInvio(RuntimeError):
    pass


@dataclass
class EsitoInvio:
    identificativo: str
    messaggio: str
    notifica_xml: bytes | None = None   # alcuni provider (e il simulatore) rispondono subito con la ricevuta


class Provider:
    nome = "base"
    automatico = True

    def invia(self, nome_file: str, xml: bytes) -> EsitoInvio:
        raise NotImplementedError


class Manuale(Provider):
    nome = "manuale"
    automatico = False

    def invia(self, nome_file, xml):
        raise ErroreInvio("Invio automatico non configurato: scarica l'XML e caricalo sul portale "
                          "«Fatture e Corrispettivi» dell'Agenzia delle Entrate, poi segna la fattura come inviata.")


class Simulato(Provider):
    nome = "simulato"

    def invia(self, nome_file, xml):
        ident = str(secrets.randbelow(10 ** 9) + 10 ** 9)
        ora = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000+00:00")
        rc = (f'<?xml version="1.0" encoding="UTF-8"?><ns3:RicevutaConsegna '
              f'xmlns:ns3="http://www.fatturapa.gov.it/sdi/messaggi/v1.0" versione="1.0">'
              f"<IdentificativoSdI>{ident}</IdentificativoSdI><NomeFile>{nome_file}</NomeFile>"
              f"<DataOraRicezione>{ora}</DataOraRicezione><DataOraConsegna>{ora}</DataOraConsegna>"
              f"<MessageId>{ident}</MessageId></ns3:RicevutaConsegna>").encode()
        return EsitoInvio(ident, "Invio simulato (nessun dato è stato trasmesso all'Agenzia).", rc)


class Http(Provider):
    nome = "http"

    def invia(self, nome_file, xml):
        cfg = current_app.config
        url, token = cfg.get("SDI_HTTP_URL"), cfg.get("SDI_HTTP_TOKEN")
        if not url or not url.startswith("https://"):
            raise ErroreInvio("SDI_HTTP_URL mancante o non https.")
        corpo = json.dumps({"nome_file": nome_file, "xml_base64": base64.b64encode(xml).decode()}).encode()
        req = urllib.request.Request(url, data=corpo, method="POST", headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                risposta = json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            raise ErroreInvio(f"L'intermediario ha risposto {e.code}: {e.read()[:300].decode(errors='replace')}") from e
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            raise ErroreInvio(f"Intermediario non raggiungibile: {e}") from e
        ident = str(risposta.get("identificativo") or risposta.get("id") or "")
        return EsitoInvio(ident, risposta.get("messaggio", "Inviata all'intermediario."))


PROVIDER = {p.nome: p for p in (Manuale, Simulato, Http)}


def provider() -> Provider:
    nome = current_app.config.get("SDI_PROVIDER", "manuale")
    if nome == "simulato" and not (current_app.debug or current_app.testing or current_app.config.get("DEMO")):
        nome = "manuale"  # mai simulare in produzione
    return PROVIDER.get(nome, Manuale)()
