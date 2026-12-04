"""Avvisi per lo studio (portafoglio) e promemoria per email.

Ogni avviso ha un livello: "urgente" (da fare subito), "attenzione" (entro pochi giorni), "info".
"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from flask import current_app, url_for
from sqlalchemy import func, select

from . import posta, servizi
from .estensioni import db
from .models import Documento, FatturaElettronica, Forfettario, Messaggio, Ruolo, Utente
from .utils import fmt_data, fmt_euro

LIVELLI = {"urgente": 0, "attenzione": 1, "info": 2}
GIORNI_F24 = 15
GIORNI_INVIO_FE = 12     # termine per trasmettere la fattura immediata allo SDI


@dataclass
class Avviso:
    livello: str
    forfettario: Forfettario
    tipo: str
    testo: str
    endpoint: str
    parametri: dict

    @property
    def url(self) -> str:
        return url_for(self.endpoint, fid=self.forfettario.id, **self.parametri)


def _soglia(r) -> Avviso | None:
    an, f = r.analisi, r.forfettario
    if an.rischio in ("uscita", "superata"):
        return Avviso("urgente", f, "soglia", an.messaggio, "f.dashboard", {})
    if an.rischio == "rischio":
        return Avviso("attenzione", f, "soglia", an.messaggio, "f.dashboard", {})
    if an.rischio == "attenzione":
        return Avviso("info", f, "soglia", an.messaggio, "f.dashboard", {})
    return None


def _aliquota(f: Forfettario, oggi: date) -> Avviso | None:
    if f.aliquota != 5 or not f.inizio_attivita:
        return None
    ultimo = f.inizio_attivita.year + 4
    if oggi.year > ultimo:
        return Avviso("urgente", f, "aliquota", f"Aliquota 5% oltre i 5 anni (spettava fino al {ultimo}): "
                      "aggiorna l'imposta al 15%.", "f.impostazioni", {})
    if oggi.year == ultimo:
        return Avviso("info", f, "aliquota", f"Ultimo anno con imposta al 5%: dal {ultimo + 1} si applica il 15%.",
                      "f.fisco_pagina", {})
    return None


def _f24(f: Forfettario, oggi: date) -> list[Avviso]:
    out = []
    for anno in {oggi.year, (oggi + timedelta(days=GIORNI_F24)).year}:
        for s in servizi.scadenze(f, anno):
            if s.saldata or s.residuo <= 0:
                continue
            if s.data < oggi and s.data.year >= oggi.year - 1:
                out.append(Avviso("urgente", f, "f24", f"F24 scaduto il {fmt_data(s.data)}: {s.descrizione} "
                                  f"({fmt_euro(s.residuo)}).", "f.fisco_pagina", {"anno": anno}))
            elif oggi <= s.data <= oggi + timedelta(days=GIORNI_F24):
                out.append(Avviso("attenzione", f, "f24", f"F24 entro il {fmt_data(s.data)}: {s.descrizione} "
                                  f"({fmt_euro(s.residuo)}).", "f.fisco_pagina", {"anno": anno}))
    return out


def avvisi_studio(studio_id: int, oggi: date, righe=None) -> list[Avviso]:
    righe = righe if righe is not None else servizi.portafoglio(studio_id, oggi)
    forfettari = {r.forfettario.id: r.forfettario for r in righe}
    if not forfettari:
        return []
    ids = list(forfettari)
    out: list[Avviso] = []
    for r in righe:
        f = r.forfettario
        out += [a for a in (_soglia(r), _aliquota(f, oggi)) if a]
        out += _f24(f, oggi)
        if r.scadute:
            out.append(Avviso("info", f, "incassi", f"{r.scadute} fatture scadute da sollecitare.",
                              "f.fatture", {"filtro": "scadute"}))

    fe = db.session.execute(select(FatturaElettronica.forfettario_id, FatturaElettronica.stato,
                                   FatturaElettronica.data, FatturaElettronica.numero, FatturaElettronica.id)
                            .where(FatturaElettronica.forfettario_id.in_(ids), FatturaElettronica.direzione == "emessa",
                                   FatturaElettronica.stato.in_(("scartata", "non_consegnata", "rifiutata", "generata")))).all()
    for fid, stato, data_, numero, fe_id in fe:
        f = forfettari[fid]
        if stato == "scartata":
            out.append(Avviso("urgente", f, "fe", f"Fattura elettronica {numero} scartata dallo SDI: correggi e reinvia "
                              "entro 5 giorni.", "f.fe_scheda", {"fe_id": fe_id}))
        elif stato == "rifiutata":
            out.append(Avviso("attenzione", f, "fe", f"Fattura {numero} rifiutata dalla PA.", "f.fe_scheda", {"fe_id": fe_id}))
        elif stato == "non_consegnata":
            out.append(Avviso("info", f, "fe", f"Fattura {numero} non recapitata: avvisa il cliente che è nel suo "
                              "cassetto fiscale.", "f.fe_scheda", {"fe_id": fe_id}))
        elif stato == "generata" and (oggi - data_).days >= GIORNI_INVIO_FE - 3:
            out.append(Avviso("urgente" if (oggi - data_).days >= GIORNI_INVIO_FE else "attenzione", f, "fe",
                              f"Fattura {numero} del {fmt_data(data_)} non ancora trasmessa allo SDI "
                              f"(termine {GIORNI_INVIO_FE} giorni).", "f.fe_scheda", {"fe_id": fe_id}))

    msg = dict(db.session.execute(select(Messaggio.forfettario_id, func.count()).where(
        Messaggio.forfettario_id.in_(ids), Messaggio.dallo_studio.is_(False), Messaggio.letto.is_(False))
        .group_by(Messaggio.forfettario_id)).all())
    doc = dict(db.session.execute(select(Documento.forfettario_id, func.count()).where(
        Documento.forfettario_id.in_(ids), Documento.visto_da_studio.is_(False))
        .group_by(Documento.forfettario_id)).all())
    for fid, n in msg.items():
        out.append(Avviso("attenzione", forfettari[fid], "messaggi", f"{n} messaggi non letti.", "f.messaggi", {}))
    for fid, n in doc.items():
        out.append(Avviso("info", forfettari[fid], "documenti", f"{n} documenti nuovi caricati dal cliente.",
                          "f.documenti", {}))
    out.sort(key=lambda a: (LIVELLI[a.livello], a.forfettario.nome))
    return out


def per_forfettario(avvisi: list[Avviso]) -> dict[int, dict[str, int]]:
    out: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for a in avvisi:
        out[a.forfettario.id][a.livello] += 1
    return out


# ---------------------------------------------------------------------------------------------
# Promemoria via email (comando `flask invia-avvisi`, da pianificare ogni mattina)
# ---------------------------------------------------------------------------------------------
def invia_promemoria(oggi: date) -> dict:
    base = current_app.config["BASE_URL"]
    inviati = {"studio": 0, "clienti": 0}
    studi = db.session.scalars(select(Utente.studio_id).distinct()).all()
    for sid in studi:
        av = [a for a in avvisi_studio(sid, oggi) if a.livello in ("urgente", "attenzione")]
        if av:
            righe = "\n".join(f"- [{a.livello.upper()}] {a.forfettario.nome}: {a.testo}\n  {base}{a.url}" for a in av)
            testo = (f"Avvisi del {fmt_data(oggi)} ({len(av)}):\n\n{righe}\n\n"
                     f"Tutti i clienti: {base}{url_for('studio.portafoglio')}\n")
            for u in db.session.scalars(select(Utente).where(Utente.studio_id == sid, Utente.attivo.is_(True),
                                                              Utente.ruolo.in_((Ruolo.STUDIO_ADMIN, Ruolo.STUDIO_STAFF)),
                                                              Utente.password_hash.is_not(None))):
                posta.invia(u.email, f"Forfé: {len(av)} avvisi sui clienti", testo)
                inviati["studio"] += 1
        # Ai clienti: solo i loro F24 in scadenza nei prossimi 7 giorni
        for f in db.session.scalars(select(Forfettario).where(Forfettario.studio_id == sid, Forfettario.attivo.is_(True))):
            u = f.utente_cliente
            if not (u and u.attivo and u.password_hash):
                continue
            vicini = [a for a in _f24(f, oggi) if a.livello == "attenzione"
                      and any(f"{fmt_data(oggi + timedelta(days=d))}" in a.testo for d in range(0, 8))]
            if vicini:
                testo = "\n".join(f"- {a.testo}" for a in vicini)
                posta.invia(u.email, "Promemoria pagamenti F24",
                            f"Ciao {u.nome},\n\nti ricordiamo i prossimi versamenti:\n\n{testo}\n\n"
                            f"Dettagli: {base}{url_for('f.fisco_pagina', fid=f.id)}\n")
                inviati["clienti"] += 1
    return inviati


