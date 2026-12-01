#!/bin/bash
# All inspection is local. The same script works from a checkout or a pipe.
set -eu

if [[ "$(/usr/bin/uname -s)" != Darwin ]]; then
  printf 'This status check requires macOS.\n' >&2
  exit 1
fi

if /usr/bin/xcode-select -p >/dev/null 2>&1; then
  python=/usr/bin/python3
elif [[ -x /opt/homebrew/bin/python3 ]]; then
  python=/opt/homebrew/bin/python3
elif [[ -x /usr/local/bin/python3 ]]; then
  python=/usr/local/bin/python3
else
  printf 'Status unavailable. This check requires Python 3 from the macOS developer tools or Homebrew.\n' >&2
  exit 1
fi

export LC_ALL=C
exec "$python" -I -B - <<'PY'
import json
import os
from pathlib import Path
import re
import stat
import subprocess

NETWORKSETUP = "/usr/sbin/networksetup"


def read_command(*args):
    try:
        result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace",
                                timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def daemon_state():
    # ucomm contains the executable name, without arguments that might contain domains.
    listing = read_command("/bin/ps", "-axo", "state=,ucomm=")
    observed = False
    suspended = False
    for line in (listing or "").splitlines():
        fields = line.split(None, 1)
        if len(fields) != 2 or not re.fullmatch(r"[IRSTUZX][+<>AELNSsVW]*", fields[0]):
            continue
        observed = True
        if fields[1].strip().rsplit("/", 1)[-1] == "spoofdpi":
            if fields[0].startswith("T"):
                suspended = True
            elif not fields[0].startswith(("Z", "X")):
                return "running"
    if observed:
        return "suspended" if suspended else "stopped"
    for label in ("sh.brew.spoofdpi", "homebrew.mxcl.spoofdpi"):
        job = read_command("/bin/launchctl", "print", "gui/{}/{}".format(os.getuid(), label))
        if (job and re.search(r"^\tstate = running$", job, re.M)
                and re.search(r"^\tprogram = [^\n]*/spoofdpi$", job, re.M)
                and re.search(r"^\tpid = [1-9]\d*$", job, re.M)):
            return "running"
    return "unknown"


def uses_proxy(service, option):
    output = read_command(NETWORKSETUP, option, service)
    if output is None:
        return None
    values = dict(line.split(": ", 1) for line in output.splitlines() if ": " in line)
    if values.get("Enabled") == "No":
        return False
    if values.get("Enabled") != "Yes":
        return None
    if option == "-getautoproxyurl":
        url = values.get("URL")
        if url is None:
            return None
        return bool(re.fullmatch(r"(?i:http://(?:127\.0\.0\.1|localhost)):18081(?:/|/proxy\.pac)?", url))
    if "Server" not in values or "Port" not in values:
        return None
    return values["Server"].lower() in ("localhost", "127.0.0.1") and values["Port"] == "8080"


def report_services():
    print("Network services configured to use SpoofDPI:")
    output = read_command(NETWORKSETUP, "-listallnetworkservices")
    lines = output.splitlines() if output else []
    if not lines or "asterisk" not in lines[0].lower():
        print("  unknown (could not list network services)")
        return False
    matched = False
    incomplete = 0
    for service in lines[1:]:
        if not service or service.startswith("*"):
            continue
        methods = []
        partial = False
        for flag, label in (("-getautoproxyurl", "PAC"), ("-getwebproxy", "HTTP"),
                            ("-getsecurewebproxy", "HTTPS")):
            uses = uses_proxy(service, flag)
            if uses:
                methods.append(label)
            elif uses is None:
                partial = True
        if methods:
            matched = True
            name = "".join(c if c.isprintable() else "?" for c in service)
            print("  {} ({})".format(name, ", ".join(methods)))
        incomplete += partial
    if incomplete:
        print("  unknown settings for {} network service(s)".format(incomplete))
    elif not matched:
        print("  none")
    return incomplete == 0


def unique_domains(entries):
    if not isinstance(entries, list):
        raise ValueError
    names = set()
    for value in entries:
        if not isinstance(value, str):
            raise ValueError
        name = value[2:] if value.startswith("*.") else value
        name = name[:-1] if name.endswith(".") else name
        name = name.encode("idna").decode("ascii").lower()
        labels = name.split(".")
        if (len(name) > 253 or len(labels) < 2 or labels[-1].isdigit()
                or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                           for label in labels)):
            raise ValueError
        names.add(name)
    return names


def array_domains(array):
    # Trailing commas are valid in legacy JavaScript and TOML declarations.
    return unique_domains(json.loads(re.sub(r'("\s*),\s*\]$', r'\1]', array)))


def pac_domains(text):
    # Read the published PAC format as data, including older multiline arrays.
    arrays = re.findall(r"^\s*var\s+PROXY_DOMAINS\s*=\s*(\[.*?\])\s*;", text, re.M | re.S)
    if len(arrays) != 1:
        raise ValueError
    return array_domains(arrays[0])


def saved_domains(text):
    tokens = [s for s in re.split(r"[,\s]+", text.strip()) if s]
    if text.strip() and not tokens:
        raise ValueError
    return unique_domains(tokens)


def rule_domains(text):
    # In TOML-only installations count literal domain arrays in our rules format.
    header = r"""^[ \t]*\[\[[ \t]*(?:rules|"rules"|'rules')[ \t]*\]\][ \t]*(?:#[^\n]*)?$"""
    sections = re.split(header, text, flags=re.M)
    if not re.search(r"^[ \t]*\[[ \t]*app[ \t]*\][ \t]*(?:#.*)?$", sections[0], re.M):
        raise ValueError
    # Unknown tables or inline rule definitions could contain more domains.
    # Restrict the preamble to settings used by our published templates.
    for line in sections[0].splitlines():
        line = line.strip()
        if line and not line.startswith("#") and not re.match(
            r"^(?:\[[ \t]*(?:app|dns|https)[ \t]*\][ \t]*(?:#.*)?$|"
            r"(?:mode|listen-addr|no-tui|https-url|cache|skip)[ \t]*=)", line
        ):
            raise ValueError
    names = set()
    for section in sections[1:]:
        match = re.search(r"^\s*match\s*=\s*\{\s*domains\s*=\s*(\[.*?\])\s*\}",
                          section, re.M | re.S)
        if not match:
            raise ValueError
        names.update(array_domains(match.group(1)))
    return names


def report_domains(config_dir):
    config = Path(config_dir)
    unknown = object()

    def read(name, parse):
        path = config / name
        try:
            if not stat.S_ISREG(path.stat().st_mode):
                return unknown
            return parse(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, RecursionError):
            return unknown

    active = read("proxy.pac", pac_domains)
    saved = read("domains.txt", saved_domains)
    notes = []
    if active is None:
        active = read("spoofdpi.toml", rule_domains)
        if active is None:
            notes.append("no configuration found" if saved is None else "no PAC installed")
        else:
            notes.append("SpoofDPI rules only, no PAC installed")
    if active is unknown:
        count = "unknown"
    else:
        count = str(len(active or ()))
    if saved is unknown:
        notes.append("saved count unknown")
    elif saved is not None and saved != active:
        note = "{} saved".format(len(saved))
        if isinstance(active, set) and len(active) == len(saved):
            note += ", selection differs"
        notes.insert(0, note)
    detail = " (" + ", ".join(notes) + ")" if notes else ""
    print("Configured domains: " + count + detail)
    return active is not unknown and saved is not unknown


state = daemon_state()
print("SpoofDPI: " + state)
services_ok = report_services()
domains_ok = report_domains(Path.home() / ".config" / "spoofdpi")
raise SystemExit(0 if state != "unknown" and services_ok and domains_ok else 1)
PY
