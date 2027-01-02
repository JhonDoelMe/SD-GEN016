"""Regression tests for TZ #18 file upload / storage / file access audit fixes."""

from __future__ import annotations

import asyncio
import io
from unittest.mock import patch

import pytest
from fastapi import HTTPException, UploadFile
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from backend.app.config import settings
from backend.app.core.security import create_access_token, get_password_hash
from backend.app.database import Base, get_db
from backend.app.main import app
from backend.app.models.facility import Facility
from backend.app.models.fuel import FuelReceipt, FuelStock
from backend.app.models.user import Role, User
from backend.app.services import avatar_service, receipt_photo_service


def _png_bytes(w: int = 32, h: int = 32) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (10, 120, 220)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def env(tmp_path, monkeypatch):
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(upload_dir))

    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SessionLocal = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    async def _seed():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with SessionLocal() as db:
            db.add_all([Facility(id=1, name="F1"), Facility(id=2, name="F2")])
            r_op = Role(id=2, name="operator")
            db.add(r_op)
            await db.flush()
            pw = get_password_hash("Pass12345!")
            u_super = User(
                id=1, login="super", email="s@t.local", password_hash=pw,
                full_name="Super", is_active=True, is_superadmin=True, facility_id=1,
            )
            u_op1 = User(
                id=3, login="op1", email="o1@t.local", password_hash=pw,
                full_name="Op1", is_active=True, is_superadmin=False, facility_id=1,
            )
            u_op1.roles.append(r_op)
            db.add_all([u_super, u_op1])
            db.add_all([
                FuelStock(id=1, name="S1", fuel_type="DIESEL", current_balance_l=50.0, facility_id=1),
                FuelStock(id=2, name="S2", fuel_type="DIESEL", current_balance_l=50.0, facility_id=2),
            ])
            await db.flush()

            rec_dir = upload_dir / "receipts" / "2027" / "01"
            rec_dir.mkdir(parents=True, exist_ok=True)
            for name in ("r1.webp", "r2.webp", "r3.webp"):
                Image.new("RGB", (8, 8), (0, 200, 0)).save(rec_dir / name, format="WEBP")

            db.add_all([
                FuelReceipt(
                    id=1, stock_id=1, facility_id=1, user_id=1, fuel_type="DIESEL",
                    liters=10.0, price_per_liter=50.0, cost_total=500.0,
                    driver_name="D1", receipt_number="R-1",
                    photo_path="receipts/2027/01/r1.webp",
                ),
                FuelReceipt(
                    id=2, stock_id=2, facility_id=2, user_id=1, fuel_type="DIESEL",
                    liters=10.0, price_per_liter=50.0, cost_total=500.0,
                    driver_name="D2", receipt_number="R-2",
                    photo_path="receipts/2027/01/r2.webp",
                ),
                FuelReceipt(
                    id=3, stock_id=1, facility_id=None, user_id=1, fuel_type="DIESEL",
                    liters=10.0, price_per_liter=50.0, cost_total=500.0,
                    driver_name="D3", receipt_number="R-3",
                    photo_path="receipts/2027/01/r3.webp",
                ),
            ])
            await db.commit()

    asyncio.run(_seed())

    async def _override_db():
        async with SessionLocal() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db
    client = TestClient(app, raise_server_exceptions=False)
    try:
        yield {"client": client, "upload_dir": upload_dir}
    finally:
        app.dependency_overrides.clear()
        asyncio.run(engine.dispose())


def _hdr(uid: int, login: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token({'sub': str(uid), 'login': login})}"}


def test_k1_avatar_upload_cleans_up_orphan_on_db_commit_error(env):
    upload_dir = env["upload_dir"]
    with patch.object(AsyncSession, "commit", side_effect=RuntimeError("boom")):
        r = env["client"].post(
            "/api/v1/auth/me/avatar",
            headers=_hdr(1, "super"),
            files={"file": ("a.png", _png_bytes(), "image/png")},
        )
    assert r.status_code == 500
    avatars = list((upload_dir / "avatars").glob("*")) if (upload_dir / "avatars").exists() else []
    assert avatars == []


def test_k2_same_ms_filenames_do_not_collide(env):
    raw = _png_bytes()
    with patch("backend.app.services.avatar_service.time.time", return_value=1700000000.123):
        a1 = avatar_service._process_and_write_avatar_sync(raw, 7)
        a2 = avatar_service._process_and_write_avatar_sync(raw, 7)
    assert a1 != a2

    with patch("backend.app.services.receipt_photo_service.time.time", return_value=1700000000.123):
        r1 = receipt_photo_service._process_and_write_receipt_photo_sync(raw, 9)
        r2 = receipt_photo_service._process_and_write_receipt_photo_sync(raw, 9)
    assert r1 != r2


def test_k3_system_update_upload_rejects_oversized_streaming(env):
    with patch("backend.app.services.system_update_service.detect_deployment_mode", return_value={"can_self_update": True}):
        big = io.BytesIO(b"Z" * (50 * 1024 * 1024 + 1024))
        r = env["client"].post(
            "/api/v1/system/update/upload",
            headers=_hdr(1, "super"),
            files={"file": ("update.zip", big, "application/zip")},
        )
    assert r.status_code == 413


def test_k4_uploads_blocks_disallowed_subdirs_and_active_extensions(env):
    upload_dir = env["upload_dir"]
    (upload_dir / "arbitrary.html").write_text("<h1>x</h1>", encoding="utf-8")
    (upload_dir / "avatars").mkdir(parents=True, exist_ok=True)
    (upload_dir / "avatars" / "bad.svg").write_text("<svg></svg>", encoding="utf-8")
    Image.new("RGB", (8, 8), (1, 2, 3)).save(upload_dir / "avatars" / "ok.webp", format="WEBP")

    c = env["client"]
    h = _hdr(3, "op1")
    assert c.get("/uploads/arbitrary.html", headers=h).status_code == 404
    assert c.get("/uploads/avatars/bad.svg", headers=h).status_code == 404
    assert c.get("/uploads/avatars/ok.webp", headers=h).status_code == 200


def test_k5_uploads_receipt_fallback_to_stock_facility_id(env):
    c = env["client"]
    h_op1 = _hdr(3, "op1")
    assert c.get("/uploads/receipts/2027/01/r1.webp", headers=h_op1).status_code == 200
    assert c.get("/uploads/receipts/2027/01/r2.webp", headers=h_op1).status_code == 403
    # receipt #3 has facility_id=None, stock.facility_id=1 -> now matches /api behavior (200)
    assert c.get("/uploads/receipts/2027/01/r3.webp", headers=h_op1).status_code == 200


def test_receipt_oversize_returns_413_and_fs_error_returns_500(env):
    big = UploadFile(filename="r.png", file=io.BytesIO(b"x" * (receipt_photo_service.MAX_RECEIPT_PHOTO_BYTES + 1)))
    with pytest.raises(HTTPException) as ei:
        asyncio.run(receipt_photo_service.save_receipt_photo(big, 1))
    assert ei.value.status_code == 413

    raw = _png_bytes()
    with patch("PIL.Image.Image.save", side_effect=OSError("disk full")):
        with pytest.raises(HTTPException) as ei_fs:
            avatar_service._process_and_write_avatar_sync(raw, 1)
    assert ei_fs.value.status_code == 500
    assert list((env["upload_dir"] / "avatars").glob("*.tmp")) == []
