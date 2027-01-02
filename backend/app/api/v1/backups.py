import datetime
import zipfile
import logging
import aiofiles
from typing import List, Optional, Dict, Any
from pathlib import Path
from pydantic import BaseModel, Field
from fastapi import APIRouter, Depends, HTTPException, Request, status, UploadFile, File, Form
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.database import get_db
from backend.app.core.timezone import now_facility
from backend.app.api.deps import get_current_superadmin, get_client_ip
from backend.app.models.user import User
from backend.app.services.audit_service import log_audit
from backend.app.services.settings_service import (
    load_system_settings,
    update_system_settings,
    get_runtime_setting,
)
from backend.app.services.backup_service import (
    get_backup_dir,
    create_backup,
    list_backups,
    delete_backup,
    rotate_backups,
    format_file_size,
    inspect_backup,
    restore_backup,
)

logger = logging.getLogger(__name__)

MAX_BACKUP_UPLOAD_BYTES = 100 * 1024 * 1024  # 100 MB limit for uploaded backup archives

router = APIRouter(prefix="/backups", tags=["Резервне копіювання та бекапи"])


class CreateBackupRequest(BaseModel):
    backup_type: Optional[str] = None
    type: Optional[str] = None
    notes: Optional[str] = Field(default="", max_length=255)
    note: Optional[str] = Field(default="", max_length=255)

    def get_backup_type(self) -> str:
        raw = (self.backup_type or self.type or "full").strip().lower()
        if raw in ("partial", "db_only"):
            return "partial"
        return "full"

    def get_notes(self) -> str:
        return (self.notes or self.note or "").strip()


class BackupSettingsUpdateRequest(BaseModel):
    backup_auto_enabled: Optional[bool] = None
    backup_schedule_time: Optional[str] = Field(default=None, pattern=r"^([01]\d|2[0-3]):([0-5]\d)(:[0-5]\d)?$")
    backup_frequency: Optional[str] = Field(default=None, pattern=r"^(daily|weekly)$")
    backup_retention_count: Optional[int] = Field(default=None, ge=1, le=100)
    backup_default_type: Optional[str] = Field(default=None, pattern=r"^(full|partial|db_only)$")


class RestoreBackupRequest(BaseModel):
    confirmation: str = Field(description="Must be 'ВІДНОВИТИ'")
    restore_files: bool = Field(default=True, description="Restore uploaded media files if present")


@router.get("", response_model=Dict[str, Any])
async def get_backups_list(
    current_user: User = Depends(get_current_superadmin),
):
    """Отримати список усіх наявних резервних копій (Лише для SuperAdmin)."""
    backups = list_backups()
    total_size_bytes = sum(b.get("size_bytes", 0) for b in backups)
    return {
        "count": len(backups),
        "total_count": len(backups),
        "total_size_bytes": total_size_bytes,
        "total_size_formatted": format_file_size(total_size_bytes),
        "backups": backups,
    }


@router.post("", response_model=Dict[str, Any], status_code=status.HTTP_201_CREATED)
async def trigger_manual_backup(
    payload: CreateBackupRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superadmin),
):
    """Створити нову резервну копію системи вручну (Лише для SuperAdmin)."""
    client_ip = get_client_ip(request)
    chosen_type = payload.get_backup_type()
    chosen_notes = payload.get_notes()

    manifest = await create_backup(
        session=db,
        backup_type=chosen_type,
        creator=current_user.login,
        creator_ip=client_ip,
        notes=chosen_notes,
    )
    return {
        **manifest,
        "message": f"{manifest.get('backup_type_ua', 'Резервну копію')} успішно створено!",
        "backup": manifest,
        "manifest": manifest,
    }


@router.get("/settings", response_model=Dict[str, Any])
async def get_backup_settings(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superadmin),
):
    """Отримати налаштування автоматичного створення бекапів."""
    settings_dict = await load_system_settings(db)
    raw_type = settings_dict.get("backup_default_type", "full")
    clean_type = "partial" if raw_type in ("partial", "db_only") else "full"
    data = {
        "backup_auto_enabled": settings_dict.get("backup_auto_enabled", False),
        "backup_schedule_time": settings_dict.get("backup_schedule_time", "03:00"),
        "backup_frequency": settings_dict.get("backup_frequency", "daily"),
        "backup_retention_count": settings_dict.get("backup_retention_count", 7),
        "backup_default_type": clean_type,
    }
    return {
        **data,
        "settings": data,
    }


@router.put("/settings", response_model=Dict[str, Any])
async def update_backup_settings(
    payload: BackupSettingsUpdateRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superadmin),
):
    """Оновити налаштування розкладу автоматичного створення бекапів."""
    update_data = {}
    if payload.backup_auto_enabled is not None:
        update_data["backup_auto_enabled"] = bool(payload.backup_auto_enabled)
    if payload.backup_schedule_time is not None:
        update_data["backup_schedule_time"] = payload.backup_schedule_time[:5]
    if payload.backup_frequency is not None:
        update_data["backup_frequency"] = payload.backup_frequency
    if payload.backup_retention_count is not None:
        update_data["backup_retention_count"] = payload.backup_retention_count
    if payload.backup_default_type is not None:
        update_data["backup_default_type"] = payload.backup_default_type

    if update_data:
        client_ip = get_client_ip(request)
        await update_system_settings(
            db=db,
            updates=update_data,
        )
        await log_audit(
            db=db,
            action="BACKUP_SETTINGS_UPDATE",
            entity_type="system_settings",
            entity_id="backups",
            user_id=current_user.id,
            details={"updated_settings": update_data},
            ip_address=client_ip
        )
        await db.commit()

    res = await get_backup_settings(db=db, current_user=current_user)
    return {
        **res,
        "message": "Налаштування автобекапу успішно збережено!"
    }


@router.get("/{filename}/download")
async def download_backup_file(
    filename: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superadmin),
):
    """Завантажити zip-архів резервної копії (Лише для SuperAdmin)."""
    safe_name = Path(filename).name
    if not safe_name.endswith(".zip") or not (safe_name.startswith("backup_") or safe_name.startswith("uploaded_")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Некоректне ім'я файлу резервної копії"
        )

    backup_dir = get_backup_dir()
    file_path = backup_dir / safe_name

    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Файл резервної копії не знайдено на сервері"
        )

    client_ip = get_client_ip(request)
    await log_audit(
        db=db,
        action="BACKUP_DOWNLOAD",
        entity_type="backup",
        entity_id=safe_name,
        user_id=current_user.id,
        details={"message": f"Завантажено архів резервної копії '{safe_name}'"},
        ip_address=client_ip
    )
    await db.commit()

    return FileResponse(
        path=str(file_path),
        media_type="application/zip",
        filename=safe_name,
        headers={"Content-Disposition": f'attachment; filename="{safe_name}"'}
    )


@router.get("/{filename}/inspect", response_model=Dict[str, Any])
async def inspect_backup_file(
    filename: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superadmin),
):
    """Отримати метадані та маніфест резервної копії перед відновленням (Лише для SuperAdmin)."""
    safe_name = Path(filename).name
    if not safe_name.endswith(".zip") or not (safe_name.startswith("backup_") or safe_name.startswith("uploaded_")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Некоректне ім'я файлу резервної копії"
        )

    backup_dir = get_backup_dir()
    file_path = backup_dir / safe_name
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Файл резервної копії не знайдено"
        )

    try:
        return inspect_backup(file_path)
    except Exception as e:
        logger.warning(f"Backup inspect failed for {safe_name}: {e}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Не вдалося прочитати маніфест резервної копії. Можливо, архів пошкоджено."
        )


@router.post("/{filename}/restore", response_model=Dict[str, Any])
async def restore_from_backup(
    filename: str,
    payload: RestoreBackupRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superadmin),
):
    """Відновити систему з наявної резервної копії на сервері (Лише для SuperAdmin)."""
    if payload.confirmation.strip().upper() != "ВІДНОВИТИ":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Для підтвердження відновлення введіть слово 'ВІДНОВИТИ'"
        )

    safe_name = Path(filename).name
    if not safe_name.endswith(".zip") or not (safe_name.startswith("backup_") or safe_name.startswith("uploaded_")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Некоректне ім'я файлу резервної копії"
        )

    backup_dir = get_backup_dir()
    file_path = backup_dir / safe_name
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Файл резервної копії не знайдено на сервері"
        )

    client_ip = get_client_ip(request)
    try:
        result = await restore_backup(
            session=db,
            zip_path=file_path,
            restore_files=payload.restore_files,
            creator=current_user.login,
            creator_ip=client_ip
        )
        return result
    except ValueError as ve:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(ve)
        )
    except Exception as e:
        logger.error(f"Error restoring backup {safe_name}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Внутрішня помилка під час відновлення системи з резервної копії"
        )


@router.post("/upload-restore", response_model=Dict[str, Any])
async def upload_and_restore_backup(
    request: Request,
    file: UploadFile = File(...),
    confirmation: str = Form(...),
    restore_files: bool = Form(True),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superadmin),
):
    """Завантажити файл архіву (.zip) з комп'ютера та відновити систему (Лише для SuperAdmin)."""
    if confirmation.strip().upper() != "ВІДНОВИТИ":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Для підтвердження відновлення введіть слово 'ВІДНОВИТИ'"
        )

    raw_filename = file.filename or "uploaded_backup.zip"
    if not raw_filename.endswith(".zip"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Підтримуються виключно архіви у форматі .zip"
        )

    backup_dir = get_backup_dir()
    timestamp_str = now_facility().strftime("%Y%m%d_%H%M%S")
    clean_base = Path(raw_filename).name.replace(" ", "_")
    target_name = f"uploaded_{timestamp_str}_{clean_base}"
    if not target_name.endswith(".zip"):
        target_name += ".zip"

    saved_path = backup_dir / target_name

    # Read uploaded file in chunks with strict size limit (100 MB)
    total_read = 0
    try:
        async with aiofiles.open(saved_path, "wb") as f:
            while True:
                chunk = await file.read(65536)
                if not chunk:
                    break
                total_read += len(chunk)
                if total_read > MAX_BACKUP_UPLOAD_BYTES:
                    await f.close()
                    saved_path.unlink(missing_ok=True)
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail="Розмір завантажуваного архіву перевищує допустимий ліміт (100 МБ)"
                    )
                await f.write(chunk)
    except HTTPException:
        raise
    except Exception as e:
        saved_path.unlink(missing_ok=True)
        logger.error(f"Error saving uploaded backup file: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Помилка збереження завантаженого файлу на сервері"
        )

    # Validate zip integrity (close handle before unlinking so Windows doesn't raise WinError 32)
    missing_export = False
    try:
        with zipfile.ZipFile(saved_path, "r") as zf:
            missing_export = "database_export.json" not in zf.namelist()
    except zipfile.BadZipFile:
        saved_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Файл пошкоджений або не є коректним ZIP-архівом"
        )
    if missing_export:
        saved_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="В архіві відсутній обов'язковий файл 'database_export.json'"
        )

    client_ip = get_client_ip(request)
    try:
        result = await restore_backup(
            session=db,
            zip_path=saved_path,
            restore_files=restore_files,
            creator=current_user.login,
            creator_ip=client_ip
        )
        return result
    except ValueError as ve:
        saved_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(ve)
        )
    except Exception as e:
        saved_path.unlink(missing_ok=True)
        logger.error(f"Error restoring uploaded backup {target_name}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Внутрішня помилка під час відновлення системи з завантаженої копії"
        )


@router.delete("/{filename}", response_model=Dict[str, Any])
async def remove_backup_file(
    filename: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superadmin),
):
    """Видалити архів резервної копії (Лише для SuperAdmin)."""
    client_ip = get_client_ip(request)
    try:
        success = await delete_backup(
            session=db,
            filename=filename,
            user_login=current_user.login,
            ip_address=client_ip,
        )
    except ValueError as ve:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(ve)
        )

    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Файл резервної копії не знайдено"
        )

    return {"status": "success", "message": f"Резервну копію '{filename}' успішно видалено"}
