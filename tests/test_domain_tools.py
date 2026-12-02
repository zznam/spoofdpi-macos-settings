"""Local bulk domain tools must preserve private values and existing configurations."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import configure
import edit_domains as editor

CURRENT = "private-current.invalid"
ADDITION = "private-add.invalid"


class DomainToolsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = self.root / "config"
        self.config.mkdir()
        files = configure.render(configure.read_templates(ROOT), [CURRENT])
        for name, data in files.items():
            (self.config / name).write_text(data)
        self.foreign = self.root / "list.txt"
        self.foreign.write_text("# private import\n" + ADDITION.upper() + "., *." + ADDITION +
                                "\n" + CURRENT + " # trailing comment\n", encoding="utf-8-sig")
        self.output = StringIO()
        self.enter(redirect_stdout(self.output))
        self.enter(redirect_stderr(self.output))
        self.runtime = self.enter(patch.object(editor.domain_runtime, "Runtime", autospec=True))
        self.runtime.return_value.snapshot.return_value = {}

    def enter(self, manager):
        value = manager.__enter__()
        self.addCleanup(manager.__exit__, None, None, None)
        return value

    def tearDown(self):
        for name in (CURRENT, ADDITION):
            self.assertNotIn(name, self.output.getvalue().lower())

    def snapshot(self):
        return {p.name: (p.read_bytes(), p.stat().st_mode, p.stat().st_mtime_ns)
                for p in self.config.iterdir() if p.is_file()}

    def test_dry_preview_add_remove_no_writes_or_reloads(self):
        before = self.snapshot()
        for action, domains, preview in (("add", ADDITION, "Would add 1. 2 domains"),
                                         ("remove", CURRENT, "Would remove 1. 0 domains")):
            with patch.object(editor, "ask_domains", return_value=[domains]):
                editor.edit(ROOT, self.config, action, dry_run=True)
            self.assertIn(preview, self.output.getvalue())
        self.assertEqual(before, self.snapshot())
        self.runtime.assert_not_called()

    def test_preview_and_check_do_not_recover_pending_edit(self):
        record = self.config / editor.PENDING
        record.mkdir()
        with patch.object(editor, "ask_domains") as prompt, patch.object(editor, "recover") as recovery:
            for operation in (lambda: editor.edit(ROOT, self.config, "add", dry_run=True),
                              lambda: editor.check(ROOT, self.config),
                              lambda: editor.coverage(ROOT, self.config),
                              lambda: editor.replace_selection(ROOT, self.config, self.foreign, preview=True),
                              lambda: editor.replace_selection(ROOT, self.config, self.foreign),
                              lambda: editor.export_domains(ROOT, self.config, self.root / "copy")):
                with self.assertRaisesRegex(configure.SetupError, "pending"):
                    operation()
            prompt.assert_not_called()
            recovery.assert_not_called()
        self.assertTrue(record.is_dir())
        self.assertFalse((self.root / "copy").exists())

    def test_import_confirmation_merge_noop_and_rollback(self):
        before = self.snapshot()
        for answer in ("", "no", "invalid"):
            with patch("builtins.input", return_value=answer):
                editor.edit(ROOT, self.config, "add", source=self.foreign)
            self.assertEqual(before, self.snapshot())
        self.runtime.assert_not_called()
        self.assertIn("Would add 1. 2 domains", self.output.getvalue())
        with patch("builtins.input", return_value="YES"):
            self.runtime.return_value.apply.side_effect = OSError("failed: " + ADDITION)
            with self.assertRaisesRegex(configure.SetupError, "previous selection was restored"):
                editor.edit(ROOT, self.config, "add", source=self.foreign)
            self.assertEqual(before, self.snapshot())
            self.runtime.return_value.apply.side_effect = None
            editor.edit(ROOT, self.config, "add", source=self.foreign)
        self.assertEqual([CURRENT, ADDITION], (self.config / "domains.txt").read_text().splitlines())
        self.assertEqual(2, self.runtime.return_value.apply.call_count)
        with patch("builtins.input", side_effect=AssertionError("No-op import must not prompt")):
            editor.edit(ROOT, self.config, "add", source=self.foreign)
        self.assertEqual(2, self.runtime.return_value.apply.call_count)

    def test_import_invalid_input_is_all_or_nothing(self):
        self.foreign.write_text(ADDITION + "\nhttps://" + CURRENT)
        before = self.snapshot()
        with patch("builtins.input", side_effect=AssertionError("Invalid import must not prompt")):
            with self.assertRaises(configure.SetupError) as error:
                editor.edit(ROOT, self.config, "add", source=self.foreign)
        self.assertNotIn(CURRENT, str(error.exception))
        self.assertEqual(before, self.snapshot())
        self.runtime.assert_not_called()

    def test_replacement_diff_and_equal_size_swap(self):
        self.foreign.write_text("*.{}., {} # comment".format(ADDITION.upper(), ADDITION))
        before = self.snapshot()
        with patch("builtins.input", side_effect=AssertionError("Diff must not prompt")):
            editor.replace_selection(ROOT, self.config, self.foreign, preview=True)
        self.assertIn("Would add 1 and remove 1. The resulting count is 1.", self.output.getvalue())
        for answer in ("", "n"):
            with patch("builtins.input", return_value=answer):
                editor.replace_selection(ROOT, self.config, self.foreign)
        self.assertEqual(before, self.snapshot())
        self.runtime.assert_not_called()
        with patch("builtins.input", return_value="yes"):
            self.runtime.return_value.apply.side_effect = OSError("failed: " + CURRENT)
            with self.assertRaisesRegex(configure.SetupError, "previous selection was restored"):
                editor.replace_selection(ROOT, self.config, self.foreign)
            self.runtime.return_value.rollback.assert_called_once_with()
            self.assertEqual(before, self.snapshot())
            self.runtime.return_value.apply.side_effect = None
            editor.replace_selection(ROOT, self.config, self.foreign)
        self.assertEqual([ADDITION], editor.active_selection(ROOT, self.config).domains)

    def test_replacement_requires_clear_confirmation_for_empty_input(self):
        before = self.snapshot()
        self.foreign.write_text("# Comment-only file\n")
        for answer in ("", "yes", "clear"):
            with patch("builtins.input", return_value=answer):
                editor.replace_selection(ROOT, self.config, self.foreign)
        self.assertEqual(before, self.snapshot())
        self.runtime.assert_not_called()
        with patch("builtins.input", return_value="CLEAR"):
            editor.replace_selection(ROOT, self.config, self.foreign)
        self.assertEqual([], editor.active_selection(ROOT, self.config).domains)
        self.runtime.return_value.apply.assert_called_once_with()

    def test_replace_preserves_new_legacy_list_created_after_preview(self):
        saved = self.config / "domains.txt"
        saved.unlink()
        before = self.snapshot()

        def add_list_during_confirmation(prompt):
            saved.write_text(CURRENT + "\n")
            return "yes"

        with patch("builtins.input", side_effect=add_list_during_confirmation):
            with self.assertRaisesRegex(configure.SetupError, "configuration changed"):
                editor.replace_selection(ROOT, self.config, self.foreign)
        self.assertEqual(CURRENT + "\n", saved.read_text())
        self.assertEqual(before, {k: v for k, v in self.snapshot().items() if k != "domains.txt"})
        self.assertFalse((self.config / editor.PENDING).exists())
        self.runtime.return_value.apply.assert_not_called()

    def test_replacement_reordered_or_invalid_file_preserves_selection(self):
        for name, data in configure.render(configure.read_templates(ROOT), [CURRENT, ADDITION]).items():
            (self.config / name).write_text(data)
        before = self.snapshot()
        with patch("builtins.input", side_effect=AssertionError("Must not prompt")):
            editor.replace_selection(ROOT, self.config, self.foreign)
            self.assertIn("Would add 0 and remove 0", self.output.getvalue())
            self.foreign.write_text(CURRENT + "\nhttps://" + ADDITION)
            for preview in (False, True):
                with self.assertRaises(configure.SetupError) as error:
                    editor.replace_selection(ROOT, self.config, self.foreign, preview=preview)
                self.assertNotIn(ADDITION, str(error.exception))
        self.assertEqual(before, self.snapshot())
        self.runtime.assert_not_called()

    def test_coverage_counts_ancestors_at_label_boundaries_in_active_and_retained_lists(self):
        domains = ["twice.deep." + CURRENT, "sibling." + CURRENT, "un" + CURRENT, CURRENT, "deep." + CURRENT]
        for name, data in configure.render(configure.read_templates(ROOT), domains).items():
            (self.config / name).write_text(data)
        before = self.snapshot()
        editor.coverage(ROOT, self.config)
        self.assertIn("Active selection\n  Explicit entries  5", self.output.getvalue())
        self.assertIn("Covered by a selected parent  3\n  Independent entries  2", self.output.getvalue())
        self.assertEqual(before, self.snapshot())
        (self.config / "proxy.pac").unlink()
        (self.config / "spoofdpi.toml").unlink()
        editor.coverage(ROOT, self.config)
        self.assertIn("Retained selection\n  Explicit entries  5\n  Covered by a selected parent  3", self.output.getvalue())
        self.runtime.assert_not_called()

    def test_export_no_clobber_owner_only_and_round_trip(self):
        target = self.root / "private backup.txt"
        before = self.snapshot()
        editor.export_domains(ROOT, self.config, target)
        self.assertEqual([CURRENT], editor.import_entries(target))
        self.assertEqual(0o600, target.stat().st_mode & 0o777)
        target.write_text("existing")
        for name in (target, self.root / "existing symlink"):
            if name != target:
                name.symlink_to(target)
            with self.assertRaisesRegex(configure.SetupError, "already exists"):
                editor.export_domains(ROOT, self.config, name)
        self.assertEqual("existing", target.read_text())
        self.assertEqual(before, self.snapshot())
        self.assertFalse(list(self.root.glob(".spoofdpi-export-*")))
        self.runtime.assert_not_called()

    def test_check_consistency_divergence_and_retained_export(self):
        editor.check(ROOT, self.config)
        self.assertIn("Consistent. 1 configured", self.output.getvalue())
        (self.config / "domains.txt").write_text(ADDITION + "\n")
        with self.assertRaisesRegex(configure.SetupError, "differ"):
            editor.check(ROOT, self.config)
        (self.config / "domains.txt").write_text(CURRENT + "\n")
        # No standalone list is present on older installations.
        (self.config / "domains.txt").unlink()
        editor.check(ROOT, self.config)
        receipt = self.config / ".setup-components" / "receipt.json"
        receipt.parent.mkdir()
        receipt.write_text('{"phase": "installed"}')
        with self.assertRaisesRegex(configure.SetupError, "list is missing"):
            editor.check(ROOT, self.config)
        with self.assertRaisesRegex(configure.SetupError, "list is missing"):
            editor.export_domains(ROOT, self.config, self.root / "copy")
        receipt.unlink()
        with self.assertRaisesRegex(configure.SetupError, "installer-managed"):
            editor.export_domains(ROOT, self.config, self.config / "domains.txt")
        self.assertFalse((self.config / "domains.txt").exists())
        (self.config / "domains.txt").write_text(CURRENT + "\n")
        (self.config / ".domains-retained").write_text("retained-domains-v1\n")
        (self.config / "proxy.pac").unlink()
        (self.config / "spoofdpi.toml").unlink()
        with self.assertRaisesRegex(configure.SetupError, "Retained list only. 1"):
            editor.check(ROOT, self.config)
        editor.export_domains(ROOT, self.config, self.root / "copy")
        self.assertEqual(CURRENT + "\n", (self.root / "copy").read_text())
        self.runtime.assert_not_called()


if __name__ == "__main__":
    unittest.main()
