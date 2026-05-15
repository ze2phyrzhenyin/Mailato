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
python3 -m py_compile mailato/send_attachment.py scripts/send_attachment.py
python3 -m unittest discover -s tests
```

If you touch shell scripts, also run:

```sh
zsh -n scripts/setup_resend_env.sh
zsh -n scripts/install_mailato_command.sh
zsh -n scripts/send_test_email.sh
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
