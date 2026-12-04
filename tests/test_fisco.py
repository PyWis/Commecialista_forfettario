"""Motore fiscale completo (funzioni pure) e scadenzario F24."""
from datetime import date
from decimal import Decimal as D

from app import fisco
from app.fisco import Profilo, Ricavo, StoricoAnno


def test_reddito_con_piu_coefficienti():
    c = fisco.calcola_anno(Profilo(15, "separata"), 2025,
                           [Ricavo(D("78"), D("10000"), "62.01"), Ricavo(D("40"), D("5000"), "47.91")], D("0"))
    assert c.ricavi == D("15000.00") and c.reddito == D("9800.00")      # 7800 + 2000
    assert [r["codice_ateco"] for r in c.righe_reddito] == ["62.01", "47.91"]


def test_contributi_per_cassa_e_stima():
    p = Profilo(15, "separata", aliquota_contributi=D("26.07"))
    stimato = fisco.calcola_anno(p, 2025, [Ricavo(D("78"), D("10000"))], None)
    assert stimato.deduzione_stimata and stimato.contributi_dedotti == D("2033.46")
    assert stimato.imposta == D("864.98")                                # (7800 - 2033.46) × 15%
    per_cassa = fisco.calcola_anno(p, 2025, [Ricavo(D("78"), D("10000"))], D("1000"))
    assert not per_cassa.deduzione_stimata and per_cassa.imposta == D("1020.00")


def test_artigiani_minimale_eccedenza_e_riduzione():
    fissi, var, provv = fisco.contributi(Profilo(15, "artigiani"), 2025, D("30000"))
    assert fissi == D("4460.64") and var == D("2746.80") and not provv   # (30000 - 18555) × 24%
    fissi_r, var_r, _ = fisco.contributi(Profilo(15, "artigiani", riduzione_35=True), 2025, D("30000"))
    assert fissi_r == D("2899.42") and var_r == D("1785.42")
    _, _, provv = fisco.contributi(Profilo(15, "commercianti"), 2031, D("1"))
    assert provv


def test_acconti_imposta_metodo_storico():
    assert fisco.acconti_imposta(D("51.65")) == (D("0"), D("0"))
    assert fisco.acconti_imposta(D("200")) == (D("0"), D("200.00"))
    assert fisco.acconti_imposta(D("1000")) == (D("400.00"), D("600.00"))
    assert fisco.acconti_contributi("separata", D("1000")) == (D("400.00"), D("400.00"))
    assert fisco.acconti_contributi("commercianti", D("1001")) == (D("500.50"), D("500.50"))


def test_calendario_festivi():
    assert fisco.pasqua(2026) == date(2026, 4, 5)
    assert fisco.lavorativo(date(2026, 5, 16)) == date(2026, 5, 18)      # sabato -> lunedì
    assert fisco.lavorativo(date(2025, 6, 2)) == date(2025, 6, 3)        # Festa della Repubblica
    assert fisco.lavorativo(date(2026, 4, 6)) == date(2026, 4, 7)        # Pasquetta


def test_scadenzario_separata():
    p = Profilo(15, "separata")
    storico = {2025: StoricoAnno(D("1000"), D("2000"), D("0"), D("700"), D("1500")),
               2024: StoricoAnno(D("500"), D("1000"), D("0"))}
    s = {x.chiave: x for x in fisco.scadenzario(2026, p, storico)}
    assert s["1792|2025"].importo == D("300.00")                          # 1000 - acconti versati 700
    assert s["1790|2026"].importo == D("400.00") and s["1791|2026"].importo == D("600.00")
    assert s["1790|2026"].data == date(2026, 6, 30)
    assert s["PXX|2025|saldo"].importo == D("500.00")                     # 2000 - 1500
    assert s["PXX|2026|acc1"].importo == D("800.00") == s["PXX|2026|acc2"].importo
    assert s["1791|2026"].data == date(2026, 11, 30)


def test_scadenzario_acconti_teorici_se_non_registrati():
    s = {x.chiave: x for x in fisco.scadenzario(2026, Profilo(15, "separata"), {
        2025: StoricoAnno(D("1000"), D("0"), D("0")), 2024: StoricoAnno(D("800"), D("0"), D("0"))})}
    assert s["1792|2025"].importo == D("200.00")                          # 1000 - (320 + 480)


def test_scadenzario_commercianti_rate_fisse():
    s = fisco.scadenzario(2025, Profilo(15, "commercianti"), {})
    rate = [x for x in s if x.codice == "CF"]
    assert [x.data_nominale for x in rate] == [date(2025, 2, 16), date(2025, 5, 16), date(2025, 8, 20), date(2025, 11, 16)]
    # 3 rate nel 2025 (la 4ª si paga a febbraio 2026) + 4ª rata 2026 = totale annuo esatto
    s26 = fisco.scadenzario(2026, Profilo(15, "commercianti"), {})
    quarta = next(x for x in s26 if x.chiave == "CF|2025|4")
    assert sum(x.importo for x in rate if x.anno_riferimento == 2025) + quarta.importo == D("4549.70")
    assert rate[0].data == date(2025, 2, 17)                              # 16/2/2025 è domenica


def test_scadenza_saldata():
    sc = fisco.Scadenza(date(2026, 6, 30), date(2026, 6, 30), "1792", 2025, "x", D("100"), "imposta", "k", D("100"))
    assert sc.saldata and sc.residuo == 0
