"""Keep the original macOS PAC settings on this Mac and restore them at uninstall."""

import getpass
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import tempfile
import warnings

NETWORKSETUP = "/usr/sbin/networksetup"
SUDO = "/usr/bin/sudo"
PREFERENCES = Path("/Library/Preferences/SystemConfiguration/preferences.plist")
LOCAL_URL = "http://127.0.0.1:18081/proxy.pac"
LOCAL = {"url": LOCAL_URL, "enabled": True}
OFF = {"url": "", "enabled": False}


class RestoreError(Exception):
    pass


def command(args, text=None):
    return subprocess.run(args, input=text, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          encoding="utf-8", errors="replace", env=dict(os.environ, LC_ALL="C"))


def get_pac(service):
    result = command([NETWORKSETUP, "-getautoproxyurl", service])
    match = re.fullmatch(r"URL: ?([^\r\n]*)\nEnabled: (Yes|No)\s*", result.stdout)
    if result.returncode or not match:
        raise RestoreError("Could not read the automatic proxy settings for " + service + ".")
    url, enabled = match.groups()
    return {"url": "" if url == "(null)" else url, "enabled": enabled == "Yes"}


def local_url(url):
    return isinstance(url, str) and bool(re.fullmatch(
        r"(?i:http://(?:127\.0\.0\.1|localhost)):18081(?:/|/proxy\.pac)?", url))


def using_local(settings):
    return settings["enabled"] and local_url(settings["url"])


def service_names(enabled_only=False):
    result = command([NETWORKSETUP, "-listallnetworkservices"])
    lines = result.stdout.splitlines()
    if result.returncode or not lines or "asterisk" not in lines[0].lower():
        raise RestoreError("Could not list macOS network services.")
    return [line.lstrip("*") for line in lines[1:] if line and not (enabled_only and line.startswith("*"))]


def service_ids():
    # networksetup takes names. The persistent ID also lets us recognize renames
    # and avoid restoring into a same-named service in another network location.
    try:
        with PREFERENCES.open("rb") as source:
            prefs = plistlib.load(source)
        location = prefs["CurrentSet"].rsplit("/", 1)[1]
        active = prefs["Sets"][location]["Network"]["Service"]
        return {prefs["NetworkServices"][i]["UserDefinedName"]: i for i in active
                if "UserDefinedName" in prefs["NetworkServices"].get(i, {})}
    except (OSError, KeyError, IndexError, ValueError, plistlib.InvalidFileException):
        return {}


def valid_setting(value):
    return (isinstance(value, dict) and isinstance(value.get("enabled"), bool)
            and isinstance(value.get("url"), str) and not re.search(r"[\x00-\x1f\x7f]", value["url"]))


def load(path):
    if path.is_symlink():
        raise RestoreError("The restore journal must be a local regular file.")
    if not path.exists():
        return {}
    message = "Cannot read the saved proxy settings. Keep the restore journal and check it before retrying."
    try:
        journal = json.loads(path.read_text(encoding="utf-8"))
        entries = journal["services"]
        if journal["version"] != 1 or not isinstance(entries, dict):
            raise ValueError()
        for entry in entries.values():
            if (not isinstance(entry, dict) or "before" not in entry
                    or not isinstance(entry.get("service"), str) or not entry["service"]):
                raise ValueError()
            if entry["before"] is not None and not valid_setting(entry["before"]):
                raise ValueError()
            if "target" in entry and not valid_setting(entry["target"]):
                raise ValueError()
            if entry.get("id") is not None and not isinstance(entry["id"], str):
                raise ValueError()
        return entries
    except (OSError, ValueError, KeyError, TypeError):
        raise RestoreError(message) from None


def save(path, entries):
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".restore-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump({"version": 1, "services": entries}, file, ensure_ascii=True)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def record(path, service):
    entries = load(path)
    ids = service_ids()
    ident = ids.get(service)
    key = ident or service
    if ident and service in entries and not entries[service].get("id"):
        entries[key] = entries.pop(service)
        entries[key]["id"] = ident
    if not ident and any(e.get("id") and e["service"] == service for e in entries.values()):
        raise RestoreError("Could not identify the previously saved network service. Retry setup.")
    existing = entries.get(key)
    if existing is None:
        before = get_pac(service)
        entries[key] = {"service": service, "id": ids.get(service),
                        "before": None if using_local(before) else before}
    else:
        existing["service"] = service
        # A setup following an interrupted uninstall starts a new restore attempt.
        existing.pop("target", None)
    save(path, entries)


def choice(prompt, default, allowed):
    while True:
        answer = input(prompt).strip().lower() or default
        if answer in allowed:
            return answer


def legacy_target(service):
    print("No saved proxy settings for " + service + ".")
    answer = choice("Use direct connections or enter the previous PAC settings? "
                    "[d]isable, [e]nter previous settings, or [c]ancel [c]: ", "c", {"d", "e", "c"})
    if answer == "c":
        raise RestoreError("Cancelled. The local services and restore journal are available for retry.")
    if answer == "d":
        return OFF.copy()
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            url = getpass.getpass("Previous PAC URL (hidden): ").strip()
        except getpass.GetPassWarning:
            raise RestoreError("Cannot hide the previous PAC URL. Retry in a foreground Terminal.") from None
    if not url or local_url(url) or re.search(r"[\x00-\x1f\x7f]", url):
        raise RestoreError("Enter a previous PAC URL, or choose disable to clear it.")
    enabled = choice("Was that proxy enabled? [y/n]: ", "", {"y", "n"})
    return {"url": url, "enabled": enabled == "y"}


def admin():
    if subprocess.run([SUDO, "-v"]).returncode:
        raise RestoreError("Administrator authorization is needed to restore the proxy settings.")


def write_setting(option, service, value):
    args = [NETWORKSETUP, option, service, value]
    result = command(args)
    if result.returncode == 0 and not result.stdout.strip():
        return True
    admin()
    result = command([SUDO] + args)
    return result.returncode == 0 and not result.stdout.strip()


def clear_absent_url(service):
    # Some macOS versions retain the URL after an empty networksetup write.
    # Lock the preferences and preserve the service's other proxy properties.
    ident = service_ids().get(service, "")
    if not re.fullmatch(r"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}", ident):
        raise RestoreError("Could not identify the network service to clear its PAC URL.")
    transaction = """
ObjC.import('SystemConfiguration')
ObjC.bindFunction('SCPreferencesPathGetValue', ['id', ['void *', 'id']])
function run(argv) {
    const prefs = $.SCPreferencesCreate(null, $('SpoofDPI PAC restoration'), null);
    if (!$.SCPreferencesLock(prefs, true)) throw Error('Cannot lock preferences');
    try {
        const path = $('/NetworkServices/' + argv[0] + '/Proxies');
        const old = $.SCPreferencesPathGetValue(prefs, path);
        if (!old || !old.isKindOfClass($.NSDictionary)) throw Error('Missing proxy settings');
        const updated = $.NSMutableDictionary.dictionaryWithDictionary(old);
        updated.removeObjectForKey('ProxyAutoConfigURLString');
        if (!$.SCPreferencesPathSetValue(prefs, path, updated) ||
            !$.SCPreferencesCommitChanges(prefs) || !$.SCPreferencesApplyChanges(prefs))
            throw Error('Could not save proxy settings');
    } finally {
        $.SCPreferencesUnlock(prefs);
    }
}"""
    admin()
    result = command([SUDO, "/usr/bin/osascript", "-l", "JavaScript", "-e", transaction, ident])
    if result.returncode or get_pac(service)["url"]:
        raise RestoreError("Could not clear the PAC URL for " + service + ".")


def apply_setting(service, target):
    current = get_pac(service)
    if current["url"] != target["url"]:
        ok = write_setting("-setautoproxyurl", service, target["url"])
        if not target["url"] and get_pac(service)["url"]:
            clear_absent_url(service)
        elif not ok and target["url"]:
            raise RestoreError("Could not restore the PAC URL for " + service + ".")
    # Setting a URL can also enable it. Preserve a disabled URL as disabled.
    if get_pac(service)["enabled"] != target["enabled"]:
        if not write_setting("-setautoproxystate", service, "on" if target["enabled"] else "off"):
            raise RestoreError("Could not restore the PAC switch for " + service + ".")
    if get_pac(service) != target:
        raise RestoreError("The PAC settings did not verify for " + service + ".")


def enable(path, service):
    record(path, service)
    previous = get_pac(service)
    try:
        apply_setting(service, LOCAL)
    except (RestoreError, OSError, KeyboardInterrupt):
        try:
            apply_setting(service, previous)
        except (RestoreError, OSError, KeyboardInterrupt):
            raise RestoreError("Could not enable the PAC or complete rollback on " + service +
                               ". Keep the restore journal and retry.") from None
        raise RestoreError("Could not enable the PAC on " + service +
                           ". Its previous settings were restored.") from None


def restore(path):
    entries = load(path)
    ids = service_ids()
    names = service_names()
    current = {name: get_pac(name) for name in names}
    by_id = {ident: name for name, ident in ids.items()}
    tracked = set()
    unavailable = []
    for key, entry in entries.items():
        ident = entry.get("id")
        service = by_id.get(ident) if ident else entry["service"]
        if service not in current:
            unavailable.append(key)
            continue
        entry["service"] = service
        tracked.add(service)
    for service, settings in current.items():
        if using_local(settings) and service not in tracked:
            entries[ids.get(service) or service] = {"service": service, "id": ids.get(service), "before": None}
    save(path, entries)

    for key, entry in list(entries.items()):
        if key in unavailable:
            continue
        service = entry["service"]
        now = get_pac(service)
        target = entry.get("target") or entry["before"]
        if target != now:
            # A failed URL write can leave the restored URL switched on until
            # the second write. A saved target identifies this retry state.
            in_progress = "target" in entry and now["url"] == target["url"]
            if not using_local(now) and not in_progress:
                if not local_url(now["url"]):
                    answer = choice("Proxy settings for " + service + " changed. "
                                    "[k]eep current, [r]estore previous, or [c]ancel [k]: ",
                                    "k", {"k", "r", "c"})
                    if answer == "c":
                        raise RestoreError("Cancelled. Local services are still available.")
                    if answer == "k":
                        target = now
                elif target is not None:
                    answer = choice("The local PAC was disabled on " + service + ". "
                                    "[k]eep it disabled, [r]estore previous, or [c]ancel [k]: ",
                                    "k", {"k", "r", "c"})
                    if answer == "c":
                        raise RestoreError("Cancelled. Local services are still available.")
                    if answer == "k":
                        target = dict(target, enabled=False)
            if target is None:
                target = legacy_target(service)
            entry["target"] = target
            save(path, entries)
            apply_setting(service, target)
        del entries[key]
        save(path, entries)
    if any(using_local(get_pac(name)) for name in service_names()):
        raise RestoreError("A network service still references the local PAC. Retry before removing services.")
    for key in unavailable:
        name = entries[key]["service"]
        print("Saved network service " + name + " is unavailable in this location.")
        answer = choice("Switch to its network location and retry uninstall, or forget its saved settings "
                        "if the service was permanently removed. [c]ancel, [f]orget [c]: ", "c", {"c", "f"})
        if answer == "c":
            raise RestoreError("Available services were restored. The remaining settings are saved for retry.")
        del entries[key]
        save(path, entries)


def main():
    if len(sys.argv) < 3:
        raise RestoreError("Usage: proxy_state.py record|enable CONFIG_DIR SERVICE | restore CONFIG_DIR")
    path = Path(sys.argv[2]) / "restore-state.json"
    if sys.argv[1] == "record" and len(sys.argv) == 4:
        record(path, sys.argv[3])
    elif sys.argv[1] == "enable" and len(sys.argv) == 4:
        enable(path, sys.argv[3])
    elif sys.argv[1] == "restore" and len(sys.argv) == 3:
        restore(path)
    else:
        raise RestoreError("Invalid proxy restore command.")


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (OSError, RestoreError, EOFError, KeyboardInterrupt) as err:
        sys.exit(str(err) or "Proxy restoration cancelled.")
