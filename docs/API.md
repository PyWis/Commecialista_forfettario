# API REST v1 di Forfé

Le API servono a collegare Forfé ad altri gestionali, a un intermediario per lo SDI o a
automazioni dello studio. Sono pensate soprattutto per la **fatturazione elettronica**: emettere
fatture con XML FatturaPA già validato, importare fatture (XML, P7M, ZIP del cassetto fiscale),
inviarle allo SDI e registrare le ricevute.

- Base URL: `https://<dominio dello studio>/api/v1`
- Specifica completa OpenAPI 3.1: `GET /api/v1/openapi.json` (importabile in Postman, Insomnia, Swagger UI)
- Formato: JSON UTF-8. Gli importi sono **stringhe** con due decimali (`"1042.00"`), le date `AAAA-MM-GG`.

## Autenticazione

Ogni utente crea le proprie chiavi in **Account → Chiavi API**. La chiave si vede una sola volta;
nel database resta solo il suo hash SHA-256.

```
Authorization: Bearer forfe_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
```

| Chiave di | Vede | Note |
|---|---|---|
| titolare o collaboratore dello studio | tutti i clienti dello studio, oppure uno solo se scelto alla creazione | |
| cliente forfettario | solo i propri dati | |

Le chiavi **di sola lettura** ricevono `403 sola_lettura` sulle operazioni di scrittura.
Una chiave revocata, o di un utente disattivato, riceve `401`. Ogni operazione di scrittura
compare nel registro operazioni con il prefisso «API:».

## Errori

```json
{"errore": {"codice": "fattura_non_valida", "messaggio": "Manca la partita IVA del forfettario (anagrafica).",
            "dettagli": ["Manca la partita IVA del forfettario (anagrafica).", "Indirizzo del cliente incompleto ..."]}}
```

| HTTP | Codici |
|---|---|
| 400 | `json_non_valido`, `corpo_vuoto` |
| 401 | `non_autenticato`, `chiave_non_valida`, `firma_non_valida` |
| 403 | `sola_lettura` |
| 404 | `non_trovato` (anche per risorse di altri clienti: non se ne rivela l'esistenza) |
| 409 | `invio_non_riuscito` |
| 422 | `dati_non_validi`, `fattura_non_valida`, `notifica_non_valida` |

## Endpoint

| Metodo | Percorso | Descrizione |
|---|---|---|
| GET | `/me` | Chiave in uso, utente e ambito |
| GET | `/forfettari` | Clienti forfettari visibili |
| GET | `/forfettari/{fid}` | Anagrafica, gestione previdenziale, codici ATECO |
| GET / POST | `/forfettari/{fid}/committenti` | Clienti del forfettario (con codice destinatario, PEC, sede) |
| GET | `/forfettari/{fid}/fatture?anno=` | Fatture del gestionale |
| GET | `/forfettari/{fid}/fatture-elettroniche?direzione=&anno=&stato=` | Archivio fatture elettroniche |
| POST | `/forfettari/{fid}/fatture-elettroniche` | **Emette** fattura + XML (e la invia con `"invia": true`) |
| POST | `/forfettari/{fid}/fatture/{id}/fattura-elettronica` | Genera l'XML di una fattura già registrata (o lo rigenera dopo uno scarto) |
| GET | `/forfettari/{fid}/fatture-elettroniche/{id}` | Dettaglio con le ricevute SDI |
| GET | `/forfettari/{fid}/fatture-elettroniche/{id}/xml` | Scarica il file XML |
| POST | `/forfettari/{fid}/fatture-elettroniche/{id}/invia` | Trasmette allo SDI tramite l'intermediario |
| POST | `/forfettari/{fid}/fatture-elettroniche/{id}/notifiche` | Registra una ricevuta SDI (XML nel corpo o multipart) |
| POST | `/forfettari/{fid}/fatture-elettroniche/import?nome=` | Importa XML, P7M o ZIP (idempotente) |
| GET | `/forfettari/{fid}/scadenze?anno=` | Scadenzario F24 con importi pagati e residui |
| GET | `/forfettari/{fid}/riepilogo?anno=` | Soglia 85k/100k, reddito, contributi, imposta |
| POST | `/sdi/notifiche` | Webhook per l'intermediario (firma HMAC, vedi sotto) |

## Esempi

Emettere una fattura (rivalsa INPS e bollo secondo le impostazioni del cliente; numero = il successivo dell'anno):

```bash
curl -s https://gestionale.studiorossi.it/api/v1/forfettari/12/fatture-elettroniche \
  -H "Authorization: Bearer $FORFE_KEY" -H "Content-Type: application/json" \
  -d '{"committente_id": 34, "descrizione": "Consulenza informatica marzo", "compenso": "1000.00", "data": "2026-03-31"}'
```

Risposta `201` (estratto):

```json
{"id": 88, "stato": "generata", "nome_file": "ITRSSMRA80A01H501U_0000A.xml", "importo": "1042.00",
 "xml_url": "/api/v1/forfettari/12/fatture-elettroniche/88/xml",
 "fattura": {"numero": "14", "importo": "1042.00", "rivalsa": "40.00", "bollo": "2.00"}}
```

Importare lo ZIP scaricato dal cassetto fiscale:

```bash
curl -s "https://gestionale.studiorossi.it/api/v1/forfettari/12/fatture-elettroniche/import" \
  -H "Authorization: Bearer $FORFE_KEY" -F "file=@fatture_2026.zip"
```

Registrare una ricevuta di scarto:

```bash
curl -s https://gestionale.studiorossi.it/api/v1/forfettari/12/fatture-elettroniche/88/notifiche \
  -H "Authorization: Bearer $FORFE_KEY" -H "Content-Type: application/xml" --data-binary @IT..._NS_001.xml
```

## Regole applicate (uguali a quelle dell'interfaccia web)

- Regime fiscale **RF19**, IVA 0 con natura **N2.2** e riferimento normativo (L. 190/2014).
- **Bollo virtuale** da 2 € sopra 77,47 €; se addebitato al cliente compare come riga esclusa (N1).
- **Rivalsa INPS 4%** solo per la gestione separata.
- Codice destinatario `0000000` per privati o clienti con sola PEC, `XXXXXXX` per i clienti esteri.
- Ogni XML è validato sullo **schema XSD ufficiale FatturaPA 1.2.2** prima di essere salvato.
- Numero duplicato nello stesso anno, anno **chiuso** dallo studio o dati anagrafici mancanti → `422`
  con l'elenco di ciò che va corretto. Nessun dato parziale viene salvato.
- Una fattura già trasmessa non si modifica né si elimina: si corregge con una **nota di credito** (`TD04`).
- Dopo uno scarto (NS) l'XML si rigenera con un nuovo progressivo di invio e lo stesso numero di fattura.

## Invio allo SDI e webhook dell'intermediario

Con `SDI_PROVIDER=http` Forfé invia all'intermediario:

```
POST {SDI_HTTP_URL}
Authorization: Bearer {SDI_HTTP_TOKEN}
{"nome_file": "IT..._0000A.xml", "xml_base64": "..."}
```

e si aspetta una risposta JSON con `identificativo` (o `id`). Le ricevute vanno inoltrate a
`POST /api/v1/sdi/notifiche`, firmate con HMAC-SHA256 del corpo grezzo e il segreto `SDI_WEBHOOK_SECRET`:

```
X-Forfe-Firma: sha256=<hex>
Content-Type: application/json
{"xml_base64": "<ricevuta SDI in base64>"}
```

(oppure direttamente l'XML della ricevuta con `Content-Type: application/xml`). La fattura viene
trovata per nome file o identificativo SDI e il suo stato aggiornato: consegnata (RC), scartata (NS),
mancata consegna (MC), accettata/rifiutata dalla PA (NE), decorrenza termini (DT).

Esempio di firma in Python:

```python
import hashlib, hmac
firma = "sha256=" + hmac.new(SEGRETO.encode(), corpo, hashlib.sha256).hexdigest()
```

Se l'intermediario scelto ha un'API diversa, basta un piccolo adattatore in `app/fatturapa/sdi.py`
(una classe con il metodo `invia(nome_file, xml)`).
