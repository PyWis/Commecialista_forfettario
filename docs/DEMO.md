# Demo pubblica

La demo è un'installazione con **dati fittizi** e `DEMO=1`. **Non attivare mai `DEMO=1` su un'installazione
con dati reali**: gli accessi demo hanno una password pubblica.

Con `DEMO=1`:

- la pagina di accesso mostra le credenziali demo: `studio@example.com` (studio) e `cliente@example.com`
  (cliente). La password è `DEMO_PASSWORD`, predefinita `ForfeDemo-2026`;
- lo studio entra senza configurare la verifica in due passaggi;
- non si possono cambiare la password né la 2FA, invitare utenti, revocare accessi o installare licenze;
- lo SDI è simulato (`SDI_PROVIDER=simulato`): nessuna fattura viene trasmessa;
- ci sono due comandi in più: `flask demo-prepara`, che crea o ripristina gli accessi demo, e
  `flask demo-azzera --si`, che svuota database e file.

## Pubblicazione su una VPS Hostinger con Docker Manager

Il Docker Manager di Hostinger non costruisce immagini, quindi la demo usa solo immagini ufficiali.
Il file `deploy/demo/crea_compose.py` genera un compose con quattro servizi:

| Servizio | Ruolo |
|---|---|
| `segreti` | Al primo avvio genera la chiave dell'app e la password del database. |
| `db` | PostgreSQL |
| `app` | L'applicazione su `python:3.12-slim`. Al primo avvio scarica da GitHub il commit indicato e installa le dipendenze nel volume `codice`, in 1-2 minuti. |
| `reset` | Alle 03:30 azzera tutto e ricrea dati e accessi demo. |

```bash
python deploy/demo/crea_compose.py --dominio demo.esempio.it \
  --rete-proxy endurance2027_default --commit "$(git rev-parse HEAD)" > demo.yml
```

L'app non pubblica porte: entra nella rete Docker del reverse proxy già presente sulla VPS
(`--rete-proxy`) con l'alias `forfe-demo-app`. In quel proxy si aggiunge un blocco come questo:

```
demo.esempio.it {
	encode zstd gzip
	request_body {
		max_size 25MB
	}
	reverse_proxy forfe-demo-app:8000
}
```

I segreti (`SECRET_KEY` e la password del database) li genera il servizio `segreti` al primo avvio,
nel volume `segreti`: non stanno nel compose né nell'«Environment». Lì si possono impostare solo
`DEMO_PASSWORD` e `STUDIO_NOME`, entrambi facoltativi.

Per un comando `flask` a mano dentro il container, carica prima i segreti:

```bash
docker exec -it forfe-demo-app-1 sh -c 'cd /opt/forfe/Commecialista_forfettario-*; export PATH=/opt/forfe/venv/bin:$PATH SECRET_KEY="$(cat /segreti/secret_key)" DATABASE_URL="postgresql+psycopg://forfe:$(cat /segreti/db_password)@db:5432/forfe"; flask --help'
```

`deploy/demo/docker-compose.yml` è il compose della demo pubblicata su comm-forfettario.enduranceagency.it.
Sul Docker Manager si crea il progetto `forfe-demo` passando l'URL «raw» di quel file su GitHub.

Per pubblicare una nuova versione, rigenera il compose con il nuovo commit e sostituisci il progetto.
Il database della demo resta, e le migrazioni partono all'avvio.
