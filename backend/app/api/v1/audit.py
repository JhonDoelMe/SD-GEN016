import datetime
import json
from typing import List, Optional, Set
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.database import get_db
from backend.app.core.timezone import now_facility
from backend.app.models.user import User
from backend.app.models.audit import AuditLog
from backend.app.models.generator import Generator
from backend.app.models.fuel import FuelStock
from backend.app.models.canister import CanisterPool
from backend.app.schemas.audit import AuditLogOut
from backend.app.api.deps import require_permission, get_current_superadmin
from backend.app.services.audit_service import INVALID_JSON_PLACEHOLDER, sanitize_audit_details
from backend.app.services.report_service import (
    generate_audit_excel_report,
    parse_report_dt,
    validate_report_date_range,
)

router = APIRouter(prefix="/audit", tags=["Аудит"])


_SUPERADMIN_ONLY_AUDIT_PREFIXES = (
    "BACKUP_",
    "SERVER_CONFIG_",
    "SYSTEM_SETTINGS_",
    "SYSTEM_REPORTS_",
    "SYSTEM_FACTORY_",
    "SYSTEM_MIGRATED_",
    "SYSTEM_UPDATED",
    "SMTP_",
    "AUTH_LOGIN_",
    "AUTH_LOGOUT",
    "USER_PASSWORD_RESET",
    "WEEKLY_DIGEST_",
)


def _safe_details_json(raw_json: Optional[str]) -> Optional[str]:
    if not raw_json:
        return None
    try:
        data = json.loads(raw_json)
        sanitized = sanitize_audit_details(data)
        return json.dumps(sanitized, ensure_ascii=False, default=str)
    except Exception:
        return json.dumps({"raw_redacted": INVALID_JSON_PLACEHOLDER}, ensure_ascii=False)


def _audit_log_visible_to_facility(
    log: AuditLog,
    facility_id: int,
    gen_ids: Set[str],
    stock_ids: Set[str],
    pool_ids: Set[str],
    user_ids: Set[str],
) -> bool:
    action_up = str(log.action or "").upper()
    if any(action_up.startswith(pfx) for pfx in _SUPERADMIN_ONLY_AUDIT_PREFIXES):
        return False

    if log.details_json:
        try:
            parsed = json.loads(log.details_json)
            if isinstance(parsed, dict) and parsed.get("facility_id") is not None:
                return int(parsed["facility_id"]) == int(facility_id)
        except Exception:
            return False

    etype = str(log.entity_type or "")
    eid = str(log.entity_id or "")
    if etype == "Facility":
        return eid == str(facility_id)
    if etype == "Generator":
        return eid in gen_ids
    if etype == "FuelStock":
        return eid in stock_ids
    if etype == "CanisterPool":
        return eid in pool_ids
    if etype == "User":
        return eid in user_ids
    return False


@router.get("", response_model=List[AuditLogOut])
async def list_audit_logs(
    action: Optional[str] = None,
    entity_type: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("audit:view"))
):
    is_super = bool(current_user.is_superadmin)
    if not is_super and current_user.facility_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Доступ заборонено: ваш обліковий запис очікує закріплення за об'єктом адміністратором",
        )

    fetch_limit = limit if is_super else min(limit * 5, 1000)
    q = select(AuditLog).options(selectinload(AuditLog.user)).order_by(AuditLog.id.desc()).limit(fetch_limit)
    if action:
        q = q.where(AuditLog.action == action)
    if entity_type:
        q = q.where(AuditLog.entity_type == entity_type)

    res = await db.execute(q)
    logs = res.scalars().all()

    if not is_super:
        fac_id = int(current_user.facility_id)
        gen_ids = {str(x) for x in (await db.execute(select(Generator.id).where(Generator.facility_id == fac_id))).scalars().all()}
        stock_ids = {str(x) for x in (await db.execute(select(FuelStock.id).where(FuelStock.facility_id == fac_id))).scalars().all()}
        pool_ids = {str(x) for x in (await db.execute(select(CanisterPool.id).where(CanisterPool.facility_id == fac_id))).scalars().all()}
        user_ids = {str(x) for x in (await db.execute(select(User.id).where(User.facility_id == fac_id))).scalars().all()}
        logs = [
            log for log in logs
            if _audit_log_visible_to_facility(log, fac_id, gen_ids, stock_ids, pool_ids, user_ids)
        ][:limit]

    return [
        AuditLogOut(
            id=log.id,
            user_id=log.user_id,
            user_name=(log.user.full_name or log.user.login) if log.user else "Система",
            action=log.action,
            entity_type=log.entity_type,
            entity_id=log.entity_id,
            details_json=_safe_details_json(log.details_json),
            ip_address=log.ip_address if is_super else None,
            created_at=log.created_at
        )
        for log in logs
    ]


@router.get("/export-excel")
async def export_audit_excel(
    facility_id: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    action: Optional[str] = None,
    entity_type: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superadmin)
):
    """
    Експорт журналу дій операційного аудиту та системних коригувань в Excel (.xlsx).
    Формує двоаркушеву книгу за стандартом ДСТУ 4163:2020.
    Доступно виключно Головному суперадміністратору.
    """
    start_dt = parse_report_dt(start_date, is_end=False)
    end_dt = parse_report_dt(end_date, is_end=True)
    validate_report_date_range(start_dt, end_dt)

    excel_bytes = await generate_audit_excel_report(
        db=db,
        facility_id=facility_id,
        start_date=start_dt,
        end_date=end_dt,
        action=action,
        entity_type=entity_type
    )

    date_str = now_facility().strftime("%Y%m%d_%H%M%S")
    filename = f"Audit_Report_{date_str}.xlsx"

    return Response(
        content=excel_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"'
        }
    )
