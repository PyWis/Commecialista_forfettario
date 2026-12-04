"""Accesso: login con 2FA, attivazione account da invito, reset password, profilo."""
from datetime import timedelta

from flask import (Blueprint, current_app, flash, redirect, render_template, session,
                   url_for)
from flask_login import current_user, login_required, login_user, logout_user
from sqlalchemy import select

from . import posta
from .estensioni import db
from .models import ChiaveApi, Forfettario, Utente
from .moduli import (CambioPasswordForm, ChiaveApiForm, CodiceForm, LoginForm, PasswordDimenticataForm,
                     PasswordNuovaForm, VuotoForm)
from .sicurezza import (bloccato, crea_token, imposta_password, leggi_token, link_esterno,
                        nuovo_segreto_totp, problemi_password, qr_svg_data_uri, registra,
                        registra_tentativo_fallito, uri_totp, verifica_password, verifica_totp)
from .utils import adesso_utc

bp = Blueprint("auth", __name__)

ATTESA_2FA = timedelta(minutes=5)


def _home():
    if current_user.is_studio:
        return url_for("studio.portafoglio")
    return url_for("f.dashboard", fid=current_user.forfettario_id)


def _completa_login(u: Utente):
    session.clear()  # nuova sessione: niente fixation
    session.permanent = True
    login_user(u)
    u.ultimo_accesso = adesso_utc()
    registra("login", utente=u, descrizione="Accesso riuscito")
    db.session.commit()
    return redirect(_home())


def _utente_in_attesa(chiave: str) -> Utente | None:
    dati = session.get(chiave)
    if not dati:
        return None
    uid, ver, inizio = dati
    if adesso_utc().timestamp() - inizio > ATTESA_2FA.total_seconds():
        session.pop(chiave, None)
        return None
    u = db.session.get(Utente, uid)
    if u is None or u.versione_sessione != ver or not u.is_active:
        return None
    return u


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(_home())
    form = LoginForm()
    if form.validate_on_submit():
        email = form.email.data.strip().lower()
        u = db.session.scalars(select(Utente).where(Utente.email == email)).first()
        if u is not None and bloccato(u):
            flash("Troppi tentativi non riusciti. Riprova tra qualche minuto.", "errore")
            return render_template("auth/login.html", form=form), 429
        if not verifica_password(u, form.password.data) or not u.is_active:
            if u is not None:
                registra_tentativo_fallito(u)
                registra("login_fallito", utente=u, descrizione="Password errata o utente non attivo")
                db.session.commit()
            flash("Email o password non corretti.", "errore")
            return render_template("auth/login.html", form=form), 401

        u.tentativi_falliti = 0
        db.session.commit()
        session.clear()
        attesa = [u.id, u.versione_sessione, adesso_utc().timestamp()]
        if u.totp_attivo:
            session["2fa"] = attesa
            return redirect(url_for("auth.login_codice"))
        if u.is_studio and current_app.config.get("DEMO") and not u.totp_attivo:
            return _completa_login(u)  # demo pubblica: accesso diretto con le credenziali mostrate
        if u.is_studio:  # 2FA obbligatoria per lo studio: configurazione al primo accesso
            session["2fa_nuova"] = attesa
            return redirect(url_for("auth.login_attiva_2fa"))
        return _completa_login(u)
    return render_template("auth/login.html", form=form)


@bp.route("/login/codice", methods=["GET", "POST"])
def login_codice():
    u = _utente_in_attesa("2fa")
    if u is None:
        flash("Sessione scaduta: accedi di nuovo.", "info")
        return redirect(url_for("auth.login"))
    form = CodiceForm()
    if form.validate_on_submit():
        contatore = verifica_totp(u.totp_secret, form.codice.data, u.totp_ultimo)
        if contatore is None:
            registra_tentativo_fallito(u)
            registra("2fa_fallito", utente=u)
            db.session.commit()
            if bloccato(u):
                session.clear()
                flash("Troppi tentativi non riusciti. Riprova tra qualche minuto.", "errore")
                return redirect(url_for("auth.login"))
            flash("Codice non valido.", "errore")
        else:
            u.totp_ultimo = contatore
            u.tentativi_falliti = 0
            return _completa_login(u)
    return render_template("auth/codice.html", form=form)


@bp.route("/login/attiva-2fa", methods=["GET", "POST"])
def login_attiva_2fa():
    u = _utente_in_attesa("2fa_nuova")
    if u is None:
        flash("Sessione scaduta: accedi di nuovo.", "info")
        return redirect(url_for("auth.login"))
    return _configura_2fa(u, al_login=True)


def _configura_2fa(u: Utente, al_login: bool):
    segreto = session.get("totp_provvisorio") or nuovo_segreto_totp()
    session["totp_provvisorio"] = segreto
    form = CodiceForm()
    if form.validate_on_submit():
        contatore = verifica_totp(segreto, form.codice.data, None)
        if contatore is None:
            flash("Codice non valido: controlla che l'ora del telefono sia corretta e riprova.", "errore")
        else:
            u.totp_secret = segreto
            u.totp_attivo = True
            u.totp_ultimo = contatore
            session.pop("totp_provvisorio", None)
            registra("2fa_attivata", utente=u)
            if al_login:
                return _completa_login(u)
            db.session.commit()
            flash("Verifica in due passaggi attivata.", "ok")
            return redirect(url_for("auth.account"))
    uri = uri_totp(segreto, u.email)
    return render_template("auth/attiva_2fa.html", form=form, qr=qr_svg_data_uri(uri), segreto=segreto,
                           al_login=al_login)


@bp.route("/logout", methods=["POST"])
def logout():
    if current_user.is_authenticated:
        registra("logout")
        db.session.commit()
    logout_user()
    session.clear()
    flash("Sei uscito.", "info")
    return redirect(url_for("auth.login"))


@bp.route("/imposta-password/<token>", methods=["GET", "POST"])
def imposta_password_da_link(token):
    cfg = current_app.config
    u = (leggi_token(token, "invito", cfg["INVITO_VALIDITA_ORE"])
         or leggi_token(token, "reset", cfg["RESET_VALIDITA_ORE"]))
    if u is None:
        return render_template("auth/link_non_valido.html"), 400
    form = PasswordNuovaForm()
    if form.validate_on_submit():
        problema = problemi_password(form.password.data, u)
        if problema:
            form.password.errors = [problema]
        else:
            primo = u.password_hash is None
            imposta_password(u, form.password.data)
            registra("password_impostata", utente=u, descrizione="Primo accesso" if primo else "Reset da link")
            db.session.commit()
            if current_user.is_authenticated:
                logout_user()
            session.clear()
            flash("Password impostata. Ora puoi accedere.", "ok")
            return redirect(url_for("auth.login"))
    return render_template("auth/imposta_password.html", form=form, utente=u)


@bp.route("/password-dimenticata", methods=["GET", "POST"])
def password_dimenticata():
    form = PasswordDimenticataForm()
    if form.validate_on_submit():
        u = db.session.scalars(select(Utente).where(Utente.email == form.email.data)).first()
        if u is not None and u.is_active:
            ore = current_app.config["RESET_VALIDITA_ORE"]
            link = link_esterno("auth.imposta_password_da_link", token=crea_token(u, "reset"))
            posta.invia(u.email, *posta.testo_reset(u.nome, link, ore))
            registra("reset_richiesto", utente=u)
            db.session.commit()
        # Stessa risposta in ogni caso: non riveliamo quali email sono registrate
        flash("Se l'indirizzo è registrato riceverai un'email con le istruzioni.", "info")
        return redirect(url_for("auth.login"))
    return render_template("auth/password_dimenticata.html", form=form)


@bp.route("/account", methods=["GET", "POST"])
@login_required
def account():
    form = CambioPasswordForm()
    if form.validate_on_submit():
        if not verifica_password(current_user, form.attuale.data):
            form.attuale.errors = ["La password attuale non è corretta."]
        elif problema := problemi_password(form.password.data, current_user):
            form.password.errors = [problema]
        else:
            u = current_user._get_current_object()
            imposta_password(u, form.password.data)
            registra("password_cambiata")
            db.session.commit()
            login_user(u)  # la versione di sessione è cambiata: si rinnova solo questa sessione
            flash("Password aggiornata. Le altre sessioni aperte sono state chiuse.", "ok")
            return redirect(url_for("auth.account"))
    return _pagina_account(form=form)


def _form_chiave():
    form = ChiaveApiForm()
    if current_user.is_studio:
        clienti = db.session.scalars(select(Forfettario).where(Forfettario.studio_id == current_user.studio_id)
                                     .order_by(Forfettario.nome))
        form.forfettario_id.choices = [(0, "Tutti i clienti dello studio")] + [(f.id, f.nome) for f in clienti]
    else:
        form.forfettario_id.choices = [(0, "I miei dati")]
    return form


def _pagina_account(form=None, chiave_form=None, token=None):
    chiavi = list(db.session.scalars(select(ChiaveApi).where(ChiaveApi.utente_id == current_user.id)
                                     .order_by(ChiaveApi.attiva.desc(), ChiaveApi.creata.desc())))
    return render_template("auth/account.html", form=form or CambioPasswordForm(formdata=None), azione=VuotoForm(),
                           chiave_form=chiave_form or _form_chiave(), chiavi=chiavi, token=token)


@bp.route("/account/chiavi", methods=["POST"])
@login_required
def crea_chiave_api():
    from .api import crea_chiave
    form = _form_chiave()
    if not form.validate_on_submit():
        return _pagina_account(chiave_form=form), 400
    fid = form.forfettario_id.data or None
    if fid and not any(fid == v for v, _ in form.forfettario_id.choices):
        return _pagina_account(chiave_form=form), 400
    k, token = crea_chiave(current_user._get_current_object(), form.nome.data.strip(), form.scrittura.data, fid)
    db.session.flush()
    registra("crea_chiave_api", k, f"Chiave API «{k.nome}» ({'lettura e scrittura' if k.scrittura else 'sola lettura'})")
    db.session.commit()
    # Il valore si mostra una volta sola, direttamente nella risposta (mai in sessione o nei log)
    resp = current_app.make_response(_pagina_account(token=token))
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.route("/account/chiavi/<int:kid>/revoca", methods=["POST"])
@login_required
def revoca_chiave_api(kid):
    k = db.session.get(ChiaveApi, kid)
    if k is None or k.utente_id != current_user.id or not VuotoForm().validate_on_submit():
        return redirect(url_for("auth.account"))
    k.attiva = False
    registra("revoca_chiave_api", k, f"Chiave API «{k.nome}» revocata")
    db.session.commit()
    flash("Chiave revocata.", "ok")
    return redirect(url_for("auth.account"))


@bp.route("/account/2fa", methods=["GET", "POST"])
@login_required
def account_2fa():
    if current_user.totp_attivo:
        return redirect(url_for("auth.account"))
    return _configura_2fa(current_user._get_current_object(), al_login=False)


@bp.route("/account/2fa/disattiva", methods=["POST"])
@login_required
def account_2fa_disattiva():
    form = VuotoForm()
    if form.validate_on_submit():
        if current_user.is_studio:
            flash("Per gli utenti dello studio la verifica in due passaggi è obbligatoria.", "errore")
        else:
            current_user.totp_attivo = False
            current_user.totp_secret = None
            registra("2fa_disattivata")
            db.session.commit()
            flash("Verifica in due passaggi disattivata.", "ok")
    return redirect(url_for("auth.account"))
