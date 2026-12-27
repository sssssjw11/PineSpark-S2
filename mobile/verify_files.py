"""Verify the SHA-256 inventory of a pristine, unpacked PineDive Live release."""
import hashlib
from pathlib import Path, PurePosixPath
import re
import sys


def verify(root):
    root = root.resolve()
    inventory = root / "SHA256SUMS"
    if not inventory.is_file():
        raise ValueError("Run from the extracted release, before rebuilding.")
    seen = set()
    for line in inventory.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        if not match:
            raise ValueError("Malformed manifest line")
        expected, name = match.groups()
        item = PurePosixPath(name)
        if (name in seen or item.is_absolute() or ".." in item.parts or "\\" in name
                or ":" in name or item.as_posix() != name):
            raise ValueError("Unsafe or duplicate inventory entry")
        seen.add(name)
        path = root.joinpath(*item.parts)
        if root not in path.resolve().parents or path.is_symlink() or not path.is_file():
            raise ValueError("Missing or unsafe file: " + name)
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError("File differs from the release: " + name)
    essential = {"README.md", "apps/divelive/PineDive-Live.apk", "apps/divelive/main.py",
                 "mobile/README.md", "mobile/demo.html", "output/pdf/PineDive-samples-A4.pdf"}
    if not essential.issubset(seen):
        raise ValueError("The inventory lacks required files")
    print("Verified", len(seen), "release files")


if __name__ == "__main__":
    try:
        verify(Path(__file__).resolve().parents[1])
    except ValueError as exc:
        sys.exit(str(exc))
