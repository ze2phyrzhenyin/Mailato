#!/usr/bin/env zsh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BIN_DIR="${HOME}/.local/bin"
COMMAND_PATH="${BIN_DIR}/mailato-send"
MAIN_COMMAND_PATH="${BIN_DIR}/mailato"
ZSHRC="${HOME}/.zshrc"
START_MARKER="# >>> mailato path >>>"
END_MARKER="# <<< mailato path <<<"

mkdir -p "${BIN_DIR}"
ln -sf "${ROOT}/scripts/send_attachment.py" "${COMMAND_PATH}"
ln -sf "${ROOT}/scripts/mailato.py" "${MAIN_COMMAND_PATH}"

if [[ ":${PATH}:" != *":${BIN_DIR}:"* ]]; then
  tmp_file="$(mktemp)"
  trap 'rm -f "${tmp_file}"' EXIT
  PATH_BLOCK="${START_MARKER}
export PATH=\"\$HOME/.local/bin:\$PATH\"
${END_MARKER}"

  if [[ -f "${ZSHRC}" ]] && grep -q "${START_MARKER}" "${ZSHRC}"; then
    awk -v start="${START_MARKER}" -v end="${END_MARKER}" -v block="${PATH_BLOCK}" '
      $0 == start { print block; skip = 1; next }
      $0 == end { skip = 0; next }
      !skip { print }
    ' "${ZSHRC}" > "${tmp_file}"
  else
    { [[ -f "${ZSHRC}" ]] && cat "${ZSHRC}"; print ""; print "${PATH_BLOCK}"; } > "${tmp_file}"
  fi
  cp "${tmp_file}" "${ZSHRC}"
fi

print "Installed: ${COMMAND_PATH}"
print "Installed Python console command: ${MAIN_COMMAND_PATH}"
print "Open a new Terminal, or run:"
print "  source ~/.zshrc"
print ""
print "Then use from any directory:"
print "  mailato --help"
print "  mailato-send --help"
