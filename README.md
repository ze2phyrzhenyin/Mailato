# Mailato

Mailato is a small email CLI for sending local files as email
attachments. It is built for terminal workflows and Codex-style automation:
secrets stay in environment variables, attachments are size-checked before
send, and every real send requires an explicit `--yes`.

## Features

- Send plain-text email with optional local attachments through the Resend Email API or SMTP.
- Send from Python code with `mailato.api`, including HTML bodies and inline images.
- Keep `RESEND_API_KEY` out of code, logs, manifests, and shell history.
- Preview recipient, subject, attachment paths, and sizes before sending.
- Support `to`, `cc`, `bcc`, and `reply-to`.
- Read message bodies from UTF-8 files with `--body-file`.
- Use JSON manifests for reliable automation.
- Generate manifests with `mailato manifest create`.
- Check configuration with `mailato doctor`.
- Send a built-in test email with `mailato test`.
- Read sanitized send history with `mailato logs`.
- Attach globbed files or zip files/directories before sending.
- Add checksums and attachment lists to previews, logs, and optionally the body.
- Enforce local safety policies such as allowed recipient domains, allowed file
  extensions, and maximum recipient count.
- Log sanitized send metadata without body text, attachment contents, API keys,
  or Bcc addresses.
- Retry transient network, rate-limit, and provider-side failures.

## Name

The project name is **Mailato**. The main CLI command is `mailato`; the
compatibility send shortcut is `mailato-send`.

## Requirements

- Python 3.11 or newer
- A Resend API key and verified sender domain, or an SMTP mailbox account

## Install

From a local clone:

```sh
git clone https://github.com/ze2phyrzhenyin/Mailato.git
cd mailato
python3 -m pip install -e .
```

Then verify:

```sh
mailato --help
mailato-send --help
```

You can also run the repo-local wrapper without installation:

```sh
python3 scripts/send_attachment.py --help
```

## Configure Secrets

Mailato reads secrets from the environment:

```sh
export RESEND_API_KEY="re_xxxxx"
export MAIL_FROM="Your Name <sender@your-domain.com>"
export MAIL_REPLY_TO="reply@example.com"
```

`MAIL_FROM` controls both the display name and sender address. The optional
`MAIL_REPLY_TO` provides a default Reply-To address; a manifest or
`--reply-to` value overrides it for an individual message.

On macOS, this repository includes a helper that stores the Resend API key in
Keychain and writes only a Keychain lookup plus `MAIL_FROM` into `~/.zshrc`:

```sh
./scripts/setup_resend_env.sh
source ~/.zshrc
```

Do not commit `.env` files, API keys, real message bodies, or send logs.

### SMTP Provider

To send through an existing mailbox provider such as OVH for `zhaoyang.fr`,
use SMTP instead of making the server itself a mail exchanger:

```sh
export MAILATO_PROVIDER=smtp
export MAIL_FROM="Your Name <sender@zhaoyang.fr>"
export SMTP_HOST=ssl0.ovh.net
export SMTP_PORT=465
export SMTP_SECURITY=ssl
export SMTP_USER=sender@zhaoyang.fr
export SMTP_PASSWORD="mailbox-password-or-app-password"
```

`SMTP_PASSWORD` is intentionally read only from the environment. Do not pass it
on the command line, in manifests, or in non-secret config files.

Create a non-secret config file:

```sh
mailato init --mail-from "Sender <no-reply@example.com>" --force
```

See [examples/config.example.json](examples/config.example.json).

## Send Email

Plain-text email can be sent without attachments:

```sh
mailato send \
  --to recipient@example.com \
  --subject "Interview update" \
  --body-file ./body.txt
```

Add `--yes` only after the preview is correct.

## Send Attachments

Preview first:

```sh
mailato send \
  --to recipient@example.com \
  --subject "Paper files" \
  --body-file ./body.txt \
  --file ./out/thesis.docx \
  --file ./out/appendix.pdf
```

Send only after the preview is correct:

```sh
mailato send \
  --to recipient@example.com \
  --subject "Paper files" \
  --body-file ./body.txt \
  --file ./out/thesis.docx \
  --file ./out/appendix.pdf \
  --yes
```

Supported address fields:

```sh
mailato send \
  --to recipient@example.com \
  --cc copy@example.com \
  --bcc hidden@example.com \
  --reply-to "Sender <no-reply@example.com>" \
  --subject "Files" \
  --body-file ./body.txt \
  --file ./file-1.pdf \
  --file ./file-2.pdf \
  --yes
```

`mailato-send` accepts the same send options:

```sh
mailato-send --to recipient@example.com --subject "Files" --body-file ./body.txt --file ./out/report.pdf
```

## Check and Test

Check local configuration:

```sh
mailato doctor
mailato doctor --json
```

Preview or send a small test email:

```sh
mailato test --to you@example.com
mailato test --to you@example.com --yes
```

## Manifest Automation

For automation, prefer a manifest so paths and text do not need fragile shell
quoting. Relative paths inside the manifest are resolved from the manifest
file's directory.

```json
{
  "to": ["recipient@example.com"],
  "cc": [],
  "bcc": [],
  "reply_to": ["Sender <no-reply@example.com>"],
  "subject": "File delivery",
  "body_file": "body.txt",
  "files": ["out/file-1.pdf", "out/file-2.pdf"],
  "max_mb": 30,
  "retries": 2
}
```

Preview and send:

```sh
mailato send --manifest ./send.json
mailato send --manifest ./send.json --yes
```

See [examples/send-manifest.example.json](examples/send-manifest.example.json).

Generate a manifest:

```sh
mailato manifest create \
  --to recipient@example.com \
  --subject "File delivery" \
  --body-file body.txt \
  --file out/file-1.pdf \
  --file out/file-2.pdf \
  --output send.json
```

## Structured Output

Agent workflows can request machine-readable previews and send results:

```sh
mailato send --manifest ./send.json --dry-run-json
mailato send --manifest ./send.json --json --yes
```

`--dry-run-json` exits successfully without requiring `RESEND_API_KEY` or
`SMTP_PASSWORD`.

## Python API

Services can send without the command line. The message is built in memory,
with an optional HTML body and inline images:

```python
from mailato.api import Attachment, Message, Settings, send

settings = Settings.from_env()  # same variables as the command line
result = send(
    Message(
        to=["recipient@example.com"],
        subject="Report",
        text="Plain-text body (always required).",
        html='<p>HTML body</p><img src="cid:logo">',
        attachments=[
            Attachment("report.pdf", pdf_bytes, "application/pdf"),
            Attachment("logo.png", png_bytes, "image/png", content_id="logo"),
        ],
    ),
    settings,
    idempotency_key="report-42",
)
print(result.message_id, result.attempts)
```

`send` raises `ConfigError` before anything is sent when the message or the
settings are invalid, and `SendError` when the provider refuses or cannot be
reached. There is no `--yes` confirmation in the library: calling `send`
sends. Use `Settings(allowed_domains=..., max_recipients=...)` to restrict
recipients. Nothing is logged unless `Settings.log_file` is set; the record
format is the one `mailato logs` reads. With Resend the idempotency key
prevents a duplicate email when a request is repeated; SMTP has no equivalent.

## Zips, Globs, And Checksums

Attach globbed files:

```sh
mailato send --to recipient@example.com --subject "PDFs" --body-file body.txt --file "out/*.pdf"
```

Zip files or directories before attaching:

```sh
mailato send \
  --to recipient@example.com \
  --subject "Results" \
  --body-file body.txt \
  --zip ./out \
  --zip-name results.zip
```

Add checksums and append an attachment list to the outgoing body:

```sh
mailato send \
  --manifest ./send.json \
  --checksum \
  --append-attachment-list
```

## Local Policies

Restrict a send to known recipient domains and file extensions:

```sh
mailato send \
  --manifest ./send.json \
  --allow-domain example.com \
  --allow-extension pdf \
  --max-recipients 3
```

## Logs

Successful and failed real send attempts are written to:

```text
~/.mailato/send-log.jsonl
```

The log includes timestamp, recipients, subject, attachment names/sizes, attempt
count, status, and provider message id when available. It does not include API
keys, SMTP passwords, email body, attachment contents, or Bcc addresses.

Disable logging:

```sh
mailato send --manifest ./send.json --no-log --yes
```

Read logs:

```sh
mailato logs list
mailato logs show <email-id-or-audit-id>
```

## Test Email

Preview a test email:

```sh
./scripts/send_test_email.sh you@example.com
```

Actually send it:

```sh
./scripts/send_test_email.sh you@example.com --yes
```

## Safety Defaults

- `RESEND_API_KEY`/`SMTP_PASSWORD`, `MAIL_FROM`, and optional
  `MAIL_REPLY_TO` are read from the environment.
- API keys and SMTP passwords are never printed.
- Email body and attachment contents are never logged.
- The default per-file raw attachment limit is 30 MiB via `--max-mb 30`.
- Mailato rejects all attachments together if their Base64 size would exceed
  Resend's 40 MiB email limit.
- Multiple recipients can be passed with repeated address flags or
  comma-separated values.
- Multiple attachments can be passed with repeated `--file` flags.
- `--body-file` is preferred over `--body` so the body does not enter shell
  history.

## Codex Prompt Template

```text
Complete the task, then email the two final generated files.

Do not ask for or print RESEND_API_KEY or SMTP_PASSWORD.
Use this command after verifying both files exist:

source ~/.zshrc
mailato send \
  --to recipient@example.com \
  --subject "Email subject" \
  --body-file "/absolute/path/to/body.txt" \
  --file "/absolute/path/to/file-1" \
  --file "/absolute/path/to/file-2" \
  --yes

If sending succeeds, report the provider message id. If it fails, report the
non-sensitive command and error message.
```

## Development

```sh
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e ".[dev]"
./scripts/check.sh
```

Additional guides:

- [Agent prompts](docs/agent-prompts.md)
- [GitHub Actions](docs/github-actions.md)
- [Roadmap](docs/roadmap.md)

## License

Mailato is released under the MIT License. See [LICENSE](LICENSE).
