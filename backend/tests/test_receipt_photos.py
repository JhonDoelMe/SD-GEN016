import io
import pytest
from httpx import AsyncClient
from PIL import Image


def _make_sample_jpeg_bytes(width: int = 2400, height: int = 1200) -> bytes:
    img = Image.new("RGB", (width, height), color=(240, 240, 240))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_fuel_receipt_photo_upload_view_replace_delete(
    client: AsyncClient,
    superadmin_auth: dict,
    operator_auth: dict,
):
    # 1. Create a fuel receipt (without photo — photo is optional)
    stocks_res = await client.get("/api/v1/fuel/stocks?facility_id=1", headers=superadmin_auth)
    assert stocks_res.status_code == 200
    stocks = stocks_res.json()
    assert len(stocks) >= 1
    stock_id = stocks[0]["id"]

    rec_res = await client.post(
        "/api/v1/fuel/receipt",
        json={
            "facility_id": 1,
            "stock_id": stock_id,
            "fuel_provider": "wog",
            "liters": 20.0,
            "cost_total": 1100.0,
            "driver_name": "Тестовий Водій",
            "receipt_number": "CHK-PHOTO-001",
            "comment": "Тест фото чека",
        },
        headers=superadmin_auth,
    )
    assert rec_res.status_code == 201
    rec = rec_res.json()
    receipt_id = rec["id"]
    assert rec["has_photo"] is False
    assert rec["photo_url"] is None

    # 2. Getting photo before upload -> 404
    res_missing = await client.get(f"/api/v1/fuel/receipts/{receipt_id}/photo", headers=superadmin_auth)
    assert res_missing.status_code == 404

    # 3. Reject invalid non-image payload
    res_bad = await client.post(
        f"/api/v1/fuel/receipts/{receipt_id}/photo",
        files={"file": ("fake.jpg", b"not-an-image", "image/jpeg")},
        headers=superadmin_auth,
    )
    assert res_bad.status_code == 400

    # 4. Upload large JPEG -> auto-resized to <=1600px WebP
    jpeg_bytes = _make_sample_jpeg_bytes(2400, 1200)
    res_up = await client.post(
        f"/api/v1/fuel/receipts/{receipt_id}/photo",
        files={"file": ("check.jpg", jpeg_bytes, "image/jpeg")},
        headers=superadmin_auth,
    )
    assert res_up.status_code == 200
    up_data = res_up.json()
    assert up_data["has_photo"] is True
    assert up_data["photo_url"] == f"/api/v1/fuel/receipts/{receipt_id}/photo"

    # 5. Unauthenticated GET (clear auth cookie set by fixtures) -> 401/403
    client.cookies.clear()
    res_unauth = await client.get(f"/api/v1/fuel/receipts/{receipt_id}/photo")
    assert res_unauth.status_code in (401, 403)

    # 6. Authorized GET (operator with fuel:view on facility 1) -> 200 WebP <= 1600px
    res_get = await client.get(f"/api/v1/fuel/receipts/{receipt_id}/photo", headers=operator_auth)
    assert res_get.status_code == 200
    assert "image/webp" in res_get.headers.get("content-type", "")
    with Image.open(io.BytesIO(res_get.content)) as saved_img:
        assert saved_img.format == "WEBP"
        assert max(saved_img.size) <= 1600
        assert saved_img.size == (1600, 800)

    # 7. Another non-admin user (operator) cannot delete superadmin's receipt photo -> 403
    res_del_forbidden = await client.delete(
        f"/api/v1/fuel/receipts/{receipt_id}/photo", headers=operator_auth
    )
    assert res_del_forbidden.status_code == 403

    # 8. Superadmin deletes photo -> 200 and GET returns 404
    res_del = await client.delete(
        f"/api/v1/fuel/receipts/{receipt_id}/photo", headers=superadmin_auth
    )
    assert res_del.status_code == 200
    assert res_del.json()["has_photo"] is False
    assert res_del.json()["photo_url"] is None

    res_after_del = await client.get(
        f"/api/v1/fuel/receipts/{receipt_id}/photo", headers=superadmin_auth
    )
    assert res_after_del.status_code == 404
