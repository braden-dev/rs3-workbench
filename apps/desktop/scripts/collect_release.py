"""Collects the packages of a release, with the `latest.json` that installed copies look for.

    python collect_release.py TAG REPOSITORY BUILT_DIR RELEASE_DIR

Fails rather than describe a release that the app would turn down. Needs only Python.
"""

import base64
import json
import shutil
import sys
from pathlib import Path

TAURI_CONFIG = Path(__file__).resolve().parents[1] / "src-tauri" / "tauri.conf.json"

# What installs over what, by the names the updater looks under. An `.rpm` isn't here: the app
# leaves those to the system's package manager.
UPDATES = {
    "linux-x86_64": ".AppImage",
    "windows-x86_64": "-setup.exe",
    "windows-x86_64-nsis": "-setup.exe",
    "windows-x86_64-msi": ".msi",
}
PACKAGES = (".AppImage", ".rpm", ".exe", ".msi")


def collect(tag: str, repository: str, built: Path, release: Path) -> None:
    version = json.loads(TAURI_CONFIG.read_text("utf-8"))["version"]
    if tag != f"v{version}":
        sys.exit(f"The tag is {tag}, but the app's version is {version}")
    release.mkdir(parents=True)
    # An AppImage's build leaves other programs around; only whole packages end in these.
    for package in sorted(path for path in built.rglob("*") if path.name.endswith(PACKAGES)):
        shutil.copyfile(package, release / asset_name(package))
    platforms = {}
    for platform, ending in UPDATES.items():
        found = [path for path in built.rglob("*") if path.name.endswith(ending)]
        if len(found) != 1:
            sys.exit(f"Expected one *{ending} for {platform}, not {len(found)}")
        platforms[platform] = {
            "url": f"https://github.com/{repository}/releases/download/{tag}/"
            f"{asset_name(found[0])}",
            "signature": signature(found[0], version),
        }
    manifest = {
        "version": version,
        "notes": f"https://github.com/{repository}/releases/tag/{tag}",
        "platforms": platforms,
    }
    (release / "latest.json").write_text(json.dumps(manifest, indent=2) + "\n", "utf-8")


def asset_name(package: Path) -> str:
    """GitHub would put dots in place of the spaces, and the address has to be known here."""
    return package.name.replace(" ", "-")


def signature(package: Path, version: str) -> str:
    file = package.with_name(f"{package.name}.sig")
    if not file.is_file():
        sys.exit(f"{package.name} isn't signed")
    text = file.read_text("utf-8").strip()
    # The app only takes a package that was signed as the version it is offered as.
    comment = next(
        line
        for line in base64.b64decode(text).decode("utf-8").splitlines()
        if line.startswith("trusted comment: ")
    )
    if f"version:{version}" not in comment.removeprefix("trusted comment: ").split("\t"):
        sys.exit(f"{package.name} wasn't signed as version {version}")
    return text


if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    collect(sys.argv[1], sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]))
