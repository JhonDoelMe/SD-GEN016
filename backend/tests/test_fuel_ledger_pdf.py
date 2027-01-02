import datetime
import io
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image
from sqlalchemy import select

from backend.app.config import settings
from backend.app.models.facility import Facility
from backend.app.models.fuel import FuelReceipt, FuelStock
from backend.app.models.issued_report import IssuedReport
from backend.app.services.fuel_ledger_pdf_service import (
    MAX_LEDGER_RECEIPTS,
    _estimate_register_page_count,
    _load_receipt_image_jpeg,
    generate_fuel_receipt_ledger_pdf,
)
from backend.app.services.pdf_signing_service import ReportUidCollisionError, sign_and_register_pdf


def _make_sample_receipt_photo(tmp_dir: Path, rel_name: str, color=(20, 120, 220)) -> str:
    target_dir = tmp_dir / "receipts" / "2027" / "01"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / rel_name
    img = Image.new("RGB", (320, 480), color)
    exif = Image.Exif()
    exif[271] = "SecretCameraMake"
    img.save(target, format="JPEG", exif=exif.tobytes())
    return f"receipts/2027/01/{rel_name}"


@pytest.mark.asyncio
async def test_fuel_ledger_rbac(client, operator_auth, viewer_auth):
    client.cookies.clear()
    assert (await client.get("/api/v1/reports/export-fuel-ledger-pdf")).status_code == 401
    assert (await client.get("/api/v1/reports/export-fuel-ledger-pdf", headers=operator_auth)).status_code == 403
    assert (await client.get("/api/v1/reports/export-fuel-ledger-pdf", headers=viewer_auth)).status_code == 403


@pytest.mark.asyncio
async def test_fuel_ledger_pdf_generation_filters_and_public_verify(
    client, superadmin_auth, db_session, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    photo_rel = _make_sample_receipt_photo(tmp_path, "rec1.jpg")

    f1 = (await db_session.execute(select(Facility).where(Facility.id == 1))).scalar_one()
    f2 = Facility(name="Філія Львів", address="Львів", timezone="Europe/Kyiv")
    db_session.add(f2)
    await db_session.flush()

    s1 = (await db_session.execute(select(FuelStock).where(FuelStock.facility_id == f1.id))).scalars().first()
    s2 = FuelStock(facility_id=f2.id, name="Склад Львів", fuel_type="А-95", current_balance_l=50.0, is_active=True)
    db_session.add(s2)
    await db_session.flush()

    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    db_session.add_all([
        # Facility 1 receipt WITH photo (legacy facility_id=None, linked via stock_id=s1.id)
        FuelReceipt(
            facility_id=None, stock_id=s1.id, user_id=1,
            liters=40.0, cost_total=2200.0, price_per_liter=55.0,
            receipt_number="FL-WITH-PHOTO", driver_name="Водій 1",
            fuel_type="А-95", fuel_provider="wog", photo_path=photo_rel,
            created_at=now - datetime.timedelta(days=2),
        ),
        # Facility 1 receipt WITHOUT photo
        FuelReceipt(
            facility_id=f1.id, stock_id=s1.id, user_id=1,
            liters=20.0, cost_total=1100.0, price_per_liter=55.0,
            receipt_number="FL-NO-PHOTO", driver_name="Водій 2",
            fuel_type="А-95", fuel_provider="okko", photo_path=None,
            created_at=now - datetime.timedelta(days=1),
        ),
        # Facility 2 receipt
        FuelReceipt(
            facility_id=f2.id, stock_id=s2.id, user_id=1,
            liters=30.0, cost_total=1650.0, price_per_liter=55.0,
            receipt_number="FL-LVIV", driver_name="Водій 3",
            fuel_type="А-95", fuel_provider="upg", photo_path=None,
            created_at=now - datetime.timedelta(days=1),
        ),
    ])
    await db_session.commit()

    # Invalid per_page, dates, and missing facility
    assert (await client.get("/api/v1/reports/export-fuel-ledger-pdf?per_page=3", headers=superadmin_auth)).status_code == 422
    assert (await client.get("/api/v1/reports/export-fuel-ledger-pdf?start_date=bad-date", headers=superadmin_auth)).status_code == 400
    assert (await client.get("/api/v1/reports/export-fuel-ledger-pdf?start_date=2027-02-01&end_date=2026-01-01", headers=superadmin_auth)).status_code == 400
    assert (await client.get("/api/v1/reports/export-fuel-ledger-pdf?facility_id=99999", headers=superadmin_auth)).status_code == 404

    # All receipts on Facility 1 (includes legacy facility_id=None, excludes Facility 2)
    r_f1 = await client.get(
        f"/api/v1/reports/export-fuel-ledger-pdf?facility_id={f1.id}&per_page=2&grayscale=false&include_without_photo=true",
        headers=superadmin_auth,
    )
    assert r_f1.status_code == 200
    assert r_f1.content.startswith(b"%PDF-")
    assert r_f1.headers.get("x-report-signed") in ("pades", "sha256-only")
    uid1 = r_f1.headers["x-report-uid"]
    assert uid1.startswith("FL-")
    ir1 = (await db_session.execute(select(IssuedReport).where(IssuedReport.report_uid == uid1))).scalar_one()
    s_json1 = json.loads(ir1.summary_json)
    assert ir1.report_type == "FUEL_LEDGER_PDF"
    assert ir1.facility_id == f1.id
    assert s_json1["total_receipts"] == 2
    assert s_json1["with_photo"] == 1
    assert s_json1["total_liters"] == 60.0

    # Public verify hides login & financial cost
    ver = (await client.get(f"/api/v1/reports/verify/{uid1}")).json()["report"]
    assert "superadmin" not in ver["issued_by"].lower()
    assert "total_cost_uah" not in ver["summary"]

    # Only with photo + grayscale + 1 per page
    r_photo = await client.get(
        f"/api/v1/reports/export-fuel-ledger-pdf?facility_id={f1.id}&per_page=1&grayscale=true&include_without_photo=false",
        headers=superadmin_auth,
    )
    assert r_photo.status_code == 200
    uid2 = r_photo.headers["x-report-uid"]
    ir2 = (await db_session.execute(select(IssuedReport).where(IssuedReport.report_uid == uid2))).scalar_one()
    s_json2 = json.loads(ir2.summary_json)
    assert s_json2["total_receipts"] == 1
    assert s_json2["with_photo"] == 1
    assert s_json2["grayscale"] is True
    assert s_json2["per_page"] == 1

    # All-facilities scope
    r_all = await client.get("/api/v1/reports/export-fuel-ledger-pdf", headers=superadmin_auth)
    assert r_all.status_code == 200
    uid3 = r_all.headers["x-report-uid"]
    ir3 = (await db_session.execute(select(IssuedReport).where(IssuedReport.report_uid == uid3))).scalar_one()
    assert ir3.facility_id is None
    assert ir3.facility_name == "Усі об'єкти"
    assert json.loads(ir3.summary_json)["total_receipts"] == 3


def test_fuel_ledger_image_security_grayscale_and_exif_strip(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    photo_rel = _make_sample_receipt_photo(tmp_path, "exif_test.jpg")

    # Outside receipts/ directory must be blocked
    secret_file = tmp_path / "avatars" / "secret.jpg"
    secret_file.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (50, 50), (255, 0, 0)).save(secret_file, format="JPEG")
    assert _load_receipt_image_jpeg("avatars/secret.jpg") is None
    assert _load_receipt_image_jpeg("../avatars/secret.jpg") is None
    assert _load_receipt_image_jpeg("../../etc/passwd") is None
    assert _load_receipt_image_jpeg("receipts/2027/01/missing.webp") is None

    # Valid photo in grayscale loses EXIF and becomes L-mode JPEG
    loaded = _load_receipt_image_jpeg(photo_rel, grayscale=True)
    assert loaded is not None
    jpeg_bytes, w, h = loaded
    assert w > 0 and h > 0
    with Image.open(io.BytesIO(jpeg_bytes)) as out_img:
        assert out_img.mode == "L"
        assert len(out_img.getexif()) == 0


@pytest.mark.asyncio
async def test_fuel_ledger_max_limit_and_uid_collision_retry(db_session):
    f1 = (await db_session.execute(select(Facility).where(Facility.id == 1))).scalar_one()
    s1 = (await db_session.execute(select(FuelStock).where(FuelStock.facility_id == f1.id))).scalars().first()
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

    # UID collision retry works cleanly with 0 receipts
    calls = {"n": 0}
    real_fn = sign_and_register_pdf

    async def flaky_sign(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ReportUidCollisionError("collision")
        return await real_fn(*args, **kwargs)

    with patch("backend.app.services.fuel_ledger_pdf_service.sign_and_register_pdf", side_effect=flaky_sign):
        signed = await generate_fuel_receipt_ledger_pdf(
            db=db_session, facility_id=f1.id, start_date=None, end_date=None, issued_by="Test User"
        )
    assert calls["n"] == 2
    assert signed.pdf_bytes.startswith(b"%PDF-")

    # Exceeding MAX_LEDGER_RECEIPTS raises ValueError -> HTTP 400
    for i in range(MAX_LEDGER_RECEIPTS + 1):
        db_session.add(FuelReceipt(
            facility_id=f1.id, stock_id=s1.id, user_id=1,
            liters=1.0, cost_total=55.0, price_per_liter=55.0,
            receipt_number=f"BULK-{i}", driver_name="D", fuel_type="А-95",
            created_at=now - datetime.timedelta(minutes=i),
        ))
    await db_session.commit()

    with pytest.raises(ValueError, match="Занадто багато чеків"):
        await generate_fuel_receipt_ledger_pdf(
            db=db_session, facility_id=f1.id, start_date=None, end_date=None, issued_by="Test User"
        )


def test_estimate_register_page_count():
    # first_cap = int((186 - (46 + 6.5)) // 5.8) + 1 = 24; cont_cap = int((186 - (18 + 6.5)) // 5.8) + 1 = 28
    assert _estimate_register_page_count(0) == 1
    assert _estimate_register_page_count(1) == 1
    assert _estimate_register_page_count(24) == 1
    assert _estimate_register_page_count(25) == 2
    assert _estimate_register_page_count(100) == 4
