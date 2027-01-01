"""Generate an Ed25519 key pair for SD-GEN016 OTA package signing.

The private key is stored OUTSIDE all git repositories (default:
~/.sdgen-keys/ota-ed25519.key) and must NEVER be committed or uploaded to a VPS.
Only the base64 public key and key_id are printed for OTA_ED25519_PUBLIC_KEYS.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat


def _restrict_windows_acl(path: Path) -> None:
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return
    user = os.environ.get("USERNAME", "")
    if not user:
        return
    subprocess.run(
        ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:(R,W)"],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate Ed25519 OTA signing key pair")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path.home() / ".sdgen-keys",
        help="Directory outside git repositories (default: ~/.sdgen-keys)",
    )
    parser.add_argument("--key-id", default="", help="Optional explicit key_id (auto-derived from SHA-256 if omitted)")
    parser.add_argument("--force", action="store_true", help="Overwrite existing key files")
    args = parser.parse_args()

    out_dir: Path = args.out_dir.expanduser().resolve()
    priv_path = out_dir / "ota-ed25519.key"
    pub_path = out_dir / "ota-ed25519.pub"

    if (priv_path.exists() or pub_path.exists()) and not args.force:
        print(f"ERROR: Key files already exist in {out_dir}. Use --force to overwrite.", file=sys.stderr)
        return 1

    out_dir.mkdir(parents=True, exist_ok=True)
    priv = Ed25519PrivateKey.generate()
    pub_raw = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    priv_b64 = base64.b64encode(
        priv.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    ).decode("ascii")
    pub_b64 = base64.b64encode(pub_raw).decode("ascii")
    key_id = args.key_id.strip() or ("ed25519-" + hashlib.sha256(pub_raw).hexdigest()[:12])

    priv_path.write_text(priv_b64 + "\n", encoding="utf-8")
    _restrict_windows_acl(priv_path)
    pub_path.write_text(pub_b64 + "\n", encoding="utf-8")

    print(f"PRIVATE_KEY_PATH={priv_path}")
    print(f"PUBLIC_KEY_PATH={pub_path}")
    print(f"KEY_ID={key_id}")
    print(f"OTA_ED25519_PUBLIC_KEY={pub_b64}")
    print(f"OTA_ED25519_PUBLIC_KEYS={json.dumps({key_id: pub_b64}, separators=(',', ':'))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
