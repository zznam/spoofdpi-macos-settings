#!/bin/bash
# Works with the Bash shipped on macOS, including when the script is piped to it.
set -euo pipefail

die() { printf '%s\n' "$*" >&2; exit 1; }

confirm() {
  local answer
  read -r -p "$1 [y/N] " answer || return 1
  [[ "$answer" == [yY] || "$answer" == [yY][eE][sS] ]]
}

find_brew() {
  local candidate
  for candidate in "$(command -v brew || true)" /opt/homebrew/bin/brew /usr/local/bin/brew; do
    if [[ -x "$candidate" && -f "$candidate" ]]; then printf '%s\n' "$candidate"; return; fi
  done
  return 1
}

choose_service() {
  local listing name choice default=1
  local -a services=()
  listing=$(/usr/sbin/networksetup -listallnetworkservices)
  while IFS= read -r name; do
    [[ -n "$name" && "$name" != '*'* ]] || continue
    services+=("$name")
    [[ "$name" != Wi-Fi ]] || default=${#services[@]}
    printf '  %d) %s\n' "${#services[@]}" "$name"
  done < <(printf '%s\n' "$listing" | sed '1d')
  [[ -n "${services[0]:-}" ]] || die "No enabled macOS network services were found."
  read -r -p "Network service [$default]: " choice
  choice=${choice:-$default}
  [[ "$choice" =~ ^[1-9][0-9]{0,3}$ ]] && (( choice <= ${#services[@]} )) || die "Unknown network service number."
  service=${services[choice - 1]}
}

managed_listener() {
  local port=$1 label=$2 pid listeners
  [[ -n "$label" ]] || return 1
  pid=$(/bin/launchctl print "$gui/$label" 2>/dev/null | awk '$1 == "pid" && $2 == "=" {print $3}') || return 1
  [[ "$pid" =~ ^[0-9]+$ ]] || return 1
  listeners=$(/usr/sbin/lsof -nP -iTCP:"$port" -sTCP:LISTEN -t 2>/dev/null) || return 1
  [[ "$listeners" == "$pid" ]]
}

check_port() {
  local port=$1 label=$2
  if /usr/bin/nc -z -G 1 127.0.0.1 "$port" 2>/dev/null; then
    managed_listener "$port" "$label" || die "Another process is using port $port. Free the port and rerun setup."
  fi
}

services_ready() {
  managed_listener 8080 "$proxy_label" && managed_listener 18081 "$pac_label" &&
    /usr/bin/nc -z -G 1 127.0.0.1 8080 2>/dev/null &&
    /usr/bin/curl -q --noproxy '*' --fail --silent --max-time 2 "$pac_url" | cmp -s - "$config/proxy.pac"
}

main() {
  [[ "$(uname -s)" == Darwin ]] || die "This setup requires macOS."
  [[ "$(id -u)" != 0 ]] || die "Run setup as the signed-in user."
  export LC_ALL=C HOMEBREW_NO_ANALYTICS=1
  local config="$HOME/.config/spoofdpi" gui="gui/$(id -u)" pac_label=local.spoofdpi.pac
  local pac_url=http://127.0.0.1:18081/proxy.pac agents="$HOME/Library/LaunchAgents"
  local bundle='' script=${BASH_SOURCE[0]:-} brew proxy_label service settings old_url old_enabled
  local key other_proxy=false attempt was_installed=no was_loaded=no
  [[ ! -L "$config" ]] || die "The config directory is a symbolic link. Inspect it before running setup."
  held_lock=''
  work=$(mktemp -d "${TMPDIR:-/tmp}/spoofdpi-setup.XXXXXXXX")
  trap 'rm -rf "$work"; if [[ -n "${held_lock:-}" ]]; then rm -f "$held_lock"; fi' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  mkdir -p "$HOME/.config"
  /usr/bin/shlock -p "$$" -f "$HOME/.config/.spoofdpi-installer.lock" || die "Another SpoofDPI setup is already running."
  held_lock="$HOME/.config/.spoofdpi-installer.lock"

  if [[ -n "$script" && -f "$script" ]]; then bundle=$(cd "$(dirname "$script")" && pwd -P); fi
  if [[ -z "$bundle" || ! -f "$bundle/scripts/configure.py" ]]; then
    /usr/bin/curl -q --fail --silent --show-error --location --proto '=https' \
      https://github.com/zznam/spoofdpi-macos-settings/releases/download/v1.6.0/spoofdpi-macos-settings.zip -o "$work/spoofdpi-macos-settings.zip"
    /usr/bin/curl -q --fail --silent --show-error --location --proto '=https' \
      https://raw.githubusercontent.com/zznam/spoofdpi-macos-settings/v1.6.0/release/SHA256SUMS -o "$work/SHA256SUMS"
    if ! (cd "$work" && /usr/bin/shasum -a 256 spoofdpi-macos-settings.zip | /usr/bin/cmp -s - SHA256SUMS); then
      printf 'Release checksum verification failed. Download cancelled.\n' >&2
      return 1
    fi
    /usr/bin/unzip -q "$work/spoofdpi-macos-settings.zip" -d "$work"
    bundle="$work/spoofdpi-macos-settings"
  fi
  [[ -f "$bundle/scripts/configure.py" && -f "$bundle/scripts/proxy_state.py" &&
     -f "$bundle/scripts/components.py" && -f "$bundle/LaunchAgents/$pac_label.plist" ]] || die "The setup bundle is incomplete."

  if [[ -e "$config/.domain-edit-pending" || -L "$config/.domain-edit-pending" ]]; then
    /usr/bin/python3 -EsB "$bundle/scripts/edit_domains.py" --recover
  fi

  printf 'Choose the network service for automatic proxy configuration.\n'
  choose_service
  settings=$(/usr/sbin/networksetup -getautoproxyurl "$service")
  old_url=$(printf '%s\n' "$settings" | sed -n 's/^URL: //p')
  old_enabled=$(printf '%s\n' "$settings" | sed -n 's/^Enabled: //p')
  [[ "$old_enabled" == Yes || "$old_enabled" == No ]] || die "Could not read the current PAC settings for $service."
  case "$old_url" in
    ''|'(null)'|"$pac_url"|http://127.0.0.1:18081/) ;;
    *) other_proxy=true ;;
  esac
  for key in -getwebproxy -getsecurewebproxy -getsocksfirewallproxy -getproxyautodiscovery; do
    settings=$(/usr/sbin/networksetup "$key" "$service")
    if [[ "$settings" == *'Enabled: Yes'* || "$settings" == *'Auto Proxy Discovery: On'* ]]; then other_proxy=true; fi
  done
  if [[ "$other_proxy" == true ]]; then
    confirm "This network service has other proxy settings. Use the local PAC for it?" || die "Setup cancelled."
  fi

  if ! brew=$(find_brew); then
    confirm "Install Homebrew and its command line prerequisites?" || die "Setup requires Homebrew."
    /usr/bin/curl -q --fail --silent --show-error --location --proto '=https' \
      https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh -o "$work/homebrew.sh"
    /bin/bash "$work/homebrew.sh"
    brew=$(find_brew) || die "Homebrew installation did not complete."
  fi
  export PATH="$(dirname "$brew"):$PATH"
  /usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' || die "Install the macOS Command Line Tools and rerun setup."
  if "$brew" list --versions spoofdpi >/dev/null; then
    was_installed=yes
    proxy_label=$("$brew" services info spoofdpi --json | /usr/bin/python3 -c 'import json, sys; print(json.load(sys.stdin)[0]["service_name"])')
    if /bin/launchctl print "$gui/$proxy_label" >/dev/null 2>&1; then was_loaded=yes; fi
  else
    proxy_label=''
  fi
  check_port 8080 "$proxy_label"
  check_port 18081 "$pac_label"
  if [[ -f "$agents/$pac_label.plist" ]] && ! cmp -s "$agents/$pac_label.plist" "$bundle/LaunchAgents/$pac_label.plist"; then
    confirm "Replace the existing PAC launch agent with the setup version?" || die "Setup cancelled."
  fi

  /usr/bin/python3 "$bundle/scripts/components.py" prepare "$config" "$bundle" "$work/originals" "$was_installed" "$was_loaded"
  /usr/bin/python3 "$bundle/scripts/configure.py" "$bundle" "$config" </dev/tty
  /usr/bin/python3 "$bundle/scripts/components.py" capture "$config" "$work/originals"
  /usr/bin/python3 "$bundle/scripts/proxy_state.py" record "$config" "$service"
  if [[ "$was_installed" == no ]]; then
    "$brew" install spoofdpi
    proxy_label=$("$brew" services info spoofdpi --json | /usr/bin/python3 -c 'import json, sys; print(json.load(sys.stdin)[0]["service_name"])')
  fi
  mkdir -p "$agents"
  if /bin/launchctl print "$gui/$pac_label" >/dev/null 2>&1; then /bin/launchctl bootout "$gui/$pac_label"; fi
  /usr/bin/install -m 600 "$bundle/LaunchAgents/$pac_label.plist" "$agents/$pac_label.plist"
  /bin/launchctl bootstrap "$gui" "$agents/$pac_label.plist"
  "$brew" services restart spoofdpi
  for attempt in {1..15}; do
    if services_ready; then break; fi
    sleep 1
  done
  services_ready || die "Local services did not become ready. Check brew services info spoofdpi and the PAC launch agent."
  /usr/bin/python3 "$bundle/scripts/proxy_state.py" enable "$config" "$service"
  rm -f "$config/.domains-retained"
  printf 'SpoofDPI is ready on %s. Use the domain editor to add or remove domains.\n' "$service"
}

main "$@" </dev/tty
