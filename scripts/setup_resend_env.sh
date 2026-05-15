#!/usr/bin/env zsh
set -euo pipefail

SERVICE_NAME="mailato_resend_api_key"
ZSHRC="${HOME}/.zshrc"
START_MARKER="# >>> mailato resend >>>"
END_MARKER="# <<< mailato resend <<<"

print ""
print "This will configure Resend for mailato."
print "The API key will be stored in macOS Keychain, not in ~/.zshrc."
print ""

if ! command -v security >/dev/null 2>&1; then
  print -u2 "Error: macOS security command was not found."
  exit 1
fi

read -rs "resend_api_key?Paste Resend API Key, hidden: "
print ""

if [[ -z "${resend_api_key}" ]]; then
  print -u2 "Error: RESEND_API_KEY cannot be empty."
  exit 1
fi

read -r "mail_from?Type MAIL_FROM, e.g. Your Name <onboarding@resend.dev>: "

if [[ -z "${mail_from}" ]]; then
  print -u2 "Error: MAIL_FROM cannot be empty."
  exit 1
fi

security add-generic-password \
  -U \
  -a "${USER}" \
  -s "${SERVICE_NAME}" \
  -w "${resend_api_key}" >/dev/null

unset resend_api_key

tmp_file="$(mktemp)"
trap 'rm -f "${tmp_file}"' EXIT

MAIL_FROM_VALUE="${mail_from}" \
ZSHRC_PATH="${ZSHRC}" \
START_MARKER="${START_MARKER}" \
END_MARKER="${END_MARKER}" \
SERVICE_NAME="${SERVICE_NAME}" \
python3 - <<'PY' > "${tmp_file}"
from pathlib import Path
import os
import shlex

zshrc = Path(os.environ["ZSHRC_PATH"])
start = os.environ["START_MARKER"]
end = os.environ["END_MARKER"]
service = os.environ["SERVICE_NAME"]
mail_from = os.environ["MAIL_FROM_VALUE"]

block = f"""{start}
export RESEND_API_KEY="$(security find-generic-password -a "$USER" -s {shlex.quote(service)} -w 2>/dev/null)"
export MAIL_FROM={shlex.quote(mail_from)}
{end}
"""

text = zshrc.read_text() if zshrc.exists() else ""
if start in text and end in text:
    before = text.split(start, 1)[0].rstrip()
    after = text.split(end, 1)[1].lstrip()
    text = before + "\n\n" + block + "\n" + after
else:
    text = text.rstrip() + "\n\n" + block + "\n"

print(text, end="")
PY

cp "${tmp_file}" "${ZSHRC}"

print ""
print "Configured:"
print "  MAIL_FROM=${mail_from}"
print "  RESEND_API_KEY stored in Keychain service: ${SERVICE_NAME}"
print ""
print "Open a new Terminal, or run this once in the current Terminal:"
print "  source ~/.zshrc"
print ""
print "Check without revealing the key:"
print '  python3 - <<'"'"'PY'"'"''
print "  import os"
print '  print("RESEND_API_KEY configured:", bool(os.environ.get("RESEND_API_KEY")))'
print '  print("MAIL_FROM:", os.environ.get("MAIL_FROM", ""))'
print "  PY"
