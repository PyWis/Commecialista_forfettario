"""Specifica OpenAPI 3.1 delle API v1 (servita su /api/v1/openapi.json)."""
from flask import current_app


def _rif(nome):
    return {"$ref": f"#/components/schemas/{nome}"}


def _risposta(descrizione, schema=None, tipo="application/json"):
    r = {"description": descrizione}
    if schema is not None:
        r["content"] = {tipo: {"schema": schema}}
    return r


ERRORI = {
    "401": {"$ref": "#/components/responses/NonAutenticato"},
    "403": {"$ref": "#/components/responses/SolaLettura"},
    "404": {"$ref": "#/components/responses/NonTrovato"},
}
FID = {"name": "fid", "in": "path", "required": True, "schema": {"type": "integer"}, "description": "Id del forfettario"}
FEID = {"name": "fe_id", "in": "path", "required": True, "schema": {"type": "integer"},
        "description": "Id della fattura elettronica"}
ANNO = {"name": "anno", "in": "query", "schema": {"type": "integer"}, "description": "Anno (predefinito: corrente)"}
FILE = {"required": True, "content": {
    "application/xml": {"schema": {"type": "string"}},
    "application/pkcs7-mime": {"schema": {"type": "string", "format": "binary"}},
    "application/zip": {"schema": {"type": "string", "format": "binary"}},
    "multipart/form-data": {"schema": {"type": "object", "properties": {"file": {"type": "string", "format": "binary"}}}},
}}
IMPORTO = {"type": "string", "pattern": r"^-?\d+\.\d{2}$", "examples": ["1042.00"]}


def specifica() -> dict:
    base = current_app.config.get("BASE_URL") or ""
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "Forfé – API v1",
            "version": "1.0.0",
            "description": (
                "API dello studio per la gestione dei clienti in regime forfettario, con particolare attenzione "
                "alla fatturazione elettronica (FatturaPA 1.2.2): creazione di fatture con XML validato sullo "
                "schema ufficiale, importazione di XML/P7M/ZIP, invio allo SDI tramite intermediario e "
                "registrazione delle ricevute. Gli importi sono stringhe decimali con 2 cifre."),
        },
        "servers": [{"url": base + "/api/v1"}],
        "security": [{"chiave": []}],
        "paths": {
            "/me": {"get": {"summary": "Informazioni sulla chiave in uso", "tags": ["Generale"],
                            "responses": {"200": _risposta("Chiave", {"type": "object"}), **ERRORI}}},
            "/forfettari": {"get": {"summary": "Clienti forfettari visibili con la chiave", "tags": ["Generale"],
                                    "responses": {"200": _risposta("Elenco", _lista("Forfettario")), **ERRORI}}},
            "/forfettari/{fid}": {"get": {"summary": "Dettaglio forfettario", "tags": ["Generale"], "parameters": [FID],
                                          "responses": {"200": _risposta("Forfettario", _rif("Forfettario")), **ERRORI}}},
            "/forfettari/{fid}/committenti": {
                "get": {"summary": "Clienti del forfettario", "tags": ["Committenti"], "parameters": [FID],
                        "responses": {"200": _risposta("Elenco", _lista("Committente")), **ERRORI}},
                "post": {"summary": "Nuovo cliente del forfettario", "tags": ["Committenti"], "parameters": [FID],
                         "requestBody": {"required": True, "content": {"application/json": {
                             "schema": _rif("CommittenteNuovo")}}},
                         "responses": {"201": _risposta("Creato", _rif("Committente")),
                                       "422": {"$ref": "#/components/responses/DatiNonValidi"}, **ERRORI}}},
            "/forfettari/{fid}/fatture": {
                "get": {"summary": "Fatture del gestionale", "tags": ["Fatture"], "parameters": [FID, ANNO],
                        "responses": {"200": _risposta("Elenco", _lista("Fattura")), **ERRORI}}},
            "/forfettari/{fid}/fatture/{fa_id}/fattura-elettronica": {
                "post": {"summary": "Genera l'XML FatturaPA di una fattura esistente", "tags": ["Fatturazione elettronica"],
                         "description": "Rigenera il file se è ancora «generata» o è stato scartato dallo SDI.",
                         "parameters": [FID, {"name": "fa_id", "in": "path", "required": True,
                                              "schema": {"type": "integer"}}],
                         "responses": {"201": _risposta("Generata", _rif("FatturaElettronica")),
                                       "422": {"$ref": "#/components/responses/DatiNonValidi"}, **ERRORI}}},
            "/forfettari/{fid}/fatture-elettroniche": {
                "get": {"summary": "Archivio fatture elettroniche", "tags": ["Fatturazione elettronica"],
                        "parameters": [FID, ANNO,
                                       {"name": "direzione", "in": "query", "schema": {"enum": ["emessa", "ricevuta"]}},
                                       {"name": "stato", "in": "query", "schema": _rif("StatoFE")}],
                        "responses": {"200": _risposta("Elenco", _lista("FatturaElettronica")), **ERRORI}},
                "post": {"summary": "Emetti una fattura elettronica", "tags": ["Fatturazione elettronica"],
                         "description": (
                             "Crea la fattura nel gestionale (con attività, rivalsa INPS e bollo calcolati) e l'XML "
                             "FatturaPA RF19 validato con lo schema XSD ufficiale. Con `invia: true` la trasmette "
                             "subito allo SDI tramite l'intermediario configurato. Il numero, se omesso, è il "
                             "successivo dell'anno."),
                         "parameters": [FID],
                         "requestBody": {"required": True, "content": {"application/json": {
                             "schema": _rif("NuovaFatturaElettronica")}}},
                         "responses": {"201": _risposta("Creata", _rif("FatturaElettronica")),
                                       "422": {"$ref": "#/components/responses/DatiNonValidi"}, **ERRORI}}},
            "/forfettari/{fid}/fatture-elettroniche/import": {
                "post": {"summary": "Importa XML, P7M o ZIP", "tags": ["Fatturazione elettronica"],
                         "description": (
                             "Accetta fatture emesse e ricevute (anche lo ZIP scaricato dal cassetto fiscale). Le "
                             "emesse diventano fatture del gestionale; i file già presenti sono saltati "
                             "(idempotente). Nome del file nel parametro `nome` se si invia il corpo grezzo."),
                         "parameters": [FID, {"name": "nome", "in": "query", "schema": {"type": "string"}}],
                         "requestBody": FILE,
                         "responses": {"201": _risposta("Importate", _rif("EsitoImport")),
                                       "200": _risposta("Nessun nuovo documento", _rif("EsitoImport")), **ERRORI}}},
            "/forfettari/{fid}/fatture-elettroniche/{fe_id}": {
                "get": {"summary": "Dettaglio con notifiche SDI", "tags": ["Fatturazione elettronica"],
                        "parameters": [FID, FEID],
                        "responses": {"200": _risposta("Dettaglio", _rif("FatturaElettronica")), **ERRORI}}},
            "/forfettari/{fid}/fatture-elettroniche/{fe_id}/xml": {
                "get": {"summary": "Scarica il file XML", "tags": ["Fatturazione elettronica"],
                        "parameters": [FID, FEID],
                        "responses": {"200": _risposta("File XML", {"type": "string"}, "application/xml"), **ERRORI}}},
            "/forfettari/{fid}/fatture-elettroniche/{fe_id}/invia": {
                "post": {"summary": "Trasmetti allo SDI", "tags": ["Fatturazione elettronica"],
                         "parameters": [FID, FEID],
                         "responses": {"200": _risposta("Inviata", _rif("FatturaElettronica")),
                                       "409": _risposta("Invio non possibile", _rif("Errore")), **ERRORI}}},
            "/forfettari/{fid}/fatture-elettroniche/{fe_id}/notifiche": {
                "post": {"summary": "Registra una ricevuta SDI (RC, NS, MC, NE, DT, AT)",
                         "tags": ["Fatturazione elettronica"], "parameters": [FID, FEID], "requestBody": FILE,
                         "responses": {"200": _risposta("Stato aggiornato", _rif("FatturaElettronica")),
                                       "422": {"$ref": "#/components/responses/DatiNonValidi"}, **ERRORI}}},
            "/forfettari/{fid}/scadenze": {
                "get": {"summary": "Scadenzario F24 dell'anno", "tags": ["Fisco"], "parameters": [FID, ANNO],
                        "responses": {"200": _risposta("Scadenze", {"type": "object", "properties": {
                            "anno": {"type": "integer"}, "dati": {"type": "array", "items": _rif("Scadenza")}}}),
                            **ERRORI}}},
            "/forfettari/{fid}/riepilogo": {
                "get": {"summary": "Soglia, reddito, contributi e imposta stimati", "tags": ["Fisco"],
                        "parameters": [FID, ANNO],
                        "responses": {"200": _risposta("Riepilogo", {"type": "object"}), **ERRORI}}},
            "/sdi/notifiche": {
                "post": {"summary": "Webhook per le ricevute inoltrate dall'intermediario SDI", "tags": ["Webhook"],
                         "security": [],
                         "description": (
                             "Autenticato con firma HMAC-SHA256 del corpo grezzo, chiave SDI_WEBHOOK_SECRET, "
                             "nell'intestazione `X-Forfe-Firma: sha256=<hex>`. Corpo: XML della notifica, oppure "
                             "JSON `{\"xml_base64\": \"...\"}`. La fattura è trovata per nome file o identificativo SDI."),
                         "parameters": [{"name": "X-Forfe-Firma", "in": "header", "required": True,
                                         "schema": {"type": "string"}}],
                         "requestBody": {"required": True, "content": {
                             "application/xml": {"schema": {"type": "string"}},
                             "application/json": {"schema": {"type": "object", "properties": {
                                 "xml_base64": {"type": "string"}}}}}},
                         "responses": {"200": _risposta("Registrata", {"type": "object"}),
                                       "401": _risposta("Firma non valida", _rif("Errore")),
                                       "422": _risposta("Notifica non riconosciuta", _rif("Errore"))}}},
        },
        "components": {
            "securitySchemes": {"chiave": {"type": "http", "scheme": "bearer",
                                           "description": "Chiave API creata nella pagina «Chiavi API»."}},
            "responses": {
                "NonAutenticato": _risposta("Chiave mancante o non valida", _rif("Errore")),
                "SolaLettura": _risposta("Chiave senza permesso di scrittura", _rif("Errore")),
                "NonTrovato": _risposta("Risorsa inesistente o fuori dall'ambito della chiave", _rif("Errore")),
                "DatiNonValidi": _risposta("Dati non validi (dettagli nell'elenco)", _rif("Errore")),
            },
            "schemas": {
                "Errore": {"type": "object", "properties": {"errore": {"type": "object", "properties": {
                    "codice": {"type": "string"}, "messaggio": {"type": "string"},
                    "dettagli": {"type": "array", "items": {"type": "string"}}}}}},
                "Importo": IMPORTO,
                "Sede": {"type": "object", "properties": {k: {"type": ["string", "null"]} for k in
                                                          ("indirizzo", "cap", "comune", "provincia", "nazione")}},
                "Forfettario": {"type": "object", "properties": {
                    "id": {"type": "integer"}, "nome": {"type": "string"}, "codice_fiscale": {"type": ["string", "null"]},
                    "partita_iva": {"type": ["string", "null"]}, "attivo": {"type": "boolean"},
                    "aliquota": {"enum": [5, 15]}, "coefficiente": IMPORTO,
                    "gestione": {"enum": ["separata", "artigiani", "commercianti", "cassa", "nessuna"]},
                    "riduzione_35": {"type": "boolean"}, "sede": _rif("Sede"),
                    "codici_ateco": {"type": "array", "items": {"type": "object"}}}},
                "CommittenteNuovo": {"type": "object", "required": ["tipo"], "properties": {
                    "tipo": {"enum": ["it", "privato", "estero"]}, "azienda": {"type": "string"},
                    "piva": {"type": "string"}, "cf": {"type": "string"}, "nome": {"type": "string"},
                    "cognome": {"type": "string"}, "paese": {"type": "string"}, "id_estero": {"type": "string"},
                    "email": {"type": "string"}, "codice_destinatario": {"type": "string", "maxLength": 7},
                    "pec": {"type": "string"}, "sede": _rif("Sede")}},
                "Committente": {"allOf": [_rif("CommittenteNuovo"), {"type": "object", "properties": {
                    "id": {"type": "integer"}, "denominazione": {"type": "string"}}}]},
                "Fattura": {"type": "object", "properties": {
                    "id": {"type": "integer"}, "numero": {"type": "string"}, "data": {"type": "string", "format": "date"},
                    "tipo_documento": {"enum": ["TD01", "TD04", "TD06"]}, "importo": IMPORTO, "rivalsa": IMPORTO,
                    "bollo": IMPORTO, "incassato": IMPORTO, "residuo": IMPORTO,
                    "committente_id": {"type": "integer"}, "fattura_elettronica_id": {"type": ["integer", "null"]}}},
                "NuovaFatturaElettronica": {"type": "object", "required": ["committente_id", "descrizione", "compenso"],
                                            "properties": {
                    "committente_id": {"type": "integer"},
                    "descrizione": {"type": "string", "maxLength": 1000},
                    "compenso": {"type": "string", "description": "Compenso senza rivalsa né bollo", "examples": ["1000.00"]},
                    "data": {"type": "string", "format": "date", "description": "Predefinita: oggi"},
                    "numero": {"type": "string", "description": "Predefinito: successivo dell'anno"},
                    "tipo_documento": {"enum": ["TD01", "TD04", "TD06"], "default": "TD01"},
                    "attivita_id": {"type": "integer"},
                    "rivalsa_inps": {"type": "boolean", "description": "Predefinito: impostazione del cliente"},
                    "bollo_addebitato": {"type": "boolean", "description": "Predefinito: impostazione del cliente"},
                    "incassata_il": {"type": "string", "format": "date"},
                    "invia": {"type": "boolean", "default": False}}},
                "StatoFE": {"enum": ["generata", "inviata", "consegnata", "non_consegnata", "scartata", "accettata",
                                     "rifiutata", "decorrenza", "importata", "ricevuta"]},
                "FatturaElettronica": {"type": "object", "properties": {
                    "id": {"type": "integer"}, "direzione": {"enum": ["emessa", "ricevuta"]},
                    "tipo_documento": {"type": "string"}, "numero": {"type": "string"},
                    "data": {"type": "string", "format": "date"}, "controparte": {"type": "string"},
                    "importo": IMPORTO, "nome_file": {"type": "string"}, "stato": _rif("StatoFE"),
                    "stato_descrizione": {"type": "string"}, "identificativo_sdi": {"type": ["string", "null"]},
                    "fattura_id": {"type": ["integer", "null"]}, "xml_url": {"type": "string"},
                    "notifiche": {"type": "array", "items": {"type": "object"}}}},
                "EsitoImport": {"type": "object", "properties": {
                    "emesse": {"type": "integer"}, "ricevute": {"type": "integer"}, "duplicate": {"type": "integer"},
                    "collegate": {"type": "integer"}, "errori": {"type": "array", "items": {"type": "string"}},
                    "avvisi": {"type": "array", "items": {"type": "string"}},
                    "dati": {"type": "array", "items": _rif("FatturaElettronica")}}},
                "Scadenza": {"type": "object", "properties": {
                    "data": {"type": "string", "format": "date"}, "codice": {"type": "string"},
                    "anno_riferimento": {"type": "integer"}, "descrizione": {"type": "string"},
                    "tipo": {"enum": ["imposta", "contributi"]}, "importo": IMPORTO, "pagato": IMPORTO,
                    "residuo": IMPORTO, "chiave": {"type": "string"}}},
            },
        },
    }


def _lista(nome):
    return {"type": "object", "properties": {"dati": {"type": "array", "items": _rif(nome)}}}
