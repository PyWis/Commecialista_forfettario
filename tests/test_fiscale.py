"""Motore fiscale: funzioni pure, confrontate con i risultati dell'app originale."""
from datetime import date
from decimal import Decimal as D

import pytest

from app import fiscale
from app.fiscale import Parametri
from app.utils import fmt_euro, fmt_pct, parse_importo
from app.validazioni import cf_valido, piva_valida

P = Parametri()


def test_soglia_piena_e_ridotta_anno_apertura():
    assert fiscale.soglia_anno(P, 2025) == D("85000")
    p = Parametri(inizio_attivita=date(2024, 7, 1))  # 184 giorni su 366
    assert fiscale.soglia_anno(p, 2024) == D("42732")
    assert fiscale.soglia_anno(p, 2025) == D("85000")


def test_ritmo_annuo():
    assert fiscale.ritmo_annuo(P, 2025, D("10000"), date(2025, 3, 31)) == D("40555.56")
    assert fiscale.ritmo_annuo(P, 2024, D("10000"), date(2025, 3, 31)) is None
    p = Parametri(inizio_attivita=date(2025, 7, 1))  # 31 giorni di attività su 184
    assert fiscale.ritmo_annuo(p, 2025, D("3100"), date(2025, 7, 31)) == D("18400.00")


@pytest.mark.parametrize("incassato, crediti, giorno, atteso", [
    ("101000", "0", date(2025, 12, 31), fiscale.USCITA),
    ("86000", "0", date(2025, 12, 31), fiscale.SUPERATA),
    ("40000", "50000", date(2025, 6, 30), fiscale.RISCHIO),   # incassi + fatture aperte > soglia
    ("50000", "0", date(2025, 6, 30), fiscale.RISCHIO),       # ritmo ~100.800
    ("70000", "0", date(2025, 12, 31), fiscale.ATTENZIONE),   # 82%
    ("30000", "0", date(2025, 12, 31), fiscale.OK),
])
def test_livelli_di_rischio(incassato, crediti, giorno, atteso):
    an = fiscale.analizza_soglia(P, 2025, D(incassato), D(crediti), giorno)
    assert an.rischio == atteso


def test_anno_passato_senza_proiezioni():
    an = fiscale.analizza_soglia(P, 2024, D("50000"), D("99999"), date(2025, 3, 1))
    assert not an.corrente and an.ritmo is None and an.con_aperte is None
    assert an.rischio == fiscale.OK and an.messaggio.startswith("Anno chiuso")


def test_stima_tasse_come_app_originale():
    t = fiscale.stima_tasse(P, D("50000"))
    assert t.reddito == D("39000.00")
    assert t.contributi == D("10167.30")
    assert t.imponibile == D("28832.70")
    assert t.imposta == D("4324.91")
    assert t.netto == D("35507.79")
    assert t.quota_accantonamento == D("29.0")


def test_quota_accantonamento_senza_incassi():
    assert fiscale.stima_tasse(P, D("0")).quota_accantonamento == D("29.0")
    assert fiscale.stima_tasse(Parametri(aliquota=5), D("0")).quota_accantonamento == D("23.2")


def test_scadenze_tempi_e_numerazione():
    assert fiscale.scaduta(date(2025, 1, 1), D("10"), date(2025, 2, 1), 30)
    assert not fiscale.scaduta(date(2025, 1, 1), D("10"), date(2025, 1, 31), 30)
    assert not fiscale.scaduta(date(2025, 1, 1), D("0"), date(2025, 6, 1), 30)
    coppie = [(date(2025, 1, 1), date(2025, 1, 11), D("100")), (date(2025, 1, 1), date(2025, 1, 31), D("300"))]
    assert fiscale.tempo_medio_incasso(coppie) == 25
    assert fiscale.tempo_medio_incasso([]) is None
    assert fiscale.prossimo_numero(["12/2025", "3", "abc", ""]) == "13"
    assert fiscale.prossimo_numero([]) == "1"


def test_validazioni_fiscali():
    assert piva_valida("12345678903")
    assert not piva_valida("12345678901")
    assert not piva_valida("1234567890")
    assert cf_valido("RSSMRA85T10A562S")
    assert not cf_valido("RSSMRA85T10A562X")


@pytest.mark.parametrize("testo, atteso", [
    ("1234.5", D("1234.50")), ("1234,5", D("1234.50")), ("1.234,56", D("1234.56")),
    ("€ 1 000", D("1000.00")), ("", None), ("abc", None), ("NaN", None), ("Infinity", None),
])
def test_parse_importo(testo, atteso):
    assert parse_importo(testo) == atteso


def test_formattazione_italiana():
    assert fmt_euro(D("1234567.891")) == "1.234.567,89 €"
    assert fmt_euro(D("-1500"), 0) == "-1.500 €"
    assert fmt_pct(D("82.35")) == "82,4%"
