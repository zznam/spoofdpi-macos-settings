#!/bin/bash
# Edit or inspect local domains from Terminal, a checkout, or a release ZIP.
set -euo pipefail

usage() {
  printf '%s\n' 'Usage: domains.sh [add|remove] | --dry-run [add|remove] | import FILE | export FILE | diff FILE | replace FILE | coverage | check'
}

main() {
  local interactive=true mutating=true
  case "${1:-}" in
    add|remove|'') (( $# <= 1 )) || { usage >&2; return 2; } ;;
    --dry-run)
      mutating=false
      if (( $# > 2 )) || { (( $# == 2 )) && [[ "$2" != add && "$2" != remove ]]; }; then
        usage >&2; return 2
      fi ;;
    import|export|diff|replace)
      [[ $# == 2 && -n "$2" ]] || { usage >&2; return 2; }
      if [[ "$1" == export || "$1" == diff ]]; then interactive=false; mutating=false; fi ;;
    check|coverage)
      (( $# == 1 )) || { usage >&2; return 2; }
      interactive=false; mutating=false ;;
    -h|--help) usage; return ;;
    *) usage >&2; return 2 ;;
  esac
  [[ "$(/usr/bin/uname -s)" == Darwin ]] || { echo "This editor requires macOS." >&2; return 1; }
  [[ "$(id -u)" != 0 ]] || { echo "Run the editor as the signed-in user." >&2; return 1; }
  local config="$HOME/.config/spoofdpi" bundle='' script=${BASH_SOURCE[0]:-}
  if [[ ! -d "$config" || -L "$config" ]]; then
    echo 'No local SpoofDPI configuration directory was found.' >&2
    return 1
  fi
  umask 077
  work=''
  held_lock=''
  trap 'if [[ -n "$work" ]]; then rm -rf "$work"; fi; if [[ -n "$held_lock" ]]; then rm -f "$held_lock"; fi' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  if [[ "$mutating" == true ]]; then
    if ! /usr/bin/shlock -p "$$" -f "$HOME/.config/.spoofdpi-installer.lock"; then
      echo 'A setup, uninstall, or domain edit is already running.' >&2
      return 1
    fi
    held_lock="$HOME/.config/.spoofdpi-installer.lock"
  fi
  if [[ -n "$script" && -f "$script" ]]; then bundle=$(cd "$(dirname "$script")" && pwd -P); fi
  if [[ -z "$bundle" || ! -f "$bundle/scripts/edit_domains.py" ]]; then
    work=$(mktemp -d "${TMPDIR:-/tmp}/spoofdpi-edit.XXXXXXXX")
    /usr/bin/curl -q --fail --silent --show-error --location --proto '=https' \
      https://github.com/zznam/spoofdpi-macos-settings/releases/download/v1.7.0/spoofdpi-macos-settings.zip -o "$work/spoofdpi-macos-settings.zip"
    /usr/bin/curl -q --fail --silent --show-error --location --proto '=https' \
      https://raw.githubusercontent.com/zznam/spoofdpi-macos-settings/v1.7.0/release/SHA256SUMS -o "$work/SHA256SUMS"
    if ! (cd "$work" && /usr/bin/shasum -a 256 spoofdpi-macos-settings.zip | /usr/bin/cmp -s - SHA256SUMS); then
      printf 'Release checksum verification failed. Download cancelled.\n' >&2
      return 1
    fi
    /usr/bin/unzip -q "$work/spoofdpi-macos-settings.zip" -d "$work"
    bundle="$work/spoofdpi-macos-settings"
  fi
  if [[ "$interactive" == true ]]; then
    /usr/bin/python3 -EsB "$bundle/scripts/edit_domains.py" "$@" </dev/tty
  else
    /usr/bin/python3 -EsB "$bundle/scripts/edit_domains.py" "$@"
  fi
}

main "$@"
