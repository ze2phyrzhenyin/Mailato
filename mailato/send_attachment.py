"""Send local attachments through email delivery providers."""

from __future__ import annotations

import argparse
import base64
import glob
import hashlib
import json
import mimetypes
import os
import shutil
import smtplib
import ssl
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zipfile import ZIP_DEFLATED, ZipFile


DEFAULT_MAX_ATTACHMENT_MIB = 30
RESEND_ENCODED_LIMIT_BYTES = 40 * 1024 * 1024
DEFAULT_RESEND_ENDPOINT = "https://api.resend.com/emails"
DEFAULT_RETRIES = 2
RESEND_PROVIDER = "resend"
SMTP_PROVIDER = "smtp"
DEFAULT_PROVIDER = RESEND_PROVIDER
SUPPORTED_PROVIDERS = (RESEND_PROVIDER, SMTP_PROVIDER)
DEFAULT_SMTP_PORT = 465
DEFAULT_SMTP_SECURITY = "ssl"
SMTP_SECURITY_CHOICES = ("ssl", "starttls", "none")
DEFAULT_SMTP_TIMEOUT = 30
DEFAULT_CONFIG_FILE = Path.home() / ".mailato" / "config.json"
DEFAULT_LOG_FILE = Path.home() / ".mailato" / "send-log.jsonl"
USER_AGENT = "mailato/0.4"


class ConfigError(ValueError):
    """Raised when local configuration or CLI input is invalid."""


class SendError(ConfigError):
    """Raised when a send attempt fails."""

    retryable = False


class NetworkSendError(SendError):
    """Raised for network or TLS failures."""

    retryable = True


class ResendAPIError(SendError):
    """Raised for a structured Resend API error response."""

    def __init__(
        self,
        status_code: int,
        error_name: str,
        message: str,
        hint: str | None = None,
    ) -> None:
        self.status_code = status_code
        self.error_name = error_name
        self.message = message
        self.hint = hint
        super().__init__(str(self))

    @property
    def retryable(self) -> bool:
        if self.status_code >= 500:
            return True
        return self.error_name in {
            "application_error",
            "internal_server_error",
            "rate_limit_exceeded",
            "concurrent_idempotent_requests",
        }

    def __str__(self) -> str:
        parts = [f"Resend API error {self.status_code}"]
        if self.error_name:
            parts.append(self.error_name)
        if self.message:
            parts.append(self.message)
        text = ": ".join(parts)
        if self.hint:
            text = f"{text}\nHint: {self.hint}"
        return text


class SMTPSendError(SendError):
    """Raised for SMTP delivery failures."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        self._retryable = retryable
        super().__init__(message)

    @property
    def retryable(self) -> bool:
        return self._retryable


@dataclass(frozen=True)
class PreparedEmail:
    provider: str
    mail_from: str
    to: list[str]
    cc: list[str]
    bcc: list[str]
    reply_to: list[str]
    subject: str
    body: str
    attachment_paths: list[Path]
    attachments: list[tuple[Path, int]]
    max_bytes: int
    endpoint: str
    retries: int
    log_file: Path | None
    idempotency_key: str
    audit_id: str | None
    checksum: bool
    append_attachment_list: bool
    checksums: dict[str, str]
    cleanup_dirs: list[Path]
    smtp_host: str | None = None
    smtp_port: int | None = None
    smtp_user: str | None = None
    smtp_password: str | None = None
    smtp_security: str | None = None
    smtp_timeout: int = DEFAULT_SMTP_TIMEOUT


def parse_address_list(
    values: list[str] | None,
    *,
    field_name: str,
    required: bool = False,
    max_count: int | None = None,
) -> list[str]:
    addresses: list[str] = []
    for value in values or []:
        for item in value.split(","):
            item = item.strip()
            if item:
                addresses.append(item)

    if required and not addresses:
        raise ConfigError(f"At least one {field_name} address is required.")

    if max_count is not None and len(addresses) > max_count:
        raise ConfigError(f"Resend accepts at most {max_count} {field_name} addresses.")

    return addresses


def parse_recipients(values: list[str]) -> list[str]:
    return parse_address_list(values, field_name="to", required=True, max_count=50)


def encoded_size(raw_size: int) -> int:
    return ((raw_size + 2) // 3) * 4


def validate_attachment(path: Path, max_bytes: int) -> int:
    if not path.exists():
        raise ConfigError(f"Attachment does not exist: {path}")

    if not path.is_file():
        raise ConfigError(f"Attachment is not a regular file: {path}")

    size = path.stat().st_size
    if size == 0:
        raise ConfigError(f"Attachment is empty: {path}")

    if size > max_bytes:
        raise ConfigError(
            f"Attachment is {format_bytes(size)}, over the configured "
            f"{format_bytes(max_bytes)} per-file limit."
        )

    b64_size = encoded_size(size)
    if b64_size > RESEND_ENCODED_LIMIT_BYTES:
        raise ConfigError(
            f"Attachment becomes about {format_bytes(b64_size)} after Base64, "
            "over Resend's 40 MiB encoded email limit."
        )

    return size


def validate_attachments(paths: list[Path], max_bytes: int) -> list[tuple[Path, int]]:
    attachments: list[tuple[Path, int]] = []
    total_b64_size = 0
    for path in paths:
        size = validate_attachment(path, max_bytes)
        attachments.append((path, size))
        total_b64_size += encoded_size(size)

    if total_b64_size > RESEND_ENCODED_LIMIT_BYTES:
        raise ConfigError(
            f"Attachments become about {format_bytes(total_b64_size)} after Base64, "
            "over Resend's 40 MiB encoded email limit."
        )

    return attachments


def load_json_file(path: Path, *, label: str) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"{label} does not exist: {path}")

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{label} is not valid JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise ConfigError(f"{label} must be a JSON object.")

    return data


def load_config(path: Path | None, *, disabled: bool = False) -> dict[str, Any]:
    if disabled:
        return {}

    config_path = path or DEFAULT_CONFIG_FILE
    config_path = config_path.expanduser()
    if not config_path.exists():
        return {}

    return load_json_file(config_path, label="Config")


def read_body_from_source(body: str | None, body_file: Path | None) -> str:
    if body is not None and body_file is not None:
        raise ConfigError("Provide either body or body_file, not both.")

    if body_file is not None:
        if not body_file.is_file():
            raise ConfigError(f"Body file does not exist: {body_file}")
        return body_file.read_text(encoding="utf-8")

    if body is None:
        raise ConfigError("Provide --body, --body-file, or manifest body/body_file.")

    return body


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def render_body(email: PreparedEmail) -> str:
    if not email.append_attachment_list and not email.checksum:
        return email.body

    lines = ["", "Attachments:"]
    for attachment_path, attachment_size in email.attachments:
        line = f"- {attachment_path.name} ({format_bytes(attachment_size)})"
        checksum = email.checksums.get(str(attachment_path))
        if checksum:
            line = f"{line}, sha256: {checksum}"
        lines.append(line)

    return email.body.rstrip() + "\n" + "\n".join(lines) + "\n"


def build_payload(
    *,
    mail_from: str,
    to: list[str],
    cc: list[str],
    bcc: list[str],
    reply_to: list[str],
    subject: str,
    body: str,
    attachment_paths: list[Path],
) -> dict[str, Any]:
    attachments = []
    for attachment_path in attachment_paths:
        attachment = base64.b64encode(attachment_path.read_bytes()).decode("ascii")
        attachments.append(
            {
                "filename": attachment_path.name,
                "content": attachment,
            }
        )

    payload: dict[str, Any] = {
        "from": mail_from,
        "to": to,
        "subject": subject,
        "text": body,
        "attachments": attachments,
    }

    if cc:
        payload["cc"] = cc
    if bcc:
        payload["bcc"] = bcc
    if reply_to:
        payload["reply_to"] = reply_to

    return payload


def post_email(
    endpoint: str,
    api_key: str,
    payload: dict[str, Any],
    *,
    idempotency_key: str | None = None,
    timeout: int = 30,
) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key

    request = Request(
        endpoint,
        data=body,
        method="POST",
        headers=headers,
    )

    try:
        with urlopen(request, timeout=timeout, context=create_ssl_context()) as response:
            response_body = response.read().decode("utf-8")
    except HTTPError as exc:
        raise parse_http_error(exc) from exc
    except URLError as exc:
        raise NetworkSendError(f"Could not reach Resend API: {exc.reason}") from exc
    except TimeoutError as exc:
        raise NetworkSendError("Timed out while contacting Resend API.") from exc

    if not response_body:
        return {}

    try:
        data = json.loads(response_body)
    except json.JSONDecodeError as exc:
        raise SendError("Resend returned a non-JSON response.") from exc

    if not isinstance(data, dict):
        raise SendError("Resend returned an unexpected response shape.")

    return data


def send_with_retries(
    endpoint: str,
    api_key: str,
    payload: dict[str, Any],
    *,
    retries: int,
    idempotency_key: str,
) -> tuple[dict[str, Any], int]:
    attempts_allowed = retries + 1
    for attempt in range(1, attempts_allowed + 1):
        try:
            return (
                post_email(
                    endpoint,
                    api_key,
                    payload,
                    idempotency_key=idempotency_key,
                ),
                attempt,
            )
        except SendError as exc:
            if not exc.retryable or attempt >= attempts_allowed:
                setattr(exc, "attempts", attempt)
                raise
            delay = min(2 ** (attempt - 1), 8)
            print(
                f"Send attempt {attempt} failed; retrying in {delay}s: {exc}",
                file=sys.stderr,
            )
            time.sleep(delay)

    raise SendError("Send failed without returning a response.")


def parse_email_address(address: str, *, field_name: str = "email") -> str:
    _, parsed = parseaddr(address)
    if "@" not in parsed:
        raise ConfigError(f"Invalid {field_name} address: {address}")
    return parsed


def build_smtp_message(email: PreparedEmail, *, body: str | None = None) -> EmailMessage:
    message = EmailMessage()
    message["From"] = email.mail_from
    message["To"] = ", ".join(email.to)
    if email.cc:
        message["Cc"] = ", ".join(email.cc)
    if email.reply_to:
        message["Reply-To"] = ", ".join(email.reply_to)
    message["Subject"] = email.subject
    message["Date"] = formatdate(localtime=False)
    message["Message-ID"] = make_msgid(idstring="mailato")
    message["X-Mailer"] = USER_AGENT
    message.set_content(body if body is not None else render_body(email))

    for attachment_path in email.attachment_paths:
        content_type, encoding = mimetypes.guess_type(attachment_path.name)
        if content_type is None or encoding is not None:
            maintype, subtype = "application", "octet-stream"
        else:
            maintype, subtype = content_type.split("/", 1)
        message.add_attachment(
            attachment_path.read_bytes(),
            maintype=maintype,
            subtype=subtype,
            filename=attachment_path.name,
        )

    return message


def send_smtp_email(email: PreparedEmail) -> dict[str, Any]:
    message = build_smtp_message(email)
    return deliver_smtp_message(
        message,
        mail_from=email.mail_from,
        recipients=email.to + email.cc + email.bcc,
        host=email.smtp_host,
        port=email.smtp_port,
        user=email.smtp_user,
        password=email.smtp_password,
        security=email.smtp_security,
        timeout=email.smtp_timeout,
    )


def deliver_smtp_message(
    message: EmailMessage,
    *,
    mail_from: str,
    recipients: list[str],
    host: str | None,
    port: int | None,
    user: str | None = None,
    password: str | None = None,
    security: str | None = None,
    timeout: int = DEFAULT_SMTP_TIMEOUT,
) -> dict[str, Any]:
    if not host:
        raise ConfigError("SMTP_HOST is not set.")
    if port is None:
        raise ConfigError("SMTP_PORT is not set.")
    if user and not password:
        raise ConfigError("SMTP_PASSWORD is not set.")
    if password and not user:
        raise ConfigError("SMTP_USER is not set.")

    from_addr = parse_email_address(mail_from, field_name="from")
    to_addrs = [parse_email_address(address, field_name="recipient") for address in recipients]
    context = create_ssl_context()
    security = security or DEFAULT_SMTP_SECURITY

    try:
        if security == "ssl":
            with smtplib.SMTP_SSL(host, port, timeout=timeout, context=context) as server:
                if user:
                    server.login(user, password or "")
                refused = server.send_message(message, from_addr=from_addr, to_addrs=to_addrs)
        else:
            with smtplib.SMTP(host, port, timeout=timeout) as server:
                server.ehlo()
                if security == "starttls":
                    server.starttls(context=context)
                    server.ehlo()
                if user:
                    server.login(user, password or "")
                refused = server.send_message(message, from_addr=from_addr, to_addrs=to_addrs)
    except smtplib.SMTPAuthenticationError as exc:
        code = getattr(exc, "smtp_code", "")
        suffix = f" ({code})" if code else ""
        raise SMTPSendError(f"SMTP authentication failed{suffix}.", retryable=False) from exc
    except smtplib.SMTPRecipientsRefused as exc:
        raise SMTPSendError("SMTP refused all recipients.", retryable=False) from exc
    except smtplib.SMTPResponseException as exc:
        code = int(getattr(exc, "smtp_code", 0) or 0)
        retryable = 400 <= code < 500
        label = f"SMTP server returned {code}" if code else "SMTP server rejected the message"
        raise SMTPSendError(f"{label}.", retryable=retryable) from exc
    except (TimeoutError, OSError, smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected) as exc:
        raise SMTPSendError(f"Could not reach SMTP server: {exc}", retryable=True) from exc
    except smtplib.SMTPException as exc:
        raise SMTPSendError(f"SMTP send failed: {exc}", retryable=False) from exc

    if refused:
        raise SMTPSendError("SMTP refused one or more recipients.", retryable=False)

    return {"id": message["Message-ID"]}


def send_smtp_with_retries(email: PreparedEmail) -> tuple[dict[str, Any], int]:
    attempts_allowed = email.retries + 1
    for attempt in range(1, attempts_allowed + 1):
        try:
            return send_smtp_email(email), attempt
        except SendError as exc:
            if not exc.retryable or attempt >= attempts_allowed:
                setattr(exc, "attempts", attempt)
                raise
            delay = min(2 ** (attempt - 1), 8)
            print(
                f"SMTP send attempt {attempt} failed; retrying in {delay}s: {exc}",
                file=sys.stderr,
            )
            time.sleep(delay)

    raise SendError("SMTP send failed without returning a response.")


def create_ssl_context() -> ssl.SSLContext:
    try:
        import certifi
    except ImportError:
        return ssl.create_default_context()

    return ssl.create_default_context(cafile=certifi.where())


def parse_http_error(exc: HTTPError) -> ResendAPIError:
    raw_body = exc.read().decode("utf-8", errors="replace")
    error_name = ""
    message = ""

    if raw_body:
        try:
            data = json.loads(raw_body)
        except json.JSONDecodeError:
            data = None

        if isinstance(data, dict):
            error_name = str(data.get("name") or data.get("type") or "")
            message = str(data.get("message") or data.get("error") or "")

    if not message:
        message = str(exc.reason or "request failed")

    return ResendAPIError(
        exc.code,
        error_name,
        message,
        hint_for_resend_error(exc.code, error_name, message),
    )


def hint_for_resend_error(status_code: int, error_name: str, message: str) -> str | None:
    normalized = f"{error_name} {message}".lower()
    if "testing emails" in normalized:
        return (
            "Your Resend account is still in testing mode. Verify a sending domain "
            "or send only to the account owner's email address."
        )
    if "domain is not verified" in normalized or "add and verify your domain" in normalized:
        return "Verify the MAIL_FROM domain in Resend, then retry."
    if error_name == "invalid_api_key" or status_code == 401:
        return "Check the API key stored in Keychain and rerun setup_resend_env.sh if needed."
    if error_name == "invalid_from_address":
        return 'MAIL_FROM must look like "Name <sender@verified-domain.com>".'
    if error_name == "invalid_attachment":
        return "Check that every attachment has Base64 content and is within Resend limits."
    if error_name in {"monthly_quota_exceeded", "daily_quota_exceeded"}:
        return "Your Resend quota is exhausted; wait for reset or upgrade the plan."
    if error_name == "rate_limit_exceeded":
        return "Resend rate limited the request; retry later or reduce send frequency."
    if status_code >= 500:
        return "Resend returned a server error; check Resend status and retry later."
    return None


def format_bytes(size: int) -> str:
    units = ("bytes", "KiB", "MiB", "GiB")
    value = float(size)
    unit = units[0]
    for unit in units:
        if value < 1024 or unit == units[-1]:
            break
        value /= 1024

    if unit == "bytes":
        return f"{size} bytes"
    return f"{value:.1f} {unit}"


def attachment_records(email: PreparedEmail) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for path, size in email.attachments:
        record: dict[str, Any] = {
            "path": str(path),
            "filename": path.name,
            "size_bytes": size,
        }
        checksum = email.checksums.get(str(path))
        if checksum:
            record["sha256"] = checksum
        records.append(record)
    return records


def preview_dict(email: PreparedEmail) -> dict[str, Any]:
    total_size = sum(size for _, size in email.attachments)
    total_b64_size = sum(encoded_size(size) for _, size in email.attachments)
    data: dict[str, Any] = {
        "status": "preview",
        "provider": email.provider,
        "from": email.mail_from,
        "to": email.to,
        "cc": email.cc,
        "bcc_count": len(email.bcc),
        "reply_to": email.reply_to,
        "subject": email.subject,
        "attachments": attachment_records(email),
        "total_raw_size_bytes": total_size,
        "approx_base64_size_bytes": total_b64_size,
        "per_file_raw_limit_bytes": email.max_bytes,
        "audit_id": email.audit_id,
        "body": "hidden",
    }
    if email.provider == SMTP_PROVIDER:
        data["smtp"] = {
            "host": email.smtp_host,
            "port": email.smtp_port,
            "security": email.smtp_security,
            "user_configured": bool(email.smtp_user),
        }
    return data


def print_json(data: dict[str, Any]) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))


def print_preview(email: PreparedEmail) -> None:
    provider_label = "SMTP" if email.provider == SMTP_PROVIDER else "Resend"
    print(f"Ready to send via {provider_label}:")
    print(f"  From: {email.mail_from}")
    if email.provider == SMTP_PROVIDER:
        print(f"  SMTP: {email.smtp_host}:{email.smtp_port} ({email.smtp_security})")
    print(f"  To: {', '.join(email.to)}")
    if email.cc:
        print(f"  Cc: {', '.join(email.cc)}")
    if email.bcc:
        print(f"  Bcc: {len(email.bcc)} address(es) hidden")
    if email.reply_to:
        print(f"  Reply-To: {', '.join(email.reply_to)}")
    print(f"  Subject: {email.subject}")
    if email.audit_id:
        print(f"  Audit ID: {email.audit_id}")
    print("  Attachments:")
    for attachment_path, attachment_size in email.attachments:
        checksum = email.checksums.get(str(attachment_path))
        suffix = f", sha256: {checksum}" if checksum else ""
        print(f"    - {attachment_path} ({format_bytes(attachment_size)}{suffix})")
    total_size = sum(size for _, size in email.attachments)
    total_b64_size = sum(encoded_size(size) for _, size in email.attachments)
    print(f"  Total raw attachment size: {format_bytes(total_size)}")
    print(f"  Approx Base64 attachment size: {format_bytes(total_b64_size)}")
    print(f"  Per-file raw attachment limit: {format_bytes(email.max_bytes)}")
    print("  Body: hidden")


def append_send_log(
    log_file: Path | None,
    *,
    status: str,
    email: PreparedEmail,
    attempts: int,
    email_id: str | None = None,
    error: str | None = None,
) -> None:
    if log_file is None:
        return

    log_file = log_file.expanduser()
    log_file.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "timestamp": datetime.now(UTC).isoformat(),
        "status": status,
        "from": email.mail_from,
        "to": email.to,
        "cc": email.cc,
        "bcc_count": len(email.bcc),
        "reply_to": email.reply_to,
        "subject": email.subject,
        "attachments": [
            {
                key: value
                for key, value in record.items()
                if key in {"filename", "size_bytes", "sha256"}
            }
            for record in attachment_records(email)
        ],
        "attempts": attempts,
        "email_id": email_id,
        "audit_id": email.audit_id,
        "error": error,
    }
    with log_file.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def load_manifest(path: Path) -> dict[str, Any]:
    return load_json_file(path, label="Manifest")


def manifest_list(value: Any, *, field_name: str) -> list[str] | None:
    if value is None:
        return None

    if isinstance(value, str):
        return [value]

    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return value

    raise ConfigError(f"Manifest field {field_name!r} must be a string or string list.")


def manifest_string(value: Any, *, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(f"Manifest field {field_name!r} must be a string.")
    return value


def manifest_number(value: Any, *, field_name: str) -> float | None:
    if value is None:
        return None
    if not isinstance(value, int | float):
        raise ConfigError(f"Manifest field {field_name!r} must be a number.")
    return float(value)


def manifest_bool(value: Any, *, field_name: str) -> bool | None:
    if value is None:
        return None
    if not isinstance(value, bool):
        raise ConfigError(f"Manifest field {field_name!r} must be a boolean.")
    return value


def parse_optional_int(value: Any, *, field_name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ConfigError(f"{field_name} must be an integer.")
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{field_name} must be an integer.") from exc
    return result


def first_present(*values: Any, default: Any = None) -> Any:
    for value in values:
        if value is not None:
            return value
    return default


def resolve_paths(values: list[str], *, base_dir: Path, expand_globs: bool = True) -> list[Path]:
    paths: list[Path] = []
    for value in values:
        expanded_value = os.path.expanduser(value)
        has_magic = glob.has_magic(expanded_value)
        if has_magic and expand_globs:
            pattern_path = Path(expanded_value)
            pattern = str(pattern_path if pattern_path.is_absolute() else base_dir / expanded_value)
            matches = sorted(glob.glob(pattern, recursive=True))
            if not matches:
                raise ConfigError(f"File pattern did not match anything: {value}")
            paths.extend(Path(match).resolve() for match in matches)
        else:
            path = Path(expanded_value)
            if not path.is_absolute():
                path = base_dir / path
            paths.append(path.resolve())
    return paths


def optional_path(value: str | None, *, base_dir: Path) -> Path | None:
    if value is None:
        return None
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    return path.resolve()


def choose(cli_value: Any, manifest_value: Any, default: Any = None) -> Any:
    return first_present(cli_value, manifest_value, default=default)


def normalize_extensions(values: list[str]) -> set[str]:
    extensions = set()
    for value in values:
        value = value.strip().lower()
        if not value:
            continue
        if not value.startswith("."):
            value = "." + value
        extensions.add(value)
    return extensions


def email_domain(address: str) -> str:
    return parse_email_address(address).rsplit("@", 1)[1].lower()


def enforce_policies(
    *,
    to: list[str],
    cc: list[str],
    bcc: list[str],
    attachments: list[tuple[Path, int]],
    allowed_domains: list[str],
    allowed_extensions: list[str],
    max_recipients: int | None,
) -> None:
    recipients = to + cc + bcc
    if max_recipients is not None and len(recipients) > max_recipients:
        raise ConfigError(
            f"Recipient count is {len(recipients)}, over configured max_recipients={max_recipients}."
        )

    domains = {domain.lower().lstrip("@") for domain in allowed_domains if domain.strip()}
    if domains:
        for recipient in recipients:
            domain = email_domain(recipient)
            if domain not in domains:
                raise ConfigError(
                    f"Recipient domain {domain!r} is not allowed. Allowed domains: {', '.join(sorted(domains))}."
                )

    extensions = normalize_extensions(allowed_extensions)
    if extensions:
        for path, _ in attachments:
            if path.suffix.lower() not in extensions:
                raise ConfigError(
                    f"Attachment extension {path.suffix or '<none>'!r} is not allowed for {path.name}."
                )


def create_zip_attachment(sources: list[Path], *, zip_name: str | None) -> tuple[Path, Path]:
    if not sources:
        raise ConfigError("At least one --zip source is required.")

    if zip_name is None:
        zip_name = sources[0].stem + ".zip" if len(sources) == 1 else "mailato-attachments.zip"
    if not zip_name.endswith(".zip"):
        zip_name += ".zip"

    temp_dir = Path(tempfile.mkdtemp(prefix="mailato-zip-"))
    zip_path = temp_dir / zip_name
    with ZipFile(zip_path, "w", compression=ZIP_DEFLATED) as archive:
        for source in sources:
            if not source.exists():
                raise ConfigError(f"Zip source does not exist: {source}")
            if source.is_file():
                archive.write(source, arcname=source.name)
            elif source.is_dir():
                files = sorted(path for path in source.rglob("*") if path.is_file())
                if not files:
                    raise ConfigError(f"Zip source directory is empty: {source}")
                for file_path in files:
                    archive.write(file_path, arcname=str(Path(source.name) / file_path.relative_to(source)))
            else:
                raise ConfigError(f"Zip source is not a file or directory: {source}")

    return zip_path.resolve(), temp_dir


def cleanup_prepared_email(email: PreparedEmail) -> None:
    for cleanup_dir in email.cleanup_dirs:
        shutil.rmtree(cleanup_dir, ignore_errors=True)


def prepare_email(args: argparse.Namespace) -> PreparedEmail:
    manifest_path = Path(args.manifest).expanduser().resolve() if args.manifest else None
    manifest = load_manifest(manifest_path) if manifest_path else {}
    manifest_base = manifest_path.parent if manifest_path else Path.cwd()
    config_path = Path(args.config).expanduser().resolve() if args.config else None
    config = load_config(config_path, disabled=args.no_config)

    cli_base = Path.cwd()
    to_values = first_present(
        args.to,
        manifest_list(manifest.get("to"), field_name="to"),
        manifest_list(config.get("default_to"), field_name="default_to"),
    )
    cc_values = first_present(args.cc, manifest_list(manifest.get("cc"), field_name="cc"), [])
    bcc_values = first_present(args.bcc, manifest_list(manifest.get("bcc"), field_name="bcc"), [])
    reply_to_values = first_present(
        args.reply_to,
        manifest_list(manifest.get("reply_to"), field_name="reply_to"),
        manifest_list(config.get("reply_to"), field_name="reply_to"),
        [os.environ["MAIL_REPLY_TO"]] if os.environ.get("MAIL_REPLY_TO") else None,
        default=[],
    )

    subject = first_present(
        args.subject,
        manifest_string(manifest.get("subject"), field_name="subject"),
    )
    if not subject:
        raise ConfigError("Provide --subject or manifest subject.")

    body_source = choose(args.body, manifest_string(manifest.get("body"), field_name="body"))

    if args.body is not None:
        body_file = None
    elif args.body_file is not None:
        body_file = optional_path(args.body_file, base_dir=cli_base)
    else:
        body_file_value = manifest_string(manifest.get("body_file"), field_name="body_file")
        body_file = optional_path(body_file_value, base_dir=manifest_base)

    file_values = first_present(
        args.file,
        manifest_list(
            manifest.get("files", manifest.get("file")),
            field_name="files",
        ),
        default=[],
    )

    file_base = cli_base if args.file is not None else manifest_base
    attachment_paths = resolve_paths(file_values, base_dir=file_base)

    cleanup_dirs: list[Path] = []
    zip_values = first_present(
        args.zip,
        manifest_list(manifest.get("zip"), field_name="zip"),
        default=[],
    )
    if zip_values:
        zip_base = cli_base if args.zip is not None else manifest_base
        zip_sources = resolve_paths(zip_values, base_dir=zip_base)
        zip_name = first_present(
            args.zip_name,
            manifest_string(manifest.get("zip_name"), field_name="zip_name"),
        )
        zip_path, cleanup_dir = create_zip_attachment(zip_sources, zip_name=zip_name)
        attachment_paths.append(zip_path)
        cleanup_dirs.append(cleanup_dir)

    max_mb = first_present(
        args.max_mb,
        manifest_number(manifest.get("max_mb"), field_name="max_mb"),
        manifest_number(config.get("max_mb"), field_name="max_mb"),
        default=DEFAULT_MAX_ATTACHMENT_MIB,
    )
    if max_mb <= 0:
        raise ConfigError("--max-mb / manifest max_mb must be greater than 0.")

    retries = first_present(
        args.retries,
        manifest_number(manifest.get("retries"), field_name="retries"),
        manifest_number(config.get("retries"), field_name="retries"),
        default=DEFAULT_RETRIES,
    )
    retries = int(retries)
    if retries < 0:
        raise ConfigError("--retries / manifest retries cannot be negative.")

    provider = first_present(
        args.provider,
        manifest_string(manifest.get("provider"), field_name="provider"),
        manifest_string(config.get("provider"), field_name="provider"),
        os.environ.get("MAILATO_PROVIDER"),
        default=DEFAULT_PROVIDER,
    )
    provider = str(provider).lower()
    if provider not in SUPPORTED_PROVIDERS:
        raise ConfigError(
            f"Unsupported provider {provider!r}. Supported providers: {', '.join(SUPPORTED_PROVIDERS)}."
        )

    endpoint = first_present(
        args.endpoint,
        manifest_string(manifest.get("endpoint"), field_name="endpoint"),
        manifest_string(config.get("endpoint"), field_name="endpoint"),
        os.environ.get("RESEND_ENDPOINT", DEFAULT_RESEND_ENDPOINT),
    )

    smtp_host = first_present(
        args.smtp_host,
        manifest_string(manifest.get("smtp_host"), field_name="smtp_host"),
        manifest_string(config.get("smtp_host"), field_name="smtp_host"),
        os.environ.get("SMTP_HOST"),
    )
    smtp_user = first_present(
        args.smtp_user,
        manifest_string(manifest.get("smtp_user"), field_name="smtp_user"),
        manifest_string(config.get("smtp_user"), field_name="smtp_user"),
        os.environ.get("SMTP_USER"),
    )
    smtp_security = first_present(
        args.smtp_security,
        manifest_string(manifest.get("smtp_security"), field_name="smtp_security"),
        manifest_string(config.get("smtp_security"), field_name="smtp_security"),
        os.environ.get("SMTP_SECURITY"),
        default=DEFAULT_SMTP_SECURITY,
    )
    smtp_security = str(smtp_security).lower()
    if smtp_security not in SMTP_SECURITY_CHOICES:
        raise ConfigError(
            f"Unsupported smtp_security {smtp_security!r}. "
            f"Supported values: {', '.join(SMTP_SECURITY_CHOICES)}."
        )
    smtp_port = parse_optional_int(
        first_present(
            args.smtp_port,
            manifest_number(manifest.get("smtp_port"), field_name="smtp_port"),
            manifest_number(config.get("smtp_port"), field_name="smtp_port"),
            os.environ.get("SMTP_PORT"),
            default=465 if smtp_security == "ssl" else 587,
        ),
        field_name="SMTP_PORT",
    )
    smtp_timeout = parse_optional_int(
        first_present(
            args.smtp_timeout,
            manifest_number(manifest.get("smtp_timeout"), field_name="smtp_timeout"),
            manifest_number(config.get("smtp_timeout"), field_name="smtp_timeout"),
            os.environ.get("SMTP_TIMEOUT"),
            default=DEFAULT_SMTP_TIMEOUT,
        ),
        field_name="SMTP_TIMEOUT",
    )
    if smtp_port is not None and smtp_port <= 0:
        raise ConfigError("SMTP_PORT must be greater than 0.")
    if smtp_timeout is None or smtp_timeout <= 0:
        raise ConfigError("SMTP_TIMEOUT must be greater than 0.")
    if provider == SMTP_PROVIDER and not smtp_host:
        raise ConfigError("SMTP_HOST is required when provider is smtp.")

    log_file: Path | None
    if args.no_log:
        log_file = None
    else:
        if args.log_file is not None:
            log_file = Path(args.log_file).expanduser()
        else:
            manifest_log_file = manifest_string(manifest.get("log_file"), field_name="log_file")
            log_file = (
                optional_path(manifest_log_file, base_dir=manifest_base)
                if manifest_log_file is not None
                else Path(
                    first_present(
                        manifest_string(config.get("log_file"), field_name="log_file"),
                        default=str(DEFAULT_LOG_FILE),
                    )
                ).expanduser()
            )

    mail_from = first_present(
        os.environ.get("MAIL_FROM"),
        manifest_string(config.get("mail_from"), field_name="mail_from"),
    )
    if not mail_from:
        raise ConfigError("MAIL_FROM is not set.")

    max_bytes = int(float(max_mb) * 1024 * 1024)
    attachments = validate_attachments(attachment_paths, max_bytes)
    to = parse_address_list(to_values, field_name="to", required=True, max_count=50)
    cc = parse_address_list(cc_values, field_name="cc")
    bcc = parse_address_list(bcc_values, field_name="bcc")
    reply_to = parse_address_list(reply_to_values, field_name="reply-to")

    allowed_domains = first_present(
        args.allow_domain,
        manifest_list(manifest.get("allowed_domains"), field_name="allowed_domains"),
        manifest_list(config.get("allowed_domains"), field_name="allowed_domains"),
        default=[],
    )
    allowed_extensions = first_present(
        args.allow_extension,
        manifest_list(manifest.get("allowed_extensions"), field_name="allowed_extensions"),
        manifest_list(config.get("allowed_extensions"), field_name="allowed_extensions"),
        default=[],
    )
    max_recipients_value = first_present(
        args.max_recipients,
        manifest_number(manifest.get("max_recipients"), field_name="max_recipients"),
        manifest_number(config.get("max_recipients"), field_name="max_recipients"),
    )
    max_recipients = int(max_recipients_value) if max_recipients_value is not None else None
    enforce_policies(
        to=to,
        cc=cc,
        bcc=bcc,
        attachments=attachments,
        allowed_domains=allowed_domains,
        allowed_extensions=allowed_extensions,
        max_recipients=max_recipients,
    )

    checksum = bool(
        first_present(
            True if args.checksum else None,
            manifest_bool(manifest.get("checksum"), field_name="checksum"),
            manifest_bool(config.get("checksum"), field_name="checksum"),
            default=False,
        )
    )
    append_attachment_list = bool(
        first_present(
            True if args.append_attachment_list else None,
            manifest_bool(manifest.get("append_attachment_list"), field_name="append_attachment_list"),
            manifest_bool(config.get("append_attachment_list"), field_name="append_attachment_list"),
            default=False,
        )
    )
    checksums = {str(path): sha256_file(path) for path, _ in attachments} if checksum else {}

    return PreparedEmail(
        provider=provider,
        mail_from=mail_from,
        to=to,
        cc=cc,
        bcc=bcc,
        reply_to=reply_to,
        subject=subject,
        body=read_body_from_source(body_source, body_file),
        attachment_paths=attachment_paths,
        attachments=attachments,
        max_bytes=max_bytes,
        endpoint=endpoint,
        retries=retries,
        log_file=log_file,
        idempotency_key=args.idempotency_key or f"mailato-{uuid.uuid4()}",
        audit_id=first_present(
            args.audit_id,
            manifest_string(manifest.get("audit_id"), field_name="audit_id"),
        ),
        checksum=checksum,
        append_attachment_list=append_attachment_list,
        checksums=checksums,
        cleanup_dirs=cleanup_dirs,
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        smtp_user=smtp_user,
        smtp_password=os.environ.get("SMTP_PASSWORD"),
        smtp_security=smtp_security,
        smtp_timeout=smtp_timeout,
    )


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Send plain-text email, optionally with local attachments, through Resend or SMTP. MAIL_FROM must be set in the environment."
    )
    parser.add_argument(
        "--manifest",
        help="Read send options from a JSON manifest. CLI options override manifest values.",
    )
    parser.add_argument(
        "--config",
        help=f"Read defaults and policy from a JSON config file. Default: {DEFAULT_CONFIG_FILE}.",
    )
    parser.add_argument(
        "--no-config",
        action="store_true",
        help="Do not read the default Mailato config file.",
    )
    parser.add_argument(
        "--provider",
        choices=SUPPORTED_PROVIDERS,
        help=f"Delivery provider. Default: {DEFAULT_PROVIDER}.",
    )
    parser.add_argument("--smtp-host", help="SMTP server hostname, e.g. ssl0.ovh.net.")
    parser.add_argument("--smtp-port", type=int, help="SMTP server port. Default: 465 for ssl, 587 otherwise.")
    parser.add_argument("--smtp-user", help="SMTP login username. SMTP_PASSWORD is read only from the environment.")
    parser.add_argument(
        "--smtp-security",
        choices=SMTP_SECURITY_CHOICES,
        help="SMTP transport security. Default: ssl.",
    )
    parser.add_argument(
        "--smtp-timeout",
        type=int,
        help=f"SMTP connection timeout in seconds. Default: {DEFAULT_SMTP_TIMEOUT}.",
    )
    parser.add_argument(
        "--to",
        action="append",
        help="Recipient email. Repeat or separate multiple recipients with commas.",
    )
    parser.add_argument(
        "--cc",
        action="append",
        help="Cc email. Repeat or separate multiple recipients with commas.",
    )
    parser.add_argument(
        "--bcc",
        action="append",
        help="Bcc email. Repeat or separate multiple recipients with commas.",
    )
    parser.add_argument(
        "--reply-to",
        action="append",
        help="Reply-To email. Repeat or separate multiple addresses with commas.",
    )
    parser.add_argument("--subject", help="Email subject.")
    parser.add_argument("--body", help="Plain-text email body.")
    parser.add_argument(
        "--body-file",
        help="Read the plain-text email body from a UTF-8 file.",
    )
    parser.add_argument(
        "--file",
        action="append",
        help="Optional path or glob pattern for a local attachment. Repeat for multiple attachments.",
    )
    parser.add_argument(
        "--zip",
        action="append",
        help="File or directory to zip and attach. Repeat for multiple sources.",
    )
    parser.add_argument(
        "--zip-name",
        help="Filename for the generated zip attachment.",
    )
    parser.add_argument(
        "--max-mb",
        type=float,
        help=f"Maximum raw attachment size per file in MiB. Default: {DEFAULT_MAX_ATTACHMENT_MIB}.",
    )
    parser.add_argument(
        "--retries",
        type=int,
        help=f"Retry count for transient send failures. Default: {DEFAULT_RETRIES}.",
    )
    parser.add_argument(
        "--log-file",
        help=f"Sanitized JSONL send log path. Default: {DEFAULT_LOG_FILE}.",
    )
    parser.add_argument(
        "--no-log",
        action="store_true",
        help="Disable sanitized send logging.",
    )
    parser.add_argument(
        "--idempotency-key",
        help="Optional Resend Idempotency-Key header. Auto-generated by default.",
    )
    parser.add_argument(
        "--audit-id",
        help="Optional audit id written to sanitized logs and JSON output.",
    )
    parser.add_argument(
        "--checksum",
        action="store_true",
        help="Compute SHA-256 checksums for attachments and include them in preview/logs.",
    )
    parser.add_argument(
        "--append-attachment-list",
        action="store_true",
        help="Append attachment names, sizes, and checksums to the outgoing email body.",
    )
    parser.add_argument(
        "--allow-domain",
        action="append",
        help="Allow sending only to this recipient domain. Repeat for multiple domains.",
    )
    parser.add_argument(
        "--allow-extension",
        action="append",
        help="Allow only this attachment extension. Repeat for multiple extensions.",
    )
    parser.add_argument(
        "--max-recipients",
        type=int,
        help="Maximum total number of To/Cc/Bcc recipients.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print preview or send result as JSON.",
    )
    parser.add_argument(
        "--dry-run-json",
        action="store_true",
        help="Print the dry-run preview as JSON and exit successfully without sending.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Actually send the email after printing the preview.",
    )
    parser.add_argument(
        "--endpoint",
        help=argparse.SUPPRESS,
    )
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    email: PreparedEmail | None = None
    try:
        args = parse_args(argv)
        email = prepare_email(args)

        if args.dry_run_json:
            print_json(preview_dict(email))
            return 0

        if args.json and not args.yes:
            print_json(preview_dict(email))
        elif not args.json:
            print_preview(email)

        if not args.yes:
            if not args.json:
                print("Not sent. Add --yes to send this email.")
            return 2

        try:
            if email.provider == SMTP_PROVIDER:
                response, attempts = send_smtp_with_retries(email)
            else:
                api_key = os.environ.get("RESEND_API_KEY")
                if not api_key:
                    raise ConfigError("RESEND_API_KEY is not set.")

                payload = build_payload(
                    mail_from=email.mail_from,
                    to=email.to,
                    cc=email.cc,
                    bcc=email.bcc,
                    reply_to=email.reply_to,
                    subject=email.subject,
                    body=render_body(email),
                    attachment_paths=email.attachment_paths,
                )
                response, attempts = send_with_retries(
                    email.endpoint,
                    api_key,
                    payload,
                    retries=email.retries,
                    idempotency_key=email.idempotency_key,
                )
        except SendError as exc:
            attempts = int(getattr(exc, "attempts", email.retries + 1))
            append_send_log(
                email.log_file,
                status="failure",
                email=email,
                attempts=attempts,
                error=str(exc),
            )
            raise

        email_id = response.get("id")
        append_send_log(
            email.log_file,
            status="success",
            email=email,
            attempts=attempts,
            email_id=str(email_id) if email_id else None,
        )
        if email_id:
            if args.json:
                result = preview_dict(email)
                result.update(
                    {
                        "status": "sent",
                        "email_id": email_id,
                        "attempts": attempts,
                    }
                )
                print_json(result)
            else:
                if email.provider == SMTP_PROVIDER:
                    print(f"Sent via SMTP. Message-ID: {email_id}")
                else:
                    print(f"Sent. Resend email id: {email_id}")
        else:
            if args.json:
                result = preview_dict(email)
                result.update({"status": "sent", "email_id": None, "attempts": attempts})
                print_json(result)
            else:
                if email.provider == SMTP_PROVIDER:
                    print("Sent via SMTP.")
                else:
                    print("Sent. Resend did not return an email id.")
        return 0
    except ConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        if email is not None:
            cleanup_prepared_email(email)


def main_entry() -> None:
    raise SystemExit(main(sys.argv[1:]))


if __name__ == "__main__":
    main_entry()
