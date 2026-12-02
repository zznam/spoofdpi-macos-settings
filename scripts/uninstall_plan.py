"""Describe the existing uninstaller's decisions without changing local state."""

import json
from pathlib import Path
import sys

import components
import proxy_state as proxy


def network_plan(journal):
    entries = proxy.load(journal)
    names = proxy.service_names()
    by_id = {identifier: name for name, identifier in proxy.service_ids().items()}
    current = {name: proxy.get_pac(name) for name in names}
    counts = dict(restore=0, unchanged=0, review=0, missing=0, unavailable=0)
    for entry in entries.values():
        name = by_id.get(entry["id"]) if entry.get("id") else entry["service"]
        if name not in current:
            counts["unavailable"] += 1
            continue
        now = current.pop(name)
        target = entry.get("target") or entry["before"]
        if now == target:
            counts["unchanged"] += 1
        elif "target" in entry and now["url"] == target["url"]:
            counts["restore"] += 1
        elif not proxy.using_local(now) and (not proxy.local_url(now["url"]) or target is not None):
            counts["review"] += 1
        elif target is None:
            counts["missing"] += 1
        else:
            counts["restore"] += 1
    counts["missing"] += sum(proxy.using_local(setting) for setting in current.values())
    print("Network services: {restore} to restore, {unchanged} already at the saved setting, "
          "{review} changed and require a choice, {missing} require a previous-setting choice, "
          "{unavailable} unavailable in this location.".format(**counts))
    if counts["unavailable"]:
        print("Uninstall will ask whether to switch network locations or forget an unavailable service.")


def domain_plan(config):
    path = config / "domains.txt"
    if path.is_symlink() or (path.exists() and not path.is_file()):
        print("Domain list: separately managed entry will be preserved.")
    elif path.is_file():
        print("Domain list: uninstall will ask whether to keep or delete it. Keep is the default.")
    else:
        print("Domain list: no saved list to keep or delete.")


def receipt_for_plan(path):
    if not path.exists():
        # A recognized older installation has no record of package ownership.
        return dict(phase="installed", formula_installed=True, brew_loaded=False, agent_loaded=False)
    receipt = json.loads(path.read_text(encoding="utf-8"))
    if (receipt.get("phase") not in ("installed", "stopped", "finished") or
            any(type(receipt.get(key)) is not bool for key in ("formula_installed", "brew_loaded", "agent_loaded"))):
        raise ValueError()
    return receipt


def plan(bundle, config, owns_config, restore_proxy, recognized):
    receipt = components.receipt_path(config)
    journal = config / "restore-state.json"
    retained = config / ".domains-retained"
    if any(p.is_symlink() or (p.exists() and not p.is_file()) for p in (receipt, journal, retained)):
        raise ValueError()
    if not owns_config and not receipt.exists():
        if retained.is_file() and retained.read_bytes().rstrip(b"\n") == b"retained-domains-v1":
            domain_plan(config)
        else:
            print("No installation managed by this setup was found. No managed changes are planned.")
        return True
    prior = receipt_for_plan(receipt)
    phase = prior["phase"]
    if owns_config:
        domain_plan(config)
    if phase == "finished":
        print("Components have already been restored. Uninstall will finish removing the setup records.")
        return True

    complete = True
    if restore_proxy:
        try:
            network_plan(journal)
        except (OSError, ValueError, proxy.RestoreError):
            print("Network restoration: unknown. Inspect the saved record and access to macOS network settings.")
            complete = False
    else:
        print("Network restoration: no managed changes are planned.")
    agent = components.agent_path()
    if phase == "installed":
        if agent.is_symlink() or (agent.exists() and not (
                components.same_file(agent, bundle / "LaunchAgents" / components.AGENT) or
                components.same_file(agent, receipt.parent / components.AGENT))):
            print("The PAC login agent was modified. Move it aside before uninstalling.")
            complete = False
        print("Services: stop installed managed services during teardown.")
        if prior["formula_installed"]:
            print("Package: keep SpoofDPI if installed.")
        else:
            print("Package: uninstall SpoofDPI if installed. Homebrew stays installed.")
    else:
        print("Managed services and package teardown have already been processed.")
    if owns_config and not (config / ".uninstall-files-removed").is_file():
        present = [name for name in components.CONFIG_FILES
                   if (config / name).exists() or (config / name).is_symlink()]
        removable = sum(name in recognized for name in present)
        print("Routing files: remove {} generated, preserve {} modified.".format(removable, len(present) - removable))
    backups = [name for name in components.CONFIG_FILES + (components.AGENT,) if (receipt.parent / name).is_file()]
    print("Backed-up component files to restore or verify: {}.".format(len(backups)))
    for name in backups:
        if name == components.AGENT:
            target = agent
            will_remove = phase == "installed" and components.same_file(agent, bundle / "LaunchAgents" / name)
        else:
            target = config / name
            will_remove = owns_config and not (config / ".uninstall-files-removed").is_file() and name in recognized
        if target.is_symlink() or (target.exists() and not will_remove and not components.same_file(target, receipt.parent / name)):
            print("A saved original conflicts with a local file. Move the modified file aside before restoring it.")
            complete = False
            break
    if prior["agent_loaded"] or prior["brew_loaded"]:
        print("Previously loaded services will be restarted from the saved configuration.")
    return complete


if __name__ == "__main__":
    try:
        bundle, config, owns, restore, files = sys.argv[1:]
        success = plan(Path(bundle), Path(config), owns == "true", restore == "true", set(files.splitlines()))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        sys.exit("Could not read the local setup records. Inspect them before uninstalling.")
    sys.exit(0 if success else 1)
