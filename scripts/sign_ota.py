"""Sign an SD-GEN016 server OTA ZIP archive with the offline Ed25519 private key."""

from __future__ import annotations

import argparse
import base64
import hashlib
import sys
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def main() -> int:
    parser = argparse.ArgumentParser(description="Sign SD-GEN016 OTA ZIP archive with Ed25519")
    parser.add_argument("zip_path", type=Path, help="Path to server release ZIP file")
    parser.add_argument(
        "--key",
        type=Path,
        default=Path.home() / ".sdgen-keys" / "ota-ed25519.key",
        help="Path to base64 Ed25519 private key (default: ~/.sdgen-keys/ota-ed25519.key)",
    )
    args = parser.parse_args()

    zip_path: Path = args.zip_path.expanduser().resolve()
    key_path: Path = args.key.expanduser().resolve()

    if not zip_path.is_file():
        print(f"ERROR: ZIP file not found: {zip_path}", file=sys.stderr)
        return 1
    if not key_path.is_file():
        print(f"ERROR: Private key not found: {key_path}", file=sys.stderr)
        return 1

    payload = zip_path.read_bytes()
    sha256_hex = hashlib.sha256(payload).hexdigest().lower()

    priv_b64 = key_path.read_text(encoding="utf-8").strip()
    priv_bytes = base64.b64decode(priv_b64, validate=True)
    priv_key = Ed25519PrivateKey.from_private_bytes(priv_bytes)
    sig_b64 = base64.b64encode(priv_key.sign(payload)).decode("ascii")

    print(f"file={zip_path.name}")
    print(f"sha256={sha256_hex}")
    print(f"signature_ed25519={sig_b64}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
