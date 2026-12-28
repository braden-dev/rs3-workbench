"""Freeze the API into one file for the desktop app to bundle and run.

    uv run --group packaging python scripts/build_sidecar.py

Writes ``apps/desktop/src-tauri/binaries/rs3-workbench-api-<target triple>[.exe]``, the name that
Tauri's ``externalBin`` looks for. PyInstaller can't cross-compile: build on the target platform.
"""

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import PyInstaller.__main__

API_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = API_DIR.parents[1]
OUTPUT_DIR = REPO_ROOT / "apps" / "desktop" / "src-tauri" / "binaries"
NAME = "rs3-workbench-api"


def host_triple() -> str:
    details = subprocess.run(["rustc", "-vV"], check=True, capture_output=True, text=True).stdout
    return next(
        line.removeprefix("host: ") for line in details.splitlines() if line.startswith("host: ")
    )


def build(triple: str, output_dir: Path) -> Path:
    name = f"{NAME}-{triple}"
    docs = [*sorted((REPO_ROOT / "docs").glob("*.yaml")), REPO_ROOT / "docs" / "maps.json"]
    with tempfile.TemporaryDirectory(prefix="rs3wb-sidecar-") as scratch:
        PyInstaller.__main__.run(
            [
                str(API_DIR / "scripts" / "sidecar_entry.py"),
                "--onefile",
                # Without a console, Windows gives the process no stdin or stdout, which is how it
                # talks to the desktop app. That app starts it without a window instead.
                "--console",
                "--noconfirm",
                f"--name={name}",
                f"--paths={API_DIR}",
                f"--distpath={output_dir}",
                f"--workpath={scratch}/work",
                f"--specpath={scratch}",
                # The SQL migrations and golden fixtures, found with importlib.resources.
                "--collect-data=rs3_workbench",
                # The same place as in a checkout; see config.resource_root.
                *(f"--add-data={path}:docs" for path in docs),
                "--exclude-module=tkinter",
                "--log-level=WARN",
            ]
        )
    return output_dir / (name + (".exe" if sys.platform == "win32" else ""))


def main() -> None:
    parser = argparse.ArgumentParser(description="Freeze the API for the desktop app")
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DIR)
    args = parser.parse_args()

    host = host_triple()
    # Tauri sets this when it runs us as part of a build.
    target = os.environ.get("TAURI_ENV_TARGET_TRIPLE") or host
    if target != host:
        parser.error(f"cannot build for {target} on {host}: PyInstaller does not cross-compile")
    binary = build(target, args.output_dir.resolve())
    print(f"{binary} ({binary.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
