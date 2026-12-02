#!/bin/bash
# Run from a release checkout, an extracted ZIP, or a pipe into macOS Bash.
set -euo pipefail

die() { printf '%s\n' "$*" >&2; exit 1; }

choose_domains() {
  local answer
  while true; do
    read -r -p 'Keep or delete the local domain list? [keep/delete, default keep]: ' answer ||
      die 'Uninstall cancelled.'
    case "$answer" in
      ''|[Kk]|[Kk][Ee][Ee][Pp]) choice=keep; return ;;
      [Dd][Ee][Ll][Ee][Tt][Ee]) choice=delete; return ;;
      *) printf 'Press Return to keep the list, or type delete to remove it.\n' >&2 ;;
    esac
  done
}

has_file() { [[ "$recognized" == *$'\n'"$1"$'\n'* ]]; }

apply_domain_choice() {
  if [[ -L "$listing" || ( -e "$listing" && ! -f "$listing" ) ]]; then
    printf 'Preserved the separately managed domains.txt entry.\n'
    return
  fi
  if [[ "$choice" == keep && -f "$listing" ]]; then
    chmod 600 "$listing"
    printf 'retained-domains-v1\n' > "$retained"
    printf 'Kept the list in ~/.config/spoofdpi/domains.txt.\n'
  else
    rm -f "$listing" "$retained"
    printf 'No installer-managed domain list remains.\n'
  fi
}

main() {
  [[ "$(uname -s)" == Darwin ]] || die 'This uninstall requires macOS.'
  [[ "$(id -u)" != 0 ]] || die 'Run uninstall as the signed-in user.'
  umask 077
  export LC_ALL=C HOMEBREW_NO_ANALYTICS=1
  local config="$HOME/.config/spoofdpi" bundle='' script=${BASH_SOURCE[0]:-}
  local listing="$config/domains.txt" retained="$config/.domains-retained"
  local journal="$config/restore-state.json" receipt="$config/.setup-components/receipt.json"
  local removed="$config/.uninstall-files-removed" choice=keep recognized name
  local plan=${1:-} owns_config=false generated=false restore_proxy=false finished=false
  [[ ! -L "$config" ]] || die 'The config directory is a symbolic link. Inspect it before uninstalling.'
  [[ -d "$config" ]] || { printf 'No setup was found for this user.\n'; return; }

  held_lock=''
  work=''
  trap 'if [[ -n "$work" ]]; then rm -rf "$work"; fi; if [[ -n "$held_lock" ]]; then rm -f "$held_lock"; fi' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  if [[ "$plan" != --plan ]]; then
    /usr/bin/shlock -p "$$" -f "$HOME/.config/.spoofdpi-installer.lock" ||
      die 'A SpoofDPI setup or uninstall is already running.'
    held_lock="$HOME/.config/.spoofdpi-installer.lock"
  fi

  for name in "$retained" "$journal" "$config/.setup-components" "$receipt" "$removed"; do
    [[ ! -L "$name" ]] || die 'A setup record is a symbolic link. Inspect the config directory before uninstalling.'
  done
  if [[ -n "$script" && -f "$script" ]]; then bundle=$(cd "$(dirname "$script")" && pwd -P); fi
  if [[ -z "$bundle" || ! -f "$bundle/scripts/proxy_state.py" ]]; then
    work=$(mktemp -d "${TMPDIR:-/tmp}/spoofdpi-uninstall.XXXXXXXX")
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
  local components="$bundle/scripts/components.py"
  [[ -f "$components" && -f "$bundle/scripts/configure.py" && -f "$bundle/scripts/proxy_state.py" ]] ||
    die 'The uninstall bundle is incomplete.'

  if [[ -e "$config/.domain-edit-pending" || -L "$config/.domain-edit-pending" ]]; then
    [[ "$plan" != --plan ]] || die 'A domain edit is pending. Uninstall will recover it before planning subsequent changes.'
    /usr/bin/python3 -EsB "$bundle/scripts/edit_domains.py" --recover
  fi

  recognized=$(/usr/bin/python3 -EsB "$bundle/scripts/configure.py" --managed-files "$bundle" "$config" 2>/dev/null) ||
    die 'Could not identify the generated configuration files. Inspect the local setup and retry.'
  recognized=$'\n'"$recognized"$'\n'
  # v1.1 wrote no receipt. Require the private list and the renderer’s fingerprint.
  if [[ -f "$listing" && ! -L "$listing" && -f "$config/.setup.lock" ]] &&
     has_file pac_server.py && {
       { has_file proxy.pac && has_file spoofdpi.toml; } ||
       cmp -s "$HOME/Library/LaunchAgents/local.spoofdpi.pac.plist" "$bundle/LaunchAgents/local.spoofdpi.pac.plist"
     }; then generated=true; fi

  if [[ -f "$journal" || ( "$generated" == true && ! -f "$receipt" ) ]]; then
    restore_proxy=true
  fi
  if [[ "$restore_proxy" == true || ( -f "$receipt" && ( "$generated" == true || -f "$removed" ) ) ]]; then
    owns_config=true
  fi
  if [[ "$plan" == --plan ]]; then
    [[ -f "$bundle/scripts/uninstall_plan.py" ]] || die 'The uninstall preview helper is missing.'
    /usr/bin/python3 -EsB "$bundle/scripts/uninstall_plan.py" "$bundle" "$config" "$owns_config" "$restore_proxy" "$recognized"
    return
  fi
  if [[ "$owns_config" == false && ! -f "$receipt" ]]; then
    if [[ -f "$retained" && "$(cat "$retained")" == retained-domains-v1 ]]; then
      choose_domains
      apply_domain_choice
      rmdir "$config" 2>/dev/null || true
    else
      printf 'No installation managed by this setup was found.\n'
    fi
    return
  fi

  if [[ "$owns_config" == true ]]; then choose_domains; fi
  if /usr/bin/python3 "$components" finished "$config"; then finished=true; fi
  if [[ "$finished" == false ]]; then
    if [[ "$restore_proxy" == true ]]; then
      /usr/bin/python3 "$bundle/scripts/proxy_state.py" restore "$config"
    fi
    /usr/bin/python3 "$components" teardown "$config" "$bundle"
    if [[ "$owns_config" == true && ! -f "$removed" ]]; then
      for name in proxy.pac spoofdpi.toml pac_server.py; do
        if has_file "$name"; then
          rm -f "$config/$name"
        elif [[ -e "$config/$name" || -L "$config/$name" ]]; then
          printf 'Preserved modified %s. Review it for any local domains you want to remove.\n' "$name"
        fi
      done
      if [[ -f "$config/.setup.lock" && ! -s "$config/.setup.lock" && ! -L "$config/.setup.lock" ]]; then
        rm -f "$config/.setup.lock"
      fi
      # A later retry must preserve original files that finish may already have restored.
      printf 'removed-generated-v1\n' > "$removed"
    fi
    /usr/bin/python3 "$components" finish "$config"
  fi
  if [[ "$owns_config" == true ]]; then apply_domain_choice; fi
  rm -f "$journal" "$removed"
  /usr/bin/python3 "$components" forget "$config"
  rmdir "$config" 2>/dev/null || true
  printf 'SpoofDPI setup removed.\n'
}

case "$#:${1:-}" in
  0:) main </dev/tty ;;
  1:--plan) main --plan ;;
  1:--help|1:-h) echo 'Usage: uninstall.sh [--plan]' ;;
  *) echo 'Usage: uninstall.sh [--plan]' >&2; exit 2 ;;
esac
