"""Run the downloaded status command in an empty directory with simulated macOS reads."""

import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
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
        self.health_ports = None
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
        for tool in ("ps", "networksetup", "uname", "launchctl", "xcode-select", "lsof"):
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

    def run_status(self, status=0, args=()):
        script = (ROOT / "status.sh").read_text()
        for command in ("/usr/sbin/networksetup", "/bin/ps", "/usr/bin/uname", "/bin/launchctl", "/usr/bin/xcode-select", "/usr/sbin/lsof"):
            script = script.replace(command, str(self.tools / Path(command).name))
        script = script.replace("/usr/bin/python3", sys.executable)
        if self.health_ports:
            proxy, pac = self.health_ports
            script = script.replace("PROXY_PORT = 8080", f"PROXY_PORT = {proxy}")
            script = script.replace("PAC_PORT = 18081", f"PAC_PORT = {pac}")
        env = dict(os.environ, HOME=str(self.home), TMPDIR=str(self.cwd),
                   PATH=str(self.tools) + ":/usr/bin:/bin", STATUS_TEST_READS=json.dumps(self.reads))
        before = self.snapshot()
        result = subprocess.run(["/bin/bash", "-s", "--", *args], input=script, text=True, cwd=self.cwd, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=15)
        self.assertEqual(before, self.snapshot(), "status must only read files and settings")
        self.assertEqual(status, result.returncode, result.stdout)
        for private_value in (PRIVATE_DOMAIN, "second-selection.invalid", "private-routing.invalid"):
            self.assertNotIn(private_value, result.stdout)
        return result.stdout

    def health_servers(self):
        self.process("S   spoofdpi")
        self.write_pac([PRIVATE_DOMAIN])
        expected = (self.config / "proxy.pac").read_bytes()
        replies = {path: (200, "application/x-ns-proxy-autoconfig; charset=utf-8", expected)
                   for path in ("/", "/proxy.pac")}

        class PacHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                code, content_type, body, *declared_length = replies[self.path]
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(declared_length[0] if declared_length else len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        pac = HTTPServer(("127.0.0.1", 0), PacHandler)
        thread = threading.Thread(target=pac.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(pac.server_close)
        self.addCleanup(pac.shutdown)
        proxy = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.addCleanup(proxy.close)
        proxy.bind(("127.0.0.1", 0))
        proxy.listen(8)
        port = proxy.getsockname()[1]
        self.health_ports = (port, pac.server_port)
        key = f"lsof -nP -a -i4TCP:{port} -sTCP:LISTEN -Fpcn"
        self.reads[key] = [0, f"p42\ncspoofdpi\nf4\nn127.0.0.1:{port}"]
        return replies, key, proxy

    def test_json_reports_known_values_and_partial_status(self):
        self.process("S   spoofdpi")
        self.services("Wi-Fi", "Ethernet")
        self.pac("Wi-Fi", True, LOCAL_PAC)
        self.reads["networksetup -getwebproxy Ethernet"] = [1, OTHER_PAC]
        self.write_pac([PRIVATE_DOMAIN])
        (self.config / "domains.txt").write_text("second-selection.invalid")
        report = json.loads(self.run_status(status=1, args=["--json"]))
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["daemon"], "running")
        self.assertEqual(report["services"], [{"name": "Wi-Fi", "methods": ["PAC"]}])
        self.assertEqual(report["incomplete_services"], 1)
        self.assertEqual(report["incomplete"], ["network_services"])
        self.assertEqual(report["domains"], {"source": "pac", "configured": 1, "saved": 1,
                                              "saved_state": "present", "matches_saved": False})
        self.assertIsNone(report["health"])

    def test_health_verifies_both_pac_contents_and_listener_owner(self):
        replies, key, listener = self.health_servers()
        report = json.loads(self.run_status(args=["--json", "--health"]))
        self.assertEqual(report["health"], {"state": "healthy", "proxy_listener": "ok",
                                            "pac": {"/proxy.pac": "ok", "/": "ok"}})
        self.assertIn("Health: healthy", self.run_status(args=["--health"]))
        self.reads[key][1] = self.reads[key][1].replace("cspoofdpi", "cother")
        replies["/proxy.pac"] = (200, "text/html", OTHER_PAC.encode())
        replies["/"] = (200, "application/x-ns-proxy-autoconfig", PRIVATE_DOMAIN.encode())
        report = json.loads(self.run_status(status=1, args=["--health", "--json"]))
        self.assertEqual(report["health"], {"state": "degraded", "proxy_listener": "other_process",
                                            "pac": {"/proxy.pac": "wrong_mime", "/": "content_mismatch"}})
        listener.close()
        self.process("S  finder")
        (self.config / "proxy.pac").unlink()
        report = json.loads(self.run_status(status=1, args=["--health", "--json"]))
        self.assertEqual(report["health"]["state"], "stopped")
        self.assertEqual(report["health"]["proxy_listener"], "unreachable")
        self.assertEqual(report["health"]["pac"]["/"], "local_file_unavailable")

    def test_json_distinguishes_missing_data_from_zero(self):
        self.reads["networksetup -listallnetworkservices"] = [1, OTHER_PAC]
        self.config.mkdir(parents=True)
        (self.config / "domains.txt").write_text(PRIVATE_DOMAIN)
        (self.config / "proxy.pac").write_text(PRIVATE_DOMAIN)
        report = json.loads(self.run_status(status=1, args=["--json"]))
        self.assertIsNone(report["domains"]["configured"])
        self.assertEqual(report["domains"]["saved"], 1)
        self.assertIsNone(report["incomplete_services"])
        self.assertEqual(report["incomplete"], ["network_services", "configured_domains"])

    def test_health_rejects_short_transfers_and_wildcard_binds(self):
        replies, key, listener = self.health_servers()
        self.reads[key][1] = self.reads[key][1].replace("n127.0.0.1:", "n*:")
        code, mime, body = replies["/"]
        replies["/"] = (code, mime, body, len(body) + 1)
        report = json.loads(self.run_status(status=1, args=["--json", "--health"]))
        self.assertEqual(report["health"], {"state": "degraded", "proxy_listener": "non_loopback_bind",
                                            "pac": {"/proxy.pac": "ok", "/": "content_mismatch"}})

    def test_filtered_service_checks_only_that_service(self):
        self.services("Wi-Fi", "USB Ethernet", "*Inactive")
        self.pac("Wi-Fi", True, LOCAL_PAC)
        # Reads for the other service would create a sentinel and fail the read-only assertion.
        for key in list(self.reads):
            if key.endswith("USB Ethernet"):
                del self.reads[key]
        report = json.loads(self.run_status(args=["--service", "Wi-Fi", "--json"]))
        self.assertEqual(report["services"], [{"name": "Wi-Fi", "methods": ["PAC"]}])
        self.assertEqual(report["service_filter"], {"state": "enabled"})
        self.assertIn("Requested service: disabled", self.run_status(args=["--service", "Inactive"]))
        missing = json.loads(self.run_status(status=1, args=["--json", "--service", PRIVATE_DOMAIN]))
        self.assertEqual(missing["service_filter"], {"state": "missing"})
        self.assertEqual(missing["incomplete"], ["network_services"])

    def test_watch_streams_complete_json_objects_and_rejects_bad_options_privately(self):
        output = self.run_status(args=["--watch", "1", "--count", "2", "--json"])
        samples = [json.loads(line) for line in output.splitlines()]
        self.assertEqual(len(samples), 2)
        self.assertEqual(samples[0], samples[1])
        for args in (["--count", "1"], ["--watch", "0"], ["--watch", PRIVATE_DOMAIN], ["--service"]):
            with self.subTest(args=args):
                self.assertIn("usage:", self.run_status(status=2, args=args))

    def test_permissions_checks_modes_and_never_follows_symlinks(self):
        absent = json.loads(self.run_status(args=["--permissions", "--json"]))["permissions"]
        self.assertEqual(absent, {"state": "absent", "checked": 0, "findings": []})
        self.write_pac([PRIVATE_DOMAIN])
        self.config.chmod(0o700)
        (self.config / "proxy.pac").chmod(0o600)
        self.assertIn("File permissions: ok (2 items checked)", self.run_status(args=["--permissions"]))
        snapshots = self.config / ".domain-edit-pending" / "before"
        snapshots.mkdir(parents=True)
        snapshots.chmod(0o700)
        snapshots.parent.chmod(0o700)
        (snapshots / "spoofdpi.toml").write_text(PRIVATE_DOMAIN)
        (snapshots / "spoofdpi.toml").chmod(0o640)
        private = self.root / "outside-the-configuration"
        private.write_text(PRIVATE_DOMAIN)
        (self.config / "domains.txt").symlink_to(private)
        (self.config / "pac_server.py").touch(mode=0o600)
        (self.config / "pac_server.py").chmod(0o666)
        report = json.loads(self.run_status(status=1, args=["--permissions", "--json"]))
        self.assertEqual(report["permissions"]["state"], "review")
        self.assertEqual(report["domains"]["saved_state"], "unreadable")
        self.assertCountEqual(report["permissions"]["findings"], [
            {"item": ".domain-edit-pending/before/spoofdpi.toml", "issue": "group_or_other_permissions"},
            {"item": "domains.txt", "issue": "symbolic_link"},
            {"item": "pac_server.py", "issue": "group_or_other_permissions"},
        ])

    def test_linked_config_parent_is_supported_outside_the_permissions_audit(self):
        self.write_pac([PRIVATE_DOMAIN])
        directory = self.root / "private-config"
        self.config.parent.rename(directory)
        self.config.parent.symlink_to(directory, target_is_directory=True)
        self.assertIn("Configured domains: 1", self.run_status())
        report = json.loads(self.run_status(status=1, args=["--json", "--permissions"]))
        self.assertEqual(report["permissions"]["findings"], [{"item": "config parent", "issue": "symbolic_link"}])
        self.assertIsNone(report["domains"]["configured"])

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
