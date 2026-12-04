"""Area dello studio: portafoglio clienti, anagrafiche, inviti, collaboratori, registro."""
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from . import posta
from .estensioni import db
from .models import Forfettario, Registro, Ruolo, Utente
from .moduli import ForfettarioForm, InvitoClienteForm, InvitoStudioForm, VuotoForm
from .servizi import portafoglio as calcola_portafoglio
from .sicurezza import (crea_token, forfettario_accessibile, link_esterno, registra, richiede_admin,
                        richiede_studio)
from .utils import oggi

bp = Blueprint("studio", __name__, url_prefix="/studio")


def _invia_invito(u: Utente) -> tuple[bool, str]:
    ore = current_app.config["INVITO_VALIDITA_ORE"]
    link = link_esterno("auth.imposta_password_da_link", token=crea_token(u, "invito"))
    return posta.invia(u.email, *posta.testo_invito(u.nome, link, ore)), link


def _reset_2fa(u: Utente) -> None:
    """Per chi ha perso il telefono. Chiude anche le sessioni aperte."""
    u.totp_attivo = False
    u.totp_secret = None
    u.totp_ultimo = None
    u.versione_sessione += 1


def _email_libera(email: str, escludi_id: int | None = None) -> bool:
    q = select(Utente.id).where(Utente.email == email)
    if escludi_id:
        q = q.where(Utente.id != escludi_id)
    return db.session.scalar(q) is None


def _esito_invito(inviata: bool, link: str, email: str):
    if inviata:
        flash(f"Invito inviato a {email}.", "ok")
    else:
        flash(f"Email non inviata (SMTP non configurato o in errore). Link di attivazione da consegnare: {link}",
              "errore")


@bp.route("/")
@richiede_studio
def portafoglio():
    tutti = request.args.get("tutti") == "1"
    righe = calcola_portafoglio(current_user.studio_id, oggi(), includi_inattivi=tutti)
    conteggi = {}
    for r in righe:
        conteggi[r.analisi.rischio] = conteggi.get(r.analisi.rischio, 0) + 1
    return render_template("studio/portafoglio.html", righe=righe, conteggi=conteggi, tutti=tutti,
                           anno=oggi().year)


@bp.route("/forfettari/nuovo", methods=["GET", "POST"])
@richiede_studio
def nuovo_forfettario():
    form = ForfettarioForm()
    if form.validate_on_submit():
        f = Forfettario(studio_id=current_user.studio_id)
        _applica_form(form, f)
        db.session.add(f)
        db.session.flush()
        registra("crea", f, f"Nuovo cliente forfettario {f.nome}")
        db.session.commit()
        flash(f"{f.nome} aggiunto.", "ok")
        return redirect(url_for("studio.scheda", fid=f.id))
    return render_template("studio/forfettario_form.html", form=form, f=None)


def _applica_form(form: ForfettarioForm, f: Forfettario):
    f.nome = form.nome.data.strip()
    f.codice_fiscale = form.codice_fiscale.data or None
    f.partita_iva = form.partita_iva.data or None
    f.email = form.email.data or None
    f.inizio_attivita = form.inizio_attivita.data
    f.aliquota = int(form.aliquota.data)
    f.coefficiente = form.coefficiente.data
    f.inps = form.inps.data
    f.giorni_pagamento = form.giorni_pagamento.data
    f.note = (form.note.data or "").strip() or None
    f.attivo = form.attivo.data


@bp.route("/forfettari/<int:fid>", methods=["GET", "POST"])
@richiede_studio
def scheda(fid):
    f = forfettario_accessibile(fid)
    form = ForfettarioForm(obj=f)
    if request.method == "GET":
        form.aliquota.data = str(f.aliquota)
    if form.validate_on_submit():
        _applica_form(form, f)
        registra("modifica", f, "Anagrafica e parametri fiscali aggiornati")
        db.session.commit()
        flash("Dati del cliente aggiornati.", "ok")
        return redirect(url_for("studio.scheda", fid=f.id))
    invito = InvitoClienteForm(email=f.email or "")
    return render_template("studio/forfettario_form.html", form=form, f=f, invito=invito, azione=VuotoForm(),
                           cliente=f.utente_cliente)


@bp.route("/forfettari/<int:fid>/invita", methods=["POST"])
@richiede_studio
def invita_cliente(fid):
    f = forfettario_accessibile(fid)
    form = InvitoClienteForm()
    if not form.validate_on_submit():
        for e in form.email.errors:
            flash(e, "errore")
        return redirect(url_for("studio.scheda", fid=f.id))
    u = f.utente_cliente
    if u is not None and u.password_hash:
        flash("Il cliente ha già attivato l'accesso.", "errore")
        return redirect(url_for("studio.scheda", fid=f.id))
    if not _email_libera(form.email.data, u.id if u else None):
        flash("Questa email è già usata da un altro utente.", "errore")
        return redirect(url_for("studio.scheda", fid=f.id))
    if u is None:
        u = Utente(studio_id=current_user.studio_id, ruolo=Ruolo.CLIENTE, forfettario_id=f.id,
                   nome=f.nome, email=form.email.data, attivo=True)
        db.session.add(u)
    else:
        u.email = form.email.data
        u.attivo = True
    if not f.email:
        f.email = form.email.data
    db.session.flush()
    registra("invito", u, f"Invito al cliente {u.email}", forfettario_id=f.id)
    db.session.commit()
    _esito_invito(*_invia_invito(u), u.email)
    return redirect(url_for("studio.scheda", fid=f.id))


@bp.route("/forfettari/<int:fid>/accesso/<azione>", methods=["POST"])
@richiede_studio
def accesso_cliente(fid, azione):
    f = forfettario_accessibile(fid)
    u = f.utente_cliente
    if u is None or azione not in ("revoca", "ripristina", "reset2fa") or not VuotoForm().validate_on_submit():
        abort(400)
    if azione == "reset2fa":
        _reset_2fa(u)
        registra("2fa_reimpostata", u, f"Verifica in due passaggi reimpostata per {u.email}", forfettario_id=f.id)
        db.session.commit()
        flash("Verifica in due passaggi reimpostata: il cliente accederà con la sola password.", "ok")
        return redirect(url_for("studio.scheda", fid=f.id))
    u.attivo = azione == "ripristina"
    u.versione_sessione += 1  # chiude subito eventuali sessioni aperte
    registra(f"accesso_{azione}", u, f"Accesso del cliente {u.email}: {azione}", forfettario_id=f.id)
    db.session.commit()
    flash("Accesso del cliente revocato." if azione == "revoca" else "Accesso del cliente ripristinato.", "ok")
    return redirect(url_for("studio.scheda", fid=f.id))


@bp.route("/utenti", methods=["GET", "POST"])
@richiede_admin
def utenti():
    form = InvitoStudioForm()
    if form.validate_on_submit():
        if not _email_libera(form.email.data):
            form.email.errors = ["Questa email è già usata da un altro utente."]
        else:
            u = Utente(studio_id=current_user.studio_id, ruolo=form.ruolo.data, nome=form.nome.data.strip(),
                       email=form.email.data, attivo=True)
            db.session.add(u)
            db.session.flush()
            registra("invito", u, f"Invito collaboratore {u.email} ({u.ruolo})")
            db.session.commit()
            _esito_invito(*_invia_invito(u), u.email)
            return redirect(url_for("studio.utenti"))
    lista = db.session.scalars(select(Utente).where(
        Utente.studio_id == current_user.studio_id, Utente.ruolo != Ruolo.CLIENTE).order_by(Utente.nome))
    return render_template("studio/utenti.html", form=form, utenti=list(lista), azione=VuotoForm(),
                           etichette=Ruolo.ETICHETTE)


@bp.route("/utenti/<int:uid>/<azione>", methods=["POST"])
@richiede_admin
def utente_azione(uid, azione):
    u = db.session.scalars(select(Utente).where(
        Utente.id == uid, Utente.studio_id == current_user.studio_id, Utente.ruolo != Ruolo.CLIENTE)).first()
    if u is None:
        abort(404)
    if not VuotoForm().validate_on_submit() or azione not in ("disattiva", "riattiva", "reinvita", "reset2fa"):
        abort(400)
    if u.id == current_user.id:
        flash("Non puoi modificare il tuo stesso accesso da qui.", "errore")
        return redirect(url_for("studio.utenti"))
    if azione == "reinvita":
        if u.password_hash:
            flash("L'utente ha già attivato l'accesso: può usare «Password dimenticata».", "errore")
        else:
            _esito_invito(*_invia_invito(u), u.email)
        return redirect(url_for("studio.utenti"))
    if azione == "reset2fa":
        _reset_2fa(u)
        registra("2fa_reimpostata", u, f"{u.email}")
        db.session.commit()
        flash("Verifica in due passaggi reimpostata: al prossimo accesso l'utente la configurerà di nuovo.", "ok")
        return redirect(url_for("studio.utenti"))
    u.attivo = azione == "riattiva"
    u.versione_sessione += 1
    registra(f"utente_{azione}", u, f"{u.email}")
    db.session.commit()
    flash("Utente aggiornato.", "ok")
    return redirect(url_for("studio.utenti"))


@bp.route("/registro")
@richiede_admin
def registro():
    q = (select(Registro).outerjoin(Utente, Registro.utente_id == Utente.id)
         .where((Utente.studio_id == current_user.studio_id) | (Registro.utente_id.is_(None)))
         .options(selectinload(Registro.utente), selectinload(Registro.forfettario))
         .order_by(Registro.quando.desc(), Registro.id.desc()).limit(300))
    fid = request.args.get("forfettario", type=int)
    if fid:
        q = q.where(Registro.forfettario_id == fid)
    return render_template("studio/registro.html", voci=list(db.session.scalars(q)))
