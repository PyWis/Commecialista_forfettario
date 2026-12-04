"""Lettura e aggregazione dei dati dal database, poi calcolo con il motore fiscale."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from . import fiscale
from .estensioni import db
from .models import Attivita, Fattura, Forfettario, Incasso
from .utils import ZERO, money

MESI = ["gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"]


def parametri(f: Forfettario) -> fiscale.Parametri:
    return fiscale.Parametri(
        aliquota=f.aliquota, coefficiente=Decimal(f.coefficiente), inps=Decimal(f.inps),
        soglia=Decimal(f.soglia), soglia_uscita=Decimal(f.soglia_uscita),
        inizio_attivita=f.inizio_attivita, giorni_pagamento=f.giorni_pagamento,
    )


def _anno(anno: int):
    return date(anno, 1, 1), date(anno + 1, 1, 1)


def fatture(f: Forfettario) -> list[Fattura]:
    return list(db.session.scalars(
        select(Fattura).where(Fattura.forfettario_id == f.id)
        .options(selectinload(Fattura.incassi),
                 selectinload(Fattura.attivita).selectinload(Attivita.committente))
        .order_by(Fattura.data.desc(), Fattura.id.desc())))


def incassi(f: Forfettario) -> list[Incasso]:
    return list(db.session.scalars(
        select(Incasso).where(Incasso.forfettario_id == f.id)
        .options(selectinload(Incasso.fattura).selectinload(Fattura.attivita).selectinload(Attivita.committente))
        .order_by(Incasso.data.desc(), Incasso.id.desc())))


def incassato_anno(f: Forfettario, anno: int) -> Decimal:
    da, a = _anno(anno)
    tot = db.session.scalar(select(func.coalesce(func.sum(Incasso.importo), 0)).where(
        Incasso.forfettario_id == f.id, Incasso.data >= da, Incasso.data < a))
    return money(tot)


def numero_duplicato(f: Forfettario, numero: str, data_fattura: date, escludi_id: int | None = None) -> bool:
    if not numero:
        return False
    da, a = _anno(data_fattura.year)
    q = select(Fattura.id).where(Fattura.forfettario_id == f.id, Fattura.numero == numero,
                                 Fattura.data >= da, Fattura.data < a)
    if escludi_id:
        q = q.where(Fattura.id != escludi_id)
    return db.session.scalar(q.limit(1)) is not None


def prossimo_numero(f: Forfettario, anno: int) -> str:
    da, a = _anno(anno)
    numeri = db.session.scalars(select(Fattura.numero).where(
        Fattura.forfettario_id == f.id, Fattura.data >= da, Fattura.data < a))
    return fiscale.prossimo_numero(list(numeri))


def anni_disponibili(lista_fatture: list[Fattura], oggi: date) -> list[int]:
    anni = {oggi.year}
    for fa in lista_fatture:
        anni.add(fa.data.year)
        anni.update(i.data.year for i in fa.incassi)
    return sorted(anni, reverse=True)


@dataclass
class Riepilogo:
    anno: int
    anni: list[int]
    analisi: fiscale.AnalisiSoglia
    tasse: fiscale.StimaTasse
    fatturato_anno: Decimal
    incassato_anno: Decimal
    crediti_aperti: Decimal
    scadute: list[Fattura]
    da_verificare: int
    tempo_medio: int | None
    mesi: list[dict]
    max_mese: Decimal


def riepilogo(f: Forfettario, anno: int, oggi: date) -> Riepilogo:
    p = parametri(f)
    tutte = fatture(f)
    fatturato = money(sum((x.importo for x in tutte if x.data.year == anno), ZERO))
    crediti = money(sum((x.residuo for x in tutte), ZERO))
    scadute = [x for x in tutte if fiscale.scaduta(x.data, x.residuo, oggi, p.giorni_pagamento)]
    scadute.sort(key=lambda x: x.data)

    per_mese_fat = defaultdict(lambda: ZERO)
    per_mese_inc = defaultdict(lambda: ZERO)
    incassato = ZERO
    coppie = []
    for x in tutte:
        if x.data.year == anno:
            per_mese_fat[x.data.month] += x.importo
        for i in x.incassi:
            if i.data.year == anno:
                incassato += i.importo
                per_mese_inc[i.data.month] += i.importo
                if not i.stimata and not x.stimata:
                    coppie.append((x.data, i.data, i.importo))
    incassato = money(incassato)
    mesi = [{"mese": MESI[m - 1], "fatturato": money(per_mese_fat[m]), "incassato": money(per_mese_inc[m])}
            for m in range(1, 13)]
    max_mese = max([ZERO] + [m["fatturato"] for m in mesi] + [m["incassato"] for m in mesi])

    return Riepilogo(
        anno=anno, anni=anni_disponibili(tutte, oggi),
        analisi=fiscale.analizza_soglia(p, anno, incassato, crediti, oggi),
        tasse=fiscale.stima_tasse(p, incassato),
        fatturato_anno=fatturato, incassato_anno=incassato, crediti_aperti=crediti,
        scadute=scadute, da_verificare=sum(1 for x in tutte if x.da_verificare),
        tempo_medio=fiscale.tempo_medio_incasso(coppie), mesi=mesi, max_mese=max_mese,
    )


@dataclass
class RigaPortafoglio:
    forfettario: Forfettario
    analisi: fiscale.AnalisiSoglia
    crediti_aperti: Decimal
    scadute: int


def portafoglio(studio_id: int, oggi: date, includi_inattivi: bool = False) -> list[RigaPortafoglio]:
    """Tutti i forfettari dello studio con stato soglia dell'anno in corso, ordinati per rischio."""
    q = select(Forfettario).where(Forfettario.studio_id == studio_id).options(selectinload(Forfettario.utenti))
    if not includi_inattivi:
        q = q.where(Forfettario.attivo.is_(True))
    forfettari = list(db.session.scalars(q.order_by(Forfettario.nome)))
    if not forfettari:
        return []
    ids = [f.id for f in forfettari]
    da, a = _anno(oggi.year)

    inc_anno = dict(db.session.execute(
        select(Incasso.forfettario_id, func.sum(Incasso.importo))
        .where(Incasso.forfettario_id.in_(ids), Incasso.data >= da, Incasso.data < a)
        .group_by(Incasso.forfettario_id)).all())

    incassato_per_fattura = (select(Incasso.fattura_id, func.sum(Incasso.importo).label("tot"))
                             .group_by(Incasso.fattura_id).subquery())
    righe_fatture = db.session.execute(
        select(Fattura.forfettario_id, Fattura.data, Fattura.importo,
               func.coalesce(incassato_per_fattura.c.tot, 0))
        .outerjoin(incassato_per_fattura, incassato_per_fattura.c.fattura_id == Fattura.id)
        .where(Fattura.forfettario_id.in_(ids))).all()

    crediti = defaultdict(lambda: ZERO)
    scadute = defaultdict(int)
    giorni = {f.id: f.giorni_pagamento for f in forfettari}
    for fid, data_f, importo, incassato in righe_fatture:
        residuo = money(Decimal(importo) - Decimal(incassato))
        crediti[fid] += residuo
        if fiscale.scaduta(data_f, residuo, oggi, giorni[fid]):
            scadute[fid] += 1

    righe = []
    for f in forfettari:
        an = fiscale.analizza_soglia(parametri(f), oggi.year, money(inc_anno.get(f.id) or 0),
                                     money(crediti[f.id]), oggi)
        righe.append(RigaPortafoglio(f, an, money(crediti[f.id]), scadute[f.id]))
    righe.sort(key=lambda r: (fiscale.PRIORITA_RISCHIO[r.analisi.rischio], -r.analisi.percentuale))
    return righe


# ======================================================================
# v1 — motore fiscale completo e scadenzario
# ======================================================================
from . import fisco  # noqa: E402
from .models import CodiceAteco, DatiAnno, VersamentoF24  # noqa: E402


def profilo(f: Forfettario) -> fisco.Profilo:
    return fisco.Profilo(aliquota=f.aliquota, gestione=f.gestione or "separata",
                         riduzione_35=bool(f.riduzione_35), aliquota_contributi=Decimal(f.inps))


def dati_anno(f: Forfettario, anno: int, crea: bool = False) -> DatiAnno | None:
    d = db.session.scalars(select(DatiAnno).where(DatiAnno.forfettario_id == f.id, DatiAnno.anno == anno)).first()
    if d is None and crea:
        d = DatiAnno(forfettario_id=f.id, anno=anno)
        db.session.add(d)
    return d


def ricavi_anno(f: Forfettario, anno: int) -> list[fisco.Ricavo]:
    """Incassi dell'anno, ciascuno con il coefficiente dell'attività (o quello predefinito)."""
    da, a = _anno(anno)
    principale = db.session.scalars(select(CodiceAteco).where(
        CodiceAteco.forfettario_id == f.id).order_by(CodiceAteco.principale.desc(), CodiceAteco.id)).first()
    coeff_def = Decimal(principale.coefficiente) if principale else Decimal(f.coefficiente)
    cod_def = principale.codice if principale else ""
    righe = db.session.execute(
        select(Incasso.importo, CodiceAteco.codice, CodiceAteco.coefficiente)
        .join(Fattura, Incasso.fattura_id == Fattura.id)
        .join(Attivita, Fattura.attivita_id == Attivita.id)
        .outerjoin(CodiceAteco, Attivita.ateco_id == CodiceAteco.id)
        .where(Incasso.forfettario_id == f.id, Incasso.data >= da, Incasso.data < a)).all()
    out = [fisco.Ricavo(Decimal(c) if c is not None else coeff_def, Decimal(imp), cod or cod_def)
           for imp, cod, c in righe]
    # Note di credito (importo negativo, senza incassi): riducono i ricavi dell'anno della nota
    note = db.session.execute(
        select(Fattura.importo, CodiceAteco.codice, CodiceAteco.coefficiente)
        .join(Attivita, Fattura.attivita_id == Attivita.id)
        .outerjoin(CodiceAteco, Attivita.ateco_id == CodiceAteco.id)
        .where(Fattura.forfettario_id == f.id, Fattura.tipo_documento == "TD04",
               Fattura.data >= da, Fattura.data < a)).all()
    out += [fisco.Ricavo(Decimal(c) if c is not None else coeff_def, -abs(Decimal(imp)), cod or cod_def)
            for imp, cod, c in note]
    return out


def versamenti(f: Forfettario) -> list[VersamentoF24]:
    return list(db.session.scalars(select(VersamentoF24).where(VersamentoF24.forfettario_id == f.id)
                                   .order_by(VersamentoF24.data.desc(), VersamentoF24.id.desc())))


def contributi_versati_nell_anno(vers: list[VersamentoF24], anno: int) -> Decimal | None:
    sel = [v.importo for v in vers if v.contributi and v.data.year == anno]
    return money(sum(sel, ZERO)) if sel else None


def calcolo_fiscale(f: Forfettario, anno: int, vers: list[VersamentoF24] | None = None) -> fisco.CalcoloAnno:
    vers = versamenti(f) if vers is None else vers
    return fisco.calcola_anno(profilo(f), anno, ricavi_anno(f, anno), contributi_versati_nell_anno(vers, anno))


def _storico_anno(f: Forfettario, anno: int, vers: list[VersamentoF24]) -> fisco.StoricoAnno:
    c = calcolo_fiscale(f, anno, vers)
    d = dati_anno(f, anno)
    imposta = Decimal(d.imposta_dichiarata) if d and d.imposta_dichiarata is not None else c.imposta
    var = Decimal(d.contributi_dichiarati) if d and d.contributi_dichiarati is not None else c.contributi_variabili
    acc_i = [v.importo for v in vers if v.codice in (fisco.COD_ACCONTO_1, fisco.COD_ACCONTO_2)
             and v.anno_riferimento == anno]
    acc_c = [v.importo for v in vers if v.contributi and v.anno_riferimento == anno and "|acc" in v.chiave]
    return fisco.StoricoAnno(imposta, var, c.contributi_fissi,
                             money(sum(acc_i, ZERO)) if acc_i else None,
                             money(sum(acc_c, ZERO)) if acc_c else None)


def scadenze(f: Forfettario, anno: int) -> list[fisco.Scadenza]:
    vers = versamenti(f)
    storico = {a: _storico_anno(f, a, vers) for a in (anno - 1, anno - 2)}
    lista = fisco.scadenzario(anno, profilo(f), storico)
    for s in lista:
        s.pagato = money(sum((v.importo for v in vers if v.chiave == s.chiave), ZERO))
    return lista


def anno_chiuso(f: Forfettario, anno: int) -> bool:
    d = dati_anno(f, anno)
    return bool(d and d.chiuso)
