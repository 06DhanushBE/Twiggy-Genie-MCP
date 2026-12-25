"""Sends email through SMTP (Gmail app password or Brevo). Without SMTP settings it prints to the console."""
import logging
import smtplib
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from app.core.config import MAIL_FROM_NAME, SMTP_HOST, SMTP_PASSWORD, SMTP_PORT, SMTP_USER

log = logging.getLogger("twiggy.mail")


def send(to: str, subject: str, body: str) -> None:
    if not (SMTP_USER and SMTP_PASSWORD):
        print(f"\n--- EMAIL (SMTP not configured) ---\nTo: {to}\nSubject: {subject}\n\n{body}\n---\n", flush=True)
        return
    msg = EmailMessage()
    msg["From"] = formataddr((MAIL_FROM_NAME, SMTP_USER))
    msg["To"], msg["Subject"] = to, subject
    msg["Date"], msg["Message-ID"] = formatdate(localtime=True), make_msgid(domain=SMTP_USER.split("@")[-1])
    msg.set_content(body)
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as smtp:
        smtp.starttls()
        smtp.login(SMTP_USER, SMTP_PASSWORD)
        smtp.send_message(msg)
    log.info("sent %r to %s", subject, to)
