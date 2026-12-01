"""Remember which local components setup owns, and undo only those changes."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

AGENT = "local.spoofdpi.pac.plist"
JOB = "gui/{}/local.spoofdpi.pac".format(os.getuid())
LAUNCHCTL = "/bin/launchctl"
CONFIG_FILES = ("spoofdpi.toml", "proxy.pac", "pac_server.py")


def run(*args, check=True):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, check=check)


def same_file(left, right):
    return (left.is_file() and not left.is_symlink() and right.is_file()
            and left.read_bytes() == right.read_bytes())


def receipt_path(config):
    return config / ".setup-components" / "receipt.json"


def save_receipt(folder, receipt):
    with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as stream:
        json.dump(receipt, stream)
        temp = Path(stream.name)
    temp.replace(folder / "receipt.json")


def agent_path():
    return Path.home() / "Library" / "LaunchAgents" / AGENT


def job_source(job):
    return next((line.strip()[7:] for line in job.stdout.splitlines()
                 if line.strip().startswith("path = ")), str(agent_path()))


def prepare(config, bundle, stage, installed, loaded):
    if (config / ".uninstall-files-removed").exists():
        raise ValueError("Finish the interrupted uninstall before running setup again.")
    if receipt_path(config).exists():
        if json.loads(receipt_path(config).read_text())["phase"] != "installed":
            raise ValueError("Finish the interrupted uninstall before running setup again.")
        return
    stage.mkdir(mode=0o700)
    agent = agent_path()
    templates = bundle / "config"
    legacy = ((config / "domains.txt").is_file()
              and same_file(config / "pac_server.py", templates / "pac_server.py")
              and same_file(agent, bundle / "LaunchAgents" / AGENT))
    prior = {"formula_installed": installed, "brew_loaded": loaded and not legacy,
             "agent_loaded": False, "phase": "installed"}
    if not legacy:
        # Only an unchanged public template can be replaced on a new installation.
        for name in CONFIG_FILES:
            if same_file(config / name, templates / name):
                shutil.copy2(config / name, stage / name)
        if agent.is_symlink():
            raise ValueError("Move the existing symlinked PAC LaunchAgent before running setup.")
        if agent.is_file():
            shutil.copy2(agent, stage / AGENT)
        job = run(LAUNCHCTL, "print", JOB, check=False)
        if job.returncode == 0:
            source = job_source(job)
            if not Path(source).is_file():
                raise ValueError("Cannot locate the existing PAC LaunchAgent to restore later.")
            prior["agent_loaded"] = True
            prior["agent_source"] = source
    save_receipt(stage, prior)


def capture(config, stage):
    target = receipt_path(config)
    if target.exists():
        return
    with tempfile.TemporaryDirectory(dir=config) as tmp:
        saved = Path(tmp) / "saved"
        shutil.copytree(stage, saved)
        saved.replace(target.parent)


def brew_path():
    for path in (shutil.which("brew"), "/opt/homebrew/bin/brew", "/usr/local/bin/brew"):
        if path and os.access(path, os.X_OK):
            return path
    return None


def teardown(config, bundle):
    receipt = receipt_path(config)
    if not receipt.exists():
        # The caller verified an older installation. Its package ownership is unknown.
        receipt.parent.mkdir(mode=0o700)
        save_receipt(receipt.parent, {"formula_installed": True, "brew_loaded": False,
                                      "agent_loaded": False, "phase": "installed"})
    prior = json.loads(receipt.read_text())
    if prior["phase"] != "installed":
        return
    agent = agent_path()
    owned = same_file(agent, bundle / "LaunchAgents" / AGENT)
    original = same_file(agent, receipt.parent / AGENT)
    if agent.is_symlink() or (agent.exists() and not (owned or original)):
        raise ValueError("The PAC LaunchAgent has been edited. Move it aside and rerun uninstall.")
    job = run(LAUNCHCTL, "print", JOB, check=False)
    if job.returncode == 0:
        if job_source(job) not in (str(agent), prior.get("agent_source")):
            raise ValueError("Another PAC LaunchAgent is using the setup label. Review it before retrying.")
        run(LAUNCHCTL, "bootout", JOB)
    if owned:
        agent.unlink()
    brew = brew_path()
    if brew and run(brew, "list", "--versions", "spoofdpi", check=False).returncode == 0:
        run(brew, "services", "stop", "spoofdpi")
        if not prior["formula_installed"]:
            run(brew, "uninstall", "spoofdpi")
    prior["phase"] = "stopped"
    save_receipt(receipt.parent, prior)


def finish(config):
    receipt = receipt_path(config)
    prior = json.loads(receipt.read_text())
    if prior["phase"] == "finished":
        return
    if prior["phase"] != "stopped":
        raise ValueError("Stop the managed components before restoring the originals.")
    for name in CONFIG_FILES + (AGENT,):
        saved = receipt.parent / name
        if saved.exists():
            target = agent_path() if name == AGENT else config / name
            if target.is_symlink() or (target.exists() and not same_file(target, saved)):
                raise ValueError("A local file changed during uninstall. Move it aside and retry: " + name)
            if not target.exists():
                shutil.copy2(saved, target)
    if prior["agent_loaded"] and run(LAUNCHCTL, "print", JOB, check=False).returncode:
        run(LAUNCHCTL, "bootstrap", JOB.rsplit("/", 1)[0], prior["agent_source"])
    if prior["brew_loaded"]:
        brew = brew_path()
        if not brew:
            raise ValueError("Restore Homebrew to restart the previously loaded SpoofDPI service.")
        run(brew, "services", "start", "spoofdpi")
    prior["phase"] = "finished"
    save_receipt(receipt.parent, prior)


def main():
    os.umask(0o077)
    action, config_arg, *args = sys.argv[1:]
    config = Path(config_arg)
    receipt = receipt_path(config)
    if receipt.is_symlink() or receipt.parent.is_symlink():
        raise ValueError("The component record is a symbolic link. Inspect it before continuing.")
    if action == "prepare":
        bundle, stage, installed, loaded = args
        prepare(config, Path(bundle), Path(stage), installed == "yes", loaded == "yes")
    elif action == "capture":
        capture(config, Path(args[0]))
    elif action == "teardown":
        teardown(config, Path(args[0]))
    elif action == "finish":
        finish(config)
    elif action in ("finished", "forget"):
        finished = receipt.is_file() and json.loads(receipt.read_text())["phase"] == "finished"
        if action == "finished":
            sys.exit(0 if finished else 1)
        if not finished:
            raise ValueError("Component restoration has not finished.")
        # Delete exactly the files saved here, leaving unrelated files alone.
        for name in CONFIG_FILES + (AGENT,):
            path = receipt.parent / name
            if path.is_file():
                path.unlink()
        receipt.unlink()
        if not any(receipt.parent.iterdir()):
            receipt.parent.rmdir()
    else:
        raise ValueError("Unknown component operation.")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit("Could not complete {} {}. Check the service and retry.".format(
            Path(error.cmd[0]).name, error.cmd[1]))
    except (OSError, ValueError, KeyError) as error:
        sys.exit(str(error))
