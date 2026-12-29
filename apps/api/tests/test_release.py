"""Describing a release of the desktop app to the copies that will update to it, and putting it
where they look."""

import base64
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from rs3_workbench import __version__
from rs3_workbench.config import REPO_ROOT

DESKTOP = REPO_ROOT / "apps" / "desktop"
TAG = f"v{__version__}"
RELEASES = "https://github.com/braden-dev/rs3-workbench/releases"
BASE_URL = f"{RELEASES}/download"
APPIMAGE = f"Linux/appimage/RS3 Workbench_{__version__}_amd64.AppImage"
RPM = f"Linux/rpm/RS3 Workbench-{__version__}-1.x86_64.rpm"
SETUP = f"Windows/nsis/RS3 Workbench_{__version__}_x64-setup.exe"
MSI = f"Windows/msi/RS3 Workbench_{__version__}_x64_en-US.msi"


class Key:
    """A key pair for one test, which signs the way `minisign` and Tauri do."""

    def __init__(self, key_id: bytes = b"8 bytes.") -> None:
        self.key_id = key_id
        self._key = Ed25519PrivateKey.generate()

    @property
    def public(self) -> str:
        line = base64.b64encode(b"Ed" + self.key_id + self._key.public_key().public_bytes_raw())
        return base64.b64encode(b"untrusted comment: public\n" + line + b"\n").decode()

    def sign(self, data: bytes, version: str | None = __version__, algorithm: str = "ED") -> str:
        signed = self._key.sign(hashlib.blake2b(data).digest() if algorithm == "ED" else data)
        comment = "timestamp:1\tfile:a b" + (f"\tversion:{version}" if version else "")
        lines = (
            "untrusted comment: signature from tauri secret key",
            base64.b64encode(algorithm.encode() + self.key_id + signed).decode(),
            f"trusted comment: {comment}",
            base64.b64encode(self._key.sign(signed + comment.encode())).decode(),
        )
        return base64.b64encode(("\n".join(lines) + "\n").encode()).decode()


def with_line(signature: str, number: int, change: Callable[[str], str]) -> str:
    lines = base64.b64decode(signature).decode().split("\n")
    lines[number] = change(lines[number])
    return base64.b64encode("\n".join(lines).encode()).decode()


class Desk:
    """A copy of the scripts next to an app that knows a key of its own, and what it builds."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.key = folder, Key()
        self.built, self.release = folder / "built", folder / "release"
        shutil.copytree(DESKTOP / "scripts", folder / "scripts")
        (folder / "src-tauri").mkdir()
        self.configure()

    def configure(self, version: str = __version__, key: Key | None = None) -> None:
        config = json.loads((DESKTOP / "src-tauri" / "tauri.conf.json").read_text("utf-8"))
        config["version"] = version
        config["plugins"]["updater"]["pubkey"] = (key or self.key).public
        (self.folder / "src-tauri" / "tauri.conf.json").write_text(json.dumps(config))

    def build(self, *names: str, version: str = __version__, note: str = "") -> None:
        """Instead of whatever was built before."""
        shutil.rmtree(self.built, ignore_errors=True)
        self.configure(version)
        for name in names or (APPIMAGE, RPM, SETUP, MSI):
            package = self.built / name.replace(__version__, version)
            package.parent.mkdir(parents=True)
            package.write_text(f"{package.name} {note}")
            self.sign(package, version=version)

    def sign(self, package: str | Path, **options: Any) -> None:
        file = self.built / package
        file.with_name(f"{file.name}.sig").write_text(self.key.sign(file.read_bytes(), **options))

    def run(
        self, script: str, *arguments: str | Path, path: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        """``path`` has programs that are to be found before the usual ones."""
        env = {**os.environ, "PATH": f"{path}{os.pathsep}{os.environ['PATH']}"} if path else None
        command = [sys.executable, self.folder / "scripts" / script, *arguments]
        result = subprocess.run(command, capture_output=True, text=True, check=False, env=env)
        assert "Traceback" not in result.stderr, result.stderr
        return result

    def collect(self, *options: str, tag: str = TAG) -> subprocess.CompletedProcess[str]:
        return self.run("collect_release.py", tag, self.built, self.release, *options)

    def refuses(self, reason: str, *options: str, tag: str = TAG) -> bool:
        """Whether it does so for this reason, and leaves nothing behind."""
        result = self.collect(*options, tag=tag)
        assert result.returncode != 0
        assert reason in result.stderr
        return not self.release.exists()

    def manifest(self) -> dict[str, Any]:
        return json.loads((self.release / "latest.json").read_text("utf-8"))


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    desk = Desk(tmp_path / "desk")
    desk.build()
    return desk


def test_the_apps_own_key_and_address_are_what_the_scripts_expect() -> None:
    config = json.loads((DESKTOP / "src-tauri" / "tauri.conf.json").read_text("utf-8"))
    updater = config["plugins"]["updater"]
    # GitHub leads from there to the one under BASE_URL, of the newest release that is published.
    assert updater["endpoints"] == [f"{RELEASES}/latest/download/latest.json"]
    code = "from signatures import PublicKey; print(PublicKey.of_the_app().key_id.hex())"
    command = [sys.executable, "-c", code]
    done = subprocess.run(command, cwd=DESKTOP / "scripts", capture_output=True, text=True)
    assert len(done.stdout.strip()) == 16, done.stderr


# ------------------------------------------------------------------------------ collecting


def test_every_platform_gets_its_own_package_and_signature(desk: Desk) -> None:
    assert desk.collect().returncode == 0
    manifest = desk.manifest()
    assert (manifest["version"], manifest["notes"]) == (__version__, f"Release {TAG}")
    files = {name: entry["url"].rpartition("/")[2] for name, entry in manifest["platforms"].items()}
    assert files == {
        "linux-x86_64": f"RS3-Workbench_{__version__}_amd64.AppImage",
        "windows-x86_64": f"RS3-Workbench_{__version__}_x64-setup.exe",
        "windows-x86_64-nsis": f"RS3-Workbench_{__version__}_x64-setup.exe",
        "windows-x86_64-msi": f"RS3-Workbench_{__version__}_x64_en-US.msi",
    }
    signatures = {file.name: file.read_text() for file in desk.built.rglob("*.sig")}
    for entry in manifest["platforms"].values():
        address, _, file = entry["url"].rpartition("/")
        assert address == f"{BASE_URL}/{TAG}"
        assert (desk.release / file).is_file()
        assert entry["signature"] == signatures[f"{file.replace('-', ' ', 1)}.sig"]
    rpm = desk.release / f"RS3-Workbench-{__version__}-1.x86_64.rpm"
    assert rpm.read_bytes() == (desk.built / RPM).read_bytes()
    assert len(list(desk.release.iterdir())) == 5  # the packages and the manifest


def test_a_tag_that_is_not_this_version_is_refused(desk: Desk) -> None:
    assert desk.refuses("v99.0.0", tag="v99.0.0")


@pytest.mark.parametrize("package", [APPIMAGE, SETUP, MSI])
def test_a_package_changed_after_it_was_signed_is_refused(desk: Desk, package: str) -> None:
    with (desk.built / package).open("ab") as file:
        file.write(b"\0")
    assert desk.refuses("isn't what was signed")


def test_the_signature_of_another_package_is_refused(desk: Desk) -> None:
    signature, other = desk.built / f"{SETUP}.sig", desk.built / f"{MSI}.sig"
    signature.write_text(other.read_text())
    assert desk.refuses("isn't what was signed")


def test_a_version_written_into_the_comment_is_refused(desk: Desk) -> None:
    """Such as to pass off an old package, with its own signature, as the new one."""
    desk.sign(APPIMAGE, version="0.0.1")
    assert desk.refuses(f"wasn't signed as version {__version__}")
    file = desk.built / f"{APPIMAGE}.sig"
    signature = with_line(file.read_text(), 2, lambda line: line.replace("0.0.1", __version__))
    file.write_text(signature)
    assert desk.refuses("comment was changed")


@pytest.mark.parametrize("version", [None, "0.0.1", f"{__version__}\tversion:0.0.1"])
def test_a_package_signed_as_another_version_is_refused(desk: Desk, version: str | None) -> None:
    desk.sign(MSI, version=version)
    assert desk.refuses("wasn't signed as version")


def test_a_signature_made_with_another_key_is_refused(desk: Desk) -> None:
    desk.configure(key=Key(b"another!"))
    assert desk.refuses("the key that the app knows")
    desk.configure(key=Key(desk.key.key_id))  # which only claims to be the same one
    assert desk.refuses("isn't what was signed")


def test_the_older_kind_of_signature_is_as_good(desk: Desk) -> None:
    desk.sign(APPIMAGE, algorithm="Ed")
    assert desk.collect().returncode == 0
    shutil.rmtree(desk.release)
    # But not the one for the other.
    file = desk.built / f"{APPIMAGE}.sig"

    def relabel(line: str) -> str:
        return base64.b64encode(b"ED" + base64.b64decode(line)[2:]).decode()

    file.write_text(with_line(file.read_text(), 1, relabel))
    assert desk.refuses("isn't what was signed")


@pytest.mark.parametrize(
    "signature",
    [
        "",
        "not base64",
        base64.b64encode(b"\xff\n\n\n").decode(),
        base64.b64encode(b"only one line").decode(),
        base64.b64encode(b"a\nRUQ=\ntrusted comment: version:0\nRUQ=\n").decode(),
        base64.b64encode(b"a\nWFg=\nb\nRUQ=\n").decode(),
    ],
)
def test_a_signature_that_makes_no_sense_is_refused(desk: Desk, signature: str) -> None:
    (desk.built / f"{APPIMAGE}.sig").write_text(signature)
    assert desk.refuses(f"{__version__}_amd64.AppImage")


@pytest.mark.parametrize("package", [APPIMAGE, SETUP, MSI])
@pytest.mark.parametrize(
    ("ending", "reason"), [("", "There is no package"), (".sig", "isn't signed")]
)
def test_a_missing_package_or_signature_is_refused(
    desk: Desk, package: str, ending: str, reason: str
) -> None:
    (desk.built / f"{package}{ending}").unlink()
    assert desk.refuses(reason)


@pytest.mark.parametrize("name", [APPIMAGE, RPM, f"{MSI}.sig"])
def test_a_link_is_not_followed(desk: Desk, name: str) -> None:
    file = desk.built / name
    file.rename(desk.folder / "elsewhere")
    file.symlink_to(desk.folder / "elsewhere")
    assert desk.refuses("isn't a file of its own")


def test_the_address_and_the_notes_can_be_chosen(desk: Desk) -> None:
    options = ("--base-url", "https://rs3.example:8443/files", "--notes", "Faster")
    assert desk.collect(*options).returncode == 0
    manifest = desk.manifest()
    assert manifest["notes"] == "Faster"
    for entry in manifest["platforms"].values():
        assert entry["url"].startswith(f"https://rs3.example:8443/files/{TAG}/RS3-Workbench_")


@pytest.mark.parametrize(
    "address",
    [
        "http://rs3.example/releases",
        "https://rs3.example/releases/",
        "https://rs3.example/",
        "https://",
        "https://rs3.example/releases?x=1",
        "https://rs3.example/a b",
        "rs3.example/releases",
        "",
    ],
)
def test_the_address_must_be_https_without_a_slash_at_the_end(desk: Desk, address: str) -> None:
    assert desk.refuses("has to be HTTPS", "--base-url", address)


def test_a_release_for_linux_alone_has_to_be_asked_for(desk: Desk) -> None:
    desk.build(APPIMAGE, RPM)
    assert desk.refuses("There is no package")
    assert desk.collect("--allow-partial").returncode == 0
    assert list(desk.manifest()["platforms"]) == ["linux-x86_64"]
    assert sorted(path.name for path in desk.release.iterdir()) == [
        f"RS3-Workbench-{__version__}-1.x86_64.rpm",
        f"RS3-Workbench_{__version__}_amd64.AppImage",
        "latest.json",
    ]


@pytest.mark.parametrize(
    ("package", "platform"), [(SETUP, "windows-x86_64-nsis"), (MSI, "windows-x86_64-msi")]
)
def test_one_windows_installer_is_not_offered_to_copies_of_the_other(
    desk: Desk, package: str, platform: str
) -> None:
    desk.build(package)
    assert desk.collect("--allow-partial").returncode == 0
    assert list(desk.manifest()["platforms"]) == [platform]


def test_a_partial_release_is_checked_like_any_other(desk: Desk) -> None:
    desk.build(APPIMAGE, RPM)
    (desk.built / APPIMAGE).write_text("changed")
    assert desk.refuses("isn't what was signed", "--allow-partial")
    (desk.built / f"{APPIMAGE}.sig").unlink()
    assert desk.refuses("isn't signed", "--allow-partial")
    desk.build(RPM)
    assert desk.refuses("Nothing in", "--allow-partial")  # an .rpm updates nothing


def test_what_else_a_build_at_home_leaves_around_is_left_out(desk: Desk) -> None:
    folder = (desk.built / APPIMAGE).parent
    (folder / "tools").mkdir()
    for name in ("tools/linuxdeploy-x86_64.AppImage", "RS3 Workbench_0.0.1_amd64.AppImage"):
        (folder / name).write_text("x")
    (desk.built / RPM).with_name("RS3 Workbench-0.0.1-1.x86_64.rpm").write_text("x")
    assert desk.collect().returncode == 0
    names = [path.name for path in desk.release.iterdir()]
    assert len(names) == 5
    assert not any("0.0.1" in name or "linuxdeploy" in name for name in names)


def test_two_packages_for_the_same_are_one_too_many(desk: Desk) -> None:
    (desk.built / RPM).with_name(f"RS3 Workbench-{__version__}-2.x86_64.rpm").write_text("x")
    assert desk.refuses("Expected one *.rpm")


def test_an_earlier_collection_is_not_added_to(desk: Desk) -> None:
    assert desk.collect().returncode == 0
    before = contents(desk.release)
    result = desk.collect()
    assert result.returncode != 0
    assert "there already" in result.stderr
    assert contents(desk.release) == before


def test_without_what_checks_signatures_it_says_how_to_get_it(desk: Desk) -> None:
    (desk.folder / "scripts" / "cryptography.py").write_text("raise ModuleNotFoundError")
    result = desk.collect()
    assert result.returncode != 0
    assert "uv run --project apps/api" in result.stderr


# ------------------------------------------------------------------------------ publishing


def contents(folder: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(folder)): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file()
    }


@pytest.fixture
def collected(desk: Desk) -> Desk:
    assert desk.collect().returncode == 0
    return desk


def check(desk: Desk, *options: str, tag: str = TAG) -> str:
    """What it has against this release. Nothing is sent."""
    result = desk.run("publish_homelab.py", tag, desk.release, "--check", *options)
    assert (result.returncode == 0) == (result.stderr == "")
    return result.stderr


def change(desk: Desk, platform: str = "linux-x86_64", **entry: Any) -> None:
    manifest = desk.manifest()
    manifest["platforms"].setdefault(platform, {}).update(entry)
    (desk.release / "latest.json").write_text(json.dumps(manifest))


def test_what_was_collected_can_be_published(collected: Desk) -> None:
    assert check(collected) == ""


@pytest.mark.parametrize("names", [(APPIMAGE, RPM), (APPIMAGE,), (SETUP,), (APPIMAGE, MSI)])
def test_so_can_a_part_of_it(desk: Desk, names: tuple[str, ...]) -> None:
    desk.build(*names)
    assert desk.collect("--allow-partial").returncode == 0
    assert check(desk) == ""


@pytest.mark.parametrize(
    ("tag", "reason"),
    [
        ("v99.0.0", "isn't of version 99.0.0"),
        (__version__, "isn't a tag"),
        ("v1", "isn't a tag"),
        ("../v1.0.0", "isn't a tag"),
        ("v1.0.0/..", "isn't a tag"),
        ("v1.0.0; reboot", "isn't a tag"),
    ],
)
def test_the_tag_must_be_the_manifests_version(collected: Desk, tag: str, reason: str) -> None:
    assert reason in check(collected, tag=tag)


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (None, "Can't read"),
        ("{", "Can't read"),
        ("[]", "isn't of version"),
        (json.dumps({"version": "0.0.1"}), "isn't of version"),
        (json.dumps({"version": __version__}), "no platforms"),
        (json.dumps({"version": __version__, "platforms": {}}), "no platforms"),
    ],
)
def test_a_manifest_that_makes_no_sense_is_refused(
    collected: Desk, text: str | None, reason: str
) -> None:
    file = collected.release / "latest.json"
    file.write_text(text) if text else file.unlink()
    assert reason in check(collected)


SETUP_NAME = f"RS3-Workbench_{__version__}_x64-setup.exe"
APPIMAGE_NAME = f"RS3-Workbench_{__version__}_amd64.AppImage"


@pytest.mark.parametrize(
    "url",
    [
        f"{BASE_URL.replace('https', 'http')}/{TAG}/{APPIMAGE_NAME}",
        f"https://rs3.example/releases/{TAG}/{APPIMAGE_NAME}",
        f"{BASE_URL}/v0.0.1/{APPIMAGE_NAME}",
        f"{BASE_URL}/{TAG}/x/../{APPIMAGE_NAME}",
        f"{BASE_URL}/{TAG}/{APPIMAGE_NAME}?x=1",
        f"{BASE_URL}/{TAG}/{SETUP_NAME}",  # which is there, but for Windows
        f"{BASE_URL}/{TAG}/latest.json",
        None,
    ],
)
def test_a_package_has_only_one_address(collected: Desk, url: str | None) -> None:
    change(collected, url=url)
    assert f"has to be at {BASE_URL}/{TAG}/{APPIMAGE_NAME}" in check(collected)


def test_that_address_is_the_one_it_was_collected_for(desk: Desk) -> None:
    other = ("--base-url", "https://rs3.example/files")
    assert desk.collect(*other).returncode == 0
    assert "has to be at" in check(desk)
    assert check(desk, *other) == ""
    assert "has to be HTTPS" in check(desk, "--base-url", "http://rs3.example/files")


def test_what_is_sent_was_checked_again(collected: Desk) -> None:
    file = collected.release / APPIMAGE_NAME
    original = file.read_bytes()
    file.write_bytes(original + b"\0")
    assert "isn't what was signed" in check(collected)
    file.write_bytes(original)

    platforms = collected.manifest()["platforms"]
    good, other = (platforms[p]["signature"] for p in ("linux-x86_64", "windows-x86_64"))
    old = collected.key.sign(original, "0.0.1")
    for signature, reason in (
        (other, "isn't what was signed"),
        (old, "wasn't signed as version"),
        (
            with_line(old, 2, lambda line: line.replace("0.0.1", __version__)),
            "comment was changed",
        ),
        (Key(b"another!").sign(original), "the key that the app knows"),
        (Key(collected.key.key_id).sign(original), "isn't what was signed"),
        ("nonsense", "can't be read"),
        (None, "needs a url and a signature"),
    ):
        change(collected, signature=signature)
        assert reason in check(collected)
    change(collected, signature=good)
    assert check(collected) == ""


def test_the_manifest_and_the_packages_belong_together(collected: Desk) -> None:
    change(collected, "darwin-aarch64", url="x", signature="x")
    assert "has darwin-aarch64, for which there is no package" in check(collected)
    manifest = collected.manifest()
    del manifest["platforms"]["darwin-aarch64"]
    del manifest["platforms"]["windows-x86_64-msi"]
    (collected.release / "latest.json").write_text(json.dumps(manifest))
    assert "doesn't have windows-x86_64-msi" in check(collected)
    (collected.release / APPIMAGE_NAME).unlink()
    assert "has linux-x86_64, for which there is no package" in check(collected)


@pytest.mark.parametrize(
    "name",
    [
        "notes.html",
        ".env",
        "tool.exe",
        "RS3-Workbench_0.0.1_amd64.AppImage",
        f"{APPIMAGE_NAME}.sig",
        f"RS3 Workbench_{__version__}_a b.rpm",
        f"RS3-Workbench_{__version__}_\N{LATIN SMALL LETTER E WITH ACUTE}.rpm",
        "-rf.rpm",
    ],
)
def test_nothing_else_is_sent(collected: Desk, name: str) -> None:
    (collected.release / name).write_text("x")
    assert "isn't a package of" in check(collected)


@pytest.mark.parametrize("name", ["latest.json", APPIMAGE_NAME])
def test_no_link_is_sent(collected: Desk, name: str) -> None:
    file = collected.release / name
    file.rename(collected.folder / "elsewhere")
    file.symlink_to(collected.folder / "elsewhere")
    assert "isn't a file of its own" in check(collected)


# The connection breaks while the packages or the manifest are sent, before what was sent is put
# in place, and after that but before anyone here hears of it.
CUT_PACKAGES = """case "$3" in *"tar -x"*) head -c 700 | sh -c "$3"; exit 255;; esac"""
CUT_MANIFEST = """case "$3" in *"cat >"*) head -c 9 | sh -c "$3"; exit;; esac"""
CUT_BEFORE = """case "$3" in *is_release*) exit 255;; esac"""
CUT_AFTER = """case "$3" in *is_release*) sh -c "$3"; exit 255;; esac"""
# It ends between putting the packages in place and announcing them.
KILLED = """case "$3" in *is_release*)
  mkdir -p "$TOOLS"; printf '#!/bin/sh\\n[ "$1" = -fT ] && exit 137\\nexec /usr/bin/env -u PATH \
/bin/mv "$@"\\n' > "$TOOLS/mv"; chmod +x "$TOOLS/mv"; PATH="$TOOLS:$PATH" sh -c "$3"; exit;; esac"""
FULL = """case "$3" in *"tar -x"*) echo full >&2; exit 1;; esac"""
# The same length, so that only its contents tell.
DAMAGED = """case "$3" in *is_release*)
  for f in "$SERVER"/.staging-*/*.rpm; do printf X | dd of="$f" conv=notrunc 2> /dev/null; done
esac"""
ADDED = """case "$3" in *is_release*)
  for d in "$SERVER"/.staging-*; do echo > "$d/extra.exe"; done;; esac"""


class HomeServer:
    """A folder here, behind an `ssh` that runs what it is given."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder / "the server's" / "releases"
        self._bin, self._log = folder / "bin", folder / "log"

    def start(self, desk: Desk, meddle: str = "", tag: str = TAG) -> subprocess.Popen[str]:
        """``meddle`` is shell code that runs before each command, which is in ``$3``."""
        bin_dir = self._bin / str(len(list(self._bin.iterdir())) if self._bin.exists() else 0)
        bin_dir.mkdir(parents=True)
        ssh = bin_dir / "ssh"
        ssh.write_text(
            f"""#!/bin/bash
[ "$1 $2 $#" = "-- box 3" ] || exit 99
SERVER="{self.folder}" TOOLS="{bin_dir}/tools"
echo "$3" >> '{self._log}'
{meddle}
umask 077
exec sh -c "$3"
"""
        )
        ssh.chmod(0o755)
        script = desk.folder / "scripts" / "publish_homelab.py"
        options = ("--host", "box", "--remote-dir", str(self.folder))
        return subprocess.Popen(
            [sys.executable, script, tag, desk.release, *options],
            env={**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def publish(self, desk: Desk, meddle: str = "", tag: str = TAG) -> tuple[int, str]:
        process = self.start(desk, meddle, tag)
        _, errors = process.communicate(timeout=60)
        assert "Traceback" not in errors, errors
        return process.returncode, errors

    def files(self) -> dict[str, bytes]:
        """All there is, apart from the lock."""
        files = contents(self.folder) if self.folder.exists() else {}
        assert files.pop(".publish.lock", b"") == b""
        return files

    def is_whole(self, key: Key) -> bool:
        """Whether every address in the manifest leads to what its signature is of."""
        manifest = json.loads((self.folder / "latest.json").read_text("utf-8"))
        for entry in manifest["platforms"].values():
            package = self.folder / entry["url"].removeprefix(f"{BASE_URL}/")
            if entry["signature"] != key.sign(package.read_bytes(), manifest["version"]):
                return False
        return True


@pytest.mark.skipif(sys.platform != "linux", reason="the server's commands are those of Linux")
class TestPublishing:
    @pytest.fixture
    def server(self, tmp_path: Path) -> HomeServer:
        return HomeServer(tmp_path)

    @pytest.fixture
    def another(self, tmp_path: Path, desk: Desk) -> Iterator[Callable[..., Desk]]:
        """Makes other releases with the same key, as if on another computer."""

        def another(*names: str, version: str = __version__, note: str = "") -> Desk:
            other = Desk(tmp_path / f"desk {len(list(tmp_path.iterdir()))}")
            other.key = desk.key
            other.build(*names, version=version, note=note)
            assert other.collect("--allow-partial", tag=f"v{version}").returncode == 0
            return other

        return another

    def test_everything_arrives_and_can_be_read(self, server: HomeServer, collected: Desk) -> None:
        assert server.publish(collected) == (0, "")
        sent = contents(collected.release)
        assert server.files() == {
            name if name == "latest.json" else f"{TAG}/{name}": data for name, data in sent.items()
        }
        assert server.is_whole(collected.key)
        modes = {path.stat().st_mode & 0o777 for path in (server.folder / TAG).iterdir()}
        assert modes | {(server.folder / "latest.json").stat().st_mode & 0o777} == {0o644}
        folders = (server.folder, server.folder / TAG)
        assert {path.stat().st_mode & 0o777 for path in folders} == {0o755}

    def test_the_next_version_leaves_the_last_one_alone(
        self, server: HomeServer, collected: Desk, another: Callable[..., Desk]
    ) -> None:
        server.publish(collected)
        before = server.files()
        assert server.publish(another(version="99.0.0"), tag="v99.0.0") == (0, "")
        after = server.files()
        assert after.pop("latest.json") != before.pop("latest.json")
        assert before.items() <= after.items()
        assert server.is_whole(collected.key)

    def test_the_same_again_changes_nothing(self, server: HomeServer, collected: Desk) -> None:
        server.publish(collected)
        before, made = server.files(), (server.folder / TAG).stat()
        assert server.publish(collected) == (0, "")
        assert server.files() == before
        assert (server.folder / TAG).stat().st_ino == made.st_ino

    @pytest.mark.parametrize("meddle", ["", CUT_PACKAGES, CUT_MANIFEST, CUT_BEFORE, CUT_AFTER])
    @pytest.mark.parametrize(
        ("names", "note"),
        [((APPIMAGE, RPM), ""), ((APPIMAGE, RPM), "another build"), ((), "another build")],
        ids=["fewer", "fewer and changed", "changed"],
    )
    def test_a_published_tag_is_not_replaced(
        self,
        server: HomeServer,
        collected: Desk,
        another: Callable[..., Desk],
        names: tuple[str, ...],
        note: str,
        meddle: str,
    ) -> None:
        """Whether the attempt is completed or breaks off."""
        server.publish(collected)
        before = server.files()
        code, errors = server.publish(another(*names, note=note), meddle)
        assert code != 0
        if not meddle:
            assert f"{TAG} is published already" in errors
        assert server.files() == before
        assert server.is_whole(collected.key)

    def test_nor_is_it_added_to(
        self, server: HomeServer, collected: Desk, another: Callable[..., Desk]
    ) -> None:
        server.publish(another(APPIMAGE, RPM))
        before = server.files()
        code, errors = server.publish(collected)
        assert (code, f"{TAG} is published already" in errors) == (1, True)
        assert server.files() == before

    @pytest.mark.parametrize("kind", ["empty", "link", "file"])
    def test_nor_whatever_else_has_its_name(
        self, server: HomeServer, collected: Desk, kind: str
    ) -> None:
        server.folder.mkdir(parents=True)
        tag = server.folder / TAG
        if kind == "empty":
            tag.mkdir()
        elif kind == "link":
            tag.symlink_to(collected.release)
        else:
            tag.write_text("x")
        assert server.publish(collected)[0] != 0
        assert sorted(path.name for path in server.folder.iterdir()) == [".publish.lock", TAG]
        assert (tag.is_dir(), tag.is_symlink()) == (kind != "file", kind == "link")

    @pytest.mark.parametrize(
        "meddle",
        ["exit 255", CUT_PACKAGES, CUT_MANIFEST, CUT_BEFORE, FULL, DAMAGED, ADDED],
        ids=["no-connection", "packages", "manifest", "before", "full", "damaged", "added"],
    )
    def test_when_it_fails_nothing_public_has_changed(
        self,
        server: HomeServer,
        collected: Desk,
        another: Callable[..., Desk],
        meddle: str,
    ) -> None:
        server.publish(collected)
        before = server.files()
        # Longer than a pipe holds, so that sending it notices.
        new = another(version="99.0.0", note="x" * 3_000_000)
        code, _ = server.publish(new, meddle, "v99.0.0")
        assert code != 0
        left = {name: data for name, data in server.files().items() if not name.startswith(".")}
        assert left == before
        if meddle != "exit 255":  # with which it couldn't tidy up either
            assert server.files() == before
        assert server.publish(new, tag="v99.0.0") == (0, "")
        assert server.is_whole(collected.key)

    @pytest.mark.parametrize("meddle", [KILLED, CUT_AFTER])
    def test_an_attempt_that_broke_off_late_can_be_finished(
        self, server: HomeServer, collected: Desk, another: Callable[..., Desk], meddle: str
    ) -> None:
        server.publish(collected)
        before = server.files()
        new = another(version="99.0.0")
        assert server.publish(new, meddle, "v99.0.0")[0] != 0
        assert (server.folder / "v99.0.0").is_dir()
        assert server.is_whole(collected.key)
        if meddle == KILLED:
            assert server.files()["latest.json"] == before["latest.json"]
        assert server.publish(new, tag="v99.0.0") == (0, "")
        assert json.loads(server.files()["latest.json"])["version"] == "99.0.0"
        assert not any(name.startswith(".") for name in server.files())

    def test_only_its_own_leftovers_are_removed(self, server: HomeServer, collected: Desk) -> None:
        """A prerelease can be called what an attempt's folder once was."""
        others = {
            f"{TAG}.staging/a.rpm",
            f"{TAG}.old/a.rpm",
            f"{TAG}-beta.staging/a.rpm",
            f".staging-{TAG}-0123456789abcdef/a.rpm",
            ".latest.json.0123456789abcdef.tmp",
        }
        for name in others:
            (server.folder / name).parent.mkdir(parents=True, exist_ok=True)
            (server.folder / name).write_text("x")
        assert server.publish(collected, FULL)[0] != 0
        assert server.files().keys() == others
        assert server.publish(collected) == (0, "")
        assert others <= server.files().keys()

    def test_it_waits_for_its_turn(self, server: HomeServer, collected: Desk) -> None:
        server.folder.mkdir(parents=True)
        with (server.folder / ".publish.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            process = server.start(collected)
            deadline = time.monotonic() + 20
            while not list(server.folder.glob(".latest.json.*.tmp")):
                assert time.monotonic() < deadline
                time.sleep(0.02)
            time.sleep(0.5)
            assert process.poll() is None
            # What is there by now is hidden, and only its owner gets into it.
            assert all(path.name.startswith(".") for path in server.folder.iterdir())
            (staging,) = server.folder.glob(".staging-*")
            assert staging.stat().st_mode & 0o777 == 0o700
        _, errors = process.communicate(timeout=30)
        assert (process.returncode, errors) == (0, "")
        assert server.is_whole(collected.key)

    def test_of_several_at_once_one_gets_the_tag_and_all_of_it(
        self, server: HomeServer, another: Callable[..., Desk]
    ) -> None:
        desks = [another(note=f"build {number}") for number in range(4)]
        desks.append(another(APPIMAGE, RPM, note="build 0"))
        processes = [server.start(desk) for desk in desks]
        results = [process.communicate(timeout=60)[1] for process in processes]
        winners = [
            desk for desk, process in zip(desks, processes, strict=True) if not process.returncode
        ]
        assert len(winners) == 1, results
        assert sum(f"{TAG} is published already" in errors for errors in results) == 4
        assert server.files() == {
            name if name == "latest.json" else f"{TAG}/{name}": data
            for name, data in contents(winners[0].release).items()
        }

    def test_of_several_versions_at_once_each_arrives_whole(
        self, server: HomeServer, another: Callable[..., Desk], desk: Desk
    ) -> None:
        versions = ["98.0.0", "98.0.1", "98.0.2", "98.0.3"]
        desks = {version: another(version=version) for version in versions}
        processes = [server.start(desks[version], tag=f"v{version}") for version in versions]
        for process in processes:
            assert (process.communicate(timeout=60)[1], process.returncode) == ("", 0)
        files = server.files()
        for version in versions:
            for name, data in contents(desks[version].release).items():
                if name != "latest.json":
                    assert files.pop(f"v{version}/{name}") == data
        assert list(files) == ["latest.json"]
        assert server.is_whole(desk.key)

    @pytest.mark.parametrize("folder", ["releases", "/", "/releases", "/opt/../etc/x"])
    def test_the_folder_on_the_server_has_to_be_spelled_out(
        self, collected: Desk, folder: str
    ) -> None:
        result = collected.run(
            "publish_homelab.py", TAG, collected.release, "--remote-dir", folder, path=Path("/x")
        )
        assert result.returncode == 2
        assert "--remote-dir" in result.stderr
