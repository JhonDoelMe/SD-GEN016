from typing import List, Optional
from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.database import get_db
from backend.app.models.user import User
from backend.app.models.generator import Generator
from backend.app.models.fault import Fault
from backend.app.schemas.fault import FaultCreate, FaultStatusUpdate, FaultOut
from backend.app.api.deps import (
    get_current_user,
    require_permission,
    get_client_ip,
    is_user_admin_or_super,
    verify_facility_access,
    verify_generator_facility_access,
)
from backend.app.services.fault_service import create_fault, update_fault_status
from backend.app.services.idempotency_service import resolve_idempotency_key, run_idempotent_endpoint

router = APIRouter(prefix="/faults", tags=["Несправності"])


@router.get("", response_model=List[FaultOut])
async def list_faults(
    generator_id: Optional[int] = None,
    status_filter: Optional[str] = None,
    limit: int = Query(50, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("faults:view"))
):
    await verify_generator_facility_access(db, current_user, generator_id)
    user_fac_id = verify_facility_access(current_user, None)
    q = (
        select(Fault)
        .options(selectinload(Fault.user), selectinload(Fault.resolved_by))
        .order_by(Fault.id.desc())
        .limit(limit)
    )
    if generator_id:
        q = q.where(Fault.generator_id == generator_id)
    elif user_fac_id is not None:
        q = q.join(Generator, Fault.generator_id == Generator.id).where(
            Generator.facility_id == user_fac_id
        )
    if status_filter:
        q = q.where(Fault.status == status_filter)
    res = await db.execute(q)
    faults = res.scalars().all()
    return [
        FaultOut(
            id=f.id,
            generator_id=f.generator_id,
            user_id=f.user_id,
            user_name=(f.user.full_name or f.user.login) if f.user else None,
            title=f.title,
            description=f.description,
            operating_hours=f.operating_hours,
            priority=f.priority,
            status=f.status,
            photo_urls=f.photo_urls,
            resolved_by_id=f.resolved_by_id,
            resolved_by_name=(f.resolved_by.full_name or f.resolved_by.login) if f.resolved_by else None,
            resolution_notes=f.resolution_notes,
            resolved_at=f.resolved_at,
            created_at=f.created_at,
            updated_at=f.updated_at
        )
        for f in faults
    ]


@router.post("", response_model=FaultOut, status_code=status.HTTP_201_CREATED)
async def report_fault(
    data: FaultCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("faults:create"))
):
    await verify_generator_facility_access(db, current_user, data.generator_id)
    user_fac_id = verify_facility_access(current_user, None)
    data.idempotency_key = resolve_idempotency_key(request, data.idempotency_key)

    async def _exec():
        fault = await create_fault(
            db=db,
            fault_data=data,
            user_id=current_user.id,
            ip_address=get_client_ip(request),
            facility_id=user_fac_id,
            _auto_commit=(data.idempotency_key is None),
        )
        return FaultOut(
            id=fault.id,
            generator_id=fault.generator_id,
            user_id=fault.user_id,
            user_name=(fault.user.full_name or fault.user.login) if fault.user else None,
            title=fault.title,
            description=fault.description,
            operating_hours=fault.operating_hours,
            priority=fault.priority,
            status=fault.status,
            photo_urls=fault.photo_urls,
            resolved_by_id=fault.resolved_by_id,
            resolved_by_name=None,
            resolution_notes=fault.resolution_notes,
            resolved_at=fault.resolved_at,
            created_at=fault.created_at,
            updated_at=fault.updated_at
        )

    res = await run_idempotent_endpoint(
        db=db,
        request=request,
        current_user=current_user,
        endpoint="/faults",
        body_data=data,
        success_status=status.HTTP_201_CREATED,
        action_fn=_exec,
    )
    if data.idempotency_key is not None and data.priority == "CRITICAL" and isinstance(res, FaultOut):
        try:
            gen_obj = await db.get(Generator, res.generator_id)
            if gen_obj:
                from backend.app.services.notification_service import notify_critical_fault
                await notify_critical_fault(
                    db=db,
                    generator=gen_obj,
                    fault_title=res.title,
                    fault_description=res.description,
                )
        except Exception as ex:
            print(f"[NOTIF] Failed to send critical fault notification: {ex}", flush=True)
    return res


@router.put("/{fault_id}/status", response_model=FaultOut)
async def change_fault_status(
    fault_id: int,
    data: FaultStatusUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("faults:manage"))
):
    existing_fault = await db.get(Fault, fault_id)
    if existing_fault:
        await verify_generator_facility_access(db, current_user, existing_fault.generator_id)
    user_fac_id = None if is_user_admin_or_super(current_user) else current_user.facility_id
    fault = await update_fault_status(
        db=db,
        fault_id=fault_id,
        status_data=data,
        user_id=current_user.id,
        ip_address=get_client_ip(request),
        facility_id=user_fac_id,
    )
    user_name = (fault.user.full_name or fault.user.login) if fault.user else None
    resolved_by_name = None
    if fault.resolved_by and hasattr(fault.resolved_by, "full_name"):
        resolved_by_name = fault.resolved_by.full_name
    elif fault.resolved_by_id == current_user.id:
        resolved_by_name = current_user.full_name

    return FaultOut(
        id=fault.id,
        generator_id=fault.generator_id,
        user_id=fault.user_id,
        user_name=user_name,
        title=fault.title,
        description=fault.description,
        operating_hours=fault.operating_hours,
        priority=fault.priority,
        status=fault.status,
        photo_urls=fault.photo_urls,
        resolved_by_id=fault.resolved_by_id,
        resolved_by_name=resolved_by_name,
        resolution_notes=fault.resolution_notes,
        resolved_at=fault.resolved_at,
        created_at=fault.created_at,
        updated_at=fault.updated_at
    )
