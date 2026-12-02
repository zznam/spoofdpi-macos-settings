"""Validate decisions and privacy without any network or system proxy changes."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
code = (ROOT / "route.sh").read_text().split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
route = types.ModuleType("route_check")
exec(compile(code, "route.sh", "exec"), route.__dict__)

SELECTED = "chosen.invalid"
LOCAL = {"ProxyAutoConfigEnable": 1, "ProxyAutoConfigURLString": "http://127.0.0.1:18081/proxy.pac"}


class RouteCheckTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.pac = self.home / ".config/spoofdpi/proxy.pac"
        self.pac.parent.mkdir(parents=True)
        self.body = (ROOT / "config/proxy.pac").read_text().replace('["selected.invalid"]',
                                                                  '[\n  "chosen.invalid",\n]')
        self.pac.write_text(self.body)

    def check(self, settings, answers, expected=0):
        out = StringIO()
        before = self.pac.read_bytes() if self.pac.exists() else None
        with patch.object(route, "read_settings", return_value=settings), \
                patch.object(route.getpass, "getpass", side_effect=answers), \
                patch.object(route.Path, "home", return_value=self.home), \
                patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected DNS")), \
                patch("socket.socket", side_effect=AssertionError("Unexpected socket")), \
                patch.object(route.subprocess, "run", side_effect=AssertionError("Unexpected command")), \
                redirect_stdout(out), redirect_stderr(out):
            self.assertEqual(route.main(), expected)
        self.assertEqual(before, self.pac.read_bytes() if self.pac.exists() else None)
        self.assertNotIn(SELECTED, out.getvalue().lower())
        self.assertNotIn("never-print.invalid", out.getvalue().lower())
        return out.getvalue()

    def test_published_and_legacy_pac_follow_label_boundaries(self):
        for legacy in (False, True):
            if legacy:
                self.pac.write_text("\n".join(line for line in self.body.splitlines()
                                               if "host.toLowerCase()" not in line))
            for name in (SELECTED, "SUB.CHOSEN.INVALID.", "a.b.chosen.invalid"):
                self.assertIn("SpoofDPI first", self.check(LOCAL, [name]))
            for name in ("notchosen.invalid", "chosen.invalid.other", "never-print.invalid"):
                self.assertIn("Configured route: Direct.", self.check(LOCAL, [name]))
        self.assertIn("SpoofDPI first", self.check(dict(LOCAL, ProxyAutoConfigURLString="http://localhost:18081/"), [SELECTED]))

    def test_uses_active_pac_and_does_not_trust_a_retained_list(self):
        (self.pac.parent / "domains.txt").write_text("never-print.invalid\n")
        self.assertIn("Direct.", self.check(LOCAL, ["never-print.invalid"]))
        self.pac.unlink()
        self.assertIn("Unknown", self.check(LOCAL, [SELECTED], 1))
        self.assertIn("Direct.", self.check({}, ["never-print.invalid"]))

    def test_custom_code_and_external_pac_are_never_run(self):
        self.pac.write_text(self.body.replace("return \"DIRECT\";", 'return dnsResolve(host);'))
        self.assertIn("Unknown", self.check(LOCAL, [SELECTED], 1))
        with patch.object(route, "pac_route", side_effect=AssertionError("Unexpected PAC read")):
            self.assertIn("Unknown", self.check(dict(LOCAL, ProxyAutoConfigURLString="https://never-print.invalid/p"), [SELECTED], 1))

    def test_manual_protocols_exceptions_and_other_proxies(self):
        settings = {"HTTPEnable": 1, "HTTPProxy": "127.0.0.1", "HTTPPort": 8080,
                    "ExceptionsList": ["*.skip.invalid", "169.254/16"]}
        output = self.check(settings, [SELECTED])
        self.assertIn("HTTPS: Direct.", output)
        self.assertIn("HTTP: SpoofDPI.", output)
        self.assertIn("Configured route: Direct.", self.check(settings, ["sub.skip.invalid"]))
        self.assertIn("Another proxy.", self.check(dict(settings, HTTPProxy="never-print.invalid"), [SELECTED]))

    def test_invalid_input_reprompts_privately_and_cancel_is_read_only(self):
        self.assertIn("SpoofDPI first", self.check(LOCAL, ["https://never-print.invalid/", "*.chosen.invalid", SELECTED]))
        self.assertIn("cancelled", self.check(LOCAL, [""]))
        self.assertIn("Unknown", self.check({"ProxyAutoDiscoveryEnable": 1}, [SELECTED], 1))

    def test_hidden_prompt_failure_and_international_domain(self):
        self.assertIn("hidden input", self.check(LOCAL, [route.getpass.GetPassWarning()], 1))
        self.pac.write_text(self.body.replace(SELECTED, "xn--bcher-kva.invalid"))
        output = self.check(LOCAL, ["BÜCHER.invalid."])
        self.assertIn("SpoofDPI first", output)
        self.assertNotIn("BÜCHER", output)
        self.assertNotIn("xn--", output)


if __name__ == "__main__":
    unittest.main()
