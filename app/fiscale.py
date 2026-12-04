"""Motore di calcolo del regime forfettario.

Funzioni PURE: nessun accesso al database o a Flask. Ricevono numeri e date e
restituiscono risultati, quindi sono semplici da testare e da verificare per il
commercialista. Porting fedele della logica dell'app originale (index.html).

Limiti noti (stima semplificata, dichiarati anche nell'interfaccia):
- i contributi sono considerati dedotti nello stesso anno (per cassa andrebbero
  dedotti quelli versati nell'anno);
- non gestisce acconti/saldi, minimali INPS artigiani/commercianti, casse professionali;
- un solo coefficiente di redditività (un solo codice ATECO).
"""
import calendar
import re
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from .utils import ZERO, money


@dataclass(frozen=True)
class Parametri:
    aliquota: int = 15
    coefficiente: Decimal = Decimal("78")
    inps: Decimal = Decimal("26.07")
    soglia: Decimal = Decimal("85000")
    soglia_uscita: Decimal = Decimal("100000")
    inizio_attivita: date | None = None
    giorni_pagamento: int = 30


def giorni_anno(anno: int) -> int:
    return 366 if calendar.isleap(anno) else 365


def soglia_anno(p: Parametri, anno: int) -> Decimal:
    """Soglia ragguagliata ai giorni di attività nell'anno di apertura."""
    if p.inizio_attivita and p.inizio_attivita.year == anno:
        gg = (date(anno, 12, 31) - p.inizio_attivita).days + 1
        return (Decimal(p.soglia) * gg / giorni_anno(anno)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return Decimal(p.soglia)


def ritmo_annuo(p: Parametri, anno: int, incassato: Decimal, al_giorno: date) -> Decimal | None:
    """Proiezione a fine anno dell'incassato al ritmo attuale (solo per l'anno in corso)."""
    if al_giorno.year != anno:
        return None
    if p.inizio_attivita and p.inizio_attivita.year == anno and p.inizio_attivita <= al_giorno:
        gg_att = (al_giorno - p.inizio_attivita).days + 1
        gg_tot = (date(anno, 12, 31) - p.inizio_attivita).days + 1
        return money(Decimal(incassato) / gg_att * gg_tot)
    return money(Decimal(incassato) / al_giorno.timetuple().tm_yday * giorni_anno(anno))


# Livelli di rischio, dal più grave; usati anche per ordinare il portafoglio dello studio
USCITA, SUPERATA, RISCHIO, ATTENZIONE, OK = "uscita", "superata", "rischio", "attenzione", "ok"
PRIORITA_RISCHIO = {USCITA: 0, SUPERATA: 1, RISCHIO: 2, ATTENZIONE: 3, OK: 4}
ETICHETTE_RISCHIO = {
    USCITA: "Oltre 100.000 €", SUPERATA: "Soglia superata", RISCHIO: "A rischio",
    ATTENZIONE: "Oltre l'80%", OK: "Regolare",
}


@dataclass(frozen=True)
class AnalisiSoglia:
    anno: int
    corrente: bool
    incassato: Decimal
    soglia: Decimal
    soglia_ridotta: bool
    soglia_uscita: Decimal
    ritmo: Decimal | None
    con_aperte: Decimal | None
    margine: Decimal
    percentuale: Decimal
    rischio: str
    messaggio: str
    # posizioni in % sulla barra grafica
    scala: Decimal
    pos_incassato: Decimal
    pos_con_aperte: Decimal | None
    pos_soglia: Decimal
    pos_uscita: Decimal
    pos_ritmo: Decimal | None

    @property
    def etichetta_rischio(self) -> str:
        return ETICHETTE_RISCHIO[self.rischio]


def _pos(v, scala) -> Decimal:
    return (Decimal(v) / scala * 100).quantize(Decimal("0.1"))


def analizza_soglia(p: Parametri, anno: int, incassato: Decimal, crediti_aperti: Decimal,
                    al_giorno: date) -> AnalisiSoglia:
    incassato = money(incassato)
    s85 = soglia_anno(p, anno)
    s100 = Decimal(p.soglia_uscita)
    corrente = anno == al_giorno.year
    ritmo = ritmo_annuo(p, anno, incassato, al_giorno) if corrente else None
    con_aperte = money(incassato + crediti_aperti) if corrente else None
    percentuale = (incassato / s85 * 100) if s85 else ZERO
    ridotta = s85 != Decimal(p.soglia)

    if incassato > s100:
        rischio = USCITA
        msg = ("Superati i 100.000 €: il regime forfettario cessa dal momento del superamento. "
               "Serve un intervento immediato.")
    elif incassato > s85:
        rischio = SUPERATA
        msg = ("Soglia superata: se l'anno si chiude così, dal prossimo anno si esce dal forfettario."
               if corrente else f"Nel {anno} la soglia è stata superata: dall'anno successivo il forfettario non si applica.")
    elif corrente and max(ritmo or ZERO, con_aperte or ZERO) > s85:
        rischio = RISCHIO
        msg = "Con questo andamento la soglia potrebbe essere superata entro fine anno: da tenere d'occhio."
    else:
        rischio = ATTENZIONE if percentuale >= 80 else OK
        msg = "Con l'andamento attuale si resta sotto la soglia." if corrente else "Anno chiuso entro la soglia."
    if ridotta:
        msg += " Soglia ridotta in proporzione ai giorni di attività nell'anno di apertura."

    scala = max(s100 * Decimal("1.08"), incassato * Decimal("1.05"),
                (con_aperte or ZERO) * Decimal("1.05"), (ritmo or ZERO) * Decimal("1.05"))
    return AnalisiSoglia(
        anno=anno, corrente=corrente, incassato=incassato, soglia=s85, soglia_ridotta=ridotta,
        soglia_uscita=s100, ritmo=ritmo, con_aperte=con_aperte, margine=money(s85 - incassato),
        percentuale=percentuale.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP), rischio=rischio, messaggio=msg,
        scala=scala, pos_incassato=_pos(incassato, scala),
        pos_con_aperte=_pos(con_aperte, scala) if con_aperte and con_aperte > incassato else None,
        pos_soglia=_pos(s85, scala), pos_uscita=_pos(s100, scala),
        pos_ritmo=min(Decimal(97), _pos(ritmo, scala)) if ritmo and ritmo > 0 else None,
    )


@dataclass(frozen=True)
class StimaTasse:
    incassato: Decimal
    reddito: Decimal
    contributi: Decimal
    imponibile: Decimal
    imposta: Decimal
    netto: Decimal
    quota_accantonamento: Decimal  # % di ogni incasso da mettere da parte


def stima_tasse(p: Parametri, incassato: Decimal) -> StimaTasse:
    incassato = money(incassato)
    coeff = Decimal(p.coefficiente)
    inps = Decimal(p.inps)
    reddito = money(incassato * coeff / 100)
    contributi = money(reddito * inps / 100)
    imponibile = max(ZERO, money(reddito - contributi))
    imposta = money(imponibile * p.aliquota / 100)
    netto = money(incassato - contributi - imposta)
    if incassato:
        quota = (contributi + imposta) / incassato * 100
    else:
        r = coeff / 100
        c = r * inps / 100
        quota = (c + (r - c) * p.aliquota / 100) * 100
    return StimaTasse(incassato, reddito, contributi, imponibile, imposta, netto,
                      quota.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def scaduta(data_fattura: date, residuo: Decimal, al_giorno: date, giorni_pagamento: int) -> bool:
    return residuo > Decimal("0.004") and (al_giorno - data_fattura).days > giorni_pagamento


def tempo_medio_incasso(coppie: list[tuple[date, date, Decimal]]) -> int | None:
    """Giorni medi tra fattura e incasso, pesati per importo. coppie = (data_fattura, data_incasso, importo)."""
    peso = sum((imp for _, _, imp in coppie), ZERO)
    if not peso:
        return None
    tot = sum((max(0, (di - df).days) * imp for df, di, imp in coppie), ZERO)
    return int((tot / peso).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def prossimo_numero(numeri: list[str]) -> str:
    """Numero successivo al massimo numero intero già usato (numeri non interi ignorati)."""
    mx = 0
    for n in numeri:
        m = re.match(r"\s*(\d+)", str(n or ""))  # come parseInt: "12/2024" -> 12
        if m:
            mx = max(mx, int(m.group(1)))
    return str(mx + 1)
