#!/bin/bash
# Edit an existing installation from Terminal, a checkout, or a release ZIP.
set -euo pipefail

main() {
  [[ "$(/usr/bin/uname -s)" == Darwin ]] || { echo "This editor requires macOS." >&2; return 1; }
  [[ "$(id -u)" != 0 ]] || { echo "Run the editor as the signed-in user." >&2; return 1; }
  if (( $# > 1 )) || { (( $# )) && [[ "$1" != add && "$1" != remove ]]; }; then
    echo 'Usage: domains.sh [add|remove]. Enter domains at the private prompt.' >&2
    return 2
  fi
  local config="$HOME/.config/spoofdpi" bundle='' script=${BASH_SOURCE[0]:-}
  if [[ ! -d "$config" || -L "$config" ]]; then
    echo 'No local SpoofDPI configuration directory was found.' >&2
    return 1
  fi
  umask 077
  work=$(mktemp -d "${TMPDIR:-/tmp}/spoofdpi-edit.XXXXXXXX")
  held_lock=''
  trap 'rm -rf "$work"; if [[ -n "$held_lock" ]]; then rm -f "$held_lock"; fi' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  if ! /usr/bin/shlock -p "$$" -f "$HOME/.config/.spoofdpi-installer.lock"; then
    echo 'A setup, uninstall, or domain edit is already running.' >&2
    return 1
  fi
  held_lock="$HOME/.config/.spoofdpi-installer.lock"
  if [[ -n "$script" && -f "$script" ]]; then bundle=$(cd "$(dirname "$script")" && pwd -P); fi
  if [[ -z "$bundle" || ! -f "$bundle/scripts/edit_domains.py" ]]; then
    /usr/bin/curl -q --fail --silent --show-error --location --proto '=https' \
      https://github.com/zznam/spoofdpi-macos-settings/releases/download/v1.4.0/spoofdpi-macos-settings.zip -o "$work/editor.zip"
    /usr/bin/unzip -q "$work/editor.zip" -d "$work"
    bundle="$work/spoofdpi-macos-settings"
  fi
  /usr/bin/python3 -EsB "$bundle/scripts/edit_domains.py" "$@"
}

main "$@" </dev/tty
