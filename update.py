#!/usr/bin/env python3
"""
Легкий CLI-оновлювач SD-GEN016 для Shared Hosting / Standalone серверів.
Використання:
  python update.py sd-gen016-v6.1.0-install.zip
  python update.py --from-ota
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OTA_LATEST_URL = "https://sdgen.pp.ua/ota/api/server/latest"

ALLOWED_PREFIXES = ("backend/app/", "backend/alembic/", "frontend/", "docs/")
ALLOWED_EXACT = {
    "backend/requirements.txt",
    "alembic.ini",
    "Dockerfile",
    "docker-compose.yml",
    ".dockerignore",
    ".env.example",
    "docker/nginx.conf",
    "version.json",
    "LICENSE",
    "update.py",
}
FORBIDDEN_TOP = {"data", "uploads", "backups", ".venv", "venv", "env", ".git", "__pycache__"}


def _detect_python() -> str:
    for cand in (
        ROOT / ".venv" / "bin" / "python",
        ROOT / ".venv" / "Scripts" / "python.exe",
    ):
        if cand.is_file():
            return str(cand)
    return sys.executable


def _is_allowed(rel: str) -> bool:
    norm = rel.strip().lstrip("/")
    if not norm or ".." in norm.split("/"):
        return False
    parts = norm.split("/")
    if parts[0] in FORBIDDEN_TOP or any(p in {"__pycache__", ".git"} for p in parts[:-1]):
        return False
    if parts[-1] in {".env", ".ota.env", "instance.config.json"}:
        return False
    return norm in ALLOWED_EXACT or any(norm.startswith(p) for p in ALLOWED_PREFIXES)


def _strip_prefix(names: list[str]) -> str:
    first = {n.split("/")[0] for n in names if "/" in n and not n.startswith("/")}
    if len(first) == 1:
        cand = next(iter(first))
        if cand not in {"backend", "frontend", "docker", "docs"}:
            return f"{cand}/"
    return ""


def apply_zip(zip_bytes: bytes, expected_sha256: str | None = None) -> None:
    if expected_sha256:
        actual = hashlib.sha256(zip_bytes).hexdigest().lower()
        if actual != expected_sha256.strip().lower():
            raise SystemExit(f"[ERROR] Помилка SHA-256: очікувалось {expected_sha256}, отримано {actual}")

    req_path = ROOT / "backend" / "requirements.txt"
    old_req_sha = hashlib.sha256(req_path.read_bytes()).hexdigest() if req_path.is_file() else ""

    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        raw_names = [i.filename.replace("\\", "/") for i in infos]
        for rn in raw_names:
            if rn.startswith("/") or ".." in rn.split("/"):
                raise SystemExit(f"[ERROR] Небезпечний шлях в архіві: {rn}")

        prefix = _strip_prefix(raw_names)
        mapped = []
        rel_set = set()
        for info, rn in zip(infos, raw_names):
            rel = rn[len(prefix):] if prefix and rn.startswith(prefix) else rn
            rel = rel.lstrip("/")
            rel_set.add(rel)
            if _is_allowed(rel):
                mapped.append((info, rel))

        if "backend/app/main.py" not in rel_set or "version.json" not in rel_set:
            raise SystemExit("[ERROR] Архів не схожий на пакет SD-GEN016.")

        # Pre-update backup of data/
        data_dir = ROOT / "data"
        if data_dir.is_dir():
            backups_dir = ROOT / "backups"
            backups_dir.mkdir(parents=True, exist_ok=True)
            ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            bpath = backups_dir / f"pre_update_{ts}.zip"
            with zipfile.ZipFile(bpath, "w", compression=zipfile.ZIP_DEFLATED) as bf:
                for f in sorted(data_dir.rglob("*")):
                    if f.is_file():
                        bf.write(f, arcname=f"data/{f.relative_to(data_dir).as_posix()}")
            print(f"[OK] Бекап data/ збережено: {bpath.name}")

        for info, rel in mapped:
            target = (ROOT / rel).resolve()
            if not str(target).startswith(str(ROOT.resolve())):
                raise SystemExit(f"[ERROR] Небезпечний шлях: {rel}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(info.filename))
        print(f"[OK] Оновлено файлів коду: {len(mapped)}")

    py = _detect_python()
    new_req_sha = hashlib.sha256(req_path.read_bytes()).hexdigest() if req_path.is_file() else ""
    if new_req_sha and new_req_sha != old_req_sha:
        print("[..] Оновлення Python-залежностей...")
        subprocess.run([py, "-m", "pip", "install", "-r", str(req_path)], cwd=str(ROOT), check=True)

    print("[..] Застосування міграцій Alembic...")
    subprocess.run([py, "-m", "alembic", "upgrade", "head"], cwd=str(ROOT), check=True)

    if (ROOT / "tmp").is_dir() or (ROOT / "passenger_wsgi.py").is_file() or os.environ.get("PASSENGER_APP_ENV"):
        (ROOT / "tmp").mkdir(parents=True, exist_ok=True)
        (ROOT / "tmp" / "restart.txt").touch()
        print("[OK] Оновлено tmp/restart.txt (Passenger перезапустить застосунок автоматично).")
    else:
        print("[OK] Оновлення завершено! Перезапустіть процес uvicorn/сервіс.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Оновлення SD-GEN016 із серверного ZIP-пакету")
    parser.add_argument("zip_path", nargs="?", help="Шлях до sd-gen016-v*-install.zip")
    parser.add_argument("--from-ota", action="store_true", help="Автоматично завантажити останній пакет з OTA")
    parser.add_argument("--ota-url", default=OTA_LATEST_URL, help="URL метаданих OTA")
    args = parser.parse_args()

    if args.from_ota:
        print(f"[..] Перевірка OTA: {args.ota_url}")
        with urllib.request.urlopen(args.ota_url, timeout=15) as r:
            meta = json.loads(r.read().decode("utf-8"))
        dl_url = meta.get("download_url")
        if not dl_url:
            raise SystemExit("[ERROR] На OTA не знайдено активний серверний пакет.")
        print(f"[..] Завантаження v{meta.get('version_name')} ({dl_url})...")
        with urllib.request.urlopen(dl_url, timeout=60) as r:
            data = r.read()
        apply_zip(data, expected_sha256=meta.get("sha256"))
        return

    if not args.zip_path:
        parser.print_help()
        raise SystemExit(1)

    zpath = Path(args.zip_path)
    if not zpath.is_file():
        raise SystemExit(f"[ERROR] Файл не знайдено: {zpath}")
    sha_file = Path(f"{zpath}.sha256")
    expected_sha = None
    if sha_file.is_file():
        expected_sha = sha_file.read_text(encoding="utf-8").strip().split()[0]
    apply_zip(zpath.read_bytes(), expected_sha256=expected_sha)


if __name__ == "__main__":
    main()
