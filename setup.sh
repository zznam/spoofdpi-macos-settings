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

network_write() {
  local output
  # networksetup can report an authorization error while exiting successfully.
  if output=$(/usr/sbin/networksetup "$@" 2>&1) && [[ -z "$output" ]]; then return 0; fi
  printf 'Requesting administrator access to update the PAC settings.\n' >&2
  /usr/bin/sudo -v || return 1
  output=$(/usr/bin/sudo /usr/sbin/networksetup "$@" 2>&1) && [[ -z "$output" ]]
}

configure_network() {
  local result
  if network_write -setautoproxyurl "$service" "$pac_url" &&
     network_write -setautoproxystate "$service" on &&
     result=$(/usr/sbin/networksetup -getautoproxyurl "$service") &&
     [[ "$result" == *"URL: $pac_url"$'\n'"Enabled: Yes"* ]]; then
    return
  fi
  printf 'Could not enable the proxy. Restoring the previous PAC settings.\n' >&2
  case "$old_url" in
    ''|'(null)') network_write -setautoproxyurl "$service" '' || true ;;
    *) network_write -setautoproxyurl "$service" "$old_url" || true ;;
  esac
  if [[ "$old_enabled" == Yes ]]; then
    network_write -setautoproxystate "$service" on || true
  else
    network_write -setautoproxystate "$service" off || true
  fi
  die "Check the Automatic proxy configuration setting for $service in System Settings."
}

main() {
  [[ "$(uname -s)" == Darwin ]] || die "This setup requires macOS."
  [[ "$(id -u)" != 0 ]] || die "Run setup as the signed-in user."
  export LC_ALL=C HOMEBREW_NO_ANALYTICS=1
  local config="$HOME/.config/spoofdpi" gui="gui/$(id -u)" pac_label=local.spoofdpi.pac
  local pac_url=http://127.0.0.1:18081/proxy.pac agents="$HOME/Library/LaunchAgents"
  local bundle='' script=${BASH_SOURCE[0]:-} brew proxy_label service settings old_url old_enabled
  local key other_proxy=false attempt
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
      https://github.com/zznam/spoofdpi-macos-settings/releases/download/v1.1.0/spoofdpi-macos-settings.zip -o "$work/setup.zip"
    /usr/bin/unzip -q "$work/setup.zip" -d "$work"
    bundle="$work/spoofdpi-macos-settings"
  fi
  [[ -f "$bundle/scripts/configure.py" && -f "$bundle/LaunchAgents/$pac_label.plist" ]] || die "The setup bundle is incomplete."

  printf 'Choose the network service for automatic proxy configuration.\n'
  choose_service
  settings=$(/usr/sbin/networksetup -getautoproxyurl "$service")
  old_url=$(printf '%s\n' "$settings" | sed -n 's/^URL: //p')
  old_enabled=$(printf '%s\n' "$settings" | sed -n 's/^Enabled: //p')
  [[ "$old_enabled" == Yes || "$old_enabled" == No ]] || die "Could not read the current PAC settings for $service."
  if [[ -n "$old_url" && "$old_url" != '(null)' && "$old_url" != "$pac_url" ]]; then other_proxy=true; fi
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
  "$brew" list --versions spoofdpi >/dev/null || "$brew" install spoofdpi
  /usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' || die "Install the macOS Command Line Tools and rerun setup."
  proxy_label=$("$brew" services info spoofdpi --json | /usr/bin/python3 -c 'import json, sys; print(json.load(sys.stdin)[0]["service_name"])')
  check_port 8080 "$proxy_label"
  check_port 18081 "$pac_label"
  if [[ -f "$agents/$pac_label.plist" ]] && ! cmp -s "$agents/$pac_label.plist" "$bundle/LaunchAgents/$pac_label.plist"; then
    confirm "Replace the existing PAC launch agent with the setup version?" || die "Setup cancelled."
  fi

  /usr/bin/python3 "$bundle/scripts/configure.py" "$bundle" "$config" </dev/tty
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
  if [[ "$old_enabled" != Yes || "$old_url" != "$pac_url" ]]; then configure_network; fi
  printf 'SpoofDPI is ready on %s. Rerun setup to edit the local domain list.\n' "$service"
}

main "$@" </dev/tty
