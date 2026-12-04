"""Validazioni fiscali (porting dalle funzioni pivaValida / cfValido dell'app originale)."""
import re

_CF_DISPARI = {
    "0": 1, "1": 0, "2": 5, "3": 7, "4": 9, "5": 13, "6": 15, "7": 17, "8": 19, "9": 21,
    "A": 1, "B": 0, "C": 5, "D": 7, "E": 9, "F": 13, "G": 15, "H": 17, "I": 19, "J": 21,
    "K": 2, "L": 4, "M": 18, "N": 20, "O": 11, "P": 3, "Q": 6, "R": 8, "S": 12, "T": 14,
    "U": 16, "V": 10, "W": 22, "X": 25, "Y": 24, "Z": 23,
}
_CF_RE = re.compile(r"^[A-Z]{6}[0-9LMNPQRSTUV]{2}[A-Z][0-9LMNPQRSTUV]{2}[A-Z][0-9LMNPQRSTUV]{3}[A-Z]$")
_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def piva_valida(p: str) -> bool:
    if not re.fullmatch(r"\d{11}", p or ""):
        return False
    s = 0
    for i in range(10):
        d = int(p[i])
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        s += d
    return (10 - s % 10) % 10 == int(p[10])


def cf_valido(cf: str) -> bool:
    cf = (cf or "").upper()
    if not _CF_RE.match(cf):
        return False
    s = 0
    for i in range(15):
        c = cf[i]
        if i % 2 == 0:
            s += _CF_DISPARI[c]
        else:
            s += int(c) if c.isdigit() else ord(c) - 65
    return chr(65 + s % 26) == cf[15]


def cf_o_piva_valido(v: str) -> bool:
    """Il codice fiscale di una ditta individuale è il CF personale; per società è la P.IVA (11 cifre)."""
    v = (v or "").upper()
    return cf_valido(v) or piva_valida(v)


def email_valida(e: str) -> bool:
    return bool(_EMAIL_RE.match(e or "")) and len(e) <= 254


def iban_valido(iban: str) -> bool:
    """Controllo ISO 13616 (mod 97). Per l'Italia anche la lunghezza (27)."""
    s = (iban or "").replace(" ", "").upper()
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}", s) or (s.startswith("IT") and len(s) != 27):
        return False
    num = "".join(str(int(c, 36)) for c in s[4:] + s[:4])
    return int(num) % 97 == 1
