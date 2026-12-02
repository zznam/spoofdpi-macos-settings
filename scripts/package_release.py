"""Build the public release ZIP from committed Git blobs without local working files."""

import argparse
import hashlib
from pathlib import Path
import subprocess
import tempfile
import zipfile

NAME = "spoofdpi-macos-settings"
CHECKSUM = "release/SHA256SUMS"


def build(repo, destination):
    destination.mkdir(parents=True, exist_ok=True)
    archive = destination / (NAME + ".zip")
    tree = subprocess.check_output(["git", "ls-tree", "-rz", "--full-tree", "HEAD"], cwd=repo)
    with tempfile.TemporaryDirectory(dir=destination) as stage:
        temp = Path(stage) / archive.name
        with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_STORED) as output:
            for record in tree.split(b"\0"):
                if not record:
                    continue
                meta, raw_name = record.split(b"\t", 1)
                mode, kind, oid = meta.split()
                name = raw_name.decode("utf-8")
                if name == CHECKSUM:  # The published reference digest is outside the archive.
                    continue
                if kind != b"blob" or mode not in (b"100644", b"100755"):
                    raise ValueError("Release archives require regular tracked files: " + name)
                info = zipfile.ZipInfo(NAME + "/" + name, date_time=(1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = int(mode, 8) << 16
                data = subprocess.check_output(["git", "cat-file", "blob", oid], cwd=repo)
                output.writestr(info, data)
        digest = hashlib.sha256(temp.read_bytes()).hexdigest()
        manifest = Path(stage) / "SHA256SUMS"
        manifest.write_bytes((digest + "  " + archive.name + "\n").encode("ascii"))
        temp.replace(archive)
        manifest.replace(destination / "SHA256SUMS")
    return archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="directory for the ZIP and SHA256SUMS")
    args = parser.parse_args()
    print(build(Path(__file__).resolve().parents[1], args.directory))
