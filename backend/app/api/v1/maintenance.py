from typing import List, Optional
from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.database import get_db
from backend.app.models.user import User
from backend.app.models.generator import Generator
from backend.app.models.maintenance import MaintenanceRecord, MaintenanceSchedule
from backend.app.schemas.maintenance import (
    MaintenanceScheduleOut, MaintenanceRecordCreate, MaintenanceRecordOut
)
from backend.app.api.deps import (
    get_current_user,
    require_permission,
    get_client_ip,
    is_user_admin_or_super,
    verify_facility_access,
    verify_generator_facility_access,
)
from backend.app.services.maintenance_service import (
    get_maintenance_schedule_status, record_maintenance, recalculate_schedule
)
from backend.app.services.idempotency_service import resolve_idempotency_key, run_idempotent_endpoint

router = APIRouter(prefix="/maintenance", tags=["Технічне обслуговування"])


@router.get("/schedule", response_model=MaintenanceScheduleOut)
async def get_schedule(
    generator_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("maintenance:view"))
):
    await verify_generator_facility_access(db, current_user, generator_id)
    user_fac_id = verify_facility_access(current_user, None)
    return await get_maintenance_schedule_status(db, generator_id, facility_id=user_fac_id)


@router.get("/schedules", response_model=List[MaintenanceScheduleOut])
async def list_schedules(
    facility_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("maintenance:view"))
):
    target_fac_id = verify_facility_access(current_user, facility_id)
    q = (
        select(MaintenanceSchedule, Generator)
        .join(Generator, MaintenanceSchedule.generator_id == Generator.id)
        .where(Generator.is_active == True)  # noqa: E712
        .order_by(Generator.id.asc())
    )
    if target_fac_id is not None:
        q = q.where(Generator.facility_id == target_fac_id)
    rows = (await db.execute(q)).all()
    results = []
    for sched, gen in rows:
        hours_rem = round(sched.next_due_hours - gen.current_operating_hours, 1)
        results.append(
            MaintenanceScheduleOut(
                id=sched.id,
                generator_id=gen.id,
                interval_hours=sched.interval_hours,
                last_performed_hours=sched.last_performed_hours,
                next_due_hours=sched.next_due_hours,
                current_operating_hours=gen.current_operating_hours,
                hours_remaining=hours_rem,
                is_due=(hours_rem <= 20.0),
                is_overdue=(hours_rem <= 0.0),
                is_active=sched.is_active,
            )
        )
    return results


@router.post("/schedule/recalculate", response_model=MaintenanceScheduleOut)
async def api_recalculate_schedule(
    generator_id: Optional[int] = None,
    request: Request = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("maintenance:perform_scheduled"))
):
    """Перерахувати графік планового ТО згідно з нормативом та фактичними мотогодинами"""
    await verify_generator_facility_access(db, current_user, generator_id)
    user_fac_id = verify_facility_access(current_user, None)
    client_ip = get_client_ip(request) if request else None
    return await recalculate_schedule(
        db,
        generator_id=generator_id,
        user_id=current_user.id,
        ip_address=client_ip,
        facility_id=user_fac_id,
    )


@router.post("/record", response_model=MaintenanceRecordOut, status_code=status.HTTP_201_CREATED)
async def create_maintenance_record(
    data: MaintenanceRecordCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    # Check permissions based on type
    if data.maintenance_type == "SCHEDULED":
        checker = require_permission("maintenance:perform_scheduled")
        await checker(current_user)
    else:
        checker = require_permission("maintenance:create_intermediate")
        await checker(current_user)

    await verify_generator_facility_access(db, current_user, data.generator_id)
    user_fac_id = verify_facility_access(current_user, None)
    data.idempotency_key = resolve_idempotency_key(request, data.idempotency_key)

    async def _exec():
        record = await record_maintenance(
            db=db,
            data=data,
            user_id=current_user.id,
            ip_address=get_client_ip(request),
            facility_id=user_fac_id,
            _auto_commit=(data.idempotency_key is None),
        )
        rec_user = await db.get(User, record.user_id) if record.user_id else None

        return MaintenanceRecordOut(
            id=record.id,
            generator_id=record.generator_id,
            user_id=record.user_id,
            user_name=(rec_user.full_name or rec_user.login) if rec_user else None,
            maintenance_type=record.maintenance_type,
            operating_hours=record.operating_hours,
            work_description=record.work_description,
            consumables_used=record.consumables_used,
            cost=record.cost,
            comment=record.comment,
            photo_urls=record.photo_urls,
            created_at=record.created_at
        )

    return await run_idempotent_endpoint(
        db=db,
        request=request,
        current_user=current_user,
        endpoint="/maintenance/record",
        body_data=data,
        success_status=status.HTTP_201_CREATED,
        action_fn=_exec,
    )


@router.get("/records", response_model=List[MaintenanceRecordOut])
async def list_maintenance_records(
    generator_id: Optional[int] = None,
    limit: int = Query(50, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("maintenance:view"))
):
    await verify_generator_facility_access(db, current_user, generator_id)
    q = select(MaintenanceRecord).options(selectinload(MaintenanceRecord.user)).order_by(MaintenanceRecord.id.desc()).limit(limit)
    if generator_id:
        q = q.where(MaintenanceRecord.generator_id == generator_id)
    elif not is_user_admin_or_super(current_user) and current_user.facility_id:
        q = q.join(Generator, MaintenanceRecord.generator_id == Generator.id).where(
            Generator.facility_id == current_user.facility_id
        )
    res = await db.execute(q)
    records = res.scalars().all()
    return [
        MaintenanceRecordOut(
            id=r.id,
            generator_id=r.generator_id,
            user_id=r.user_id,
            user_name=(r.user.full_name or r.user.login) if r.user else None,
            maintenance_type=r.maintenance_type,
            operating_hours=r.operating_hours,
            work_description=r.work_description,
            consumables_used=r.consumables_used,
            cost=r.cost,
            comment=r.comment,
            photo_urls=r.photo_urls,
            created_at=r.created_at
        )
        for r in records
    ]
