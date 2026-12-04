"""Autenticazione, controllo degli accessi e registro delle operazioni.

REGOLA: ogni lettura di dati di un forfettario passa da `forfettario_accessibile()`
e ogni entità figlia da `del_forfettario()`. Non usare mai Model.query.get(id)
nelle viste: un id preso dall'URL non deve mai bastare per leggere un dato.
"""
import base64
import hashlib
import io
from datetime import timedelta, timezone
from functools import wraps

import pyotp
import qrcode
import qrcode.image.svg
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from flask import abort, current_app, request, url_for
from flask_login import current_user, login_required
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import select

from .estensioni import db, login_manager
from .models import Forfettario, Registro, Ruolo, Utente
from .utils import adesso_utc

_ph = PasswordHasher()
# Hash fittizio: verificato anche per email inesistenti, così i tempi di risposta non rivelano chi è registrato
_HASH_FITTIZIO = _ph.hash("password-fittizia-per-tempi-costanti")


# ---------------- Password ----------------
def hash_password(pw: str) -> str:
    return _ph.hash(pw)


def verifica_password(utente: Utente | None, pw: str) -> bool:
    h = utente.password_hash if utente and utente.password_hash else None
    try:
        return _ph.verify(h or _HASH_FITTIZIO, pw) and h is not None
    except (VerificationError, InvalidHashError):
        return False


def imposta_password(utente: Utente, pw: str) -> None:
    utente.password_hash = hash_password(pw)
    utente.versione_sessione = (utente.versione_sessione or 0) + 1  # chiude le altre sessioni, invalida i link
    utente.tentativi_falliti = 0
    utente.bloccato_fino = None


def problemi_password(pw: str, utente: Utente | None = None) -> str | None:
    minimo = current_app.config["PASSWORD_MIN"]
    if len(pw) < minimo:
        return f"La password deve avere almeno {minimo} caratteri."
    if len(pw) > 200:
        return "La password è troppo lunga."
    if utente and utente.email and utente.email.split("@")[0].lower() in pw.lower():
        return "La password non deve contenere il tuo indirizzo email."
    return None


def bloccato(utente: Utente) -> bool:
    fino = utente.bloccato_fino
    if fino is None:
        return False
    if fino.tzinfo is None:  # SQLite (sviluppo) non conserva il fuso: le date sono salvate in UTC
        fino = fino.replace(tzinfo=timezone.utc)
    return fino > adesso_utc()


def registra_tentativo_fallito(utente: Utente) -> None:
    utente.tentativi_falliti = (utente.tentativi_falliti or 0) + 1
    if utente.tentativi_falliti >= current_app.config["LOGIN_MAX_TENTATIVI"]:
        utente.bloccato_fino = adesso_utc() + timedelta(minutes=current_app.config["LOGIN_BLOCCO_MINUTI"])
        utente.tentativi_falliti = 0


# ---------------- Sessione (Flask-Login) ----------------
@login_manager.user_loader
def _carica_utente(ident: str):
    try:
        uid, ver = (int(x) for x in ident.split(":", 1))
    except (ValueError, AttributeError):
        return None
    u = db.session.get(Utente, uid)
    if u is None or u.versione_sessione != ver or not u.is_active:
        return None
    return u


# ---------------- Autenticazione a due fattori (TOTP) ----------------
def nuovo_segreto_totp() -> str:
    return pyotp.random_base32()


def uri_totp(segreto: str, email: str) -> str:
    emittente = f"Forfé - {current_app.config['STUDIO_NOME']}"
    return pyotp.TOTP(segreto).provisioning_uri(name=email, issuer_name=emittente)


def qr_svg_data_uri(testo: str) -> str:
    img = qrcode.make(testo, image_factory=qrcode.image.svg.SvgPathImage, box_size=8)
    buf = io.BytesIO()
    img.save(buf)
    return "data:image/svg+xml;base64," + base64.b64encode(buf.getvalue()).decode()


def verifica_totp(segreto: str, codice: str, ultimo: int | None) -> int | None:
    """Restituisce il contatore del codice valido (tolleranza ±30 s), None se non valido o già usato."""
    codice = (codice or "").replace(" ", "")
    if not (codice.isdigit() and len(codice) == 6):
        return None
    t = pyotp.TOTP(segreto)
    ora = adesso_utc()
    base = t.timecode(ora)
    for delta in (0, -1, 1):
        contatore = base + delta
        if t.generate_otp(contatore) == codice:
            if ultimo is not None and contatore <= ultimo:
                return None
            return contatore
    return None


# ---------------- Link firmati (invito / reset password) ----------------
def _serializer(scopo: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt=f"forfe-{scopo}")


def _impronta(u: Utente) -> str:
    # Cambia quando cambia la password: il link diventa inutilizzabile dopo l'uso
    return hashlib.sha256(f"{u.versione_sessione}:{u.password_hash or ''}".encode()).hexdigest()[:16]


def crea_token(utente: Utente, scopo: str) -> str:
    return _serializer(scopo).dumps({"u": utente.id, "i": _impronta(utente)})


def leggi_token(token: str, scopo: str, ore: int) -> Utente | None:
    try:
        dati = _serializer(scopo).loads(token, max_age=ore * 3600)
    except (SignatureExpired, BadSignature):
        return None
    u = db.session.get(Utente, dati.get("u"))
    if u is None or not u.attivo or _impronta(u) != dati.get("i"):
        return None
    return u


def link_esterno(endpoint: str, **valori) -> str:
    """URL assoluto costruito da BASE_URL, mai dall'header Host della richiesta."""
    base = current_app.config["BASE_URL"]
    with current_app.test_request_context(base_url=base):
        return url_for(endpoint, _external=True, **valori)


# ---------------- Autorizzazione ----------------
def richiede_studio(f):
    @wraps(f)
    @login_required
    def wrapper(*a, **kw):
        if not current_user.is_studio:
            abort(403)
        return f(*a, **kw)
    return wrapper


def richiede_admin(f):
    @wraps(f)
    @login_required
    def wrapper(*a, **kw):
        if not current_user.is_admin:
            abort(403)
        return f(*a, **kw)
    return wrapper


def forfettario_accessibile(fid: int) -> Forfettario:
    """Il forfettario richiesto, se l'utente corrente può vederlo; altrimenti 404 (non 403: non riveliamo che esiste)."""
    q = select(Forfettario).where(Forfettario.id == fid, Forfettario.studio_id == current_user.studio_id)
    if current_user.ruolo == Ruolo.CLIENTE:
        q = q.where(Forfettario.id == current_user.forfettario_id, Forfettario.attivo.is_(True))
    f = db.session.scalars(q).first()
    if f is None:
        abort(404)
    return f


def del_forfettario(model, oid: int, forfettario: Forfettario):
    obj = db.session.scalars(
        select(model).where(model.id == oid, model.forfettario_id == forfettario.id)).first()
    if obj is None:
        abort(404)
    return obj


# ---------------- Registro operazioni ----------------
def registra(azione: str, oggetto=None, descrizione: str = "", forfettario_id: int | None = None,
             utente: Utente | None = None) -> None:
    """Aggiunge una voce al registro (salvata con il commit dell'operazione)."""
    u = utente if utente is not None else (current_user if current_user and current_user.is_authenticated else None)
    if forfettario_id is None and oggetto is not None:
        forfettario_id = getattr(oggetto, "forfettario_id", None)
        if forfettario_id is None and isinstance(oggetto, Forfettario):
            forfettario_id = oggetto.id
    try:
        ip = request.remote_addr or ""
    except RuntimeError:
        ip = ""
    db.session.add(Registro(
        utente_id=u.id if u is not None else None,
        forfettario_id=forfettario_id,
        azione=azione,
        oggetto=type(oggetto).__name__.lower() if oggetto is not None else "",
        oggetto_id=getattr(oggetto, "id", None),
        descrizione=descrizione[:500],
        ip=ip[:45],
    ))
