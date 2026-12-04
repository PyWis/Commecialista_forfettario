"""Fatturazione elettronica nell'area del forfettario (stesse regole delle API: app/servizi_fe.py)."""
import io
import zipfile

from flask import Response, abort, flash, g, redirect, render_template, request, url_for
from sqlalchemy import select

from . import servizi, servizi_fe
from .estensioni import db
from .fatturapa import leggi, sdi
from .fatturapa.leggi import ErroreLettura
from .models import Attivita, Fattura, FatturaElettronica
from .moduli import FatturaElettronicaForm, FileFEForm, NotificaForm, VuotoForm
from .sicurezza import registra
from .utils import oggi
from .viste_forfettario import _committenti, _get, bp

MAX_FILE = 60 * 1024 * 1024


def _form_nuova(formdata=True):
    f = g.forfettario
    form = FatturaElettronicaForm() if formdata else FatturaElettronicaForm(formdata=None, data={
        "data": oggi(), "rivalsa_inps": f.rivalsa_inps, "bollo_addebitato": f.bollo_addebitato,
        "data_incasso": oggi()})
    form.committente_id.choices = [(c.id, c.denominazione) for c in _committenti()]
    aperte = db.session.scalars(select(Attivita).where(Attivita.forfettario_id == f.id, Attivita.chiusa.is_(False))
                                .order_by(Attivita.id.desc()))
    form.attivita_id.choices = [(0, "Crea una nuova attività con la descrizione")] + [
        (a.id, f"{a.nome} – {a.committente.denominazione}") for a in aperte]
    return form


def _pagina(form=None, importa=None, stato=400):
    f = g.forfettario
    direzione = request.args.get("direzione", "emessa")
    if direzione not in ("emessa", "ricevuta"):
        direzione = "emessa"
    anno = request.args.get("anno", type=int)
    lista = servizi_fe.fatture_elettroniche(f, direzione, anno)
    da_generare = [x for x in servizi.fatture(f) if x.elettronica is None and x.data.year >= oggi().year - 1]
    p = sdi.provider()
    html = render_template(
        "f/fe.html", lista=lista, direzione=direzione, anno=anno, form=form or _form_nuova(False),
        importa=importa or FileFEForm(), da_generare=da_generare[:20], automatico=p.automatico,
        provider=p.nome, azione=VuotoForm(),
        anni=sorted({x.data.year for x in servizi_fe.fatture_elettroniche(f)} | {oggi().year}, reverse=True))
    return html if form is None and importa is None else (html, stato)


@bp.route("/fatture-elettroniche")
def fe():
    return _pagina()


@bp.route("/fatture-elettroniche/nuova", methods=["POST"])
def fe_nuova():
    f = g.forfettario
    form = _form_nuova()
    if not form.validate_on_submit():
        return _pagina(form=form)
    n = servizi_fe.NuovaFattura(
        committente_id=form.committente_id.data, descrizione=form.descrizione.data.strip(),
        compenso=form.compenso.data, data=form.data.data, numero=form.numero.data or "",
        attivita_id=form.attivita_id.data or None, tipo_documento=form.tipo_documento.data,
        rivalsa_inps=form.rivalsa_inps.data, bollo_addebitato=form.bollo_addebitato.data,
        incassata_il=form.data_incasso.data if form.incassata.data else None)
    try:
        fa = servizi_fe.crea_fattura(f, n)
        fe_ = servizi_fe.genera_per_fattura(fa)
        db.session.flush()
        messaggio = servizi_fe.invia(fe_) if form.invia.data else None
    except (servizi_fe.ErroreFE, servizi_fe.PeriodoChiuso) as e:
        db.session.rollback()
        form = _form_nuova()
        form.validate()
        form.descrizione.errors = list(getattr(e, "errori", [str(e)]))
        return _pagina(form=form, stato=422)
    registra("crea", fe_, f"Fattura elettronica {fa.numero} del {fa.data:%d/%m/%Y} – {fa.importo} €")
    db.session.commit()
    flash(messaggio or f"Fattura {fa.numero} creata: il file XML è pronto e validato.", "ok")
    return redirect(url_for("f.fe_scheda", fe_id=fe_.id))


@bp.route("/fatture/<int:fa_id>/genera-xml", methods=["POST"])
def fe_genera(fa_id):
    fa = _get(Fattura, fa_id)
    if not VuotoForm().validate_on_submit():
        abort(400)
    try:
        servizi_fe.controlla_periodo(g.forfettario, fa.data)
        fe_ = servizi_fe.genera_per_fattura(fa)
    except (servizi_fe.ErroreFE, servizi_fe.PeriodoChiuso) as e:
        db.session.rollback()
        for m in getattr(e, "errori", [str(e)]):
            flash(m, "errore")
        return redirect(request.referrer if _stesso_sito(request.referrer) else url_for("f.scheda_fattura", fa_id=fa.id))
    db.session.flush()
    registra("genera_xml", fe_, f"XML fattura {fa.numero}")
    db.session.commit()
    flash("File XML generato e validato.", "ok")
    return redirect(url_for("f.fe_scheda", fe_id=fe_.id))


def _stesso_sito(url):
    return bool(url) and url.startswith(request.host_url)


@bp.route("/fatture-elettroniche/importa", methods=["POST"])
def fe_importa():
    f = g.forfettario
    form = FileFEForm()
    files = request.files.getlist("file")
    if not form.validate_on_submit() or not files or not files[0].filename:
        flash("Scegli uno o più file da importare.", "errore")
        return redirect(url_for("f.fe"))
    tot = servizi_fe.EsitoImport()
    for fs in files:
        dati = fs.read(MAX_FILE + 1)
        if len(dati) > MAX_FILE:
            tot.errori.append(f"{fs.filename}: file troppo grande.")
            continue
        es = servizi_fe.importa(f, dati, fs.filename or "file")
        for k in ("emesse", "ricevute", "duplicate", "collegate"):
            setattr(tot, k, getattr(tot, k) + getattr(es, k))
        tot.errori += es.errori
        tot.avvisi += es.avvisi
    if tot.emesse or tot.ricevute:
        registra("importa_fe", f, f"Import fatture elettroniche: {tot.emesse} emesse, {tot.ricevute} ricevute")
    db.session.commit()
    flash(f"Importate {tot.emesse} fatture emesse e {tot.ricevute} ricevute"
          + (f"; {tot.duplicate} già presenti" if tot.duplicate else "")
          + (f"; {tot.collegate} collegate a fatture già registrate" if tot.collegate else "") + ".",
          "ok" if not tot.errori else "info")
    for m in (tot.errori + tot.avvisi)[:15]:
        flash(m, "errore" if m in tot.errori else "info")
    return redirect(url_for("f.fe", direzione="ricevuta" if tot.ricevute and not tot.emesse else "emessa"))


def _fe(fe_id) -> FatturaElettronica:
    return _get(FatturaElettronica, fe_id)


@bp.route("/fatture-elettroniche/<int:fe_id>")
def fe_scheda(fe_id):
    fe_ = _fe(fe_id)
    try:
        doc = leggi.leggi_xml(fe_.xml)[0]
    except (ErroreLettura, IndexError):
        doc = None
    return render_template("f/fe_scheda.html", fe=fe_, doc=doc, notifica=NotificaForm(), azione=VuotoForm(),
                           automatico=sdi.provider().automatico)


@bp.route("/fatture-elettroniche/<int:fe_id>/xml")
def fe_xml(fe_id):
    fe_ = _fe(fe_id)
    nome = fe_.nome_file or f"fattura-{fe_.id}.xml"
    return Response(fe_.xml, mimetype="application/xml",
                    headers={"Content-Disposition": f'attachment; filename="{nome}"', "Cache-Control": "no-store"})


@bp.route("/fatture-elettroniche/archivio.zip")
def fe_zip():
    f = g.forfettario
    anno = request.args.get("anno", type=int) or oggi().year
    direzione = request.args.get("direzione") if request.args.get("direzione") in ("emessa", "ricevuta") else None
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for x in servizi_fe.fatture_elettroniche(f, direzione, anno):
            cartella = "emesse" if x.direzione == "emessa" else "ricevute"
            z.writestr(f"{cartella}/{x.nome_file or f'fattura-{x.id}.xml'}", x.xml)
    registra("esporta", f, f"Archivio fatture elettroniche {anno}")
    db.session.commit()
    return Response(buf.getvalue(), mimetype="application/zip", headers={
        "Content-Disposition": f'attachment; filename="fatture-elettroniche-{f.id}-{anno}.zip"'})


@bp.route("/fatture-elettroniche/<int:fe_id>/<azione>", methods=["POST"])
def fe_azione(fe_id, azione):
    fe_ = _fe(fe_id)
    if azione not in ("invia", "segna-inviata", "notifica", "elimina"):
        abort(404)
    form = NotificaForm() if azione == "notifica" else VuotoForm()
    if not form.validate_on_submit():
        abort(400)
    try:
        if azione == "invia":
            messaggio = servizi_fe.invia(fe_)
            registra("invia_sdi", fe_, f"Invio fattura {fe_.numero} ({fe_.provider})")
        elif azione == "segna-inviata":
            servizi_fe.segna_inviata_manualmente(fe_)
            messaggio = "Segnata come inviata. Quando arriva la ricevuta dello SDI, caricala qui."
            registra("invia_sdi", fe_, f"Fattura {fe_.numero} inviata dal portale AdE")
        elif azione == "notifica":
            fs = request.files.get("file")
            if not fs or not fs.filename:
                raise servizi_fe.ErroreFE("Scegli il file della ricevuta.")
            servizi_fe.applica_notifica(g.forfettario, fs.read(5 * 1024 * 1024), fe_)
            messaggio = f"Ricevuta registrata: {fe_.etichetta_stato.lower()}."
            registra("notifica_sdi", fe_, f"{fe_.notifiche[-1].tipo} per fattura {fe_.numero}")
        else:
            if fe_.direzione == "emessa" and fe_.stato not in ("generata", "importata"):
                raise servizi_fe.ErroreFE("Un file trasmesso allo SDI non si elimina: fa parte dell'archivio fiscale.")
            registra("elimina", fe_, f"File {fe_.nome_file or fe_.numero}")
            db.session.delete(fe_)
            db.session.commit()
            flash("File eliminato (la fattura nel gestionale resta).", "ok")
            return redirect(url_for("f.fe"))
    except (servizi_fe.ErroreFE, ErroreLettura) as e:
        db.session.rollback()
        flash(str(e), "errore")
        return redirect(url_for("f.fe_scheda", fe_id=fe_id))
    db.session.commit()
    flash(messaggio, "ok")
    return redirect(url_for("f.fe_scheda", fe_id=fe_.id))
