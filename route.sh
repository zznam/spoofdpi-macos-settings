#!/bin/bash
# Run from a release ZIP or directly from a pipe. No domain belongs on the command line.
set -eu
if [[ $# != 0 ]]; then
  printf 'Run route.sh without arguments and enter the hostname at the hidden prompt.\n' >&2
  exit 2
fi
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
exec "$python" -I -B - <<'PY'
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
    if (settings is None or settings.get("__SUPPLEMENTAL__") or settings.get("ProxyAutoDiscoveryEnable")
            or settings.get("ProxyAutoConfigJavaScript")):
        return "unknown"
    if settings.get("ProxyAutoConfigEnable"):
        url = settings.get("ProxyAutoConfigURLString")
        if not isinstance(url, str) or not LOCAL_PAC.fullmatch(url):
            return "unknown"
        return pac_decision()
    prefix = scheme.upper()
    manual = settings.get(prefix + "Enable")
    socks = settings.get("SOCKSEnable")
    if not manual and not socks:
        return "direct"
    bypass = manual_bypass(settings, host)
    if bypass is None:
        return "unknown"
    if bypass:
        return "direct"
    if not manual:
        return "other" if settings.get("SOCKSProxy") else "unknown"
    server = settings.get(prefix + "Proxy")
    if not isinstance(server, str) or not server:
        return "unknown"
    if server.lower() in ("localhost", "127.0.0.1") and str(settings.get(prefix + "Port")) == "8080":
        return "proxy"
    return "other"


def main():
    settings = read_settings()
    if settings is None:
        print("Could not read the current macOS proxy settings.", file=sys.stderr)
        return 1
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        while True:
            try:
                value = getpass.getpass("Domain to check (hidden, Return to cancel): ")
            except (getpass.GetPassWarning, OSError):
                print("Run this check in a foreground Terminal with hidden input available.", file=sys.stderr)
                return 1
            except (EOFError, KeyboardInterrupt):
                print("Check cancelled.", file=sys.stderr)
                return 0
            if not value.strip():
                print("Check cancelled.")
                return 0
            try:
                host = normalize_host(value)
                break
            except ValueError:
                print("Enter a hostname without a URL, path, port, IP address, or wildcard.", file=sys.stderr)

    cached = None
    def decision():
        nonlocal cached
        if cached is None:
            cached = pac_route(Path.home() / ".config/spoofdpi/proxy.pac", host)
        return cached

    https = configured_route(settings, "https", host, decision)
    http = configured_route(settings, "http", host, decision)
    if https == http:
        print("Configured route: " + RESULT[https])
    else:
        print("HTTPS: " + RESULT[https])
        print("HTTP: " + RESULT[http])
    return 1 if "unknown" in (https, http) else 0


if __name__ == "__main__":
    sys.exit(main())
PY
