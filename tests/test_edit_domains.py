"""Domain editing against isolated configurations and a simulated running proxy."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import configure
import domain_files
import edit_domains

FIRST = "first-selection.invalid"
SECOND = "second-selection.invalid"
THIRD = "third-selection.invalid"
OTHER_RULE = '\n[[rules]]\nname = "independent"\nmatch = { domains = ["independent.invalid"] }\n'


class DomainEditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config = Path(temp.name) / "home" / ".config" / "spoofdpi"
        self.config.mkdir(mode=0o700, parents=True)
        self.templates = configure.read_templates(ROOT)

    def managed(self, domains):
        for name, text in configure.render(self.templates, domains).items():
            (self.config / name).write_text(text)
            (self.config / name).chmod(0o600)

    def legacy(self):
        pac = self.templates["proxy.pac"].replace('["selected.invalid"]', '[\n  "' + FIRST + '"\n]')
        (self.config / "proxy.pac").write_text("// existing PAC logic\n" + pac)
        rule = self.templates["spoofdpi.toml"].replace(
            'name = "selected-domains"', 'name = "Local routing rule"')
        rule = rule.replace("# To use your preferred DoH resolver, set https-url to its HTTPS endpoint.",
                            'https-url = "https://custom-resolver.invalid/dns-query"')
        rule = rule.replace('["selected.invalid", "*.selected.invalid"]',
                            '[\n  "' + FIRST + '",\n  "*.' + FIRST + '",\n]')
        (self.config / "spoofdpi.toml").write_text(rule + OTHER_RULE)
        (self.config / "pac_server.py").write_text("# Existing local helper\n")

    def snapshot(self):
        return {f.name: f.read_bytes() for f in self.config.iterdir() if f.is_file()}

    def active(self):
        return domain_files.load_selection(ROOT, self.config).domains

    def run_edit(self, action, value, failure=False):
        output = StringIO()
        with patch("edit_domains.domain_runtime.Runtime", autospec=True) as constructor, \
             patch("edit_domains.getpass.getpass", return_value=value), \
             redirect_stdout(output), redirect_stderr(output):
            runtime = constructor.return_value
            runtime.snapshot.return_value = {}
            if failure:
                runtime.apply.side_effect = RuntimeError("simulated failure for " + SECOND)
                with self.assertRaises(configure.SetupError) as error:
                    edit_domains.edit(ROOT, self.config, action)
                self.assertNotIn(SECOND, str(error.exception))
            else:
                edit_domains.edit(ROOT, self.config, action)
        for domain in (FIRST, SECOND, THIRD, "custom-resolver.invalid"):
            self.assertNotIn(domain, output.getvalue().lower())
        return constructor

    def test_batch_edits_normalize_and_noops_skip_reload(self):
        self.managed([FIRST])
        runtime = self.run_edit("add", SECOND.upper() + "., *." + THIRD + ", " + FIRST)
        runtime.return_value.apply.assert_called_once_with()
        self.assertEqual([FIRST, SECOND, THIRD], self.active())
        before = self.snapshot()
        self.run_edit("add", THIRD).return_value.apply.assert_not_called()
        self.run_edit("remove", "missing.invalid").return_value.apply.assert_not_called()
        self.assertEqual(before, self.snapshot())
        self.run_edit("remove", FIRST + " " + SECOND)
        self.assertEqual([THIRD], self.active())
        self.assertEqual(THIRD + "\n", (self.config / "domains.txt").read_text())
        for name in ("domains.txt", "spoofdpi.toml", "proxy.pac"):
            self.assertEqual(0o600, (self.config / name).stat().st_mode & 0o777)

    def test_managed_last_remove_and_readd_still_use_setup_templates(self):
        self.managed([FIRST])
        self.run_edit("remove", FIRST)
        self.assertEqual([], self.active())
        empty = configure.render(self.templates, [])
        self.assertEqual(empty["spoofdpi.toml"], (self.config / "spoofdpi.toml").read_text())
        self.run_edit("add", SECOND)
        expected = configure.render(self.templates, [SECOND])
        for name in expected:
            self.assertEqual(expected[name], (self.config / name).read_text())

    def test_legacy_clear_then_add_preserves_custom_routing_and_resolver(self):
        self.legacy()
        self.run_edit("remove", FIRST)
        self.assertEqual([], self.active())
        self.assertNotIn(FIRST, (self.config / "spoofdpi.toml").read_text())
        self.run_edit("add", SECOND)
        self.assertEqual([SECOND], self.active())
        self.assertIn('https-url = "https://custom-resolver.invalid/dns-query"',
                      (self.config / "spoofdpi.toml").read_text())
        self.assertIn('name = "Local routing rule"', (self.config / "spoofdpi.toml").read_text())
        self.assertIn(OTHER_RULE, (self.config / "spoofdpi.toml").read_text())
        self.assertTrue((self.config / "proxy.pac").read_text().startswith("// existing PAC logic"))
        self.assertEqual("# Existing local helper\n", (self.config / "pac_server.py").read_text())

    def test_failed_reload_restores_original_files_and_reapplies(self):
        self.legacy()
        before = self.snapshot()
        runtime = self.run_edit("add", SECOND, failure=True)
        runtime.return_value.rollback.assert_called_once_with()
        self.assertEqual(before, self.snapshot())
        self.assertFalse((self.config / "domains.txt").exists())

    def test_interrupted_activation_is_recovered_on_retry(self):
        self.managed([FIRST])
        before = self.snapshot()
        with patch("edit_domains.domain_runtime.Runtime", autospec=True) as constructor, \
             patch("edit_domains.getpass.getpass", return_value=SECOND), \
             redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            runtime = constructor.return_value
            runtime.snapshot.return_value = {"services": {}}
            runtime.apply.side_effect = OSError("reload interrupted")
            runtime.rollback.side_effect = OSError("service unavailable")
            with self.assertRaises(configure.SetupError):
                edit_domains.edit(ROOT, self.config, "add")
            self.assertTrue((self.config / edit_domains.PENDING).is_dir())
            edit_domains.recover(self.config)
            runtime.recover.assert_called_once_with({"services": {}})
        self.assertFalse((self.config / edit_domains.PENDING).exists())
        self.assertEqual(before, self.snapshot())

    def test_diverging_local_files_are_not_silently_overwritten(self):
        self.managed([FIRST])
        (self.config / "domains.txt").write_text(SECOND + "\n")
        before = self.snapshot()
        with self.assertRaises(configure.SetupError):
            domain_files.load_selection(ROOT, self.config)
        self.assertEqual(before, self.snapshot())

    def test_retained_list_alone_is_not_an_installed_configuration(self):
        (self.config / "domains.txt").write_text(FIRST + "\n")
        before = self.snapshot()
        with self.assertRaises(configure.SetupError):
            domain_files.load_selection(ROOT, self.config)
        self.assertEqual(before, self.snapshot())


if __name__ == "__main__":
    unittest.main()
