"""Puts a release that `collect_release.py` made on the server that hands it out.

Installed copies hear of it last: `latest.json` is replaced once everything it names is in place.
What is published under a tag stays as it is, because it may be cached anywhere. Needs `ssh` to a
Linux server. See README.md for how to run it.
"""

import argparse
import contextlib
import hashlib
import json
import re
import secrets
import shlex
import subprocess
import sys
import tarfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from collect_release import (
    BASE_URL,
    RPM,
    check_base_url,
    is_package,
    platforms_of,
    refuse_link,
    url_of,
    verify,
)
from signatures import PublicKey

MANIFEST = "latest.json"
# What the server is willing to hand out; see `api/routes/releases.py`.
TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?")
LOCK_TIMEOUT_S = 120


@dataclass(frozen=True)
class Release:
    tag: str
    manifest: bytes
    # The packages, each with the SHA-256 of what was found to be in order.
    digests: dict[Path, str]


def validate(tag: str, folder: Path, base_url: str = BASE_URL) -> Release:
    """Everything that can be found wrong with it before anything is sent."""
    check_base_url(base_url)
    if not TAG.fullmatch(tag):
        sys.exit(f"{tag} isn't a tag such as v1.2.3")
    version = tag.removeprefix("v")
    refuse_link(folder / MANIFEST)
    try:
        manifest = (folder / MANIFEST).read_bytes()
        described = json.loads(manifest)
    except (OSError, ValueError) as exc:
        sys.exit(f"Can't read {folder / MANIFEST}: {exc}")
    if not isinstance(described, dict) or described.get("version") != version:
        sys.exit(f"{MANIFEST} isn't of version {version}")
    entries = described.get("platforms")
    if not isinstance(entries, dict) or not entries:
        sys.exit(f"{MANIFEST} has no platforms")

    packages = [path for path in sorted(folder.iterdir()) if path.name != MANIFEST]
    for path in packages:
        refuse_link(path)
        if " " in path.name or not is_package(path.name, version):
            sys.exit(f"{path} isn't a package of {version}. Only those can be published")
    # The manifest has to say of these packages exactly what `collect_release.py` would.
    platforms = platforms_of(packages)
    if missing := sorted(entries.keys() - platforms.keys()):
        sys.exit(f"{MANIFEST} has {', '.join(missing)}, for which there is no package here")
    if unnamed := sorted(platforms.keys() - entries.keys()):
        sys.exit(f"{MANIFEST} doesn't have {', '.join(unnamed)}, for which there is a package")
    key, digests = PublicKey.of_the_app(), {}
    for platform, path in platforms.items():
        entry, url = entries[platform], url_of(base_url, tag, path.name)
        if not isinstance(entry, dict) or not isinstance(entry.get("signature"), str):
            sys.exit(f"{platform} needs a url and a signature")
        if entry.get("url") != url:
            sys.exit(f"The package for {platform} has to be at {url}, not {entry.get('url')}")
        digest = verify(key, path, entry["signature"], version)
        if digests.setdefault(path, digest) != digest:
            sys.exit(f"{path} is being changed")
    for path in packages:
        if path.name.endswith(RPM):  # the one kind that nothing updates to and nobody signs
            with path.open("rb") as file:
                digests[path] = hashlib.file_digest(file, "sha256").hexdigest()
    return Release(tag, manifest, digests)


@dataclass(frozen=True)
class Server:
    host: str
    folder: str

    def publish(self, release: Release) -> None:
        # Of this attempt alone, and hidden: a dot is what no public address may begin with.
        attempt = secrets.token_hex(8)
        root = shlex.quote(self.folder)
        staging = shlex.quote(f"{self.folder}/.staging-{release.tag}-{attempt}")
        manifest = shlex.quote(f"{self.folder}/.{MANIFEST}.{attempt}.tmp")
        is_published = False
        try:
            self._send(
                list(release.digests),
                f"mkdir -p {root} && chmod 755 {root} && mkdir -m 700 {staging}"
                f" && tar -xof - -C {staging}",
            )
            self._run(f"cat > {manifest}", release.manifest)
            self._run(self._promotion(release, staging, manifest))
            is_published = True
        finally:
            if not is_published:
                # After whoever has the lock. If the connection broke, that can be this attempt.
                self._ssh(f"[ -d {root} ] || exit 0\n{self._lock()}\nrm -rf {staging} {manifest}")

    def _promotion(self, release: Release, staging: str, manifest: str) -> str:
        """All of it in one go and under one lock: check, put in place, and announce."""
        tag = shlex.quote(f"{self.folder}/{release.tag}")
        latest = shlex.quote(f"{self.folder}/{MANIFEST}")
        digests = {path.name: digest for path, digest in sorted(release.digests.items())}
        names = " ".join(map(shlex.quote, digests))
        files = shlex.quote("\n".join(f"f {name}" for name in sorted(digests)))
        sums = shlex.quote("\n".join(f"{digest}  {name}" for name, digest in digests.items()))
        manifest_sum = shlex.quote(f"{hashlib.sha256(release.manifest).hexdigest()}  -")
        return f"""
umask 022
stop() {{ echo "$1" >&2; exit 1; }}
# Whether a folder holds these very files and nothing else.
is_release() {{
    [ -d "$1" ] && [ ! -L "$1" ] || return 1
    [ "$(cd "$1" && find . -mindepth 1 -printf '%y %P\\n' | LC_ALL=C sort)" = {files} ] || return 1
    [ "$(cd "$1" && sha256sum -- {names})" = {sums} ]
}}
{self._lock()}
is_release {staging} || stop 'The packages that arrived are not the ones that were sent'
[ "$(sha256sum < {manifest})" = {manifest_sum} ] || stop '{MANIFEST} did not arrive whole'
chmod 644 {staging}/* {manifest}
if [ -e {tag} ] || [ -L {tag} ]; then
    # Never changed, not even by adding to it. But an attempt that got this far can be finished.
    is_release {tag} ||
        stop '{release.tag} is published already, with other packages. Raise the version'
    rm -rf {staging}
else
    chmod 755 {staging}
    mv -T {staging} {tag}
fi
mv -fT {manifest} {latest}
"""

    def _lock(self) -> str:
        """Held until the shell that runs this ends, however it does."""
        lock = shlex.quote(f"{self.folder}/.publish.lock")
        return (
            f"exec 9>> {lock}\n"
            f"flock -w {LOCK_TIMEOUT_S} 9 || {{ echo 'Another release is being published' >&2;"
            " exit 1; }"
        )

    def _run(self, script: str, data: bytes = b"") -> None:
        self._check(self._ssh(script, data))

    def _ssh(self, script: str, data: bytes = b"") -> int:
        return subprocess.run(self._command(script), input=data).returncode

    def _send(self, packages: list[Path], script: str) -> None:
        """As one stream, so that nothing here has to hold a package in memory."""
        with subprocess.Popen(self._command(script), stdin=subprocess.PIPE) as process:
            assert process.stdin
            try:
                with tarfile.open(fileobj=process.stdin, mode="w|") as archive:
                    for path in packages:
                        entry = tarfile.TarInfo(path.name)
                        entry.size, entry.mtime = path.stat().st_size, int(path.stat().st_mtime)
                        with path.open("rb") as content:
                            archive.addfile(entry, content)
                process.stdin.close()
            except BrokenPipeError:
                # It has said why, and its exit code tells. What it didn't take is still waiting.
                with contextlib.suppress(BrokenPipeError):
                    process.stdin.close()
        self._check(process.returncode)

    def _command(self, script: str) -> list[str]:
        # Through `sh`, whatever shell the account has.
        return ["ssh", "--", self.host, f"sh -euc {shlex.quote(script)}"]

    def _check(self, exit_code: int) -> None:
        if exit_code == 255:  # of `ssh` itself
            sys.exit(f"No connection to {self.host}, or it broke. It is safe to try again")
        if exit_code:
            sys.exit(f"That failed on {self.host}. What was published there is unchanged")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("tag", help="such as v0.2.0")
    parser.add_argument("release", type=Path, help="the folder with latest.json and the packages")
    parser.add_argument("--host", default="rs3", help="as ssh knows it (default: %(default)s)")
    parser.add_argument(
        "--remote-dir",
        default="/opt/rs3-workbench/releases",
        help="what the server has as RS3WB_RELEASES_DIR (default: %(default)s)",
    )
    parser.add_argument(
        "--base-url", default=BASE_URL, help="as it was collected for (default: %(default)s)"
    )
    parser.add_argument("--check", action="store_true", help="only look for problems with it")
    args = parser.parse_args()
    folder = PurePosixPath(args.remote_dir)
    if not folder.is_absolute() or ".." in folder.parts or len(folder.parts) < 3:
        parser.error("--remote-dir has to be a whole path, at least two folders deep")
    release = validate(args.tag, args.release, args.base_url)
    if args.check:
        print(f"{args.tag} can be published")
        return
    Server(args.host, str(folder)).publish(release)
    print(f"Published {args.tag} to {args.host}:{folder}")


if __name__ == "__main__":
    main()
