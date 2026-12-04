# Forfé — gestionale per commercialisti e clienti forfettari

Applicazione web (Python + Flask) che uno studio di commercialisti installa sul **proprio server dedicato**
per seguire i clienti in regime forfettario:

- **lo studio** (titolare e collaboratori) vede tutti i propri clienti in un portafoglio ordinato per
  rischio di superamento della soglia, gestisce anagrafiche e parametri fiscali, invita i clienti;
- **il cliente forfettario** accede solo ai propri dati: committenti, attività, fatture, incassi,
  andamento della soglia di 85.000 € e stima di tasse e contributi.

Deriva dall'app a file singolo `index.html` (ancora presente nel repository), di cui riprende la logica
fiscale e l'aspetto; i backup JSON di quell'app si importano direttamente.

## Funzionalità

| Area | Cosa c'è |
|---|---|
| Accesso | Login, verifica in due passaggi (TOTP) **obbligatoria per lo studio** e facoltativa per i clienti, inviti via email con link monouso, reset password, blocco dopo 5 tentativi, chiusura delle altre sessioni al cambio password |
| Ruoli | Titolare (gestisce utenti e registro), collaboratore, cliente |
| Isolamento dati | Ogni dato appartiene a un forfettario; tutte le pagine del cliente sono sotto `/f/<id>/` e l'autorizzazione avviene in un solo punto (`app/sicurezza.py`). Testato contro la manipolazione degli id negli URL |
| Studio | Portafoglio clienti con stato della soglia, proiezione a fine anno, crediti e fatture scadute; anagrafica e parametri fiscali; inviti e revoca degli accessi; gestione collaboratori; registro delle operazioni |
| Cliente | Dashboard soglia (incassato, ritmo annuo, fatture aperte, soglia ridotta nell'anno di apertura), andamento mensile, stima tasse; committenti con verifica di P.IVA e codice fiscale; attività con acconti e saldi; fatture con numerazione proposta; incassi |
| Dati | Esportazione JSON (stesso formato dell'app originale) e CSV; importazione dei backup v1 e v2 |
| **Fatturazione elettronica** (v1) | Emissione con XML FatturaPA 1.2.2 per il regime forfettario (RF19, N2.2, bollo virtuale, rivalsa INPS 4%), **validato sullo schema XSD ufficiale**; note di credito; import di XML, P7M e ZIP del cassetto fiscale (emesse e ricevute, senza duplicati); invio manuale o tramite intermediario; ricevute SDI (RC, NS, MC, NE, DT) e rigenerazione dopo scarto; archivio ZIP per anno |
| **API REST** (v1) | Chiavi API per utente (solo hash salvato, sola lettura o scrittura, ambito studio o singolo cliente); endpoint per fatture elettroniche, committenti, scadenze e riepilogo; webhook firmato HMAC per l'intermediario SDI; specifica OpenAPI 3.1. Vedi **[docs/API.md](docs/API.md)** |
| **Motore fiscale e F24** (v1) | Più codici ATECO con coefficienti diversi; INPS gestione separata, artigiani e commercianti (minimale, eccedenza, riduzione 35%), cassa professionale; contributi deducibili per cassa; acconti con metodo storico; scadenzario F24 con codici tributo, slittamento per festivi e «segna pagata»; importi dichiarati che prevalgono sulle stime |
| **Avvisi** (v1) | Nel portafoglio e per email ogni mattina (`flask invia-avvisi`): soglia, F24 in scadenza o scaduti, fatture scadute, FE scartate o non trasmesse in tempo, fine dell'aliquota 5%, messaggi e documenti nuovi |
| **Documenti e messaggi** (v2) | Archivio documenti per cliente (formati controllati anche nel contenuto, nomi casuali su disco); conversazione studio–cliente con notifica email e indicatore dei non letti |
| **Chiusura dei periodi** (v2) | Lo studio chiude un anno dopo la dichiarazione: fatture, incassi, versamenti e import di quell'anno diventano non modificabili (web e API) finché non viene riaperto; tutto tracciato nel registro |
| **Quadro LM** (v2) | Prospetto stampabile e CSV con reddito per attività, contributi dedotti, imposta e acconti |
| **Licenza e marchio** (v2) | Licenza firmata Ed25519 che limita solo l'aggiunta di clienti (mai l'accesso ai dati); nome, logo, colore e contatti dello studio in tutte le pagine |
| Sicurezza | Password con Argon2, CSRF, cookie `Secure`/`HttpOnly`, Content-Security-Policy, link costruiti da `BASE_URL`, avvio rifiutato con segreti di esempio, CSV protetti dalla formula injection |

## Avvio in locale (sviluppo)

```bash
python3 -m venv .venv && . .venv/bin/activate
```

```bash
pip install -r requirements-dev.txt
```

```bash
export FLASK_APP=wsgi:app FLASK_DEBUG=1
```

Senza `DATABASE_URL` in modalità debug si usa SQLite (`forfe-dev.db`). Per creare le tabelle, un
amministratore e qualche cliente di esempio:

```bash
flask db upgrade && flask crea-admin --email tu@esempio.it --nome "Mario Rossi" && flask dati-demo
```

```bash
flask run
```

Aprite il link stampato da `crea-admin` per scegliere la password; al primo accesso viene chiesta la
configurazione della verifica in due passaggi. Senza `MAIL_SERVER` le email (inviti, reset) vengono
scritte nel log del server.

## Test

```bash
pytest -q
```

I test usano SQLite. Per eseguirli su PostgreSQL, come in produzione:

```bash
TEST_DATABASE_URL=postgresql+psycopg://utente@localhost/forfe_test pytest -q
```

Il file `tests/test_accesso.py` verifica l'isolamento dei dati tra clienti: deve restare sempre verde.

## Modifiche al database

Ogni modifica a `app/models.py` richiede una migrazione:

```bash
flask db migrate -m "descrizione della modifica"
```

Controllate il file generato in `migrations/versions/`, poi:

```bash
flask db upgrade
```

## Pubblicazione

Installazione dedicata per studio con Docker Compose (PostgreSQL + gunicorn + Caddy con HTTPS
automatico): vedi **[docs/DEPLOY.md](docs/DEPLOY.md)** e la cartella `deploy/`.

## Struttura

```
app/
  __init__.py            factory Flask, intestazioni di sicurezza, /healthz, pagine di errore
  config.py              configurazione da variabili d'ambiente e controlli di produzione
  models.py              modelli dati (studio, utenti, forfettari, fatture, FE, F24, documenti, messaggi...)
  fiscale.py             motore di calcolo PURO (soglia, proiezioni, tasse) — nessun accesso al DB
  servizi.py             letture e aggregazioni dal DB, poi calcolo con fiscale.py
  sicurezza.py           password, 2FA, link firmati, autorizzazione, registro operazioni
  viste_auth.py          accesso, inviti, reset, profilo
  viste_studio.py        area dello studio
  viste_forfettario.py   area del singolo cliente (/f/<id>/...)
  importa.py             import/export JSON compatibile con l'app originale, CSV
  moduli.py              form e validazioni
  fisco.py               motore fiscale completo e scadenzario F24 (funzioni pure)
  fatturapa/             FatturaPA: generazione, schema XSD, lettura XML/P7M/ZIP, notifiche SDI, invio
  servizi_fe.py          fatturazione elettronica sui dati del gestionale (usato da web e API)
  api.py, api_spec.py    API REST v1 e specifica OpenAPI
  viste_fe.py            pagine delle fatture elettroniche
  viste_fisco.py         fisco, scadenzario F24, ATECO, chiusura anni, quadro LM
  viste_v2.py            documenti e messaggi
  avvisi.py              avvisi del portafoglio e promemoria email
  licenza.py             verifica ed emissione delle licenze
  cli.py                 flask crea-admin | test-email | dati-demo | invia-avvisi | licenza-chiavi | licenza-emetti
migrations/              migrazioni Alembic
deploy/                  Docker, Caddy, script di backup/ripristino/aggiornamento
tests/                   test automatici
index.html               app originale nel browser (non usata dal server)
```

## Limiti noti e prossimi passi

- Il motore fiscale non gestisce proroghe annuali dei versamenti, rateizzazioni, compensazioni,
  perdite pregresse e il massimale contributivo; le tabelle INPS vanno aggiornate ogni anno in
  `app/fisco.py` (per gli anni mancanti si usano i valori più vicini e l'interfaccia lo segnala).
- Il prospetto del quadro LM è di supporto: la numerazione dei righi va verificata sul modello dell'anno.
- L'invio automatico allo SDI richiede un intermediario: è incluso un adattatore HTTP generico,
  per un fornitore specifico può servire un piccolo adattatore dedicato.
- Limitazione della frequenza delle richieste di reset password e delle chiamate API (oggi c'è solo
  il blocco del login): conviene aggiungerla nel reverse proxy.
- Il segreto TOTP è salvato in chiaro nel database (protetto da cifratura del disco e backup cifrati);
  valutare la cifratura applicativa.
