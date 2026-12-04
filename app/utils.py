"""Utilità generiche: date, importi, formattazione italiana."""
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from flask import current_app

CENT = Decimal("0.01")
ZERO = Decimal("0.00")


def adesso_utc() -> datetime:
    return datetime.now(timezone.utc)


def oggi() -> date:
    """Data odierna nel fuso dello studio (non quello del server)."""
    try:
        tz = current_app.config.get("TIMEZONE", "Europe/Rome")
    except RuntimeError:
        tz = "Europe/Rome"
    return datetime.now(ZoneInfo(tz)).date()


def money(v) -> Decimal:
    if v is None:
        return ZERO
    if not isinstance(v, Decimal):
        v = Decimal(str(v))
    return v.quantize(CENT, rounding=ROUND_HALF_UP)


def parse_importo(testo) -> Decimal | None:
    """Accetta '1234.5', '1234,50', '1.234,50', '€ 1 234,50'. Restituisce None se non valido."""
    if testo is None:
        return None
    if isinstance(testo, (int, float, Decimal)):
        return money(testo)
    s = str(testo).strip().replace("€", "").replace(" ", "").replace(" ", "")
    if not s:
        return None
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    if not d.is_finite():
        return None
    return money(d)


def _raggruppa(intero: str) -> str:
    neg = intero.startswith("-")
    intero = intero.lstrip("-")
    gruppi = []
    while len(intero) > 3:
        gruppi.insert(0, intero[-3:])
        intero = intero[:-3]
    gruppi.insert(0, intero)
    return ("-" if neg else "") + ".".join(gruppi)


def fmt_euro(v, decimali: int = 2) -> str:
    v = Decimal(str(v or 0))
    q = Decimal(1).scaleb(-decimali) if decimali else Decimal(1)
    v = v.quantize(q, rounding=ROUND_HALF_UP)
    s = f"{v:.{decimali}f}"
    if decimali:
        intero, dec = s.split(".")
        return f"{_raggruppa(intero)},{dec} €"
    return f"{_raggruppa(s)} €"


def fmt_pct(v) -> str:
    v = Decimal(str(v or 0)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return f"{v}".replace(".", ",") + "%"


def fmt_aliquota(v) -> str:
    """Parametri fiscali: fino a 2 decimali, senza zeri inutili (26,07% · 78%)."""
    v = Decimal(str(v or 0)).quantize(CENT, rounding=ROUND_HALF_UP).normalize()
    return f"{v:f}".replace(".", ",") + "%"


def fmt_compatto(v) -> str:
    """Come compact() dell'app originale: 85000 -> '85k', 42732 -> '42,7k'."""
    v = Decimal(str(v or 0))
    if abs(v) >= 1000:
        k = (v / 1000).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP).normalize()
        return f"{k:f}".replace(".", ",") + "k"
    return str(int(v.quantize(Decimal(1), rounding=ROUND_HALF_UP)))


def fmt_data(d) -> str:
    if not d:
        return "–"
    return d.strftime("%d/%m/%Y")
