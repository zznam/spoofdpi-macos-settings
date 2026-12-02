#!/bin/bash
# Run from a release ZIP or directly from a pipe. No domain belongs on the command line.
set -eu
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
from functools import lru_cache
import getpass
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from urllib.parse import urlsplit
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


def parse_query(value, url_mode):
    if not url_mode:
        return normalize_host(value), ("https", "http")
    raw = value.strip()
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c == "\\" for c in raw):
        raise ValueError
    url = urlsplit(raw)
    if (url.scheme not in ("https", "http") or not url.hostname or url.netloc.endswith(":")
            or url.port == 0 or "[" in url.netloc or "]" in url.netloc):
        raise ValueError
    return normalize_host(url.hostname), (url.scheme,)


def body_lines(text):
    return [line.strip() for line in text.splitlines() if line.strip()]


def load_pac(path):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), encoding="utf-8") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                return None
            text = source.read()
        declaration = re.match(r"\s*var\s+PROXY_DOMAINS\s*=\s*(\[[^\]]*\])\s*;", text)
        if not declaration:
            return None
        body = body_lines(text[declaration.end():])
        expected = body_lines(PAC_FUNCTION)
        if body not in (expected, expected[:1] + expected[2:]):
            return None
        literal = re.sub(r'("\s*),\s*\]$', r'\1]', declaration[1])
        entries = json.loads(literal)
        if not isinstance(entries, list) or any(
                not isinstance(d, str) or normalize_host(d) != d for d in entries):
            return None
        return frozenset(entries)
    except (OSError, ValueError, RecursionError):
        return None


def pac_route(domains, host):
    if domains is None:
        return "unknown"
    labels = host.split(".")
    matched = any(".".join(labels[i:]) in domains for i in range(len(labels)))
    return "proxy-fallback" if matched else "direct"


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


def ask_query(repeat, url_mode):
    prompt = "{} to check (hidden, Return to {}): ".format(
        "URL" if url_mode else "Domain", "finish" if repeat else "cancel")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        while True:
            value = getpass.getpass(prompt)
            if not value.strip():
                return None
            try:
                return parse_query(value, url_mode)
            except ValueError:
                if url_mode:
                    print("Enter an HTTP or HTTPS URL with a domain name and a valid port.", file=sys.stderr)
                else:
                    print("Enter a hostname without a URL, path, port, IP address, or wildcard.", file=sys.stderr)


def make_resolver(settings):
    # One settings snapshot per batch, or per interactive query. Load a recognized PAC only on demand.
    @lru_cache(maxsize=1)
    def domains():
        return load_pac(Path.home() / ".config/spoofdpi/proxy.pac")

    def resolve(host, schemes):
        if settings is None:
            return {s: ("unknown", "The system proxy settings could not be read.") for s in schemes}
        return {s: configured_route(settings, s, host, lambda: pac_route(domains(), host)) for s in schemes}

    return resolve


def report_query(routes, explain):
    rows = [(s.upper(), result) for s, result in routes.items()]
    if len(rows) == 2:
        https, http = routes["https"], routes["http"]
        if https == http or (not explain and https[0] == http[0]):
            rows = [("Configured route", https)]
    for label, (result, reason) in rows:
        print(label + ": " + RESULT[result] + (" " + reason if explain else ""))
    return all(result != "unknown" for result, reason in routes.values())


def report_file(path, url_mode):
    counts = {s: dict.fromkeys(RESULT, 0) for s in ("https", "http")}
    checked = invalid = unknown = 0
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError
            settings = read_settings()
            resolve = make_resolver(settings)
            for index, line in enumerate(source):
                try:
                    value = line.decode("utf-8-sig" if index == 0 else "utf-8").strip()
                    if not value or value.startswith("#"):
                        continue
                    host, schemes = parse_query(value, url_mode)
                except ValueError:
                    invalid += 1
                    continue
                routes = resolve(host, schemes)
                checked += 1
                unknown += any(result == "unknown" for result, reason in routes.values())
                for scheme, (result, reason) in routes.items():
                    counts[scheme][result] += 1
    except (OSError, ValueError):
        print("Could not read a regular local input file.", file=sys.stderr)
        return 1
    print("Entries checked: {}. Invalid entries: {}. Entries with unknown routes: {}.".format(
        checked, invalid, unknown))
    for scheme, totals in counts.items():
        print(scheme.upper() + ": " + ", ".join(
            "{} {}".format(totals[key], label) for key, label in (
                ("proxy-fallback", "SpoofDPI with direct fallback"), ("proxy", "SpoofDPI"),
                ("direct", "direct"), ("other", "another proxy"), ("unknown", "unknown"))))
    return int(bool(invalid or unknown or settings is None))


USAGE = "Usage: route.sh [--url] [--repeat] [--explain] | route.sh [--url] --file FILE"


def main(args=()):
    options = list(args)
    if options in (["--help"], ["-h"]):
        print(USAGE)
        return 0
    path = None
    if "--file" in options:
        index = options.index("--file")
        if index + 1 == len(options) or not options[index + 1] or options[index + 1].startswith("--"):
            print(USAGE, file=sys.stderr)
            return 2
        path = options[index + 1]
        del options[index:index + 2]
    flags = set(options)
    if flags - {"--url", "--repeat", "--explain"} or (path and flags - {"--url"}):
        print(USAGE, file=sys.stderr)
        return 2
    url_mode = "--url" in flags
    if path is not None:
        return report_file(path, url_mode)
    repeat = "--repeat" in flags
    explain = "--explain" in flags
    if not repeat:
        settings = read_settings()
        if settings is None:
            print("Could not read the current macOS proxy settings.", file=sys.stderr)
            return 1
    status = 0
    while True:
        try:
            query = ask_query(repeat, url_mode)
        except (getpass.GetPassWarning, OSError):
            print("Run this check in a foreground Terminal with hidden input available.", file=sys.stderr)
            return 1
        except (EOFError, KeyboardInterrupt):
            query = None
        if query is None:
            print("Session finished." if repeat else "Check cancelled.")
            return status
        if repeat:
            settings = read_settings()
        if settings is None:
            print("Could not read the current macOS proxy settings.", file=sys.stderr)
            status = 1
        elif not report_query(make_resolver(settings)(*query), explain):
            status = 1
        if not repeat:
            return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
PY
