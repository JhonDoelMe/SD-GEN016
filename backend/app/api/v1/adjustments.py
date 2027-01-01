import math
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.database import get_db
from backend.app.models.user import User
from backend.app.models.facility import Facility
from backend.app.models.generator import Generator
from backend.app.models.fault import Fault
from backend.app.models.fuel import FuelStock
from backend.app.models.maintenance import MaintenanceSchedule
from backend.app.models.audit import SystemAdjustment
from backend.app.schemas.audit import SystemAdjustmentCreate, SystemAdjustmentOut
from backend.app.api.deps import get_current_superadmin, require_permission, get_client_ip
from backend.app.services.audit_service import record_system_adjustment
from backend.app.services.canister_service import (
    adjust_canister_pool_field,
    adjust_stock_canisters_to_balance,
)
from backend.app.services.fuel_service import to_liters
from backend.app.services.generator_service import _evaluate_generator_resting_status

router = APIRouter(prefix="/adjustments", tags=["Системні коригування (SuperAdmin)"])

ALLOWED_GENERATOR_STATUSES = {"STOPPED", "RUNNING", "MAINTENANCE_REQUIRED", "FAULTY", "BLOCKED"}


def _parse_float(raw: str, field_name: str) -> float:
    try:
        val = float(str(raw).replace(",", ".").strip())
    except (ValueError, TypeError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Некоректне числове значення для поля '{field_name}'"
        )
    if not math.isfinite(val):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Значення поля '{field_name}' повинно бути скінченним числом"
        )
    return round(val, 3)


def _parse_non_negative_float(raw: str, field_name: str) -> float:
    try:
        val = float(str(raw).replace(",", ".").strip())
    except (ValueError, TypeError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Некоректне числове значення для поля '{field_name}'"
        )
    if not math.isfinite(val) or val < 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Значення поля '{field_name}' повинно бути скінченним невід'ємним числом"
        )
    return round(val, 3)


@router.get("", response_model=List[SystemAdjustmentOut])
async def list_adjustments(
    limit: int = Query(50, ge=1, le=500),
    facility_id: Optional[int] = Query(None, description="Фільтр за об'єктом"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("audit:view"))
):
    if current_user.is_superadmin:
        eff_facility_id = facility_id
    else:
        if current_user.facility_id is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Доступ заборонено: ваш обліковий запис очікує закріплення за об'єктом адміністратором",
            )
        if facility_id is not None and int(facility_id) != int(current_user.facility_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Доступ заборонено: ви можете переглядати лише коригування свого об'єкта",
            )
        eff_facility_id = int(current_user.facility_id)

    query = (
        select(SystemAdjustment)
        .options(selectinload(SystemAdjustment.user), selectinload(SystemAdjustment.facility))
    )
    if eff_facility_id is not None:
        query = query.where(SystemAdjustment.facility_id == eff_facility_id)

    query = query.order_by(SystemAdjustment.id.desc()).limit(limit)
    res = await db.execute(query)
    items = res.scalars().all()
    return [
        SystemAdjustmentOut(
            id=i.id,
            user_id=i.user_id,
            user_name=(i.user.full_name or i.user.login) if i.user else None,
            facility_id=i.facility_id,
            facility_name=i.facility.name if i.facility else None,
            target_name=i.target_name,
            entity_type=i.entity_type,
            entity_id=i.entity_id,
            field_name=i.field_name,
            old_value=i.old_value,
            new_value=i.new_value,
            reason=i.reason,
            created_at=i.created_at
        )
        for i in items
    ]


@router.post("", response_model=SystemAdjustmentOut, status_code=status.HTTP_201_CREATED)
async def perform_adjustment(
    data: SystemAdjustmentCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    # Strict requirement: only SuperAdmin can perform system adjustments (Section 5)
    current_user: User = Depends(get_current_superadmin)
):
    if len(data.reason.strip()) < 5:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Обов'язково вкажіть змістовну причину системного коригування"
        )

    old_val_str = ""
    new_val_str = str(data.new_value)
    target_entity_type = data.entity_type.strip()
    target_facility_id = data.facility_id
    target_name = None

    def _check_facility_match(entity_fac_id: Optional[int]) -> Optional[int]:
        if data.facility_id is not None and entity_fac_id is not None and int(data.facility_id) != int(entity_fac_id):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Вказаний об'єкт не відповідає обраній сутності.",
            )
        return entity_fac_id if entity_fac_id is not None else data.facility_id

    if target_entity_type == "Generator":
        gen = (
            await db.execute(select(Generator).where(Generator.id == data.entity_id).with_for_update())
        ).scalars().first()
        if not gen:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Генератор не знайдено")
        target_facility_id = _check_facility_match(gen.facility_id)
        target_name = f"{gen.name} ({gen.model or 'Генератор'})"
        from backend.app.services.measurement_service import ensure_facility_not_locked_by_measurement
        await ensure_facility_not_locked_by_measurement(db, target_facility_id, "system_adjustment")

        if data.field_name == "current_operating_hours":
            old_val_str = str(gen.current_operating_hours)
            new_hours = round(_parse_non_negative_float(data.new_value, data.field_name), 1)
            new_val_str = str(new_hours)
            if old_val_str == new_val_str:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Нове значення не відрізняється від поточного — коригування не потрібне.",
                )
            gen.current_operating_hours = new_hours
            await db.flush()
            if gen.status not in ("RUNNING", "ARCHIVED"):
                gen.status = await _evaluate_generator_resting_status(db, gen)
        elif data.field_name == "fuel_tank_level_l":
            await ensure_facility_not_locked_by_measurement(db, target_facility_id, "fuel_adjustment")
            old_val_str = str(float(gen.fuel_tank_level_l))
            new_tank_val = _parse_float(data.new_value, data.field_name)
            cap = float(gen.tank_capacity_l or 0.0)
            if cap > 0 and new_tank_val > cap + 1e-6:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Рівень палива в баку ({new_tank_val} л) не може перевищувати місткість бака ({cap} л)"
                )
            min_allowed = -max(cap * 2.0, 200.0) if cap > 0 else -200.0
            if new_tank_val < min_allowed:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Рівень палива в баку ({new_tank_val} л) виходить за допустиму нижню межу ({min_allowed} л)"
                )
            new_tank_dec = to_liters(new_tank_val)
            new_val_str = str(float(new_tank_dec))
            if old_val_str == new_val_str:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Нове значення не відрізняється від поточного — коригування не потрібне.",
                )
            gen.fuel_tank_level_l = new_tank_dec
        elif data.field_name == "status":
            if not gen.is_active or str(gen.status).upper() == "ARCHIVED":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Неможливо змінити статус архівованого генератора через коригування (спочатку відновіть його з архіву)"
                )
            new_status = str(data.new_value).strip().upper()
            if new_status not in ALLOWED_GENERATOR_STATUSES:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Недопустимий статус генератора: {new_status}"
                )
            if new_status == "RUNNING" and gen.status != "RUNNING":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Переведення генератора в статус RUNNING через коригування заборонено (використовуйте штатний запуск генератора)"
                )
            if gen.status == "RUNNING" and new_status != "RUNNING":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Генератор наразі працює (RUNNING). Спочатку виконайте штатну зупинку генератора"
                )
            if gen.status in ("FAULTY", "BLOCKED") and new_status in ("STOPPED", "MAINTENANCE_REQUIRED"):
                open_crit = (
                    await db.execute(
                        select(Fault.id).where(
                            Fault.generator_id == gen.id,
                            Fault.priority == "CRITICAL",
                            Fault.status.notin_(("RESOLVED", "CLOSED")),
                        ).limit(1)
                    )
                ).scalar_one_or_none()
                if open_crit is not None:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="На генераторі є відкрита критична несправність — спочатку закрийте її в модулі несправностей",
                    )
            old_val_str = str(gen.status)
            new_val_str = new_status
            if old_val_str == new_val_str:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Нове значення не відрізняється від поточного — коригування не потрібне.",
                )
            gen.status = new_status
        elif data.field_name == "nominal_consumption_l_per_h":
            await ensure_facility_not_locked_by_measurement(db, target_facility_id, "fuel_adjustment")
            new_cons = _parse_non_negative_float(data.new_value, data.field_name)
            if new_cons <= 0:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Нормативна витрата палива повинна бути більшою за 0"
                )
            old_val_str = str(gen.nominal_consumption_l_per_h)
            new_val_str = str(new_cons)
            if old_val_str == new_val_str:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Нове значення не відрізняється від поточного — коригування не потрібне.",
                )
            gen.nominal_consumption_l_per_h = new_cons
        else:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Непідтримуване поле: {data.field_name}")

    elif target_entity_type == "FuelStock":
        stock = (
            await db.execute(select(FuelStock).where(FuelStock.id == data.entity_id).with_for_update())
        ).scalars().first()
        if not stock:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Склад ПММ не знайдено")
        target_facility_id = _check_facility_match(stock.facility_id)
        from backend.app.services.measurement_service import ensure_facility_not_locked_by_measurement
        await ensure_facility_not_locked_by_measurement(db, target_facility_id, "fuel_adjustment")
        target_name = f"{stock.name} ({stock.fuel_type})"

        if data.field_name == "current_balance_l":
            old_val_str = str(float(stock.current_balance_l))
            new_bal = to_liters(_parse_non_negative_float(data.new_value, data.field_name))
            if float(stock.current_balance_l) == float(new_bal):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Нове значення не відрізняється від поточного — коригування не потрібне.",
                )
            stock.current_balance_l = new_bal
            await adjust_stock_canisters_to_balance(
                db=db,
                stock=stock,
                target_balance=new_bal,
                user_id=current_user.id,
                reason=data.reason,
            )
            new_val_str = str(float(stock.current_balance_l))
        elif data.field_name == "name":
            new_stock_name = str(data.new_value).strip()
            if not new_stock_name:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Назва складу ПММ не може бути порожньою",
                )
            old_val_str = str(stock.name)
            new_val_str = new_stock_name
            if old_val_str == new_val_str:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Нове значення не відрізняється від поточного — коригування не потрібне.",
                )
            stock.name = new_stock_name
        else:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Непідтримуване поле: {data.field_name}")

    elif target_entity_type == "CanisterPool":
        pool, old_val_str, new_val_str = await adjust_canister_pool_field(
            db=db,
            pool_id=data.entity_id,
            field_name=data.field_name,
            raw_new_value=data.new_value,
            user_id=current_user.id,
            reason=data.reason,
        )
        target_facility_id = _check_facility_match(pool.facility_id)
        if old_val_str == new_val_str:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Нове значення не відрізняється від поточного — коригування не потрібне.",
            )
        target_name = f"{pool.name} ({pool.fuel_type})"

    elif target_entity_type == "MaintenanceSchedule":
        sched = (
            await db.execute(
                select(MaintenanceSchedule).where(MaintenanceSchedule.id == data.entity_id).with_for_update()
            )
        ).scalars().first()
        if not sched:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Графік ТО не знайдено")
        gen = (
            await db.execute(select(Generator).where(Generator.id == sched.generator_id).with_for_update())
        ).scalars().first() if sched.generator_id else None
        target_facility_id = _check_facility_match(gen.facility_id if gen else None)
        from backend.app.services.measurement_service import ensure_facility_not_locked_by_measurement
        await ensure_facility_not_locked_by_measurement(db, target_facility_id, "system_adjustment")
        target_name = f"Графік ТО ({gen.name if gen else f'Генератор #{sched.generator_id}'})"

        if data.field_name == "interval_hours":
            new_int = _parse_non_negative_float(data.new_value, data.field_name)
            if new_int <= 0:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Інтервал ТО повинен бути більшим за 0"
                )
            old_val_str = str(sched.interval_hours)
            new_int_rounded = round(new_int, 1)
            new_val_str = str(new_int_rounded)
            if old_val_str == new_val_str:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Нове значення не відрізняється від поточного — коригування не потрібне.",
                )
            sched.interval_hours = new_int_rounded
            sched.next_due_hours = round(sched.last_performed_hours + sched.interval_hours, 1)
        elif data.field_name == "next_due_hours":
            old_val_str = str(sched.next_due_hours)
            new_due = round(_parse_non_negative_float(data.new_value, data.field_name), 1)
            new_val_str = str(new_due)
            if old_val_str == new_val_str:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Нове значення не відрізняється від поточного — коригування не потрібне.",
                )
            sched.next_due_hours = new_due
        elif data.field_name == "last_performed_hours":
            old_val_str = str(sched.last_performed_hours)
            new_last = round(_parse_non_negative_float(data.new_value, data.field_name), 1)
            new_val_str = str(new_last)
            if old_val_str == new_val_str:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Нове значення не відрізняється від поточного — коригування не потрібне.",
                )
            sched.last_performed_hours = new_last
            sched.next_due_hours = round(sched.last_performed_hours + sched.interval_hours, 1)
        else:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Непідтримуване поле: {data.field_name}")

        await db.flush()
        if gen and gen.status not in ("RUNNING", "ARCHIVED"):
            gen.status = await _evaluate_generator_resting_status(db, gen)

    elif target_entity_type == "Facility":
        fac = (
            await db.execute(select(Facility).where(Facility.id == data.entity_id).with_for_update())
        ).scalars().first()
        if not fac:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Об'єкт не знайдено")
        target_facility_id = _check_facility_match(fac.id)
        target_name = fac.name

        if data.field_name == "name":
            new_fac_name = str(data.new_value).strip()
            if not new_fac_name:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Назва об'єкта не може бути порожньою",
                )
            old_val_str = str(fac.name)
            new_val_str = new_fac_name
            if old_val_str == new_val_str:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Нове значення не відрізняється від поточного — коригування не потрібне.",
                )
            fac.name = new_fac_name
        elif data.field_name == "address":
            old_val_str = str(fac.address or "")
            new_addr = str(data.new_value).strip()
            new_val_str = new_addr
            if old_val_str == new_val_str:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Нове значення не відрізняється від поточного — коригування не потрібне.",
                )
            fac.address = new_addr
        else:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Непідтримуване поле: {data.field_name}")

    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Непідтримувана сутність для системного коригування: {target_entity_type}"
        )

    # Resolve facility name for response
    facility_name = None
    if target_facility_id:
        fac_obj = await db.get(Facility, target_facility_id)
        if fac_obj:
            facility_name = fac_obj.name

    adj = await record_system_adjustment(
        db=db,
        user_id=current_user.id,
        facility_id=target_facility_id,
        target_name=target_name,
        entity_type=target_entity_type,
        entity_id=data.entity_id,
        field_name=data.field_name,
        old_value=old_val_str,
        new_value=new_val_str,
        reason=data.reason,
        ip_address=get_client_ip(request)
    )
    await db.commit()

    return SystemAdjustmentOut(
        id=adj.id,
        user_id=adj.user_id,
        user_name=current_user.full_name,
        facility_id=target_facility_id,
        facility_name=facility_name,
        target_name=target_name,
        entity_type=adj.entity_type,
        entity_id=adj.entity_id,
        field_name=adj.field_name,
        old_value=adj.old_value,
        new_value=adj.new_value,
        reason=adj.reason,
        created_at=adj.created_at
    )
