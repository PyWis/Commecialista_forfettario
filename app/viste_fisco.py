"""Fisco del forfettario: calcolo completo, scadenzario F24, versamenti, ATECO, chiusura dei periodi, quadro LM."""
import csv
import io
from decimal import Decimal

from flask import Response, abort, flash, g, redirect, render_template, request, url_for
from flask_login import current_user

from . import fisco, servizi
from .estensioni import db
from .models import CodiceAteco, VersamentoF24
from .moduli import AtecoForm, DatiAnnoForm, VersamentoForm, VuotoForm
from .sicurezza import registra
from .utils import ZERO, adesso_utc, money, oggi
from .viste_forfettario import _get, _periodo_aperto, bp


GIORNI_PAGA = 30   # «segna pagata» solo per scadenze vicine: la data del versamento decide l'anno di deduzione


def _anno() -> int:
    o = oggi()
    a = request.args.get("anno", type=int) or request.form.get("anno", type=int) or o.year
    return a if 2000 <= a <= o.year + 1 else o.year


def _solo_studio():
    if not current_user.is_studio:
        abort(403)


def quadro_lm(f, anno: int) -> list[dict]:
    """Prospetto per il quadro LM (sezione regime forfettario) del modello Redditi PF.
    La numerazione dei righi segue il modello degli ultimi anni: va verificata su quello dell'anno."""
    c = servizi.calcolo_fiscale(f, anno)
    vers = servizi.versamenti(f)
    acconti = money(sum((v.importo for v in vers if v.codice in (fisco.COD_ACCONTO_1, fisco.COD_ACCONTO_2)
                         and v.anno_riferimento == anno), ZERO))
    righe = []
    for i, r in enumerate(c.righe_reddito[:6]):
        righe.append({"rigo": f"LM{22 + i}", "descrizione": "Codice attività, coefficiente, ricavi/compensi, reddito",
                      "valori": [r["codice_ateco"] or "—", f"{r['coefficiente']:g}%", r["ricavi"], r["reddito"]]})
    righe += [
        {"rigo": "LM34", "descrizione": "Reddito lordo", "valori": [c.reddito]},
        {"rigo": "LM35", "descrizione": "Contributi previdenziali dedotti" + (" (stimati)" if c.deduzione_stimata else ""),
         "valori": [c.contributi_dedotti]},
        {"rigo": "LM36", "descrizione": "Reddito netto", "valori": [c.imponibile]},
        {"rigo": "LM39", "descrizione": f"Imposta sostitutiva ({f.aliquota}%)", "valori": [c.imposta]},
        {"rigo": "LM45", "descrizione": "Acconti versati", "valori": [acconti]},
        {"rigo": "LM46/47", "descrizione": "Imposta a debito (+) o a credito (−)", "valori": [money(c.imposta - acconti)]},
    ]
    return righe


@bp.route("/fisco")
def fisco_pagina():
    f = g.forfettario
    anno = _anno()
    vers = servizi.versamenti(f)
    calcolo = servizi.calcolo_fiscale(f, anno, vers)
    scad = servizi.scadenze(f, anno)
    d = servizi.dati_anno(f, anno)
    dati_form = DatiAnnoForm(formdata=None, obj=d) if d else DatiAnnoForm(formdata=None)
    vform = VersamentoForm(formdata=None, data={"data": oggi(), "anno_riferimento": anno})
    return render_template(
        "f/fisco.html", f=f, anno=anno, calcolo=calcolo, scadenze=scad, versamenti=[v for v in vers if v.data.year == anno],
        dati=d, dati_form=dati_form, vform=vform, aform=AtecoForm(formdata=None), azione=VuotoForm(), oggi=oggi(),
        gestioni=fisco.GESTIONI, giorni_paga=GIORNI_PAGA, lm=quadro_lm(f, anno), tabella=fisco.tabella_inps(anno),
        anni=list(range(oggi().year + 1, max(2000, oggi().year - 6), -1)),
        totale_scadenze=money(sum((s.importo for s in scad), ZERO)),
        residuo_scadenze=money(sum((s.residuo for s in scad), ZERO)))


@bp.route("/fisco/versamenti", methods=["POST"])
def fisco_versamento():
    f = g.forfettario
    form = VersamentoForm()
    if not form.validate_on_submit():
        for campo, errori in form.errors.items():
            flash(f"{getattr(form, campo).label.text}: {errori[0]}", "errore")
        return redirect(url_for("f.fisco_pagina", anno=_anno()))
    if _periodo_aperto(form.data.data):
        v = VersamentoF24(forfettario_id=f.id, data=form.data.data, codice=form.codice.data,
                          anno_riferimento=form.anno_riferimento.data, importo=form.importo.data,
                          descrizione=(form.descrizione.data or "").strip(), chiave="")
        db.session.add(v)
        db.session.flush()
        registra("crea", v, f"Versamento F24 {v.codice} {v.anno_riferimento} – {v.importo} €")
        db.session.commit()
        flash("Versamento registrato.", "ok")
    return redirect(url_for("f.fisco_pagina", anno=form.data.data.year))


@bp.route("/fisco/scadenze/paga", methods=["POST"])
def fisco_paga():
    """Segna pagata una scadenza dello scadenzario: crea il versamento con la sua chiave."""
    f = g.forfettario
    if not VuotoForm().validate_on_submit():
        abort(400)
    anno, chiave = _anno(), request.form.get("chiave", "")
    s = next((x for x in servizi.scadenze(f, anno) if x.chiave == chiave), None)
    if s is None:
        abort(404)
    if (s.data - oggi()).days > GIORNI_PAGA:
        flash("Questa scadenza è ancora lontana: se l'hai già pagata, registra il versamento con la data effettiva.",
              "errore")
        return redirect(url_for("f.fisco_pagina", anno=anno))
    data = min(s.data, oggi())
    if s.residuo > 0 and _periodo_aperto(data):
        v = VersamentoF24(forfettario_id=f.id, data=data, codice=s.codice, anno_riferimento=s.anno_riferimento,
                          importo=s.residuo, chiave=s.chiave, descrizione=s.descrizione)
        db.session.add(v)
        db.session.flush()
        registra("crea", v, f"Pagata scadenza: {s.descrizione} – {v.importo} €")
        db.session.commit()
        flash(f"Registrato il pagamento: {s.descrizione}.", "ok")
    return redirect(url_for("f.fisco_pagina", anno=anno))


@bp.route("/fisco/versamenti/<int:vid>/elimina", methods=["POST"])
def fisco_elimina_versamento(vid):
    v = _get(VersamentoF24, vid)
    if not VuotoForm().validate_on_submit():
        abort(400)
    if _periodo_aperto(v.data):
        registra("elimina", v, f"Versamento F24 {v.codice} {v.anno_riferimento} – {v.importo} €")
        db.session.delete(v)
        db.session.commit()
        flash("Versamento eliminato.", "ok")
    return redirect(url_for("f.fisco_pagina", anno=v.data.year))


@bp.route("/fisco/ateco", methods=["POST"])
def fisco_ateco():
    _solo_studio()
    f = g.forfettario
    form = AtecoForm()
    if not form.validate_on_submit():
        for campo, errori in form.errors.items():
            flash(f"{getattr(form, campo).label.text}: {errori[0]}", "errore")
        return redirect(url_for("f.fisco_pagina"))
    principale = form.principale.data or not f.ateco
    if principale:
        for x in f.ateco:
            x.principale = False
    a = CodiceAteco(forfettario_id=f.id, codice=form.codice.data, descrizione=(form.descrizione.data or "").strip(),
                    coefficiente=form.coefficiente.data, principale=principale)
    f.ateco.append(a)
    if principale:
        f.coefficiente = a.coefficiente      # resta coerente con il coefficiente "predefinito"
    db.session.flush()
    registra("crea", a, f"ATECO {a.codice} ({a.coefficiente}%)")
    db.session.commit()
    flash("Codice ATECO aggiunto. Puoi assegnarlo alle attività per applicare il suo coefficiente.", "ok")
    return redirect(url_for("f.fisco_pagina"))


@bp.route("/fisco/ateco/<int:aid>/<azione>", methods=["POST"])
def fisco_ateco_azione(aid, azione):
    _solo_studio()
    f = g.forfettario
    a = _get(CodiceAteco, aid)
    if not VuotoForm().validate_on_submit() or azione not in ("principale", "elimina"):
        abort(400)
    if azione == "principale":
        for x in f.ateco:
            x.principale = x.id == a.id
        f.coefficiente = a.coefficiente
        registra("modifica", a, f"ATECO principale {a.codice}")
    else:
        registra("elimina", a, f"ATECO {a.codice}")
        f.ateco.remove(a)
        if a.principale and f.ateco:
            f.ateco[0].principale = True
    db.session.commit()
    flash("Codici ATECO aggiornati.", "ok")
    return redirect(url_for("f.fisco_pagina"))


@bp.route("/fisco/anno/<int:anno>", methods=["POST"])
def fisco_dati_anno(anno):
    _solo_studio()
    f = g.forfettario
    form = DatiAnnoForm()
    if not form.validate_on_submit():
        abort(400)
    d = servizi.dati_anno(f, anno, crea=True)
    if d.chiuso:
        flash(f"L'anno {anno} è chiuso: riaprilo per modificare i dati.", "errore")
        return redirect(url_for("f.fisco_pagina", anno=anno))
    for campo in ("imposta_dichiarata", "contributi_dichiarati"):
        v = getattr(form, campo).data
        if v is not None and v < 0:
            flash("Gli importi non possono essere negativi.", "errore")
            return redirect(url_for("f.fisco_pagina", anno=anno))
        setattr(d, campo, v)
    d.note = (form.note.data or "").strip()
    db.session.flush()
    registra("modifica", d, f"Dati dichiarati {anno}")
    db.session.commit()
    flash(f"Dati {anno} salvati: lo scadenzario userà questi importi per saldo e acconti.", "ok")
    return redirect(url_for("f.fisco_pagina", anno=anno + 1))


@bp.route("/fisco/anno/<int:anno>/<azione>", methods=["POST"])
def fisco_chiusura(anno, azione):
    _solo_studio()
    if not VuotoForm().validate_on_submit() or azione not in ("chiudi", "riapri"):
        abort(400)
    f = g.forfettario
    if azione == "chiudi" and anno >= oggi().year:
        flash("Si possono chiudere solo gli anni conclusi.", "errore")
        return redirect(url_for("f.fisco_pagina", anno=anno))
    d = servizi.dati_anno(f, anno, crea=True)
    d.chiuso = azione == "chiudi"
    d.chiuso_il = adesso_utc() if d.chiuso else None
    d.chiuso_da_id = current_user.id if d.chiuso else None
    db.session.flush()
    registra("chiudi_anno" if d.chiuso else "riapri_anno", d, f"Anno {anno} {'chiuso' if d.chiuso else 'riaperto'}")
    db.session.commit()
    flash(f"Anno {anno} {'chiuso: fatture, incassi e versamenti di quell anno non sono più modificabili' if d.chiuso else 'riaperto'}."
          .replace("quell anno", "quell'anno"), "ok")
    return redirect(url_for("f.fisco_pagina", anno=anno))


@bp.route("/fisco/lm-<int:anno>.csv")
def fisco_lm_csv(anno):
    f = g.forfettario
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["Rigo", "Descrizione", "Valore 1", "Valore 2", "Valore 3", "Valore 4"])
    for r in quadro_lm(f, anno):
        w.writerow([r["rigo"], r["descrizione"]] + [
            str(v).replace(".", ",") if isinstance(v, Decimal) else v for v in r["valori"]])
    registra("esporta", f, f"Prospetto quadro LM {anno}")
    db.session.commit()
    return Response("﻿" + out.getvalue(), mimetype="text/csv", headers={
        "Content-Disposition": f'attachment; filename="quadro-lm-{f.id}-{anno}.csv"'})


@bp.route("/fisco/lm-<int:anno>")
def fisco_lm(anno):
    f = g.forfettario
    return render_template("f/lm.html", f=f, anno=anno, lm=quadro_lm(f, anno), calcolo=servizi.calcolo_fiscale(f, anno),
                           dati=servizi.dati_anno(f, anno), oggi=oggi())
