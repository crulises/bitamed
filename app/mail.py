"""Outgoing mail.

Plain SMTP, so the same code talks to Mailpit in development and to any
server or relay in production. Two rules:

  * No clinical data and no patient or logbook names in any message. Mail is
    stored in places we do not control.
  * Sending never fails a request. Messages are queued as background tasks,
    which run only after the request committed; a delivery error is logged
    (without the recipient) and the action stands.

There is no retry queue yet. When the arq worker exists, sending moves there.
"""

from __future__ import annotations

import logging
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage

from app.config import settings

logger = logging.getLogger("bitamed.mail")


@dataclass(frozen=True, slots=True)
class Mail:
    to: str
    subject: str
    body: str


def _deliver(mail: Mail) -> None:
    msg = EmailMessage()
    msg["From"] = settings.smtp_from
    msg["To"] = mail.to
    msg["Subject"] = mail.subject
    msg.set_content(mail.body)
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
        if settings.smtp_starttls:
            smtp.starttls(context=ssl.create_default_context())
        if settings.smtp_user:
            smtp.login(settings.smtp_user, settings.smtp_password)
        smtp.send_message(msg)


def send(mail: Mail) -> None:
    if not settings.smtp_host:
        logger.warning("mail not sent: SMTP_HOST is empty")
        return
    try:
        _deliver(mail)
    except Exception as exc:  # delivery must never take the request down
        # Type only: SMTP error messages usually echo the recipient address.
        logger.error("mail delivery failed: %s", type(exc).__name__)


# --- messages ----------------------------------------------------------------

_INVITATION = {
    "es": (
        "Te invitaron a una bitácora en bitamed",
        "{inviter} te invitó a colaborar en una bitácora (rol: {role}).\n\n"
        "1. Registrate o iniciá sesión con este mismo correo.\n"
        "2. Aceptá la invitación: {url}\n"
        "   Código: {token}\n\n"
        "Vence en {days} días. Si no esperabas este mensaje, ignoralo.\n",
    ),
    "pt": (
        "Você foi convidado para um diário no bitamed",
        "{inviter} convidou você para colaborar em um diário (papel: {role}).\n\n"
        "1. Cadastre-se ou entre com este mesmo e-mail.\n"
        "2. Aceite o convite: {url}\n"
        "   Código: {token}\n\n"
        "Expira em {days} dias. Se você não esperava esta mensagem, ignore.\n",
    ),
    "en": (
        "You have been invited to a logbook on bitamed",
        "{inviter} invited you to collaborate on a logbook (role: {role}).\n\n"
        "1. Register or sign in with this same email address.\n"
        "2. Accept the invitation: {url}\n"
        "   Code: {token}\n\n"
        "It expires in {days} days. If you did not expect this, ignore it.\n",
    ),
}

_APPROVED = {
    "es": ("Tu cuenta de bitamed fue aprobada",
           "Ya podés iniciar sesión: {url}\n"),
    "pt": ("Sua conta no bitamed foi aprovada",
           "Você já pode entrar: {url}\n"),
    "en": ("Your bitamed account was approved",
           "You can sign in now: {url}\n"),
}

_REJECTED = {
    "es": ("Tu solicitud en bitamed",
           "Tu solicitud de cuenta no fue aprobada.\n"),
    "pt": ("Sua solicitação no bitamed",
           "Sua solicitação de conta não foi aprovada.\n"),
    "en": ("Your bitamed request",
           "Your account request was not approved.\n"),
}


def _pick(table: dict, locale: str) -> tuple[str, str]:
    return table.get(locale) or table["es"]


def invitation_mail(
    *, to: str, locale: str, inviter: str, role: str, token: str, days: int
) -> Mail:
    subject, body = _pick(_INVITATION, locale)
    url = f"{settings.base_url}/invitations/accept?token={token}"
    inviter = " ".join(inviter.split())  # no line breaks from a display name
    return Mail(to, subject, body.format(
        inviter=inviter, role=role, url=url, token=token, days=days))


def approved_mail(*, to: str, locale: str) -> Mail:
    subject, body = _pick(_APPROVED, locale)
    return Mail(to, subject, body.format(url=f"{settings.base_url}/login"))


def rejected_mail(*, to: str, locale: str) -> Mail:
    subject, body = _pick(_REJECTED, locale)
    return Mail(to, subject, body)
