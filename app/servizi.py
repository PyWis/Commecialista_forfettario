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
