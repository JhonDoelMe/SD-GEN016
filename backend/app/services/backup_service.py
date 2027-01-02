import os
import json
import zipfile
import hashlib
import hmac
import uuid
import logging
import datetime
import shutil
import asyncio
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Dict, Any, List, Optional, Set
from sqlalchemy import select, delete, insert, text, DateTime, Date, Time, Numeric
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.config import settings
from backend.app.database import AsyncSessionLocal
from backend.app.core.timezone import now_facility
from backend.app.services.audit_service import log_audit
from backend.app.services.settings_service import get_runtime_setting, load_system_settings

# Import all models to serialize data for database-agnostic JSON export
from backend.app.models.facility import Facility
from backend.app.models.generator import Generator, GeneratorSchedule, GeneratorRun
from backend.app.models.fuel import FuelStock, FuelReceipt, FuelTransfer
from backend.app.models.canister import CanisterPool, CanisterTransaction
from backend.app.models.maintenance import MaintenanceSchedule, MaintenanceRecord
from backend.app.models.fault import Fault
from backend.app.models.audit import AuditLog, SystemAdjustment
from backend.app.models.user import (
    User,
    Role,
    Permission,
    PasswordResetToken,
    EmailVerificationToken,
    TelegramAuthSession,
    user_roles,
    role_permissions,
)
from backend.app.models.settings import SystemSetting
from backend.app.models.notification import PushSubscription, NotificationLog
from backend.app.models.measurement import FuelMeasurement
from backend.app.models.idempotency import IdempotencyRecord
from backend.app.models.security import RevokedToken, AuthAttempt
from backend.app.models.issued_report import IssuedReport

logger = logging.getLogger("sd_gen016.backup")

_backup_lock = asyncio.Lock()
_active_backup_files: Set[str] = set()


@contextmanager
def _mark_backup_active(filename: str):
    """Prevent rotate_backups() from deleting a backup file currently in use."""
    _active_backup_files.add(filename)
    try:
        yield
    finally:
        _active_backup_files.discard(filename)


def get_backup_dir() -> Path:
    backup_path = Path(settings.BACKUP_DIR).resolve()
    backup_path.mkdir(parents=True, exist_ok=True)
    return backup_path


def format_file_size(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} Б"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} КБ"
    elif size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.2f} МБ"
    else:
        return f"{size_bytes / (1024 * 1024 * 1024):.2f} ГБ"


def compute_sha256(file_path: Path) -> str:
    sha = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(65536):
            sha.update(chunk)
    return sha.hexdigest()


SENSITIVE_ENV_KEYWORDS = (
    "SECRET", "PASSWORD", "PRIVATE", "KEY", "TOKEN", "DATABASE_URL",
    "DSN", "CREDENTIAL", "AUTH", "SERVICE_ACCOUNT", "FIREBASE", "VAPID", "WEBHOOK", "PASS"
)
MAX_ZIP_FILES = 10_000
MAX_UNCOMPRESSED_BYTES = 500 * 1024 * 1024  # 500 MB


def _copy_env_redacted(src_env: Path, dst_env: Path) -> None:
    """Copies .env file while masking sensitive secret values."""
    lines = src_env.read_text(encoding="utf-8", errors="replace").splitlines()
    redacted_lines = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            redacted_lines.append(line)
            continue
        key, _, val = line.partition("=")
        key_upper = key.strip().upper()
        if any(kw in key_upper for kw in SENSITIVE_ENV_KEYWORDS):
            redacted_lines.append(f"{key.strip()}=***REDACTED***")
        else:
            redacted_lines.append(line)
    dst_env.write_text("\n".join(redacted_lines) + "\n", encoding="utf-8")


def _safe_extract_zip(zf: zipfile.ZipFile, dest_dir: Path) -> None:
    """
    Safely extracts a ZIP archive into dest_dir with protection against:
    - Corrupted archives (BAK-06)
    - Zip Slip (path traversal outside dest_dir, absolute paths, windows drives) (BAK-22)
    - Zip Bomb (excessive uncompressed size or file count)
    """
    corrupt_file = zf.testzip()
    if corrupt_file:
        raise ValueError(f"Пошкоджений ZIP-архів (контрольна сума не зійшлася для {corrupt_file}).")

    dest_resolved = dest_dir.resolve()
    infolist = zf.infolist()

    if len(infolist) > MAX_ZIP_FILES:
        raise ValueError(f"Архів містить забагато файлів ({len(infolist)} > {MAX_ZIP_FILES}). Можлива Zip-бомба.")

    total_uncompressed = 0
    seen_names: Set[str] = set()
    for info in infolist:
        total_uncompressed += info.file_size
        if total_uncompressed > MAX_UNCOMPRESSED_BYTES:
            raise ValueError("Розмір розпакованих даних перевищує допустимий ліміт (500 МБ). Можлива Zip-бомба.")

        if info.file_size > 100 * 1024 * 1024:
            raise ValueError(f"Окремий файл в архіві перевищує ліміт 100 МБ: {info.filename}")

        import stat as _stat
        if _stat.S_ISLNK((info.external_attr >> 16) & 0o170000):
            raise ValueError(f"Виявлено заборонене символьне посилання (symlink) у архіві: {info.filename}")

        clean_name = info.filename.replace("\\", "/")
        if clean_name.startswith("/") or ":" in clean_name:
            raise ValueError(f"Виявлено небезпечний абсолютний або системний шлях у архіві: {info.filename}")

        if clean_name in seen_names:
            raise ValueError(f"Виявлено дублікат файлу в архіві: {info.filename}")
        seen_names.add(clean_name)

        member_path = Path(clean_name)
        if member_path.is_absolute() or ".." in member_path.parts:
            raise ValueError(f"Виявлено небезпечний шлях у архіві (Path Traversal): {info.filename}")

        target_path = (dest_resolved / member_path).resolve()
        if not target_path.is_relative_to(dest_resolved):
            raise ValueError(f"Виявлено спробу виходу за межі цільової директорії: {info.filename}")

    for info in infolist:
        zf.extract(info, path=dest_resolved)


def _create_zip_file_sync(source_dir: Path, target_zip: Path) -> None:
    """Synchronous helper for building ZIP archive (executed in worker thread via asyncio.to_thread)."""
    with zipfile.ZipFile(target_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for root, _, files in os.walk(source_dir):
            for file in files:
                abs_path = Path(root) / file
                rel_path = abs_path.relative_to(source_dir)
                zf.write(abs_path, arcname=str(rel_path).replace("\\", "/"))


# Strict topological order of tables for data export, import, and cascade-free deletion
TABLE_ORDER = [
    ("permissions", Permission),
    ("roles", Role),
    ("facilities", Facility),
    ("users", User),
    ("password_resets", PasswordResetToken),
    ("email_verification_tokens", EmailVerificationToken),
    ("telegram_auth_sessions", TelegramAuthSession),
    ("revoked_tokens", RevokedToken),
    ("auth_attempts", AuthAttempt),
    ("system_settings", SystemSetting),
    ("generators", Generator),
    ("generator_schedules", GeneratorSchedule),
    ("generator_runs", GeneratorRun),
    ("fuel_stocks", FuelStock),
    ("fuel_receipts", FuelReceipt),
    ("fuel_transfers", FuelTransfer),
    ("canister_pools", CanisterPool),
    ("canister_transactions", CanisterTransaction),
    ("fuel_measurements", FuelMeasurement),
    ("maintenance_schedules", MaintenanceSchedule),
    ("maintenance_records", MaintenanceRecord),
    ("faults", Fault),
    ("system_adjustments", SystemAdjustment),
    ("push_subscriptions", PushSubscription),
    ("notification_logs", NotificationLog),
    ("audit_logs", AuditLog),
    ("issued_reports", IssuedReport),
    ("idempotency_records", IdempotencyRecord),
]


def _is_env_secret_filename(name: str) -> bool:
    low = name.lower()
    if low.endswith(".example"):
        return False
    return low.startswith(".env") or low.endswith(".env")


def _read_companion_sha256(zip_path: Path) -> Optional[str]:
    sha_file = zip_path.with_suffix(".sha256")
    if not sha_file.exists() or not sha_file.is_file():
        return None
    raw = sha_file.read_text(encoding="utf-8", errors="replace").strip()
    if not raw:
        return None
    return raw.split()[0].strip().lower()

M2M_TABLES = [
    ("user_roles", user_roles),
    ("role_permissions", role_permissions),
]


def model_row_to_dict(row: Any) -> Dict[str, Any]:
    """Serialize an SQLAlchemy model instance into JSON-friendly dict."""
    data = {}
    for col in row.__table__.columns:
        val = getattr(row, col.name)
        if isinstance(val, (datetime.datetime, datetime.date, datetime.time)):
            data[col.name] = val.isoformat()
        elif isinstance(val, Decimal):
            data[col.name] = str(val)
        else:
            data[col.name] = val
    return data


def prepare_rows_for_insert(model_cls: Any, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]:
]:
    """Clean and deserialize row dictionaries matching the model column types."""
    cols = model_cls.__table__.columns
    cleaned_rows = []
    for r in rows:
        cleaned = {}
        for col in cols:
            if col.name not in r:
                continue
            v = r[col.name]
            if v is not None and isinstance(v, str):
                if isinstance(col.type, (DateTime,)):
                    try:
                        v = datetime.datetime.fromisoformat(v)
                    except Exception as exc:
                        logger.warning("Invalid DateTime value in %s.%s: %s", model_cls.__tablename__, col.name, exc)
                elif isinstance(col.type, (Date,)):
                    try:
                        v = datetime.date.fromisoformat(v)
                    except Exception as exc:
                        logger.warning("Invalid Date value in %s.%s: %s", model_cls.__tablename__, col.name, exc)
                elif isinstance(col.type, (Time,)):
                    try:
                        v = datetime.time.fromisoformat(v)
                    except Exception as exc:
                        logger.warning("Invalid Time value in %s.%s: %s", model_cls.__tablename__, col.name, exc)
                elif isinstance(col.type, (Numeric,)):
                    try:
                        v = Decimal(v)
                    except Exception as exc:
                        logger.warning("Invalid Numeric value in %s.%s: %s", model_cls.__tablename__, col.name, exc)
            cleaned[col.name] = v
        cleaned_rows.append(cleaned)
    return cleaned_rows


async def dump_all_tables_to_dict(session: AsyncSession) -> Dict[str, Any]:
    """Database-agnostic export of all tables to dict for JSON serialization."""
    export_data = {}
    counts = {}

    if not settings.is_sqlite and not session.in_transaction():
        try:
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
        except Exception as iso_err:
            logger.debug("Could not set REPEATABLE READ isolation for backup dump: %s", iso_err)

    for table_name, model_cls in TABLE_ORDER:
        stmt = select(model_cls)
        result = await session.execute(stmt)
        rows = result.scalars().all()
        export_data[table_name] = [model_row_to_dict(r) for r in rows]
        counts[table_name] = len(rows)

    # Export secondary many-to-many tables
    for m2m_name, m2m_table in M2M_TABLES:
        res = await session.execute(select(m2m_table))
        rows = [dict(r._mapping) for r in res.all()]
        export_data[m2m_name] = rows
        counts[m2m_name] = len(rows)

    return {"tables": export_data, "counts": counts}


async def create_backup(
    session: AsyncSession,
    backup_type: str = "full",
    creator: str = "superadmin",
    creator_ip: str = "127.0.0.1",
    notes: str = ""
) -> Dict[str, Any]:
    """
    Creates a full or partial backup packaged as a .zip archive:
    - 'full': Complete copy of the server (all files, code, configs, uploads, scripts) + DB dump.
    - 'partial' (or 'db_only'): Dump of database tables + SQLite DB + system configs + redacted .env.
    """
    backup_dir = get_backup_dir()
    now = now_facility()
    timestamp_str = now.strftime("%Y%m%d_%H%M%S")
    unique_suffix = uuid.uuid4().hex[:6]
    clean_type = "partial" if backup_type in ("partial", "db_only") else "full"
    backup_id = f"backup_{clean_type}_{timestamp_str}_{unique_suffix}"
    zip_filename = f"{backup_id}.zip"
    zip_path = backup_dir / zip_filename

    staging_dir = backup_dir / f"_staging_{backup_id}"
    staging_dir.mkdir(parents=True, exist_ok=True)

    project_root = Path(__file__).resolve().parents[3]

    try:
        # 1. Export DB data to JSON (portable across SQLite and PostgreSQL)
        db_dump = await dump_all_tables_to_dict(session)
        db_dump_file = staging_dir / "database_export.json"

        def _write_json_sync(path: Path, payload: Any, use_default: bool = False) -> None:
            with open(path, "w", encoding="utf-8") as fh:
                if use_default:
                    json.dump(
                        payload,
                        fh,
                        ensure_ascii=False,
                        indent=2,
                        default=lambda o: str(o),
                    )
                else:
                    json.dump(payload, fh, ensure_ascii=False, indent=2)

        await asyncio.to_thread(_write_json_sync, db_dump_file, db_dump["tables"], True)

        included_components = [f"database_export.json (дамп {len(db_dump['counts'])} таблиць БД)"]

        # 2. If SQLite, safely copy database using SQLite backup API to capture active WAL transactions (BAK-10)
        if settings.is_sqlite:
            root_db = (project_root / "service_desk.db").resolve()
            if root_db.exists():
                import sqlite3
                def _sqlite_online_backup(src: str, dst: str):
                    src_con = sqlite3.connect(src)
                    dst_con = sqlite3.connect(dst)
                    try:
                        src_con.backup(dst_con)
                    finally:
                        dst_con.close()
                        src_con.close()
                await asyncio.to_thread(_sqlite_online_backup, str(root_db), str(staging_dir / "service_desk.db"))
                included_components.append("service_desk.db (фізична база даних, узгоджений snapshot)")

        # 3. Copy configuration files (.env* with secrets redacted, .env.example, docker-compose.yml, nginx.conf)
        config_staging = staging_dir / "config"
        config_staging.mkdir(exist_ok=True)
        for env_file in sorted(project_root.glob(".env*")):
            if not env_file.is_file():
                continue
            env_name = env_file.name
            if env_name.endswith(".example"):
                shutil.copy2(env_file, config_staging / env_name)
            else:
                _copy_env_redacted(env_file, config_staging / env_name)
            included_components.append(f"config/{env_name}")

        for cfg_rel in ["docker-compose.yml", "alembic.ini", "Dockerfile"]:
            cfg_file = project_root / cfg_rel
            if cfg_file.exists():
                shutil.copy2(cfg_file, config_staging / cfg_rel)
                included_components.append(f"config/{cfg_rel}")

        nginx_cfg = project_root / "docker" / "nginx.conf"
        if nginx_cfg.exists():
            shutil.copy2(nginx_cfg, config_staging / "nginx.conf")
            included_components.append("config/nginx.conf")

        # 4. If Full backup, copy entire server codebase, uploads, scripts, docs
        total_server_files = 0
        if clean_type == "full":
            server_staging = staging_dir / "server_files"
            server_staging.mkdir(exist_ok=True)

            exclude_dirs = {
                ".git", ".pytest_cache", "__pycache__", "backups", "venv", ".venv",
                ".idea", ".vscode", "node_modules", "firebase"
            }
            exclude_extensions = {".pyc", ".pyo", ".zip", ".pem", ".key", ".p12", ".pfx"}

            target_dirs = ["backend", "frontend", "docker", "scripts", "docs", "uploads"]
            for dir_name in target_dirs:
                src_dir = project_root / dir_name
                if src_dir.exists() and src_dir.is_dir():
                    for root_path, dirs, files in os.walk(src_dir):
                        dirs[:] = [d for d in dirs if d not in exclude_dirs and not d.startswith("_staging_")]
                        rel = Path(root_path).relative_to(project_root)
                        cur_dest = server_staging / rel
                        cur_dest.mkdir(parents=True, exist_ok=True)
                        for file_name in files:
                            low_name = file_name.lower()
                            if any(low_name.endswith(ext) for ext in exclude_extensions):
                                continue
                            if "service-account" in low_name or "service_account" in low_name:
                                continue
                            src_file = Path(root_path) / file_name
                            try:
                                if _is_env_secret_filename(low_name):
                                    _copy_env_redacted(src_file, cur_dest / file_name)
                                else:
                                    shutil.copy2(src_file, cur_dest / file_name)
                                total_server_files += 1
                            except Exception as copy_err:
                                logger.warning("Failed to copy server file %s into backup: %s", src_file, copy_err)

            # Copy root project files (redact .env* except .example if present)
            for root_f in project_root.iterdir():
                low_root = root_f.name.lower()
                if root_f.is_file() and not any(low_root.endswith(ext) for ext in exclude_extensions):
                    if "service-account" in low_root or "service_account" in low_root:
                        continue
                    if low_root in ("service_desk.db", "service_desk.db-wal", "service_desk.db-shm"):
                        continue
                    try:
                        if _is_env_secret_filename(low_root):
                            _copy_env_redacted(root_f, server_staging / root_f.name)
                        else:
                            shutil.copy2(root_f, server_staging / root_f.name)
                        total_server_files += 1
                    except Exception as copy_err:
                        logger.warning("Failed to copy root file %s into backup: %s", root_f, copy_err)

            included_components.append(f"server_files/ ({total_server_files} файлів: вихідний код, медіа, скрипти)")

        # 5. Generate manifest.json (BAK-13: Centralize application version)
        app_version = "5.7.4"
        pkg_json = project_root / "package.json"
        if pkg_json.is_file():
            try:
                app_version = str(json.loads(pkg_json.read_text(encoding="utf-8")).get("version") or app_version)
            except Exception:
                pass

        manifest = {
            "app_name": "Service Desk Бензинового Генератора (SD-GEN016)",
            "app_version": app_version,
            "backup_id": backup_id,
            "filename": zip_filename,
            "backup_type": clean_type,
            "backup_type_ua": "Повний бекап (повна копія сервера, файлів + дамп БД)" if clean_type == "full" else "Частковий бекап (дамп БД, конфігурація, .env)",
            "created_at": now.isoformat(),
            "created_by": creator,
            "created_by_ip": creator_ip,
            "notes": notes,
            "database_dialect": "sqlite" if settings.is_sqlite else "postgresql",
            "table_records_count": db_dump["counts"],
            "tables_count": len(db_dump["counts"]),
            "records_count": sum(db_dump["counts"].values()),
            "server_files_count": total_server_files if clean_type == "full" else len(included_components),
            "included_components": included_components,
        }

        manifest_file = staging_dir / "manifest.json"
        await asyncio.to_thread(_write_json_sync, manifest_file, manifest, False)

        # 6. Build ZIP archive atomically into a temporary file in worker thread (BAK-04, BAK-19)
        tmp_zip_path = zip_path.with_suffix(".tmp")
        await asyncio.to_thread(_create_zip_file_sync, staging_dir, tmp_zip_path)

        # Verify created zip file integrity before publishing in worker thread (BAK-06)
        def _verify_and_hash_zip(p: Path):
            with zipfile.ZipFile(p, "r") as test_zf:
                bad_entry = test_zf.testzip()
            if bad_entry:
                return bad_entry, 0, ""
            return None, p.stat().st_size, compute_sha256(p)

        corrupted, size_bytes, sha256_hash = await asyncio.to_thread(_verify_and_hash_zip, tmp_zip_path)
        if corrupted:
            tmp_zip_path.unlink(missing_ok=True)
            raise ValueError(f"Помилка цілісності створеного ZIP архіву: {corrupted}")

        # Atomic replace to final path (BAK-04)
        tmp_zip_path.replace(zip_path)

        # Write .sha256 file alongside archive (BAK-05)
        sha_file = zip_path.with_suffix(".sha256")
        sha_file.write_text(f"{sha256_hash}  {zip_filename}\n", encoding="utf-8")

        manifest["size_bytes"] = size_bytes
        manifest["size_formatted"] = format_file_size(size_bytes)
        manifest["sha256"] = sha256_hash

        # 8. Audit Log
        await log_audit(
            db=session,
            action="BACKUP_CREATE",
            entity_type="backup",
            entity_id=backup_id,
            details={
                "message": f"Створено {manifest['backup_type_ua']} '{zip_filename}' розміром {manifest['size_formatted']}",
                "records_count": sum(db_dump["counts"].values()),
                "files_count": total_server_files if clean_type == "full" else len(included_components),
                "notes": notes,
            },
            ip_address=creator_ip
        )
        await session.commit()

        return manifest

    finally:
        _active_backup_files.discard(zip_path.name)
        # Cleanup temporary staging folder
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)


def list_backups() -> List[Dict[str, Any]]:
    """List all available backup archives with their metadata."""
    backup_dir = get_backup_dir()
    results = []

    zip_candidates = sorted(
        list(backup_dir.glob("backup_*.zip")) + list(backup_dir.glob("uploaded_*.zip")),
        key=lambda x: x.stat().st_mtime,
        reverse=True
    )

    for item in zip_candidates:
        if not item.is_file():
            continue

        size_bytes = item.stat().st_size
        modified_time = datetime.datetime.fromtimestamp(item.stat().st_mtime)

        # Try to read manifest.json from inside the ZIP
        manifest = None
        try:
            with zipfile.ZipFile(item, "r") as zf:
                if "manifest.json" in zf.namelist():
                    manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        except Exception:
            manifest = None

        if manifest:
            b_type = manifest.get("backup_type", "unknown")
            if b_type in ("partial", "db_only"):
                b_type = "partial"
            elif b_type == "full":
                b_type = "full"

            table_counts = manifest.get("table_records_count", {})
            entry = {
                "backup_id": manifest.get("backup_id", item.stem),
                "filename": item.name,
                "backup_type": b_type,
                "type": b_type,
                "backup_type_ua": manifest.get("backup_type_ua", "Повний бекап" if b_type == "full" else "Частковий бекап"),
                "created_at": manifest.get("created_at", modified_time.isoformat()),
                "created_by": manifest.get("created_by", "system"),
                "notes": manifest.get("notes", ""),
                "note": manifest.get("notes", ""),
                "size_bytes": size_bytes,
                "size_formatted": format_file_size(size_bytes),
                "sha256": manifest.get("sha256") or _read_companion_sha256(item) or "",
                "table_records_count": table_counts,
                "tables_count": manifest.get("tables_count", len(table_counts) if isinstance(table_counts, dict) else 0),
                "records_count": manifest.get("records_count", sum(table_counts.values()) if isinstance(table_counts, dict) else 0),
                "files_count": manifest.get("server_files_count", manifest.get("uploads_files_count", 0)),
            }
        else:
            b_type = "partial" if any(x in item.name for x in ("partial", "db_only")) else "full"
            entry = {
                "backup_id": item.stem,
                "filename": item.name,
                "backup_type": b_type,
                "type": b_type,
                "backup_type_ua": "Повний бекап" if b_type == "full" else "Частковий бекап",
                "created_at": modified_time.isoformat(),
                "created_by": "unknown",
                "notes": "",
                "note": "",
                "size_bytes": size_bytes,
                "size_formatted": format_file_size(size_bytes),
                "sha256": _read_companion_sha256(item) or "",
                "table_records_count": {},
                "tables_count": 0,
                "records_count": 0,
                "files_count": 0,
            }

        results.append(entry)

    # Sort descending by creation date (newest first)
    results.sort(key=lambda x: x["created_at"], reverse=True)
    return results


async def delete_backup(session: AsyncSession, filename: str, user_login: str, ip_address: str) -> bool:
    """Safely delete a backup file with prior audit logging (BAK-21)."""
    # Sanitize filename
    safe_name = Path(filename).name
    if not safe_name.endswith(".zip") or not (safe_name.startswith("backup_") or safe_name.startswith("uploaded_")):
        raise ValueError("Неприпустима назва файлу резервної копії")

    backup_dir = get_backup_dir()
    target_file = backup_dir / safe_name

    if not target_file.exists() or not target_file.is_file():
        return False

    size_formatted = format_file_size(target_file.stat().st_size)

    # BAK-21: Commit audit record BEFORE physical deletion
    await log_audit(
        db=session,
        action="BACKUP_DELETE",
        entity_type="backup",
        entity_id=safe_name,
        details={
            "message": f"Видалено резервну копію '{safe_name}' ({size_formatted})"
        },
        ip_address=ip_address
    )
    await session.commit()

    target_file.unlink(missing_ok=True)
    sha_file = target_file.with_suffix(".sha256")
    if sha_file.exists():
        sha_file.unlink(missing_ok=True)

    return True


def inspect_backup(zip_path: Path) -> Dict[str, Any]:
    """Inspects a backup zip archive and extracts manifest and metadata."""
    if not zip_path.exists() or not zip_path.is_file():
        raise FileNotFoundError(f"Файл резервної копії не знайдено: {zip_path.name}")

    size_bytes = zip_path.stat().st_size
    manifest = None
    namelist = []

    with zipfile.ZipFile(zip_path, "r") as zf:
        namelist = zf.namelist()
        if "manifest.json" in namelist:
            try:
                manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            except Exception:
                manifest = None

    if not manifest:
        manifest = {
            "backup_id": zip_path.stem,
            "filename": zip_path.name,
            "backup_type": "full" if "full" in zip_path.name else "partial",
            "backup_type_ua": "Повний бекап" if "full" in zip_path.name else "Частковий бекап",
            "created_at": datetime.datetime.fromtimestamp(zip_path.stat().st_mtime).isoformat(),
            "created_by": "unknown",
            "notes": "",
            "table_records_count": {},
            "tables_count": 0,
            "records_count": 0,
            "server_files_count": len([n for n in namelist if n.startswith("server_files/")]),
        }

    return {
        "filename": zip_path.name,
        "size_bytes": size_bytes,
        "size_formatted": format_file_size(size_bytes),
        "manifest": manifest,
        "has_database_export": "database_export.json" in namelist,
        "has_server_files": any(n.startswith("server_files/") for n in namelist),
        "has_uploads": any(n.startswith("server_files/uploads/") or n.startswith("uploads/") for n in namelist),
        "total_files": len(namelist),
    }


async def restore_backup(
    session: AsyncSession,
    zip_path: Path,
    restore_files: bool = True,
    creator: str = "superadmin",
    creator_ip: str = "127.0.0.1"
) -> Dict[str, Any]:
    """
    Performs full system restore from backup .zip:
    1. Validates zip file and manifest (with Zip Slip & Zip Bomb protection).
    2. Creates an automated safety snapshot before starting.
    3. Cleans up existing DB tables (handling foreign keys and engines).
    4. Populates database from database_export.json with proper deserialization.
    5. Resets sequences (if PostgreSQL).
    6. Restores uploads/ if present and restore_files is True.
    7. Refreshes in-memory system settings.
    8. Records audit log.
    """
    if not zip_path.exists() or not zip_path.is_file():
        raise FileNotFoundError(f"Файл резервної копії не знайдено: {zip_path.name}")

    backup_dir = get_backup_dir()
    staging_dir = backup_dir / f"_staging_restore_{int(datetime.datetime.now().timestamp())}_{uuid.uuid4().hex[:6]}_{zip_path.stem}"
    staging_dir.mkdir(parents=True, exist_ok=True)
    _active_backup_files.add(zip_path.name)

    try:
        # 0. Verify companion .sha256 checksum before restoring if present (TZ10 K-2)
        expected_sha = _read_companion_sha256(zip_path)
        if expected_sha is not None:
            actual_sha = await asyncio.to_thread(compute_sha256, zip_path)
            if not hmac.compare_digest(actual_sha.lower(), expected_sha.lower()):
                raise ValueError(
                    f"Контрольна сума SHA-256 архіву '{zip_path.name}' не збігається з файлом .sha256! "
                    "Відновлення скасовано для захисту цілісності даних."
                )

        # 1. Safely unzip archive into staging (protects against Zip Slip, Zip Bomb, and corrupted zip)
        with zipfile.ZipFile(zip_path, "r") as zf:
            _safe_extract_zip(zf, staging_dir)

        # 2. Validate manifest and database_export.json structure
        def _read_json_sync(path: Path) -> Any:
            with open(path, "r", encoding="utf-8") as fh:
                return json.load(fh)

        manifest_file = staging_dir / "manifest.json"
        manifest = {}
        if manifest_file.exists():
            try:
                manifest = await asyncio.to_thread(_read_json_sync, manifest_file)
            except Exception as m_err:
                raise ValueError(f"Помилка структури manifest.json: {m_err}")

        db_export_file = staging_dir / "database_export.json"
        if not db_export_file.exists():
            raise ValueError("У резервній копії відсутній обов'язковий файл 'database_export.json'!")

        try:
            tables_data = await asyncio.to_thread(_read_json_sync, db_export_file)
        except Exception as j_err:
            raise ValueError(f"Помилка структури JSON у 'database_export.json': {j_err}")

        if not isinstance(tables_data, dict):
            raise ValueError("Файл 'database_export.json' повинен містити кореневий об'єкт таблиць!")

        # BAK-01: Verify all required tables are present in export BEFORE modifying current DB
        optional_restore_tables = {
            "canister_pools",
            "canister_transactions",
            "fuel_measurements",
            "password_resets",
            "password_reset_tokens",
            "email_verification_tokens",
            "telegram_auth_sessions",
            "revoked_tokens",
            "auth_attempts",
            "issued_reports",
            "idempotency_records",
        }
        required_tables = [t[0] for t in TABLE_ORDER if t[0] not in optional_restore_tables]
        missing_tables = [t for t in required_tables if t not in tables_data]
        if missing_tables:
            raise ValueError(
                f"Неповна резервна копія! Відсутні обов'язкові таблиці: {', '.join(missing_tables)}. "
                "Відновлення скасовано для збереження цілісності даних."
            )

        # 3. Create automated pre-restore safety backup
        safety_manifest = await create_backup(
            session=session,
            backup_type="partial",
            creator=f"{creator}_pre_restore",
            creator_ip=creator_ip,
            notes=f"Автоматичний snapshot безпеки перед відновленням з {zip_path.name}"
        )

        # 3b. Stage media files (uploads) BEFORE committing DB changes (TZ10 K-3)
        staged_uploads_plan: List[tuple] = []
        uploads_dest = Path(settings.UPLOAD_DIR).resolve()
        uploads_stage_dir = staging_dir / "_staged_uploads"
        if restore_files:
            uploads_dest.mkdir(parents=True, exist_ok=True)
            potential_sources = [
                staging_dir / "server_files" / "uploads",
                staging_dir / "uploads",
            ]
            for u_src in potential_sources:
                if u_src.exists() and u_src.is_dir():
                    for root, _, files in os.walk(u_src):
                        rel_dir = Path(root).relative_to(u_src)
                        cur_target = (uploads_dest / rel_dir).resolve()
                        if not cur_target.is_relative_to(uploads_dest):
                            continue
                        cur_stage = uploads_stage_dir / rel_dir
                        cur_stage.mkdir(parents=True, exist_ok=True)
                        for f_name in files:
                            safe_f = Path(f_name).name
                            src_f = Path(root) / safe_f
                            staged_f = cur_stage / safe_f
                            final_f = cur_target / safe_f
                            shutil.copy2(src_f, staged_f)
                            staged_uploads_plan.append((staged_f, final_f))

        # 4. Clear & populate database tables with guaranteed PRAGMA foreign_keys restore (TZ10 K-5)
        restored_counts = {}
        db_restore_ok = False
        try:
            if settings.is_sqlite:
                await session.execute(text("PRAGMA foreign_keys = OFF;"))

            # Delete in reverse topological order
            for m2m_name, m2m_table in reversed(M2M_TABLES):
                await session.execute(delete(m2m_table))

            for table_name, model_cls in reversed(TABLE_ORDER):
                await session.execute(delete(model_cls))

            # 5. Populate database in forward topological order
            for table_name, model_cls in TABLE_ORDER:
                rows = tables_data.get(table_name)
                if rows is None and table_name == "password_resets":
                    rows = tables_data.get("password_reset_tokens", [])
                rows = rows or []
                if rows:
                    cleaned_rows = prepare_rows_for_insert(model_cls, rows)
                    await session.execute(insert(model_cls), cleaned_rows)
                restored_counts[table_name] = len(rows)

            for m2m_name, m2m_table in M2M_TABLES:
                rows = tables_data.get(m2m_name, [])
                if rows:
                    await session.execute(insert(m2m_table), rows)
                restored_counts[m2m_name] = len(rows)

            if settings.is_sqlite:
                await session.execute(text("PRAGMA foreign_keys = ON;"))
                fk_check = (await session.execute(text("PRAGMA foreign_key_check;"))).all()
                if fk_check:
                    raise ValueError(f"Помилка цілісності зовнішніх ключів SQLite після відновлення: {fk_check}")
            else:
                for table_name, model_cls in TABLE_ORDER:
                    if "id" in model_cls.__table__.columns:
                        seq_check_sql = text(f"SELECT pg_get_serial_sequence('{table_name}', 'id');")
                        seq_res = await session.execute(seq_check_sql)
                        seq_name = seq_res.scalar()
                        if seq_name:
                            setval_sql = text(f"""
                                SELECT setval(
                                    '{seq_name}',
                                    COALESCE((SELECT MAX(id) FROM {table_name}), 1),
                                    (SELECT MAX(id) FROM {table_name}) IS NOT NULL
                                );
                            """)
                            await session.execute(setval_sql)
            db_restore_ok = True
        finally:
            if settings.is_sqlite:
                if not db_restore_ok:
                    try:
                        await session.rollback()
                    except Exception:
                        pass
                try:
                    await session.execute(text("PRAGMA foreign_keys = ON;"))
                except Exception as fk_err:
                    logger.warning("Failed to re-enable SQLite foreign_keys pragma: %s", fk_err)

        # 6. Apply staged uploads before DB commit so copy failures roll back DB (TZ10 K-3)
        restored_files_count = 0
        overwritten_backups: List[tuple] = []
        created_files: List[Path] = []
        rollback_uploads_dir = staging_dir / "_rollback_uploads"
        try:
            for idx, (staged_f, final_f) in enumerate(staged_uploads_plan):
                final_f.parent.mkdir(parents=True, exist_ok=True)
                if final_f.exists():
                    rb_file = rollback_uploads_dir / f"{idx}_{final_f.name}"
                    rb_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(final_f, rb_file)
                    overwritten_backups.append((rb_file, final_f))
                else:
                    created_files.append(final_f)
                shutil.copy2(staged_f, final_f)
                restored_files_count += 1
        except Exception:
            await session.rollback()
            for rb_file, final_f in overwritten_backups:
                try:
                    shutil.copy2(rb_file, final_f)
                except Exception as rb_err:
                    logger.error("Failed to rollback overwritten upload %s: %s", final_f, rb_err)
            for cf in created_files:
                try:
                    cf.unlink(missing_ok=True)
                except Exception as rb_err:
                    logger.error("Failed to cleanup created upload %s: %s", cf, rb_err)
            raise

        await session.commit()

        # 7. Refresh in-memory system settings cache
        await load_system_settings(session)

        # 8. Audit log
        total_records = sum(restored_counts.values())
        await log_audit(
            db=session,
            action="BACKUP_RESTORE",
            entity_type="backup",
            entity_id=zip_path.stem,
            details={
                "message": f"Успішно відновлено систему з резервної копії '{zip_path.name}'",
                "filename": zip_path.name,
                "safety_backup_id": safety_manifest.get("backup_id"),
                "safety_backup_file": safety_manifest.get("filename"),
                "records_restored": total_records,
                "tables_count": len(restored_counts),
                "media_files_restored": restored_files_count,
                "restore_files": restore_files,
            },
            ip_address=creator_ip
        )
        await session.commit()

        return {
            "status": "success",
            "message": f"Систему успішно відновлено з резервної копії '{zip_path.name}'!",
            "filename": zip_path.name,
            "safety_backup_filename": safety_manifest.get("filename"),
            "safety_backup_id": safety_manifest.get("backup_id"),
            "records_restored": total_records,
            "tables_restored_count": len(restored_counts),
            "media_files_restored": restored_files_count,
            "restored_at": now_facility().isoformat(),
        }

    finally:
        # Cleanup temporary staging folder
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)


def rotate_backups(keep_count: int = 7) -> List[str]:
    """Deletes old backups keeping only the most recent keep_count files, preserving at least 1 full backup (BAK-16)."""
    if keep_count <= 0:
        return []

    backups = list_backups()
    if len(backups) <= keep_count:
        return []

    # Count how many full backups exist
    full_count = sum(1 for b in backups if b.get("backup_type") == "full")

    deleted = []
    backup_dir = get_backup_dir()
    for extra in backups[keep_count:]:
        is_full = (extra.get("backup_type") == "full")
        # Never delete the last remaining full backup (BAK-16)
        if is_full and full_count <= 1:
            continue

        if extra["filename"] in _active_backup_files:
            continue
        target = backup_dir / extra["filename"]
        if target.exists():
            target.unlink(missing_ok=True)
            sha_target = target.with_suffix(".sha256")
            if sha_target.exists():
                sha_target.unlink(missing_ok=True)
            deleted.append(extra["filename"])
            if is_full:
                full_count -= 1

    return deleted


async def run_backup_scheduler():
    """
    Background worker that runs scheduled automatic backups at configured facility time.
    Monitored and guarded against missed tick windows (BAK-18) while preventing unexpected triggers on system reboot.
    """
    last_run_day: Optional[str] = None

    # On startup: initialize last_run_day from persisted settings or existing backups on disk
    try:
        persisted_last_run = str(get_runtime_setting("backup_last_auto_run_date") or "").strip()
        if persisted_last_run:
            last_run_day = persisted_last_run
        else:
            cur_today = now_facility().strftime("%Y-%m-%d")
            for b in list_backups():
                c_at = str(b.get("created_at") or "")
                b_creator = str(b.get("created_by") or b.get("creator") or "")
                b_notes = str(b.get("notes") or "")
                if c_at.startswith(cur_today) and (
                    b_creator == "SYSTEM_SCHEDULER" or "Автоматичний бекап" in b_notes
                ):
                    last_run_day = cur_today
                    break
    except Exception as init_err:
        import logging as _logging
        _logging.getLogger("sd_gen016.backup").warning(
            "Warning initializing backup scheduler state: %s",
            init_err,
            exc_info=True,
            extra={"component": "backup_scheduler", "operation": "init"},
        )
        print(f"[BACKUP_SCHEDULER] Warning initializing scheduler state: {init_err}", flush=True)

    while True:
        try:
            await asyncio.sleep(25)

            enabled = get_runtime_setting("backup_auto_enabled", False)
            if not enabled:
                continue

            schedule_time = get_runtime_setting("backup_schedule_time", "03:00")
            frequency = get_runtime_setting("backup_frequency", "daily")
            retention_count = int(get_runtime_setting("backup_retention_count", 7))
            b_type = get_runtime_setting("backup_default_type", "full")

            now = now_facility()
            today_str = now.strftime("%Y-%m-%d")

            # Check frequency condition (if weekly, check if today is Sunday, weekday() == 6)
            if frequency == "weekly" and now.weekday() != 6:
                continue

            try:
                parts = schedule_time.split(":")
                sched_h = int(parts[0])
                sched_m = int(parts[1]) if len(parts) > 1 else 0
            except Exception:
                sched_h, sched_m = 3, 0

            sched_minutes = sched_h * 60 + sched_m
            now_minutes = now.hour * 60 + now.minute

            # Check 15-minute scheduled execution window (BAK-18)
            diff_minutes = (now_minutes - sched_minutes) % 1440
            in_schedule_window = (0 <= diff_minutes <= 15)

            # Check if already executed today
            recorded_last_day = str(get_runtime_setting("backup_last_auto_run_date") or "").strip()
            already_run = (last_run_day == today_str or recorded_last_day == today_str)

            # Trigger only inside the schedule window and only once per schedule period
            if in_schedule_window and not already_run:
                print(f"[BACKUP_SCHEDULER] Triggering scheduled {b_type} backup at {now} (scheduled for {schedule_time})...", flush=True)

                async with AsyncSessionLocal() as session:
                    # Use session-level advisory lock so it survives create_backup() commit (TZ17 K-3)
                    lock_held_pg = False
                    if not settings.is_sqlite:
                        try:
                            lock_res = await session.execute(text("SELECT pg_try_advisory_lock(78916002);"))
                            if not bool(lock_res.scalar()):
                                continue
                            lock_held_pg = True
                        except Exception:
                            lock_held_pg = False

                    try:
                        await create_backup(
                            session=session,
                            backup_type=b_type,
                            creator="SYSTEM_SCHEDULER",
                            creator_ip="127.0.0.1",
                            notes=f"Автоматичний бекап за розкладом ({schedule_time})"
                        )

                        # Mark day complete ONLY after create_backup succeeds (TZ10 K-7)
                        last_run_day = today_str
                        try:
                            from backend.app.services.settings_service import update_system_settings, set_runtime_setting
                            set_runtime_setting("backup_last_auto_run_date", today_str)
                            await update_system_settings(session, {"backup_last_auto_run_date": today_str})
                        except Exception as e:
                            logger.warning(
                                "Failed to persist backup_last_auto_run_date: %s",
                                e,
                                exc_info=True,
                                extra={"component": "backup_scheduler", "operation": "persist_state"},
                            )
                            print(f"[BACKUP_SCHEDULER] Failed to persist backup_last_auto_run_date: {e}", flush=True)

                        removed = rotate_backups(retention_count)
                        if removed:
                            print(f"[BACKUP_SCHEDULER] Rotated {len(removed)} old backups: {removed}", flush=True)
                    finally:
                        if lock_held_pg:
                            try:
                                await session.execute(text("SELECT pg_advisory_unlock(78916002);"))
                            except Exception as unlock_err:
                                logger.warning("Failed to release backup scheduler advisory lock: %s", unlock_err)

        except asyncio.CancelledError:
            print("[BACKUP_SCHEDULER] Worker cancelled.", flush=True)
            break
        except Exception as e:
            import logging as _logging
            _logging.getLogger("sd_gen016.backup").error(
                "Scheduled backup execution failed: %s",
                e,
                exc_info=True,
                extra={"component": "backup_scheduler", "operation": "run_backup"},
            )
            print(f"[BACKUP_SCHEDULER_ERROR] {e}", flush=True)
            await asyncio.sleep(60)
