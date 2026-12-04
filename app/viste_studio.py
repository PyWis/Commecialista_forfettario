"""Area dello studio: portafoglio clienti, anagrafiche, inviti, collaboratori, registro."""
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import select
from sqlalchemy.orm import selectinload


from . import avvisi as avvisi_mod
from . import licenza, posta
from .estensioni import db
from .models import Forfettario, Registro, Ruolo, Studio, Utente
from .moduli import ForfettarioForm, InvitoClienteForm, InvitoStudioForm, LicenzaForm, MarchioForm, VuotoForm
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
    lista_avvisi = avvisi_mod.avvisi_studio(current_user.studio_id, oggi(), [r for r in righe if r.forfettario.attivo])
    livello = request.args.get("livello")
    return render_template("studio/portafoglio.html", righe=righe, conteggi=conteggi, tutti=tutti,
                           anno=oggi().year, avvisi=[a for a in lista_avvisi if not livello or a.livello == livello],
                           tutti_avvisi=lista_avvisi, per_cliente=avvisi_mod.per_forfettario(lista_avvisi),
                           livello=livello, licenza=licenza.stato(_studio(), oggi()))


def _studio() -> Studio:
    return db.session.get(Studio, current_user.studio_id)


@bp.route("/forfettari/nuovo", methods=["GET", "POST"])
@richiede_studio
def nuovo_forfettario():
    form = ForfettarioForm()
    st = licenza.stato(_studio(), oggi())
    if not st.puo_aggiungere:
        flash(st.messaggio, "errore")
        return redirect(url_for("studio.portafoglio"))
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
    f.gestione = form.gestione.data
    f.riduzione_35 = form.riduzione_35.data and f.gestione in ("artigiani", "commercianti")
    for campo in ("indirizzo", "cap", "comune", "provincia", "iban"):
        setattr(f, campo, (getattr(form, campo).data or "").strip() or None)
    f.rivalsa_inps = form.rivalsa_inps.data and f.gestione == "separata"
    f.bollo_addebitato = form.bollo_addebitato.data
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
        if form.attivo.data and not f.attivo and not licenza.stato(_studio(), oggi()).puo_aggiungere:
            flash("La licenza non consente altri clienti attivi: il cliente resta non attivo.", "errore")
            form.attivo.data = False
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


# ---------------- Marchio e licenza (v2) ----------------
LOGO_MAX = 300 * 1024


@bp.route("/marchio", methods=["GET", "POST"])
@richiede_admin
def marchio():
    st = _studio()
    form = MarchioForm(obj=st) if request.method == "GET" else MarchioForm()
    lic_form = LicenzaForm(formdata=None)
    if form.validate_on_submit():
        fs = form.logo.data
        if fs and fs.filename:
            dati = fs.read(LOGO_MAX + 1)
            mime = "image/png" if dati.startswith(b"\x89PNG\r\n\x1a\n") else \
                "image/jpeg" if dati.startswith(b"\xff\xd8\xff") else None
            if len(dati) > LOGO_MAX:
                form.logo.errors = ["Il logo supera 300 KB."]
            elif mime is None:
                form.logo.errors = ["Il logo deve essere un PNG o un JPEG."]
            else:
                st.logo, st.logo_mime = dati, mime
        if not form.logo.errors:
            if form.rimuovi_logo.data:
                st.logo, st.logo_mime = None, None
            st.nome = form.nome.data.strip()
            st.colore = form.colore.data or None
            st.email_contatto = form.email_contatto.data or None
            st.telefono = (form.telefono.data or "").strip() or None
            st.testo_footer = (form.testo_footer.data or "").strip() or None
            registra("modifica", st, "Marchio dello studio aggiornato")
            db.session.commit()
            flash("Marchio aggiornato.", "ok")
            return redirect(url_for("studio.marchio"))
    return render_template("studio/marchio.html", form=form, lic_form=lic_form, studio=st,
                           licenza=licenza.stato(st, oggi()))


@bp.route("/licenza", methods=["POST"])
@richiede_admin
def installa_licenza():
    st = _studio()
    form = LicenzaForm()
    if form.validate_on_submit():
        testo = "".join(form.licenza.data.split())
        pub = current_app.config.get("LICENZA_CHIAVE_PUBBLICA", "")
        try:
            lic = licenza.verifica(testo, pub) if pub else None
        except licenza.LicenzaNonValida as e:
            flash(str(e), "errore")
            return redirect(url_for("studio.marchio"))
        st.licenza = testo
        registra("licenza", st, f"Licenza installata ({lic.clienti} clienti, scadenza {lic.scadenza})" if lic
                 else "Licenza installata (verifica non attiva)")
        db.session.commit()
        flash("Licenza installata.", "ok")
    return redirect(url_for("studio.marchio"))


@bp.app_context_processor
def _marchio():
    st = None
    if current_user.is_authenticated:
        st = db.session.get(Studio, current_user.studio_id)
    else:
        st = db.session.scalars(select(Studio).order_by(Studio.id)).first()
    colore = st.colore if st else None
    ink = None
    if colore:
        r, g_, b = (int(colore[i:i + 2], 16) for i in (1, 3, 5))
        ink = "#ffffff" if (0.299 * r + 0.587 * g_ + 0.114 * b) < 150 else "#111111"
    return {"marchio": st, "marchio_colore": colore, "marchio_ink": ink,
            "studio_nome": (st.nome if st else None) or current_app.config["STUDIO_NOME"]}
