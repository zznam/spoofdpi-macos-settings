"""Edit local domain rules and recover the previous selection if activation fails."""

import getpass
import json
import os
from pathlib import Path
import shutil
import signal
import sys
import warnings

from configure import SetupError, parse_domains
import domain_files
import domain_runtime


FILES = ("spoofdpi.toml", "proxy.pac", "domains.txt")
PENDING = ".domain-edit-pending"


def ask_action():
    while True:
        value = input("Add or remove domains? [add/remove, Return to cancel]: ").strip().lower()
        if value in ("add", "remove", ""):
            return value


def ask_domains(action):
    print("Enter domains to {} separated by spaces or commas. Return cancels.".format(action),
          file=sys.stderr)
    while True:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                answer = getpass.getpass("Domains (hidden): ").strip()
            except getpass.GetPassWarning:
                raise SetupError("Cannot hide input. Run the command in a foreground Terminal.") from None
        try:
            return parse_domains(answer)
        except ValueError:
            print("Enter domain names without URLs, paths, ports, or IP addresses.", file=sys.stderr)


def contents(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise SetupError("A domain configuration file is not a regular file.")
    return path.read_bytes() if path.exists() else None


def discard(record):
    expected = {"runtime.json", ".runtime.tmp", ".replace", ".applying", "before", "after"}
    if any(child.name not in expected for child in record.iterdir()):
        raise SetupError("Inspect the unrecognized local domain edit record before retrying.")
    for folder in (record / "before", record / "after"):
        if folder.is_symlink() or (folder.exists() and
                (not folder.is_dir() or any(p.name not in FILES for p in folder.iterdir()))):
            raise SetupError("Inspect the local domain edit record before retrying.")
    # Remove the recovery flag first. A later run can finish an interrupted cleanup.
    for name in ("runtime.json", ".runtime.tmp", ".replace", ".applying"):
        (record / name).unlink(missing_ok=True)
    for subdir in ("before", "after"):
        folder = record / subdir
        if folder.exists():
            for name in FILES:
                (folder / name).unlink(missing_ok=True)
            folder.rmdir()
    record.rmdir()


def prepare(config, original, updated, snapshot):
    record = config / PENDING
    if not set(updated) <= set(FILES) or updated.keys() != original.keys():
        raise SetupError("Unrecognized domain edit file set.")
    record.mkdir(mode=0o700)
    try:
        before, after = record / "before", record / "after"
        before.mkdir(mode=0o700)
        after.mkdir(mode=0o700)
        for name, data in updated.items():
            source = config / name
            if contents(source) != original[name]:
                raise SetupError("The local configuration changed. Retry the edit.")
            if original[name] is not None:
                (before / name).write_bytes(original[name])
                shutil.copystat(source, before / name)
            path = after / name
            path.write_bytes(data)
            path.chmod(0o600)
        temp = record / ".runtime.tmp"
        temp.write_text(json.dumps(snapshot), encoding="utf-8")
        temp.replace(record / "runtime.json")
    except BaseException:
        discard(record)
        raise
    return record


def replace_from(source, destination, temp):
    if source.exists():
        temp.unlink(missing_ok=True)
        shutil.copy2(source, temp)
        temp.replace(destination)
    else:
        destination.unlink(missing_ok=True)


def restore(config, record, runtime, snapshot=None):
    after, before = record / "after", record / "before"
    invalid = "Inspect the incomplete local domain edit record before retrying."
    if any(folder.is_symlink() or not folder.is_dir() for folder in (after, before)):
        raise SetupError(invalid)
    saved = {path.name for path in before.iterdir()}
    planned = {path.name for path in after.iterdir()}
    if not {"spoofdpi.toml", "proxy.pac"} <= saved <= planned <= set(FILES):
        raise SetupError(invalid)
    files = [name for name in FILES if name in planned]
    changed = []
    for name in files:
        current = contents(config / name)
        if current == contents(before / name):
            continue
        if current != contents(after / name):
            raise SetupError("A configuration file was independently changed during the edit.")
        changed.append(name)
    for name in changed:
        replace_from(before / name, config / name, record / ".replace")
    if (record / ".applying").exists():
        if snapshot is None:
            runtime.rollback()
        else:
            runtime.recover(snapshot)
    discard(record)


def recover(config):
    record = config / PENDING
    if record.is_symlink() or config.is_symlink():
        raise SetupError("Inspect the linked configuration directory before editing.")
    if not record.exists():
        return
    if (not record.is_dir() or record.stat().st_uid != os.getuid()
            or record.stat().st_mode & 0o077):
        raise SetupError("Inspect the local domain edit record before retrying.")
    state = contents(record / "runtime.json")
    if state is None:
        discard(record)
        return
    snapshot = json.loads(state)
    if not isinstance(snapshot, dict):
        raise SetupError("Inspect the incomplete local domain edit record before retrying.")
    restore(config, record, domain_runtime.Runtime(config), snapshot)
    print("Recovered the previous configuration from the interrupted edit.")


def edit(bundle, config, action=None):
    recover(config)
    selection = domain_files.load_selection(bundle, config)
    action = ask_action() if action is None else action
    if not action:
        print("Edit cancelled.")
        return
    if action not in ("add", "remove"):
        raise SetupError("Choose add or remove.")
    entries = ask_domains(action)
    if not entries:
        print("Edit cancelled.")
        return
    current = list(selection.domains)
    if action == "add":
        updated = list(dict.fromkeys(current + entries))
    else:
        removed = set(entries)
        updated = [name for name in current if name not in removed]
    delta = abs(len(updated) - len(current))
    if not delta:
        print("No change. {} domains configured.".format(len(current)))
        return

    runtime = domain_runtime.Runtime(config)
    runtime.check()
    updated_files = selection.updated(updated)
    record = prepare(config, selection.originals, updated_files, runtime.snapshot())
    try:
        for name in FILES:
            if name in updated_files:
                if contents(config / name) != selection.originals[name]:
                    raise SetupError("The local configuration changed during the edit.")
                replace_from(record / "after" / name, config / name, record / ".replace")
        (record / ".applying").touch(mode=0o600)
        runtime.apply()
    except BaseException:
        try:
            restore(config, record, runtime)
        except BaseException:
            raise SetupError("Rollback could not finish. The local recovery record was kept. "
                             "Rerun the domain command to retry.") from None
        raise SetupError("The edit could not be applied. The previous selection was restored.") from None
    discard(record)
    print("{} {}. {} domains configured.".format(delta, "added" if action == "add" else "removed",
                                                 len(updated)))


def interrupted(signum, frame):
    raise KeyboardInterrupt


if __name__ == "__main__":
    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    config = Path.home() / ".config" / "spoofdpi"
    args = sys.argv[1:]
    try:
        if args == ["--recover"]:
            recover(config)
        elif not args or args in (["add"], ["remove"]):
            edit(Path(__file__).resolve().parents[1], config, args[0] if args else None)
        else:
            raise SetupError("Usage: domains.sh [add|remove]. Enter domains only at the hidden prompt.")
    except SetupError as error:
        sys.exit(str(error))
    except (KeyboardInterrupt, EOFError):
        sys.exit("Edit cancelled.")
    except Exception:
        # Input, system diagnostics and private config values must stay out of terminal logs.
        sys.exit("Could not complete the local domain edit. Check your local configuration and retry.")
