"""Area di un singolo forfettario: usata sia dal cliente (solo i propri dati) sia dallo studio.

Tutte le rotte stanno sotto /f/<fid>/ e il forfettario viene caricato e autorizzato
UNA volta in `before_request`: nessuna vista di questo blueprint può dimenticare il controllo.
"""
import json
from decimal import Decimal

from flask import (Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for)
from flask_login import current_user
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from . import importa, servizi
from .estensioni import db
from .models import Attivita, Committente, Fattura, Incasso
from .moduli import (AttivitaForm, CommittenteForm, FatturaForm, ImportaForm, IncassoForm,
                     NuovaFatturaForm, ParametriFiscaliForm, VuotoForm)
from .sicurezza import del_forfettario, forfettario_accessibile, registra
from .utils import money, oggi

bp = Blueprint("f", __name__, url_prefix="/f/<int:fid>")

TOLL = Decimal("0.004")


@bp.url_value_preprocessor
def _estrai_fid(endpoint, values):
    g.fid = values.pop("fid", None)


@bp.url_defaults
def _aggiungi_fid(endpoint, values):
    if "fid" not in values and getattr(g, "forfettario", None) is not None:
        values["fid"] = g.forfettario.id


@bp.before_request
def _autorizza():
    if not current_user.is_authenticated:
        return redirect(url_for("auth.login", next=request.path))
    g.forfettario = forfettario_accessibile(g.fid)


def _get(model, oid):
    return del_forfettario(model, oid, g.forfettario)


def _periodo_aperto(*date) -> bool:
    """False (con messaggio) se una delle date cade in un anno chiuso dallo studio."""
    for d in date:
        if d is not None and servizi.anno_chiuso(g.forfettario, d.year):
            flash(f"L'anno {d.year} è chiuso: per modificarlo lo studio deve prima riaprirlo.", "errore")
            return False
    return True


def _date_fattura(fa):
    return [fa.data] + [i.data for i in fa.incassi]


def _fe_bloccante(fa) -> bool:
    """True (con messaggio) se la fattura ha un file elettronico già trasmesso: va corretta con nota di credito."""
    fe = fa.elettronica
    if fe and fe.stato not in ("generata", "scartata"):
        flash(f"La fattura elettronica è «{fe.etichetta_stato.lower()}»: non si può modificare né eliminare. "
              "Per correggerla emetti una nota di credito.", "errore")
        return True
    return False


def _ateco_scelte():
    return [(0, "Predefinito (coefficiente del cliente)")] + [
        (x.id, f"{x.codice} – {x.coefficiente:g}%{' · ' + x.descrizione[:40] if x.descrizione else ''}")
        for x in g.forfettario.ateco]


def _committenti():
    return list(db.session.scalars(select(Committente).where(Committente.forfettario_id == g.forfettario.id)
                                   .order_by(Committente.azienda, Committente.cognome, Committente.nome)))


# ---------------- Dashboard ----------------
@bp.route("/")
def dashboard():
    oggi_ = oggi()
    anno = request.args.get("anno", type=int) or oggi_.year
    if not 2000 <= anno <= oggi_.year + 1:
        anno = oggi_.year
    r = servizi.riepilogo(g.forfettario, anno, oggi_)
    from .fisco import GESTIONI
    prossime = [s for a in (oggi_.year, oggi_.year + 1) for s in servizi.scadenze(g.forfettario, a)
                if not s.saldata and s.data >= oggi_][:3]
    return render_template("f/dashboard.html", r=r, f=g.forfettario, oggi=oggi_, prossime=prossime,
                           calcolo=servizi.calcolo_fiscale(g.forfettario, anno),
                           gestione=GESTIONI.get(g.forfettario.gestione, "").replace("INPS ", ""))


# ---------------- Committenti ----------------
@bp.route("/clienti", methods=["GET", "POST"])
@bp.route("/clienti/<int:cid>", methods=["GET", "POST"])
def committenti(cid=None):
    c = _get(Committente, cid) if cid else None
    form = CommittenteForm(obj=c)
    if form.validate_on_submit():
        altri = [x for x in _committenti() if c is None or x.id != c.id]
        if form.piva.data and any(x.piva == form.piva.data for x in altri):
            form.piva.errors = ["Esiste già un cliente con questa partita IVA."]
        elif form.tipo.data == "privato" and any(x.tipo == "privato" and x.cf == form.cf.data for x in altri):
            form.cf.errors = ["Esiste già un cliente con questo codice fiscale."]
        else:
            nuovo = c is None
            if nuovo:
                c = Committente(forfettario_id=g.forfettario.id)
                db.session.add(c)
            form.populate_obj(c)
            # campi non pertinenti al tipo scelto: svuotati
            if c.tipo != "estero":
                c.paese, c.id_estero = "", ""
            if c.tipo == "estero":
                c.piva, c.codice_destinatario, c.pec = "", "", ""
            if c.tipo == "privato":
                c.azienda, c.piva = "", ""
            db.session.flush()
            registra("crea" if nuovo else "modifica", c, c.denominazione)
            db.session.commit()
            flash("Cliente salvato.", "ok")
            return redirect(url_for("f.committenti"))
    q = (request.args.get("q") or "").strip().lower()
    lista = _committenti()
    if q:
        lista = [x for x in lista if q in " ".join([x.denominazione, x.piva, x.cf, x.email]).lower()]
    conteggi = dict(db.session.execute(
        select(Attivita.committente_id, func.count()).where(Attivita.forfettario_id == g.forfettario.id)
        .group_by(Attivita.committente_id)).all())
    return render_template("f/committenti.html", form=form, c=c, lista=lista, q=q, conteggi=conteggi,
                           azione=VuotoForm(), tipi=Committente.TIPI)


@bp.route("/clienti/<int:cid>/elimina", methods=["POST"])
def elimina_committente(cid):
    c = _get(Committente, cid)
    if not VuotoForm().validate_on_submit():
        abort(400)
    if c.attivita:
        flash("Il cliente ha delle attività: elimina prima quelle.", "errore")
    else:
        registra("elimina", c, c.denominazione)
        db.session.delete(c)
        db.session.commit()
        flash("Cliente eliminato.", "ok")
    return redirect(url_for("f.committenti"))


# ---------------- Attività ----------------
def _form_attivita(a=None):
    form = AttivitaForm(obj=a)
    form.committente_id.choices = [(x.id, x.denominazione) for x in _committenti()]
    form.ateco_id.choices = _ateco_scelte()
    if a is not None and request.method == "GET":
        form.ateco_id.data = a.ateco_id or 0
    return form


def _ateco_valido(form) -> int | None:
    aid = form.ateco_id.data or 0
    if aid and not any(x.id == aid for x in g.forfettario.ateco):
        abort(404)
    return aid or None


@bp.route("/attivita", methods=["GET", "POST"])
def attivita():
    form = _form_attivita()
    if form.validate_on_submit():
        _get(Committente, form.committente_id.data)  # deve appartenere a questo forfettario
        a = Attivita(forfettario_id=g.forfettario.id, creata=oggi(), nome=form.nome.data.strip(),
                     committente_id=form.committente_id.data, completamento=form.completamento.data,
                     importo=form.importo.data, chiusa=False, ateco_id=_ateco_valido(form))
        db.session.add(a)
        db.session.flush()
        registra("crea", a, a.nome)
        db.session.commit()
        flash("Attività salvata.", "ok")
        return redirect(url_for("f.scheda_attivita", aid=a.id))
    filtro = request.args.get("stato", "aperte")
    q = (select(Attivita).where(Attivita.forfettario_id == g.forfettario.id)
         .options(selectinload(Attivita.committente), selectinload(Attivita.fatture).selectinload(Fattura.incassi))
         .order_by(Attivita.creata.desc().nulls_last(), Attivita.id.desc()))
    if filtro == "aperte":
        q = q.where(Attivita.chiusa.is_(False))
    elif filtro == "chiuse":
        q = q.where(Attivita.chiusa.is_(True))
    lista = list(db.session.scalars(q))
    totali = {
        "importo": money(sum((a.importo for a in lista), Decimal(0))),
        "maturato": money(sum((a.maturato for a in lista), Decimal(0))),
        "da_fatturare": money(sum((a.da_fatturare for a in lista), Decimal(0))),
    }
    return render_template("f/attivita.html", form=form, lista=lista, filtro=filtro, totali=totali)


@bp.route("/attivita/<int:aid>", methods=["GET", "POST"])
def scheda_attivita(aid):
    a = _get(Attivita, aid)
    form = _form_attivita(a)
    if form.validate_on_submit() and request.form.get("_form") == "attivita":
        _get(Committente, form.committente_id.data)
        nuovo_ateco = _ateco_valido(form)
        date_att = [d for fa in a.fatture for d in _date_fattura(fa)]
        if form.importo.data < a.fatturato - TOLL:
            form.importo.errors = [f"L'importo non può essere inferiore a quanto già fatturato ({a.fatturato} €)."]
        elif nuovo_ateco != a.ateco_id and not _periodo_aperto(*date_att):
            form.ateco_id.errors = ["Il coefficiente incide su un anno chiuso."]
        else:
            a.ateco_id = nuovo_ateco
            a.nome = form.nome.data.strip()
            a.committente_id = form.committente_id.data
            a.completamento = form.completamento.data
            a.importo = form.importo.data
            a.chiusa = form.chiusa.data
            registra("modifica", a, a.nome)
            db.session.commit()
            flash("Attività aggiornata.", "ok")
            return redirect(url_for("f.scheda_attivita", aid=a.id))

    oggi_ = oggi()
    # NB: i valori iniziali vanno passati in `data={...}`: il parametro `data` di WTForms non è il campo "data"
    nuova = NuovaFatturaForm(formdata=None, data={
        "numero": servizi.prossimo_numero(g.forfettario, oggi_.year), "data": oggi_,
        "importo": a.da_fatturare or None, "data_incasso": oggi_, "chiudi": True})
    return render_template("f/scheda_attivita.html", a=a, form=form, nuova=nuova, azione=VuotoForm())


@bp.route("/attivita/<int:aid>/fatture", methods=["POST"])
def emetti_fattura(aid):
    a = _get(Attivita, aid)
    nuova = NuovaFatturaForm()
    if nuova.validate_on_submit():
        numero = (nuova.numero.data or "").strip()
        if servizi.numero_duplicato(g.forfettario, numero, nuova.data.data):
            nuova.numero.errors = [f"Esiste già la fattura numero {numero} del {nuova.data.data.year}."]
        elif nuova.incassata.data and nuova.data_incasso.data < nuova.data.data:
            nuova.data_incasso.errors = ["L'incasso non può essere precedente alla fattura."]
        elif not _periodo_aperto(nuova.data.data, nuova.data_incasso.data if nuova.incassata.data else None):
            pass
        else:
            residuo = a.da_fatturare
            imp = nuova.importo.data
            fa = Fattura(forfettario_id=g.forfettario.id, numero=numero, data=nuova.data.data, importo=imp)
            a.fatture.append(fa)
            if nuova.incassata.data:
                fa.incassi.append(Incasso(forfettario_id=g.forfettario.id, data=nuova.data_incasso.data, importo=imp))
            if imp >= residuo - TOLL and nuova.chiudi.data:
                a.chiusa = True
            if a.fatturato > a.importo:
                a.importo = a.fatturato
            db.session.flush()
            registra("crea", fa, f"Fattura {numero or 's.n.'} del {fa.data:%d/%m/%Y} – {imp} €")
            db.session.commit()
            flash("Fattura emessa e incassata." if nuova.incassata.data else "Fattura emessa.", "ok")
            return redirect(url_for("f.scheda_attivita", aid=a.id))
    form = _form_attivita(a)
    return render_template("f/scheda_attivita.html", a=a, form=form, nuova=nuova, azione=VuotoForm()), 400


@bp.route("/attivita/<int:aid>/elimina", methods=["POST"])
def elimina_attivita(aid):
    a = _get(Attivita, aid)
    if not VuotoForm().validate_on_submit():
        abort(400)
    if any(_fe_bloccante(fa) for fa in a.fatture) or not _periodo_aperto(
            *[d for fa in a.fatture for d in _date_fattura(fa)]):
        return redirect(url_for("f.scheda_attivita", aid=a.id))
    registra("elimina", a, f"{a.nome} (con {len(a.fatture)} fatture)")
    db.session.delete(a)
    db.session.commit()
    flash("Attività eliminata.", "ok")
    return redirect(url_for("f.attivita"))


# ---------------- Fatture ----------------
FILTRI_FATTURE = {"tutte": "Tutte le fatture", "da_incassare": "Da incassare", "scadute": "Scadute",
                  "incassate": "Incassate", "da_verificare": "Con date da verificare"}


@bp.route("/fatture")
def fatture():
    filtro = request.args.get("filtro", "tutte")
    if filtro not in FILTRI_FATTURE:
        filtro = "tutte"
    oggi_ = oggi()
    gg = g.forfettario.giorni_pagamento
    from .fiscale import scaduta
    tutte = servizi.fatture(g.forfettario)
    sel = {
        "tutte": lambda x: True,
        "da_incassare": lambda x: x.residuo > TOLL,
        "scadute": lambda x: scaduta(x.data, x.residuo, oggi_, gg),
        "incassate": lambda x: x.residuo <= TOLL,
        "da_verificare": lambda x: x.da_verificare,
    }[filtro]
    lista = [x for x in tutte if sel(x)]
    per_anno = {}
    for x in lista:
        per_anno.setdefault(x.data.year, []).append(x)
    return render_template("f/fatture.html", per_anno=per_anno, filtro=filtro, filtri=FILTRI_FATTURE,
                           oggi=oggi_, scaduta=scaduta, gg=gg)


@bp.route("/fatture/<int:fa_id>", methods=["GET", "POST"])
def scheda_fattura(fa_id):
    fa = _get(Fattura, fa_id)
    form = FatturaForm(obj=fa)
    if request.method == "POST" and (fa.nota_credito or _fe_bloccante(fa)):
        if fa.nota_credito:
            flash("Le note di credito non si modificano: emettine una nuova se serve.", "errore")
        return redirect(url_for("f.scheda_fattura", fa_id=fa.id))
    if form.validate_on_submit():
        numero = (form.numero.data or "").strip()
        if not _periodo_aperto(fa.data, form.data.data):
            pass
        elif form.importo.data < fa.incassato - TOLL:
            form.importo.errors = [f"L'importo non può essere inferiore a quanto già incassato ({fa.incassato} €)."]
        elif servizi.numero_duplicato(g.forfettario, numero, form.data.data, escludi_id=fa.id):
            form.numero.errors = [f"Esiste già la fattura numero {numero} del {form.data.data.year}."]
        elif fa.incassi and form.data.data > min(i.data for i in fa.incassi):
            form.data.errors = ["La data della fattura non può essere successiva a un incasso."]
        else:
            cambiata = (fa.numero, fa.data, fa.importo) != (numero, form.data.data, form.importo.data)
            fa.numero, fa.data, fa.importo, fa.stimata = numero, form.data.data, form.importo.data, False
            if cambiata and fa.elettronica and fa.elettronica.stato == "generata":
                db.session.delete(fa.elettronica)   # XML non più corrispondente: andrà rigenerato
                flash("Il file XML non ancora inviato è stato annullato: generalo di nuovo.", "info")
            if fa.attivita.fatturato > fa.attivita.importo:
                fa.attivita.importo = fa.attivita.fatturato
            registra("modifica", fa, f"Fattura {fa.numero or 's.n.'} del {fa.data:%d/%m/%Y} – {fa.importo} €")
            db.session.commit()
            flash("Fattura aggiornata.", "ok")
            return redirect(url_for("f.scheda_fattura", fa_id=fa.id))
    inc = IncassoForm(formdata=None, data={"data": oggi(), "importo": fa.residuo if fa.residuo > 0 else None})
    return render_template("f/scheda_fattura.html", fa=fa, form=form, inc=inc, azione=VuotoForm(),
                           chiuso=servizi.anno_chiuso(g.forfettario, fa.data.year))


@bp.route("/fatture/<int:fa_id>/elimina", methods=["POST"])
def elimina_fattura(fa_id):
    fa = _get(Fattura, fa_id)
    if not VuotoForm().validate_on_submit():
        abort(400)
    if _fe_bloccante(fa) or not _periodo_aperto(*_date_fattura(fa)):
        return redirect(url_for("f.scheda_fattura", fa_id=fa.id))
    for fe in list(fa.elettroniche):
        if fe.stato == "generata":
            db.session.delete(fe)
    aid = fa.attivita_id
    registra("elimina", fa, f"Fattura {fa.numero or 's.n.'} del {fa.data:%d/%m/%Y} – {fa.importo} €")
    db.session.delete(fa)
    db.session.commit()
    flash("Fattura eliminata.", "ok")
    return redirect(url_for("f.scheda_attivita", aid=aid))


@bp.route("/fatture/<int:fa_id>/incassi", methods=["POST"])
def registra_incasso(fa_id):
    fa = _get(Fattura, fa_id)
    inc = IncassoForm()
    if inc.validate_on_submit():
        if inc.importo.data > fa.residuo + TOLL:
            inc.importo.errors = [f"L'importo supera quanto resta da incassare ({fa.residuo} €)."]
        elif inc.data.data < fa.data:
            inc.data.errors = ["L'incasso non può essere precedente alla fattura."]
        elif not _periodo_aperto(inc.data.data):
            pass
        else:
            i = Incasso(forfettario_id=g.forfettario.id, data=inc.data.data, importo=inc.importo.data)
            fa.incassi.append(i)
            db.session.flush()
            registra("crea", i, f"Incasso del {i.data:%d/%m/%Y} – {i.importo} € (fattura {fa.numero or 's.n.'})")
            db.session.commit()
            flash("Incasso registrato.", "ok")
            return redirect(url_for("f.scheda_fattura", fa_id=fa.id))
    form = FatturaForm(formdata=None, obj=fa)
    return render_template("f/scheda_fattura.html", fa=fa, form=form, inc=inc, azione=VuotoForm(),
                           chiuso=servizi.anno_chiuso(g.forfettario, fa.data.year)), 400


@bp.route("/incassi/<int:iid>/elimina", methods=["POST"])
def elimina_incasso(iid):
    i = _get(Incasso, iid)
    if not VuotoForm().validate_on_submit():
        abort(400)
    fa_id = i.fattura_id
    if not _periodo_aperto(i.data):
        return redirect(url_for("f.scheda_fattura", fa_id=fa_id))
    registra("elimina", i, f"Incasso del {i.data:%d/%m/%Y} – {i.importo} €")
    db.session.delete(i)
    db.session.commit()
    flash("Incasso eliminato.", "ok")
    return redirect(url_for("f.scheda_fattura", fa_id=fa_id))


@bp.route("/incassi")
def incassi():
    lista = servizi.incassi(g.forfettario)
    per_anno = {}
    for i in lista:
        per_anno.setdefault(i.data.year, []).append(i)
    return render_template("f/incassi.html", per_anno=per_anno, f=g.forfettario)


# ---------------- Impostazioni, import/export ----------------
@bp.route("/impostazioni", methods=["GET", "POST"])
def impostazioni():
    f = g.forfettario
    form = ParametriFiscaliForm(obj=f)
    if request.method == "GET":
        form.aliquota.data = str(f.aliquota)
    if request.method == "POST":
        if not current_user.is_studio:
            abort(403)  # i parametri fiscali li decide lo studio
        if form.validate_on_submit():
            f.inizio_attivita = form.inizio_attivita.data
            f.aliquota = int(form.aliquota.data)
            f.coefficiente = form.coefficiente.data
            f.inps = form.inps.data
            f.giorni_pagamento = form.giorni_pagamento.data
            f.gestione = form.gestione.data
            f.riduzione_35 = form.riduzione_35.data and f.gestione in ("artigiani", "commercianti")
            if f.gestione != "separata":
                f.rivalsa_inps = False
            registra("modifica", f, "Parametri fiscali aggiornati")
            db.session.commit()
            flash("Parametri aggiornati.", "ok")
            return redirect(url_for("f.impostazioni"))
    vuoto = not db.session.scalar(select(func.count()).select_from(Attivita).where(Attivita.forfettario_id == f.id)) \
        and not db.session.scalar(select(func.count()).select_from(Committente).where(Committente.forfettario_id == f.id))
    from .fisco import GESTIONI
    return render_template("f/impostazioni.html", form=form, f=f, importa=ImportaForm(), archivio_vuoto=vuoto,
                           gestioni=GESTIONI)


def _scarica(contenuto: str, nome: str, tipo: str) -> Response:
    return Response(contenuto, mimetype=tipo,
                    headers={"Content-Disposition": f'attachment; filename="{nome}"', "Cache-Control": "no-store"})


@bp.route("/esporta.json")
def esporta_json():
    f = g.forfettario
    comm = _committenti()
    att = list(db.session.scalars(select(Attivita).where(Attivita.forfettario_id == f.id)
                                  .options(selectinload(Attivita.fatture).selectinload(Fattura.incassi))
                                  .order_by(Attivita.id)))
    registra("esporta", f, "Backup JSON")
    db.session.commit()
    dati = json.dumps(importa.esporta(f, comm, att), ensure_ascii=False, indent=1)
    return _scarica(dati, f"forfe-{f.id}-{oggi().isoformat()}.json", "application/json")


@bp.route("/fatture.csv")
def esporta_fatture():
    registra("esporta", g.forfettario, "Fatture CSV")
    db.session.commit()
    return _scarica(importa.csv_fatture(servizi.fatture(g.forfettario)),
                    f"forfe-fatture-{oggi().isoformat()}.csv", "text/csv")


@bp.route("/incassi.csv")
def esporta_incassi():
    registra("esporta", g.forfettario, "Incassi CSV")
    db.session.commit()
    return _scarica(importa.csv_incassi(servizi.incassi(g.forfettario)),
                    f"forfe-incassi-{oggi().isoformat()}.csv", "text/csv")


@bp.route("/importa", methods=["POST"])
def importa_json():
    f = g.forfettario
    form = ImportaForm()
    if not form.validate_on_submit() or not form.file.data:
        flash("Scegli il file da importare.", "errore")
        return redirect(url_for("f.impostazioni"))
    if db.session.scalar(select(func.count()).select_from(Committente).where(Committente.forfettario_id == f.id)):
        flash("L'importazione è possibile solo in un archivio vuoto, per evitare duplicati.", "errore")
        return redirect(url_for("f.impostazioni"))
    try:
        dati = importa.leggi(form.file.data.read(10 * 1024 * 1024 + 1))
    except importa.ErroreImport as e:
        flash(str(e), "errore")
        return redirect(url_for("f.impostazioni"))
    tot = importa.applica(f, dati, db.session, applica_parametri=form.applica_parametri.data and current_user.is_studio)
    registra("importa", f, f"Import JSON: {tot['committenti']} clienti, {tot['attivita']} attività, "
                           f"{tot['fatture']} fatture, {tot['incassi']} incassi")
    db.session.commit()
    flash(f"Importati {tot['committenti']} clienti, {tot['attivita']} attività, {tot['fatture']} fatture e "
          f"{tot['incassi']} incassi.", "ok")
    return redirect(url_for("f.dashboard"))
