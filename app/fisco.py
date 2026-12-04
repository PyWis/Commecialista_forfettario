"""Motore fiscale completo del regime forfettario (v1) e scadenzario F24.

Funzioni PURE, come fiscale.py: ricevono numeri e date, nessun accesso al database.

Regole implementate (art. 1, commi 54-89, L. 190/2014):
- reddito = somma dei ricavi incassati di ogni attività × il suo coefficiente di redditività;
- contributi previdenziali deducibili PER CASSA: quelli versati nell'anno (se non registrati,
  si usa una stima e il risultato è segnalato come stimato);
- imposta sostitutiva 15% (5% per i primi 5 anni se spetta) sul reddito meno i contributi dedotti;
- acconti dell'imposta con il metodo storico (100% dell'imposta dell'anno precedente):
  nessun acconto fino a 51,65 €; unica rata a novembre sotto 257,52 €; altrimenti 40% giugno e 60% novembre
  (i forfettari non sono soggetti ISA: resta la ripartizione 40/60);
- INPS gestione separata: aliquota sul reddito, acconti pari all'80% del contributo dell'anno
  precedente in due rate del 40%;
- INPS artigiani e commercianti: contributi fissi sul reddito minimale in 4 rate (16/5, 20/8, 16/11,
  16/2 dell'anno dopo) più contributi sulla quota di reddito eccedente il minimale, con acconti
  del 100% dell'eccedenza dell'anno precedente in due rate del 50%; riduzione del 35% se richiesta;
- scadenze che cadono di sabato, domenica o festivo slittano al primo giorno lavorativo.

NON gestisce (da verificare con lo studio): proroghe annuali dei versamenti, rateizzazione del saldo,
compensazioni di crediti, perdite pregresse, massimale contributivo, casse professionali con regole
proprie (si usa un'aliquota unica indicata dallo studio).
"""
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from .utils import ZERO, money

D = Decimal

# --------------------------------------------------------------------------------------------
# Tabelle INPS artigiani e commercianti (circolari INPS annuali). Aggiornare ogni anno.
# fissi = contributi sul minimale comprensivi del contributo di maternità.
# --------------------------------------------------------------------------------------------
TABELLE_INPS = {
    2024: {"minimale": D("18415"), "aliq_artigiani": D("24"), "aliq_commercianti": D("24.48"),
           "fissi_artigiani": D("4427.04"), "fissi_commercianti": D("4515.43"), "separata": D("26.07")},
    2025: {"minimale": D("18555"), "aliq_artigiani": D("24"), "aliq_commercianti": D("24.48"),
           "fissi_artigiani": D("4460.64"), "fissi_commercianti": D("4549.70"), "separata": D("26.07")},
}


def tabella_inps(anno: int) -> tuple[dict, bool]:
    """Valori INPS dell'anno; se l'anno non è in tabella usa il più vicino e segnala che è provvisorio."""
    if anno in TABELLE_INPS:
        return TABELLE_INPS[anno], False
    vicino = min(TABELLE_INPS, key=lambda a: abs(a - anno))
    return TABELLE_INPS[vicino], True


GESTIONI = {
    "separata": "INPS gestione separata",
    "artigiani": "INPS artigiani",
    "commercianti": "INPS commercianti",
    "cassa": "Cassa professionale",
    "nessuna": "Nessun contributo (es. già pensionato o dipendente)",
}

# Codici tributo e causali F24
COD_ACCONTO_1, COD_ACCONTO_2, COD_SALDO = "1790", "1791", "1792"
CAUSALI = {
    "separata": {"variabile": "PXX"},
    "artigiani": {"fissi": "AF", "variabile": "AP"},
    "commercianti": {"fissi": "CF", "variabile": "CP"},
    "cassa": {"variabile": "CASSA"},
}


@dataclass(frozen=True)
class Ricavo:
    coefficiente: Decimal
    importo: Decimal
    codice_ateco: str = ""


@dataclass(frozen=True)
class Profilo:
    aliquota: int = 15
    gestione: str = "separata"
    riduzione_35: bool = False
    aliquota_contributi: Decimal = D("26.07")   # usata per gestione separata e cassa


@dataclass
class CalcoloAnno:
    anno: int
    ricavi: Decimal
    righe_reddito: list[dict]
    reddito: Decimal
    contributi_fissi: Decimal
    contributi_variabili: Decimal           # gestione separata / cassa / eccedenza art.-comm.
    contributi_dovuti: Decimal
    contributi_dedotti: Decimal
    deduzione_stimata: bool
    imponibile: Decimal
    imposta: Decimal
    tabella_provvisoria: bool
    note: list[str] = field(default_factory=list)

    @property
    def netto(self) -> Decimal:
        return money(self.ricavi - self.contributi_dovuti - self.imposta)

    @property
    def quota_accantonamento(self) -> Decimal:
        if not self.ricavi:
            return ZERO
        return ((self.contributi_dovuti + self.imposta) / self.ricavi * 100).quantize(D("0.1"), ROUND_HALF_UP)


def contributi(profilo: Profilo, anno: int, reddito: Decimal) -> tuple[Decimal, Decimal, bool]:
    """(fissi, variabili, tabella_provvisoria) dovuti per competenza sull'anno."""
    t, provv = tabella_inps(anno)
    rid = D("0.65") if profilo.riduzione_35 else D("1")
    g = profilo.gestione
    if g in ("artigiani", "commercianti"):
        fissi = money(t[f"fissi_{g}"] * rid)
        ecc = max(ZERO, reddito - t["minimale"])
        var = money(ecc * t[f"aliq_{g}"] / 100 * rid)
        return fissi, var, provv
    if g in ("separata", "cassa"):
        return ZERO, money(reddito * D(profilo.aliquota_contributi) / 100), provv and g == "separata"
    return ZERO, ZERO, False


def calcola_anno(profilo: Profilo, anno: int, ricavi: list[Ricavo],
                 contributi_versati: Decimal | None) -> CalcoloAnno:
    """Imposta e contributi di un anno. `contributi_versati` = contributi pagati nell'anno (per cassa);
    None se non ci sono versamenti registrati: si deducono i contributi di competenza (stima)."""
    righe = []
    per_coeff: dict[tuple, Decimal] = {}
    for r in ricavi:
        k = (r.codice_ateco, D(r.coefficiente))
        per_coeff[k] = per_coeff.get(k, ZERO) + r.importo
    reddito = ZERO
    for (cod, coeff), imp in sorted(per_coeff.items(), key=lambda x: -x[1]):
        red = money(imp * coeff / 100)
        reddito += red
        righe.append({"codice_ateco": cod, "coefficiente": coeff, "ricavi": money(imp), "reddito": red})
    reddito = money(reddito)
    tot_ricavi = money(sum((r.importo for r in ricavi), ZERO))

    fissi, var, provv = contributi(profilo, anno, reddito)
    dovuti = money(fissi + var)
    stimata = contributi_versati is None
    dedotti = money(dovuti if stimata else contributi_versati)
    dedotti = min(dedotti, reddito) if dedotti > 0 else dedotti
    imponibile = max(ZERO, money(reddito - dedotti))
    imposta = money(imponibile * profilo.aliquota / 100)
    note = []
    if stimata and dovuti:
        note.append("Contributi dedotti stimati: registra i versamenti F24 per il calcolo per cassa.")
    if provv:
        note.append(f"Valori INPS {anno} non ancora in tabella: usati quelli dell'anno più vicino.")
    if profilo.gestione == "cassa":
        note.append("Cassa professionale: contributi calcolati con l'aliquota indicata dallo studio.")
    return CalcoloAnno(anno, tot_ricavi, righe, reddito, fissi, var, dovuti, dedotti, stimata,
                       imponibile, imposta, provv, note)


# --------------------------------------------------------------------------------------------
# Acconti
# --------------------------------------------------------------------------------------------
def acconti_imposta(imposta_anno_precedente: Decimal) -> tuple[Decimal, Decimal]:
    """(primo, secondo) acconto con il metodo storico."""
    base = money(imposta_anno_precedente)
    if base <= D("51.65"):
        return ZERO, ZERO
    if base < D("257.52"):
        return ZERO, base
    primo = money(base * D("0.40"))
    return primo, money(base - primo)


def acconti_contributi(gestione: str, variabili_anno_precedente: Decimal) -> tuple[Decimal, Decimal]:
    base = money(variabili_anno_precedente)
    if base <= 0:
        return ZERO, ZERO
    if gestione in ("separata", "cassa"):
        a = money(base * D("0.40"))       # 80% in due rate del 40%
        return a, a
    if gestione in ("artigiani", "commercianti"):
        a = money(base / 2)
        return a, money(base - a)
    return ZERO, ZERO


# --------------------------------------------------------------------------------------------
# Calendario
# --------------------------------------------------------------------------------------------
def pasqua(anno: int) -> date:
    """Algoritmo di Gauss/Meeus per la domenica di Pasqua (calendario gregoriano)."""
    a, b, c = anno % 19, anno // 100, anno % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_) // 451
    mese = (h + l_ - 7 * m + 114) // 31
    giorno = (h + l_ - 7 * m + 114) % 31 + 1
    return date(anno, mese, giorno)


def festivi(anno: int) -> set[date]:
    fissi = [(1, 1), (1, 6), (4, 25), (5, 1), (6, 2), (8, 15), (11, 1), (12, 8), (12, 25), (12, 26)]
    return {date(anno, m, g) for m, g in fissi} | {pasqua(anno) + timedelta(days=1)}


def lavorativo(d: date) -> date:
    """Primo giorno lavorativo dalla data (inclusa)."""
    fest = festivi(d.year)
    while d.weekday() >= 5 or d in fest:
        d += timedelta(days=1)
        if d.month == 1 and d.day == 1:
            fest = festivi(d.year)
    return d


# --------------------------------------------------------------------------------------------
# Scadenzario
# --------------------------------------------------------------------------------------------
@dataclass
class Scadenza:
    data: date
    data_nominale: date
    codice: str
    anno_riferimento: int
    descrizione: str
    importo: Decimal
    tipo: str                 # imposta | contributi
    chiave: str               # identifica la scadenza per segnarla pagata
    pagato: Decimal = ZERO

    @property
    def residuo(self) -> Decimal:
        return max(ZERO, money(self.importo - self.pagato))

    @property
    def saldata(self) -> bool:
        return self.importo > 0 and self.residuo <= D("0.004")


@dataclass(frozen=True)
class StoricoAnno:
    """Per un anno d'imposta: imposta e contributi variabili dovuti, acconti già versati."""
    imposta: Decimal
    contributi_variabili: Decimal
    contributi_fissi: Decimal
    acconti_imposta_versati: Decimal | None = None     # None = non registrati: si usano quelli teorici
    acconti_contributi_versati: Decimal | None = None


def scadenzario(anno: int, profilo: Profilo, storico: dict[int, StoricoAnno]) -> list[Scadenza]:
    """Versamenti da fare nell'anno solare `anno` (saldo dell'anno prima + acconti dell'anno)."""
    vuoto = StoricoAnno(ZERO, ZERO, ZERO)
    prec, prec2 = storico.get(anno - 1, vuoto), storico.get(anno - 2, vuoto)
    g = profilo.gestione
    out: list[Scadenza] = []

    def add(m, gg, codice, anno_rif, descr, importo, tipo, chiave):
        if money(importo) > 0:
            nom = date(anno, m, gg)
            out.append(Scadenza(lavorativo(nom), nom, codice, anno_rif, descr, money(importo), tipo, chiave))

    # --- imposta sostitutiva ---
    acc_prec = prec.acconti_imposta_versati
    if acc_prec is None:
        acc_prec = sum(acconti_imposta(prec2.imposta), ZERO)
    saldo = prec.imposta - acc_prec
    a1, a2 = acconti_imposta(prec.imposta)
    add(6, 30, COD_SALDO, anno - 1, f"Saldo imposta sostitutiva {anno - 1}", saldo, "imposta", f"{COD_SALDO}|{anno - 1}")
    add(6, 30, COD_ACCONTO_1, anno, f"Primo acconto imposta sostitutiva {anno}", a1, "imposta", f"{COD_ACCONTO_1}|{anno}")
    add(11, 30, COD_ACCONTO_2, anno, f"Secondo acconto imposta sostitutiva {anno}", a2, "imposta", f"{COD_ACCONTO_2}|{anno}")

    # --- contributi ---
    if g in CAUSALI:
        cv = CAUSALI[g]["variabile"]
        acc_c = prec.acconti_contributi_versati
        if acc_c is None:
            acc_c = sum(acconti_contributi(g, prec2.contributi_variabili), ZERO)
        saldo_c = prec.contributi_variabili - acc_c
        c1, c2 = acconti_contributi(g, prec.contributi_variabili)
        nome = "contributi" if g in ("separata", "cassa") else "contributi sul reddito eccedente il minimale"
        add(6, 30, cv, anno - 1, f"Saldo {nome} {anno - 1}", saldo_c, "contributi", f"{cv}|{anno - 1}|saldo")
        add(6, 30, cv, anno, f"Primo acconto {nome} {anno}", c1, "contributi", f"{cv}|{anno}|acc1")
        add(11, 30, cv, anno, f"Secondo acconto {nome} {anno}", c2, "contributi", f"{cv}|{anno}|acc2")
    if g in ("artigiani", "commercianti"):
        cf = CAUSALI[g]["fissi"]
        fissi_anno = contributi(profilo, anno, ZERO)[0]
        fissi_prec = prec.contributi_fissi or contributi(profilo, anno - 1, ZERO)[0]
        rata = money(fissi_anno / 4)
        # le prime tre rate sono uguali; l'arrotondamento al centesimo va sulla quarta (febbraio dell'anno dopo)
        add(2, 16, cf, anno - 1, f"4ª rata contributi fissi {anno - 1}", fissi_prec - 3 * money(fissi_prec / 4),
            "contributi", f"{cf}|{anno - 1}|4")
        add(5, 16, cf, anno, f"1ª rata contributi fissi {anno}", rata, "contributi", f"{cf}|{anno}|1")
        add(8, 20, cf, anno, f"2ª rata contributi fissi {anno}", rata, "contributi", f"{cf}|{anno}|2")
        add(11, 16, cf, anno, f"3ª rata contributi fissi {anno}", rata, "contributi", f"{cf}|{anno}|3")

    out.sort(key=lambda s: (s.data, s.tipo, s.anno_riferimento, s.codice))   # a parità di data: prima il saldo
    return out
