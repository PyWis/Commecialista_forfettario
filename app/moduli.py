"""Form web (Flask-WTF: protezione CSRF inclusa)."""
import re
from decimal import Decimal

from flask_wtf import FlaskForm
from flask_wtf.file import FileField
from wtforms import (BooleanField, DateField, HiddenField, IntegerField, PasswordField, SelectField,
                     StringField, TextAreaField)
from wtforms.validators import DataRequired, InputRequired, Length, NumberRange, Optional, ValidationError

from .models import Ruolo
from .utils import parse_importo
from .validazioni import cf_o_piva_valido, cf_valido, email_valida, iban_valido, piva_valida


class ImportoField(StringField):
    """Importo in euro: accetta virgola o punto decimale; il valore Python è Decimal o None."""

    def process_formdata(self, valuelist):
        self.raw = valuelist[0] if valuelist else ""
        self.data = parse_importo(self.raw)

    def _value(self):
        if self.raw_data:
            return self.raw_data[0]
        return "" if self.data is None else f"{self.data:.2f}".replace(".", ",")


def _importo_valido(minimo=Decimal("0"), escludi_zero=False):
    def check(form, field):
        if field.data is None:
            raise ValidationError("Inserisci un importo valido.")
        if field.data < minimo or (escludi_zero and field.data <= 0):
            raise ValidationError("Inserisci un importo maggiore di zero." if escludi_zero else "Importo non valido.")
        if field.data >= Decimal("10000000000"):
            raise ValidationError("Importo troppo grande.")
    return check


def _email_opzionale(form, field):
    field.data = (field.data or "").strip().lower()
    if field.data and not email_valida(field.data):
        raise ValidationError("L'indirizzo email non è valido.")


def _email_obbligatoria(form, field):
    field.data = (field.data or "").strip().lower()
    if not email_valida(field.data):
        raise ValidationError("Inserisci un indirizzo email valido.")


# ---------------- Accesso ----------------
class LoginForm(FlaskForm):
    email = StringField("Email", validators=[DataRequired(), Length(max=254)])
    password = PasswordField("Password", validators=[DataRequired(), Length(max=200)])


class CodiceForm(FlaskForm):
    codice = StringField("Codice a 6 cifre", validators=[DataRequired(), Length(min=6, max=7)])


class PasswordNuovaForm(FlaskForm):
    password = PasswordField("Nuova password", validators=[DataRequired()])
    conferma = PasswordField("Ripeti la password", validators=[DataRequired()])

    def validate_conferma(self, field):
        if field.data != self.password.data:
            raise ValidationError("Le due password non coincidono.")


class CambioPasswordForm(PasswordNuovaForm):
    attuale = PasswordField("Password attuale", validators=[DataRequired()])


class PasswordDimenticataForm(FlaskForm):
    email = StringField("Email", validators=[_email_obbligatoria])


# ---------------- Studio ----------------
class ForfettarioForm(FlaskForm):
    nome = StringField("Nome e cognome / denominazione", validators=[DataRequired(), Length(max=200)])
    codice_fiscale = StringField("Codice fiscale", validators=[Optional(), Length(max=16)])
    partita_iva = StringField("Partita IVA", validators=[Optional(), Length(max=11)])
    email = StringField("Email del cliente", validators=[_email_opzionale])
    inizio_attivita = DateField("Data di apertura della partita IVA", validators=[Optional()])
    aliquota = SelectField("Imposta sostitutiva", choices=[("15", "15%"), ("5", "5% (primi 5 anni, se spetta)")],
                           default="15")
    coefficiente = ImportoField("Coefficiente di redditività (%)", default=Decimal("78"))
    inps = ImportoField("Aliquota contributiva (%)", default=Decimal("26.07"))
    giorni_pagamento = IntegerField("Termine di pagamento delle fatture (giorni)", default=30,
                                    validators=[InputRequired(), NumberRange(0, 365)])
    gestione = SelectField("Previdenza", choices=[
        ("separata", "INPS gestione separata"), ("artigiani", "INPS artigiani"),
        ("commercianti", "INPS commercianti"), ("cassa", "Cassa professionale"), ("nessuna", "Nessuna / già coperto")],
        default="separata")
    riduzione_35 = BooleanField("Riduzione contributiva del 35% (artigiani e commercianti)")
    indirizzo = StringField("Indirizzo della sede", validators=[Optional(), Length(max=200)])
    cap = StringField("CAP", validators=[Optional(), Length(max=5)])
    comune = StringField("Comune", validators=[Optional(), Length(max=100)])
    provincia = StringField("Provincia (sigla)", validators=[Optional(), Length(max=2)])
    iban = StringField("IBAN per i pagamenti (facoltativo)", validators=[Optional(), Length(max=34)])
    rivalsa_inps = BooleanField("Addebita la rivalsa INPS 4% in fattura (solo gestione separata)")
    bollo_addebitato = BooleanField("Addebita al cliente i 2 € di bollo", default=True)
    note = TextAreaField("Note interne dello studio", validators=[Optional(), Length(max=5000)])
    attivo = BooleanField("Cliente attivo", default=True)

    def validate_provincia(self, field):
        field.data = (field.data or "").strip().upper()
        if field.data and not re.fullmatch(r"[A-Z]{2}", field.data):
            raise ValidationError("Usa la sigla di 2 lettere.")

    def validate_cap(self, field):
        field.data = (field.data or "").strip()
        if field.data and not re.fullmatch(r"\d{5}", field.data):
            raise ValidationError("Il CAP ha 5 cifre.")

    def validate_iban(self, field):
        field.data = (field.data or "").replace(" ", "").upper()
        if field.data and not iban_valido(field.data):
            raise ValidationError("L'IBAN non è valido.")

    def validate_rivalsa_inps(self, field):
        if field.data and self.gestione.data != "separata":
            raise ValidationError("La rivalsa INPS 4% è ammessa solo per la gestione separata.")

    def validate_codice_fiscale(self, field):
        field.data = (field.data or "").strip().upper()
        if field.data and not cf_o_piva_valido(field.data):
            raise ValidationError("Il codice fiscale non è valido.")

    def validate_partita_iva(self, field):
        field.data = (field.data or "").replace(" ", "")
        if field.data and not piva_valida(field.data):
            raise ValidationError("La partita IVA non è valida.")

    def validate_coefficiente(self, field):
        if field.data is None or not (0 < field.data <= 100):
            raise ValidationError("Il coefficiente deve essere tra 1 e 100.")

    def validate_inps(self, field):
        if field.data is None or not (0 <= field.data <= 60):
            raise ValidationError("L'aliquota contributiva deve essere tra 0 e 60.")


class ParametriFiscaliForm(FlaskForm):
    inizio_attivita = ForfettarioForm.inizio_attivita
    aliquota = ForfettarioForm.aliquota
    coefficiente = ForfettarioForm.coefficiente
    inps = ForfettarioForm.inps
    giorni_pagamento = ForfettarioForm.giorni_pagamento
    gestione = ForfettarioForm.gestione
    riduzione_35 = ForfettarioForm.riduzione_35
    validate_coefficiente = ForfettarioForm.validate_coefficiente
    validate_inps = ForfettarioForm.validate_inps


class InvitoClienteForm(FlaskForm):
    email = StringField("Email per l'accesso", validators=[_email_obbligatoria])


class InvitoStudioForm(FlaskForm):
    nome = StringField("Nome e cognome", validators=[DataRequired(), Length(max=200)])
    email = StringField("Email", validators=[_email_obbligatoria])
    ruolo = SelectField("Ruolo", choices=[(Ruolo.STUDIO_STAFF, Ruolo.ETICHETTE[Ruolo.STUDIO_STAFF]),
                                          (Ruolo.STUDIO_ADMIN, Ruolo.ETICHETTE[Ruolo.STUDIO_ADMIN])])


class VuotoForm(FlaskForm):
    """Solo token CSRF: per pulsanti di azione (elimina, disattiva...)."""


# ---------------- Dati del forfettario ----------------
class CommittenteForm(FlaskForm):
    tipo = SelectField("Tipo di cliente", choices=[("it", "Azienda o professionista italiano"),
                                                   ("privato", "Privato"), ("estero", "Cliente estero")])
    azienda = StringField("Ragione sociale", validators=[Length(max=200)])
    piva = StringField("Partita IVA", validators=[Length(max=11)])
    cf = StringField("Codice fiscale", validators=[Length(max=16)])
    paese = StringField("Paese", validators=[Length(max=100)])
    id_estero = StringField("Codice IVA estero", validators=[Length(max=50)])
    nome = StringField("Nome", validators=[Length(max=100)])
    cognome = StringField("Cognome", validators=[Length(max=100)])
    email = StringField("Email (facoltativa)", validators=[_email_opzionale])
    # Dati per la fattura elettronica
    indirizzo = StringField("Indirizzo", validators=[Length(max=200)])
    cap = StringField("CAP", validators=[Length(max=10)])
    comune = StringField("Comune", validators=[Length(max=100)])
    provincia = StringField("Provincia (sigla)", validators=[Length(max=2)])
    nazione = StringField("Nazione (codice ISO, es. IT, DE)", default="IT", validators=[Length(max=2)])
    codice_destinatario = StringField("Codice destinatario SDI", validators=[Length(max=7)])
    pec = StringField("PEC (se non ha codice destinatario)", validators=[_email_opzionale])

    def validate(self, extra_validators=None):
        if not super().validate(extra_validators):
            return False
        for f in (self.azienda, self.paese, self.id_estero, self.nome, self.cognome, self.indirizzo, self.cap,
                  self.comune, self.pec):
            f.data = (f.data or "").strip()
        for f in (self.provincia, self.nazione, self.codice_destinatario):
            f.data = (f.data or "").strip().upper()
        if not self.nazione.data:
            self.nazione.data = "IT" if self.tipo.data != "estero" else ""
        self.piva.data = (self.piva.data or "").replace(" ", "")
        self.cf.data = (self.cf.data or "").strip().upper()
        t = self.tipo.data
        err = None
        campo = None
        if t != "privato" and not self.azienda.data:
            campo, err = self.azienda, "Inserisci la ragione sociale."
        elif t == "it" and not piva_valida(self.piva.data):
            campo, err = self.piva, ("La partita IVA deve contenere 11 cifre." if len(self.piva.data) != 11
                                     else "La partita IVA non è valida: controlla di averla scritta correttamente.")
        elif t == "privato" and (not self.nome.data or not self.cognome.data):
            campo, err = self.nome, "Inserisci nome e cognome."
        elif t == "privato" and not self.cf.data:
            campo, err = self.cf, "Inserisci il codice fiscale."
        elif self.cf.data and not (cf_valido(self.cf.data) or (t == "it" and piva_valida(self.cf.data))):
            campo, err = self.cf, "Il codice fiscale non è valido: controlla di averlo scritto correttamente."
        elif t == "estero" and not self.paese.data:
            campo, err = self.paese, "Inserisci il paese del cliente."
        elif self.codice_destinatario.data and not re.fullmatch(r"[A-Z0-9]{6,7}", self.codice_destinatario.data):
            campo, err = self.codice_destinatario, "Il codice destinatario ha 7 caratteri (6 per la PA)."
        elif self.nazione.data and not re.fullmatch(r"[A-Z]{2}", self.nazione.data):
            campo, err = self.nazione, "Usa il codice ISO di 2 lettere (es. IT, DE, FR)."
        elif t == "estero" and self.nazione.data == "IT":
            campo, err = self.nazione, "Per un cliente estero indica la nazione estera."
        if err:
            campo.errors = list(campo.errors) + [err]
            return False
        return True


class AttivitaForm(FlaskForm):
    nome = StringField("Nome attività", validators=[DataRequired(message="Inserisci il nome dell'attività."),
                                                    Length(max=200)])
    committente_id = SelectField("Cliente", coerce=int, validators=[InputRequired(message="Scegli il cliente.")])
    completamento = IntegerField("Completamento (%)", default=0, validators=[InputRequired(), NumberRange(0, 100)])
    importo = ImportoField("Importo concordato (€)", validators=[_importo_valido()])
    ateco_id = SelectField("Codice ATECO (coefficiente)", coerce=int, default=0, validators=[Optional()])
    chiusa = BooleanField("Attività chiusa")


class FatturaForm(FlaskForm):
    numero = StringField("Numero", validators=[Optional(), Length(max=30)])
    data = DateField("Data fattura", validators=[InputRequired(message="Inserisci la data della fattura.")])
    importo = ImportoField("Importo (€)", validators=[_importo_valido(escludi_zero=True)])


class NuovaFatturaForm(FatturaForm):
    incassata = BooleanField("È già stata pagata")
    data_incasso = DateField("Data dell'incasso", validators=[Optional()])
    chiudi = BooleanField("Chiudi l'attività se questa fattura salda l'importo", default=True)

    def validate_data_incasso(self, field):
        if self.incassata.data and not field.data:
            raise ValidationError("Inserisci la data dell'incasso.")


class IncassoForm(FlaskForm):
    data = DateField("Data incasso", validators=[InputRequired(message="Inserisci la data dell'incasso.")])
    importo = ImportoField("Importo (€)", validators=[_importo_valido(escludi_zero=True)])


class ImportaForm(FlaskForm):
    file = FileField("File di backup (.json) esportato da Forfé")
    applica_parametri = BooleanField("Applica anche i parametri fiscali contenuti nel file")
    conferma = HiddenField(default="1")


# ======================================================================
# v1 — fatturazione elettronica, fisco, API
# ======================================================================
TIPI_DOCUMENTO = [("TD01", "Fattura"), ("TD06", "Parcella"), ("TD04", "Nota di credito")]


class FatturaElettronicaForm(FlaskForm):
    committente_id = SelectField("Cliente", coerce=int, validators=[InputRequired(message="Scegli il cliente.")])
    tipo_documento = SelectField("Tipo di documento", choices=TIPI_DOCUMENTO, default="TD01")
    descrizione = TextAreaField("Descrizione della prestazione",
                                validators=[DataRequired(message="Descrivi la prestazione."), Length(max=1000)])
    compenso = ImportoField("Compenso (€, senza rivalsa e bollo)", validators=[_importo_valido(escludi_zero=True)])
    data = DateField("Data", validators=[InputRequired(message="Inserisci la data.")])
    numero = StringField("Numero (vuoto = il successivo)", validators=[Optional(), Length(max=30)])
    attivita_id = SelectField("Attività collegata", coerce=int, default=0, validators=[Optional()])
    rivalsa_inps = BooleanField("Rivalsa INPS 4%")
    bollo_addebitato = BooleanField("Addebita i 2 € di bollo al cliente")
    incassata = BooleanField("È già stata pagata")
    data_incasso = DateField("Data dell'incasso", validators=[Optional()])
    invia = BooleanField("Invia subito allo SDI")

    def validate_data_incasso(self, field):
        if self.incassata.data and not field.data:
            raise ValidationError("Inserisci la data dell'incasso.")
        if self.incassata.data and self.data.data and field.data < self.data.data:
            raise ValidationError("L'incasso non può essere precedente alla fattura.")


class FileFEForm(FlaskForm):
    file = FileField("File XML, P7M o ZIP (anche dal cassetto fiscale)", render_kw={"multiple": True,
                     "accept": ".xml,.p7m,.zip"})


class NotificaForm(FlaskForm):
    file = FileField("Ricevuta SDI (XML)", render_kw={"accept": ".xml"})


class AtecoForm(FlaskForm):
    codice = StringField("Codice ATECO", validators=[DataRequired(), Length(max=8)])
    descrizione = StringField("Descrizione", validators=[Optional(), Length(max=200)])
    coefficiente = ImportoField("Coefficiente di redditività (%)")
    principale = BooleanField("Attività principale")

    def validate_codice(self, field):
        field.data = (field.data or "").strip()
        if not re.fullmatch(r"\d{2}(\.\d{1,2}(\.\d{1,2})?)?", field.data):
            raise ValidationError("Formato atteso: 62.01.00")

    def validate_coefficiente(self, field):
        if field.data is None or not (0 < field.data <= 100):
            raise ValidationError("Il coefficiente deve essere tra 1 e 100.")


class VersamentoForm(FlaskForm):
    data = DateField("Data del versamento", validators=[InputRequired()])
    codice = StringField("Codice tributo o causale", validators=[DataRequired(), Length(max=10)])
    anno_riferimento = IntegerField("Anno di riferimento", validators=[InputRequired(), NumberRange(2000, 2100)])
    importo = ImportoField("Importo (€)", validators=[_importo_valido(escludi_zero=True)])
    descrizione = StringField("Descrizione", validators=[Optional(), Length(max=200)])
    chiave = HiddenField()

    def validate_codice(self, field):
        field.data = (field.data or "").strip().upper()


class DatiAnnoForm(FlaskForm):
    imposta_dichiarata = ImportoField("Imposta sostitutiva dovuta (da dichiarazione, quadro LM)")
    contributi_dichiarati = ImportoField("Contributi variabili dovuti (da dichiarazione, quadro RR)")
    note = TextAreaField("Note", validators=[Optional(), Length(max=2000)])


class ChiaveApiForm(FlaskForm):
    nome = StringField("Nome (a cosa serve)", validators=[DataRequired(), Length(max=100)])
    forfettario_id = SelectField("Ambito", coerce=int, default=0)
    scrittura = BooleanField("Consenti la scrittura (emissione fatture, import, invio)")


# ======================================================================
# v2 — documenti, messaggi, marchio, licenza
# ======================================================================
class DocumentoForm(FlaskForm):
    file = FileField("File (PDF, immagini, XML, ZIP, documenti Office)")
    categoria = SelectField("Categoria", choices=[("f24", "F24 e ricevute di pagamento"), ("dichiarazione", "Dichiarazioni"),
                                                  ("fatture", "Fatture e ricevute"), ("identita", "Documenti di identità"),
                                                  ("contratti", "Contratti"), ("altro", "Altro")], default="altro")
    anno = IntegerField("Anno di riferimento", validators=[Optional(), NumberRange(2000, 2100)])
    note = StringField("Note", validators=[Optional(), Length(max=500)])


class MessaggioForm(FlaskForm):
    testo = TextAreaField("Messaggio", validators=[DataRequired(message="Scrivi il messaggio."), Length(max=5000)])


class MarchioForm(FlaskForm):
    nome = StringField("Nome dello studio", validators=[DataRequired(), Length(max=200)])
    colore = StringField("Colore principale", default="#0f5c5a", validators=[Optional(), Length(max=7)])
    logo = FileField("Logo (PNG o JPEG, max 300 KB)")
    rimuovi_logo = BooleanField("Rimuovi il logo")
    email_contatto = StringField("Email di contatto", validators=[_email_opzionale])
    telefono = StringField("Telefono", validators=[Optional(), Length(max=40)])
    testo_footer = StringField("Testo a piè di pagina", validators=[Optional(), Length(max=300)])

    def validate_colore(self, field):
        field.data = (field.data or "").strip().lower()
        if field.data and not re.fullmatch(r"#[0-9a-f]{6}", field.data):
            raise ValidationError("Colore nel formato #rrggbb.")


class LicenzaForm(FlaskForm):
    licenza = TextAreaField("Codice di licenza", validators=[DataRequired(), Length(max=4000)])
