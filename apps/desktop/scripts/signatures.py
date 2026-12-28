"""Checks the signature of a package like an installed copy of the app does before it updates.

The format is Minisign's: https://jedisct1.github.io/minisign/#signature-format
"""

import base64
import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
except ModuleNotFoundError:
    sys.exit(
        "This needs the `cryptography` package. From the top of the repository, run it with\n"
        f"    uv run --project apps/api python {' '.join(sys.argv)}"
    )

TAURI_CONFIG = Path(__file__).resolve().parents[1] / "src-tauri" / "tauri.conf.json"

COMMENT = "trusted comment: "
CHUNK = 1 << 20


class BadSignatureError(Exception):
    """Why an installed copy would turn the package down."""


@dataclass(frozen=True)
class PublicKey:
    key_id: bytes
    key: Ed25519PublicKey

    @classmethod
    def of_the_app(cls) -> "PublicKey":
        """The one that every copy is built with."""
        text = app_config()["plugins"]["updater"]["pubkey"]
        data = base64.b64decode(base64.b64decode(text).decode("utf-8").split("\n")[1])
        if len(data) != 42 or data[:2] != b"Ed":
            sys.exit(f"The public key in {TAURI_CONFIG} isn't one of Minisign's")
        return cls(data[2:10], Ed25519PublicKey.from_public_bytes(data[10:]))

    def verify(self, package: Path, signature: str, version: str) -> str:
        """The SHA-256 of the very bytes that this is a signature of, made for this version."""
        try:
            _, signed, comment, whole = (
                base64.b64decode(signature, validate=True).decode("utf-8").split("\n")[:4]
            )
            data, over_all = (base64.b64decode(line, validate=True) for line in (signed, whole))
        except ValueError as exc:
            raise BadSignatureError("has a signature that can't be read") from exc
        algorithm, key_id, over_package = data[:2], data[2:10], data[10:]
        if algorithm not in (b"ED", b"Ed") or not comment.startswith(COMMENT):
            raise BadSignatureError("has a signature that can't be read")
        if key_id != self.key_id:
            raise BadSignatureError("wasn't signed with the key that the app knows")

        sha256, blake2b = hashlib.sha256(), hashlib.blake2b()
        contents = bytearray()
        with package.open("rb") as file:
            while chunk := file.read(CHUNK):
                sha256.update(chunk)
                if algorithm == b"ED":
                    blake2b.update(chunk)
                else:  # the old kind, of the file itself instead of its hash
                    contents += chunk
        message = blake2b.digest() if algorithm == b"ED" else bytes(contents)
        comment = comment.removeprefix(COMMENT)
        try:
            self.key.verify(over_package, message)
        except InvalidSignature as exc:
            raise BadSignatureError("isn't what was signed") from exc
        try:
            self.key.verify(over_all, over_package + comment.encode("utf-8"))
        except InvalidSignature as exc:
            raise BadSignatureError("has a signature whose comment was changed") from exc
        # Only now is there any reason to believe it. The app takes a package only as the version
        # that it was signed as, or an old one could be passed off as new.
        versions = [field for field in comment.split("\t") if field.startswith("version:")]
        if versions != [f"version:{version}"]:
            raise BadSignatureError(f"wasn't signed as version {version}")
        return sha256.hexdigest()


def app_config() -> dict[str, Any]:
    return json.loads(TAURI_CONFIG.read_text("utf-8"))
