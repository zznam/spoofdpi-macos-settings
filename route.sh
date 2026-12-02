#!/bin/bash
# Run from a release ZIP or directly from a pipe. No domain belongs on the command line.
set -eu
for option in "$@"; do
  case "$option" in
    --explain|--repeat) ;;
    *) printf 'Usage: route.sh [--explain] [--repeat]. Enter hostnames at the hidden prompt.\n' >&2; exit 2 ;;
  esac
done
if [[ "$(/usr/bin/uname -s)" != Darwin ]]; then
  printf 'This route check requires macOS.\n' >&2
  exit 1
fi
if /usr/bin/xcode-select -p >/dev/null 2>&1; then
  python=/usr/bin/python3
elif [[ -x /opt/homebrew/bin/python3 ]]; then
  python=/opt/homebrew/bin/python3
elif [[ -x /usr/local/bin/python3 ]]; then
  python=/usr/local/bin/python3
else
  printf 'Install Python 3 through the macOS developer tools or Homebrew to use this check.\n' >&2
  exit 1
fi
exec "$python" -I -B - "$@" <<'PY'
import getpass
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import warnings

LOCAL_PAC = re.compile(r"(?i:http://(?:localhost|127\.0\.0\.1)):18081(?:/proxy\.pac|/)?")
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
RESULT = {
    "proxy-fallback": "SpoofDPI first, with a direct fallback.",
    "proxy": "SpoofDPI.",
    "direct": "Direct.",
    "other": "Another proxy.",
    "unknown": "Unknown from the available local settings.",
}

# Recognize both published PAC bodies. Read only the literal array and never run JavaScript from a PAC.
PAC_FUNCTION = r'''function FindProxyForURL(url, host) {
  host = host.toLowerCase().replace(/\.$/, "");
  for (var i = 0; i < PROXY_DOMAINS.length; i++) {
    var d = PROXY_DOMAINS[i];
    if (host === d || shExpMatch(host, "*." + d)) {
      return "PROXY 127.0.0.1:8080; DIRECT";
    }
  }
  return "DIRECT";
}'''


def normalize_host(value):
    name = value.strip()
    name = name[:-1] if name.endswith(".") else name
    host = name.encode("idna").decode("ascii").lower()
    labels = host.split(".")
    if (len(host) > 253 or labels[-1].isdigit()
            or not all(LABEL.fullmatch(label) for label in labels)):
        raise ValueError("Invalid hostname")
    return host


def body_lines(text):
    return [line.strip() for line in text.splitlines() if line.strip()]


def pac_route(path, host):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), encoding="utf-8") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                return "unknown"
            text = source.read()
        declaration = re.match(r"\s*var\s+PROXY_DOMAINS\s*=\s*(\[[^\]]*\])\s*;", text)
        if not declaration:
            return "unknown"
        body = body_lines(text[declaration.end():])
        expected = body_lines(PAC_FUNCTION)
        if body not in (expected, expected[:1] + expected[2:]):
            return "unknown"
        literal = re.sub(r'("\s*),\s*\]$', r'\1]', declaration[1])
        entries = json.loads(literal)
        if not isinstance(entries, list) or any(
                not isinstance(d, str) or normalize_host(d) != d for d in entries):
            return "unknown"
        return "proxy-fallback" if any(host == d or host.endswith("." + d) for d in entries) else "direct"
    except (OSError, ValueError, RecursionError):
        return "unknown"


def read_settings():
    # Only read the effective system configuration. No hostname is passed to this process.
    getter = """ObjC.import('SystemConfiguration');
ObjC.bindFunction('SCDynamicStoreCopyProxies', ['id', ['void *']]);
const p = $.SCDynamicStoreCopyProxies(null);
if (!p || p.isNil()) throw Error('Unavailable');
JSON.stringify(ObjC.deepUnwrap(p));"""
    try:
        raw = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", getter],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             check=True, timeout=8)
        settings = json.loads(raw.stdout)
        return settings if isinstance(settings, dict) else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def manual_bypass(settings, host):
    if host == "localhost" or (settings.get("ExcludeSimpleHostnames") and "." not in host):
        return True
    rules = settings.get("ExceptionsList", [])
    if not isinstance(rules, list):
        return None
    unsupported = False
    for pattern in rules:
        if not isinstance(pattern, str):
            unsupported = True
            continue
        pattern = pattern.lower()
        if pattern == host:
            return True
        if "/" in pattern:
            # Native static exceptions compare IP networks only to numeric input.
            # Never resolve a DNS name to test whether it belongs to a subnet.
            try:
                network, width = pattern.split("/", 1)
                if re.fullmatch(r"[0-9]+(?:\.[0-9]+){0,2}", network):
                    network += ".0" * (3 - network.count("."))
                ipaddress.ip_network(network + "/" + width, strict=False)
            except ValueError:
                unsupported = True
        elif pattern.startswith(("*.", ".")):
            suffix = pattern.split(".", 1)[1]
            if "*" in suffix or "?" in suffix:
                unsupported = True
            elif host.endswith("." + suffix):
                return True
        elif "*" in pattern or "?" in pattern:
            unsupported = True
    return None if unsupported else False


def configured_route(settings, scheme, host, pac_decision):
    if settings.get("__SUPPLEMENTAL__") or settings.get("ProxyAutoDiscoveryEnable"):
        return "unknown", "The active settings use scoped proxy rules or automatic discovery."
    if settings.get("ProxyAutoConfigJavaScript"):
        return "unknown", "The system has custom PAC logic."
    if settings.get("ProxyAutoConfigEnable"):
        url = settings.get("ProxyAutoConfigURLString")
        if not isinstance(url, str) or not LOCAL_PAC.fullmatch(url):
            return "unknown", "The system selected a different PAC configuration."
        result = pac_decision()
        if result == "proxy-fallback":
            return result, "The hostname matches a domain or subdomain covered by the local PAC."
        if result == "direct":
            return result, "The hostname falls outside the local PAC selection."
        return result, "The local PAC could not be read or recognized."
    prefix = scheme.upper()
    manual = settings.get(prefix + "Enable")
    socks = settings.get("SOCKSEnable")
    if not manual and not socks:
        return "direct", "No proxy is enabled for this protocol."
    bypass = manual_bypass(settings, host)
    if bypass is None:
        return "unknown", "The manual proxy has a bypass rule the checker cannot interpret."
    if bypass:
        return "direct", "A manual proxy bypass applies to this hostname."
    if not manual:
        if settings.get("SOCKSProxy"):
            return "other", "The system selected a SOCKS proxy."
        return "unknown", "The SOCKS proxy settings are incomplete."
    server = settings.get(prefix + "Proxy")
    if not isinstance(server, str) or not server:
        return "unknown", "The manual proxy settings are incomplete."
    if server.lower() in ("localhost", "127.0.0.1") and str(settings.get(prefix + "Port")) == "8080":
        return "proxy", "The manual proxy points to the local SpoofDPI endpoint."
    return "other", "The manual settings point to another proxy."


def ask_host(repeat):
    prompt = "Domain to check (hidden, Return to {}): ".format("finish" if repeat else "cancel")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        while True:
            value = getpass.getpass(prompt)
            if not value.strip():
                return None
            try:
                return normalize_host(value)
            except ValueError:
                print("Enter a hostname without a URL, path, port, IP address, or wildcard.", file=sys.stderr)


def report_query(settings, host, explain):
    cached = None

    def decision():
        nonlocal cached
        if cached is None:
            cached = pac_route(Path.home() / ".config/spoofdpi/proxy.pac", host)
        return cached

    https = configured_route(settings, "https", host, decision)
    http = configured_route(settings, "http", host, decision)
    if https == http or (not explain and https[0] == http[0]):
        rows = [("Configured route", https)]
    else:
        rows = [("HTTPS", https), ("HTTP", http)]
    for label, (result, reason) in rows:
        print(label + ": " + RESULT[result] + (" " + reason if explain else ""))
    return https[0] != "unknown" and http[0] != "unknown"


def main(args=()):
    repeat = "--repeat" in args
    explain = "--explain" in args
    if not repeat:
        settings = read_settings()
        if settings is None:
            print("Could not read the current macOS proxy settings.", file=sys.stderr)
            return 1
    status = 0
    while True:
        try:
            host = ask_host(repeat)
        except (getpass.GetPassWarning, OSError):
            print("Run this check in a foreground Terminal with hidden input available.", file=sys.stderr)
            return 1
        except (EOFError, KeyboardInterrupt):
            host = None
        if host is None:
            print("Session finished." if repeat else "Check cancelled.")
            return status
        if repeat:
            settings = read_settings()
        if settings is None:
            print("Could not read the current macOS proxy settings.", file=sys.stderr)
            status = 1
        elif not report_query(settings, host, explain):
            status = 1
        if not repeat:
            return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
PY
