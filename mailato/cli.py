"""Main Mailato command with subcommands."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

from mailato import __version__
from mailato import send_attachment


def write_json(data: dict[str, object] | list[object]) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))


def load_log_records(path: Path) -> list[dict[str, object]]:
    if not path.is_file():
        return []

    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            records.append(data)
    return records


def command_doctor(args: argparse.Namespace) -> int:
    checks = []
    config: dict[str, object] = {}

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": ok, "detail": detail})

    add("python", sys.version_info >= (3, 11), sys.version.split()[0])

    try:
        import certifi

        add("certifi", True, certifi.where())
    except ImportError:
        add("certifi", False, "certifi is not installed")

    config_path = Path(args.config).expanduser() if args.config else send_attachment.DEFAULT_CONFIG_FILE
    if args.no_config:
        add("config", True, "config disabled")
    elif config_path.exists():
        try:
            config = send_attachment.load_config(config_path)
            add("config", True, str(config_path))
        except send_attachment.ConfigError as exc:
            add("config", False, str(exc))
    else:
        add("config", True, f"not found: {config_path}")

    provider = str(
        os.environ.get("MAILATO_PROVIDER")
        or config.get("provider")
        or send_attachment.DEFAULT_PROVIDER
    ).lower()
    add("provider", provider in send_attachment.SUPPORTED_PROVIDERS, provider)

    mail_from = os.environ.get("MAIL_FROM", "")
    try:
        send_attachment.email_domain(mail_from)
        add("MAIL_FROM", True, mail_from)
    except send_attachment.ConfigError as exc:
        add("MAIL_FROM", False, str(exc))

    if provider == send_attachment.SMTP_PROVIDER:
        smtp_host = os.environ.get("SMTP_HOST") or str(config.get("smtp_host") or "")
        smtp_port = os.environ.get("SMTP_PORT") or str(config.get("smtp_port") or send_attachment.DEFAULT_SMTP_PORT)
        smtp_security = str(
            os.environ.get("SMTP_SECURITY")
            or config.get("smtp_security")
            or send_attachment.DEFAULT_SMTP_SECURITY
        ).lower()
        smtp_user = os.environ.get("SMTP_USER") or str(config.get("smtp_user") or "")
        smtp_password_configured = bool(os.environ.get("SMTP_PASSWORD"))

        add("SMTP_HOST", bool(smtp_host), smtp_host or "missing")
        try:
            port = send_attachment.parse_optional_int(smtp_port, field_name="SMTP_PORT")
            add("SMTP_PORT", bool(port and port > 0), str(port))
        except send_attachment.ConfigError as exc:
            add("SMTP_PORT", False, str(exc))
        add("SMTP_SECURITY", smtp_security in send_attachment.SMTP_SECURITY_CHOICES, smtp_security)
        add("SMTP_USER", bool(smtp_user), "configured" if smtp_user else "missing")
        add(
            "SMTP_PASSWORD",
            smtp_password_configured,
            "configured" if smtp_password_configured else "missing",
        )
    else:
        api_key_configured = bool(os.environ.get("RESEND_API_KEY"))
        add("RESEND_API_KEY", api_key_configured, "configured" if api_key_configured else "missing")
        endpoint = os.environ.get("RESEND_ENDPOINT", send_attachment.DEFAULT_RESEND_ENDPOINT)
        parsed = urlparse(endpoint)
        add("endpoint", parsed.scheme == "https" and bool(parsed.netloc), endpoint)

    ok = all(bool(check["ok"]) for check in checks)
    result = {
        "status": "ok" if ok else "problem",
        "version": __version__,
        "checks": checks,
    }
    if args.json:
        write_json(result)
    else:
        print(f"Mailato {__version__}")
        for check in checks:
            mark = "ok" if check["ok"] else "fail"
            print(f"{mark:4} {check['name']}: {check['detail']}")
    return 0 if ok else 1


def command_init(args: argparse.Namespace) -> int:
    config_path = Path(args.config).expanduser() if args.config else send_attachment.DEFAULT_CONFIG_FILE
    if config_path.exists() and not args.force:
        raise send_attachment.ConfigError(f"Config already exists: {config_path}. Use --force to overwrite.")

    mail_from = args.mail_from or os.environ.get("MAIL_FROM")
    if not mail_from and not args.yes:
        mail_from = input("MAIL_FROM, e.g. Your Name <sender@example.com>: ").strip()
    if not mail_from:
        raise send_attachment.ConfigError("MAIL_FROM is required for init.")

    config: dict[str, object] = {
        "provider": args.provider,
        "mail_from": mail_from,
        "log_file": str(send_attachment.DEFAULT_LOG_FILE),
        "max_mb": args.max_mb,
        "retries": args.retries,
        "allowed_domains": args.allow_domain or [],
        "allowed_extensions": args.allow_extension or [],
        "max_recipients": args.max_recipients,
        "checksum": args.checksum,
        "append_attachment_list": args.append_attachment_list,
    }
    if args.provider == send_attachment.SMTP_PROVIDER:
        config.update(
            {
                "smtp_host": args.smtp_host,
                "smtp_port": args.smtp_port,
                "smtp_user": args.smtp_user,
                "smtp_security": args.smtp_security,
            }
        )
    config = {key: value for key, value in config.items() if value not in (None, [], "")}

    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Wrote config: {config_path}")
    print("This file does not contain API keys or SMTP passwords.")
    return 0


def command_test(args: argparse.Namespace) -> int:
    with tempfile.TemporaryDirectory(prefix="mailato-test-") as tmp:
        tmp_path = Path(tmp)
        body_file = tmp_path / "body.txt"
        attachment_file = tmp_path / "mailato-test.txt"
        body_file.write_text("This is a Mailato test email. Please ignore.\n", encoding="utf-8")
        attachment_file.write_text(
            f"mailato test sent at {datetime.now(UTC).isoformat()}\n",
            encoding="utf-8",
        )

        send_args = [
            "--to",
            args.to,
            "--subject",
            args.subject,
            "--body-file",
            str(body_file),
            "--file",
            str(attachment_file),
        ]
        if args.yes:
            send_args.append("--yes")
        if args.json:
            send_args.append("--json")
        if args.dry_run_json:
            send_args.append("--dry-run-json")
        return send_attachment.main(send_args)


def command_manifest_create(args: argparse.Namespace) -> int:
    manifest: dict[str, object] = {
        "to": send_attachment.parse_address_list(args.to, field_name="to", required=True),
        "subject": args.subject,
        "body_file": args.body_file,
        "files": args.file or [],
        "cc": send_attachment.parse_address_list(args.cc, field_name="cc"),
        "bcc": send_attachment.parse_address_list(args.bcc, field_name="bcc"),
        "reply_to": send_attachment.parse_address_list(args.reply_to, field_name="reply-to"),
        "max_mb": args.max_mb,
        "retries": args.retries,
        "audit_id": args.audit_id,
        "checksum": args.checksum,
        "append_attachment_list": args.append_attachment_list,
    }
    manifest = {key: value for key, value in manifest.items() if value not in (None, [], False)}
    text = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.output:
        output = Path(args.output).expanduser()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, encoding="utf-8")
        print(f"Wrote manifest: {output}")
    else:
        print(text, end="")
    return 0


def command_logs_list(args: argparse.Namespace) -> int:
    path = Path(args.log_file).expanduser() if args.log_file else send_attachment.DEFAULT_LOG_FILE
    records = load_log_records(path)
    selected = records[-args.limit :]
    if args.json:
        write_json(selected)
    else:
        if not selected:
            print(f"No log records found at {path}.")
            return 0
        for record in selected:
            print(
                f"{record.get('timestamp')} {record.get('status')} "
                f"{record.get('email_id') or '-'} {record.get('subject')}"
            )
    return 0


def command_logs_show(args: argparse.Namespace) -> int:
    path = Path(args.log_file).expanduser() if args.log_file else send_attachment.DEFAULT_LOG_FILE
    records = load_log_records(path)
    for record in reversed(records):
        if record.get("email_id") == args.email_id or record.get("audit_id") == args.email_id:
            if args.json:
                write_json(record)
            else:
                for key, value in record.items():
                    print(f"{key}: {value}")
            return 0
    print(f"No log record found for {args.email_id}.", file=sys.stderr)
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mailato", description="Safe local attachment delivery CLI.")
    parser.add_argument("--version", action="version", version=f"mailato {__version__}")
    subparsers = parser.add_subparsers(dest="command")

    send_parser = subparsers.add_parser("send", help="Send attachments. Accepts the same options as mailato-send.")
    send_parser.add_argument("send_args", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)

    doctor = subparsers.add_parser("doctor", help="Check local Mailato configuration.")
    doctor.add_argument("--json", action="store_true")
    doctor.add_argument("--config")
    doctor.add_argument("--no-config", action="store_true")
    doctor.set_defaults(func=command_doctor)

    init = subparsers.add_parser("init", help="Write a non-secret Mailato config file.")
    init.add_argument("--config")
    init.add_argument(
        "--provider",
        choices=send_attachment.SUPPORTED_PROVIDERS,
        default=send_attachment.DEFAULT_PROVIDER,
    )
    init.add_argument("--mail-from")
    init.add_argument("--smtp-host")
    init.add_argument("--smtp-port", type=int)
    init.add_argument("--smtp-user")
    init.add_argument("--smtp-security", choices=send_attachment.SMTP_SECURITY_CHOICES)
    init.add_argument("--max-mb", type=float, default=send_attachment.DEFAULT_MAX_ATTACHMENT_MIB)
    init.add_argument("--retries", type=int, default=send_attachment.DEFAULT_RETRIES)
    init.add_argument("--allow-domain", action="append")
    init.add_argument("--allow-extension", action="append")
    init.add_argument("--max-recipients", type=int)
    init.add_argument("--checksum", action="store_true")
    init.add_argument("--append-attachment-list", action="store_true")
    init.add_argument("--yes", action="store_true", help="Do not prompt; require --mail-from or MAIL_FROM.")
    init.add_argument("--force", action="store_true")
    init.set_defaults(func=command_init)

    test = subparsers.add_parser("test", help="Preview or send a small test email.")
    test.add_argument("--to", required=True)
    test.add_argument("--subject", default="Mailato test email")
    test.add_argument("--yes", action="store_true")
    test.add_argument("--json", action="store_true")
    test.add_argument("--dry-run-json", action="store_true")
    test.set_defaults(func=command_test)

    manifest = subparsers.add_parser("manifest", help="Manifest utilities.")
    manifest_subparsers = manifest.add_subparsers(dest="manifest_command")
    create = manifest_subparsers.add_parser("create", help="Create a send manifest.")
    create.add_argument("--to", required=True, action="append")
    create.add_argument("--cc", action="append")
    create.add_argument("--bcc", action="append")
    create.add_argument("--reply-to", action="append")
    create.add_argument("--subject", required=True)
    create.add_argument("--body-file", required=True)
    create.add_argument("--file", action="append")
    create.add_argument("--max-mb", type=float, default=send_attachment.DEFAULT_MAX_ATTACHMENT_MIB)
    create.add_argument("--retries", type=int, default=send_attachment.DEFAULT_RETRIES)
    create.add_argument("--audit-id")
    create.add_argument("--checksum", action="store_true")
    create.add_argument("--append-attachment-list", action="store_true")
    create.add_argument("--output")
    create.set_defaults(func=command_manifest_create)

    logs = subparsers.add_parser("logs", help="Read sanitized send logs.")
    logs_subparsers = logs.add_subparsers(dest="logs_command")
    logs_list = logs_subparsers.add_parser("list", help="List recent log records.")
    logs_list.add_argument("--limit", type=int, default=20)
    logs_list.add_argument("--log-file")
    logs_list.add_argument("--json", action="store_true")
    logs_list.set_defaults(func=command_logs_list)
    logs_show = logs_subparsers.add_parser("show", help="Show one log record by email id or audit id.")
    logs_show.add_argument("email_id")
    logs_show.add_argument("--log-file")
    logs_show.add_argument("--json", action="store_true")
    logs_show.set_defaults(func=command_logs_show)

    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "send":
        return send_attachment.main(argv[1:])

    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "func"):
        parser.print_help()
        return 2

    try:
        return int(args.func(args))
    except send_attachment.ConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def main_entry() -> None:
    raise SystemExit(main())


if __name__ == "__main__":
    main_entry()
