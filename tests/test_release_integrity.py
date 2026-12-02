"""Check archive reproducibility and exercise the published shell download gates."""
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
import zipfile

from scripts import package_release


ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = "spoofdpi-macos-settings.zip"


class ReleaseIntegrityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.repo = self.temp / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.email", "test@localhost")
        self.git("config", "user.name", "Release Test")
        (self.repo / "run me.sh").write_text("echo published\n")
        (self.repo / "run me.sh").chmod(0o755)
        (self.repo / "info.txt").write_text("public\n")
        (self.repo / "release").mkdir()
        (self.repo / "release/SHA256SUMS").write_text("initial checksum\n")
        self.git("add", "run me.sh", "info.txt", "release/SHA256SUMS")
        self.git("commit", "-qm", "fixture")

    def git(self, *args):
        subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false", *args],
                       cwd=self.repo, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def test_build_is_reproducible_from_committed_files_and_modes(self):
        first = package_release.build(self.repo, self.temp / "first")
        (self.repo / "local-private.txt").write_text("private\n")
        (self.repo / "run me.sh").write_text("echo local edit\n")
        (self.repo / "run me.sh").chmod(0o644)
        (self.repo / "release/SHA256SUMS").write_bytes((first.parent / "SHA256SUMS").read_bytes())
        self.git("commit", "-qm", "record the digest", "--", "release/SHA256SUMS")
        # The index is newer than HEAD too. Only committed blobs may be packaged.
        (self.repo / "info.txt").write_text("staged change\n")
        self.git("add", "info.txt")
        second = package_release.build(self.repo, self.temp / "second")
        self.assertEqual(first.read_bytes(), second.read_bytes())
        digest = hashlib.sha256(second.read_bytes()).hexdigest()
        self.assertEqual((second.parent / "SHA256SUMS").read_text(), digest + "  " + ARCHIVE + "\n")
        with zipfile.ZipFile(second) as archive:
            prefix = "spoofdpi-macos-settings/"
            self.assertEqual(set(archive.namelist()), {prefix + "run me.sh", prefix + "info.txt"})
            for name, expected, mode in (("run me.sh", b"echo published\n", 0o100755),
                                         ("info.txt", b"public\n", 0o100644)):
                self.assertEqual(archive.read(prefix + name), expected)
                self.assertEqual(archive.getinfo(prefix + name).external_attr >> 16, mode)

    def bootstrap(self, script_name, archive, manifest, working):
        source = (ROOT / script_name).read_text()
        release_url = source.index("/releases/download/")
        start = source.rindex("    /usr/bin/curl ", 0, release_url)
        end = source.index("\n", source.index("    /usr/bin/unzip ", start))
        block = source[start:end].replace("/usr/bin/curl ", "fetch ")
        tag = re.search(r"/releases/download/(v[0-9.]+)/", block).group(1)
        base = "zznam/spoofdpi-macos-settings"
        env = dict(os.environ, CHECK_ZIP=str(archive), CHECK_SUMS=str(manifest), work=str(working),
                   ZIP_URL=f"https://github.com/{base}/releases/download/{tag}/{ARCHIVE}",
                   SUMS_URL=f"https://raw.githubusercontent.com/{base}/{tag}/release/SHA256SUMS")
        # Run the actual gate and unzip. Only the transport is replaced with local fixture data.
        prologue = """set -euo pipefail
fetch() {
  while [[ "$1" != https://* ]]; do shift; done
  if [[ "$1" == "$ZIP_URL" ]]; then
    src="$CHECK_ZIP"
  elif [[ "$1" == "$SUMS_URL" ]]; then
    src="$CHECK_SUMS"
  else
    return 7
  fi
  [[ "$2" == "-o" ]]
  cp "$src" "$3"
}
verify_and_extract() {
"""
        return subprocess.run(["/bin/bash"], input=prologue + block + "\n}\nverify_and_extract\n",
                              text=True, env=env, cwd=working, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=10)

    def test_each_entrypoint_verifies_pinned_checksum_before_extraction(self):
        trusted = package_release.build(self.repo, self.temp / "published")
        manifest = trusted.parent / "SHA256SUMS"
        tampered = self.temp / "tampered.zip"
        with zipfile.ZipFile(tampered, "w") as altered:
            altered.writestr("spoofdpi-macos-settings/info.txt", "altered but valid ZIP\n")
        for script in ("setup.sh", "uninstall.sh", "domains.sh"):
            for archive in (trusted, tampered):
                with self.subTest(script=script, artifact=archive.name):
                    work = self.temp / (script + "-" + archive.name)
                    work.mkdir()
                    result = self.bootstrap(script, archive, manifest, work)
                    extracted = work / "spoofdpi-macos-settings/info.txt"
                    if archive == trusted:
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(extracted.read_text(), "public\n")
                    else:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn("checksum", result.stderr.lower())
                        self.assertFalse(extracted.exists(), "Tampered archive reached unzip")


if __name__ == "__main__":
    unittest.main()
