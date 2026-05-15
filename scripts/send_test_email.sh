#!/usr/bin/env zsh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"

if [[ $# -lt 1 ]]; then
  print -u2 "Usage: $0 recipient@example.com [--yes]"
  print -u2 "Without --yes this only prints the send preview."
  exit 2
fi

recipient="$1"
shift

yes_args=()
if [[ "${1:-}" == "--yes" ]]; then
  yes_args=(--yes)
fi

source "${HOME}/.zshrc"

tmp_dir="$(mktemp -d)"
trap 'rm -rf "${tmp_dir}"' EXIT

body_file="${tmp_dir}/body.txt"
attachment_file="${tmp_dir}/mailato-test.txt"

print "This is a Mailato/Resend test email. Please ignore." > "${body_file}"
print "mailato test sent at $(date -u '+%Y-%m-%dT%H:%M:%SZ')" > "${attachment_file}"

python3 "${ROOT}/scripts/send_attachment.py" \
  --to "${recipient}" \
  --subject "Mailato test email" \
  --body-file "${body_file}" \
  --file "${attachment_file}" \
  "${yes_args[@]}"
