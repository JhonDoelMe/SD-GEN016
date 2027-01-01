import math
from typing import Optional
from fastapi import HTTPException, status
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.generator import Generator
from backend.app.models.maintenance import MaintenanceSchedule, MaintenanceRecord
from backend.app.schemas.maintenance import MaintenanceRecordCreate, MaintenanceScheduleOut
from backend.app.services.audit_service import log_audit
from backend.app.services.generator_service import _evaluate_generator_resting_status
from backend.app.services.settings_service import get_runtime_setting


def _default_interval_hours() -> float:
    try:
        val = float(get_runtime_setting("default_maintenance_interval_hours", 300.0))
        return val if val >= 10.0 else 300.0
    except (TypeError, ValueError):
        return 300.0


async def _resolve_maintenance_generator(
    db: AsyncSession,
    generator_id: Optional[int],
    facility_id: Optional[int] = None,
    allow_archived: bool = False,
    for_update: bool = False,
) -> Generator:
    if generator_id is not None:
        q = select(Generator).where(Generator.id == generator_id)
        if for_update:
            q = q.with_for_update()
        generator = (await db.execute(q)).scalars().first()
        if not generator:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Генератор не знайдено")
        if not allow_archived and (not getattr(generator, "is_active", True) or generator.status == "ARCHIVED"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Неможливо виконати операцію ТО для архівованого генератора",
            )
        if facility_id is not None and generator.facility_id != facility_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Доступ заборонено: генератор закріплений за іншим об'єктом",
            )
        return generator

    q = select(Generator).where(Generator.is_active == True)  # noqa: E712
    if facility_id is not None:
        q = q.where(Generator.facility_id == facility_id)
    q = q.order_by(Generator.id.asc())
    if for_update:
        q = q.with_for_update()
    gens = list((await db.execute(q)).scalars().all())
    if not gens:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Генератор не знайдено")
    if len(gens) > 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Оберіть конкретний генератор (generator_id), оскільки в області доступу знайдено декілька активних генераторів",
        )
    return gens[0]


async def get_maintenance_schedule_status(
    db: AsyncSession,
    generator_id: Optional[int] = None,
    facility_id: Optional[int] = None,
) -> MaintenanceScheduleOut:
    generator = await _resolve_maintenance_generator(
        db, generator_id, facility_id=facility_id, allow_archived=True
    )

    m_res = await db.execute(select(MaintenanceSchedule).where(MaintenanceSchedule.generator_id == generator.id))
    m_sched = m_res.scalars().first()
    if not m_sched:
        def_interval = _default_interval_hours()
        m_sched = MaintenanceSchedule(
            generator_id=generator.id,
            interval_hours=def_interval,
            last_performed_hours=0.0,
            next_due_hours=def_interval,
            is_active=True
        )
        db.add(m_sched)
        try:
            await db.flush()
        except IntegrityError:
            await db.rollback()
            m_sched = (
                await db.execute(select(MaintenanceSchedule).where(MaintenanceSchedule.generator_id == generator.id))
            ).scalars().first()
            if not m_sched:
                raise

    hours_rem = round(m_sched.next_due_hours - generator.current_operating_hours, 1)
    is_due = hours_rem <= 20.0  # Alert when within 20 operating hours
    is_overdue = hours_rem <= 0.0

    return MaintenanceScheduleOut(
        id=m_sched.id,
        generator_id=generator.id,
        interval_hours=m_sched.interval_hours,
        last_performed_hours=m_sched.last_performed_hours,
        next_due_hours=m_sched.next_due_hours,
        current_operating_hours=generator.current_operating_hours,
        hours_remaining=hours_rem,
        is_due=is_due,
        is_overdue=is_overdue,
        is_active=m_sched.is_active
    )


async def record_maintenance(
    db: AsyncSession,
    data: MaintenanceRecordCreate,
    user_id: int,
    ip_address: Optional[str] = None,
    facility_id: Optional[int] = None,
    _auto_commit: bool = True,
) -> MaintenanceRecord:
    generator = await _resolve_maintenance_generator(
        db, data.generator_id, facility_id=facility_id, for_update=True
    )

    if not math.isfinite(float(data.cost)):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Некоректна вартість ТО (NaN або Infinity недопустимі).",
        )

    target_hours = data.operating_hours if data.operating_hours is not None else generator.current_operating_hours
    if not math.isfinite(float(target_hours)):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Некоректні мотогодини ТО (NaN або Infinity недопустимі).",
        )
    target_hours = round(float(target_hours), 1)
    current_hours = float(generator.current_operating_hours or 0.0)
    if target_hours > current_hours + 0.01:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Неможливо записати ТО з мотогодинами ({target_hours:.1f}), "
                f"що перевищують поточний лічильник генератора ({current_hours:.1f})."
            ),
        )

    if data.maintenance_type == "SCHEDULED":
        max_prev_sched = await db.scalar(
            select(func.max(MaintenanceRecord.operating_hours)).where(
                MaintenanceRecord.generator_id == generator.id,
                MaintenanceRecord.maintenance_type == "SCHEDULED",
            )
        )
        if max_prev_sched is not None and target_hours < float(max_prev_sched):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Неможливо зареєструвати планове ТО на мотогодинах ({target_hours:.1f}), "
                    f"менших за попереднє планове ТО ({float(max_prev_sched):.1f})."
                ),
            )

    record = MaintenanceRecord(
        generator_id=generator.id,
        user_id=user_id,
        maintenance_type=data.maintenance_type,
        operating_hours=target_hours,
        work_description=data.work_description.strip(),
        consumables_used=data.consumables_used.strip() if data.consumables_used else None,
        cost=data.cost,
        comment=data.comment.strip() if data.comment else None,
        photo_urls=data.photo_urls
    )
    db.add(record)

    # Get schedule with row lock
    m_res = await db.execute(
        select(MaintenanceSchedule)
        .where(MaintenanceSchedule.generator_id == generator.id)
        .with_for_update()
    )
    m_sched = m_res.scalars().first()

    if data.maintenance_type == "SCHEDULED":
        # Regular scheduled maintenance resets/advances the due counter
        if m_sched:
            m_sched.last_performed_hours = target_hours
            m_sched.next_due_hours = round(target_hours + m_sched.interval_hours, 1)
        await db.flush()
        if generator.status != "RUNNING":
            generator.status = await _evaluate_generator_resting_status(db, generator)

    elif data.maintenance_type == "INTERMEDIATE":
        # Critical business rule: INTERMEDIATE maintenance DOES NOT advance or reset scheduled maintenance!
        # Do not modify m_sched.next_due_hours or m_sched.last_performed_hours.
        pass

    await db.flush()

    await log_audit(
        db=db,
        action=f"MAINTENANCE_{data.maintenance_type}",
        entity_type="MaintenanceRecord",
        entity_id=str(record.id),
        user_id=user_id,
        details={
            "generator_id": generator.id,
            "facility_id": generator.facility_id,
            "type": data.maintenance_type,
            "operating_hours": record.operating_hours,
            "work": record.work_description,
            "cost": record.cost,
            "next_due_hours": m_sched.next_due_hours if m_sched else None
        },
        ip_address=ip_address
    )
    if _auto_commit:
        await db.commit()
    else:
        await db.flush()
    return record


async def recalculate_schedule(
    db: AsyncSession,
    generator_id: Optional[int] = None,
    user_id: Optional[int] = None,
    ip_address: Optional[str] = None,
    facility_id: Optional[int] = None,
) -> MaintenanceScheduleOut:
    generator = await _resolve_maintenance_generator(
        db, generator_id, facility_id=facility_id, for_update=True
    )

    m_res = await db.execute(
        select(MaintenanceSchedule)
        .where(MaintenanceSchedule.generator_id == generator.id)
        .with_for_update()
    )
    m_sched = m_res.scalars().first()
    if not m_sched:
        def_interval = _default_interval_hours()
        m_sched = MaintenanceSchedule(
            generator_id=generator.id,
            interval_hours=def_interval,
            last_performed_hours=0.0,
            next_due_hours=def_interval,
            is_active=True
        )
        db.add(m_sched)
    else:
        # Determine actual last performed scheduled maintenance from records
        records_res = await db.execute(
            select(MaintenanceRecord)
            .where(MaintenanceRecord.generator_id == generator.id, MaintenanceRecord.maintenance_type == "SCHEDULED")
            .order_by(MaintenanceRecord.operating_hours.desc())
        )
        last_rec = records_res.scalars().first()
        if last_rec:
            last_performed = last_rec.operating_hours
        else:
            last_performed = 0.0

        # Calculate next milestone
        interval = m_sched.interval_hours if m_sched.interval_hours > 0 else _default_interval_hours()
        next_due = last_performed + interval
        while next_due < generator.current_operating_hours and (next_due + interval <= generator.current_operating_hours):
            next_due += interval

        m_sched.last_performed_hours = last_performed
        m_sched.next_due_hours = round(next_due, 1)

    await db.flush()
    if generator.status != "RUNNING":
        generator.status = await _evaluate_generator_resting_status(db, generator)

    if user_id:
        await log_audit(
            db=db,
            action="MAINTENANCE_SCHEDULE_RECALCULATED",
            entity_type="MaintenanceSchedule",
            entity_id=str(m_sched.id),
            user_id=user_id,
            details={
                "generator_id": generator.id,
                "current_hours": generator.current_operating_hours,
                "last_performed_hours": m_sched.last_performed_hours,
                "next_due_hours": m_sched.next_due_hours,
                "interval_hours": m_sched.interval_hours
            },
            ip_address=ip_address
        )
    await db.commit()

    return await get_maintenance_schedule_status(db, generator.id, facility_id=facility_id)

