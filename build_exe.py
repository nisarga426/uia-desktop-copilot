"""PyInstaller packaging script that builds WindowsAICopilot.exe and SHA-256 checksum."""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST_EXE = ROOT / "dist" / "WindowsAICopilot.exe"
CHECKSUM_FILE = ROOT / "dist" / "WindowsAICopilot.exe.sha256"


def compute_sha256(file_path: Path) -> str:
    """Compute hex SHA-256 digest of a built binary."""
    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build() -> int:
    """Run PyInstaller and emit SHA-256 checksum for release verification."""
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--onefile",
        "--windowed",
        "--name",
        "WindowsAICopilot",
        "--add-data",
        f"{ROOT / 'config' / 'excluded_apps.json'};config",
        "--add-data",
        f"{ROOT / 'config' / 'private_apps.json'};config",
        "--add-data",
        f"{ROOT / 'ui' / 'web'};ui/web",
        str(ROOT / "main.py"),
    ]
    res = subprocess.run(cmd, cwd=ROOT, check=False)
    if res.returncode != 0:
        return res.returncode

    if DIST_EXE.is_file():
        sha = compute_sha256(DIST_EXE)
        CHECKSUM_FILE.write_text(f"{sha}  {DIST_EXE.name}\n", encoding="utf-8")
        print(f"Built {DIST_EXE} (SHA-256: {sha})")
    return 0


if __name__ == "__main__":
    raise SystemExit(build())
