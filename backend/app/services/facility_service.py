import datetime
from typing import List, Optional
from fastapi import HTTPException, status
from sqlalchemy import delete as sql_delete, select, func, update
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.database import utc_now
from backend.app.models.facility import Facility
from backend.app.models.generator import Generator
from backend.app.models.fuel import FuelStock
from backend.app.schemas.facility import FacilityCreate, FacilityUpdate, FacilityOut
from backend.app.services.audit_service import log_audit


async def get_all_facilities(db: AsyncSession) -> List[FacilityOut]:
    result = await db.execute(
        select(Facility).options(
            selectinload(Facility.generators),
            selectinload(Facility.fuel_stocks),
            selectinload(Facility.users)
        ).order_by(Facility.id.asc())
    )
    facilities = result.scalars().all()

    out = []
    for f in facilities:
        out.append(
            FacilityOut(
                id=f.id,
                name=f.name,
                address=f.address,
                description=f.description,
                timezone=f.timezone,
                yasno_enabled=bool(f.yasno_enabled),
                yasno_region_id=f.yasno_region_id,
                yasno_dso_id=f.yasno_dso_id,
                yasno_group=f.yasno_group,
                default_fuel_provider=getattr(f, "default_fuel_provider", "wog") or "wog",
                created_at=f.created_at,
                updated_at=f.updated_at,
                generator_count=len(f.generators),
                fuel_stock_count=len(f.fuel_stocks),
            )
        )
    return out


async def get_facility_by_id(db: AsyncSession, facility_id: int) -> FacilityOut:
    result = await db.execute(
        select(Facility).options(
            selectinload(Facility.generators),
            selectinload(Facility.fuel_stocks),
            selectinload(Facility.users)
        ).where(Facility.id == facility_id)
    )
    f = result.scalars().first()
    if not f:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Об'єкт з ID {facility_id} не знайдено"
        )
    return FacilityOut(
        id=f.id,
        name=f.name,
        address=f.address,
        city=getattr(f, "city", None),
        description=f.description,
        timezone=f.timezone,
        yasno_enabled=bool(f.yasno_enabled),
        yasno_region_id=f.yasno_region_id,
        yasno_dso_id=f.yasno_dso_id,
        yasno_group=f.yasno_group,
        default_fuel_provider=getattr(f, "default_fuel_provider", "wog") or "wog",
        created_at=f.created_at,
        updated_at=f.updated_at,
        generator_count=len(f.generators),
        fuel_stock_count=len(f.fuel_stocks),
    )


async def create_facility(
    db: AsyncSession,
    data: FacilityCreate,
    user_id: int,
    ip_address: Optional[str] = None
) -> FacilityOut:
    # Check name unique
    existing = await db.execute(select(Facility).where(Facility.name == data.name.strip()))
    if existing.scalars().first():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Об'єкт з назвою '{data.name.strip()}' вже існує"
        )

    now = utc_now()
    clean_city_val = None
    if getattr(data, "city", None) and data.city.strip():
        from backend.app.services.weather_service import clean_city_and_region
        clean_city_val, _ = clean_city_and_region(data.city, data.address, data.name)

    from backend.app.services.yasno_service import resolve_yasno_region_id
    eff_dso_id = data.yasno_dso_id if data.yasno_dso_id is not None else 301
    eff_region_id = resolve_yasno_region_id(eff_dso_id, data.yasno_region_id)

    facility = Facility(
        name=data.name.strip(),
        address=data.address.strip() if data.address else None,
        city=clean_city_val,
        description=data.description.strip() if data.description else None,
        timezone=data.timezone.strip() if data.timezone else "Europe/Kyiv",
        yasno_enabled=bool(data.yasno_enabled),
        yasno_region_id=eff_region_id,
        yasno_dso_id=eff_dso_id,
        yasno_group=data.yasno_group.strip() if data.yasno_group else None,
        default_fuel_provider=(data.default_fuel_provider.strip().lower() if data.default_fuel_provider else "wog") or "wog",
        created_at=now,
        updated_at=now,
    )
    db.add(facility)
    await db.flush()

    # Automatically create a default fuel stock for this facility
    default_stock = FuelStock(
        facility_id=facility.id,
        name=f"Склад ПММ ({facility.name})",
        fuel_type="А-95",
        current_balance_l=0.0
    )
    db.add(default_stock)
    await db.flush()

    await log_audit(
        db=db,
        action="FACILITY_CREATED",
        entity_type="Facility",
        entity_id=str(facility.id),
        user_id=user_id,
        details={"name": facility.name, "address": facility.address},
        ip_address=ip_address
    )
    await db.commit()

    return await get_facility_by_id(db, facility.id)


async def update_facility(
    db: AsyncSession,
    facility_id: int,
    data: FacilityUpdate,
    user_id: int,
    ip_address: Optional[str] = None
) -> FacilityOut:
    result = await db.execute(select(Facility).where(Facility.id == facility_id))
    facility = result.scalars().first()
    if not facility:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Об'єкт з ID {facility_id} не знайдено"
        )

    if data.name is not None and data.name.strip() != facility.name:
        existing = await db.execute(
            select(Facility).where(Facility.name == data.name.strip(), Facility.id != facility_id)
        )
        if existing.scalars().first():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Об'єкт з назвою '{data.name.strip()}' вже існує"
            )
        facility.name = data.name.strip()

    if data.address is not None:
        facility.address = data.address.strip() if data.address else None
    if getattr(data, "city", None) is not None:
        if data.city and data.city.strip():
            from backend.app.services.weather_service import clean_city_and_region
            clean_c, _ = clean_city_and_region(data.city, data.address or facility.address, data.name or facility.name)
            facility.city = clean_c
        else:
            facility.city = None
        from backend.app.services.weather_service import clear_weather_cache
        from backend.app.services.alert_service import clear_alerts_cache
        clear_weather_cache()
        clear_alerts_cache()
    if data.description is not None:
        facility.description = data.description.strip() if data.description else None
    if data.timezone is not None:
        facility.timezone = data.timezone.strip()
    if data.yasno_enabled is not None:
        facility.yasno_enabled = bool(data.yasno_enabled)
    if data.yasno_dso_id is not None:
        facility.yasno_dso_id = data.yasno_dso_id
        from backend.app.services.yasno_service import resolve_yasno_region_id
        facility.yasno_region_id = resolve_yasno_region_id(data.yasno_dso_id, data.yasno_region_id)
    elif data.yasno_region_id is not None:
        facility.yasno_region_id = data.yasno_region_id
    if data.yasno_group is not None:
        facility.yasno_group = data.yasno_group.strip() if data.yasno_group else None
    if data.default_fuel_provider is not None:
        facility.default_fuel_provider = data.default_fuel_provider.strip().lower() or "wog"

    facility.updated_at = utc_now()
    await db.flush()

    await log_audit(
        db=db,
        action="FACILITY_UPDATED",
        entity_type="Facility",
        entity_id=str(facility.id),
        user_id=user_id,
        details={"name": facility.name, "address": facility.address},
        ip_address=ip_address
    )
    await db.commit()

    return await get_facility_by_id(db, facility.id)


async def delete_facility(
    db: AsyncSession,
    facility_id: int,
    user_id: int,
    cascade: bool = False,
    ip_address: Optional[str] = None
) -> dict:
    count_res = await db.execute(select(func.count(Facility.id)))
    total_facilities = count_res.scalar() or 0
    if total_facilities <= 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Неможливо видалити єдиний об'єкт у системі"
        )

    result = await db.execute(
        select(Facility)
        .options(
            selectinload(Facility.generators),
            selectinload(Facility.fuel_stocks),
            selectinload(Facility.users)
        )
        .where(Facility.id == facility_id)
        .with_for_update()
    )
    facility = result.scalars().first()
    if not facility:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Об'єкт з ID {facility_id} не знайдено"
        )

    for gen in facility.generators:
        if gen.status == "RUNNING":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Неможливо видалити об'єкт: генератор '{gen.name}' наразі працює!"
            )

    if facility.generators and not cascade:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Неможливо видалити об'єкт, на якому зареєстровано {len(facility.generators)} генератор(ів). "
                   f"Увімкніть опцію каскадного видалення або спочатку видаліть генератори."
        )

    facility_name = facility.name

    from backend.app.models.audit import SystemAdjustment
    from backend.app.models.fuel import FuelReceipt, FuelTransfer
    from backend.app.models.canister import CanisterPool, CanisterTransaction
    from backend.app.models.notification import PushSubscription, NotificationLog
    from backend.app.models.measurement import FuelMeasurement
    from backend.app.models.user import User
    from backend.app.services.measurement_service import get_active_facility_measurement

    if await get_active_facility_measurement(db, facility_id) is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Неможливо видалити об'єкт під час активного вимірювання витрати пального. Спочатку завершіть або скасуйте замір."
        )

    # Check if any historical accounting records reference this facility, its stocks, or its generators
    stock_ids = [s.id for s in facility.fuel_stocks]
    gen_ids = [g.id for g in facility.generators]

    receipts_cond = (FuelReceipt.facility_id == facility_id)
    transfers_cond = (FuelTransfer.facility_id == facility_id)
    if stock_ids:
        receipts_cond = receipts_cond | (FuelReceipt.stock_id.in_(stock_ids))
        transfers_cond = transfers_cond | (FuelTransfer.stock_id.in_(stock_ids))
    if gen_ids:
        transfers_cond = transfers_cond | (FuelTransfer.generator_id.in_(gen_ids))

    receipts_count = int((await db.execute(select(func.count(FuelReceipt.id)).where(receipts_cond))).scalar() or 0)
    transfers_count = int((await db.execute(select(func.count(FuelTransfer.id)).where(transfers_cond))).scalar() or 0)
    can_tx_count = int((await db.execute(select(func.count(CanisterTransaction.id)).where(CanisterTransaction.facility_id == facility_id))).scalar() or 0)
    meas_count = int((await db.execute(select(func.count(FuelMeasurement.id)).where(FuelMeasurement.facility_id == facility_id))).scalar() or 0)

    gen_history_count = 0
    if gen_ids:
        from backend.app.models.generator import GeneratorRun
        from backend.app.models.maintenance import MaintenanceRecord
        from backend.app.models.fault import Fault
        runs_cnt = int((await db.execute(select(func.count(GeneratorRun.id)).where(GeneratorRun.generator_id.in_(gen_ids)))).scalar() or 0)
        maint_cnt = int((await db.execute(select(func.count(MaintenanceRecord.id)).where(MaintenanceRecord.generator_id.in_(gen_ids)))).scalar() or 0)
        fault_cnt = int((await db.execute(select(func.count(Fault.id)).where(Fault.generator_id.in_(gen_ids)))).scalar() or 0)
        gen_history_count = runs_cnt + maint_cnt + fault_cnt

    has_history = (receipts_count + transfers_count + can_tx_count + meas_count + gen_history_count) > 0

    def _clear_facility_settings_and_caches() -> list[str]:
        from backend.app.services.settings_service import get_runtime_setting
        from backend.app.services.weather_service import clear_weather_cache
        from backend.app.services.alert_service import clear_alerts_cache
        clear_weather_cache()
        clear_alerts_cache()
        to_clear = []
        if get_runtime_setting("default_facility_id") == facility_id:
            to_clear.extend(["default_facility_id", "default_generator_id", "default_fuel_stock_id"])
        if get_runtime_setting("email_weekly_facility_id") == facility_id:
            to_clear.extend(["email_weekly_facility_id", "email_weekly_generator_id"])
        return to_clear

    if has_history:
        if not cascade:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Об'єкт '{facility_name}' містить історію обліку "
                    f"(надходжень: {receipts_count}, заправок: {transfers_count}, "
                    f"транзакцій каністр: {can_tx_count}, замірів: {meas_count}). "
                    f"Фізичне видалення заборонено; використайте cascade=true для безпечної архівації."
                ),
            )

        # Safe archive (Variant A): deactivate stocks, pools, and generators; preserve ALL history intact
        now_ts = utc_now()
        await db.execute(update(User).where(User.facility_id == facility_id).values(facility_id=None))
        await db.execute(update(FuelStock).where(FuelStock.facility_id == facility_id).values(is_active=False, updated_at=now_ts))
        await db.execute(update(CanisterPool).where(CanisterPool.facility_id == facility_id).values(is_active=False, updated_at=now_ts))
        if gen_ids:
            await db.execute(
                update(Generator)
                .where(Generator.id.in_(gen_ids))
                .values(is_active=False, archived_at=now_ts, updated_at=now_ts)
            )

        from backend.app.services.settings_service import set_runtime_setting
        from backend.app.models.settings import SystemSetting
        keys_to_clear = _clear_facility_settings_and_caches()
        if keys_to_clear:
            await db.execute(
                update(SystemSetting).where(SystemSetting.key.in_(keys_to_clear)).values(value_json="null")
            )
            for k in keys_to_clear:
                set_runtime_setting(k, None)

        await log_audit(
            db=db,
            action="FACILITY_ARCHIVED",
            entity_type="Facility",
            entity_id=str(facility_id),
            user_id=user_id,
            details={
                "name": facility_name,
                "cascade": True,
                "archived": True,
                "generators_archived": [g.name for g in facility.generators],
                "fuel_stocks_archived": [s.name for s in facility.fuel_stocks],
                "users_unbound_count": len(facility.users),
                "history_preserved": {
                    "fuel_receipts": receipts_count,
                    "fuel_transfers": transfers_count,
                    "canister_transactions": can_tx_count,
                    "measurements": meas_count,
                    "generator_history": gen_history_count,
                },
            },
            ip_address=ip_address,
        )
        await db.commit()
        return {
            "message": f"Об'єкт '{facility_name}' безпечно архівовано (історію обліку збережено)",
            "archived": True,
        }

    # No historical accounting records: proceed with clean hard delete of empty facility
    # 1. Unbind users assigned to this facility
    await db.execute(update(User).where(User.facility_id == facility_id).values(facility_id=None))
    for u in facility.users:
        u.facility_id = None

    # 2. Unbind system adjustments and logs assigned to this facility
    await db.execute(update(SystemAdjustment).where(SystemAdjustment.facility_id == facility_id).values(facility_id=None))
    await db.execute(update(PushSubscription).where(PushSubscription.facility_id == facility_id).values(facility_id=None))
    await db.execute(update(NotificationLog).where(NotificationLog.facility_id == facility_id).values(facility_id=None))

    # 3. Delete empty generators (no history) if cascade=True
    if cascade and facility.generators:
        for gen in list(facility.generators):
            await db.delete(gen)

    # 4. Delete empty canister pools and fuel stocks
    await db.execute(sql_delete(CanisterPool).where(CanisterPool.facility_id == facility_id))
    for stock in list(facility.fuel_stocks):
        await db.delete(stock)

    await db.delete(facility)
    await db.flush()

    # Clear both persisted DB settings and runtime cache if pointing to deleted facility
    from backend.app.services.settings_service import set_runtime_setting
    from backend.app.models.settings import SystemSetting
    keys_to_clear = _clear_facility_settings_and_caches()
    if keys_to_clear:
        await db.execute(
            update(SystemSetting)
            .where(SystemSetting.key.in_(keys_to_clear))
            .values(value_json="null")
        )
        for k in keys_to_clear:
            set_runtime_setting(k, None)
    await db.flush()

    deleted_gen_names = [g.name for g in facility.generators] if cascade else []
    deleted_stock_names = [s.name for s in facility.fuel_stocks]
    unbound_users_count = len(facility.users)

    await log_audit(
        db=db,
        action="FACILITY_DELETED",
        entity_type="Facility",
        entity_id=str(facility_id),
        user_id=user_id,
        details={
            "name": facility_name,
            "cascade": cascade,
            "generators_deleted": deleted_gen_names,
            "fuel_stocks_deleted": deleted_stock_names,
            "users_unbound_count": unbound_users_count
        },
        ip_address=ip_address
    )
    await db.commit()

    return {"message": f"Об'єкт '{facility_name}' успішно видалено", "archived": False}
