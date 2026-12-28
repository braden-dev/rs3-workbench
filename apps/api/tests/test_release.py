"""Describing a release of the desktop app to the copies that will update to it."""

import base64
import json
import subprocess
import sys
from pathlib import Path

import pytest

from rs3_workbench import __version__
from rs3_workbench.config import REPO_ROOT

SCRIPT = REPO_ROOT / "apps" / "desktop" / "scripts" / "collect_release.py"
TAG = f"v{__version__}"
APPIMAGE = f"Linux/appimage/RS3 Workbench_{__version__}_amd64.AppImage"
RPM = f"Linux/rpm/RS3 Workbench-{__version__}-1.x86_64.rpm"
SETUP = f"Windows/nsis/RS3 Workbench_{__version__}_x64-setup.exe"
MSI = f"Windows/msi/RS3 Workbench_{__version__}_x64_en-US.msi"


def signed(version: str) -> str:
    lines = (
        "untrusted comment: signature from tauri secret key",
        "RUTX",
        f"trusted comment: timestamp:1\tfile:a b\tversion:{version}",
        "DDq2",
    )
    return base64.b64encode("\n".join(lines).encode()).decode()


@pytest.fixture
def built(tmp_path: Path) -> Path:
    folder = tmp_path / "built"
    for name in (APPIMAGE, RPM, SETUP, MSI):
        package = folder / name
        package.parent.mkdir(parents=True)
        package.write_text(name)
        package.with_name(f"{package.name}.sig").write_text(signed(__version__))
    return folder


def collect(built: Path, tag: str = TAG) -> subprocess.CompletedProcess[str]:
    command = [sys.executable, SCRIPT, tag, "someone/app", built, built.parent / "release"]
    return subprocess.run(command, capture_output=True, text=True, check=False)


def test_every_platform_gets_its_own_package_and_signature(built: Path) -> None:
    assert collect(built).returncode == 0
    release = built.parent / "release"
    manifest = json.loads((release / "latest.json").read_text("utf-8"))
    assert manifest["version"] == __version__
    files = {name: entry["url"].rpartition("/")[2] for name, entry in manifest["platforms"].items()}
    assert files == {
        "linux-x86_64": f"RS3-Workbench_{__version__}_amd64.AppImage",
        "windows-x86_64": f"RS3-Workbench_{__version__}_x64-setup.exe",
        "windows-x86_64-nsis": f"RS3-Workbench_{__version__}_x64-setup.exe",
        "windows-x86_64-msi": f"RS3-Workbench_{__version__}_x64_en-US.msi",
    }
    for entry in manifest["platforms"].values():
        address, _, file = entry["url"].rpartition("/")
        assert address == f"https://github.com/someone/app/releases/download/{TAG}"
        assert (release / file).is_file()
        assert entry["signature"] == signed(__version__)
    assert (release / f"RS3-Workbench-{__version__}-1.x86_64.rpm").read_text() == RPM
    assert len(list(release.iterdir())) == 5  # the packages and the manifest


def test_a_tag_that_is_not_this_version_is_refused(built: Path) -> None:
    result = collect(built, "v99.0.0")
    assert result.returncode != 0
    assert "v99.0.0" in result.stderr


@pytest.mark.parametrize("package", [APPIMAGE, SETUP, MSI])
def test_a_package_that_the_app_would_turn_down_is_refused(built: Path, package: str) -> None:
    (built / f"{package}.sig").write_text(signed("0.0.1"))
    result = collect(built)
    assert result.returncode != 0
    assert "wasn't signed as version" in result.stderr
    assert not (built.parent / "release" / "latest.json").exists()


@pytest.mark.parametrize("package", [APPIMAGE, SETUP, MSI])
@pytest.mark.parametrize(("ending", "reason"), [("", "Expected one"), (".sig", "isn't signed")])
def test_a_missing_package_or_signature_is_refused(
    built: Path, package: str, ending: str, reason: str
) -> None:
    (built / f"{package}{ending}").unlink()
    result = collect(built)
    assert result.returncode != 0
    assert reason in result.stderr
