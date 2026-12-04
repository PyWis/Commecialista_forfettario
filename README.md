# Forfé — gestionale per commercialisti e clienti forfettari

Applicazione web (Python + Flask) che uno studio di commercialisti installa sul **proprio server dedicato**
per seguire i clienti in regime forfettario:

- **lo studio** (titolare e collaboratori) vede tutti i propri clienti in un portafoglio ordinato per
  rischio di superamento della soglia, gestisce anagrafiche e parametri fiscali, invita i clienti;
- **il cliente forfettario** accede solo ai propri dati: committenti, attività, fatture, incassi,
  andamento della soglia di 85.000 € e stima di tasse e contributi.

Deriva dall'app a file singolo `index.html` (ancora presente nel repository), di cui riprende la logica
fiscale e l'aspetto; i backup JSON di quell'app si importano direttamente.

## Funzionalità dell'MVP

| Area | Cosa c'è |
|---|---|
| Accesso | Login, verifica in due passaggi (TOTP) **obbligatoria per lo studio** e facoltativa per i clienti, inviti via email con link monouso, reset password, blocco dopo 5 tentativi, chiusura delle altre sessioni al cambio password |
| Ruoli | Titolare (gestisce utenti e registro), collaboratore, cliente |
| Isolamento dati | Ogni dato appartiene a un forfettario; tutte le pagine del cliente sono sotto `/f/<id>/` e l'autorizzazione avviene in un solo punto (`app/sicurezza.py`). Testato contro la manipolazione degli id negli URL |
| Studio | Portafoglio clienti con stato della soglia, proiezione a fine anno, crediti e fatture scadute; anagrafica e parametri fiscali; inviti e revoca degli accessi; gestione collaboratori; registro delle operazioni |
| Cliente | Dashboard soglia (incassato, ritmo annuo, fatture aperte, soglia ridotta nell'anno di apertura), andamento mensile, stima tasse; committenti con verifica di P.IVA e codice fiscale; attività con acconti e saldi; fatture con numerazione proposta; incassi |
| Dati | Esportazione JSON (stesso formato dell'app originale) e CSV; importazione dei backup v1 e v2 |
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
  models.py              Studio, Utente, Forfettario, Committente, Attivita, Fattura, Incasso, Registro
  fiscale.py             motore di calcolo PURO (soglia, proiezioni, tasse) — nessun accesso al DB
  servizi.py             letture e aggregazioni dal DB, poi calcolo con fiscale.py
  sicurezza.py           password, 2FA, link firmati, autorizzazione, registro operazioni
  viste_auth.py          accesso, inviti, reset, profilo
  viste_studio.py        area dello studio
  viste_forfettario.py   area del singolo cliente (/f/<id>/...)
  importa.py             import/export JSON compatibile con l'app originale, CSV
  moduli.py              form e validazioni
  cli.py                 flask crea-admin | test-email | dati-demo
migrations/              migrazioni Alembic
deploy/                  Docker, Caddy, script di backup/ripristino/aggiornamento
tests/                   test automatici
index.html               app originale nel browser (non usata dal server)
```

## Limiti noti e prossimi passi

- **Stima fiscale semplificata** (dichiarata anche nell'interfaccia): contributi dedotti nello stesso
  anno, nessun acconto/saldo, nessun minimale INPS per artigiani e commercianti, un solo coefficiente.
  Prossimo passo: motore per cliente con più codici ATECO, gestioni previdenziali e scadenzario F24.
- Import delle **fatture elettroniche XML (FatturaPA)**.
- Avvisi automatici via email allo studio (soglia, fatture scadute).
- Limitazione della frequenza delle richieste di reset password (oggi c'è solo il blocco del login).
- Il segreto TOTP è salvato in chiaro nel database (protetto da cifratura del disco e backup cifrati);
  valutare la cifratura applicativa.
- Documenti e messaggi tra studio e cliente, chiusura dei periodi dopo la dichiarazione.
