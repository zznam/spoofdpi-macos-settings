"""Edit local domain rules and recover the previous selection if activation fails."""

import getpass
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import sys
import tempfile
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
        if any(contents(config / name) is not None for name in FILES if name not in original):
            raise SetupError("The local configuration changed. Retry the edit.")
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


def guard_pending(config):
    if (config / PENDING).exists() or (config / PENDING).is_symlink():
        raise SetupError("A domain edit is pending. Run the interactive editor to complete recovery.")


def active_selection(bundle, config):
    selection = domain_files.load_selection(bundle, config)
    if "domains.txt" not in selection.originals and (config / ".setup-components" / "receipt.json").is_file():
        raise SetupError("The saved domain list is missing from this managed installation.")
    return selection


def selection_or_retained(bundle, config):
    guard_pending(config)
    if config.is_symlink():
        raise SetupError("Inspect the linked domain configuration before continuing.")
    marker = domain_files.read_local(config / ".domains-retained", optional=True)
    if marker not in (None, b"retained-domains-v1\n"):
        raise SetupError("Inspect the unrecognized retained-list record before continuing.")
    receipt = config / ".setup-components" / "receipt.json"
    unmanaged_list = not any(os.path.lexists(path) for path in
                             (config / "proxy.pac", config / "spoofdpi.toml", receipt,
                              config / ".uninstall-files-removed"))
    if marker is not None or unmanaged_list:
        saved = domain_files.read_local(config / "domains.txt", optional=True)
        if saved is not None:
            try:
                return parse_domains(saved.decode("utf-8")), True
            except ValueError:
                raise SetupError("The retained domain list contains an invalid entry.") from None
    return active_selection(bundle, config).domains, False


def check(bundle, config):
    domains, retained = selection_or_retained(bundle, config)
    guard_pending(config)
    if retained:
        raise SetupError("Retained list only. {} saved domains, no active managed selection.".format(len(domains)))
    print("Consistent. {} configured domains.".format(len(domains)))


def coverage(bundle, config):
    domains, retained = selection_or_retained(bundle, config)
    selected = set(domains)
    covered = 0
    for domain in selected:
        # Check only suffixes beginning at a DNS label boundary.
        if any(domain[i + 1:] in selected for i, char in enumerate(domain) if char == "."):
            covered += 1
    guard_pending(config)
    kind = "Retained" if retained else "Active"
    print("{} selection\n  Explicit entries  {}\n  Covered by a selected parent  {}\n  Independent entries  {}"
          .format(kind, len(selected), covered, len(selected) - covered))


def export_domains(bundle, config, destination):
    domains, _ = selection_or_retained(bundle, config)
    guard_pending(config)
    # A legacy installation can lack domains.txt; exporting there would change its ownership.
    resolved = destination.parent.resolve() / destination.name
    if config.resolve() in resolved.parents:
        relative = resolved.relative_to(config.resolve())
        reserved = FILES + ("pac_server.py", "restore-state.json", ".setup.lock", ".setup-components",
                            ".domains-retained", ".uninstall-files-removed", PENDING)
        if relative.parts[0] in reserved:
            raise SetupError("Choose an export destination separate from installer-managed files.")
    # Publish a complete owner-only file, even when another process chooses the same destination.
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent,
                                         prefix=".spoofdpi-export-", delete=False) as stream:
            temp = Path(stream.name)
            stream.writelines(name + "\n" for name in domains)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temp, destination)
    except FileExistsError:
        raise SetupError("The export destination already exists. Choose a new file.") from None
    except OSError:
        raise SetupError("Could not create the local export. Check the destination directory.") from None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    print("Exported {} domains to a private file.".format(len(domains)))


def import_entries(source):
    try:
        with os.fdopen(os.open(source, os.O_RDONLY | os.O_NONBLOCK), encoding="utf-8-sig") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise SetupError("Choose a regular local text file.")
            return parse_domains("\n".join(line.partition("#")[0] for line in stream))
    except (OSError, ValueError):
        raise SetupError("Could not read this file. Use UTF-8 text containing valid domain names.") from None


def verify_preview(config, selection):
    guard_pending(config)
    if any(contents(config / name) != selection.originals.get(name) for name in FILES):
        raise SetupError("The domain selection changed while preparing the preview. Retry the command.")


def replace_selection(bundle, config, source, preview=False):
    guard_pending(config)
    selection = active_selection(bundle, config)
    desired = import_entries(source)
    current_set = set(selection.domains)
    desired_set = set(desired)
    added = len(desired_set - current_set)
    removed = len(current_set - desired_set)
    verify_preview(config, selection)
    print("Would add {} and remove {}. The resulting count is {}.".format(added, removed, len(desired)))
    if preview or not (added or removed):
        return
    if desired:
        confirmed = input("Apply this replacement? [y/N] ").strip().lower() in ("y", "yes")
    else:
        confirmed = input("Clear the entire selection? Type CLEAR to confirm: ").strip() == "CLEAR"
    if not confirmed:
        print("Replacement cancelled.")
        return
    apply_selection(config, selection, desired)
    print("Replaced selection. Added {} and removed {}. The configured count is {}.".format(added, removed, len(desired)))


def edit(bundle, config, action=None, *, dry_run=False, source=None):
    if dry_run or source is not None:
        guard_pending(config)
    else:
        recover(config)
    selection = active_selection(bundle, config)
    action = ask_action() if action is None else action
    if not action:
        print("Edit cancelled.")
        return
    if action not in ("add", "remove"):
        raise SetupError("Choose add or remove.")
    entries = import_entries(source) if source is not None else ask_domains(action)
    if not entries and source is None:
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

    if dry_run or source is not None:
        verify_preview(config, selection)
        print("Would {} {}. {} domains after the change.".format(action, delta, len(updated)))
        if dry_run:
            return
        if input("Apply this import? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Import cancelled.")
            return

    apply_selection(config, selection, updated)
    print("{} {}. {} domains configured.".format(delta, "added" if action == "add" else "removed",
                                                 len(updated)))


def apply_selection(config, selection, updated):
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


def interrupted(signum, frame):
    raise KeyboardInterrupt


if __name__ == "__main__":
    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    config = Path.home() / ".config" / "spoofdpi"
    args = sys.argv[1:]
    try:
        bundle = Path(__file__).resolve().parents[1]
        if args == ["--recover"]:
            recover(config)
        elif args == ["check"]:
            check(bundle, config)
        elif args == ["coverage"]:
            coverage(bundle, config)
        elif len(args) == 2 and args[0] in ("diff", "replace"):
            replace_selection(bundle, config, Path(args[1]), preview=args[0] == "diff")
        elif len(args) == 2 and args[0] == "export":
            export_domains(bundle, config, Path(args[1]))
        elif len(args) == 2 and args[0] == "import":
            edit(bundle, config, "add", source=Path(args[1]))
        elif args in (["--dry-run"], ["--dry-run", "add"], ["--dry-run", "remove"]):
            edit(bundle, config, args[1] if len(args) == 2 else None, dry_run=True)
        elif not args or args in (["add"], ["remove"]):
            edit(bundle, config, args[0] if args else None)
        else:
            raise SetupError("Unknown operation. Use domains.sh --help for the supported commands.")
    except SetupError as error:
        sys.exit(str(error))
    except (KeyboardInterrupt, EOFError):
        sys.exit("Edit cancelled.")
    except Exception:
        # Input, system diagnostics and private config values must stay out of terminal logs.
        sys.exit("Could not complete the local domain edit. Check your local configuration and retry.")
