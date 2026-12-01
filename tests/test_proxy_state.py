"""Regression checks for restoring macOS proxy settings without system commands."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import proxy_state as proxy


class RestoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.journal = Path(temp.name) / "restore-state.json"
        self.network = {
            "Wi-Fi": {"url": "https://resolver.invalid/saved.pac", "enabled": False},
            "Ethernet": {"url": "", "enabled": False},
        }
        self.ids = {"Wi-Fi": "first-id", "Ethernet": "second-id"}
        self.fail_switch = False
        mocks = patch.multiple(
            proxy,
            service_ids=lambda: self.ids.copy(),
            service_names=lambda: list(self.network),
            get_pac=lambda name: self.network[name].copy(),
            write_setting=self.write,
        )
        mocks.start()
        self.addCleanup(mocks.stop)

    def write(self, flag, name, value):
        if flag == "-setautoproxyurl":
            self.network[name]["url"] = value
            # macOS can enable the PAC as a side effect of setting its URL.
            self.network[name]["enabled"] = True
        elif flag == "-setautoproxystate":
            if self.fail_switch:
                return False
            self.network[name]["enabled"] = value == "on"
        else:
            self.fail("Unexpected network write")
        return True

    def install(self, name):
        proxy.enable(self.journal, name)

    def test_rerun_keeps_both_original_baselines(self):
        original = {name: value.copy() for name, value in self.network.items()}
        self.install("Wi-Fi")
        self.install("Ethernet")
        self.install("Wi-Fi")
        proxy.restore(self.journal)
        self.assertEqual(original, self.network)
        self.assertEqual({}, proxy.load(self.journal))
        self.assertEqual(0o600, self.journal.stat().st_mode & 0o777)

    def test_retry_after_url_is_restored_but_switch_fails(self):
        original = self.network["Wi-Fi"].copy()
        self.install("Wi-Fi")
        self.fail_switch = True
        with self.assertRaises(proxy.RestoreError):
            proxy.restore(self.journal)
        self.assertEqual(original["url"], self.network["Wi-Fi"]["url"])
        self.assertTrue(self.network["Wi-Fi"]["enabled"])
        self.assertTrue(proxy.load(self.journal))
        self.fail_switch = False
        proxy.restore(self.journal)
        self.assertEqual(original, self.network["Wi-Fi"])

    def test_two_network_locations_can_be_restored_in_sequence(self):
        self.install("Wi-Fi")
        self.install("Ethernet")
        ethernet = self.network.pop("Ethernet")
        del self.ids["Ethernet"]
        with patch("builtins.input", return_value=""), self.assertRaises(proxy.RestoreError):
            proxy.restore(self.journal)
        self.assertFalse(self.network["Wi-Fi"]["enabled"])
        self.assertEqual({"second-id"}, set(proxy.load(self.journal)))
        self.network = {"Ethernet": ethernet}
        self.ids = {"Ethernet": "second-id"}
        proxy.restore(self.journal)
        self.assertEqual(proxy.OFF, self.network["Ethernet"])
        self.assertEqual({}, proxy.load(self.journal))

    def test_cancel_with_missing_legacy_baseline_preserves_current_settings(self):
        self.network["Wi-Fi"] = proxy.LOCAL.copy()
        with patch("builtins.input", return_value=""), self.assertRaises(proxy.RestoreError):
            proxy.restore(self.journal)
        self.assertEqual(proxy.LOCAL, self.network["Wi-Fi"])
        self.assertIsNone(proxy.load(self.journal)["first-id"]["before"])

    def test_failed_activation_rolls_back_old_url_and_disabled_state(self):
        original = self.network["Wi-Fi"].copy()

        def fail_after_changing_url(flag, name, value):
            self.write(flag, name, value)
            return value != proxy.LOCAL_URL

        with patch.object(proxy, "write_setting", fail_after_changing_url):
            with self.assertRaises(proxy.RestoreError):
                proxy.enable(self.journal, "Wi-Fi")
        self.assertEqual(original, self.network["Wi-Fi"])
        self.assertEqual(original, proxy.load(self.journal)["first-id"]["before"])
