"""Comandi da riga di comando: crea-admin, test-email, dati-demo, invia-avvisi, licenza-chiavi, licenza-emetti."""
import uuid
import random
from datetime import date, timedelta
from decimal import Decimal

import click
from flask import current_app
from sqlalchemy import select

from . import avvisi, licenza, posta
from .estensioni import db
from .models import Attivita, Committente, Fattura, Forfettario, Incasso, Ruolo, Studio, Utente
from .sicurezza import crea_token, link_esterno, registra
from .utils import oggi


def _studio() -> Studio:
    s = db.session.scalars(select(Studio).order_by(Studio.id)).first()
    if s is None:
        s = Studio(nome=current_app.config["STUDIO_NOME"])
        db.session.add(s)
        db.session.flush()
    return s


def registra_comandi(app):
    @app.cli.command("crea-admin")
    @click.option("--email", required=True, help="Email del titolare dello studio")
    @click.option("--nome", required=True, help="Nome e cognome")
    def crea_admin(email, nome):
        """Crea un amministratore dello studio e invia il link di attivazione."""
        email = email.strip().lower()
        if db.session.scalars(select(Utente).where(Utente.email == email)).first():
            raise click.ClickException(f"Esiste già un utente con email {email}")
        s = _studio()
        u = Utente(studio_id=s.id, email=email, nome=nome.strip(), ruolo=Ruolo.STUDIO_ADMIN, attivo=True)
        db.session.add(u)
        db.session.flush()
        registra("crea_admin", u, f"Amministratore {email} creato da riga di comando", utente=u)
        db.session.commit()
        ore = current_app.config["INVITO_VALIDITA_ORE"]
        link = link_esterno("auth.imposta_password_da_link", token=crea_token(u, "invito"))
        inviata = posta.invia(email, *posta.testo_invito(u.nome, link, ore))
        click.echo(f"Amministratore creato: {email}")
        click.echo("Email di attivazione inviata." if inviata else "Email NON inviata (SMTP non configurato).")
        click.echo(f"Link di attivazione (valido {ore} ore):\n{link}")

    @app.cli.command("test-email")
    @click.option("--to", "destinatario", required=True)
    def test_email(destinatario):
        """Invia un'email di prova per verificare la configurazione SMTP."""
        ok = posta.invia(destinatario, "Forfé: email di prova",
                         "Se leggi questo messaggio la configurazione email funziona.")
        if not ok:
            raise click.ClickException("Invio non riuscito: controlla MAIL_* nel file .env e i log.")
        click.echo(f"Email inviata a {destinatario}")

    @app.cli.command("dati-demo")
    @click.option("--clienti", default=6, show_default=True)
    def dati_demo(clienti):
        """Crea forfettari di esempio con fatture e incassi (solo per demo e prove!)."""
        rnd = random.Random(42)
        s = _studio()
        oggi_ = oggi()
        nomi = ["Giulia Bianchi", "Luca Verdi", "Sara Neri", "Marco Gallo", "Elena Costa", "Paolo Fontana",
                "Chiara Riva", "Davide Moretti", "Anna Greco", "Matteo Conti"]
        committenti_demo = [("Alfa Srl", "01234567897"), ("Beta Consulting Srl", "12345678903"),
                            ("Gamma Design Snc", "11111111115")]
        obiettivi = [40000, 70000, 82000, 95000, 25000, 120000, 60000, 50000, 78000, 30000]
        for k in range(clienti):
            nome = nomi[k % len(nomi)]
            f = Forfettario(studio_id=s.id, nome=f"{nome} (demo)", aliquota=rnd.choice([5, 15]),
                            coefficiente=Decimal("78"), inps=Decimal("26.07"), giorni_pagamento=30)
            db.session.add(f)
            db.session.flush()
            f.indirizzo, f.cap, f.comune, f.provincia = "Via Demo 1", "00100", "Roma", "RM"
            f.partita_iva = "0" + str(1000000 + k).zfill(9)
            f.partita_iva += str(_cifra_piva(f.partita_iva))
            comm = [Committente(forfettario_id=f.id, tipo="it", azienda=a, piva=p, indirizzo="Via Esempio 2",
                                cap="20100", comune="Milano", provincia="MI", codice_destinatario="0000000")
                    for a, p in committenti_demo]
            db.session.add_all(comm)
            annuo = Decimal(obiettivi[k % len(obiettivi)])
            giorno = date(oggi_.year, 1, 10)
            n = 0
            while giorno < oggi_ - timedelta(days=5):
                n += 1
                imp = (annuo / 12 * Decimal(rnd.uniform(0.6, 1.4))).quantize(Decimal("0.01"))
                a = Attivita(forfettario_id=f.id, committente=rnd.choice(comm), nome=f"Consulenza #{n}",
                             importo=imp, completamento=100, chiusa=True, creata=giorno)
                fa = Fattura(forfettario_id=f.id, numero=str(n), data=giorno, importo=imp)
                a.fatture.append(fa)
                data_inc = giorno + timedelta(days=rnd.randint(10, 60))
                if data_inc <= oggi_:
                    fa.incassi.append(Incasso(forfettario_id=f.id, data=data_inc, importo=imp))
                db.session.add(a)
                giorno += timedelta(days=30)
        db.session.commit()
        click.echo(f"Creati {clienti} forfettari di esempio nello studio «{s.nome}».")

    @app.cli.command("invia-avvisi")
    def invia_avvisi():
        """Email con gli avvisi urgenti allo studio e promemoria F24 ai clienti (pianificalo ogni mattina)."""
        with app.test_request_context(base_url=current_app.config["BASE_URL"] or "http://localhost"):
            n = avvisi.invia_promemoria(oggi())
        click.echo(f"Email inviate: {n['studio']} allo studio, {n['clienti']} ai clienti.")

    @app.cli.command("licenza-chiavi")
    def licenza_chiavi():
        """(Fornitore) Genera la coppia di chiavi per firmare le licenze. Conserva la privata in un luogo sicuro."""
        priv, pub = licenza.nuove_chiavi()
        click.echo("CHIAVE PRIVATA (solo per il fornitore, NON metterla sul server dello studio):")
        click.echo(priv)
        click.echo("\nCHIAVE PUBBLICA (variabile LICENZA_CHIAVE_PUBBLICA delle installazioni):")
        click.echo(pub)

    @app.cli.command("licenza-emetti")
    @click.option("--chiave-privata-file", type=click.Path(exists=True, dir_okay=False), required=True)
    @click.option("--studio", required=True, help="Nome dello studio licenziatario")
    @click.option("--clienti", type=int, required=True, help="Numero massimo di clienti attivi")
    @click.option("--scadenza", required=True, help="AAAA-MM-GG")
    def licenza_emetti(chiave_privata_file, studio, clienti, scadenza):
        """(Fornitore) Emette un codice di licenza firmato."""
        date.fromisoformat(scadenza)
        with open(chiave_privata_file) as fh:
            priv = fh.read().strip()
        click.echo(licenza.emetti(priv, {"id": str(uuid.uuid4()), "studio": studio, "clienti": clienti,
                                         "scadenza": scadenza, "emessa": oggi().isoformat()}))


def _cifra_piva(dieci: str) -> int:
    s = 0
    for i, c in enumerate(dieci):
        n = int(c)
        if i % 2:
            n *= 2
            n = n - 9 if n > 9 else n
        s += n
    return (10 - s % 10) % 10
