# Mailato

Mailato is a small Resend-powered CLI for sending local files as email
attachments. It is built for terminal workflows and Codex-style automation:
secrets stay in environment variables, attachments are size-checked before
send, and every real send requires an explicit `--yes`.

## Features

- Send one or more local attachments through the Resend Email API.
- Keep `RESEND_API_KEY` out of code, logs, manifests, and shell history.
- Preview recipient, subject, attachment paths, and sizes before sending.
- Support `to`, `cc`, `bcc`, and `reply-to`.
- Read message bodies from UTF-8 files with `--body-file`.
- Use JSON manifests for reliable automation.
- Log sanitized send metadata without body text, attachment contents, API keys,
  or Bcc addresses.
- Retry transient network, rate-limit, and 5xx failures with the same Resend
  idempotency key.

## Name

The project name is **Mailato** and the CLI command is `mailato-send`.

## Requirements

- Python 3.11 or newer
- A Resend API key
- A verified Resend sender domain, unless you are only using Resend's testing
  flow

## Install

From a local clone:

```sh
git clone https://github.com/ze2phyrzhenyin/Mailato.git
cd mailato
python3 -m pip install -e .
```

Then verify:

```sh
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
```

On macOS, this repository includes a helper that stores the Resend API key in
Keychain and writes only a Keychain lookup plus `MAIL_FROM` into `~/.zshrc`:

```sh
./scripts/setup_resend_env.sh
source ~/.zshrc
```

Do not commit `.env` files, API keys, real message bodies, or send logs.

## Send Attachments

Preview first:

```sh
mailato-send \
  --to recipient@example.com \
  --subject "Paper files" \
  --body-file ./body.txt \
  --file ./out/thesis.docx \
  --file ./out/appendix.pdf
```

Send only after the preview is correct:

```sh
mailato-send \
  --to recipient@example.com \
  --subject "Paper files" \
  --body-file ./body.txt \
  --file ./out/thesis.docx \
  --file ./out/appendix.pdf \
  --yes
```

Supported address fields:

```sh
mailato-send \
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
  "max_mb": 25,
  "retries": 2
}
```

Preview and send:

```sh
mailato-send --manifest ./send.json
mailato-send --manifest ./send.json --yes
```

See [examples/send-manifest.example.json](examples/send-manifest.example.json).

## Logs

Successful and failed real send attempts are written to:

```text
~/.mailato/send-log.jsonl
```

The log includes timestamp, recipients, subject, attachment names/sizes, attempt
count, status, and Resend email id. It does not include the API key, email body,
attachment contents, or Bcc addresses.

Disable logging:

```sh
mailato-send --manifest ./send.json --no-log --yes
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

- `RESEND_API_KEY` and `MAIL_FROM` are read from the environment.
- The API key is never printed.
- Email body and attachment contents are never logged.
- The default per-file raw attachment limit is 25 MiB via `--max-mb 25`.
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

Do not ask for or print RESEND_API_KEY.
Use this command after verifying both files exist:

source ~/.zshrc
mailato-send \
  --to recipient@example.com \
  --subject "Email subject" \
  --body-file "/absolute/path/to/body.txt" \
  --file "/absolute/path/to/file-1" \
  --file "/absolute/path/to/file-2" \
  --yes

If sending succeeds, report the Resend email id. If it fails, report the
non-sensitive command and error message.
```

## Development

```sh
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e ".[dev]"
python3 -m py_compile mailato/send_attachment.py scripts/send_attachment.py
python3 -m unittest discover -s tests
```

Shell script checks:

```sh
./scripts/check.sh
```

## License

Mailato is released under the MIT License. See [LICENSE](LICENSE).
