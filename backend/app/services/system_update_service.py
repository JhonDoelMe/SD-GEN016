# -*- coding: utf-8 -*-
"""
Сервіс самооновлення системи SD-GEN016 для інсталяцій Shared Hosting / Standalone.
Автоматично визначає середовище (Docker vs Shared Hosting), перевіряє оновлення на OTA,
створює pre-update бекап data/, оновлює виключно код за суворим білим списком,
доставляє залежності (за потреби) та виконує міграції Alembic.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import httpx

logger = logging.getLogger("sd_gen016.system_update")

DEFAULT_OTA_SERVER_LATEST_URL = "https://sdgen.pp.ua/ota/api/server/latest"

# Суворий білий список файлів/директорій, дозволених до оновлення (ніколи не чіпає data/, uploads/, backups/, .venv/, .env)
UPDATE_ALLOWED_PREFIXES = (
    "backend/app/",
    "backend/alembic/",
    "frontend/",
    "docs/",
)

UPDATE_ALLOWED_EXACT_FILES = {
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

MAX_ZIP_FILES = 10_000
MAX_ZIP_UNCOMPRESSED_BYTES = 150 * 1024 * 1024  # 150 MB


def get_project_root() -> Path:
    return Path(__file__).resolve().parents[3]


def read_current_version(root: Optional[Path] = None) -> Tuple[str, int]:
    base = root or get_project_root()
    vfile = base / "version.json"
    if vfile.is_file():
        try:
            data = json.loads(vfile.read_text(encoding="utf-8"))
            return str(data.get("versionName") or "0.0.0"), int(data.get("versionCode") or 0)
        except Exception:
            pass
    # Fallback: read FastAPI app version from backend/app/main.py if version.json is absent
    main_py = base / "backend" / "app" / "main.py"
    if main_py.is_file():
        try:
            txt = main_py.read_text(encoding="utf-8", errors="ignore")
            m = re.search(r'version\s*=\s*["\'](\d+\.\d+\.\d+)["\']', txt)
            if m:
                return m.group(1), 0
        except Exception:
            pass
    return "0.0.0", 0


def _is_running_in_docker() -> bool:
    if Path("/.dockerenv").exists():
        return True
    if os.environ.get("container"):
        return True
    cgroup = Path("/proc/1/cgroup")
    if cgroup.is_file():
        try:
            txt = cgroup.read_text(encoding="utf-8", errors="ignore").lower()
            if "docker" in txt or "kubepods" in txt or "containerd" in txt:
                return True
        except Exception:
            pass
    return False


def detect_deployment_mode(root: Optional[Path] = None) -> Dict[str, Any]:
    """Визначає режим розгортання: docker (VPS, read-only код) або shared_hosting (доступний для автооновлення)."""
    base = root or get_project_root()
    in_docker = _is_running_in_docker()
    main_py = base / "backend" / "app" / "main.py"
    index_html = base / "frontend" / "index.html"
    code_writable = (
        os.access(base, os.W_OK)
        and (not main_py.exists() or os.access(main_py, os.W_OK))
        and (not index_html.exists() or os.access(index_html, os.W_OK))
    )
    is_passenger = bool(
        os.environ.get("PASSENGER_APP_ENV")
        or (base / "passenger_wsgi.py").is_file()
        or (base / "tmp").is_dir()
    )
    ver_name, ver_code = read_current_version(base)
    can_self_update = (not in_docker) and code_writable

    return {
        "mode": "docker" if in_docker else ("shared_hosting" if code_writable else "readonly"),
        "can_self_update": can_self_update,
        "in_docker": in_docker,
        "code_writable": code_writable,
        "is_passenger": is_passenger,
        "current_version": ver_name,
        "current_build": ver_code,
        "ota_server_api": DEFAULT_OTA_SERVER_LATEST_URL,
    }


def _parse_semver(ver: str) -> Tuple[int, int, int]:
    parts = []
    for p in str(ver or "0.0.0").strip().lstrip("v").split(".")[:3]:
        try:
            parts.append(int(p))
        except ValueError:
            parts.append(0)
    while len(parts) < 3:
        parts.append(0)
    return (parts[0], parts[1], parts[2])


async def check_ota_server_update(
    root: Optional[Path] = None,
    ota_api_url: str = DEFAULT_OTA_SERVER_LATEST_URL,
    timeout: float = 10.0,
) -> Dict[str, Any]:
    """Перевіряє наявність новішого серверного пакету на OTA-сервері."""
    cur_ver, cur_build = read_current_version(root)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        resp = await client.get(ota_api_url, headers={"Accept": "application/json"})
        resp.raise_for_status()
        data = resp.json()

    has_pkg = bool(data.get("has_server_package"))
    latest_ver = str(data.get("version_name") or cur_ver)
    latest_build = int(data.get("version_code") or 0)
    update_available = False
    if has_pkg:
        if cur_build > 0:
            if latest_build > cur_build or _parse_semver(latest_ver) > _parse_semver(cur_ver):
                update_available = True
        elif _parse_semver(latest_ver) > _parse_semver(cur_ver):
            update_available = True

    return {
        "has_server_package": has_pkg,
        "update_available": update_available,
        "current_version": cur_ver,
        "current_build": cur_build,
        "latest_version": latest_ver,
        "latest_build": latest_build,
        "file_name": data.get("file_name"),
        "signature_ed25519": data.get("signature_ed25519") or data.get("ed25519_signature"),
        "file_size": data.get("file_size"),
        "sha256": data.get("sha256"),
        "changelog": data.get("changelog") or "",
        "published_at": data.get("published_at"),
        "download_url": data.get("download_url"),
    }


def is_allowed_update_path(rel_posix: str) -> bool:
    norm = rel_posix.strip().lstrip("/")
    if not norm or ".." in norm.split("/"):
        return False
    # Never overwrite runtime data, uploads, backups, envs, venvs, caches
    forbidden_top = {"data", "uploads", "backups", ".venv", "venv", "env", ".git", "__pycache__"}
    parts = norm.split("/")
    if parts[0] in forbidden_top or any(p in {"__pycache__", ".git"} for p in parts[:-1]):
        return False
    if parts[-1] in {".env", ".ota.env", "instance.config.json"}:
        return False
    if norm in UPDATE_ALLOWED_EXACT_FILES:
        return True
    return any(norm.startswith(prefix) for prefix in UPDATE_ALLOWED_PREFIXES)


def _strip_common_root_prefix(names: list[str]) -> str:
    """Визначає спільну кореневу папку всередині ZIP (напр. `sd-gen016-v6.1.0/`)."""
    first_segments = {n.split("/")[0] for n in names if "/" in n and not n.startswith("/")}
    if len(first_segments) == 1:
        candidate = next(iter(first_segments))
        if candidate not in {"backend", "frontend", "docker", "docs"}:
            return f"{candidate}/"
    return ""


def _create_pre_update_backup(root: Path) -> Optional[str]:
    data_dir = root / "data"
    if not data_dir.is_dir():
        return None
    backups_dir = root / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    bname = f"pre_update_{ts}.zip"
    bpath = backups_dir / bname
    with zipfile.ZipFile(bpath, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(data_dir.rglob("*")):
            if f.is_file():
                zf.write(f, arcname=f"data/{f.relative_to(data_dir).as_posix()}")
    return bname


def verify_ota_ed25519_signature(
    payload_bytes: bytes,
    signature_b64: Optional[str],
    public_key_b64: Optional[str],
) -> None:
    """Verify detached Ed25519 signature (base64) over OTA package bytes."""
    import base64
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    pub_raw = (public_key_b64 or "").strip()
    if not pub_raw:
        raise ValueError("Публічний ключ Ed25519 для перевірки OTA-пакета не налаштовано (OTA_ED25519_PUBLIC_KEY).")
    sig_raw = (signature_b64 or "").strip()
    if not sig_raw:
        raise ValueError("OTA-пакет не містить обов'язкового підпису Ed25519 (signature_ed25519).")
    try:
        pub_bytes = base64.b64decode(pub_raw, validate=True)
        sig_bytes = base64.b64decode(sig_raw, validate=True)
        pub_key = Ed25519PublicKey.from_public_bytes(pub_bytes)
        pub_key.verify(sig_bytes, payload_bytes)
    except (ValueError, InvalidSignature) as exc:
        raise ValueError("Недійсний криптографічний підпис Ed25519 OTA-пакета!") from exc


def sign_ota_ed25519_bytes(payload_bytes: bytes, private_key_b64: str) -> str:
    """Create a detached base64 Ed25519 signature for an OTA package (offline release helper)."""
    import base64
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    priv_bytes = base64.b64decode((private_key_b64 or "").strip(), validate=True)
    priv_key = Ed25519PrivateKey.from_private_bytes(priv_bytes)
    return base64.b64encode(priv_key.sign(payload_bytes)).decode("ascii")


def apply_server_update_zip(
    zip_bytes: bytes,
    root: Optional[Path] = None,
    expected_sha256: Optional[str] = None,
    signature_ed25519: Optional[str] = None,
    public_key_b64: Optional[str] = None,
    run_migrations: bool = True,
    install_deps: bool = True,
) -> Dict[str, Any]:
    """
    Безпечно застосовує серверний ZIP (install/update) поверх існуючої інсталяції:
    - Перевіряє SHA-256 (якщо передано), Zip Slip та Zip Bomb;
    - Створює pre-update бекап каталогу data/;
    - Оновлює лише код за білим списком (data/, uploads/, backups/, .env, .venv/ недоторканні);
    - При зміні requirements.txt оновлює Python-залежності;
    - Виконує `alembic upgrade head` та оновлює `tmp/restart.txt` для Passenger.
    """
    base = root or get_project_root()
    prev_ver, prev_build = read_current_version(base)

    if expected_sha256:
        actual_sha = hashlib.sha256(zip_bytes).hexdigest().lower()
        if not hmac.compare_digest(actual_sha, expected_sha256.strip().lower()):
            raise ValueError("SHA-256 контрольна сума архіву не збігається!")

    from backend.app.config import settings
    configured_pub = (settings.OTA_ED25519_PUBLIC_KEY or "").strip()
    caller_pub = (public_key_b64 or "").strip()
    # Never allow caller-supplied key to override a configured/pinned OTA_ED25519_PUBLIC_KEY (TZ12 K-1)
    effective_pub = configured_pub if configured_pub else caller_pub
    require_sig = bool(settings.OTA_REQUIRE_SIGNATURE or settings.is_production or effective_pub)
    if require_sig:
        verify_ota_ed25519_signature(zip_bytes, signature_ed25519, effective_pub)

    req_file = base / "backend" / "requirements.txt"
    old_req_sha = hashlib.sha256(req_file.read_bytes()).hexdigest() if req_file.is_file() else ""

    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        corrupt_entry = zf.testzip()
        if corrupt_entry:
            raise ValueError(f"Пошкоджений ZIP-архів оновлення (CRC помилка: {corrupt_entry}).")

        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > MAX_ZIP_FILES:
            raise ValueError(f"Занадто багато файлів в архіві ({len(infos)} > {MAX_ZIP_FILES})")
        total_uncompressed = sum(i.file_size for i in infos)
        if total_uncompressed > MAX_ZIP_UNCOMPRESSED_BYTES:
            raise ValueError("Перевищено ліміт розпакованого розміру архіву (150 МБ)")

        raw_names = [i.filename.replace("\\", "/") for i in infos]
        for info, rn in zip(infos, raw_names):
            if stat.S_ISLNK((info.external_attr >> 16) & 0o170000):
                raise ValueError(f"Виявлено заборонене символьне посилання в архіві: {rn}")
            if rn.startswith("/") or ":" in rn or ".." in rn.split("/"):
                raise ValueError(f"Виявлено небезпечний шлях в архіві: {rn}")

        prefix = _strip_common_root_prefix(raw_names)
        mapped: list[Tuple[zipfile.ZipInfo, str]] = []
        rel_set: set[str] = set()
        for info, rn in zip(infos, raw_names):
            rel = rn[len(prefix):] if prefix and rn.startswith(prefix) else rn
            rel = rel.lstrip("/")
            if rel in rel_set:
                raise ValueError(f"Виявлено дублікат файлу в архіві оновлення: {rel}")
            rel_set.add(rel)
            if is_allowed_update_path(rel):
                mapped.append((info, rel))

        if "backend/app/main.py" not in rel_set or "version.json" not in rel_set:
            raise ValueError("Архів не є коректним пакетом SD-GEN016 (відсутні backend/app/main.py або version.json).")

        # Downgrade protection BEFORE modifying live files (TZ12 K-2)
        ver_info = next((info for info, rel in mapped if rel == "version.json"), None)
        if ver_info is not None:
            try:
                cand_ver_data = json.loads(zf.read(ver_info.filename).decode("utf-8"))
                cand_ver = str(cand_ver_data.get("versionName") or "0.0.0")
                cand_build = int(cand_ver_data.get("versionCode") or 0)
            except Exception as exc:
                raise ValueError(f"Некоректний version.json в архіві оновлення: {exc}") from exc
            if (prev_build > 0 and cand_build > 0 and cand_build < prev_build) or (
                _parse_semver(cand_ver) < _parse_semver(prev_ver)
            ):
                raise ValueError(
                    f"Заборонено downgrade серверного пакета ({prev_ver} build {prev_build} -> {cand_ver} build {cand_build})."
                )

        backup_file = _create_pre_update_backup(base)

        # Backup existing code files so partial failures roll back cleanly (TZ12 K-2)
        code_backup_dir = Path(tempfile.mkdtemp(prefix="sdgen_code_rb_"))
        overwritten_files: list[Tuple[Path, Path]] = []
        created_files: list[Path] = []
        updated_count = 0
        try:
            for idx, (info, rel) in enumerate(mapped):
                target = (base / rel).resolve()
                if not target.is_relative_to(base.resolve()):
                    raise ValueError(f"Спроба виходу за межі каталогу: {rel}")
                if target.exists() and target.is_file():
                    rb_copy = code_backup_dir / f"{idx}.bak"
                    shutil.copy2(target, rb_copy)
                    overwritten_files.append((rb_copy, target))
                else:
                    created_files.append(target)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(zf.read(info.filename))
                updated_count += 1

            new_ver, new_build = read_current_version(base)
            new_req_sha = hashlib.sha256(req_file.read_bytes()).hexdigest() if req_file.is_file() else ""

            deps_updated = False
            if install_deps and new_req_sha and new_req_sha != old_req_sha:
                subprocess.run(
                    [sys.executable, "-m", "pip", "install", "-r", str(req_file)],
                    cwd=str(base),
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=300,
                )
                deps_updated = True

            migrations_applied = False
            if run_migrations:
                subprocess.run(
                    [sys.executable, "-m", "alembic", "upgrade", "head"],
                    cwd=str(base),
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                migrations_applied = True
        except Exception:
            for rb_copy, target in overwritten_files:
                try:
                    shutil.copy2(rb_copy, target)
                except Exception as rb_err:
                    logger.error("Failed to rollback file %s: %s", target, rb_err)
            for cf in created_files:
                try:
                    cf.unlink(missing_ok=True)
                except Exception as rb_err:
                    logger.error("Failed to remove newly created file %s: %s", cf, rb_err)
            raise
        finally:
            shutil.rmtree(code_backup_dir, ignore_errors=True)

    restart_triggered = False
    tmp_dir = base / "tmp"
    if tmp_dir.is_dir() or (base / "passenger_wsgi.py").is_file() or os.environ.get("PASSENGER_APP_ENV"):
        tmp_dir.mkdir(parents=True, exist_ok=True)
        (tmp_dir / "restart.txt").touch()
        restart_triggered = True

    return {
        "ok": True,
        "previous_version": prev_ver,
        "previous_build": prev_build,
        "new_version": new_ver,
        "new_build": new_build,
        "files_updated": updated_count,
        "backup_file": backup_file,
        "deps_updated": deps_updated,
        "migrations_applied": migrations_applied,
        "restart_triggered": restart_triggered,
        "restart_required": not restart_triggered,
    }
