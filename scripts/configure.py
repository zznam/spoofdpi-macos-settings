"""Render a local domain selection into the SpoofDPI and PAC configuration."""

import fcntl
import getpass
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import warnings


class SetupError(Exception):
    pass


def parse_domains(value):
    domains = []
    label = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
    for token in re.split(r"[,\s]+", value.strip()):
        if not token:
            continue
        name = token[2:] if token.startswith("*.") else token
        name = name[:-1] if name.endswith(".") else name
        name = name.encode("idna").decode("ascii").lower()
        parts = name.split(".")
        if (len(name) > 253 or len(parts) < 2 or parts[-1].isdigit()
                or not all(label.fullmatch(part) for part in parts)):
            raise ValueError("Invalid domain")
        domains.append(name)
    if value.strip() and not domains:
        raise ValueError("Missing domain")
    return list(dict.fromkeys(domains))


def ask_domains(previous):
    print("Enter the domains to proxy, separated by spaces or commas. "
          "Each entry includes its subdomains.", file=sys.stderr)
    print("Press Return to keep the current selection, or enter - to clear it.",
          file=sys.stderr)
    while True:
        if sys.stdin.isatty():
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                try:
                    answer = getpass.getpass("Domains (hidden): ")
                except getpass.GetPassWarning:
                    raise SetupError("Cannot hide terminal input. Run ./setup.sh "
                                     "in a foreground Terminal window and try again.")
        else:
            answer = sys.stdin.readline()
            if answer == "":
                raise SetupError("No domain selection received. Run setup from a terminal.")
        answer = answer.strip()
        if not answer:
            return previous
        if answer == "-":
            return []
        try:
            return parse_domains(answer)
        except ValueError:
            print("Enter valid domain names without a URL, path, port, or IP address.",
                  file=sys.stderr)


def render(templates, domains):
    toml = templates["spoofdpi.toml"]
    pac = templates["proxy.pac"]
    toml_marker = '["selected.invalid", "*.selected.invalid"]'
    pac_marker = '["selected.invalid"]'
    if (toml.count(toml_marker) != 1 or toml.count("[[rules]]") != 1
            or pac.count(pac_marker) != 1):
        raise SetupError("Unrecognized configuration templates. Download a fresh release.")
    patterns = [pattern for name in domains for pattern in (name, "*." + name)]
    # With no selection, omit the rule instead of leaving an empty matcher.
    toml = (toml.replace(toml_marker, json.dumps(patterns)) if domains
            else toml.split("[[rules]]")[0].rstrip() + "\n")
    return {
        "spoofdpi.toml": toml,
        "pac_server.py": templates["pac_server.py"],
        "proxy.pac": pac.replace(pac_marker, json.dumps(domains)),
        "domains.txt": "".join(name + "\n" for name in domains),
    }


def save(config, files):
    with tempfile.TemporaryDirectory(prefix=".setup-", dir=config) as tmp:
        stage = Path(tmp)
        backup = stage / "previous"
        backup.mkdir()
        for name, content in files.items():
            (stage / name).write_text(content, encoding="utf-8")
            if (config / name).exists():
                shutil.copy2(config / name, backup / name)

        installed = []
        try:
            for name in files:
                (stage / name).replace(config / name)
                installed.append(name)
        except BaseException:
            for name in reversed(installed):
                if (backup / name).exists():
                    (backup / name).replace(config / name)
                else:
                    (config / name).unlink()
            raise


def configure(bundle, config):
    if config == bundle or bundle in config.parents:
        raise SetupError("Choose a configuration directory outside the setup bundle.")
    templates = {name: (bundle / "config" / name).read_text(encoding="utf-8")
                 for name in ("spoofdpi.toml", "proxy.pac", "pac_server.py")}
    config.mkdir(mode=0o700, parents=True, exist_ok=True)
    config.chmod(0o700)
    with (config / ".setup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        listing = config / "domains.txt"
        previous = []
        if listing.exists():
            try:
                previous = parse_domains(listing.read_text(encoding="utf-8"))
            except ValueError:
                raise SetupError("Correct the invalid entry in the local domains.txt and retry.")
        elif any((config / name).exists()
                 and (config / name).read_bytes() != template.encode("utf-8")
                 for name, template in templates.items()):
            raise SetupError("Existing custom settings found. Back up and move the "
                             "SpoofDPI configuration directory before running setup.")
        save(config, render(templates, ask_domains(previous)))


if __name__ == "__main__":
    os.umask(0o077)
    if len(sys.argv) != 3:
        sys.exit("Usage: configure.py BUNDLE_DIR CONFIG_DIR")
    try:
        configure(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
    except (SetupError, OSError) as error:
        sys.exit(str(error))
    except (EOFError, KeyboardInterrupt):
        sys.exit("Domain selection cancelled.")
