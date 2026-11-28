import datetime
from typing import Optional
from fastapi import APIRouter, Depends, Response, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.database import get_db
from backend.app.core.timezone import now_facility
from backend.app.models.user import User
from backend.app.schemas.report import OperationalReportOut
from backend.app.api.deps import (
    require_permission,
    verify_facility_access,
    verify_generator_facility_access,
)
from backend.app.services.report_service import (
    generate_operational_report, generate_excel_report, parse_report_dt
)
from backend.app.services.pdf_report_service import generate_pdf_report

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

    pdf_bytes = await generate_pdf_report(
        db=db,
        generator_id=generator_id,
        facility_id=eff_facility_id,
        start_date=start_dt,
        end_date=end_dt,
    )

    date_str = now_facility().strftime("%Y%m%d_%H%M%S")
    filename = f"ServiceDesk_Report_{date_str}.pdf"

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"'
        }
    )
