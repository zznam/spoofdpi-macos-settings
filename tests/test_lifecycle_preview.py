"""Exercise the read-only setup and uninstall entry points without touching live services."""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import configure
import uninstall_plan as preview


class LifecyclePreviewTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.work = Path(workspace.name)
        self.home = self.work / "user"
        self.home.mkdir()
        self.config = self.home / ".config" / "spoofdpi"
        self.secret = "private-choice.invalid"

    def wrapper(self, path, flag):
        return subprocess.run(["/bin/bash", str(ROOT / path), flag], env=dict(os.environ, HOME=str(self.home)),
                              capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=10)

    def snapshot(self):
        return {p.relative_to(self.home): p.read_bytes() if p.is_file() else None for p in self.home.rglob("*")}

    def test_retained_and_unmanaged_preview_never_discloses_or_writes(self):
        self.assertIn("No setup", self.wrapper("uninstall.sh", "--plan").stdout)
        self.config.mkdir(parents=True)
        (self.config / "domains.txt").write_text(self.secret)
        before = self.snapshot()
        result = self.wrapper("uninstall.sh", "--plan")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("No installation managed", result.stdout)
        self.assertEqual(before, self.snapshot())
        (self.config / ".domains-retained").write_text("retained-domains-v1\n")
        before = self.snapshot()
        result = self.wrapper("uninstall.sh", "--plan")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("keep or delete", result.stdout)
        self.assertNotIn(self.secret, result.stdout + result.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_plan_reuses_uninstall_ownership_and_flags_custom_agent(self):
        self.config.mkdir(parents=True)
        files = configure.render(configure.read_templates(ROOT), [self.secret])
        for name, content in files.items():
            (self.config / name).write_text(content)
        (self.config / ".setup.lock").touch()
        folder = self.config / ".setup-components"
        folder.mkdir()
        (folder / "receipt.json").write_text(json.dumps(dict(
            phase="installed", formula_installed=False, agent_loaded=False, brew_loaded=False)))
        before = self.snapshot()
        result = self.wrapper("uninstall.sh", "--plan")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("remove 3 generated", result.stdout)
        self.assertIn("uninstall SpoofDPI", result.stdout)
        self.assertIn("keep or delete", result.stdout)
        self.assertEqual(before, self.snapshot())
        agent = self.home / "Library" / "LaunchAgents" / preview.components.AGENT
        agent.parent.mkdir(parents=True)
        agent.write_text(self.secret)
        result = self.wrapper("uninstall.sh", "--plan")
        self.assertEqual(result.returncode, 1)
        self.assertIn("was modified", result.stdout)
        self.assertNotIn(self.secret, result.stdout + result.stderr)
        (self.config / ".domain-edit-pending").mkdir()
        before = self.snapshot()
        result = self.wrapper("uninstall.sh", "--plan")
        self.assertEqual(result.returncode, 1)
        self.assertIn("pending", result.stderr)
        self.assertEqual(before, self.snapshot())

    def test_plan_reports_restoration_collisions_and_invalid_records(self):
        saved = self.config / ".setup-components"
        saved.mkdir(parents=True)
        (saved / "receipt.json").write_text(json.dumps(dict(
            phase="stopped", formula_installed=True, agent_loaded=False, brew_loaded=False)))
        (saved / "proxy.pac").write_text("saved config")
        (self.config / "proxy.pac").write_text(self.secret)
        before = self.snapshot()
        result = self.wrapper("uninstall.sh", "--plan")
        self.assertEqual(result.returncode, 1)
        self.assertIn("conflicts with a local file", result.stdout)
        self.assertNotIn(self.secret, result.stdout + result.stderr)
        self.assertEqual(before, self.snapshot())
        (saved / "receipt.json").write_text(self.secret)
        result = self.wrapper("uninstall.sh", "--plan")
        self.assertEqual(result.returncode, 1)
        self.assertNotIn(self.secret, result.stdout + result.stderr)
        self.assertIn("Could not read", result.stderr)

    def test_plan_classifies_network_drift_retries_and_missing_baselines_privately(self):
        now = preview.proxy.LOCAL.copy()
        off = preview.proxy.OFF.copy()
        other = dict(url="https://" + self.secret + "/old", enabled=True)
        settings = dict(renamed=now, unchanged=off, drift=other, legacy=now, retry=dict(off, enabled=True))
        entries = {name: dict(service=name, before=off) for name in ["old-name", "unchanged", "drift", "retry", "away"]}
        entries["old-name"]["id"] = "uid"
        entries["retry"]["target"] = off
        out = io.StringIO()
        with patch.multiple(preview.proxy, load=lambda _: entries, service_names=lambda: list(settings),
                            service_ids=lambda: {"renamed": "uid"}, get_pac=lambda name: settings[name]), redirect_stdout(out):
            preview.network_plan(self.work / "dummy")
        self.assertIn("2 to restore, 1 already at the saved setting, 1 changed and require a choice, "
                      "1 require a previous-setting choice, 1 unavailable", out.getvalue())
        self.assertNotIn(self.secret, out.getvalue())
        self.assertNotIn("old-name", out.getvalue())

    def test_unknown_flags_cannot_start_setup_or_uninstall(self):
        for name in ("setup.sh", "uninstall.sh"):
            result = self.wrapper(name, "--unknown")
            self.assertEqual(result.returncode, 2)
            self.assertIn("Usage", result.stderr)
        self.assertEqual(self.snapshot(), {})

    def test_preflight_runs_from_stdin_without_installing_or_prompting(self):
        executable = self.work / "fake"
        executable.mkdir()

        def stub(name, body):
            path = executable / name
            path.write_text("#!/bin/bash\n" + body + "\n")
            path.chmod(0o755)
            return str(path)

        source = (ROOT / "setup.sh").read_text()
        source = source.replace("/usr/sbin/networksetup", stub("networksetup",
            "printf '%s\\n' 'An asterisk marks disabled services' 'private-choice.invalid' '*disabled'"))
        source = source.replace("/usr/bin/nc", stub("nc", '[[ "$4" == 127.0.0.1 ]] || exit 1; exit "$PORT_BUSY"'))
        source = source.replace("/bin/launchctl", stub("launchctl", "exit 1"))
        source = source.replace("/usr/bin/xcode-select", stub("xcode-select", "exit 1"))
        # Make fresh-Mac results independent of both the developer machine and runner image.
        source = source.replace("/opt/homebrew/bin/brew", "/nonexistent-setup-test/opt/brew")
        source = source.replace("/usr/local/bin/brew", "/nonexistent-setup-test/local/brew")
        env = dict(os.environ, HOME=str(self.home), PATH="/usr/bin:/bin", PORT_BUSY="1")
        def run():
            return subprocess.run(["/bin/bash", "-s", "--", "--preflight"], input=source, text=True,
                                  env=env, capture_output=True, timeout=10)
        result = run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Preflight passed", result.stdout)
        self.assertIn("offer to install Homebrew", result.stdout)
        self.assertIn("Enabled network services: 1", result.stdout)
        self.assertNotIn(self.secret, result.stdout + result.stderr)
        env["PORT_BUSY"] = "0"
        result = run()
        self.assertEqual(result.returncode, 1)
        self.assertIn("unverified listener", result.stdout)
        self.assertEqual(self.snapshot(), {})
        self.config.mkdir(parents=True)
        (self.config / "proxy.pac").write_text(self.secret)
        env["PORT_BUSY"] = "1"
        before = self.snapshot()
        result = run()
        self.assertEqual(result.returncode, 1)
        self.assertIn("check ownership", result.stdout)
        self.assertNotIn(self.secret, result.stdout + result.stderr)
        self.assertEqual(before, self.snapshot())
