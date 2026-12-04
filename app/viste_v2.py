"""Area del forfettario, v2: documenti condivisi con lo studio e messaggi."""
import hashlib
import os
import re
import secrets
from pathlib import Path

from flask import abort, current_app, flash, g, redirect, render_template, request, send_file, url_for
from flask_login import current_user
from sqlalchemy import func, select, update

from . import posta
from .estensioni import db
from .models import Documento, Messaggio, Ruolo, Utente
from .moduli import DocumentoForm, MessaggioForm, VuotoForm
from .sicurezza import registra
from .viste_forfettario import _get, bp

ESTENSIONI = {
    ".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".xml": "application/xml", ".p7m": "application/pkcs7-mime", ".zip": "application/zip",
    ".txt": "text/plain", ".csv": "text/csv",
    ".doc": "application/msword", ".xls": "application/vnd.ms-excel",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".odt": "application/vnd.oasis.opendocument.text", ".ods": "application/vnd.oasis.opendocument.spreadsheet",
}
# Firma dei formati più comuni: un .pdf deve essere davvero un PDF, ecc.
FIRME = {".pdf": [b"%PDF"], ".png": [b"\x89PNG"], ".jpg": [b"\xff\xd8\xff"], ".jpeg": [b"\xff\xd8\xff"],
         ".zip": [b"PK\x03\x04", b"PK\x05\x06"], ".docx": [b"PK\x03\x04"], ".xlsx": [b"PK\x03\x04"],
         ".odt": [b"PK\x03\x04"], ".ods": [b"PK\x03\x04"]}


def cartella_documenti() -> Path:
    p = Path(current_app.config["UPLOAD_DIR"]).resolve() / "documenti"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _nome_sicuro(nome: str) -> str:
    nome = os.path.basename((nome or "").replace("\\", "/")).strip()
    nome = re.sub(r"[^\w.\- ()àèéìòùÀÈÉÌÒÙ]", "_", nome)[:150]
    return nome or "documento"


@bp.app_context_processor
def _conteggi():
    def conteggi_area():
        f = getattr(g, "forfettario", None)
        if f is None or not current_user.is_authenticated:
            return {}
        msg = db.session.scalar(select(func.count()).select_from(Messaggio).where(
            Messaggio.forfettario_id == f.id, Messaggio.letto.is_(False),
            Messaggio.dallo_studio.is_(not current_user.is_studio)))
        out = {"f.messaggi": msg}
        if current_user.is_studio:
            out["f.documenti"] = db.session.scalar(select(func.count()).select_from(Documento).where(
                Documento.forfettario_id == f.id, Documento.visto_da_studio.is_(False)))
        return out
    return {"conteggi_area": conteggi_area}


# ---------------- Documenti ----------------
@bp.route("/documenti", methods=["GET", "POST"])
def documenti():
    f = g.forfettario
    form = DocumentoForm()
    if form.validate_on_submit():
        fs = form.file.data
        if not fs or not fs.filename:
            form.file.errors = ["Scegli il file."]
        else:
            err = _salva_documento(f, fs, form)
            if err:
                form.file.errors = [err]
            else:
                return redirect(url_for("f.documenti"))
    categoria = request.args.get("categoria")
    q = select(Documento).where(Documento.forfettario_id == f.id)
    if categoria in Documento.CATEGORIE:
        q = q.where(Documento.categoria == categoria)
    lista = list(db.session.scalars(q.order_by(Documento.caricato.desc(), Documento.id.desc())))
    nuovi = {d.id for d in lista if not d.visto_da_studio} if current_user.is_studio else set()
    if nuovi:
        db.session.execute(update(Documento).where(Documento.id.in_(nuovi)).values(visto_da_studio=True))
        db.session.commit()
    return render_template("f/documenti.html", form=form, lista=lista, categorie=Documento.CATEGORIE,
                           categoria=categoria, nuovi=nuovi, azione=VuotoForm(),
                           max_mb=current_app.config["DOCUMENTI_MAX_MB"]), (400 if form.errors else 200)


def _salva_documento(f, fs, form) -> str | None:
    nome = _nome_sicuro(fs.filename)
    est = Path(nome).suffix.lower()
    if est not in ESTENSIONI:
        return "Formato non ammesso. Sono accettati: " + ", ".join(sorted(ESTENSIONI)) + "."
    limite = current_app.config["DOCUMENTI_MAX_MB"] * 1024 * 1024
    dati = fs.read(limite + 1)
    if len(dati) > limite:
        return f"Il file supera {current_app.config['DOCUMENTI_MAX_MB']} MB."
    if not dati:
        return "Il file è vuoto."
    if est in FIRME and not any(dati.startswith(x) for x in FIRME[est]):
        return "Il contenuto del file non corrisponde alla sua estensione."
    percorso = secrets.token_hex(16) + est
    (cartella_documenti() / percorso).write_bytes(dati)
    d = Documento(forfettario_id=f.id, nome=nome, mime=ESTENSIONI[est], dimensione=len(dati),
                  sha256=hashlib.sha256(dati).hexdigest(), percorso=percorso, categoria=form.categoria.data,
                  anno=form.anno.data, note=(form.note.data or "").strip(), caricato_da_id=current_user.id,
                  visto_da_studio=current_user.is_studio)
    db.session.add(d)
    db.session.flush()
    registra("carica", d, f"Documento {nome} ({Documento.CATEGORIE.get(d.categoria)})")
    db.session.commit()
    if not current_user.is_studio:
        _avvisa_studio(f, f"{f.nome} ha caricato un documento", f"{f.nome} ha caricato «{nome}».")
    flash("Documento caricato.", "ok")
    return None


@bp.route("/documenti/<int:did>")
def scarica_documento(did):
    d = _get(Documento, did)
    percorso = (cartella_documenti() / d.percorso).resolve()
    if percorso.parent != cartella_documenti() or not percorso.is_file():
        abort(404)
    registra("scarica", d, f"Documento {d.nome}")
    db.session.commit()
    return send_file(percorso, mimetype=d.mime, as_attachment=True, download_name=d.nome, max_age=0)


@bp.route("/documenti/<int:did>/elimina", methods=["POST"])
def elimina_documento(did):
    d = _get(Documento, did)
    if not VuotoForm().validate_on_submit():
        abort(400)
    if not current_user.is_studio and d.caricato_da_id != current_user.id:
        flash("Puoi eliminare solo i documenti caricati da te.", "errore")
        return redirect(url_for("f.documenti"))
    registra("elimina", d, f"Documento {d.nome}")
    percorso = cartella_documenti() / d.percorso
    db.session.delete(d)
    db.session.commit()
    percorso.unlink(missing_ok=True)
    flash("Documento eliminato.", "ok")
    return redirect(url_for("f.documenti"))


# ---------------- Messaggi ----------------
def _avvisa_studio(f, oggetto: str, testo: str):
    base = current_app.config["BASE_URL"]
    for u in db.session.scalars(select(Utente).where(Utente.studio_id == f.studio_id, Utente.attivo.is_(True),
                                                      Utente.ruolo == Ruolo.STUDIO_ADMIN)):
        posta.invia(u.email, oggetto, f"{testo}\n\nApri: {base}{url_for('f.dashboard', fid=f.id)}\n")


@bp.route("/messaggi", methods=["GET", "POST"])
def messaggi():
    f = g.forfettario
    form = MessaggioForm()
    if form.validate_on_submit():
        m = Messaggio(forfettario_id=f.id, autore_id=current_user.id, dallo_studio=current_user.is_studio,
                      testo=form.testo.data.strip())
        db.session.add(m)
        db.session.flush()
        registra("messaggio", m, "Nuovo messaggio")
        db.session.commit()
        base = current_app.config["BASE_URL"]
        if current_user.is_studio:
            c = f.utente_cliente
            if c and c.attivo and c.password_hash:
                posta.invia(c.email, f"{current_app.config['STUDIO_NOME']}: nuovo messaggio",
                            f"Hai un nuovo messaggio dallo studio.\n\nLeggilo su: {base}{url_for('f.messaggi')}\n")
        else:
            _avvisa_studio(f, f"Messaggio da {f.nome}", f"{f.nome} ha scritto un messaggio.")
        flash("Messaggio inviato.", "ok")
        return redirect(url_for("f.messaggi"))
    lista = list(db.session.scalars(select(Messaggio).where(Messaggio.forfettario_id == f.id)
                                    .order_by(Messaggio.creato, Messaggio.id)))
    da_segnare = [m.id for m in lista if not m.letto and m.dallo_studio != current_user.is_studio]
    if da_segnare:
        db.session.execute(update(Messaggio).where(Messaggio.id.in_(da_segnare)).values(letto=True))
        db.session.commit()
    return render_template("f/messaggi.html", form=form, lista=lista, nuovi=set(da_segnare))
