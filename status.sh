#!/bin/bash
# All inspection is local. The same script works from a checkout or a pipe.
set -eu

usage='Usage: status.sh [--json] [--health] [--permissions] [--service NAME] [--watch SECONDS [--count N]]'
if [[ $# -eq 1 && ( "$1" == --help || "$1" == -h ) ]]; then
  printf '%s\n' "$usage"
  exit 0
fi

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
exec "$python" -I -B - "$@" <<'PY'
import argparse
import http.client
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import time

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


def service_routes(wanted):
    output = read_command(NETWORKSETUP, "-listallnetworkservices")
    lines = output.splitlines() if output else []
    if not lines or "asterisk" not in lines[0].lower():
        return [], None, "unknown"
    routes = []
    incomplete = 0
    state = "missing"
    for entry in lines[1:]:
        disabled = entry.startswith("*")
        service = entry[1:] if disabled else entry
        if not service or (wanted is not None and service != wanted):
            continue
        state = "disabled" if disabled else "enabled"
        if disabled:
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
            name = "".join(c if c.isprintable() else "?" for c in service)
            routes.append({"name": name, "methods": methods})
        incomplete += partial
    return routes, incomplete, state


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


def open_config_file(config, name, mode, guard_links, **kwargs):
    if guard_links and (config.is_symlink() or config.parent.is_symlink()):
        raise OSError("Linked configuration directory")
    flags = os.O_RDONLY | os.O_NONBLOCK
    fd = os.open(config / name, flags | os.O_NOFOLLOW if guard_links else flags)
    return os.fdopen(fd, mode, **kwargs)


def domain_counts(config, guard_links):
    unknown = object()

    def read(name, parse):
        try:
            with open_config_file(config, name, "r", guard_links, encoding="utf-8") as f:
                if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                    return unknown
                return parse(f.read())
        except FileNotFoundError:
            return None
        except (OSError, ValueError, RecursionError):
            return unknown

    active = read("proxy.pac", pac_domains)
    saved = read("domains.txt", saved_domains)
    source = "pac"
    if active is None:
        active = read("spoofdpi.toml", rule_domains)
        source = "none" if active is None else "toml"
    saved_state = "unreadable" if saved is unknown else "absent" if saved is None else "present"
    return {
        "configured": None if active is unknown else len(active or ()),
        "source": source,
        "saved": len(saved) if isinstance(saved, set) else None,
        "saved_state": saved_state,
        "matches_saved": active == saved if isinstance(active, set) and isinstance(saved, set) else None,
    }


PROXY_PORT = 8080
PAC_PORT = 18081


def proxy_listener():
    # Send no request. An unrelated process might own the listening socket.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(2)
            probe.connect(("127.0.0.1", PROXY_PORT))
    except OSError:
        return "unreachable"

    rows = read_command("/usr/sbin/lsof", "-nP", "-a", "-i4TCP:" + str(PROXY_PORT), "-sTCP:LISTEN", "-Fpcn")
    owners = set()
    wildcard = False
    command = ""
    for row in (rows or "").splitlines():
        if row.startswith("p"):
            command = ""
        elif row.startswith("c"):
            command = row[1:]
        elif row in ("n127.0.0.1:" + str(PROXY_PORT), "n*:" + str(PROXY_PORT)):
            owners.add(command)
            wildcard = wildcard or row.startswith("n*")
    if not owners or "" in owners:
        return "owner_unknown"
    if owners != {"spoofdpi"}:
        return "other_process"
    return "non_loopback_bind" if wildcard else "ok"


def pac_response(path, expected):
    connection = http.client.HTTPConnection("127.0.0.1", PAC_PORT, timeout=2)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        if response.status != 200:
            return "http_error"
        mime = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
        if mime not in ("application/x-ns-proxy-autoconfig", "application/x-javascript-config"):
            return "wrong_mime"
        if response.length is not None and response.length != len(expected):
            return "content_mismatch"
        return "ok" if response.read(len(expected) + 1) == expected else "content_mismatch"
    except (OSError, http.client.HTTPException):
        return "unreachable"
    finally:
        connection.close()


def check_health(config, daemon, guard_links):
    listener = proxy_listener()
    paths = ("/proxy.pac", "/")
    try:
        with open_config_file(config, "proxy.pac", "rb", guard_links) as f:
            expected = f.read() if stat.S_ISREG(os.fstat(f.fileno()).st_mode) else None
    except OSError:
        expected = None
    pac = {path: "local_file_unavailable" if expected is None else pac_response(path, expected) for path in paths}
    if daemon == "stopped":
        state = "stopped"
    elif daemon == "running" and listener == "ok" and all(result == "ok" for result in pac.values()):
        state = "healthy"
    else:
        state = "degraded"
    return {"state": state, "proxy_listener": listener, "pac": pac}


def file_permissions(config):
    # Only these installer-owned names can appear in output. User exports are outside this audit.
    selection = {"domains.txt": None, "proxy.pac": None, "spoofdpi.toml": None}
    managed = dict(selection)
    managed.update({
        "pac_server.py": None, "restore-state.json": None,
        ".setup-components": {**selection, "pac_server.py": None, "receipt.json": None,
                              "local.spoofdpi.pac.plist": None},
        ".domain-edit-pending": {"before": selection, "after": selection, "runtime.json": None,
                                 ".runtime.tmp": None, ".replace": None},
    })
    findings = []
    checked = 0

    def inspect(path, children, role):
        nonlocal checked
        try:
            info = path.lstat()
        except FileNotFoundError:
            return
        except OSError:
            findings.append({"item": role, "issue": "unreadable"})
            return
        checked += 1
        if stat.S_ISLNK(info.st_mode):
            findings.append({"item": role, "issue": "symbolic_link"})
            return
        valid = stat.S_ISREG(info.st_mode) if children is None else stat.S_ISDIR(info.st_mode)
        if not valid:
            findings.append({"item": role, "issue": "unexpected_type"})
            return
        if info.st_uid != os.getuid():
            findings.append({"item": role, "issue": "other_owner"})
        if info.st_mode & 0o077:
            findings.append({"item": role, "issue": "group_or_other_permissions"})
        if children:
            for name, nested in children.items():
                inspect(path / name, nested, name if role == "config" else role + "/" + name)

    if config.parent.is_symlink():
        checked += 1
        findings.append({"item": "config parent", "issue": "symbolic_link"})
    else:
        inspect(config, managed, "config")
    state = "review" if findings else ("ok" if checked else "absent")
    return {"state": state, "checked": checked, "findings": findings}


def print_text(report):
    print("SpoofDPI: " + report["daemon"])
    print("Network services configured to use SpoofDPI:")
    for service in report["services"]:
        print("  {} ({})".format(service["name"], ", ".join(service["methods"])))
    focused = report.get("service_filter")
    if focused and focused["state"] != "enabled":
        print("  Requested service: " + focused["state"])
    incomplete = report["incomplete_services"]
    if incomplete is None:
        print("  unknown (could not list network services)")
    elif incomplete:
        print("  unknown settings for {} network service(s)".format(incomplete))
    elif not report["services"] and (not focused or focused["state"] == "enabled"):
        print("  none")

    domains = report["domains"]
    notes = []
    if domains["source"] == "none":
        notes.append("no configuration found" if domains["saved_state"] == "absent" else "no PAC installed")
    elif domains["source"] == "toml":
        notes.append("SpoofDPI rules only, no PAC installed")
    if domains["saved_state"] == "unreadable":
        notes.append("saved count unknown")
    elif domains["saved"] is not None and not domains["matches_saved"]:
        note = "{} saved".format(domains["saved"])
        if domains["matches_saved"] is False and domains["configured"] == domains["saved"]:
            note += ", selection differs"
        notes.insert(0, note)
    detail = " (" + ", ".join(notes) + ")" if notes else ""
    count = domains["configured"]
    print("Configured domains: " + ("unknown" if count is None else str(count)) + detail)

    audit = report.get("permissions")
    if audit:
        print("File permissions: {} ({} items checked)".format(audit["state"], audit["checked"]))
        for finding in audit["findings"]:
            print("  {}: {}".format(finding["item"], finding["issue"].replace("_", " ")))

    health = report["health"]
    if health is not None:
        print("Health: " + health["state"])
        print("  Proxy listener: " + health["proxy_listener"].replace("_", " "))
        for path, result in health["pac"].items():
            print("  PAC {}: {}".format(path, result.replace("_", " ")))


def snapshot(args):
    config = Path.home() / ".config" / "spoofdpi"
    daemon = daemon_state()
    services, partial, service_state = service_routes(args.service)
    domains = domain_counts(config, args.permissions)
    incomplete = []
    if daemon == "unknown":
        incomplete.append("daemon")
    if partial != 0 or (args.service is not None and service_state == "missing"):
        incomplete.append("network_services")
    if domains["configured"] is None:
        incomplete.append("configured_domains")
    if domains["saved_state"] == "unreadable":
        incomplete.append("saved_domains")
    health = check_health(config, daemon, args.permissions) if args.health else None
    report = {"schema_version": 1, "daemon": daemon, "services": services, "incomplete_services": partial,
              "domains": domains, "incomplete": incomplete, "health": health}
    if args.service is not None:
        # The filter may be a typo or contain private input. Emit only the matched state.
        report["service_filter"] = {"state": service_state}
    audit_failed = False
    if args.permissions:
        report["permissions"] = file_permissions(config)
        audit_failed = report["permissions"]["state"] == "review"
    failed = bool(incomplete or audit_failed or (health and health["state"] != "healthy"))
    return report, int(failed)


class StatusParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's default diagnostic echoes the invalid argument.
        self.exit(2, self.format_usage())


def main(args):
    parser = StatusParser(prog="status.sh", allow_abbrev=False)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--health", action="store_true")
    parser.add_argument("--permissions", action="store_true")
    parser.add_argument("--service", metavar="NAME")
    parser.add_argument("--watch", type=int, metavar="SECONDS")
    parser.add_argument("--count", type=int, metavar="N")
    options = parser.parse_args(args)
    if (options.watch is not None and not 1 <= options.watch <= 86400
            or options.count is not None and (options.watch is None or not 1 <= options.count <= 1000000)
            or options.service == ""):
        parser.error("invalid options")
    samples = 0
    while True:
        report, code = snapshot(options)
        samples += 1
        if options.json:
            print(json.dumps(report))
        else:
            if options.watch:
                print("Sample {}".format(samples))
            print_text(report)
        sys.stdout.flush()
        if options.watch is None or options.count == samples:
            return code
        time.sleep(options.watch)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
    except BrokenPipeError:
        # A consumer such as head can stop reading a watch stream early.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(0)
PY
