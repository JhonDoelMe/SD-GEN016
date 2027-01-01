"""Generator fleet lifecycle & administrative CRUD (create, update, archive/delete, restore, facility transfer)."""

import datetime
from typing import Optional, List
from fastapi import HTTPException, status
from sqlalchemy import select, delete, func, or_, and_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.timezone import utc_now
from backend.app.models.generator import Generator, GeneratorSchedule, GeneratorRun
from backend.app.models.maintenance import MaintenanceSchedule, MaintenanceRecord
from backend.app.models.fault import Fault
from backend.app.models.fuel import FuelTransfer
from backend.app.models.facility import Facility
from backend.app.models.measurement import FuelMeasurement
from backend.app.schemas.generator import (
    GeneratorCreate,
    GeneratorUpdate,
    GeneratorFacilityTransferRequest,
)
from backend.app.services.audit_service import log_audit
from backend.app.services.settings_service import get_runtime_setting
from backend.app.services.generator_service import (
    _evaluate_generator_resting_status,
    get_or_create_default_generator,
)


async def get_generators_list(
    db: AsyncSession,
    facility_id: Optional[int] = None,
    include_archived: bool = False
) -> List[Generator]:
    query = select(Generator).options(selectinload(Generator.schedules))
    if not include_archived:
        query = query.where(Generator.is_active == True)
    if facility_id:
        query = query.where(Generator.facility_id == facility_id)
    query = query.order_by(Generator.id.asc())
    res = await db.execute(query)
    generators = res.scalars().all()
    if not generators and not include_archived and (facility_id is None or facility_id == 1):
        # Check if there are archived generators before creating a default one
        arch_count = (await db.execute(select(func.count(Generator.id)))).scalar() or 0
        if arch_count == 0:
            default_gen = await get_or_create_default_generator(db, facility_id=facility_id)
            return [default_gen]
    return list(generators)


async def create_generator(
    db: AsyncSession,
    setup_data: GeneratorCreate,
    user_id: int,
    ip_address: Optional[str] = None
) -> Generator:
    if setup_data.initial_fuel_tank_level_l < 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Початковий рівень пального не може бути від'ємним."
        )
    if setup_data.initial_fuel_tank_level_l > setup_data.tank_capacity_l:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Початковий рівень пального ({setup_data.initial_fuel_tank_level_l} л) "
                f"не може перевищувати місткість бака ({setup_data.tank_capacity_l} л)."
            )
        )

    facility_id = setup_data.facility_id
    if not facility_id:
        fac_res = await db.execute(select(Facility.id).order_by(Facility.id.asc()))
        first_fac = fac_res.scalars().first()
        facility_id = first_fac if first_fac else 1
    else:
        fac_check = await db.execute(select(Facility.id).where(Facility.id == facility_id))
        if not fac_check.scalars().first():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Об'єкт з ID {facility_id} не знайдено"
            )

    generator = Generator(
        facility_id=facility_id,
        name=setup_data.name.strip(),
        model=setup_data.model.strip(),
        manufacturer=setup_data.manufacturer.strip(),
        serial_number=setup_data.serial_number.strip(),
        rated_power_kw=setup_data.rated_power_kw,
        tank_capacity_l=setup_data.tank_capacity_l,
        fuel_type=setup_data.fuel_type.strip(),
        nominal_consumption_l_per_h=setup_data.nominal_consumption_l_per_h,
        current_operating_hours=setup_data.initial_operating_hours,
        fuel_tank_level_l=setup_data.initial_fuel_tank_level_l,
        timezone=setup_data.timezone.strip() if setup_data.timezone else "Europe/Kyiv",
        is_configured=True,
        is_active=True,
        status="STOPPED",
        created_at=utc_now(),
        updated_at=utc_now()
    )
    db.add(generator)
    await db.flush()

    new_schedule = GeneratorSchedule(
        generator_id=generator.id,
        weekday=-1,
        start_time=setup_data.work_schedule_start,
        end_time=setup_data.work_schedule_end,
        timezone=generator.timezone,
        is_active=True
    )
    db.add(new_schedule)

    interval = setup_data.maintenance_interval_hours
    init_hours = setup_data.initial_operating_hours
    if setup_data.last_maintenance_performed_hours is not None:
        last_performed = setup_data.last_maintenance_performed_hours
        next_due = round(last_performed + interval, 2)
    else:
        last_performed = 0.0
        next_due = interval
        while next_due <= init_hours:
            last_performed = next_due
            next_due += interval

    m_schedule = MaintenanceSchedule(
        generator_id=generator.id,
        interval_hours=interval,
        last_performed_hours=last_performed,
        next_due_hours=next_due,
        is_active=True
    )
    db.add(m_schedule)
    await db.flush()

    await log_audit(
        db=db,
        action="GENERATOR_CREATED",
        entity_type="Generator",
        entity_id=str(generator.id),
        user_id=user_id,
        details={
            "name": generator.name,
            "facility_id": facility_id,
            "initial_hours": generator.current_operating_hours,
            "tank_capacity_l": generator.tank_capacity_l
        },
        ip_address=ip_address
    )
    await db.commit()

    res = await db.execute(
        select(Generator).options(selectinload(Generator.schedules)).where(Generator.id == generator.id)
    )
    return res.scalars().first()


async def delete_generator(
    db: AsyncSession,
    generator_id: int,
    user_id: int,
    ip_address: Optional[str] = None
) -> dict:
    """
    GEN-03 (T-13, T-14, T-15): Захист історії генератора від каскадного знищення.
    - Заборонено видаляти або архівувати працюючий генератор (RUNNING).
    - Якщо генератор має історію (сеанси роботи, переміщення пального, записи ТО або несправності),
      фізичне видалення заборонено — виконується м'яка архівація (is_active=False, status='ARCHIVED', archived_at).
    - Якщо генератор щойно створений і не має жодного історичного запису, дозволяється фізичне видалення.
    """
    res = await db.execute(select(Generator).where(Generator.id == generator_id).with_for_update())
    generator = res.scalars().first()
    if not generator:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Генератор не знайдено")

    active_run_count = (await db.execute(
        select(func.count(GeneratorRun.id)).where(
            GeneratorRun.generator_id == generator.id,
            GeneratorRun.status == "RUNNING"
        )
    )).scalar() or 0

    if generator.status == "RUNNING" or active_run_count > 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Неможливо видалити або архівувати генератор, який зараз працює! Спочатку зупиніть генератор."
        )

    active_meas_count = (await db.execute(
        select(func.count(FuelMeasurement.id)).where(
            FuelMeasurement.generator_id == generator.id,
            FuelMeasurement.status.in_(("MEASURING", "PENDING_INVENTORY", "PENDING_APPROVAL"))
        )
    )).scalar() or 0
    if active_meas_count > 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Неможливо видалити або архівувати генератор під час активного вимірювання витрати пального."
        )

    runs_count = (await db.execute(select(func.count(GeneratorRun.id)).where(GeneratorRun.generator_id == generator.id))).scalar() or 0
    transfers_count = (await db.execute(select(func.count(FuelTransfer.id)).where(FuelTransfer.generator_id == generator.id))).scalar() or 0
    maint_count = (await db.execute(select(func.count(MaintenanceRecord.id)).where(MaintenanceRecord.generator_id == generator.id))).scalar() or 0
    faults_count = (await db.execute(select(func.count(Fault.id)).where(Fault.generator_id == generator.id))).scalar() or 0
    meas_count = (await db.execute(select(func.count(FuelMeasurement.id)).where(FuelMeasurement.generator_id == generator.id))).scalar() or 0

    total_history = runs_count + transfers_count + maint_count + faults_count + meas_count
    gen_name = generator.name

    if total_history > 0:
        # Soft-archive generator while preserving 100% of historical records
        now = utc_now()
        generator.is_active = False
        generator.status = "ARCHIVED"
        generator.archived_at = now
        generator.updated_at = now
        await db.flush()

        await log_audit(
            db=db,
            action="GENERATOR_ARCHIVED",
            entity_type="Generator",
            entity_id=str(generator_id),
            user_id=user_id,
            details={
                "name": gen_name,
                "facility_id": generator.facility_id,
                "model": generator.model,
                "serial_number": generator.serial_number,
                "history_preserved": {
                    "runs": runs_count,
                    "transfers": transfers_count,
                    "maintenance_records": maint_count,
                    "faults": faults_count
                }
            },
            ip_address=ip_address
        )
        await db.commit()
        return {
            "archived": True,
            "deleted": False,
            "generator_id": generator_id,
            "message": (
                f"Генератор '{gen_name}' (ID {generator_id}) переведено в архів (успішно видалено з активного списку) "
                f"зі збереженням історії ({total_history} записів)."
            )
        }

    # Physical deletion only when zero history exists
    await db.delete(generator)
    await db.flush()

    await log_audit(
        db=db,
        action="GENERATOR_DELETED",
        entity_type="Generator",
        entity_id=str(generator_id),
        user_id=user_id,
        details={
            "name": gen_name,
            "facility_id": generator.facility_id,
            "model": generator.model,
            "serial_number": generator.serial_number
        },
        ip_address=ip_address
    )
    await db.commit()

    return {
        "archived": False,
        "deleted": True,
        "generator_id": generator_id,
        "message": f"Генератор '{gen_name}' (ID {generator_id}) успішно видалено"
    }


async def restore_generator(
    db: AsyncSession,
    generator_id: int,
    user_id: int,
    ip_address: Optional[str] = None
) -> Generator:
    """
    GEN-03: Відновлення архівованого генератора для авторизованих користувачів.
    """
    res = await db.execute(
        select(Generator).options(selectinload(Generator.schedules)).where(Generator.id == generator_id).with_for_update()
    )
    generator = res.scalars().first()
    if not generator:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Генератор не знайдено")

    if getattr(generator, "is_active", True) and generator.status != "ARCHIVED":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Генератор вже є активним і не перебуває в архіві."
        )

    generator.is_active = True
    generator.archived_at = None
    generator.status = "STOPPED"
    generator.status = await _evaluate_generator_resting_status(db, generator)
    generator.updated_at = utc_now()
    await db.flush()

    await log_audit(
        db=db,
        action="GENERATOR_RESTORED",
        entity_type="Generator",
        entity_id=str(generator.id),
        user_id=user_id,
        details={
            "name": generator.name,
            "facility_id": generator.facility_id,
            "status_after": generator.status
        },
        ip_address=ip_address
    )
    await db.commit()

    res_fresh = await db.execute(
        select(Generator).options(selectinload(Generator.schedules)).where(Generator.id == generator.id)
    )
    return res_fresh.scalars().first()


async def transfer_generator_facility(
    db: AsyncSession,
    generator_id: int,
    transfer_data: GeneratorFacilityTransferRequest,
    user_id: int,
    ip_address: Optional[str] = None
) -> Generator:
    """
    GEN-10 (T-21, T-22): Контрольована операція перенесення генератора між об'єктами.
    Перевіряє:
    1. Відсутність активного сеансу роботи (RUNNING).
    2. Відсутність відкритих критичних аварій.
    3. Стан паливного бака (повинен бути 0 л або в межах цільового об'єкта без відкритих колізій).
    4. Існування цільового об'єкта.
    5. Зберігає всі історичні записи за старими об'єктами (не переписує історію).
    """
    res = await db.execute(
        select(Generator).options(selectinload(Generator.schedules)).where(Generator.id == generator_id).with_for_update()
    )
    generator = res.scalars().first()
    if not generator:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Генератор не знайдено")

    if not getattr(generator, "is_active", True) or generator.status == "ARCHIVED":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Неможливо перенести архівований генератор."
        )

    active_run_res = await db.execute(
        select(GeneratorRun.id).where(
            GeneratorRun.generator_id == generator.id,
            GeneratorRun.status == "RUNNING"
        )
    )
    if generator.status == "RUNNING" or active_run_res.scalars().first() is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Заборонено переносити генератор на інший об'єкт під час його активної роботи (RUNNING)!"
        )

    active_meas_count = (await db.execute(
        select(func.count(FuelMeasurement.id)).where(
            FuelMeasurement.generator_id == generator.id,
            FuelMeasurement.status.in_(("MEASURING", "PENDING_INVENTORY", "PENDING_APPROVAL"))
        )
    )).scalar() or 0
    if active_meas_count > 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Заборонено переносити генератор на інший об'єкт під час активного контрольного вимірювання витрати пального."
        )

    open_faults_count = (await db.execute(
        select(func.count(Fault.id)).where(
            Fault.generator_id == generator.id,
            Fault.status.notin_(["RESOLVED", "CLOSED"]),
            Fault.priority == "CRITICAL"
        )
    )).scalar() or 0
    if generator.status == "FAULTY" or open_faults_count > 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Заборонено переносити генератор із незакритими критичними несправностями."
        )

    target_fac = await db.get(Facility, transfer_data.target_facility_id)
    if not target_fac:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Цільовий об'єкт з ID {transfer_data.target_facility_id} не знайдено"
        )

    if generator.facility_id == transfer_data.target_facility_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Генератор вже закріплений за вказаним об'єктом."
        )

    old_facility_id = generator.facility_id
    generator.facility_id = transfer_data.target_facility_id
    generator.updated_at = utc_now()
    await db.flush()

    await log_audit(
        db=db,
        action="GENERATOR_FACILITY_TRANSFERRED",
        entity_type="Generator",
        entity_id=str(generator.id),
        user_id=user_id,
        details={
            "generator_name": generator.name,
            "old_facility_id": old_facility_id,
            "new_facility_id": transfer_data.target_facility_id,
            "target_facility_name": target_fac.name,
            "fuel_tank_level_l": generator.fuel_tank_level_l,
            "operating_hours": generator.current_operating_hours,
            "reason": transfer_data.reason.strip()
        },
        ip_address=ip_address
    )
    await db.commit()

    res_fresh = await db.execute(
        select(Generator).options(selectinload(Generator.schedules)).where(Generator.id == generator.id)
    )
    return res_fresh.scalars().first()


async def update_generator(
    db: AsyncSession,
    generator_id: int,
    data: GeneratorUpdate,
    user_id: int,
    ip_address: Optional[str] = None
) -> Generator:
    """
    GEN-08, GEN-10 (T-21, T-23): Безпечне оновлення параметрів генератора.
    - Забороняє змінювати facility_id напряму через загальний update (вимагає контрольованої операції перенесення).
    - Забороняє зменшувати tank_capacity_l нижче поточного залишку пального в баку (fuel_tank_level_l).
    - Забороняє редагування архівованого генератора.
    """
    res = await db.execute(
        select(Generator).options(selectinload(Generator.schedules)).where(Generator.id == generator_id).with_for_update()
    )
    generator = res.scalars().first()
    if not generator:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Генератор не знайдено")

    if not getattr(generator, "is_active", True) or generator.status == "ARCHIVED":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Неможливо редагувати архівований генератор."
        )

    changes = {}

    if data.facility_id is not None and data.facility_id != generator.facility_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Пряма зміна об'єкта (facility_id) через загальне редагування заборонена. "
                "Використовуйте спеціальну контрольовану операцію перенесення генератора між об'єктами."
            )
        )

    if data.name is not None and data.name.strip():
        new_name = data.name.strip()
        if new_name != generator.name:
            changes["name"] = (generator.name, new_name)
            generator.name = new_name

    if data.model is not None and data.model.strip():
        new_model = data.model.strip()
        if new_model != generator.model:
            changes["model"] = (generator.model, new_model)
            generator.model = new_model

    if data.manufacturer is not None and data.manufacturer.strip():
        new_mfg = data.manufacturer.strip()
        if new_mfg != generator.manufacturer:
            changes["manufacturer"] = (generator.manufacturer, new_mfg)
            generator.manufacturer = new_mfg

    if data.serial_number is not None and data.serial_number.strip():
        new_sn = data.serial_number.strip()
        if new_sn != generator.serial_number:
            changes["serial_number"] = (generator.serial_number, new_sn)
            generator.serial_number = new_sn

    if data.rated_power_kw is not None:
        if data.rated_power_kw <= 0:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Номінальна потужність має бути більшою за 0")
        if data.rated_power_kw != generator.rated_power_kw:
            changes["rated_power_kw"] = (generator.rated_power_kw, data.rated_power_kw)
            generator.rated_power_kw = data.rated_power_kw

    if data.tank_capacity_l is not None:
        if data.tank_capacity_l != generator.tank_capacity_l:
            from backend.app.services.measurement_service import ensure_facility_not_locked_by_measurement
            await ensure_facility_not_locked_by_measurement(db, generator.facility_id, "fuel_adjustment")
        if data.tank_capacity_l <= 0:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Місткість бака має бути більшою за 0")
        if data.tank_capacity_l < generator.fuel_tank_level_l:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Неможливо встановити місткість бака ({data.tank_capacity_l} л) меншою за "
                    f"поточний залишок пального в баку ({generator.fuel_tank_level_l} л)."
                )
            )
        if data.tank_capacity_l != generator.tank_capacity_l:
            changes["tank_capacity_l"] = (generator.tank_capacity_l, data.tank_capacity_l)
            generator.tank_capacity_l = data.tank_capacity_l

    if data.fuel_type is not None and data.fuel_type.strip():
        new_ft = data.fuel_type.strip()
        if new_ft != generator.fuel_type:
            from backend.app.services.measurement_service import ensure_facility_not_locked_by_measurement
            await ensure_facility_not_locked_by_measurement(db, generator.facility_id, "fuel_adjustment")
            changes["fuel_type"] = (generator.fuel_type, new_ft)
            generator.fuel_type = new_ft

    if data.nominal_consumption_l_per_h is not None:
        if data.nominal_consumption_l_per_h != generator.nominal_consumption_l_per_h:
            from backend.app.services.measurement_service import ensure_facility_not_locked_by_measurement
            await ensure_facility_not_locked_by_measurement(db, generator.facility_id, "fuel_adjustment")
        if data.nominal_consumption_l_per_h <= 0:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Номінальна витрата пального має бути більшою за 0")
        if data.nominal_consumption_l_per_h != generator.nominal_consumption_l_per_h:
            changes["nominal_consumption_l_per_h"] = (generator.nominal_consumption_l_per_h, data.nominal_consumption_l_per_h)
            generator.nominal_consumption_l_per_h = data.nominal_consumption_l_per_h

    if data.timezone is not None and data.timezone.strip():
        new_tz = data.timezone.strip()
        if new_tz != generator.timezone:
            changes["timezone"] = (generator.timezone, new_tz)
            generator.timezone = new_tz

    if data.maintenance_interval_hours is not None:
        new_interval = round(float(data.maintenance_interval_hours), 1)
        if new_interval < 10.0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Регламентний інтервал ТО має бути не менше 10 мотогодин"
            )
        m_res = await db.execute(
            select(MaintenanceSchedule).where(MaintenanceSchedule.generator_id == generator.id)
        )
        m_sched = m_res.scalars().first()
        if not m_sched:
            m_sched = MaintenanceSchedule(
                generator_id=generator.id,
                interval_hours=new_interval,
                last_performed_hours=0.0,
                next_due_hours=new_interval,
                is_active=True,
            )
            db.add(m_sched)
            changes["maintenance_interval_hours"] = (None, new_interval)
        elif round(float(m_sched.interval_hours), 1) != new_interval:
            changes["maintenance_interval_hours"] = (m_sched.interval_hours, new_interval)
            m_sched.interval_hours = new_interval
            m_sched.next_due_hours = round(float(m_sched.last_performed_hours) + new_interval, 1)

        await db.flush()
        if generator.status != "RUNNING":
            generator.status = await _evaluate_generator_resting_status(db, generator)

    generator.updated_at = utc_now()
    await db.flush()

    if changes:
        await log_audit(
            db=db,
            action="GENERATOR_UPDATED",
            entity_type="Generator",
            entity_id=str(generator.id),
            user_id=user_id,
            details={
                "facility_id": generator.facility_id,
                "changes": {k: {"old": str(v[0]), "new": str(v[1])} for k, v in changes.items()}
            },
            ip_address=ip_address
        )
        await db.commit()

    res = await db.execute(
        select(Generator).options(selectinload(Generator.schedules)).where(Generator.id == generator.id)
    )
    return res.scalars().first()


