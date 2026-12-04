# Guida alla pubblicazione — installazione dedicata per studio

Questa guida descrive come installare **una copia di Forfé su un server dedicato a un singolo studio**
di commercialisti. Ogni studio ha il proprio server, il proprio database e il proprio dominio: i dati
di uno studio non condividono nulla con quelli di un altro.

Tempo stimato per una nuova installazione: **circa 1 ora**, più la propagazione DNS.

---

## Indice

1. [Architettura](#1-architettura)
2. [Cosa serve prima di iniziare](#2-cosa-serve-prima-di-iniziare)
3. [Creazione del server](#3-creazione-del-server)
4. [Messa in sicurezza del server](#4-messa-in-sicurezza-del-server)
5. [Installazione di Docker](#5-installazione-di-docker)
6. [Installazione dell'applicazione](#6-installazione-dellapplicazione)
7. [Primo avvio e utente amministratore](#7-primo-avvio-e-utente-amministratore)
8. [Backup](#8-backup)
9. [Aggiornamenti](#9-aggiornamenti)
10. [Monitoraggio](#10-monitoraggio)
11. [GDPR e aspetti contrattuali](#11-gdpr-e-aspetti-contrattuali)
12. [Checklist di consegna allo studio](#12-checklist-di-consegna-allo-studio)
13. [Problemi frequenti](#13-problemi-frequenti)
- [Appendice A — Requisiti che l'applicazione deve rispettare](#appendice-a--requisiti-che-lapplicazione-deve-rispettare)

---

## 1. Architettura

```
                Internet
                   │  443 (HTTPS)  /  80 (solo redirect)
          ┌────────▼────────┐
          │      Caddy      │  certificato Let's Encrypt automatico, header di sicurezza
          └────────┬────────┘
                   │ rete interna Docker
          ┌────────▼────────┐
          │  App Flask      │  gunicorn, utente non-root
          │  (porta 8000)   │──── volume "uploads" (documenti)
          └────────┬────────┘
          ┌────────▼────────┐
          │  PostgreSQL 16  │──── volume "db_data"   (nessuna porta esposta)
          └─────────────────┘

  cron notturno ─► backup.sh ─► /srv/forfe-backups ─► restic (copia cifrata su storage esterno UE)
```

File coinvolti, tutti nella cartella `deploy/` del repository:

| File | Scopo |
|---|---|
| `Dockerfile` | Immagine dell'applicazione Flask |
| `docker-compose.yml` | Definisce i tre servizi: `db`, `app`, `caddy` |
| `Caddyfile` | HTTPS e reverse proxy |
| `.env.example` | Modello della configurazione dello studio (da copiare in `.env`) |
| `backup.sh` | Backup del database e dei documenti, con copia remota cifrata |
| `restore.sh` | Ripristino da backup |
| `update.sh` | Aggiornamento a una nuova versione |

---

## 2. Cosa serve prima di iniziare

- [ ] **Dominio o sottodominio** per lo studio, ad esempio `gestionale.studiorossi.it`, con accesso alla
      gestione DNS (dello studio o vostra).
- [ ] **Casella SMTP** per l'invio di inviti, reset password e avvisi (quella dello studio, oppure un
      servizio transazionale con server UE).
- [ ] **Storage per i backup fuori dal server**: un bucket S3 compatibile in UE (es. Hetzner Object
      Storage, Scaleway, OVH, Backblaze B2 regione EU) oppure una Storage Box via SFTP.
- [ ] Accesso in lettura al repository Git dell'applicazione (deploy key o token di sola lettura).
- [ ] Il **contratto/DPA** con lo studio firmato (vedi sezione 11) se il server lo gestite voi.

---

## 3. Creazione del server

**Requisiti consigliati** (sufficienti fino a qualche centinaio di forfettari):

| Risorsa | Minimo | Consigliato |
|---|---|---|
| CPU | 2 vCPU | 2–4 vCPU |
| RAM | 2 GB | 4 GB |
| Disco | 40 GB SSD | 80 GB SSD |
| Sistema | Ubuntu Server 24.04 LTS | idem |
| Posizione | **datacenter nell'Unione Europea** | Italia o Germania |

Fornitori adatti: Hetzner, OVHcloud, Aruba Cloud, Scaleway, Seeweb, oppure un server fisico/VM nello
studio (in quel caso serve un IP pubblico statico e l'apertura delle porte 80/443 sul router).

Al momento della creazione:
1. Caricate la **vostra chiave SSH pubblica** (niente accesso con password).
2. Attivate, se disponibile, il **firewall del provider** con le sole porte 22, 80, 443 in ingresso.
3. Attivate gli **snapshot automatici** del provider: sono una protezione in più, non sostituiscono i
   backup della sezione 8.

### DNS

Create un record `A` (e `AAAA` se il server ha IPv6) che punti all'IP del server:

```
gestionale.studiorossi.it.   A      203.0.113.10
gestionale.studiorossi.it.   AAAA   2001:db8::10
```

Verifica (dal vostro computer):

```bash
dig +short gestionale.studiorossi.it
```

Il certificato HTTPS viene emesso solo quando il DNS punta già al server.

---

## 4. Messa in sicurezza del server

Collegatevi come `root` la prima volta:

```bash
ssh root@203.0.113.10
```

### 4.1 Aggiornamenti e pacchetti di base

```bash
apt update && apt full-upgrade -y
```

```bash
apt install -y ufw fail2ban unattended-upgrades git restic curl ca-certificates
```

```bash
timedatectl set-timezone Europe/Rome
```

### 4.2 Utente amministrativo non-root

```bash
adduser --disabled-password --gecos "" forfeadmin
```

```bash
usermod -aG sudo forfeadmin
```

```bash
mkdir -p /home/forfeadmin/.ssh && cp /root/.ssh/authorized_keys /home/forfeadmin/.ssh/ && chown -R forfeadmin:forfeadmin /home/forfeadmin/.ssh && chmod 700 /home/forfeadmin/.ssh && chmod 600 /home/forfeadmin/.ssh/authorized_keys
```

Impostate una password per `sudo`:

```bash
passwd forfeadmin
```

**Da un secondo terminale**, verificate di poter entrare con il nuovo utente prima di proseguire:

```bash
ssh forfeadmin@203.0.113.10
```

### 4.3 SSH: solo chiavi, niente root

Create il file `/etc/ssh/sshd_config.d/10-forfe.conf`:

```
PermitRootLogin no
PasswordAuthentication no
KbdInteractiveAuthentication no
```

```bash
systemctl restart ssh
```

### 4.4 Firewall

```bash
ufw default deny incoming && ufw default allow outgoing
```

```bash
ufw allow OpenSSH && ufw allow 80/tcp && ufw allow 443/tcp && ufw allow 443/udp
```

```bash
ufw enable
```

> **Attenzione:** Docker scrive regole iptables proprie e le porte pubblicate dai container
> scavalcano `ufw`. Per questo nel `docker-compose.yml` **solo Caddy pubblica porte** (80/443);
> database e applicazione non sono mai esposti. Non aggiungete `ports:` agli altri servizi.

### 4.5 Aggiornamenti di sicurezza automatici

```bash
dpkg-reconfigure -plow unattended-upgrades
```

`fail2ban` è già attivo con la protezione SSH predefinita:

```bash
fail2ban-client status sshd
```

---

## 5. Installazione di Docker

Si usa il repository ufficiale Docker (non il pacchetto `docker.io` di Ubuntu, che è più vecchio).

```bash
install -m 0755 -d /etc/apt/keyrings
```

```bash
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc && chmod a+r /etc/apt/keyrings/docker.asc
```

```bash
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" > /etc/apt/sources.list.d/docker.list
```

```bash
apt update && apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

Verifica:

```bash
docker run --rm hello-world && docker compose version
```

> Non aggiungete `forfeadmin` al gruppo `docker`: equivale a dargli root senza password.
> Usate `sudo docker ...`.

---

## 6. Installazione dell'applicazione

### 6.1 Scaricare il codice

```bash
mkdir -p /srv && cd /srv
```

```bash
git clone https://github.com/PyWis/Commecialista_forfettario.git forfe
```

Per un repository privato usate una **deploy key di sola lettura** (GitHub → Settings → Deploy keys)
e clonate con l'URL `git@github.com:PyWis/Commecialista_forfettario.git`.

Posizionatevi sulla **versione rilasciata** (mai su un branch di sviluppo):

```bash
cd /srv/forfe && git checkout v1.0.0
```

### 6.2 Configurazione dello studio

```bash
cd /srv/forfe/deploy && cp .env.example .env && chmod 600 .env
```

Generate i segreti:

```bash
python3 -c "import secrets; print('SECRET_KEY=' + secrets.token_urlsafe(48))"
```

```bash
echo "POSTGRES_PASSWORD=$(openssl rand -hex 24)"
```

Aprite `.env` e compilate **tutti** i valori `CAMBIAMI`:

```bash
nano .env
```

| Variabile | Esempio | Note |
|---|---|---|
| `STUDIO_NOME` | `Studio Rossi Commercialisti` | Appare nell'interfaccia e nelle email |
| `DOMAIN` | `gestionale.studiorossi.it` | Deve coincidere con il record DNS |
| `ACME_EMAIL` | `it@studiorossi.it` | Riceve gli avvisi di Let's Encrypt |
| `SECRET_KEY` | (generata) | **Mai** riutilizzarla tra studi diversi |
| `POSTGRES_PASSWORD` | (generata) | Solo esadecimali, per non rompere l'URL del DB |
| `MAIL_*` | | SMTP con TLS sulla porta 587 |
| `APP_VERSION` | `1.0.0` | Etichetta dell'immagine Docker |
| `DOCUMENTI_MAX_MB` | `20` | Dimensione massima dei documenti caricati |
| `SDI_PROVIDER` | `manuale` | `manuale` (XML caricato sul portale AdE) oppure `http` (intermediario) |
| `SDI_HTTP_URL`, `SDI_HTTP_TOKEN` | | Solo con `http`: endpoint e token dell'intermediario |
| `SDI_WEBHOOK_SECRET` | (generato con `openssl rand -hex 32`) | Obbligatorio con `http`: firma le ricevute in arrivo |
| `LICENZA_CHIAVE_PUBBLICA` | (dal fornitore) | Vuota = nessun limite di clienti |

> Conservate una copia di `.env` nel **gestore password** aziendale (una voce per studio).
> Senza `SECRET_KEY` e `POSTGRES_PASSWORD` un ripristino diventa più complicato.

### 6.3 Build e avvio

```bash
cd /srv/forfe/deploy && docker compose build
```

```bash
docker compose up -d db
```

Applicate le migrazioni del database (crea le tabelle):

```bash
docker compose run --rm app flask db upgrade
```

Avviate tutto:

```bash
docker compose up -d
```

```bash
docker compose ps
```

Tutti e tre i servizi devono risultare `running`, e `app` e `db` `healthy` entro un minuto.
Al primo avvio Caddy ottiene il certificato HTTPS (qualche secondo):

```bash
docker compose logs -f caddy
```

Verifica dall'esterno:

```bash
curl -I https://gestionale.studiorossi.it/healthz
```

Deve rispondere `HTTP/2 200`.

---

## 7. Primo avvio e utente amministratore

Create l'account del titolare dello studio dalla riga di comando (l'applicazione non ha registrazione
pubblica):

```bash
docker compose run --rm app flask crea-admin --email titolare@studiorossi.it --nome "Mario Rossi"
```

Il comando invia l'email di attivazione e stampa comunque il link (valido 72 ore), utile se
l'SMTP non è ancora configurato. Al primo accesso il titolare:

1. imposta la password;
2. **attiva l'autenticazione a due fattori** (obbligatoria per gli utenti dello studio);
3. completa i dati dello studio e invita i collaboratori;
4. aggiunge i clienti forfettari, che ricevono a loro volta l'invito via email.

### Prova dell'email

```bash
docker compose run --rm app flask test-email --to vostra@email.it
```

Se l'email non arriva controllate SPF/DKIM del dominio mittente e i log dell'app:

```bash
docker compose logs app | tail -50
```

---

## 8. Backup

I backup sono **la parte più importante** dell'installazione: contengono dati fiscali di terzi.

Strategia (regola 3-2-1):
- **dump notturno** del database + archivio dei documenti in `/srv/forfe-backups` (14 giorni);
- **copia cifrata remota** con `restic` su storage UE (14 giornalieri, 8 settimanali, 12 mensili);
- **snapshot del provider** come terza copia.

### 8.1 Configurare restic

Create `/etc/forfe/restic.env` (permessi 600). Esempio con storage S3 compatibile:

```bash
mkdir -p /etc/forfe && touch /etc/forfe/restic.env && chmod 600 /etc/forfe/restic.env
```

Contenuto del file:

```
RESTIC_REPOSITORY=s3:https://s3.eu-central-1.esempio.com/forfe-backup-studiorossi
RESTIC_PASSWORD=una-passphrase-lunga-e-unica-per-studio
AWS_ACCESS_KEY_ID=...
AWS_SECRET_ACCESS_KEY=...
```

Usate **un bucket (o almeno un repository) distinto per ogni studio** e credenziali che possano
scrivere solo su quel bucket.

> **La `RESTIC_PASSWORD` va salvata nel gestore password.** Se si perde, i backup remoti sono
> illeggibili: è la cifratura che li protegge.

Inizializzate il repository (una sola volta):

```bash
set -a; . /etc/forfe/restic.env; set +a; restic init
```

### 8.2 Primo backup manuale

```bash
/srv/forfe/deploy/backup.sh
```

### 8.3 Pianificazione notturna

```bash
crontab -e
```

Aggiungete (backup alle 02:30, log in `/var/log/forfe-backup.log`):

```
30 2 * * * /srv/forfe/deploy/backup.sh >> /var/log/forfe-backup.log 2>&1
```

Lo script esce con errore se manca la configurazione remota: un backup solo locale **non** è
considerato riuscito.

### 8.3-bis Avvisi giornalieri via email

Ogni mattina lo studio riceve gli avvisi urgenti (F24 in scadenza o scaduti, soglia superata,
fatture elettroniche scartate o non trasmesse, messaggi dei clienti) e i clienti un promemoria
degli F24 dei 7 giorni successivi:

```
15 7 * * * cd /srv/forfe/deploy && docker compose exec -T app flask invia-avvisi >> /var/log/forfe-avvisi.log 2>&1
```

### 8.4 Prova di ripristino (obbligatoria)

Un backup mai ripristinato non è un backup. **Alla consegna e poi ogni 3 mesi**:

1. create un server di prova (anche temporaneo) seguendo le sezioni 4–6 con lo stesso `.env`;
2. scaricate l'ultimo backup:
   ```bash
   set -a; . /etc/forfe/restic.env; set +a; restic restore latest --tag forfe --target /tmp/ripristino
   ```
3. ripristinate:
   ```bash
   /srv/forfe/deploy/restore.sh /tmp/ripristino/srv/forfe-backups/db-AAAAMMGG-HHMMSS.dump /tmp/ripristino/srv/forfe-backups/uploads-AAAAMMGG-HHMMSS.tar.gz
   ```
4. accedete e verificate clienti, fatture e documenti; annotate data ed esito nel registro.

---

## 8-bis. Fatturazione elettronica, licenza e marchio

**Invio allo SDI.** Con `SDI_PROVIDER=manuale` (predefinito) il gestionale genera l'XML FatturaPA
già validato sullo schema ufficiale; lo si scarica e lo si carica sul portale «Fatture e Corrispettivi»,
poi si registra la ricevuta (RC, NS...) nella scheda della fattura. Per l'invio automatico serve un
intermediario accreditato: impostate `SDI_PROVIDER=http`, `SDI_HTTP_URL`, `SDI_HTTP_TOKEN` e
`SDI_WEBHOOK_SECRET`, e fate configurare all'intermediario il webhook
`https://<DOMAIN>/api/v1/sdi/notifiche` (firma HMAC descritta in `docs/API.md`).

**Licenza.** Il fornitore genera una volta la coppia di chiavi (`flask licenza-chiavi`, su un
computer suo, mai sul server dello studio), mette la chiave pubblica in `LICENZA_CHIAVE_PUBBLICA` e
consegna allo studio il codice creato con `flask licenza-emetti`. Il titolare lo incolla in
«Studio e licenza». La licenza limita solo l'aggiunta di nuovi clienti: i dati restano sempre
consultabili ed esportabili.

**Marchio.** Nella stessa pagina il titolare imposta nome, logo (PNG/JPEG, max 300 KB), colore e
contatti dello studio: compaiono in tutte le pagine e nella pagina di accesso.

## 9. Aggiornamenti

### 9.1 Applicazione

Si aggiorna **solo a versioni rilasciate** (tag git, es. `v1.2.0`), dopo averle provate su un
ambiente di test. Avvisate lo studio: l'interruzione è di pochi secondi, ma meglio fuori orario.

```bash
cd /srv/forfe/deploy && ./update.sh v1.2.0
```

Lo script esegue in ordine: backup → checkout del tag → build → migrazioni → riavvio.

**Ritorno alla versione precedente** in caso di problemi:

```bash
cd /srv/forfe && git checkout v1.1.0
```

```bash
cd deploy && docker compose build app && docker compose up -d
```

Se la nuova versione aveva modificato il database, ripristinate anche il backup fatto da `update.sh`
(sezione 8.4, punto 3).

### 9.2 Sistema operativo e immagini di base

- Sicurezza di Ubuntu: automatica (`unattended-upgrades`). Riavvio quando richiesto:
  ```bash
  [ -f /var/run/reboot-required ] && echo "Riavvio necessario"
  ```
- Immagini di Postgres e Caddy, **una volta al mese**:
  ```bash
  cd /srv/forfe/deploy && docker compose pull db caddy && docker compose up -d
  ```
- Pulizia delle immagini non più usate:
  ```bash
  docker image prune -f
  ```

> Aggiornare Postgres a una **versione principale** diversa (es. 16 → 17) richiede dump e ripristino:
> non cambiate il tag `postgres:16-alpine` senza seguire una procedura dedicata.

---

## 10. Monitoraggio

| Cosa | Come |
|---|---|
| Sito raggiungibile | Monitor HTTP esterno su `https://DOMINIO/healthz` ogni 5 minuti (UptimeRobot, Better Stack, o Uptime Kuma su un vostro server) |
| Scadenza certificato | Stesso monitor, con avviso a 14 giorni (Caddy rinnova da solo; l'avviso intercetta i guasti) |
| Backup riusciti | Controllo del log ogni mattina, o meglio un ping da `backup.sh` a un servizio "heartbeat" (es. healthchecks.io) che avvisa se manca |
| Spazio disco | Avviso sopra l'80% |
| Stato dei servizi | `docker compose ps` |

Comandi utili:

```bash
cd /srv/forfe/deploy && docker compose logs --since 1h app
```

```bash
df -h / && docker system df
```

```bash
tail -n 30 /var/log/forfe-backup.log
```

---

## 11. GDPR e aspetti contrattuali

L'applicazione tratta dati personali e fiscali dei clienti dello studio.

- **Lo studio è titolare del trattamento.**
- **Se il server lo gestite voi** (anche solo per manutenzione e backup), siete **responsabili del
  trattamento** ai sensi dell'art. 28 GDPR: serve un **accordo di nomina/DPA** firmato con lo studio,
  che indichi misure di sicurezza, sub-responsabili (provider del server, storage dei backup, servizio
  email) e cosa succede ai dati alla fine del contratto.
- **Se il server è dello studio** e voi fornite solo il software, il DPA serve comunque per gli
  interventi di assistenza con accesso ai dati.

Misure già previste da questa installazione, da citare nel DPA:

- server e backup in UE;
- connessioni solo HTTPS (TLS automatico, HSTS);
- database non esposto su Internet;
- backup cifrati (restic, AES-256) con chiavi distinte per studio;
- accesso al server solo con chiave SSH, nominativo, senza root;
- autenticazione a due fattori per gli utenti dello studio;
- registro delle operazioni (audit log) nell'applicazione;
- isolamento completo tra studi (un server per studio).

Da concordare con lo studio:

- **tempi di conservazione** dei dati dei clienti cessati;
- procedura di **cancellazione** a fine contratto: restituzione dei dati (esportazione), poi
  distruzione del server, dei volumi, dei backup remoti (`restic forget --prune` + eliminazione del
  bucket) e degli snapshot del provider, con dichiarazione scritta;
- chi può accedere al server per assistenza e come viene registrato.

---

## 12. Checklist di consegna allo studio

**Infrastruttura**
- [ ] Server in UE, Ubuntu 24.04 aggiornato
- [ ] Accesso root SSH disattivato, solo chiavi
- [ ] `ufw` attivo con 22/80/443; `fail2ban` attivo
- [ ] Aggiornamenti automatici di sicurezza attivi
- [ ] Snapshot del provider attivi

**Applicazione**
- [ ] DNS corretto, `https://DOMINIO` con certificato valido
- [ ] `docker compose ps`: tre servizi attivi, `app` e `db` healthy
- [ ] `/healthz` risponde 200
- [ ] Email di prova ricevuta (non in spam)
- [ ] Account titolare creato, 2FA attivata
- [ ] `.env` salvato nel gestore password

**Backup**
- [ ] `restic init` fatto, `RESTIC_PASSWORD` salvata nel gestore password
- [ ] Primo backup completato e visibile con `restic snapshots`
- [ ] Cron notturno attivo
- [ ] **Prova di ripristino completata** (data: ________)

**Monitoraggio e contratto**
- [ ] Monitor esterno su `/healthz` e certificato
- [ ] Avviso se il backup notturno non arriva
- [ ] DPA firmato; elenco sub-responsabili consegnato
- [ ] Studio informato su come richiedere assistenza

---

## 13. Problemi frequenti

**Il certificato HTTPS non viene emesso**
- Il DNS non punta ancora al server: `dig +short DOMINIO`.
- Porta 80 o 443 chiusa nel firewall del provider.
- Troppe richieste fallite a Let's Encrypt: attendere un'ora. Log:
  ```bash
  docker compose logs caddy | grep -i -E "error|acme"
  ```

**`app` non diventa healthy**
- Migrazioni non eseguite:
  ```bash
  docker compose run --rm app flask db upgrade
  ```
- Variabili mancanti in `.env`:
  ```bash
  docker compose logs app | tail -50
  ```

**Errore di autenticazione al database dopo aver cambiato `POSTGRES_PASSWORD`**
La password viene applicata **solo alla prima creazione** del volume. Per cambiarla dopo:
```bash
docker compose exec db psql -U forfe -d forfe -c "ALTER USER forfe WITH PASSWORD 'nuova-password';"
```
poi aggiornate `.env` e riavviate con `docker compose up -d`.

**Disco pieno**
```bash
docker system df && du -sh /srv/forfe-backups
```
Riducete `KEEP_LOCAL_DAYS` (variabile d'ambiente di `backup.sh`), pulite le immagini inutilizzate o
ingrandite il disco.

**Le email finiscono in spam**
Configurate SPF, DKIM e DMARC per il dominio mittente, oppure usate un servizio SMTP transazionale.

---

## Appendice A — Requisiti che l'applicazione deve rispettare

L'installazione descritta presuppone che l'applicazione Flask rispetti questo contratto (verificato
dai test automatici in `tests/`). Va ricontrollato prima di ogni rilascio.

| Requisito | Dettaglio |
|---|---|
| Entry point WSGI | `wsgi.py` nella radice del repository con `app = create_app()` |
| Dipendenze | `requirements.txt` nella radice; driver Postgres `psycopg` (v3) |
| Configurazione | Letta **solo da variabili d'ambiente** (`SECRET_KEY`, `DATABASE_URL`, `BASE_URL`, `STUDIO_NOME`, `MAIL_*`, `UPLOAD_DIR`); avvio rifiutato se `SECRET_KEY` manca o vale `CAMBIAMI` |
| Proxy | `ProxyFix` attivo (l'app è dietro Caddy) per HTTPS e IP reali; cookie `Secure`, `HttpOnly`, `SameSite=Lax` |
| Migrazioni | Flask-Migrate/Alembic: `flask db upgrade` idempotente |
| Health check | `GET /healthz` → 200 se il database risponde, senza autenticazione e senza dati sensibili |
| Comandi CLI | `flask crea-admin --email --nome`, `flask test-email --to` (e `flask dati-demo`, **solo** per installazioni di prova) |
| File caricati | Salvati solo in `UPLOAD_DIR`, mai nel database o nell'immagine |
| Log | Su stdout/stderr (raccolti da Docker); mai password, token o dati fiscali completi nei log |
| Versione | Rilasci con tag git `vX.Y.Z`; modifiche al database sempre tramite migrazione |
