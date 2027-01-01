"""Sign an SD-GEN016 OTA package (Server ZIP or Web-OTA ZIP) with the offline Ed25519 private key.

When --channel, --version-name and --version-code are provided, signs a canonical JSON manifest
bound to channel, version, SHA-256, file_size, and key_id (recommended).
Without those flags, preserves legacy raw-bytes signing mode for backward compatibility.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


def _compute_key_id(pub_raw: bytes) -> str:
    return "ed25519-" + hashlib.sha256(pub_raw).hexdigest()[:12]


def main() -> int:
    parser = argparse.ArgumentParser(description="Sign SD-GEN016 OTA ZIP archive with Ed25519")
    parser.add_argument("zip_path", type=Path, help="Path to release ZIP file")
    parser.add_argument(
        "--key",
        type=Path,
        default=Path.home() / ".sdgen-keys" / "ota-ed25519.key",
        help="Path to base64 Ed25519 private key (default: ~/.sdgen-keys/ota-ed25519.key)",
    )
    parser.add_argument("--channel", choices=["server", "web", "android"], default="", help="Enable canonical manifest signing")
    parser.add_argument("--version-name", default="", help="Package versionName (required for manifest mode)")
    parser.add_argument("--version-code", type=int, default=0, help="Package versionCode/webBuild (required for manifest mode)")
    parser.add_argument("--min-native", type=int, default=0, help="min_native_version_code (for web channel)")
    parser.add_argument("--key-id", default="", help="Explicit key_id (auto-derived from public key if omitted)")
    parser.add_argument("--published-at", default="", help="Optional ISO-8601 UTC timestamp")
    parser.add_argument("--manifest-out", type=Path, default=None, help="Optional file path to write signed manifest JSON")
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
    file_size = len(payload)

    priv_b64 = key_path.read_text(encoding="utf-8").strip()
    priv_bytes = base64.b64decode(priv_b64, validate=True)
    priv_key = Ed25519PrivateKey.from_private_bytes(priv_bytes)
    pub_raw = priv_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    key_id = args.key_id.strip() or _compute_key_id(pub_raw)

    print(f"file={zip_path.name}")
    print(f"sha256={sha256_hex}")
    print(f"file_size={file_size}")
    print(f"key_id={key_id}")

    if args.channel:
        if not args.version_name.strip() or args.version_code < 1:
            print("ERROR: --version-name and --version-code (>= 1) are required with --channel.", file=sys.stderr)
            return 1
        manifest: dict = {
            "schema_version": 1,
            "channel": args.channel,
            "version_name": args.version_name.strip(),
            "version_code": int(args.version_code),
            "sha256": sha256_hex,
            "file_size": file_size,
            "key_id": key_id,
        }
        if args.channel == "web":
            manifest["min_native_version_code"] = int(args.min_native)
        if args.published_at.strip():
            manifest["published_at"] = args.published_at.strip()

        canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        sig_b64 = base64.b64encode(priv_key.sign(canonical.encode("utf-8"))).decode("ascii")
        print(f"signed_manifest={canonical}")
        print(f"signature_ed25519={sig_b64}")

        if args.manifest_out:
            args.manifest_out.write_text(canonical, encoding="utf-8")
    else:
        sig_b64 = base64.b64encode(priv_key.sign(payload)).decode("ascii")
        print(f"signature_ed25519={sig_b64}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
