import datetime
from typing import Any, Dict, Optional
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.database import get_db
from backend.app.core.timezone import now_facility
from backend.app.models.issued_report import IssuedReport
from backend.app.models.user import User
from backend.app.schemas.report import OperationalReportOut
from backend.app.api.deps import (
    require_permission,
    verify_facility_access,
    verify_generator_facility_access,
)
from backend.app.services.report_service import (
    generate_operational_report,
    generate_excel_report,
    parse_report_dt,
    validate_report_date_range,
)
from backend.app.services.pdf_report_service import generate_signed_pdf_report
from backend.app.services.fuel_ledger_pdf_service import generate_fuel_receipt_ledger_pdf
from backend.app.services.pdf_signing_service import serialize_issued_report, verify_pdf_file

router = APIRouter(prefix="/reports", tags=["Звітність"])


@router.get("/summary", response_model=OperationalReportOut)
async def get_report_summary(
    generator_id: Optional[int] = None,
    facility_id: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("reports:view"))
):
    eff_facility_id = verify_facility_access(current_user, facility_id)
    await verify_generator_facility_access(db, current_user, generator_id)
    start_dt = parse_report_dt(start_date, is_end=False)
    end_dt = parse_report_dt(end_date, is_end=True)
    validate_report_date_range(start_dt, end_dt)

    return await generate_operational_report(
        db=db,
        generator_id=generator_id,
        facility_id=eff_facility_id,
        start_date=start_dt,
        end_date=end_dt
    )


@router.get("/export")
async def export_report(
    current_user: User = Depends(require_permission("reports:export"))
):
    """
    Експорт CSV вимкнено за бізнес-вимогами.
    Система підтримує виключно багатосторінковий експорт у форматі Excel (.xlsx).
    """
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Експорт у форматі CSV вимкнено. Система підтримує виключно експорт у форматі Excel (.xlsx). Будь ласка, використовуйте /api/v1/reports/export-excel"
    )


@router.get("/export-excel")
async def export_excel_report(
    generator_id: Optional[int] = None,
    facility_id: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("reports:export"))
):
    """Експорт детального багатосторінкового звіту в Excel (.xlsx)"""
    eff_facility_id = verify_facility_access(current_user, facility_id)
    await verify_generator_facility_access(db, current_user, generator_id)
    start_dt = parse_report_dt(start_date, is_end=False)
    end_dt = parse_report_dt(end_date, is_end=True)
    validate_report_date_range(start_dt, end_dt)

    excel_bytes = await generate_excel_report(
        db=db,
        generator_id=generator_id,
        facility_id=eff_facility_id,
        start_date=start_dt,
        end_date=end_dt
    )

    date_str = now_facility().strftime("%Y%m%d_%H%M%S")
    filename = f"ServiceDesk_Report_{date_str}.xlsx"

    return Response(
        content=excel_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"'
        }
    )


@router.get("/export-pdf")
async def export_pdf_report(
    generator_id: Optional[int] = None,
    facility_id: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("reports:export"))
):
    """Експорт детального багатосторінкового звіту у форматі PDF (A4 Landscape)"""
    eff_facility_id = verify_facility_access(current_user, facility_id)
    await verify_generator_facility_access(db, current_user, generator_id)
    start_dt = parse_report_dt(start_date, is_end=False)
    end_dt = parse_report_dt(end_date, is_end=True)
    validate_report_date_range(start_dt, end_dt)

    issued_by = f"{current_user.full_name} ({current_user.login})" if current_user.full_name else current_user.login
    signed = await generate_signed_pdf_report(
        db=db,
        generator_id=generator_id,
        facility_id=eff_facility_id,
        start_date=start_dt,
        end_date=end_dt,
        issued_by=issued_by,
        report_type="OPERATIONAL_PDF",
    )

    date_str = now_facility().strftime("%Y%m%d_%H%M%S")
    filename = f"ServiceDesk_Report_{date_str}.pdf"

    return Response(
        content=signed.pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Report-UID": signed.report_uid,
            "X-Report-SHA256": signed.sha256_hash,
            "X-Report-Signed": "pades" if signed.signed_pades else "sha256-only",
        }
    )


@router.get("/export-fuel-ledger-pdf")
async def export_fuel_ledger_pdf(
    facility_id: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    per_page: int = Query(2, ge=1, le=2),
    grayscale: bool = False,
    include_without_photo: bool = True,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("reports:export")),
):
    """Експорт Журналу приходів палива (касова книга) з фото чеків у форматі PDF (A4 Альбом)."""
    eff_facility_id = verify_facility_access(current_user, facility_id)
    start_dt = parse_report_dt(start_date, is_end=False)
    end_dt = parse_report_dt(end_date, is_end=True)
    validate_report_date_range(start_dt, end_dt)

    issued_by = f"{current_user.full_name} ({current_user.login})" if current_user.full_name else current_user.login
    try:
        signed = await generate_fuel_receipt_ledger_pdf(
            db=db,
            facility_id=eff_facility_id,
            start_date=start_dt,
            end_date=end_dt,
            issued_by=issued_by,
            per_page=per_page,
            grayscale=bool(grayscale),
            include_without_photo=bool(include_without_photo),
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    date_str = now_facility().strftime("%Y%m%d_%H%M%S")
    filename = f"Fuel_Receipts_Ledger_{date_str}.pdf"
    return Response(
        content=signed.pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Report-UID": signed.report_uid,
            "X-Report-SHA256": signed.sha256_hash,
            "X-Report-Signed": "pades" if signed.signed_pades else "sha256-only",
        }
    )


@router.get("/verify/{report_uid}")
async def verify_report_by_uid(
    report_uid: str,
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Публічна перевірка реквізитів виданого PDF-звіту за унікальним кодом документа (QR-код)."""
    clean_uid = (report_uid or "").strip()
    if not clean_uid or len(clean_uid) > 40:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Некоректний код документа")

    res = await db.execute(select(IssuedReport).where(IssuedReport.report_uid == clean_uid))
    rec = res.scalar_one_or_none()
    if not rec:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Документ з таким кодом не знайдено в реєстрі виданих звітів SD-GEN016",
        )

    return {
        "found": True,
        "report": serialize_issued_report(rec),
    }


@router.post("/verify-file")
async def verify_uploaded_report_file(
    file: UploadFile = File(...),
    report_uid: Optional[str] = Form(default=None),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Публічна побайтова перевірка PDF-файлу (SHA-256 + криптографічний підпис PAdES)."""
    max_size = 20 * 1024 * 1024  # 20 MB
    pdf_bytes = await file.read(max_size + 1)
    if not pdf_bytes:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Файл порожній")
    if len(pdf_bytes) > max_size:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Розмір PDF перевищує 20 МБ")
    if not pdf_bytes.startswith(b"%PDF-"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Завантажений файл не є коректним PDF-документом")

    return await verify_pdf_file(db=db, pdf_bytes=pdf_bytes, expected_report_uid=report_uid)
