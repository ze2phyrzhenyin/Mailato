# Changelog

All notable changes to Mailato are documented here.

This project follows semantic versioning while it is useful to do so. Until
`1.0.0`, command-line flags and manifest fields may still change.

## 0.4.0 - 2026-10-10

- Added `mailato.api`, a library interface for services: `send(Message, Settings)`
  returns a `SendResult` and raises `ConfigError` / `SendError`. It has no
  `--yes` gate; the caller decides when to send.
- Library messages support an HTML body next to the required plain-text body,
  in-memory attachments, and inline images referenced by `cid:`.
- The command line is unchanged.
- Added SMTP delivery support for existing mailbox providers, configured via
  `MAILATO_PROVIDER=smtp` and server-side SMTP environment variables.
- Changed the default per-file raw attachment limit to 30 MiB, matching
  Resend's 40 MiB encoded email limit.

## 0.3.0 - 2026-05-15

- Added the `mailato` main CLI with `send`, `doctor`, `init`, `test`, `manifest`, and `logs` subcommands.
- Added JSON dry-run and send output for agent workflows.
- Added config-file support for non-secret defaults and local safety policies.
- Added glob attachment expansion.
- Added zip attachment generation for files and directories.
- Added optional SHA-256 checksums and body attachment lists.
- Added allowed recipient domain, allowed extension, and max recipient policy checks.
- Added sanitized log listing and lookup by email id or audit id.
- Added agent, GitHub Actions, and roadmap documentation.

## 0.2.0 - 2026-05-15

- Added multi-attachment sending with per-file and total encoded-size checks.
- Added JSON manifest support for automation.
- Added `cc`, `bcc`, and `reply-to` address fields.
- Added sanitized JSONL send logs.
- Added retry handling for transient network, rate-limit, and server errors.
- Added a global `mailato-send` command helper.
- Added macOS Keychain setup helper for storing the Resend API key.
- Added test-email helper script.

## 0.1.0 - 2026-05-15

- Added initial Resend API sender script.
- Added environment-variable based configuration for `RESEND_API_KEY` and `MAIL_FROM`.
- Added `--yes` send confirmation.
