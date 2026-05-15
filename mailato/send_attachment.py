"""Send local attachments through the Resend API."""

from __future__ import annotations

import argparse
import base64
import json
import os
import ssl
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


DEFAULT_MAX_ATTACHMENT_MIB = 25
RESEND_ENCODED_LIMIT_BYTES = 40 * 1024 * 1024
DEFAULT_RESEND_ENDPOINT = "https://api.resend.com/emails"
DEFAULT_RETRIES = 2
DEFAULT_LOG_FILE = Path.home() / ".mailato" / "send-log.jsonl"
USER_AGENT = "mailato/0.2"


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


@dataclass(frozen=True)
class PreparedEmail:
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
    if not paths:
        raise ConfigError("At least one attachment is required.")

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


def print_preview(email: PreparedEmail) -> None:
    print("Ready to send via Resend:")
    print(f"  From: {email.mail_from}")
    print(f"  To: {', '.join(email.to)}")
    if email.cc:
        print(f"  Cc: {', '.join(email.cc)}")
    if email.bcc:
        print(f"  Bcc: {', '.join(email.bcc)}")
    if email.reply_to:
        print(f"  Reply-To: {', '.join(email.reply_to)}")
    print(f"  Subject: {email.subject}")
    print("  Attachments:")
    for attachment_path, attachment_size in email.attachments:
        print(f"    - {attachment_path} ({format_bytes(attachment_size)})")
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
            {"filename": path.name, "size_bytes": size}
            for path, size in email.attachments
        ],
        "attempts": attempts,
        "email_id": email_id,
        "error": error,
    }
    with log_file.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def load_manifest(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"Manifest does not exist: {path}")

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Manifest is not valid JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise ConfigError("Manifest must be a JSON object.")

    return data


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


def resolve_paths(values: list[str], *, base_dir: Path) -> list[Path]:
    paths = []
    for value in values:
        path = Path(value).expanduser()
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
    return cli_value if cli_value is not None else manifest_value if manifest_value is not None else default


def prepare_email(args: argparse.Namespace) -> PreparedEmail:
    manifest_path = Path(args.manifest).expanduser().resolve() if args.manifest else None
    manifest = load_manifest(manifest_path) if manifest_path else {}
    manifest_base = manifest_path.parent if manifest_path else Path.cwd()

    cli_base = Path.cwd()
    to_values = choose(args.to, manifest_list(manifest.get("to"), field_name="to"))
    cc_values = choose(args.cc, manifest_list(manifest.get("cc"), field_name="cc"), [])
    bcc_values = choose(args.bcc, manifest_list(manifest.get("bcc"), field_name="bcc"), [])
    reply_to_values = choose(
        args.reply_to,
        manifest_list(manifest.get("reply_to"), field_name="reply_to"),
        [],
    )

    subject = choose(args.subject, manifest_string(manifest.get("subject"), field_name="subject"))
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

    file_values = choose(
        args.file,
        manifest_list(
            manifest.get("files", manifest.get("file")),
            field_name="files",
        ),
    )
    if not file_values:
        raise ConfigError("Provide at least one --file or manifest files entry.")

    file_base = cli_base if args.file is not None else manifest_base
    attachment_paths = resolve_paths(file_values, base_dir=file_base)

    max_mb = choose(
        args.max_mb,
        manifest_number(manifest.get("max_mb"), field_name="max_mb"),
        DEFAULT_MAX_ATTACHMENT_MIB,
    )
    if max_mb <= 0:
        raise ConfigError("--max-mb / manifest max_mb must be greater than 0.")

    retries = choose(
        args.retries,
        manifest_number(manifest.get("retries"), field_name="retries"),
        DEFAULT_RETRIES,
    )
    retries = int(retries)
    if retries < 0:
        raise ConfigError("--retries / manifest retries cannot be negative.")

    endpoint = choose(
        args.endpoint,
        manifest_string(manifest.get("endpoint"), field_name="endpoint"),
        os.environ.get("RESEND_ENDPOINT", DEFAULT_RESEND_ENDPOINT),
    )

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
                else DEFAULT_LOG_FILE
            )

    mail_from = os.environ.get("MAIL_FROM")
    if not mail_from:
        raise ConfigError("MAIL_FROM is not set.")

    max_bytes = int(float(max_mb) * 1024 * 1024)
    attachments = validate_attachments(attachment_paths, max_bytes)

    return PreparedEmail(
        mail_from=mail_from,
        to=parse_address_list(to_values, field_name="to", required=True, max_count=50),
        cc=parse_address_list(cc_values, field_name="cc"),
        bcc=parse_address_list(bcc_values, field_name="bcc"),
        reply_to=parse_address_list(reply_to_values, field_name="reply-to"),
        subject=subject,
        body=read_body_from_source(body_source, body_file),
        attachment_paths=attachment_paths,
        attachments=attachments,
        max_bytes=max_bytes,
        endpoint=endpoint,
        retries=retries,
        log_file=log_file,
        idempotency_key=args.idempotency_key or f"mailato-{uuid.uuid4()}",
    )


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Send local attachments through Resend. "
        "RESEND_API_KEY and MAIL_FROM must be set in the environment."
    )
    parser.add_argument(
        "--manifest",
        help="Read send options from a JSON manifest. CLI options override manifest values.",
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
        help="Path to a local attachment. Repeat for multiple attachments.",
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
    try:
        args = parse_args(argv)
        email = prepare_email(args)

        api_key = os.environ.get("RESEND_API_KEY")
        if not api_key:
            raise ConfigError("RESEND_API_KEY is not set.")

        print_preview(email)

        if not args.yes:
            print("Not sent. Add --yes to send this email.")
            return 2

        payload = build_payload(
            mail_from=email.mail_from,
            to=email.to,
            cc=email.cc,
            bcc=email.bcc,
            reply_to=email.reply_to,
            subject=email.subject,
            body=email.body,
            attachment_paths=email.attachment_paths,
        )

        try:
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
            print(f"Sent. Resend email id: {email_id}")
        else:
            print("Sent. Resend did not return an email id.")
        return 0
    except ConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def main_entry() -> None:
    raise SystemExit(main(sys.argv[1:]))


if __name__ == "__main__":
    main_entry()
