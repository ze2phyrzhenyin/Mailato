# Contributing

Thanks for improving Mailato.

## Development Setup

```sh
git clone https://github.com/zephyrsui/mailato.git
cd mailato
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e ".[dev]"
```

## Local Checks

Run these before opening a pull request:

```sh
./scripts/check.sh
```

## Pull Request Guidelines

- Keep changes focused and explain the user-facing behavior.
- Do not commit secrets, `.env` files, email bodies, attachment contents, or real send logs.
- Add or update tests for CLI parsing, manifest handling, payload shape, logging, and retry behavior.
- Prefer `--body-file` in examples so email body text does not end up in shell history.

## Real Email Testing

Real sends require a Resend account, a verified sender domain, and local
environment variables. Do not use real sends in automated CI.

```sh
export RESEND_API_KEY="re_xxxxx"
export MAIL_FROM="Your Name <sender@example.com>"
./scripts/send_test_email.sh you@example.com
```

Add `--yes` only after checking the preview.
