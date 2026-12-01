"""Run the downloaded status command in an empty directory with simulated macOS reads."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
PRIVATE_DOMAIN = "private-selection.invalid"
OTHER_PAC = "https://private-routing.invalid/policy.pac"
LOCAL_PAC = "http://127.0.0.1:18081/proxy.pac"
HEADER = "An asterisk (*) denotes that a network service is disabled."


class StatusTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cwd = self.root / "empty"
        self.cwd.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.config = self.home / ".config" / "spoofdpi"
        self.tools = self.root / "bin"
        self.tools.mkdir()
        self.reads = {}
        mock = self.tools / "read-macos"
        mock.write_text("#!" + sys.executable + " -B\n" + """import json, os, sys
from pathlib import Path
key = ' '.join([Path(sys.argv[0]).name] + sys.argv[1:])
reads = json.loads(os.environ['STATUS_TEST_READS'])
if key not in reads:
    Path('unexpected-system-command').write_text(key)
    sys.exit(70)
status, out = reads[key]
print(out, file=sys.stderr if status else sys.stdout)
sys.exit(status)
""")
        mock.chmod(0o755)
        for tool in ("ps", "networksetup", "uname", "launchctl", "xcode-select"):
            (self.tools / tool).symlink_to(mock)
        self.reads["uname -s"] = [0, "Darwin"]
        self.reads["xcode-select -p"] = [0, "/mock/developer"]
        for label in ("sh.brew.spoofdpi", "homebrew.mxcl.spoofdpi"):
            self.reads[f"launchctl print gui/{os.getuid()}/{label}"] = [1, PRIVATE_DOMAIN]
        self.process("S    finder")
        self.services()

    def process(self, rows, status=0):
        self.reads["ps -axo state=,ucomm="] = [status, rows]

    def services(self, *names):
        self.reads["networksetup -listallnetworkservices"] = [0, "\n".join((HEADER,) + names)]
        for name in names:
            if name.startswith("*"):
                continue
            self.pac(name, False, "(null)")
            self.manual(name, "web", False)
            self.manual(name, "secureweb", False)

    def pac(self, service, enabled, url):
        flag = "Yes" if enabled else "No"
        self.reads["networksetup -getautoproxyurl " + service] = [0, f"URL: {url}\nEnabled: {flag}"]

    def manual(self, service, kind, enabled, host="", port=0):
        flag = "Yes" if enabled else "No"
        self.reads[f"networksetup -get{kind}proxy {service}"] = [
            0, f"Enabled: {flag}\nServer: {host}\nPort: {port}\nAuthenticated Proxy Enabled: 0"
        ]

    def write_pac(self, domains):
        self.config.mkdir(parents=True, exist_ok=True)
        template = (ROOT / "config/proxy.pac").read_text()
        (self.config / "proxy.pac").write_text(template.replace('["selected.invalid"]', json.dumps(domains, indent=2)))

    def snapshot(self):
        return {p.relative_to(self.root): (p.lstat().st_mode, hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None)
                for p in self.root.rglob("*")}

    def run_status(self, status=0):
        script = (ROOT / "status.sh").read_text()
        for command in ("/usr/sbin/networksetup", "/bin/ps", "/usr/bin/uname", "/bin/launchctl", "/usr/bin/xcode-select"):
            script = script.replace(command, str(self.tools / Path(command).name))
        script = script.replace("/usr/bin/python3", sys.executable)
        env = dict(os.environ, HOME=str(self.home), TMPDIR=str(self.cwd),
                   PATH=str(self.tools) + ":/usr/bin:/bin", STATUS_TEST_READS=json.dumps(self.reads))
        before = self.snapshot()
        result = subprocess.run(["/bin/bash"], input=script, text=True, cwd=self.cwd, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=15)
        self.assertEqual(before, self.snapshot(), "status must only read files and settings")
        self.assertEqual(status, result.returncode, result.stdout)
        for private_value in (PRIVATE_DOMAIN, "second-selection.invalid", "private-routing.invalid"):
            self.assertNotIn(private_value, result.stdout)
        return result.stdout

    def test_running_service_routes_and_domain_count(self):
        self.process("S    spoofdpi\nR    other")
        self.services("Wi-Fi", "USB Ethernet", "Other", "*Disabled")
        self.pac("Wi-Fi", True, LOCAL_PAC)
        self.pac("USB Ethernet", False, LOCAL_PAC)
        self.manual("USB Ethernet", "web", True, "localhost", 8080)
        self.manual("USB Ethernet", "secureweb", True, "127.0.0.1", 8080)
        self.pac("Other", True, OTHER_PAC)
        self.manual("Other", "web", True, PRIVATE_DOMAIN, 8080)
        self.write_pac([PRIVATE_DOMAIN, "second-selection.invalid"])
        (self.config / "domains.txt").write_text(PRIVATE_DOMAIN + "\nsecond-selection.invalid\n")
        output = self.run_status()
        self.assertIn("SpoofDPI: running", output)
        self.assertIn("Wi-Fi (PAC)", output)
        self.assertIn("USB Ethernet (HTTP, HTTPS)", output)
        self.assertNotIn("Other", output)
        self.assertNotIn("Disabled", output)
        self.assertIn("Configured domains: 2", output)

    def test_stopped_with_legacy_multiline_pac(self):
        self.process("S    spoofdpi-helper\nZ    spoofdpi")
        self.services("Wi-Fi")
        self.pac("Wi-Fi", False, LOCAL_PAC)
        self.write_pac([PRIVATE_DOMAIN, "second-selection.invalid"])
        output = self.run_status()
        self.assertIn("SpoofDPI: stopped", output)
        self.assertIn("none", output)
        self.assertIn("Configured domains: 2", output)

    def test_retained_and_missing_domain_lists(self):
        empty = self.run_status()
        self.assertIn("Configured domains: 0", empty)
        self.config.mkdir(parents=True)
        (self.config / "domains.txt").write_text(PRIVATE_DOMAIN + "\nsecond-selection.invalid\n")
        saved = self.run_status()
        self.assertIn("Configured domains: 0 (2 saved", saved)

    def test_unavailable_checks_do_not_disclose_raw_diagnostics_or_config(self):
        self.process(PRIVATE_DOMAIN, 1)
        self.reads["networksetup -listallnetworkservices"] = [0, "Authorization failed: " + OTHER_PAC]
        self.config.mkdir(parents=True)
        (self.config / "proxy.pac").write_text("malformed " + PRIVATE_DOMAIN)
        output = self.run_status(status=1)
        self.assertIn("SpoofDPI: unknown", output)
        self.assertIn("Configured domains: unknown", output)
        self.assertNotIn("none", output)

    def test_launchd_fallback_accepts_running_daemon(self):
        self.process(PRIVATE_DOMAIN, 1)
        self.reads[f"launchctl print gui/{os.getuid()}/sh.brew.spoofdpi"] = [
            0, "service {\n\tstate = running\n\tprogram = /opt/homebrew/bin/spoofdpi\n\tpid = 42\n}"
        ]
        self.assertIn("SpoofDPI: running", self.run_status())

    def test_partial_service_failure_keeps_known_results(self):
        self.services("Wi-Fi", "Ethernet")
        self.pac("Wi-Fi", True, LOCAL_PAC)
        self.reads["networksetup -getautoproxyurl Ethernet"] = [1, OTHER_PAC]
        output = self.run_status(status=1)
        self.assertIn("Wi-Fi (PAC)", output)
        self.assertIn("unknown settings for 1 network service", output)

    def test_toml_only_deduplicates_wildcards_and_reports_suspended_process(self):
        self.process("T+   spoofdpi")
        self.config.mkdir(parents=True)
        toml = ('[app]\n[[ rules ]] # selected\nmatch = { domains = ["%s", "*.%s"] }\n'
                % (PRIVATE_DOMAIN, PRIVATE_DOMAIN))
        (self.config / "spoofdpi.toml").write_text(toml)
        output = self.run_status()
        self.assertIn("SpoofDPI: suspended", output)
        self.assertIn("Configured domains: 1 (SpoofDPI rules only", output)


if __name__ == "__main__":
    unittest.main()
