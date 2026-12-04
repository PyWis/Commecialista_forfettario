"""API REST v1 (JSON) — soprattutto per la fatturazione elettronica.

Autenticazione: intestazione `Authorization: Bearer <chiave>`. Le chiavi si creano dalla pagina
«Chiavi API» (account) e si vedono una sola volta; nel database resta solo l'hash SHA-256.

Ambito di una chiave:
- chiave di un utente dello studio: tutti i clienti dello studio, oppure un solo cliente se indicato;
- chiave di un cliente: solo i propri dati.
Le operazioni di scrittura richiedono una chiave con permesso di scrittura.

Errori: {"errore": {"codice": "...", "messaggio": "...", "dettagli": [...]}} con codice HTTP coerente.
Specifica completa: GET /api/v1/openapi.json — guida: docs/API.md
"""
import base64
import hashlib
import hmac
import secrets
from datetime import date
from decimal import Decimal
from functools import wraps

from flask import Blueprint, Response, current_app, g, jsonify, request
from sqlalchemy import select
from werkzeug.datastructures import MultiDict

from . import servizi, servizi_fe
from .estensioni import csrf, db
from .fatturapa.leggi import ErroreLettura
from .models import ChiaveApi, Committente, Fattura, FatturaElettronica, Forfettario, Ruolo
from .moduli import CommittenteForm
from .sicurezza import registra
from .utils import adesso_utc, oggi, parse_importo

bp = Blueprint("api", __name__, url_prefix="/api/v1")
csrf.exempt(bp)

PREFISSO = "forfe_"


# ---------------------------------------------------------------------------------------------
# Chiavi
# ---------------------------------------------------------------------------------------------
def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def crea_chiave(utente, nome: str, scrittura: bool, forfettario_id: int | None) -> tuple[ChiaveApi, str]:
    token = PREFISSO + secrets.token_urlsafe(32)
    if utente.ruolo == Ruolo.CLIENTE:
        forfettario_id = utente.forfettario_id
    k = ChiaveApi(studio_id=utente.studio_id, utente_id=utente.id, forfettario_id=forfettario_id,
                  nome=nome[:100], prefisso=token[:14], hash=_hash(token), scrittura=scrittura)
    db.session.add(k)
    return k, token


class ErroreApi(Exception):
    def __init__(self, stato: int, codice: str, messaggio: str, dettagli=None):
        super().__init__(messaggio)
        self.stato, self.codice, self.messaggio, self.dettagli = stato, codice, messaggio, dettagli or []


@bp.errorhandler(ErroreApi)
def _errore(e: ErroreApi):
    corpo = {"errore": {"codice": e.codice, "messaggio": e.messaggio}}
    if e.dettagli:
        corpo["errore"]["dettagli"] = e.dettagli
    return jsonify(corpo), e.stato


def autenticata(scrittura: bool = False):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            intest = request.headers.get("Authorization", "")
            if not intest.startswith("Bearer "):
                raise ErroreApi(401, "non_autenticato", "Manca l'intestazione Authorization: Bearer <chiave>.")
            k = db.session.scalars(select(ChiaveApi).where(ChiaveApi.hash == _hash(intest[7:].strip()))).first()
            if k is None or not k.attiva or not k.utente.is_active:
                raise ErroreApi(401, "chiave_non_valida", "Chiave API non valida o revocata.")
            if scrittura and not k.scrittura:
                raise ErroreApi(403, "sola_lettura", "Questa chiave è di sola lettura.")
            k.ultimo_uso = adesso_utc()
            g.chiave = k
            return fn(*a, **kw)
        return wrapper
    return deco


def _forfettario(fid: int) -> Forfettario:
    k: ChiaveApi = g.chiave
    f = db.session.scalars(select(Forfettario).where(
        Forfettario.id == fid, Forfettario.studio_id == k.studio_id)).first()
    if f is None or (k.forfettario_id and k.forfettario_id != fid) or (
            k.utente.ruolo == Ruolo.CLIENTE and (k.utente.forfettario_id != fid or not f.attivo)):
        raise ErroreApi(404, "non_trovato", "Cliente non trovato.")
    return f


def _registra(azione, oggetto, descrizione):
    registra(azione, oggetto, "API: " + descrizione, utente=g.chiave.utente)


def _json() -> dict:
    d = request.get_json(silent=True)
    if not isinstance(d, dict):
        raise ErroreApi(400, "json_non_valido", "Il corpo deve essere un oggetto JSON.")
    return d


def _data(v, campo: str, obbligatoria=True) -> date | None:
    if v in (None, "") and not obbligatoria:
        return None
    try:
        return date.fromisoformat(str(v))
    except ValueError:
        raise ErroreApi(422, "dati_non_validi", f"«{campo}» deve essere una data AAAA-MM-GG.") from None


def _anno_param() -> int | None:
    a = request.args.get("anno", type=int)
    if a is not None and not 2000 <= a <= 2100:
        raise ErroreApi(422, "dati_non_validi", "Anno non valido.")
    return a


# ---------------------------------------------------------------------------------------------
# Serializzazione
# ---------------------------------------------------------------------------------------------
def _n(v):
    return None if v is None else f"{Decimal(v):.2f}"


def js_forfettario(f: Forfettario) -> dict:
    return {"id": f.id, "nome": f.nome, "codice_fiscale": f.codice_fiscale, "partita_iva": f.partita_iva,
            "email": f.email, "attivo": f.attivo, "inizio_attivita": f.inizio_attivita and f.inizio_attivita.isoformat(),
            "aliquota": f.aliquota, "coefficiente": _n(f.coefficiente), "gestione": f.gestione,
            "riduzione_35": f.riduzione_35, "aliquota_contributi": _n(f.inps),
            "sede": {"indirizzo": f.indirizzo, "cap": f.cap, "comune": f.comune, "provincia": f.provincia,
                     "nazione": f.nazione},
            "codici_ateco": [{"codice": a.codice, "descrizione": a.descrizione, "coefficiente": _n(a.coefficiente),
                              "principale": a.principale} for a in f.ateco]}


def js_committente(c: Committente) -> dict:
    return {"id": c.id, "tipo": c.tipo, "denominazione": c.denominazione, "azienda": c.azienda, "nome": c.nome,
            "cognome": c.cognome, "piva": c.piva, "cf": c.cf, "id_estero": c.id_estero, "paese": c.paese,
            "email": c.email, "codice_destinatario": c.codice_destinatario, "pec": c.pec,
            "sede": {"indirizzo": c.indirizzo, "cap": c.cap, "comune": c.comune, "provincia": c.provincia,
                     "nazione": c.nazione}}


def js_fattura(fa: Fattura) -> dict:
    fe = fa.elettronica
    return {"id": fa.id, "numero": fa.numero, "data": fa.data.isoformat(), "tipo_documento": fa.tipo_documento,
            "importo": _n(fa.importo), "rivalsa": _n(fa.rivalsa), "bollo": _n(fa.bollo),
            "incassato": _n(fa.incassato), "residuo": _n(fa.residuo), "descrizione": fa.descrizione,
            "attivita_id": fa.attivita_id, "committente_id": fa.attivita.committente_id,
            "fattura_elettronica_id": fe.id if fe else None}


def js_fe(fe: FatturaElettronica, dettaglio: bool = False) -> dict:
    d = {"id": fe.id, "direzione": fe.direzione, "tipo_documento": fe.tipo_documento, "numero": fe.numero,
         "data": fe.data.isoformat(), "controparte": fe.controparte, "controparte_piva": fe.controparte_piva,
         "controparte_cf": fe.controparte_cf, "importo": _n(fe.importo), "nome_file": fe.nome_file,
         "stato": fe.stato, "stato_descrizione": fe.etichetta_stato, "identificativo_sdi": fe.identificativo_sdi,
         "fattura_id": fe.fattura_id, "avvisi": fe.avvisi or None, "errore": fe.errore or None,
         "xml_url": f"/api/v1/forfettari/{fe.forfettario_id}/fatture-elettroniche/{fe.id}/xml"}
    if dettaglio:
        d["notifiche"] = [{"tipo": n.tipo, "identificativo_sdi": n.identificativo_sdi,
                           "data_ora": n.data_ora and n.data_ora.isoformat(), "descrizione": n.descrizione}
                          for n in fe.notifiche]
    return d


def _fe(f: Forfettario, fe_id: int) -> FatturaElettronica:
    fe = db.session.scalars(select(FatturaElettronica).where(
        FatturaElettronica.id == fe_id, FatturaElettronica.forfettario_id == f.id)).first()
    if fe is None:
        raise ErroreApi(404, "non_trovato", "Fattura elettronica non trovata.")
    return fe


# ---------------------------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------------------------
@bp.get("/me")
@autenticata()
def me():
    k = g.chiave
    return {"chiave": k.nome, "prefisso": k.prefisso, "scrittura": k.scrittura, "utente": k.utente.email,
            "ruolo": k.utente.ruolo, "forfettario_id": k.forfettario_id}


@bp.get("/forfettari")
@autenticata()
def forfettari():
    k = g.chiave
    q = select(Forfettario).where(Forfettario.studio_id == k.studio_id)
    fid = k.forfettario_id or (k.utente.forfettario_id if k.utente.ruolo == Ruolo.CLIENTE else None)
    if fid:
        q = q.where(Forfettario.id == fid)
    return {"dati": [js_forfettario(f) for f in db.session.scalars(q.order_by(Forfettario.nome))]}


@bp.get("/forfettari/<int:fid>")
@autenticata()
def forfettario(fid):
    return js_forfettario(_forfettario(fid))


@bp.get("/forfettari/<int:fid>/committenti")
@autenticata()
def committenti(fid):
    f = _forfettario(fid)
    lista = db.session.scalars(select(Committente).where(Committente.forfettario_id == f.id).order_by(Committente.id))
    return {"dati": [js_committente(c) for c in lista]}


@bp.post("/forfettari/<int:fid>/committenti")
@autenticata(scrittura=True)
def crea_committente(fid):
    f = _forfettario(fid)
    d = _json()
    sede = d.get("sede") or {}
    piatti = {k: v for k, v in d.items() if not isinstance(v, (dict, list))}
    piatti.update({k: v for k, v in sede.items() if isinstance(v, str)})
    form = CommittenteForm(formdata=MultiDict({k: str(v) for k, v in piatti.items() if v is not None}),
                           meta={"csrf": False})
    if not form.validate():
        raise ErroreApi(422, "dati_non_validi", "Dati del cliente non validi.",
                        [f"{k}: {m}" for k, ms in form.errors.items() for m in ms])
    c = Committente(forfettario_id=f.id)
    form.populate_obj(c)
    db.session.add(c)
    db.session.flush()
    _registra("crea", c, c.denominazione)
    db.session.commit()
    return js_committente(c), 201


@bp.get("/forfettari/<int:fid>/fatture")
@autenticata()
def fatture(fid):
    f = _forfettario(fid)
    anno = _anno_param()
    lista = [x for x in servizi.fatture(f) if anno is None or x.data.year == anno]
    return {"dati": [js_fattura(x) for x in lista]}


@bp.get("/forfettari/<int:fid>/fatture-elettroniche")
@autenticata()
def lista_fe(fid):
    f = _forfettario(fid)
    direzione = request.args.get("direzione")
    if direzione not in (None, "emessa", "ricevuta"):
        raise ErroreApi(422, "dati_non_validi", "direzione deve essere «emessa» o «ricevuta».")
    lista = servizi_fe.fatture_elettroniche(f, direzione, _anno_param(), request.args.get("stato"))
    return {"dati": [js_fe(x) for x in lista]}


@bp.post("/forfettari/<int:fid>/fatture-elettroniche")
@autenticata(scrittura=True)
def crea_fe(fid):
    """Crea fattura + XML FatturaPA validato. Con "invia": true la trasmette subito allo SDI."""
    f = _forfettario(fid)
    d = _json()
    compenso = parse_importo(d.get("compenso"))
    try:
        cid = int(d.get("committente_id"))
    except (TypeError, ValueError):
        raise ErroreApi(422, "dati_non_validi", "committente_id obbligatorio.") from None
    n = servizi_fe.NuovaFattura(
        committente_id=cid, descrizione=str(d.get("descrizione") or "").strip(), compenso=compenso,
        data=_data(d.get("data") or oggi().isoformat(), "data"), numero=str(d.get("numero") or ""),
        attivita_id=d.get("attivita_id"), tipo_documento=str(d.get("tipo_documento") or "TD01"),
        rivalsa_inps=d.get("rivalsa_inps"), bollo_addebitato=d.get("bollo_addebitato"),
        incassata_il=_data(d.get("incassata_il"), "incassata_il", obbligatoria=False))
    try:
        fa = servizi_fe.crea_fattura(f, n)
        fe = servizi_fe.genera_per_fattura(fa)
        db.session.flush()
        messaggio = None
        if d.get("invia"):
            messaggio = servizi_fe.invia(fe)
    except (servizi_fe.ErroreFE, servizi_fe.PeriodoChiuso) as e:
        db.session.rollback()
        dettagli = getattr(e, "errori", [str(e)])
        raise ErroreApi(422, "fattura_non_valida", dettagli[0], dettagli) from None
    _registra("crea", fe, f"Fattura elettronica {fa.numero} del {fa.data:%d/%m/%Y} – {fa.importo} €")
    db.session.commit()
    corpo = js_fe(fe, dettaglio=True)
    corpo["fattura"] = js_fattura(fa)
    if messaggio:
        corpo["messaggio"] = messaggio
    return corpo, 201


@bp.post("/forfettari/<int:fid>/fatture/<int:fa_id>/fattura-elettronica")
@autenticata(scrittura=True)
def genera_fe(fid, fa_id):
    f = _forfettario(fid)
    fa = db.session.scalars(select(Fattura).where(Fattura.id == fa_id, Fattura.forfettario_id == f.id)).first()
    if fa is None:
        raise ErroreApi(404, "non_trovato", "Fattura non trovata.")
    try:
        servizi_fe.controlla_periodo(f, fa.data)
        fe = servizi_fe.genera_per_fattura(fa)
    except (servizi_fe.ErroreFE, servizi_fe.PeriodoChiuso) as e:
        db.session.rollback()
        dettagli = getattr(e, "errori", [str(e)])
        raise ErroreApi(422, "fattura_non_valida", dettagli[0], dettagli) from None
    db.session.flush()
    _registra("genera_xml", fe, f"XML fattura {fa.numero}")
    db.session.commit()
    return js_fe(fe, dettaglio=True), 201


@bp.get("/forfettari/<int:fid>/fatture-elettroniche/<int:fe_id>")
@autenticata()
def dettaglio_fe(fid, fe_id):
    return js_fe(_fe(_forfettario(fid), fe_id), dettaglio=True)


@bp.get("/forfettari/<int:fid>/fatture-elettroniche/<int:fe_id>/xml")
@autenticata()
def xml_fe(fid, fe_id):
    fe = _fe(_forfettario(fid), fe_id)
    nome = fe.nome_file or f"fattura-{fe.id}.xml"
    return Response(fe.xml, mimetype="application/xml",
                    headers={"Content-Disposition": f'attachment; filename="{nome}"'})


@bp.post("/forfettari/<int:fid>/fatture-elettroniche/<int:fe_id>/invia")
@autenticata(scrittura=True)
def invia_fe(fid, fe_id):
    fe = _fe(_forfettario(fid), fe_id)
    try:
        messaggio = servizi_fe.invia(fe)
    except servizi_fe.ErroreFE as e:
        db.session.rollback()
        raise ErroreApi(409, "invio_non_riuscito", str(e)) from None
    _registra("invia_sdi", fe, f"Invio fattura {fe.numero} ({fe.provider})")
    db.session.commit()
    corpo = js_fe(fe, dettaglio=True)
    corpo["messaggio"] = messaggio
    return corpo


def _corpo_file() -> tuple[bytes, str]:
    if request.files:
        fs = next(iter(request.files.values()))
        return fs.read(), fs.filename or "file"
    dati = request.get_data()
    if not dati:
        raise ErroreApi(400, "corpo_vuoto", "Invia il file nel corpo della richiesta o come multipart.")
    nome = request.args.get("nome") or {"application/zip": "file.zip", "application/pkcs7-mime": "file.xml.p7m"}.get(
        request.mimetype, "file.xml")
    return dati, nome


@bp.post("/forfettari/<int:fid>/fatture-elettroniche/<int:fe_id>/notifiche")
@autenticata(scrittura=True)
def notifica_fe(fid, fe_id):
    f = _forfettario(fid)
    fe = _fe(f, fe_id)
    dati, _ = _corpo_file()
    try:
        servizi_fe.applica_notifica(f, dati, fe)
    except (servizi_fe.ErroreFE, ErroreLettura) as e:
        db.session.rollback()
        raise ErroreApi(422, "notifica_non_valida", str(e)) from None
    _registra("notifica_sdi", fe, f"{fe.notifiche[-1].tipo} per fattura {fe.numero}")
    db.session.commit()
    return js_fe(fe, dettaglio=True)


@bp.post("/forfettari/<int:fid>/fatture-elettroniche/import")
@autenticata(scrittura=True)
def importa_fe(fid):
    """Importa XML, .p7m o ZIP (anche dal cassetto fiscale). Idempotente: i file già importati sono saltati."""
    f = _forfettario(fid)
    dati, nome = _corpo_file()
    es = servizi_fe.importa(f, dati, nome)
    if es.create:
        _registra("importa_fe", f, f"{es.emesse} emesse, {es.ricevute} ricevute")
    db.session.commit()
    return {"emesse": es.emesse, "ricevute": es.ricevute, "duplicate": es.duplicate, "collegate": es.collegate,
            "errori": es.errori, "avvisi": es.avvisi, "dati": [js_fe(x) for x in es.create]}, (
        201 if es.create else 200)


@bp.get("/forfettari/<int:fid>/scadenze")
@autenticata()
def scadenze(fid):
    f = _forfettario(fid)
    anno = _anno_param() or oggi().year
    return {"anno": anno, "dati": [{
        "data": s.data.isoformat(), "codice": s.codice, "anno_riferimento": s.anno_riferimento,
        "descrizione": s.descrizione, "tipo": s.tipo, "importo": _n(s.importo), "pagato": _n(s.pagato),
        "residuo": _n(s.residuo), "chiave": s.chiave} for s in servizi.scadenze(f, anno)]}


@bp.get("/forfettari/<int:fid>/riepilogo")
@autenticata()
def riepilogo(fid):
    f = _forfettario(fid)
    anno = _anno_param() or oggi().year
    r = servizi.riepilogo(f, anno, oggi())
    c = servizi.calcolo_fiscale(f, anno)
    an = r.analisi
    return {"anno": anno, "soglia": {
        "incassato": _n(an.incassato), "soglia": _n(an.soglia), "percentuale": str(an.percentuale),
        "rischio": an.rischio, "proiezione_fine_anno": _n(an.ritmo), "con_fatture_aperte": _n(an.con_aperte),
        "messaggio": an.messaggio},
        "fiscale": {"ricavi": _n(c.ricavi), "reddito": _n(c.reddito), "contributi_dovuti": _n(c.contributi_dovuti),
                    "contributi_dedotti": _n(c.contributi_dedotti), "deduzione_stimata": c.deduzione_stimata,
                    "imponibile": _n(c.imponibile), "imposta": _n(c.imposta), "netto": _n(c.netto),
                    "righe_reddito": [{**x, "coefficiente": _n(x["coefficiente"]), "ricavi": _n(x["ricavi"]),
                                       "reddito": _n(x["reddito"])} for x in c.righe_reddito],
                    "note": c.note},
        "fatturato": _n(r.fatturato_anno), "crediti_aperti": _n(r.crediti_aperti),
        "fatture_scadute": len(r.scadute)}


# ---------------------------------------------------------------------------------------------
# Webhook dell'intermediario SDI
# ---------------------------------------------------------------------------------------------
@bp.post("/sdi/notifiche")
def webhook_sdi():
    """Ricevute SDI inoltrate dall'intermediario. Firma: X-Forfe-Firma: sha256=<HMAC-SHA256 del corpo>."""
    segreto = current_app.config.get("SDI_WEBHOOK_SECRET", "")
    if len(segreto) < 32:
        raise ErroreApi(503, "webhook_non_configurato", "Webhook SDI non configurato.")
    corpo = request.get_data()
    atteso = "sha256=" + hmac.new(segreto.encode(), corpo, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(atteso, request.headers.get("X-Forfe-Firma", "")):
        raise ErroreApi(401, "firma_non_valida", "Firma del webhook non valida.")
    xml = corpo
    if request.is_json:
        try:
            xml = base64.b64decode((request.get_json(silent=True) or {}).get("xml_base64", ""), validate=True)
        except ValueError:
            raise ErroreApi(422, "dati_non_validi", "xml_base64 non valido.") from None
    try:
        fe = servizi_fe.applica_notifica(None, xml)
    except (servizi_fe.ErroreFE, ErroreLettura) as e:
        db.session.rollback()
        raise ErroreApi(422, "notifica_non_valida", str(e)) from None
    registra("notifica_sdi", fe, f"Webhook: {fe.notifiche[-1].tipo} per fattura {fe.numero}")
    db.session.commit()
    return {"ok": True, "fattura_elettronica_id": fe.id, "stato": fe.stato}


@bp.get("/openapi.json")
def openapi():
    from .api_spec import specifica
    return jsonify(specifica())


