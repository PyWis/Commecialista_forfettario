"""Modello dati.

Gerarchia:  Studio ─< Utente, ChiaveApi
            Studio ─< Forfettario ─< Committente / Attivita ─< Fattura ─< Incasso
                       Forfettario ─< CodiceAteco, VersamentoF24, DatiAnno (chiusura periodi)
                       Forfettario ─< FatturaElettronica ─< NotificaSdi
                       Forfettario ─< Documento, Messaggio

Ogni tabella sotto Forfettario porta `forfettario_id` (anche se ricavabile dal padre):
così ogni query può essere filtrata con una sola condizione e l'isolamento dei dati
tra clienti dello studio è verificabile in un punto solo (vedi sicurezza.py).
"""
from datetime import date, datetime
from decimal import Decimal

from flask_login import UserMixin
from sqlalchemy import (Boolean, CheckConstraint, Date, DateTime, ForeignKey, Integer, LargeBinary,
                        Numeric, String, Text, UniqueConstraint, func)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .estensioni import db
from .utils import ZERO, money

Money = Numeric(12, 2)


class Ruolo:
    STUDIO_ADMIN = "studio_admin"
    STUDIO_STAFF = "studio_staff"
    CLIENTE = "cliente"
    TUTTI = (STUDIO_ADMIN, STUDIO_STAFF, CLIENTE)
    ETICHETTE = {STUDIO_ADMIN: "Titolare / amministratore", STUDIO_STAFF: "Collaboratore", CLIENTE: "Cliente"}


class Studio(db.Model):
    __tablename__ = "studio"
    id: Mapped[int] = mapped_column(primary_key=True)
    nome: Mapped[str] = mapped_column(String(200))
    creato: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Marchio dello studio (v2)
    colore: Mapped[str | None] = mapped_column(String(7))          # es. #0f5c5a
    logo: Mapped[bytes | None] = mapped_column(LargeBinary)         # PNG o JPEG, max 300 KB
    logo_mime: Mapped[str | None] = mapped_column(String(20))
    testo_footer: Mapped[str | None] = mapped_column(String(300))
    email_contatto: Mapped[str | None] = mapped_column(String(254))
    telefono: Mapped[str | None] = mapped_column(String(40))
    # Licenza firmata dal fornitore (v2)
    licenza: Mapped[str | None] = mapped_column(Text)


class Utente(UserMixin, db.Model):
    __tablename__ = "utente"
    __table_args__ = (
        CheckConstraint("ruolo IN ('studio_admin', 'studio_staff', 'cliente')", name="ruolo_valido"),
        CheckConstraint("(ruolo = 'cliente') = (forfettario_id IS NOT NULL)", name="cliente_ha_forfettario"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    studio_id: Mapped[int] = mapped_column(ForeignKey("studio.id"), index=True)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    nome: Mapped[str] = mapped_column(String(200))
    ruolo: Mapped[str] = mapped_column(String(20))
    forfettario_id: Mapped[int | None] = mapped_column(ForeignKey("forfettario.id", ondelete="CASCADE"), index=True)
    password_hash: Mapped[str | None] = mapped_column(String(255))
    totp_secret: Mapped[str | None] = mapped_column(String(64))
    totp_attivo: Mapped[bool] = mapped_column(Boolean, default=False)
    totp_ultimo: Mapped[int | None] = mapped_column(Integer)  # contro il riuso dello stesso codice
    attivo: Mapped[bool] = mapped_column(Boolean, default=True)
    # Incrementato a ogni cambio password/disattivazione: invalida sessioni e link già emessi
    versione_sessione: Mapped[int] = mapped_column(Integer, default=0)
    tentativi_falliti: Mapped[int] = mapped_column(Integer, default=0)
    bloccato_fino: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ultimo_accesso: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    creato: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    studio: Mapped[Studio] = relationship()
    forfettario: Mapped["Forfettario | None"] = relationship(back_populates="utenti")

    # --- Flask-Login ---
    def get_id(self):
        return f"{self.id}:{self.versione_sessione}"

    @property
    def is_active(self):
        if not self.attivo or not self.password_hash:
            return False
        if self.ruolo == Ruolo.CLIENTE and (self.forfettario is None or not self.forfettario.attivo):
            return False
        return True

    @property
    def is_studio(self) -> bool:
        return self.ruolo in (Ruolo.STUDIO_ADMIN, Ruolo.STUDIO_STAFF)

    @property
    def is_admin(self) -> bool:
        return self.ruolo == Ruolo.STUDIO_ADMIN

    @property
    def stato(self) -> str:
        if not self.attivo:
            return "disattivato"
        if not self.password_hash:
            return "invitato"
        return "attivo"


class Forfettario(db.Model):
    """Cliente dello studio in regime forfettario, con i suoi parametri fiscali."""
    __tablename__ = "forfettario"
    __table_args__ = (
        CheckConstraint("aliquota IN (5, 15)", name="aliquota_valida"),
        CheckConstraint("coefficiente > 0 AND coefficiente <= 100", name="coefficiente_valido"),
        CheckConstraint("inps >= 0 AND inps <= 60", name="inps_valida"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    studio_id: Mapped[int] = mapped_column(ForeignKey("studio.id"), index=True)
    nome: Mapped[str] = mapped_column(String(200))
    codice_fiscale: Mapped[str | None] = mapped_column(String(16))
    partita_iva: Mapped[str | None] = mapped_column(String(11))
    email: Mapped[str | None] = mapped_column(String(254))
    inizio_attivita: Mapped[date | None] = mapped_column(Date)
    aliquota: Mapped[int] = mapped_column(Integer, default=15)
    coefficiente: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("78"))
    inps: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("26.07"))
    giorni_pagamento: Mapped[int] = mapped_column(Integer, default=30)
    # Previdenza: separata | artigiani | commercianti | cassa | nessuna
    gestione: Mapped[str] = mapped_column(String(20), default="separata", server_default="separata")
    riduzione_35: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # Sede (obbligatoria nella fattura elettronica)
    indirizzo: Mapped[str | None] = mapped_column(String(200))
    cap: Mapped[str | None] = mapped_column(String(5))
    comune: Mapped[str | None] = mapped_column(String(100))
    provincia: Mapped[str | None] = mapped_column(String(2))
    nazione: Mapped[str] = mapped_column(String(2), default="IT", server_default="IT")
    # Fatturazione elettronica
    rivalsa_inps: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")  # 4% gestione separata
    bollo_addebitato: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    iban: Mapped[str | None] = mapped_column(String(34))
    progressivo_sdi: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    soglia: Mapped[Decimal] = mapped_column(Money, default=Decimal("85000"))
    soglia_uscita: Mapped[Decimal] = mapped_column(Money, default=Decimal("100000"))
    note: Mapped[str | None] = mapped_column(Text)
    attivo: Mapped[bool] = mapped_column(Boolean, default=True)
    creato: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    utenti: Mapped[list[Utente]] = relationship(back_populates="forfettario")
    ateco: Mapped[list["CodiceAteco"]] = relationship(
        back_populates="forfettario", cascade="all, delete-orphan", order_by="CodiceAteco.id")

    @property
    def nome_cognome(self) -> tuple[str, str]:
        """Per la fattura elettronica di una persona fisica: (nome, cognome) dal campo nome."""
        parti = (self.nome or "").split()
        return (parti[0], " ".join(parti[1:])) if len(parti) > 1 else (self.nome or "", "")

    @property
    def utente_cliente(self) -> Utente | None:
        return next((u for u in self.utenti if u.ruolo == Ruolo.CLIENTE), None)


class _DelForfettario:
    """Colonna comune a tutte le entità che appartengono a un forfettario."""
    forfettario_id: Mapped[int] = mapped_column(ForeignKey("forfettario.id", ondelete="CASCADE"), index=True)


class Committente(_DelForfettario, db.Model):
    """Cliente del forfettario (chi riceve le fatture)."""
    __tablename__ = "committente"
    __table_args__ = (CheckConstraint("tipo IN ('it', 'privato', 'estero')", name="tipo_valido"),)
    TIPI = {"it": "Azienda o professionista italiano", "privato": "Privato", "estero": "Cliente estero"}

    id: Mapped[int] = mapped_column(primary_key=True)
    tipo: Mapped[str] = mapped_column(String(10), default="it")
    azienda: Mapped[str] = mapped_column(String(200), default="")
    piva: Mapped[str] = mapped_column(String(11), default="")
    cf: Mapped[str] = mapped_column(String(16), default="")
    paese: Mapped[str] = mapped_column(String(100), default="")
    id_estero: Mapped[str] = mapped_column(String(50), default="")
    nome: Mapped[str] = mapped_column(String(100), default="")
    cognome: Mapped[str] = mapped_column(String(100), default="")
    email: Mapped[str] = mapped_column(String(254), default="")
    indirizzo: Mapped[str] = mapped_column(String(200), default="", server_default="")
    cap: Mapped[str] = mapped_column(String(10), default="", server_default="")
    comune: Mapped[str] = mapped_column(String(100), default="", server_default="")
    provincia: Mapped[str] = mapped_column(String(2), default="", server_default="")
    nazione: Mapped[str] = mapped_column(String(2), default="IT", server_default="IT")
    codice_destinatario: Mapped[str] = mapped_column(String(7), default="", server_default="")
    pec: Mapped[str] = mapped_column(String(254), default="", server_default="")

    attivita: Mapped[list["Attivita"]] = relationship(back_populates="committente")

    @property
    def denominazione(self) -> str:
        if self.tipo == "privato":
            return f"{self.nome} {self.cognome}".strip()
        return self.azienda or f"{self.nome} {self.cognome}".strip()


class Attivita(_DelForfettario, db.Model):
    __tablename__ = "attivita"
    __table_args__ = (CheckConstraint("completamento BETWEEN 0 AND 100", name="completamento_valido"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    committente_id: Mapped[int] = mapped_column(ForeignKey("committente.id", ondelete="RESTRICT"), index=True)
    ateco_id: Mapped[int | None] = mapped_column(ForeignKey("codice_ateco.id", ondelete="SET NULL"))
    nome: Mapped[str] = mapped_column(String(200))
    importo: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    completamento: Mapped[int] = mapped_column(Integer, default=0)
    chiusa: Mapped[bool] = mapped_column(Boolean, default=False)
    creata: Mapped[date | None] = mapped_column(Date)

    committente: Mapped[Committente] = relationship(back_populates="attivita")
    ateco: Mapped["CodiceAteco | None"] = relationship()
    fatture: Mapped[list["Fattura"]] = relationship(
        back_populates="attivita", cascade="all, delete-orphan", order_by="Fattura.data")

    @property
    def fatturato(self) -> Decimal:
        return money(sum((f.importo for f in self.fatture), ZERO))

    @property
    def incassato(self) -> Decimal:
        return money(sum((f.incassato for f in self.fatture), ZERO))

    @property
    def da_fatturare(self) -> Decimal:
        return max(ZERO, money(self.importo - self.fatturato))

    @property
    def maturato(self) -> Decimal:
        return money(self.importo * self.completamento / 100)


class Fattura(_DelForfettario, db.Model):
    __tablename__ = "fattura"
    id: Mapped[int] = mapped_column(primary_key=True)
    attivita_id: Mapped[int] = mapped_column(ForeignKey("attivita.id", ondelete="CASCADE"), index=True)
    numero: Mapped[str] = mapped_column(String(30), default="")
    data: Mapped[date] = mapped_column(Date)
    importo: Mapped[Decimal] = mapped_column(Money)
    stimata: Mapped[bool] = mapped_column(Boolean, default=False)  # data ricostruita da import v1
    # TD01 fattura, TD04 nota di credito (importo negativo), TD06 parcella...
    tipo_documento: Mapped[str] = mapped_column(String(4), default="TD01", server_default="TD01")
    descrizione: Mapped[str] = mapped_column(String(1000), default="", server_default="")
    rivalsa: Mapped[Decimal] = mapped_column(Money, default=ZERO, server_default="0")  # inclusa in importo
    bollo: Mapped[Decimal] = mapped_column(Money, default=ZERO, server_default="0")    # inclusa in importo

    attivita: Mapped[Attivita] = relationship(back_populates="fatture")
    elettroniche: Mapped[list["FatturaElettronica"]] = relationship(back_populates="fattura")
    incassi: Mapped[list["Incasso"]] = relationship(
        back_populates="fattura", cascade="all, delete-orphan", order_by="Incasso.data")

    @property
    def incassato(self) -> Decimal:
        return money(sum((i.importo for i in self.incassi), ZERO))

    @property
    def residuo(self) -> Decimal:
        return money(self.importo - self.incassato)

    @property
    def da_verificare(self) -> bool:
        return self.stimata or any(i.stimata for i in self.incassi)

    @property
    def nota_credito(self) -> bool:
        return self.tipo_documento == "TD04"

    @property
    def elettronica(self) -> "FatturaElettronica | None":
        """L'ultima fattura elettronica emessa per questo documento (se c'è)."""
        emesse = [e for e in self.elettroniche if e.direzione == "emessa"]
        return max(emesse, key=lambda e: e.id) if emesse else None


class Incasso(_DelForfettario, db.Model):
    __tablename__ = "incasso"
    id: Mapped[int] = mapped_column(primary_key=True)
    fattura_id: Mapped[int] = mapped_column(ForeignKey("fattura.id", ondelete="CASCADE"), index=True)
    data: Mapped[date] = mapped_column(Date, index=True)
    importo: Mapped[Decimal] = mapped_column(Money)
    stimata: Mapped[bool] = mapped_column(Boolean, default=False)

    fattura: Mapped[Fattura] = relationship(back_populates="incassi")


class Registro(db.Model):
    """Registro delle operazioni (audit log): chi ha fatto cosa, quando, su quale cliente."""
    __tablename__ = "registro"
    id: Mapped[int] = mapped_column(primary_key=True)
    quando: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    utente_id: Mapped[int | None] = mapped_column(ForeignKey("utente.id", ondelete="SET NULL"), index=True)
    forfettario_id: Mapped[int | None] = mapped_column(ForeignKey("forfettario.id", ondelete="SET NULL"), index=True)
    azione: Mapped[str] = mapped_column(String(40))
    oggetto: Mapped[str] = mapped_column(String(40), default="")
    oggetto_id: Mapped[int | None] = mapped_column(Integer)
    descrizione: Mapped[str] = mapped_column(String(500), default="")
    ip: Mapped[str] = mapped_column(String(45), default="")

    utente: Mapped[Utente | None] = relationship()
    forfettario: Mapped[Forfettario | None] = relationship()


# ======================================================================
# v1 — motore fiscale e scadenzario
# ======================================================================
class CodiceAteco(_DelForfettario, db.Model):
    """Attività svolte dal forfettario, ognuna con il proprio coefficiente di redditività."""
    __tablename__ = "codice_ateco"
    __table_args__ = (CheckConstraint("coefficiente > 0 AND coefficiente <= 100", name="coefficiente_valido"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    codice: Mapped[str] = mapped_column(String(8))
    descrizione: Mapped[str] = mapped_column(String(200), default="")
    coefficiente: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    principale: Mapped[bool] = mapped_column(Boolean, default=False)

    forfettario: Mapped[Forfettario] = relationship(back_populates="ateco")


class VersamentoF24(_DelForfettario, db.Model):
    """Pagamento effettuato con F24 (imposta sostitutiva o contributi)."""
    __tablename__ = "versamento_f24"
    id: Mapped[int] = mapped_column(primary_key=True)
    data: Mapped[date] = mapped_column(Date, index=True)
    codice: Mapped[str] = mapped_column(String(10))          # 1790, 1791, 1792, PXX, AF, AP, CF, CP...
    anno_riferimento: Mapped[int] = mapped_column(Integer)
    importo: Mapped[Decimal] = mapped_column(Money)
    chiave: Mapped[str] = mapped_column(String(40), default="", index=True)  # scadenza dello scadenzario saldata
    descrizione: Mapped[str] = mapped_column(String(200), default="")

    @property
    def contributi(self) -> bool:
        return not self.codice.isdigit()


class DatiAnno(_DelForfettario, db.Model):
    """Dati di un anno d'imposta: valori dichiarati (prevalgono sulle stime) e chiusura del periodo."""
    __tablename__ = "dati_anno"
    __table_args__ = (UniqueConstraint("forfettario_id", "anno", name="uq_dati_anno_forfettario_anno"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    anno: Mapped[int] = mapped_column(Integer)
    imposta_dichiarata: Mapped[Decimal | None] = mapped_column(Money)     # imposta sostitutiva dovuta (quadro LM)
    contributi_dichiarati: Mapped[Decimal | None] = mapped_column(Money)  # contributi variabili dovuti (quadro RR)
    note: Mapped[str] = mapped_column(Text, default="")
    chiuso: Mapped[bool] = mapped_column(Boolean, default=False)
    chiuso_il: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    chiuso_da_id: Mapped[int | None] = mapped_column(ForeignKey("utente.id", ondelete="SET NULL"))

    chiuso_da: Mapped[Utente | None] = relationship()


# ======================================================================
# v1 — fatturazione elettronica
# ======================================================================
class FatturaElettronica(_DelForfettario, db.Model):
    """File FatturaPA emesso (generato o importato) o ricevuto, con il suo stato presso lo SDI."""
    __tablename__ = "fattura_elettronica"
    __table_args__ = (
        UniqueConstraint("forfettario_id", "sha256", name="uq_fe_forfettario_sha256"),
        CheckConstraint("direzione IN ('emessa', 'ricevuta')", name="direzione_valida"),
    )
    STATI = {
        "generata": "Da inviare", "inviata": "Inviata allo SDI", "consegnata": "Consegnata",
        "non_consegnata": "Mancata consegna (disponibile nel cassetto fiscale)", "scartata": "Scartata dallo SDI",
        "accettata": "Accettata (PA)", "rifiutata": "Rifiutata (PA)", "decorrenza": "Decorrenza termini (PA)",
        "importata": "Importata", "ricevuta": "Ricevuta",
    }
    id: Mapped[int] = mapped_column(primary_key=True)
    fattura_id: Mapped[int | None] = mapped_column(ForeignKey("fattura.id", ondelete="SET NULL"), index=True)
    direzione: Mapped[str] = mapped_column(String(8))
    tipo_documento: Mapped[str] = mapped_column(String(4), default="TD01")
    numero: Mapped[str] = mapped_column(String(30), default="")
    data: Mapped[date] = mapped_column(Date)
    controparte: Mapped[str] = mapped_column(String(200), default="")
    controparte_piva: Mapped[str] = mapped_column(String(30), default="")
    controparte_cf: Mapped[str] = mapped_column(String(16), default="")
    importo: Mapped[Decimal] = mapped_column(Money)
    nome_file: Mapped[str] = mapped_column(String(60), default="")
    xml: Mapped[bytes] = mapped_column(LargeBinary)
    sha256: Mapped[str] = mapped_column(String(64))
    stato: Mapped[str] = mapped_column(String(20), default="generata", index=True)
    identificativo_sdi: Mapped[str] = mapped_column(String(20), default="", index=True)
    provider: Mapped[str] = mapped_column(String(20), default="")
    errore: Mapped[str] = mapped_column(Text, default="")
    avvisi: Mapped[str] = mapped_column(Text, default="")  # note di controllo (es. regime non RF19)
    creata: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    aggiornata: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    fattura: Mapped[Fattura | None] = relationship(back_populates="elettroniche")
    notifiche: Mapped[list["NotificaSdi"]] = relationship(
        back_populates="fattura_elettronica", cascade="all, delete-orphan", order_by="NotificaSdi.id")

    @property
    def etichetta_stato(self) -> str:
        return self.STATI.get(self.stato, self.stato)


class NotificaSdi(_DelForfettario, db.Model):
    """Ricevuta dello SDI: RC consegna, NS scarto, MC mancata consegna, NE esito PA, DT decorrenza, AT."""
    __tablename__ = "notifica_sdi"
    id: Mapped[int] = mapped_column(primary_key=True)
    fattura_elettronica_id: Mapped[int] = mapped_column(
        ForeignKey("fattura_elettronica.id", ondelete="CASCADE"), index=True)
    tipo: Mapped[str] = mapped_column(String(4))
    identificativo_sdi: Mapped[str] = mapped_column(String(20), default="")
    data_ora: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    descrizione: Mapped[str] = mapped_column(Text, default="")
    xml: Mapped[bytes | None] = mapped_column(LargeBinary)
    ricevuta: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    fattura_elettronica: Mapped[FatturaElettronica] = relationship(back_populates="notifiche")


# ======================================================================
# v1 — API
# ======================================================================
class ChiaveApi(db.Model):
    """Chiave per le API REST. Si conserva solo l'hash: il valore si vede una volta sola alla creazione."""
    __tablename__ = "chiave_api"
    id: Mapped[int] = mapped_column(primary_key=True)
    studio_id: Mapped[int] = mapped_column(ForeignKey("studio.id"), index=True)
    utente_id: Mapped[int] = mapped_column(ForeignKey("utente.id", ondelete="CASCADE"), index=True)
    forfettario_id: Mapped[int | None] = mapped_column(ForeignKey("forfettario.id", ondelete="CASCADE"))
    nome: Mapped[str] = mapped_column(String(100))
    prefisso: Mapped[str] = mapped_column(String(16))
    hash: Mapped[str] = mapped_column(String(64), unique=True)
    scrittura: Mapped[bool] = mapped_column(Boolean, default=False)
    attiva: Mapped[bool] = mapped_column(Boolean, default=True)
    creata: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    ultimo_uso: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    utente: Mapped[Utente] = relationship()
    forfettario: Mapped[Forfettario | None] = relationship()


# ======================================================================
# v2 — documenti e messaggi
# ======================================================================
class Documento(_DelForfettario, db.Model):
    __tablename__ = "documento"
    CATEGORIE = {"f24": "F24 e ricevute di pagamento", "dichiarazione": "Dichiarazioni",
                 "fatture": "Fatture e ricevute", "identita": "Documenti di identità",
                 "contratti": "Contratti", "altro": "Altro"}
    id: Mapped[int] = mapped_column(primary_key=True)
    nome: Mapped[str] = mapped_column(String(200))
    mime: Mapped[str] = mapped_column(String(100))
    dimensione: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    percorso: Mapped[str] = mapped_column(String(100))       # nome casuale dentro UPLOAD_DIR
    categoria: Mapped[str] = mapped_column(String(20), default="altro")
    anno: Mapped[int | None] = mapped_column(Integer)
    note: Mapped[str] = mapped_column(String(500), default="")
    caricato_da_id: Mapped[int | None] = mapped_column(ForeignKey("utente.id", ondelete="SET NULL"))
    caricato: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    visto_da_studio: Mapped[bool] = mapped_column(Boolean, default=False)

    caricato_da: Mapped[Utente | None] = relationship()


class Messaggio(_DelForfettario, db.Model):
    """Conversazione tra studio e cliente (un filo per forfettario)."""
    __tablename__ = "messaggio"
    id: Mapped[int] = mapped_column(primary_key=True)
    autore_id: Mapped[int | None] = mapped_column(ForeignKey("utente.id", ondelete="SET NULL"))
    dallo_studio: Mapped[bool] = mapped_column(Boolean)
    testo: Mapped[str] = mapped_column(Text)
    creato: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    letto: Mapped[bool] = mapped_column(Boolean, default=False)   # dal destinatario

    autore: Mapped[Utente | None] = relationship()
