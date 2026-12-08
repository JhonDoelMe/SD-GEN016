import hashlib
from unittest.mock import AsyncMock, patch
import pytest
from sqlalchemy import select

from backend.app.models.issued_report import IssuedReport
from backend.app.services.email_service import send_weekly_digest_email
from backend.app.services.pdf_signing_service import clear_seal_cache


@pytest.mark.asyncio
async def test_export_pdf_has_pades_seal_and_verifies_ok_and_detects_tampering(
    client, superadmin_auth, db_session
):
    clear_seal_cache()

    res = await client.get("/api/v1/reports/export-pdf", headers=superadmin_auth)
    assert res.status_code == 200
    assert res.content.startswith(b"%PDF-")

    report_uid = res.headers.get("x-report-uid")
    report_sha256 = res.headers.get("x-report-sha256")
    assert report_uid and report_uid.startswith("SD-")
    assert report_sha256 == hashlib.sha256(res.content).hexdigest()

    # Check DB registry
    rec = (
        await db_session.execute(
            select(IssuedReport).where(IssuedReport.report_uid == report_uid)
        )
    ).scalar_one_or_none()
    assert rec is not None
    assert rec.sha256_hash == report_sha256
    assert rec.signed_pades is True

    # 1. Public metadata lookup by UID (no auth required)
    meta_res = await client.get(f"/api/v1/reports/verify/{report_uid}")
    assert meta_res.status_code == 200
    meta_json = meta_res.json()
    assert meta_json["found"] is True
    assert meta_json["report"]["report_uid"] == report_uid
    assert meta_json["report"]["sha256_hash"] == report_sha256

    # 2. Public HTML verification portal
    html_res = await client.get(f"/verify/{report_uid}")
    assert html_res.status_code == 200
    assert report_uid in html_res.text
    assert "text/html" in html_res.headers.get("content-type", "")

    # 3. Byte-level + PAdES verification of untouched PDF -> VALID
    ver_ok = await client.post(
        "/api/v1/reports/verify-file",
        files={"file": ("report.pdf", res.content, "application/pdf")},
        data={"report_uid": report_uid},
    )
    assert ver_ok.status_code == 200
    ver_ok_json = ver_ok.json()
    assert ver_ok_json["status"] == "VALID"
    assert ver_ok_json["verified"] is True
    assert ver_ok_json["pades"]["has_signature"] is True
    assert ver_ok_json["pades"]["intact"] is True
    assert ver_ok_json["pades"]["valid"] is True

    # 4. Tamper with 1 byte inside PDF -> TAMPERED (with UID and without UID)
    tampered = res.content[:120] + (b"X" if res.content[120:121] != b"X" else b"Y") + res.content[121:]
    ver_bad_uid = await client.post(
        "/api/v1/reports/verify-file",
        files={"file": ("tampered.pdf", tampered, "application/pdf")},
        data={"report_uid": report_uid},
    )
    assert ver_bad_uid.status_code == 200
    assert ver_bad_uid.json()["status"] == "TAMPERED"
    assert ver_bad_uid.json()["verified"] is False

    ver_bad_no_uid = await client.post(
        "/api/v1/reports/verify-file",
        files={"file": ("tampered.pdf", tampered, "application/pdf")},
    )
    assert ver_bad_no_uid.status_code == 200
    assert ver_bad_no_uid.json()["status"] == "TAMPERED"
    assert ver_bad_no_uid.json()["verified"] is False

    # 5. Non-PDF upload rejected
    bad_file = await client.post(
        "/api/v1/reports/verify-file",
        files={"file": ("not_pdf.txt", b"hello world", "text/plain")},
    )
    assert bad_file.status_code == 400


@pytest.mark.asyncio
async def test_weekly_report_format_setting_and_manual_send_pdf_default(
    client, superadmin_auth
):
    # Default format must be 'pdf'
    s_res = await client.get("/api/v1/system/settings", headers=superadmin_auth)
    assert s_res.status_code == 200
    assert s_res.json().get("email_weekly_report_format", "pdf") == "pdf"

    # Reject invalid format
    bad_res = await client.put(
        "/api/v1/system/settings",
        headers=superadmin_auth,
        json={"email_weekly_report_format": "csv"},
    )
    assert bad_res.status_code == 422

    # Manual send with default 'pdf' format attaches only .pdf with seal metadata
    captured = {}

    async def fake_send_weekly(**kwargs):
        captured.clear()
        captured.update(kwargs)
        return {"status": "ok", "sent": 1}

    with patch("backend.app.services.email_service.send_weekly_digest_email", side_effect=fake_send_weekly):
        send_res = await client.post(
            "/api/v1/system/email/weekly-digest/send?recipient=director@example.com",
            headers=superadmin_auth,
        )
        assert send_res.status_code == 200
        assert captured.get("pdf_bytes", b"").startswith(b"%PDF-")
        assert captured.get("excel_bytes") is None
        assert captured.get("report_uid", "").startswith("SD-")
        assert captured.get("verify_url", "").endswith(captured["report_uid"])

    # Switch to 'both' and verify both PDF and Excel are attached
    upd = await client.put(
        "/api/v1/system/settings",
        headers=superadmin_auth,
        json={"email_weekly_report_format": "both"},
    )
    assert upd.status_code == 200

    with patch("backend.app.services.email_service.send_weekly_digest_email", side_effect=fake_send_weekly):
        send_both = await client.post(
            "/api/v1/system/email/weekly-digest/send?recipient=director@example.com",
            headers=superadmin_auth,
        )
        assert send_both.status_code == 200
        assert captured.get("pdf_bytes", b"").startswith(b"%PDF-")
        assert captured.get("excel_bytes") is not None and len(captured["excel_bytes"]) > 100

    # Reset back to 'pdf'
    await client.put(
        "/api/v1/system/settings",
        headers=superadmin_auth,
        json={"email_weekly_report_format": "pdf"},
    )


@pytest.mark.asyncio
async def test_send_weekly_digest_email_attachments_and_seal_html():
    with patch("backend.app.services.email_service._send_personalized_email", new_callable=AsyncMock) as mock_send:
        mock_send.return_value = {"status": "ok"}
        await send_weekly_digest_email(
            recipients=["test@example.com"],
            pdf_bytes=b"%PDF-1.4 fake",
            period_label="01.12.2026 — 08.12.2026",
            report_uid="SD-20261208-TEST9999",
            report_sha256="abcdef1234567890" * 4,
            verify_url="https://sdgen.pp.ua/verify/SD-20261208-TEST9999",
        )
        assert mock_send.await_count == 1
        call_kwargs = mock_send.call_args.kwargs
        attachments = call_kwargs["attachments"]
        assert len(attachments) == 1
        assert attachments[0]["subtype"] == "pdf"
        assert attachments[0]["filename"].endswith(".pdf")
        assert "SD-20261208-TEST9999" in call_kwargs["content_html"]
        assert "https://sdgen.pp.ua/verify/SD-20261208-TEST9999" in call_kwargs["content_html"]
