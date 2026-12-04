"""Fatturazione elettronica: collega il formato FatturaPA (app/fatturapa) ai dati del gestionale.

Usato sia dall'interfaccia web sia dalle API REST, così le regole sono le stesse ovunque.
"""
import hashlib
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import or_, select

from . import servizi
from .estensioni import db
from .fatturapa import genera, leggi, notifiche, sdi
from .fatturapa.schema import valida
from .models import Attivita, Committente, Fattura, FatturaElettronica, Forfettario, Incasso, NotificaSdi
from .utils import ZERO, adesso_utc, money, oggi


class ErroreFE(ValueError):
    def __init__(self, errori: list[str] | str):
        self.errori = [errori] if isinstance(errori, str) else list(errori)
        super().__init__("; ".join(self.errori))


class PeriodoChiuso(ValueError):
    pass


def controlla_periodo(f: Forfettario, data) -> None:
    """Blocca le modifiche ai dati di un anno già chiuso dallo studio."""
    if data is not None and servizi.anno_chiuso(f, data.year):
        raise PeriodoChiuso(f"L'anno {data.year} è chiuso: chiedi allo studio di riaprirlo per modificarlo.")


def _sha(xml: bytes, indice: int = 0) -> str:
    return hashlib.sha256(xml + b"#" + str(indice).encode()).hexdigest()


# ---------------------------------------------------------------------------------------------
# Generazione
# ---------------------------------------------------------------------------------------------
def _soggetto_forfettario(f: Forfettario) -> genera.Soggetto:
    nome, cognome = f.nome_cognome
    return genera.Soggetto(
        nome=nome, cognome=cognome, piva=f.partita_iva or "", cf=(f.codice_fiscale or "").upper(), nazione="IT",
        sede=genera.Sede(f.indirizzo or "", f.cap or "", f.comune or "", f.provincia or "", f.nazione or "IT"))


def _soggetto_committente(c: Committente) -> genera.Soggetto:
    estero = c.tipo == "estero"
    naz = (c.nazione or "IT").upper() if not estero else ((c.nazione or "").upper() if c.nazione != "IT" else "")
    s = genera.Soggetto(
        denominazione=c.azienda if c.tipo != "privato" else "",
        nome=c.nome if c.tipo == "privato" else "", cognome=c.cognome if c.tipo == "privato" else "",
        piva=(c.id_estero if estero else c.piva) or "", cf=c.cf if not estero else "",
        nazione=naz or "IT",
        sede=genera.Sede(c.indirizzo, c.cap, c.comune, c.provincia, naz or "IT"))
    return s


def destinatario(c: Committente) -> tuple[str, str]:
    if c.tipo == "estero":
        return "XXXXXXX", ""
    if c.codice_destinatario:
        return c.codice_destinatario.upper(), ""
    return "0000000", c.pec or ""


def dati_fattura(fattura: Fattura, progressivo: str) -> genera.DatiFattura:
    f = db.session.get(Forfettario, fattura.forfettario_id)
    c = fattura.attivita.committente
    descr = fattura.descrizione or fattura.attivita.nome
    compenso = money(abs(fattura.importo) - fattura.rivalsa - fattura.bollo)
    righe = [genera.Riga(descr, compenso)]
    if fattura.rivalsa:
        righe.append(genera.Riga("Rivalsa INPS 4% (art. 1, comma 212, L. 662/1996)", fattura.rivalsa))
    if fattura.bollo:
        righe.append(genera.Riga("Rimborso imposta di bollo assolta in modo virtuale", fattura.bollo, "N1"))
    cod, pec = destinatario(c)
    return genera.DatiFattura(
        cedente=_soggetto_forfettario(f), cessionario=_soggetto_committente(c),
        numero=fattura.numero, data=fattura.data, righe=righe, tipo_documento=fattura.tipo_documento,
        codice_destinatario=cod, pec_destinatario=pec, progressivo_invio=progressivo,
        bollo_virtuale=compenso + fattura.rivalsa > genera.SOGLIA_BOLLO, causale=genera.CAUSALE_FORFETTARIO,
        iban=f.iban or "", scadenza_pagamento=fattura.data + timedelta(days=f.giorni_pagamento or 0)
        if f.iban else None)


def genera_per_fattura(fattura: Fattura) -> FatturaElettronica:
    """Crea (o rigenera, se non ancora inviata o se scartata) l'XML della fattura, validato con lo schema XSD."""
    f = db.session.get(Forfettario, fattura.forfettario_id)
    esistente = fattura.elettronica
    if esistente and esistente.stato not in ("generata", "scartata"):
        raise ErroreFE(f"Per questa fattura esiste già un file {esistente.etichetta_stato.lower()}: "
                       "per correggerla emetti una nota di credito.")
    f.progressivo_sdi = (f.progressivo_sdi or 0) + 1
    d = dati_fattura(fattura, genera.progressivo(f.progressivo_sdi))
    errori = genera.controlla(d)
    if errori:
        raise ErroreFE(errori)
    xml = genera.genera_xml(d)
    errori = valida(xml)
    if errori:
        raise ErroreFE(["Il file generato non supera lo schema ufficiale:"] + errori)
    fe = esistente if esistente and esistente.stato == "generata" else FatturaElettronica(
        forfettario_id=f.id, fattura=fattura, direzione="emessa")
    if fe.id is None:
        db.session.add(fe)
    fe.tipo_documento, fe.numero, fe.data = fattura.tipo_documento, fattura.numero, fattura.data
    fe.controparte = fattura.attivita.committente.denominazione
    fe.controparte_piva = d.cessionario.piva
    fe.controparte_cf = d.cessionario.cf
    fe.importo, fe.xml, fe.sha256 = money(abs(fattura.importo)), xml, _sha(xml)
    fe.nome_file, fe.stato, fe.errore, fe.aggiornata = genera.nome_file(d), "generata", "", adesso_utc()
    return fe


@dataclass
class NuovaFattura:
    committente_id: int
    descrizione: str
    compenso: Decimal
    data: object
    numero: str = ""
    attivita_id: int | None = None
    tipo_documento: str = "TD01"
    rivalsa_inps: bool | None = None
    bollo_addebitato: bool | None = None
    incassata_il: object = None


def crea_fattura(f: Forfettario, n: NuovaFattura) -> Fattura:
    """Crea fattura (e attività, se non indicata) calcolando rivalsa e bollo. Non genera l'XML."""
    controlla_periodo(f, n.data)
    c = db.session.scalars(select(Committente).where(Committente.id == n.committente_id,
                                                     Committente.forfettario_id == f.id)).first()
    if c is None:
        raise ErroreFE("Cliente non trovato.")
    if n.compenso is None or n.compenso <= 0:
        raise ErroreFE("Il compenso deve essere maggiore di zero.")
    if n.tipo_documento not in ("TD01", "TD04", "TD06"):
        raise ErroreFE("Tipo documento non gestito (TD01 fattura, TD04 nota di credito, TD06 parcella).")
    numero = (n.numero or "").strip() or servizi.prossimo_numero(f, n.data.year)
    if servizi.numero_duplicato(f, numero, n.data):
        raise ErroreFE(f"Esiste già la fattura numero {numero} del {n.data.year}.")
    rivalsa = f.rivalsa_inps if n.rivalsa_inps is None else n.rivalsa_inps
    if rivalsa and f.gestione != "separata":
        raise ErroreFE("La rivalsa INPS 4% si applica solo agli iscritti alla gestione separata.")
    bollo_add = f.bollo_addebitato if n.bollo_addebitato is None else n.bollo_addebitato
    righe, riv, bollo, _ = genera.calcola_righe(n.descrizione, n.compenso, rivalsa, bollo_add)
    totale = money(sum((r.importo for r in righe), ZERO))
    if n.attivita_id:
        a = db.session.scalars(select(Attivita).where(Attivita.id == n.attivita_id,
                                                      Attivita.forfettario_id == f.id)).first()
        if a is None:
            raise ErroreFE("Attività non trovata.")
    else:
        a = Attivita(forfettario_id=f.id, committente=c, nome=(n.descrizione or "Prestazione")[:200],
                     importo=totale, completamento=100, chiusa=True, creata=n.data)
        db.session.add(a)
    segno = -1 if n.tipo_documento == "TD04" else 1
    fa = Fattura(forfettario_id=f.id, numero=numero, data=n.data, importo=money(totale * segno),
                 tipo_documento=n.tipo_documento, descrizione=(n.descrizione or "")[:1000], rivalsa=riv, bollo=bollo)
    a.fatture.append(fa)
    if n.incassata_il and segno > 0:
        controlla_periodo(f, n.incassata_il)
        fa.incassi.append(Incasso(forfettario_id=f.id, data=n.incassata_il, importo=fa.importo))
    if segno > 0 and a.fatturato > a.importo:
        a.importo = a.fatturato
    db.session.flush()
    return fa


# ---------------------------------------------------------------------------------------------
# Importazione
# ---------------------------------------------------------------------------------------------
@dataclass
class EsitoImport:
    emesse: int = 0
    ricevute: int = 0
    duplicate: int = 0
    collegate: int = 0
    errori: list[str] = field(default_factory=list)
    avvisi: list[str] = field(default_factory=list)
    create: list[FatturaElettronica] = field(default_factory=list)


def _riguarda(s: leggi.SoggettoLetto, f: Forfettario) -> bool:
    piva, cf = (f.partita_iva or "").strip(), (f.codice_fiscale or "").strip().upper()
    return bool((piva and s.piva == piva) or (cf and s.cf == cf) or (piva and s.cf == piva))


def _trova_o_crea_committente(f: Forfettario, s: leggi.SoggettoLetto) -> Committente:
    estero = bool(s.paese and s.paese != "IT") or bool(s.nazione and s.nazione != "IT")
    q = select(Committente).where(Committente.forfettario_id == f.id)
    if estero and s.piva:
        q = q.where(Committente.id_estero == s.piva)
    elif s.piva:
        q = q.where(Committente.piva == s.piva)
    elif s.cf:
        q = q.where(Committente.cf == s.cf)
    else:
        q = q.where(Committente.azienda == s.denominazione)
    c = db.session.scalars(q).first()
    if c:
        return c
    privato = not s.piva and bool(s.cf)
    nome, _, cognome = s.denominazione.partition(" ") if privato else ("", "", "")
    c = Committente(
        forfettario_id=f.id, tipo="estero" if estero else ("privato" if privato else "it"),
        azienda="" if privato else s.denominazione[:200], nome=nome[:100], cognome=cognome[:100],
        piva="" if estero else s.piva[:11], cf=s.cf[:16], id_estero=s.piva[:50] if estero else "",
        paese=(s.paese or s.nazione) if estero else "", nazione=(s.nazione or s.paese or "IT")[:2],
        indirizzo=s.indirizzo[:200], cap=s.cap[:10], comune=s.comune[:100], provincia=s.provincia[:2])
    db.session.add(c)
    db.session.flush()
    return c


def importa(f: Forfettario, dati: bytes, nome: str) -> EsitoImport:
    """Importa XML/P7M/ZIP. Le fatture emesse dal forfettario diventano fatture del gestionale
    (con cliente e attività creati se mancano); quelle ricevute restano in archivio."""
    docs, errori = leggi.leggi_file(dati, nome)
    es = EsitoImport(errori=errori)
    for d in docs:
        sha = _sha(d.xml, d.indice)
        etichetta = f"{d.nome_file or 'file'} n. {d.numero} del {d.data:%d/%m/%Y}"
        if db.session.scalar(select(FatturaElettronica.id).where(
                FatturaElettronica.forfettario_id == f.id, FatturaElettronica.sha256 == sha)):
            es.duplicate += 1
            continue
        if _riguarda(d.cedente, f):
            direzione, controparte = "emessa", d.cessionario
        elif _riguarda(d.cessionario, f):
            direzione, controparte = "ricevuta", d.cedente
        else:
            es.errori.append(f"{etichetta}: non riguarda questo cliente (partita IVA o codice fiscale diversi).")
            continue
        fe = FatturaElettronica(
            forfettario_id=f.id, direzione=direzione, tipo_documento=d.tipo_documento, numero=d.numero[:30],
            data=d.data, controparte=controparte.denominazione[:200], controparte_piva=controparte.piva[:30],
            controparte_cf=controparte.cf[:16], importo=d.importo, nome_file=(d.nome_file or "")[:60],
            xml=d.xml, sha256=sha, stato="importata" if direzione == "emessa" else "ricevuta")
        avvisi = []
        if direzione == "emessa":
            if d.cedente.regime and d.cedente.regime != "RF19":
                avvisi.append(f"regime fiscale {d.cedente.regime} invece di RF19 (forfettario)")
            if any(a > 0 for a in d.aliquote_iva):
                avvisi.append("contiene IVA: per un forfettario le operazioni sono senza IVA")
            try:
                controlla_periodo(f, d.data)
            except PeriodoChiuso as e:
                es.errori.append(f"{etichetta}: {e}")
                continue
            fe.fattura = _collega_o_crea_fattura(f, d, es)
            es.emesse += 1
        else:
            es.ricevute += 1
        fe.avvisi = "; ".join(avvisi)
        if avvisi:
            es.avvisi.append(f"{etichetta}: " + "; ".join(avvisi))
        db.session.add(fe)
        es.create.append(fe)
    db.session.flush()
    return es


def _collega_o_crea_fattura(f: Forfettario, d: leggi.DocumentoLetto, es: EsitoImport) -> Fattura:
    segno = -1 if d.nota_credito else 1
    importo = money(d.importo * segno)
    da, a = servizi._anno(d.data.year)
    esistente = db.session.scalars(select(Fattura).where(
        Fattura.forfettario_id == f.id, Fattura.numero == d.numero, Fattura.data >= da, Fattura.data < a)).first()
    if esistente is not None:
        es.collegate += 1
        return esistente
    c = _trova_o_crea_committente(f, d.cessionario)
    descr = (d.descrizioni[0] if d.descrizioni else f"Fattura elettronica n. {d.numero}")[:200]
    att = Attivita(forfettario_id=f.id, committente=c, nome=descr, importo=abs(importo), completamento=100,
                   chiusa=True, creata=d.data)
    fa = Fattura(forfettario_id=f.id, numero=d.numero[:30], data=d.data, importo=importo,
                 tipo_documento=d.tipo_documento, descrizione="\n".join(d.descrizioni)[:1000], bollo=d.bollo)
    att.fatture.append(fa)
    db.session.add(att)
    return fa


# ---------------------------------------------------------------------------------------------
# Notifiche SDI e invio
# ---------------------------------------------------------------------------------------------
def applica_notifica(f: Forfettario | None, xml: bytes, fe: FatturaElettronica | None = None) -> FatturaElettronica:
    """Registra una ricevuta SDI sulla fattura corrispondente (per nome file o identificativo SDI)."""
    n = notifiche.leggi_notifica(xml)
    if fe is None:
        q = select(FatturaElettronica).where(FatturaElettronica.direzione == "emessa", or_(
            FatturaElettronica.nome_file == n.nome_file,
            (FatturaElettronica.identificativo_sdi == n.identificativo_sdi) & (FatturaElettronica.identificativo_sdi != "")))
        if f is not None:
            q = q.where(FatturaElettronica.forfettario_id == f.id)
        fe = db.session.scalars(q).first()
    if fe is None:
        raise ErroreFE(f"Nessuna fattura emessa corrisponde alla notifica ({n.nome_file or n.identificativo_sdi}).")
    if n.nome_file and fe.nome_file and n.nome_file.split(".")[0] != fe.nome_file.split(".")[0]:
        raise ErroreFE("La notifica si riferisce a un altro file.")
    fe.notifiche.append(NotificaSdi(forfettario_id=fe.forfettario_id, tipo=n.tipo, identificativo_sdi=n.identificativo_sdi,
                                    data_ora=n.data_ora, descrizione=n.descrizione, xml=xml))
    if n.identificativo_sdi:
        fe.identificativo_sdi = n.identificativo_sdi
    if n.stato:
        fe.stato = n.stato
    if n.tipo == "NS":
        fe.errore = n.descrizione
    fe.aggiornata = adesso_utc()
    return fe


def invia(fe: FatturaElettronica) -> str:
    if fe.direzione != "emessa" or fe.stato not in ("generata",):
        raise ErroreFE("Si possono inviare solo fatture emesse generate e non ancora inviate.")
    p = sdi.provider()
    try:
        esito = p.invia(fe.nome_file, fe.xml)
    except sdi.ErroreInvio as e:
        raise ErroreFE(str(e)) from e
    fe.stato, fe.provider, fe.aggiornata = "inviata", p.nome, adesso_utc()
    fe.identificativo_sdi = esito.identificativo or fe.identificativo_sdi
    if esito.notifica_xml:
        applica_notifica(None, esito.notifica_xml, fe)
    return esito.messaggio


def segna_inviata_manualmente(fe: FatturaElettronica) -> None:
    if fe.stato != "generata":
        raise ErroreFE("La fattura non è in attesa di invio.")
    fe.stato, fe.provider, fe.aggiornata = "inviata", "manuale", adesso_utc()


def fatture_elettroniche(f: Forfettario, direzione: str | None = None, anno: int | None = None,
                         stato: str | None = None) -> list[FatturaElettronica]:
    q = select(FatturaElettronica).where(FatturaElettronica.forfettario_id == f.id)
    if direzione:
        q = q.where(FatturaElettronica.direzione == direzione)
    if anno:
        da, a = servizi._anno(anno)
        q = q.where(FatturaElettronica.data >= da, FatturaElettronica.data < a)
    if stato:
        q = q.where(FatturaElettronica.stato == stato)
    return list(db.session.scalars(q.order_by(FatturaElettronica.data.desc(), FatturaElettronica.id.desc())))


_ = oggi  # usato dai chiamanti tramite questo modulo
