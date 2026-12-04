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

Il file `deploy/demo/crea_compose.py` genera un compose con tre servizi:

| Servizio | Ruolo |
|---|---|
| `db` | PostgreSQL |
| `app` | L'applicazione. L'immagine si costruisce sulla VPS dal commit GitHub indicato. |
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

Nell'«Environment» del progetto vanno impostati `SECRET_KEY` (64 caratteri esadecimali) e
`POSTGRES_PASSWORD`. Facoltativi: `DEMO_PASSWORD` e `STUDIO_NOME`.

Per pubblicare una nuova versione, rigenera il compose con il nuovo commit e sostituisci il progetto.
Il database della demo resta, e le migrazioni partono all'avvio.
