"""Importazione ed esportazione nel formato JSON dell'app originale (index.html, versioni 1 e 2).

Permette a chi usava la versione nel browser di portare i propri dati nella piattaforma,
e mantiene un formato di esportazione aperto e leggibile.
"""
import csv
import io
import json
from datetime import date

from .models import Attivita, Committente, Fattura, Forfettario, Incasso
from .utils import ZERO, money, oggi, parse_importo


class ErroreImport(ValueError):
    pass


def _s(v) -> str:
    return "" if v is None else str(v)


def _data(v) -> date | None:
    try:
        return date.fromisoformat(_s(v)[:10])
    except ValueError:
        return None


def _importo(v):
    d = parse_importo(v)
    return max(ZERO, d) if d is not None else ZERO


def _data_da_anno(anno, al_giorno: date) -> date:
    """Versione 1: c'era solo l'anno. Si usa il 31/12 (o oggi per l'anno in corso) e si segna da verificare."""
    try:
        y = int(anno)
    except (TypeError, ValueError):
        return al_giorno
    fine = date(y, 12, 31)
    return min(fine, al_giorno)


def _migra_v1(p: dict, al_giorno: date) -> dict:
    out = {"clienti": [], "attivita": [], "impostazioni": None}
    for c in p.get("clienti") or []:
        c = dict(c or {})
        c["tipo"] = "it"
        out["clienti"].append(c)
    for a in p.get("attivita") or []:
        a = a or {}
        stato = a.get("stato") or "attiva"
        n = {k: a.get(k) for k in ("id", "nome", "clienteId", "completamento", "importo")}
        n["fatture"] = []
        if stato in ("fatturata", "incassata"):
            d_inc = _data_da_anno(a.get("incassatoAnno"), al_giorno) if stato == "incassata" else None
            d_fat = _data_da_anno(a.get("fatturatoAnno") or a.get("incassatoAnno"), al_giorno)
            if d_inc and d_fat > d_inc:
                d_fat = d_inc
            f = {"numero": "", "data": d_fat.isoformat(), "importo": a.get("importo"), "stimata": True, "incassi": []}
            if d_inc:
                f["incassi"].append({"data": d_inc.isoformat(), "importo": a.get("importo"), "stimata": True})
            n["fatture"].append(f)
            n["chiusa"] = True
        out["attivita"].append(n)
    return out


def leggi(testo: str | bytes) -> dict:
    try:
        p = json.loads(testo)
    except (ValueError, UnicodeDecodeError) as e:
        raise ErroreImport("Il file non è un JSON valido.") from e
    if not isinstance(p, dict) or not isinstance(p.get("clienti"), list) or not isinstance(p.get("attivita"), list):
        raise ErroreImport("Il file non sembra un backup di Forfé (mancano clienti e attività).")
    v2 = p.get("versione") == 2 or any(isinstance(a, dict) and isinstance(a.get("fatture"), list)
                                       for a in p["attivita"])
    if not v2:
        return _migra_v1(p, oggi())
    return {"clienti": p["clienti"], "attivita": p["attivita"],
            "impostazioni": p.get("impostazioni") or p.get("settings")}


def applica(f: Forfettario, dati: dict, session, applica_parametri: bool = False) -> dict:
    """Crea committenti, attività, fatture e incassi per il forfettario. Restituisce i conteggi."""
    tot = {"committenti": 0, "attivita": 0, "fatture": 0, "incassi": 0}
    mappa = {}
    for c in dati["clienti"]:
        if not isinstance(c, dict):
            continue
        tipo = c.get("tipo") if c.get("tipo") in ("it", "privato", "estero") else "it"
        obj = Committente(
            forfettario_id=f.id, tipo=tipo, azienda=_s(c.get("azienda")).strip()[:200],
            piva=_s(c.get("piva")).replace(" ", "")[:11], cf=_s(c.get("cf")).upper().strip()[:16],
            paese=_s(c.get("paese")).strip()[:100], id_estero=_s(c.get("idEstero")).strip()[:50],
            nome=_s(c.get("nome")).strip()[:100], cognome=_s(c.get("cognome")).strip()[:100],
            email=_s(c.get("email")).strip()[:254])
        session.add(obj)
        mappa[_s(c.get("id"))] = obj
        tot["committenti"] += 1

    senza_cliente = None
    for a in dati["attivita"]:
        if not isinstance(a, dict):
            continue
        comm = mappa.get(_s(a.get("clienteId")))
        if comm is None:
            if senza_cliente is None:
                senza_cliente = Committente(forfettario_id=f.id, tipo="it", azienda="Cliente non indicato (import)")
                session.add(senza_cliente)
                tot["committenti"] += 1
            comm = senza_cliente
        try:
            compl = max(0, min(100, int(a.get("completamento") or 0)))
        except (TypeError, ValueError):
            compl = 0
        att = Attivita(forfettario_id=f.id, committente=comm, nome=_s(a.get("nome")).strip()[:200] or "Attività",
                       importo=_importo(a.get("importo")), completamento=compl, chiusa=bool(a.get("chiusa")),
                       creata=_data(a.get("creata")))
        session.add(att)
        tot["attivita"] += 1
        for fa in a.get("fatture") or []:
            if not isinstance(fa, dict):
                continue
            fat = Fattura(forfettario_id=f.id, numero=_s(fa.get("numero")).strip()[:30],
                          data=_data(fa.get("data")) or oggi(), importo=_importo(fa.get("importo")),
                          stimata=bool(fa.get("stimata")))
            att.fatture.append(fat)
            tot["fatture"] += 1
            for i in fa.get("incassi") or []:
                if not isinstance(i, dict):
                    continue
                fat.incassi.append(Incasso(forfettario_id=f.id, data=_data(i.get("data")) or oggi(),
                                           importo=_importo(i.get("importo")), stimata=bool(i.get("stimata"))))
                tot["incassi"] += 1
        if att.fatturato > att.importo:
            att.importo = att.fatturato

    imp = dati.get("impostazioni")
    if applica_parametri and isinstance(imp, dict):
        if imp.get("aliquota") in (5, 15, "5", "15"):
            f.aliquota = int(imp["aliquota"])
        c = parse_importo(imp.get("coefficiente"))
        if c is not None and 0 < c <= 100:
            f.coefficiente = c
        i = parse_importo(imp.get("inps"))
        if i is not None and 0 <= i <= 60:
            f.inps = i
        try:
            g = int(imp.get("giorniPagamento"))
            if 0 <= g <= 365:
                f.giorni_pagamento = g
        except (TypeError, ValueError):
            pass
        if _data(imp.get("inizioAttivita")):
            f.inizio_attivita = _data(imp.get("inizioAttivita"))
    return tot


def esporta(f: Forfettario, committenti: list[Committente], attivita: list[Attivita]) -> dict:
    """Stesso formato (versione 2) dell'app originale: il file si può reimportare anche lì."""
    from .utils import adesso_utc
    return {
        "app": "gestionale-forfettari", "versione": 2, "esportato": adesso_utc().isoformat(),
        "impostazioni": {
            "id": "impostazioni", "kind": "impostazioni", "aliquota": f.aliquota,
            "coefficiente": float(f.coefficiente), "inps": float(f.inps), "giorniPagamento": f.giorni_pagamento,
            "inizioAttivita": f.inizio_attivita.isoformat() if f.inizio_attivita else "",
            "soglia": float(f.soglia), "sogliaUscita": float(f.soglia_uscita)},
        "clienti": [{
            "id": f"c{c.id}", "kind": "cliente", "tipo": c.tipo, "azienda": c.azienda, "piva": c.piva, "cf": c.cf,
            "paese": c.paese, "idEstero": c.id_estero, "nome": c.nome, "cognome": c.cognome, "email": c.email,
        } for c in committenti],
        "attivita": [{
            "id": f"a{a.id}", "kind": "attivita", "nome": a.nome, "clienteId": f"c{a.committente_id}",
            "completamento": a.completamento, "importo": float(a.importo), "chiusa": a.chiusa,
            "creata": a.creata.isoformat() if a.creata else "",
            "fatture": [{
                "id": f"f{fa.id}", "numero": fa.numero, "data": fa.data.isoformat(), "importo": float(fa.importo),
                "stimata": fa.stimata,
                "incassi": [{"id": f"i{i.id}", "data": i.data.isoformat(), "importo": float(i.importo),
                             "stimata": i.stimata} for i in fa.incassi],
            } for fa in a.fatture],
        } for a in attivita],
    }


def _csv(righe: list[list]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    for r in righe:
        w.writerow([_csv_sicuro(x) for x in r])
    return "﻿" + buf.getvalue()  # BOM: Excel riconosce l'UTF-8


def _csv_sicuro(v):
    """Neutralizza le formule (CSV injection) e usa la virgola decimale per Excel in italiano."""
    if isinstance(v, (int, float)) or hasattr(v, "quantize"):
        return f"{money(v):.2f}".replace(".", ",")
    s = _s(v)
    if s[:1] in ("=", "+", "-", "@", "\t", "\r"):
        s = "'" + s
    return s


def csv_fatture(fatture: list[Fattura]) -> str:
    righe = [["Numero", "Data", "Cliente", "Attività", "Importo", "Incassato", "Da incassare", "Da verificare"]]
    for x in sorted(fatture, key=lambda x: (x.data, x.id)):
        righe.append([x.numero, x.data.isoformat(), x.attivita.committente.denominazione, x.attivita.nome,
                      x.importo, x.incassato, x.residuo, "sì" if x.da_verificare else ""])
    return _csv(righe)


def csv_incassi(incassi: list[Incasso]) -> str:
    righe = [["Data incasso", "Importo", "Fattura", "Data fattura", "Cliente", "Attività", "Da verificare"]]
    for i in sorted(incassi, key=lambda i: (i.data, i.id)):
        fa = i.fattura
        righe.append([i.data.isoformat(), i.importo, fa.numero, fa.data.isoformat(),
                      fa.attivita.committente.denominazione, fa.attivita.nome, "sì" if i.stimata else ""])
    return _csv(righe)
