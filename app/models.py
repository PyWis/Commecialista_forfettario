"""Modello dati.

Gerarchia:  Studio ─< Utente
            Studio ─< Forfettario ─< Committente / Attivita ─< Fattura ─< Incasso

Ogni tabella sotto Forfettario porta `forfettario_id` (anche se ricavabile dal padre):
così ogni query può essere filtrata con una sola condizione e l'isolamento dei dati
tra clienti dello studio è verificabile in un punto solo (vedi sicurezza.py).
"""
from datetime import date, datetime
from decimal import Decimal

from flask_login import UserMixin
from sqlalchemy import (Boolean, CheckConstraint, Date, DateTime, ForeignKey, Integer,
                        Numeric, String, Text, func)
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
    soglia: Mapped[Decimal] = mapped_column(Money, default=Decimal("85000"))
    soglia_uscita: Mapped[Decimal] = mapped_column(Money, default=Decimal("100000"))
    note: Mapped[str | None] = mapped_column(Text)
    attivo: Mapped[bool] = mapped_column(Boolean, default=True)
    creato: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    utenti: Mapped[list[Utente]] = relationship(back_populates="forfettario")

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
    nome: Mapped[str] = mapped_column(String(200))
    importo: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    completamento: Mapped[int] = mapped_column(Integer, default=0)
    chiusa: Mapped[bool] = mapped_column(Boolean, default=False)
    creata: Mapped[date | None] = mapped_column(Date)

    committente: Mapped[Committente] = relationship(back_populates="attivita")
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

    attivita: Mapped[Attivita] = relationship(back_populates="fatture")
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
