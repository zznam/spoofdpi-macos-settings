"""Reload the local proxy and tell existing system PAC clients to fetch new rules."""
import http.client
import os
from pathlib import Path
import re
import socket
import subprocess
import time

from configure import SetupError
import proxy_state

LABELS = ("sh.brew.spoofdpi", "homebrew.mxcl.spoofdpi")
LAUNCHCTL = "/bin/launchctl"
LSOF = "/usr/sbin/lsof"
PROXY_PORT = 8080
PAC_PORT = 18081


def run(*args):
    try:
        result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace",
                                timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def next_url(url):
    # Both paths serve the same file. A different URL invalidates cached PAC
    # decisions without disabling the proxy or putting a domain in the URL.
    suffix = "/" if url.endswith("/proxy.pac") else "/proxy.pac"
    return "http://127.0.0.1:18081" + suffix


class Runtime:
    def __init__(self, config):
        self.config = config
        self.label = None
        self.services = {}

    def job(self, label):
        return "gui/{}/{}".format(os.getuid(), label)

    def job_details(self, label):
        job = run(LAUNCHCTL, "print", self.job(label)) or ""
        if not re.search(r"^\tprogram = [^\n]*/spoofdpi$", job, re.M):
            return ""
        return job

    def job_pid(self, label):
        job = self.job_details(label)
        pid = re.search(r"^\tpid = ([1-9]\d*)$", job, re.M)
        return pid.group(1) if pid else None

    def check_config_path(self):
        job = self.job_details(self.label)
        if not job:
            raise SetupError("Could not identify the SpoofDPI login service.")
        arguments = re.search(r"^\targuments = \{\n(.*?)^\t\}", job, re.M | re.S)
        args = [s.strip() for s in arguments[1].splitlines()] if arguments else []
        env = dict(re.findall(r"^\s*(SPOOFDPI_CONFIG|XDG_CONFIG_HOME|HOME) => ([^\n]+)$", job, re.M))
        expected = self.config / "spoofdpi.toml"
        explicit = env.get("SPOOFDPI_CONFIG")
        for i, arg in enumerate(args):
            if arg in ("--clean", "--clean=true"):
                raise SetupError("The running SpoofDPI service ignores configuration files.")
            if arg in ("-c", "--config") and i + 1 < len(args):
                explicit = args[i + 1]
            if arg.startswith(("--config=", "-c=")):
                explicit = arg.split("=", 1)[1]
        if explicit:
            selected = Path(explicit)
        else:
            candidates = [Path("/etc/spoofdpi.toml")]
            if env.get("XDG_CONFIG_HOME"):
                candidates.append(Path(env["XDG_CONFIG_HOME"]) / "spoofdpi/spoofdpi.toml")
            candidates.append(Path(env.get("HOME", Path.home())) / ".config/spoofdpi/spoofdpi.toml")
            selected = next((path for path in candidates if path.is_file()), None)
        if selected is None or selected.resolve() != expected.resolve():
            raise SetupError("The running SpoofDPI service uses a different configuration file.")

    def listening(self, pid):
        if not pid:
            return False
        listeners = run(LSOF, "-nP", "-iTCP:" + str(PROXY_PORT), "-sTCP:LISTEN", "-t") or ""
        if set(listeners.split()) != {pid}:
            return False
        try:
            with socket.create_connection(("127.0.0.1", PROXY_PORT), timeout=1):
                return True
        except OSError:
            return False

    def check_pac(self):
        expected = (self.config / "proxy.pac").read_bytes()
        for path in ("/proxy.pac", "/"):
            connection = http.client.HTTPConnection("127.0.0.1", PAC_PORT, timeout=2)
            try:
                connection.request("GET", path)
                response = connection.getresponse()
                if (response.status != 200 or response.read(len(expected) + 1) != expected):
                    raise SetupError("The local PAC server is not serving the installed rules.")
            except (OSError, http.client.HTTPException):
                raise SetupError("Could not reach the local PAC server.") from None
            finally:
                connection.close()

    def check(self):
        self.label = next((label for label in LABELS if self.listening(self.job_pid(label))), None)
        if not self.label:
            raise SetupError("The SpoofDPI login service must be running on port 8080 to edit its domains.")
        self.check_config_path()
        self.check_pac()
        try:
            for service in proxy_state.service_names(enabled_only=True):
                current = proxy_state.get_pac(service)
                if proxy_state.using_local(current):
                    self.services[service] = current["url"]
        except proxy_state.RestoreError:
            raise SetupError("Could not inspect the current network services.") from None

    def snapshot(self):
        return {"label": self.label, "services": dict(self.services)}

    def recover(self, snapshot):
        if (not isinstance(snapshot, dict) or snapshot.get("label") not in LABELS
                or not isinstance(snapshot.get("services"), dict)):
            raise SetupError("The interrupted edit has an invalid service record.")
        for name, url in snapshot["services"].items():
            if not isinstance(name, str) or not name or not proxy_state.local_url(url):
                raise SetupError("The interrupted edit has an invalid PAC record.")
        self.label, self.services = snapshot["label"], snapshot["services"]
        self.rollback()

    def restart(self):
        self.check_config_path()
        old_pid = self.job_pid(self.label)
        if run(LAUNCHCTL, "kickstart", "-k", self.job(self.label)) is None:
            raise SetupError("Could not restart the SpoofDPI login service.")
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            pid = self.job_pid(self.label)
            if pid != old_pid and self.listening(pid):
                self.check_pac()
                return
            time.sleep(0.2)
        raise SetupError("SpoofDPI did not resume listening after the reload.")

    def refresh(self, undo):
        for service, original in self.services.items():
            alternate = next_url(original)
            try:
                current = proxy_state.get_pac(service)
                if not proxy_state.using_local(current):
                    # An independent network change takes precedence.
                    continue
                target = original if undo else alternate
                if current["url"] not in (original, alternate):
                    continue
                if current["url"] != target:
                    proxy_state.apply_setting(service, {"url": target, "enabled": True})
            except proxy_state.RestoreError:
                raise SetupError("Could not refresh the local PAC setting for a network service.") from None

    def apply(self):
        self.restart()
        self.refresh(undo=False)

    def rollback(self):
        self.restart()
        self.refresh(undo=True)
