#!/usr/bin/env python3
"""
Build a lean, clean, Zero-.env ready-to-install server/hosting distribution ZIP archive
(`dist/sd-gen016-v<version>-install.zip`) plus SHA-256 checksum file (`*.sha256`).

Uses a strict ALLOWLIST containing ONLY the files required to install and run SD-GEN016
on Shared Hosting (Python/ASGI/Uvicorn) or VPS (Docker Compose) — strictly excluding
Android/Capacitor, OTA server, dev/release scripts, tests, AI agent instructions,
CI/git metadata, secrets, local DBs, and build caches.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parent.parent

# Directories whose runtime files are included recursively
ALLOWED_DIR_PREFIXES = (
    "backend/app/",
    "backend/alembic/",
    "frontend/",
)

# Exact top-level and config files needed for Shared Hosting / VPS Docker deployment
ALLOWED_EXACT_FILES = {
    "backend/requirements.txt",
    "alembic.ini",
    "Dockerfile",
    "docker-compose.yml",
    ".dockerignore",
    ".env.example",
    "docker/nginx.conf",
    "docker/ssl/.gitkeep",
    "docker/ssl-fallback/.gitkeep",
    "docker/firebase/.gitkeep",
    "uploads/.gitkeep",
    "backups/.gitkeep",
    "version.json",
    "LICENSE",
    "update.py",
    "docs/DEPLOYMENT_VPS.md",
    "docs/USER_AND_ADMIN_MANUAL.md",
}

# Defensive exclusions even inside allowed directories
EXCLUDED_DIR_PARTS = {
    "__pycache__",
    ".pytest_cache",
    ".git",
    "node_modules",
    "tests",
}

EXCLUDED_FILENAMES = {
    ".env",
    ".ota.env",
    "local.properties",
    "keystore.properties",
    "google-services.json",
    "firebase-service-account.json",
    "Thumbs.db",
    ".DS_Store",
}

EXCLUDED_SUFFIXES = (
    ".pyc",
    ".pyo",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".apk",
    ".jks",
    ".keystore",
    ".pem",
    ".key",
    ".log",
)


def should_include(rel_posix: str) -> bool:
    """Return True strictly if `rel_posix` belongs to the minimal server/hosting allowlist."""
    rel_posix = rel_posix.lstrip("/")
    if not rel_posix:
        return False

    parts = rel_posix.split("/")
    name = parts[-1]

    # Always reject forbidden dirs, secrets, caches, or artifacts
    if any(part in EXCLUDED_DIR_PARTS for part in parts[:-1]):
        return False
    if name in EXCLUDED_FILENAMES or name.startswith("local_") or name.startswith("deploy_local."):
        return False
    if "firebase-adminsdk" in name.lower() and name.endswith(".json"):
        return False
    if name.lower().endswith(EXCLUDED_SUFFIXES):
        return False

    if rel_posix in ALLOWED_EXACT_FILES:
        return True

    return any(rel_posix.startswith(prefix) for prefix in ALLOWED_DIR_PREFIXES)


def build_zip() -> Path:
    version_data = json.loads((ROOT / "version.json").read_text(encoding="utf-8"))
    version_name = version_data["versionName"]

    dist_dir = ROOT / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    zip_path = dist_dir / f"sd-gen016-v{version_name}-install.zip"
    sha_path = dist_dir / f"sd-gen016-v{version_name}-install.zip.sha256"

    root_folder = f"sd-gen016-v{version_name}"
    file_count = 0

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in sorted(ROOT.rglob("*")):
            if not path.is_file():
                continue
            rel_posix = path.relative_to(ROOT).as_posix()
            if not should_include(rel_posix):
                continue
            zf.write(path, arcname=f"{root_folder}/{rel_posix}")
            file_count += 1

    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    sha_path.write_text(f"{digest}  {zip_path.name}\n", encoding="utf-8")
    print(f"Built {zip_path.relative_to(ROOT)} ({file_count} files, {zip_path.stat().st_size} bytes)")
    print(f"SHA-256: {digest}")
    return zip_path


if __name__ == "__main__":
    build_zip()
