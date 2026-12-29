"""Collects the packages of a release, with the `latest.json` that installed copies look for.

Fails rather than describe a release that the app would turn down. See README.md for how to run it.
"""

import argparse
import json
import re
import shutil
import sys
from collections.abc import Iterable
from pathlib import Path

from signatures import BadSignatureError, PublicKey, app_config

# Where GitHub has the packages of a published release, each under its tag. The app looks for the
# newest one's `latest.json` (`plugins.updater.endpoints` in tauri.conf.json), which leads here.
BASE_URL = "https://github.com/braden-dev/rs3-workbench/releases/download"

APPIMAGE, RPM, SETUP, MSI = ".AppImage", ".rpm", "-setup.exe", ".msi"
# What installs over what, by the names the updater looks under. An `.rpm` isn't here: the app
# leaves those to the system's package manager.
UPDATES = {
    "linux-x86_64": APPIMAGE,
    "windows-x86_64-nsis": SETUP,
    "windows-x86_64-msi": MSI,
}
# For a copy that finds nothing under its own installer's name. So it is only there when both
# are, or else the one kind would be installed over the other.
ANY_WINDOWS = "windows-x86_64"


def collect(
    tag: str,
    built: Path,
    release: Path,
    *,
    base_url: str = BASE_URL,
    notes: str | None = None,
    allow_partial: bool = False,
) -> None:
    check_base_url(base_url)
    version = app_config()["version"]
    if tag != f"v{version}":
        sys.exit(f"The tag is {tag}, but the app's version is {version}")
    # A build leaves other programs around, and packages of earlier versions stay.
    packages = [path for path in sorted(built.rglob("*")) if is_package(path.name, version)]
    platforms = platforms_of(packages)
    if missing := [name for name in (*UPDATES, ANY_WINDOWS) if name not in platforms]:
        if not allow_partial:
            sys.exit(f"There is no package of {version} for {', '.join(missing)}")
        if not platforms:
            sys.exit(f"Nothing in {built} is a package of {version} that a copy can update to")
    signatures = {path: signature_of(path) for path in platforms.values()}
    for path in packages:
        refuse_link(path)

    try:
        release.mkdir(parents=True)
    except FileExistsError:
        sys.exit(f"{release} is there already. Remove it, or choose another folder")
    try:
        key = PublicKey.of_the_app()
        for path in packages:
            copy = release / asset_name(path)
            shutil.copyfile(path, copy)
            if path in signatures:  # of the copy, since that is what will be published
                verify(key, copy, signatures[path], version)
        entries = {
            platform: {
                "url": url_of(base_url, tag, asset_name(path)),
                "signature": signatures[path],
            }
            for platform, path in platforms.items()
        }
        manifest = {"version": version, "notes": notes or f"Release {tag}", "platforms": entries}
        (release / "latest.json").write_text(json.dumps(manifest, indent=2) + "\n", "utf-8")
    except BaseException:
        shutil.rmtree(release)
        raise


def check_base_url(base_url: str) -> None:
    if not re.fullmatch(r"https://[^\s/?#]+(?:/[^\s/?#]+)*", base_url):
        sys.exit(f"The base URL has to be HTTPS and not end in a slash: {base_url}")


def is_package(name: str, version: str) -> bool:
    """Whether it's one of the app's own, by the name that Tauri gives it or `asset_name` does."""
    product = re.escape(app_config()["productName"]).replace(r"\ ", "[ -]")
    ending = "|".join(map(re.escape, (APPIMAGE, RPM, SETUP, MSI)))
    # That it's plain ASCII is what the server insists on, too.
    return bool(
        re.fullmatch(rf"{product}[_-]{re.escape(version)}[_-][A-Za-z0-9._-]*(?:{ending})", name)
    )


def platforms_of(packages: Iterable[Path]) -> dict[str, Path]:
    """Which copies update to which of these packages. An `.rpm` is for nobody."""
    packages = list(packages)
    platforms = {}
    for ending in (APPIMAGE, RPM, SETUP, MSI):
        found = [path for path in packages if path.name.endswith(ending)]
        if len(found) > 1:
            sys.exit(f"Expected one *{ending}, not {', '.join(path.name for path in found)}")
        for platform in (name for name, of in UPDATES.items() if of == ending and found):
            platforms[platform] = found[0]
    if "windows-x86_64-nsis" in platforms and "windows-x86_64-msi" in platforms:
        platforms[ANY_WINDOWS] = platforms["windows-x86_64-nsis"]
    return platforms


def asset_name(package: Path) -> str:
    """GitHub would put dots in place of the spaces, and the address has to be known here."""
    return package.name.replace(" ", "-")


def url_of(base_url: str, tag: str, name: str) -> str:
    return f"{base_url}/{tag}/{name}"


def signature_of(package: Path) -> str:
    file = package.with_name(f"{package.name}.sig")
    refuse_link(file)
    if not file.is_file():
        sys.exit(f"{package.name} isn't signed")
    return file.read_text("utf-8").strip()


def refuse_link(path: Path) -> None:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        sys.exit(f"{path} isn't a file of its own")


def verify(key: PublicKey, package: Path, signature: str, version: str) -> str:
    try:
        return key.verify(package, signature, version)
    except BadSignatureError as exc:
        sys.exit(f"{package.name} {exc}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("tag", help="such as v0.2.0, which has to be the app's version")
    parser.add_argument("built", type=Path, help="where the packages are, at any depth")
    parser.add_argument("release", type=Path, help="the folder to make")
    parser.add_argument("--base-url", default=BASE_URL, help="default: %(default)s")
    parser.add_argument("--notes", help='default: "Release TAG"')
    parser.add_argument(
        "--allow-partial",
        action="store_true",
        help="leave out the systems there is no package for, instead of failing",
    )
    collect(**vars(parser.parse_args()))


if __name__ == "__main__":
    main()
