"""Fuel receipt photo validation, optimization (WebP), and safe storage service."""

from __future__ import annotations

import asyncio
import datetime
import io
import os
import time
import uuid
from pathlib import Path
from typing import Optional

from fastapi import HTTPException, UploadFile, status
from PIL import Image, ImageOps, UnidentifiedImageError

from backend.app.config import settings

MAX_RECEIPT_PHOTO_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_RECEIPT_PHOTO_PIXELS = 36_000_000  # 6000 x 6000 max pixel budget against decompression bombs
MAX_RECEIPT_DIMENSION = 1600  # Preserve readability of receipt text while keeping file ~150-250 KB
ALLOWED_RECEIPT_FORMATS = {"JPEG", "PNG", "WEBP", "GIF", "BMP"}


def _process_and_write_receipt_photo_sync(raw_bytes: bytes, receipt_id: int) -> str:
    """Validate raster image bytes, scale down preserving aspect ratio to WebP, and write under UPLOAD_DIR/receipts/YYYY/MM."""
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            if (img.format or "").upper() not in ALLOWED_RECEIPT_FORMATS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Непідтримуваний формат зображення. Дозволено JPEG, PNG, WebP або GIF.",
                )
            width, height = img.size
            if width <= 0 or height <= 0 or (width * height) > MAX_RECEIPT_PHOTO_PIXELS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Роздільна здатність зображення перевищує допустимий ліміт.",
                )
            transposed = ImageOps.exif_transpose(img)
            if transposed.mode not in ("RGB", "RGBA"):
                transposed = transposed.convert("RGB")
            elif transposed.mode == "RGBA":
                bg = Image.new("RGB", transposed.size, (255, 255, 255))
                bg.paste(transposed, mask=transposed.split()[3])
                transposed = bg

            transposed.thumbnail((MAX_RECEIPT_DIMENSION, MAX_RECEIPT_DIMENSION), Image.Resampling.LANCZOS)

            now = datetime.datetime.now(datetime.timezone.utc)
            rel_dir = Path("receipts") / f"{now.year:04d}" / f"{now.month:02d}"
            uploads_root = Path(settings.UPLOAD_DIR).resolve()
            target_dir = (uploads_root / rel_dir).resolve()
            if not target_dir.is_relative_to(uploads_root):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Некоректний шлях збереження фото чека.",
                )
            target_dir.mkdir(parents=True, exist_ok=True)

            filename = f"receipt_{receipt_id}_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}.webp"
            target_path = (target_dir / filename).resolve()
            if not target_path.is_relative_to(uploads_root):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Некоректний шлях збереження фото чека.",
                )

            tmp_path = target_path.with_suffix(".tmp")
            try:
                transposed.save(tmp_path, format="WEBP", quality=84, method=4)
                os.replace(tmp_path, target_path)
            except OSError as exc:
                tmp_path.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Помилка запису файлу фото чека на диск.",
                ) from exc
            return f"{rel_dir.as_posix()}/{filename}"
    except HTTPException:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Не вдалося обробити зображення. Завантажте коректний файл JPEG, PNG або WebP.",
        ) from exc


async def save_receipt_photo(upload: UploadFile, receipt_id: int) -> str:
    """Read, validate, and store a fuel receipt photo safely as optimized WebP."""
    chunks = []
    total = 0
    while True:
        chunk = await upload.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_RECEIPT_PHOTO_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Розмір файлу фото чека перевищує 10 МБ.",
            )
        chunks.append(chunk)
    raw = b"".join(chunks)
    if not raw:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Файл зображення порожній.",
        )
    return await asyncio.to_thread(_process_and_write_receipt_photo_sync, raw, receipt_id)


def resolve_receipt_photo_path(rel_path: Optional[str]) -> Optional[Path]:
    """Safely resolves a stored receipt photo path inside UPLOAD_DIR/receipts."""
    if not rel_path:
        return None
    try:
        uploads_root = Path(settings.UPLOAD_DIR).resolve()
        receipts_root = (uploads_root / "receipts").resolve()
        target = (uploads_root / rel_path.lstrip("/")).resolve()
        if not target.is_relative_to(receipts_root):
            return None
        if target.is_file():
            return target
    except Exception:
        return None
    return None


def delete_receipt_photo_file(rel_path: Optional[str]) -> None:
    """Safely delete an existing receipt photo file inside UPLOAD_DIR/receipts."""
    target = resolve_receipt_photo_path(rel_path)
    if target is not None:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
