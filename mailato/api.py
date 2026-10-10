"""Library interface for sending email from Python code.

The command line stays the interactive, confirm-before-send tool. This module
is for services that build a message in memory and need a result object:

    from mailato.api import Attachment, Message, Settings, send

    settings = Settings.from_env()
    result = send(
        Message(
            to=["recipient@example.com"],
            subject="Report",
            text="Plain text body",
            html="<p>HTML body</p>",
            attachments=[Attachment("report.pdf", pdf_bytes, "application/pdf")],
        ),
        settings,
        idempotency_key="report-42",
    )

There is no ``--yes`` gate here: calling :func:`send` sends. The caller owns
the decision, and can restrict recipients with ``Settings.allowed_domains`` and
``Settings.max_recipients``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import Any

from .send_attachment import (
    DEFAULT_MAX_ATTACHMENT_MIB,
    DEFAULT_RESEND_ENDPOINT,
    DEFAULT_RETRIES,
    DEFAULT_SMTP_PORT,
    DEFAULT_SMTP_SECURITY,
    DEFAULT_SMTP_TIMEOUT,
    RESEND_ENCODED_LIMIT_BYTES,
    RESEND_PROVIDER,
    SMTP_PROVIDER,
    SMTP_SECURITY_CHOICES,
    SUPPORTED_PROVIDERS,
    USER_AGENT,
    ConfigError,
    NetworkSendError,
    ResendAPIError,
    SendError,
    SMTPSendError,
    deliver_smtp_message,
    email_domain,
    encoded_size,
    format_bytes,
    parse_email_address,
    post_email,
)

__all__ = [
    "Attachment",
    "ConfigError",
    "Message",
    "NetworkSendError",
    "ResendAPIError",
    "SMTPSendError",
    "SMTPSettings",
    "SendError",
    "SendResult",
    "Settings",
    "build_mime_message",
    "build_resend_payload",
    "send",
]


@dataclass(frozen=True)
class Attachment:
    """A file held in memory.

    Set ``content_id`` to embed an image in the HTML body, referenced there as
    ``<img src="cid:CONTENT_ID">``. Inline images need an HTML body.
    """

    filename: str
    content: bytes
    content_type: str = "application/octet-stream"
    content_id: str | None = None


@dataclass(frozen=True)
class Message:
    to: Sequence[str]
    subject: str
    text: str
    html: str | None = None
    cc: Sequence[str] = ()
    bcc: Sequence[str] = ()
    reply_to: Sequence[str] = ()
    attachments: Sequence[Attachment] = ()


@dataclass(frozen=True)
class SMTPSettings:
    host: str
    port: int = DEFAULT_SMTP_PORT
    security: str = DEFAULT_SMTP_SECURITY
    user: str | None = None
    password: str | None = field(default=None, repr=False)
    timeout: int = DEFAULT_SMTP_TIMEOUT


@dataclass(frozen=True)
class Settings:
    mail_from: str
    provider: str = RESEND_PROVIDER
    resend_api_key: str | None = field(default=None, repr=False)
    resend_endpoint: str = DEFAULT_RESEND_ENDPOINT
    smtp: SMTPSettings | None = None
    retries: int = DEFAULT_RETRIES
    log_file: Path | None = None
    max_attachment_bytes: int = DEFAULT_MAX_ATTACHMENT_MIB * 1024 * 1024
    allowed_domains: Sequence[str] = ()
    max_recipients: int | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, **overrides: Any) -> Settings:
        """Read the same variables as the command line.

        ``MAILATO_PROVIDER``, ``MAIL_FROM``, ``RESEND_API_KEY``,
        ``RESEND_ENDPOINT``, ``SMTP_HOST``, ``SMTP_PORT``, ``SMTP_SECURITY``,
        ``SMTP_USER``, ``SMTP_PASSWORD``. Keyword arguments override them.
        """
        env = os.environ if env is None else env
        provider = (env.get("MAILATO_PROVIDER") or RESEND_PROVIDER).strip().lower()
        values: dict[str, Any] = {
            "mail_from": env.get("MAIL_FROM", ""),
            "provider": provider,
            "resend_api_key": env.get("RESEND_API_KEY") or None,
            "resend_endpoint": env.get("RESEND_ENDPOINT") or DEFAULT_RESEND_ENDPOINT,
        }
        if provider == SMTP_PROVIDER:
            raw_port = env.get("SMTP_PORT") or str(DEFAULT_SMTP_PORT)
            try:
                port = int(raw_port)
            except ValueError as exc:
                raise ConfigError("SMTP_PORT must be an integer.") from exc
            values["smtp"] = SMTPSettings(
                host=env.get("SMTP_HOST", ""),
                port=port,
                security=(env.get("SMTP_SECURITY") or DEFAULT_SMTP_SECURITY).strip().lower(),
                user=env.get("SMTP_USER") or None,
                password=env.get("SMTP_PASSWORD") or None,
            )
        values.update(overrides)
        return cls(**values)


@dataclass(frozen=True)
class SendResult:
    provider: str
    message_id: str | None
    attempts: int
    idempotency_key: str


def _clean_addresses(values: Sequence[str], *, field_name: str) -> list[str]:
    if isinstance(values, str):
        raise ConfigError(f"{field_name} must be a list of addresses, not a single string.")
    cleaned = [value.strip() for value in values if value and value.strip()]
    for address in cleaned:
        if "\n" in address or "\r" in address:
            raise ConfigError(f"Invalid {field_name} address.")
        parse_email_address(address, field_name=field_name)
    return cleaned


def _split_content_type(content_type: str) -> tuple[str, str]:
    maintype, _, subtype = content_type.partition("/")
    if not maintype or not subtype:
        raise ConfigError(f"Invalid attachment content type: {content_type}")
    return maintype, subtype


def _validate(message: Message, settings: Settings) -> None:
    if settings.provider not in SUPPORTED_PROVIDERS:
        raise ConfigError(
            f"Unsupported provider: {settings.provider}. "
            f"Use one of: {', '.join(SUPPORTED_PROVIDERS)}."
        )
    if not settings.mail_from:
        raise ConfigError("MAIL_FROM is not set.")
    parse_email_address(settings.mail_from, field_name="from")
    if settings.retries < 0:
        raise ConfigError("retries must be zero or greater.")

    to = _clean_addresses(message.to, field_name="to")
    cc = _clean_addresses(message.cc, field_name="cc")
    bcc = _clean_addresses(message.bcc, field_name="bcc")
    _clean_addresses(message.reply_to, field_name="reply-to")
    if not to:
        raise ConfigError("At least one to address is required.")
    for label, addresses in (("to", to), ("cc", cc), ("bcc", bcc)):
        if len(addresses) > 50:
            raise ConfigError(f"Resend accepts at most 50 {label} addresses.")

    recipients = to + cc + bcc
    if settings.max_recipients is not None and len(recipients) > settings.max_recipients:
        raise ConfigError(
            f"Recipient count {len(recipients)} exceeds max_recipients {settings.max_recipients}."
        )
    allowed = {domain.strip().lower().lstrip("@") for domain in settings.allowed_domains if domain}
    if allowed:
        for address in recipients:
            if email_domain(address) not in allowed:
                raise ConfigError(f"Recipient domain is not allowed: {address}")

    if not message.subject.strip():
        raise ConfigError("Subject is required.")
    if "\n" in message.subject or "\r" in message.subject:
        raise ConfigError("Subject must be a single line.")
    if not message.text.strip():
        raise ConfigError("A plain-text body is required, also when an HTML body is given.")

    total_encoded = 0
    content_ids: set[str] = set()
    for attachment in message.attachments:
        name = attachment.filename
        if not name or "/" in name or "\\" in name or "\n" in name or "\r" in name:
            raise ConfigError(f"Invalid attachment filename: {name!r}")
        _split_content_type(attachment.content_type)
        size = len(attachment.content)
        if size == 0:
            raise ConfigError(f"Attachment is empty: {name}")
        if size > settings.max_attachment_bytes:
            raise ConfigError(
                f"Attachment {name} is {format_bytes(size)}, over the configured "
                f"{format_bytes(settings.max_attachment_bytes)} per-file limit."
            )
        total_encoded += encoded_size(size)
        if attachment.content_id is not None:
            if message.html is None:
                raise ConfigError("Inline attachments (content_id) need an HTML body.")
            cid = attachment.content_id
            if not cid or any(char in cid for char in "<> \t\r\n"):
                raise ConfigError(f"Invalid content_id: {cid!r}")
            if cid in content_ids:
                raise ConfigError(f"Duplicate content_id: {cid}")
            content_ids.add(cid)
    if total_encoded > RESEND_ENCODED_LIMIT_BYTES:
        raise ConfigError(
            f"Attachments become about {format_bytes(total_encoded)} after Base64, "
            "over Resend's 40 MiB encoded email limit."
        )

    if settings.provider == RESEND_PROVIDER:
        if not settings.resend_api_key:
            raise ConfigError("RESEND_API_KEY is not set.")
    else:
        smtp = settings.smtp
        if smtp is None or not smtp.host:
            raise ConfigError("SMTP_HOST is not set.")
        if smtp.security not in SMTP_SECURITY_CHOICES:
            raise ConfigError(
                f"SMTP_SECURITY must be one of: {', '.join(SMTP_SECURITY_CHOICES)}."
            )


def build_resend_payload(message: Message, settings: Settings) -> dict[str, Any]:
    """Return the JSON body for Resend's ``POST /emails``."""
    payload: dict[str, Any] = {
        "from": settings.mail_from,
        "to": _clean_addresses(message.to, field_name="to"),
        "subject": message.subject,
        "text": message.text,
    }
    if message.html is not None:
        payload["html"] = message.html
    for key, values in (("cc", message.cc), ("bcc", message.bcc), ("reply_to", message.reply_to)):
        cleaned = _clean_addresses(values, field_name=key)
        if cleaned:
            payload[key] = cleaned
    attachments = []
    for attachment in message.attachments:
        item: dict[str, Any] = {
            "filename": attachment.filename,
            "content": base64.b64encode(attachment.content).decode("ascii"),
            "content_type": attachment.content_type,
        }
        if attachment.content_id is not None:
            item["content_id"] = attachment.content_id
        attachments.append(item)
    if attachments:
        payload["attachments"] = attachments
    return payload


def build_mime_message(message: Message, settings: Settings) -> EmailMessage:
    """Return the MIME message sent over SMTP.

    Layout: mixed( alternative( text, related( html, inline images ) ), files ).
    """
    mime = EmailMessage()
    mime["From"] = settings.mail_from
    mime["To"] = ", ".join(_clean_addresses(message.to, field_name="to"))
    cc = _clean_addresses(message.cc, field_name="cc")
    if cc:
        mime["Cc"] = ", ".join(cc)
    reply_to = _clean_addresses(message.reply_to, field_name="reply-to")
    if reply_to:
        mime["Reply-To"] = ", ".join(reply_to)
    mime["Subject"] = message.subject
    mime["Date"] = formatdate(localtime=False)
    mime["Message-ID"] = make_msgid(idstring="mailato")
    mime["X-Mailer"] = USER_AGENT
    mime.set_content(message.text)

    if message.html is not None:
        mime.add_alternative(message.html, subtype="html")
        html_part = mime.get_payload()[-1]
        for attachment in message.attachments:
            if attachment.content_id is None:
                continue
            maintype, subtype = _split_content_type(attachment.content_type)
            html_part.add_related(
                attachment.content,
                maintype=maintype,
                subtype=subtype,
                cid=f"<{attachment.content_id}>",
                filename=attachment.filename,
                disposition="inline",
            )

    for attachment in message.attachments:
        if attachment.content_id is not None:
            continue
        maintype, subtype = _split_content_type(attachment.content_type)
        mime.add_attachment(
            attachment.content,
            maintype=maintype,
            subtype=subtype,
            filename=attachment.filename,
        )
    return mime


def _append_log(
    settings: Settings,
    message: Message,
    *,
    status: str,
    attempts: int,
    email_id: str | None,
    audit_id: str | None,
    error: str | None,
) -> None:
    """Write the same sanitized record as the command line (`mailato logs` reads it)."""
    if settings.log_file is None:
        return
    log_file = settings.log_file.expanduser()
    log_file.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "timestamp": datetime.now(UTC).isoformat(),
        "status": status,
        "from": settings.mail_from,
        "to": list(message.to),
        "cc": list(message.cc),
        "bcc_count": len(message.bcc),
        "reply_to": list(message.reply_to),
        "subject": message.subject,
        "attachments": [
            {
                "filename": attachment.filename,
                "size_bytes": len(attachment.content),
                "sha256": hashlib.sha256(attachment.content).hexdigest(),
            }
            for attachment in message.attachments
        ],
        "attempts": attempts,
        "email_id": email_id,
        "audit_id": audit_id,
        "error": error,
    }
    with log_file.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def send(
    message: Message,
    settings: Settings,
    *,
    idempotency_key: str | None = None,
    audit_id: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> SendResult:
    """Send ``message`` and return the provider's message id.

    Raises :class:`ConfigError` for an invalid message or settings (nothing is
    sent) and :class:`SendError` when the provider refuses or cannot be
    reached after ``settings.retries`` retries; the error carries ``attempts``.

    ``idempotency_key`` is forwarded to Resend, which then ignores a repeated
    request with the same key for 24 hours. SMTP has no such protection: a
    retry after a lost acknowledgement can deliver twice.
    """
    _validate(message, settings)
    key = idempotency_key or f"mailato-{uuid.uuid4()}"

    if settings.provider == RESEND_PROVIDER:
        payload = build_resend_payload(message, settings)

        def attempt_once() -> dict[str, Any]:
            return post_email(
                settings.resend_endpoint,
                settings.resend_api_key or "",
                payload,
                idempotency_key=key,
            )

    else:
        smtp = settings.smtp
        assert smtp is not None
        mime = build_mime_message(message, settings)
        recipients = [*message.to, *message.cc, *message.bcc]

        def attempt_once() -> dict[str, Any]:
            return deliver_smtp_message(
                mime,
                mail_from=settings.mail_from,
                recipients=recipients,
                host=smtp.host,
                port=smtp.port,
                user=smtp.user,
                password=smtp.password,
                security=smtp.security,
                timeout=smtp.timeout,
            )

    attempts_allowed = settings.retries + 1
    attempt = 0
    while True:
        attempt += 1
        try:
            response = attempt_once()
            break
        except SendError as exc:
            if exc.retryable and attempt < attempts_allowed:
                sleep(min(2 ** (attempt - 1), 8))
                continue
            setattr(exc, "attempts", attempt)
            _append_log(
                settings,
                message,
                status="failed",
                attempts=attempt,
                email_id=None,
                audit_id=audit_id,
                error=str(exc),
            )
            raise

    message_id = response.get("id")
    message_id = str(message_id) if message_id else None
    _append_log(
        settings,
        message,
        status="success",
        attempts=attempt,
        email_id=message_id,
        audit_id=audit_id,
        error=None,
    )
    return SendResult(
        provider=settings.provider,
        message_id=message_id,
        attempts=attempt,
        idempotency_key=key,
    )
