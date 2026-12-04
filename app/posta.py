"""Invio email (SMTP). Senza MAIL_SERVER il messaggio viene scritto nel log (utile in sviluppo)."""
import smtplib
from email.message import EmailMessage
from email.utils import make_msgid

from flask import current_app


def invia(destinatario: str, oggetto: str, testo: str) -> bool:
    cfg = current_app.config
    if current_app.testing:
        current_app.extensions.setdefault("posta_inviata", []).append(
            {"a": destinatario, "oggetto": oggetto, "testo": testo})
        return True
    if not cfg["MAIL_SERVER"]:
        current_app.logger.warning("MAIL_SERVER non configurato. Email per %s non inviata:\n%s\n%s",
                                   destinatario, oggetto, testo)
        return False

    msg = EmailMessage()
    msg["From"] = cfg["MAIL_DEFAULT_SENDER"] or cfg["MAIL_USERNAME"]
    msg["To"] = destinatario
    msg["Subject"] = oggetto
    msg["Message-ID"] = make_msgid()
    msg.set_content(testo)
    try:
        with smtplib.SMTP(cfg["MAIL_SERVER"], cfg["MAIL_PORT"], timeout=15) as s:
            if cfg["MAIL_USE_TLS"]:
                s.starttls()
            if cfg["MAIL_USERNAME"]:
                s.login(cfg["MAIL_USERNAME"], cfg["MAIL_PASSWORD"])
            s.send_message(msg)
        return True
    except (smtplib.SMTPException, OSError):
        current_app.logger.exception("Invio email a %s non riuscito", destinatario)
        return False


def testo_invito(nome: str, link: str, ore: int) -> tuple[str, str]:
    studio = current_app.config["STUDIO_NOME"]
    return (
        f"{studio}: attiva il tuo accesso a Forfé",
        f"Ciao {nome},\n\n{studio} ti ha creato un accesso a Forfé, il gestionale per il regime forfettario.\n\n"
        f"Per scegliere la password apri questo link (valido {ore} ore):\n{link}\n\n"
        f"Se non aspettavi questo messaggio puoi ignorarlo.\n",
    )


def testo_reset(nome: str, link: str, ore: int) -> tuple[str, str]:
    studio = current_app.config["STUDIO_NOME"]
    return (
        f"{studio}: reimposta la password di Forfé",
        f"Ciao {nome},\n\nper scegliere una nuova password apri questo link (valido {ore} ore):\n{link}\n\n"
        f"Se non hai chiesto tu il cambio password ignora questo messaggio: la password attuale resta valida.\n",
    )
