"""Licenza d'uso firmata dal fornitore (Ed25519).

Formato: <payload base64url>.<firma base64url>, dove il payload è JSON:
    {"id": "...", "studio": "Studio Rossi", "clienti": 50, "scadenza": "2027-12-31", "emessa": "2026-12-01"}

- La chiave PRIVATA resta al fornitore (comandi `flask licenza-chiavi` e `flask licenza-emetti`).
- L'installazione conosce solo la chiave PUBBLICA (variabile LICENZA_CHIAVE_PUBBLICA).
- Senza chiave pubblica configurata le licenze non sono attive (nessun limite): utile per prove e sviluppo.

Principio: la licenza limita la CRESCITA (nuovi clienti), mai l'accesso ai dati. Con licenza scaduta o
superata lo studio continua a vedere, modificare ed esportare tutto; per 30 giorni dopo la scadenza
compare solo un avviso, poi non si possono aggiungere nuovi clienti finché non si rinnova.
"""
import base64
import json
from dataclasses import dataclass
from datetime import date, timedelta

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from flask import current_app
from sqlalchemy import func, select

from .estensioni import db
from .models import Forfettario, Studio

TOLLERANZA = timedelta(days=30)


class LicenzaNonValida(ValueError):
    pass


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def nuove_chiavi() -> tuple[str, str]:
    """(privata, pubblica) in base64 (32 byte grezzi ciascuna)."""
    k = Ed25519PrivateKey.generate()
    priv = k.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(priv).decode(), base64.b64encode(pub).decode()


def emetti(chiave_privata_b64: str, dati: dict) -> str:
    k = Ed25519PrivateKey.from_private_bytes(base64.b64decode(chiave_privata_b64))
    payload = json.dumps(dati, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return f"{_b64e(payload)}.{_b64e(k.sign(payload))}"


@dataclass
class Licenza:
    id: str
    studio: str
    clienti: int
    scadenza: date
    emessa: date | None


def verifica(testo: str, chiave_pubblica_b64: str) -> Licenza:
    try:
        p, firma = "".join((testo or "").split()).split(".")
        payload = _b64d(p)
        Ed25519PublicKey.from_public_bytes(base64.b64decode(chiave_pubblica_b64)).verify(_b64d(firma), payload)
        d = json.loads(payload)
        return Licenza(str(d.get("id", "")), str(d["studio"]), int(d["clienti"]), date.fromisoformat(d["scadenza"]),
                       date.fromisoformat(d["emessa"]) if d.get("emessa") else None)
    except InvalidSignature:
        raise LicenzaNonValida("La firma della licenza non è valida.") from None
    except (ValueError, KeyError, TypeError) as e:
        raise LicenzaNonValida("Codice di licenza non leggibile.") from e


@dataclass
class Stato:
    attive: bool                  # False = licenze non configurate su questa installazione
    licenza: Licenza | None
    clienti_attivi: int
    puo_aggiungere: bool
    livello: str                  # ok | avviso | blocco
    messaggio: str


def stato(studio: Studio, oggi: date) -> Stato:
    pub = current_app.config.get("LICENZA_CHIAVE_PUBBLICA", "")
    attivi = db.session.scalar(select(func.count()).select_from(Forfettario).where(
        Forfettario.studio_id == studio.id, Forfettario.attivo.is_(True))) or 0
    if not pub:
        return Stato(False, None, attivi, True, "ok", "")
    if not studio.licenza:
        return Stato(True, None, attivi, False, "blocco",
                     "Nessuna licenza installata: inseriscila per aggiungere nuovi clienti.")
    try:
        lic = verifica(studio.licenza, pub)
    except LicenzaNonValida as e:
        return Stato(True, None, attivi, False, "blocco", str(e))
    giorni = (lic.scadenza - oggi).days
    if oggi > lic.scadenza + TOLLERANZA:
        return Stato(True, lic, attivi, False, "blocco",
                     f"Licenza scaduta il {lic.scadenza:%d/%m/%Y}: i dati restano consultabili ed esportabili, "
                     "ma per aggiungere clienti serve il rinnovo.")
    if oggi > lic.scadenza:
        return Stato(True, lic, attivi, attivi < lic.clienti, "avviso",
                     f"Licenza scaduta il {lic.scadenza:%d/%m/%Y}: rinnovala entro il "
                     f"{lic.scadenza + TOLLERANZA:%d/%m/%Y}.")
    if attivi >= lic.clienti:
        return Stato(True, lic, attivi, False, "avviso",
                     f"Raggiunto il numero di clienti della licenza ({lic.clienti}). Per aggiungerne altri amplia "
                     "la licenza o disattiva clienti non più seguiti.")
    if giorni <= 30:
        return Stato(True, lic, attivi, True, "avviso", f"La licenza scade il {lic.scadenza:%d/%m/%Y}.")
    return Stato(True, lic, attivi, True, "ok", "")
