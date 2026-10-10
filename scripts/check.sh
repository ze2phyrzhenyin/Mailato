#!/usr/bin/env zsh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "${ROOT}"

zsh -n scripts/setup_resend_env.sh
zsh -n scripts/install_mailato_command.sh
zsh -n scripts/send_test_email.sh

python3 -m py_compile mailato/api.py mailato/cli.py mailato/send_attachment.py scripts/mailato.py scripts/send_attachment.py
python3 -m unittest discover -s tests

print "Checks passed."
