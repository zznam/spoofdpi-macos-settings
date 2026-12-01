"""Keep PAC refreshes scoped to the local services and reversible."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import domain_runtime
import proxy_state


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.runtime = domain_runtime.Runtime(Path(tmp.name))
        self.runtime.label = domain_runtime.LABELS[0]
        self.runtime.services = {"Wi-Fi": proxy_state.LOCAL_URL,
                                 "Ethernet": "http://localhost:18081/"}
        self.settings = {name: {"url": url, "enabled": True}
                         for name, url in self.runtime.services.items()}
        self.writes = []

    def get(self, name):
        return self.settings[name].copy()

    def apply(self, name, target):
        self.settings[name] = target.copy()
        self.writes.append(name)

    def test_apply_and_recover_reload_rules_and_refresh_only_selected_services(self):
        before = self.runtime.snapshot()
        self.settings["Ethernet"] = {"url": "https://alternate.invalid/proxy.pac", "enabled": True}
        with patch.object(self.runtime, "restart") as restart, \
             patch.object(proxy_state, "get_pac", side_effect=self.get), \
             patch.object(proxy_state, "apply_setting", side_effect=self.apply):
            self.runtime.apply()
            self.assertEqual(self.settings["Wi-Fi"], {"url": "http://127.0.0.1:18081/", "enabled": True})
            self.runtime.recover(before)
            self.assertEqual(self.settings["Wi-Fi"], proxy_state.LOCAL)
            self.assertEqual(self.writes, ["Wi-Fi", "Wi-Fi"])
            self.assertEqual(restart.call_count, 2)

    def test_uninstall_restores_network_after_editor_changed_the_pac_path(self):
        original = {"url": "", "enabled": False}
        self.settings = {"Wi-Fi": original.copy()}
        journal = self.runtime.config / "restore-state.json"
        with patch.object(proxy_state, "service_ids", return_value={"Wi-Fi": "one"}), \
             patch.object(proxy_state, "service_names", return_value=["Wi-Fi"]), \
             patch.object(proxy_state, "get_pac", side_effect=self.get), \
             patch.object(proxy_state, "apply_setting", side_effect=self.apply), \
             patch("builtins.input", side_effect=AssertionError("Unexpected recovery prompt")):
            proxy_state.record(journal, "Wi-Fi")
            self.settings["Wi-Fi"] = {"url": "http://127.0.0.1:18081/", "enabled": True}
            proxy_state.restore(journal)
            self.assertEqual(self.settings["Wi-Fi"], original)
