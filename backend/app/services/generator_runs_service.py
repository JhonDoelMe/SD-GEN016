"""Generator retroactive manual runs, test-run flagging/cleanup, and off-hours run-time editing."""

import datetime
from typing import Optional, Dict, Any, List
from fastapi import HTTPException, status
from sqlalchemy import select, delete, func, or_, and_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.timezone import now_utc, utc_now, get_facility_tz
from backend.app.models.generator import Generator, GeneratorSchedule, GeneratorRun
from backend.app.models.maintenance import MaintenanceSchedule
from backend.app.models.fault import Fault
from backend.app.models.fuel import FuelTransfer
from backend.app.models.facility import Facility
from backend.app.models.user import User
from backend.app.models.measurement import FuelMeasurement
from backend.app.schemas.generator import GeneratorManualRunCreate
from backend.app.services.audit_service import log_audit
from backend.app.services.settings_service import get_runtime_setting
from backend.app.services.fuel_service import (
    validate_and_reconcile_generator_tank_level,
    consume_generator_fuel,
    normalize_fuel_family,
)
from backend.app.services.generator_service import (
    _normalize_to_utc_naive,
    _evaluate_generator_resting_status,
)


async def add_manual_run(
    db: AsyncSession,
    generator_id: int,
    user_id: int,
    data: GeneratorManualRunCreate,
    ip_address: Optional[str] = None,
    facility_id: Optional[int] = None
) -> GeneratorRun:
    """
    GEN-02, GEN-04, GEN-07, GEN-09, GEN-12, GEN-13, GEN-16:
    Безпечне внесення сеансу роботи генератора вручну (з паперового журналу).
    - Підтримує idempotency_key та захист від повторного внесення однакового інтервалу (T-05).
    - Нормалізує start_time / end_time з урахуванням часового поясу об'єкта/генератора (T-19, T-20).
    - Забороняє перетин часових інтервалів з іншими завершеними сеансами (T-06) та активним сеансом RUNNING (T-07).
    - Перевіряє хронологічну послідовність показників лічильника мотогодин (T-08, T-09).
    - Списує пальне через єдиний механізм fuel_service із забороною від'ємного залишку бака (T-10).
    - Зберігає цілісність статусу генератора (T-24).
    """
    # 0. Idempotency check (verified against generator_id & facility_id to prevent cross-facility leaks)
    clean_idem_key = data.idempotency_key.strip() if data.idempotency_key and data.idempotency_key.strip() else None
    if clean_idem_key:
        idem_res = await db.execute(
            select(GeneratorRun)
            .options(selectinload(GeneratorRun.user), selectinload(GeneratorRun.generator))
            .where(GeneratorRun.idempotency_key == clean_idem_key)
        )
        existing_idem = idem_res.scalars().first()
        if existing_idem:
            ex_fac_id = existing_idem.generator.facility_id if existing_idem.generator else None
            if facility_id is not None and ex_fac_id != facility_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Ключ ідемпотентності вже використано іншим об'єктом.",
                )
            if existing_idem.generator_id != generator_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Ключ ідемпотентності вже використано для іншого генератора.",
                )
            return existing_idem

    # 1. Lock Generator row
    res = await db.execute(select(Generator).where(Generator.id == generator_id).with_for_update())
    generator = res.scalars().first()
    if not generator:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Генератор не знайдено")

    if facility_id is not None and generator.facility_id != facility_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Доступ заборонено: генератор належить до іншого об'єкта."
        )

    if not getattr(generator, "is_active", True) or generator.status == "ARCHIVED":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Неможливо додати ручний сеанс для архівованого генератора."
        )

    if not generator.is_configured:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Генератор не налаштовано. Виконайте початкове налаштування перед внесенням сеансів."
        )

    from backend.app.services.measurement_service import (
        ensure_facility_not_locked_by_measurement,
        is_generator_in_measurement_mode,
    )
    await ensure_facility_not_locked_by_measurement(db, generator.facility_id, "generator_run")
    in_measurement_manual = await is_generator_in_measurement_mode(db, generator.id)

    # 2. Timezone normalization to naive UTC (GEN-09, T-19, T-20)
    start_dt = _normalize_to_utc_naive(data.start_time, generator.timezone)
    end_dt = _normalize_to_utc_naive(data.end_time, generator.timezone)

    if start_dt >= end_dt:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Час завершення роботи має бути пізнішим за час запуску"
        )

    # 3. Check for overlapping runs (both COMPLETED and active RUNNING) (GEN-02, GEN-13, T-05, T-06, T-07)
    current_utc = utc_now()
    existing_runs_res = await db.execute(
        select(GeneratorRun)
        .where(
            GeneratorRun.generator_id == generator.id,
            GeneratorRun.is_test == False,
            GeneratorRun.status != "TEST",
        )
        .order_by(GeneratorRun.start_time.asc())
    )
    existing_runs = existing_runs_res.scalars().all()

    for r in existing_runs:
        r_start = r.start_time
        r_end = r.end_time if r.end_time is not None else max(current_utc, end_dt)
        if r_start == start_dt and r.end_time == end_dt:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Дублікат сеансу: запис роботи за період {start_dt} — {end_dt} вже існує (ID {r.id})."
            )
        # Half-open interval overlap check: max(start1, start2) < min(end1, end2)
        if start_dt < r_end and end_dt > r_start:
            if r.status == "RUNNING":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Часовий інтервал ручного запису ({start_dt} — {end_dt}) перетинається "
                        f"з поточним активним сеансом роботи генератора (ID {r.id}, запущено о {r_start})."
                    )
                )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Часовий інтервал ручного запису ({start_dt} — {end_dt}) перетинається "
                    f"з існуючим історичним сеансом роботи (ID {r.id}: {r_start} — {r_end})."
                )
            )

    if end_dt > current_utc + datetime.timedelta(minutes=2):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Час завершення ручного сеансу не може бути у майбутньому."
        )

    # 4. Separate calendar duration from engine hours (GEN-07)
    duration_seconds = max(1, int((end_dt - start_dt).total_seconds()))
    calendar_hours = round(duration_seconds / 3600.0, 3)

    # 5. Operating hours and chronological validation (GEN-02, T-08, T-09)
    start_hours = data.start_hours if data.start_hours is not None else generator.current_operating_hours
    if data.end_hours is not None:
        if data.end_hours < start_hours:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Кінцеві мотогодини ({data.end_hours}) не можуть бути меншими за початкові ({start_hours})"
            )
        end_hours = round(float(data.end_hours), 3)
        hours_worked = round(end_hours - start_hours, 2)
        duration_hours = hours_worked if hours_worked > 0 else calendar_hours

        # Typo Guard for manual log entries:
        time_diff_hours = duration_seconds / 3600.0
        is_suspicious_manual = (hours_worked > 24.0) or (abs(hours_worked - time_diff_hours) > 3.0)
        if is_suspicious_manual and not data.force_confirm:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Запобіжник помилки вводу: напрацювання за лічильником ({hours_worked:.2f} год) суттєво розходиться "
                    f"із часовим інтервалом запису ({time_diff_hours:.2f} год). "
                    f"Перевірте мотогодини або підтвердіть дію."
                )
            )
    else:
        duration_hours = calendar_hours
        end_hours = round(start_hours + duration_hours, 2)

    # Chronological counter check when both start_hours and end_hours are explicitly provided
    if data.start_hours is not None or data.end_hours is not None:
        preceding_runs = [r for r in existing_runs if r.end_time is not None and r.end_time <= start_dt and r.end_hours is not None]
        if preceding_runs:
            max_prev_end_hours = max(r.end_hours for r in preceding_runs)
            if start_hours < max_prev_end_hours:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Порушення хронології мотогодин: початкові мотогодини ({start_hours}) менші "
                        f"за кінцеві мотогодини попереднього сеансу ({max_prev_end_hours})."
                    )
                )
        succeeding_runs = [r for r in existing_runs if r.start_time >= end_dt and r.start_hours is not None]
        if succeeding_runs:
            min_next_start_hours = min(r.start_hours for r in succeeding_runs)
            if end_hours > min_next_start_hours:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Порушення хронології мотогодин: кінцеві мотогодини ({end_hours}) перевищують "
                        f"початкові мотогодини наступного за часом сеансу ({min_next_start_hours})."
                    )
                )

    # 6. Fuel consumption via unified fuel_service (GEN-04, T-10)
    if data.fuel_consumed_l is not None:
        if data.fuel_consumed_l < 0:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Витрачене паливо не може бути від'ємним")
        calculated_consumption = round(float(data.fuel_consumed_l), 3)
    else:
        calculated_consumption = round(duration_hours * generator.nominal_consumption_l_per_h, 3)

    fuel_res = await consume_generator_fuel(
        db=db,
        generator=generator,
        consumed_l=calculated_consumption,
        user_id=user_id,
        ip_address=ip_address,
        allow_system_clamp=True,
        suppress_deficit_audit=in_measurement_manual,
    )
    tank_deducted_manual = float(fuel_res.get("tank_deducted_l", calculated_consumption))

    # 7. Create manual run record without mutating other historical runs
    run = GeneratorRun(
        generator_id=generator.id,
        user_id=user_id,
        start_time=start_dt,
        end_time=end_dt,
        start_hours=start_hours,
        end_hours=end_hours,
        duration_seconds=duration_seconds,
        duration_hours=duration_hours,
        start_fuel_level_l=fuel_res["start_fuel_l"],
        end_fuel_level_l=fuel_res["end_fuel_l"],
        calculated_consumption_l=tank_deducted_manual,
        status="COMPLETED",
        note=data.note.strip() if data.note else "Внесено вручну (запис з паперового журналу)",
        idempotency_key=clean_idem_key
    )
    db.add(run)

    # 8. Update generator metrics and preserve status consistency (GEN-16, T-24)
    generator.current_operating_hours = max(generator.current_operating_hours, end_hours)
    generator.updated_at = utc_now()

    if generator.status != "RUNNING":
        generator.status = await _evaluate_generator_resting_status(db, generator)

    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if clean_idem_key:
            idem_retry = await db.execute(
                select(GeneratorRun)
                .options(selectinload(GeneratorRun.user), selectinload(GeneratorRun.generator))
                .where(GeneratorRun.idempotency_key == clean_idem_key)
            )
            existing = idem_retry.scalars().first()
            if existing:
                ex_fac_id = existing.generator.facility_id if existing.generator else None
                if facility_id is not None and ex_fac_id != facility_id:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Ключ ідемпотентності вже використано іншим об'єктом.",
                    ) from exc
                if existing.generator_id != generator_id:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Ключ ідемпотентності вже використано для іншого генератора.",
                    ) from exc
                return existing
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Конфлікт при збереженні ручного сеансу. Спробуйте повторити запит.",
        ) from exc

    h = duration_seconds // 3600
    m = (duration_seconds % 3600) // 60
    s = duration_seconds % 60
    duration_formatted = f"{h:02d}:{m:02d}:{s:02d}"

    await log_audit(
        db=db,
        action="GENERATOR_MANUAL_RUN_ADDED",
        entity_type="Generator",
        entity_id=str(generator.id),
        user_id=user_id,
        details={
            "run_id": run.id,
            "facility_id": generator.facility_id,
            "start_time": str(start_dt),
            "end_time": str(end_dt),
            "start_hours": start_hours,
            "end_hours": end_hours,
            "duration_seconds": duration_seconds,
            "duration_formatted": duration_formatted,
            "duration_hours": duration_hours,
            "calculated_consumption_l": calculated_consumption,
            "new_operating_hours": generator.current_operating_hours,
            "new_fuel_tank_level_l": generator.fuel_tank_level_l,
            "status_after": generator.status,
            "note": run.note
        },
        ip_address=ip_address
    )
    await db.commit()

    q_fresh = (
        select(GeneratorRun)
        .options(selectinload(GeneratorRun.user))
        .where(GeneratorRun.id == run.id)
    )
    res_fresh = await db.execute(q_fresh)
    return res_fresh.scalar_one()


async def toggle_run_test_flag(
    db: AsyncSession,
    run_id: int,
    is_test: bool,
    user_id: int,
    ip_address: Optional[str] = None,
) -> GeneratorRun:
    """Позначає завершений короткий пуск як тестовий (виключає зі звітів) або повертає у робочі."""
    from backend.app.services.measurement_service import is_generator_in_measurement_mode

    res = await db.execute(
        select(GeneratorRun)
        .options(selectinload(GeneratorRun.user))
        .where(GeneratorRun.id == run_id)
        .with_for_update()
    )
    run = res.scalars().first()
    if not run:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Запис пуску не знайдено")
    if run.status == "RUNNING":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Неможливо змінити статус активного (працюючого) сеансу")
    if await is_generator_in_measurement_mode(db, run.generator_id):
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail="Зміна статусу пуску заблокована під час активного контрольного заміру витрат палива.",
        )

    dur_sec = run.duration_seconds
    if dur_sec is None and run.start_time and run.end_time:
        dur_sec = max(0, int((run.end_time - run.start_time).total_seconds()))
    threshold = int(get_runtime_setting("test_run_threshold_seconds", 120) or 120)
    max_toggle_sec = max(threshold, 900)
    if is_test and run.status == "COMPLETED" and dur_sec is not None and dur_sec > max_toggle_sec:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Позначати як тестові дозволено лише короткі пуски (до {max_toggle_sec // 60} хв). "
                f"Для тривалих робочих змін використовуйте коригування часу."
            ),
        )

    old_is_test = bool(getattr(run, "is_test", False) or run.status == "TEST")
    run.is_test = bool(is_test)
    run.status = "TEST" if is_test else "COMPLETED"
    if is_test and not (run.note or "").startswith("[ТЕСТ]"):
        run.note = f"[ТЕСТ] {run.note}".strip() if run.note else "[ТЕСТ] Позначено адміністратором"
    elif not is_test and (run.note or "").startswith("[ТЕСТ]"):
        cleaned = (run.note or "").replace("[ТЕСТ] Позначено адміністратором", "").replace("[ТЕСТ]", "").strip()
        run.note = cleaned or None

    await log_audit(
        db=db,
        action="GENERATOR_RUN_TEST_TOGGLED",
        entity_type="GeneratorRun",
        entity_id=str(run.id),
        user_id=user_id,
        details={
            "generator_id": run.generator_id,
            "before_is_test": old_is_test,
            "after_is_test": bool(is_test),
            "duration_seconds": run.duration_seconds,
        },
        ip_address=ip_address,
    )
    await db.commit()
    return run


async def delete_test_run(
    db: AsyncSession,
    run_id: int,
    user_id: int,
    ip_address: Optional[str] = None,
) -> Dict[str, Any]:
    """Видаляє з журналу виключно тестовий пуск (робочі пуски та тривалі пуски зі списаним пальним захищені)."""
    from backend.app.services.measurement_service import is_generator_in_measurement_mode

    res = await db.execute(select(GeneratorRun).where(GeneratorRun.id == run_id).with_for_update())
    run = res.scalars().first()
    if not run:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Запис пуску не знайдено")
    if not (bool(getattr(run, "is_test", False)) or run.status == "TEST"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Видаляти дозволено лише тестові пуски. Спочатку позначте запис як тестовий."
        )
    if await is_generator_in_measurement_mode(db, run.generator_id):
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail="Видалення пуску заблоковано під час активного контрольного заміру витрат палива.",
        )

    dur_sec = run.duration_seconds
    if dur_sec is None and run.start_time and run.end_time:
        dur_sec = max(0, int((run.end_time - run.start_time).total_seconds()))
    threshold = int(get_runtime_setting("test_run_threshold_seconds", 120) or 120)
    max_toggle_sec = max(threshold, 900)
    has_accounting_impact = (float(run.calculated_consumption_l or 0.0) > 0.0) or (
        run.start_hours is not None and run.end_hours is not None and float(run.end_hours) > float(run.start_hours)
    )
    if has_accounting_impact and dur_sec is not None and dur_sec > max_toggle_sec:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Неможливо видалити тривалий пуск зі зміненими мотогодинами або списаним пальним. "
                "Для виправлення використовуйте коригування часу."
            ),
        )

    info = {
        "deleted_run_id": run.id,
        "generator_id": run.generator_id,
        "duration_seconds": run.duration_seconds,
        "start_time": str(run.start_time),
    }
    await db.delete(run)
    await log_audit(
        db=db,
        action="GENERATOR_TEST_RUN_DELETED",
        entity_type="GeneratorRun",
        entity_id=str(run_id),
        user_id=user_id,
        details=info,
        ip_address=ip_address,
    )
    await db.commit()
    return info


async def cleanup_short_runs_as_test(
    db: AsyncSession,
    user_id: int,
    generator_id: Optional[int] = None,
    facility_id: Optional[int] = None,
    max_seconds: Optional[int] = None,
    delete_runs: bool = False,
    ip_address: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Масове очищення коротких пусків (< max_seconds, за замовчуванням test_run_threshold_seconds):
    - delete_runs=False: позначає знайдені COMPLETED пуски як TEST (is_test=True)
    - delete_runs=True: видаляє всі тестові пуски та короткі COMPLETED пуски < max_seconds
    """
    threshold = int(max_seconds) if max_seconds is not None else int(get_runtime_setting("test_run_threshold_seconds", 120) or 120)
    if threshold < 1:
        threshold = 120

    q = select(GeneratorRun).where(GeneratorRun.status != "RUNNING")
    if generator_id:
        q = q.where(GeneratorRun.generator_id == generator_id)
    elif facility_id:
        q = q.join(Generator, GeneratorRun.generator_id == Generator.id).where(Generator.facility_id == facility_id)

    runs = list((await db.execute(q)).scalars().all())
    affected_ids: List[int] = []
    marked_count = 0
    deleted_count = 0

    safe_base = int(get_runtime_setting("test_run_threshold_seconds", 120) or 120)
    max_safe_sec = max(safe_base, 900)

    for r in runs:
        dur_sec = r.duration_seconds
        if dur_sec is None and r.start_time and r.end_time:
            dur_sec = max(0, int((r.end_time - r.start_time).total_seconds()))
        is_already_test = bool(getattr(r, "is_test", False) or r.status == "TEST")
        is_short = (dur_sec is not None) and (dur_sec < threshold)
        has_impact = (float(r.calculated_consumption_l or 0.0) > 0.0) or (
            r.start_hours is not None and r.end_hours is not None and float(r.end_hours) > float(r.start_hours)
        )
        is_protected_long = has_impact and dur_sec is not None and dur_sec > max_safe_sec

        if delete_runs:
            if (is_already_test or is_short) and not is_protected_long:
                affected_ids.append(r.id)
                await db.delete(r)
                deleted_count += 1
        else:
            if not is_already_test and is_short and not is_protected_long:
                r.is_test = True
                r.status = "TEST"
                if not (r.note or "").startswith("[ТЕСТ]"):
                    r.note = f"[ТЕСТ] {r.note}".strip() if r.note else f"[ТЕСТ] Короткий пуск (< {threshold} с)"
                affected_ids.append(r.id)
                marked_count += 1

    await log_audit(
        db=db,
        action="GENERATOR_SHORT_RUNS_CLEANUP",
        entity_type="GeneratorRun",
        entity_id=str(generator_id or facility_id or "all"),
        user_id=user_id,
        details={
            "generator_id": generator_id,
            "facility_id": facility_id,
            "threshold_seconds": threshold,
            "delete_runs": bool(delete_runs),
            "marked_count": marked_count,
            "deleted_count": deleted_count,
            "affected_ids": affected_ids[:100],
        },
        ip_address=ip_address,
    )
    await db.commit()
    return {
        "threshold_seconds": threshold,
        "delete_runs": bool(delete_runs),
        "marked_count": marked_count,
        "deleted_count": deleted_count,
    }


def _parse_hhmm_to_minutes(hhmm: str, default_min: int) -> int:
    try:
        parts = str(hhmm or "").strip().split(":")
        if len(parts) == 2:
            h, m = int(parts[0]), int(parts[1])
            if 0 <= h <= 24 and 0 <= m < 60:
                return min(1440, h * 60 + m)
    except Exception:
        pass
    return default_min


async def edit_run_times(
    db: AsyncSession,
    run_id: int,
    start_time: datetime.datetime,
    end_time: datetime.datetime,
    reason: str,
    user: Any,
    ip_address: Optional[str] = None,
    now_override_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """
    Коригування часу початку та закінчення завершеної робочої зміни (Admin / SuperAdmin):
    - Дозволено виключно у неробочий час (поза work_schedule_start..work_schedule_end) для ВСІХ (вкл. SuperAdmin).
    - Дозволено лише при зупиненому генераторі та без активного контрольного заміру.
    - Лише для завершених не-тестових змін (COMPLETED) у 48-годинному вікні після завершення.
    - Автоматично перераховує мотогодини генератора, графік ТО, витрату й залишок бака.
    - Якщо повернення палива перевищує об'єм бака — надлишок повертається на склад ПММ
      (і у резерв пулу каністр із автопідвищенням до повних каністр за наявності порожніх).
    """
    from decimal import Decimal
    from backend.app.models.canister import CanisterPool, CanisterTransaction
    from backend.app.models.fuel import FuelStock
    from backend.app.services.measurement_service import (
        ensure_facility_not_locked_by_measurement,
        is_generator_in_measurement_mode,
    )

    clean_reason = str(reason or "").strip()
    if len(clean_reason) < 3:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Вкажіть причину коригування (мінімум 3 символи)."
        )

    res_run = await db.execute(
        select(GeneratorRun)
        .options(selectinload(GeneratorRun.user))
        .where(GeneratorRun.id == run_id)
        .with_for_update()
    )
    run = res_run.scalars().first()
    if not run:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Запис зміни не знайдено")

    res_gen = await db.execute(
        select(Generator).where(Generator.id == run.generator_id).with_for_update()
    )
    generator = res_gen.scalars().first()
    if not generator:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Генератор не знайдено")

    # Facility isolation for non-superadmin
    if not getattr(user, "is_superadmin", False):
        if user.facility_id is None or user.facility_id != generator.facility_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Доступ заборонено: зміна належить до іншого об'єкта."
            )

    # Current UTC & facility local time
    now_u = now_override_utc.replace(tzinfo=None) if now_override_utc else now_utc(naive=True)
    fac_tz = get_facility_tz(generator.timezone)
    local_now = now_u.replace(tzinfo=datetime.timezone.utc).astimezone(fac_tz)

    # 1. Strict off-hours guard (for BOTH Admin and SuperAdmin)
    # Uses generator's active GeneratorSchedule when configured; otherwise global work_schedule_start..end
    gen_scheds = (
        await db.execute(
            select(GeneratorSchedule).where(
                GeneratorSchedule.generator_id == generator.id,
                GeneratorSchedule.is_active == True,  # noqa: E712
            )
        )
    ).scalars().all()
    if gen_scheds:
        from backend.app.core.timezone import is_within_work_schedule
        sched_dicts = [
            {"weekday": s.weekday, "start_time": s.start_time, "end_time": s.end_time, "is_active": s.is_active}
            for s in gen_scheds
        ]
        in_work_hours, _ = is_within_work_schedule(
            sched_dicts, dt=now_u, tz_name=generator.timezone, ignore_enforce_flag=True
        )
        if in_work_hours:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Редагування робочих змін дозволено виключно у неробочий час "
                    "(поза графіком генератора), щоб уникнути конфліктів обліку."
                ),
            )
    else:
        ws_start_str = str(get_runtime_setting("work_schedule_start", "08:00") or "08:00")
        ws_end_str = str(get_runtime_setting("work_schedule_end", "20:00") or "20:00")
        ws_start_min = _parse_hhmm_to_minutes(ws_start_str, 480)
        ws_end_min = _parse_hhmm_to_minutes(ws_end_str, 1200)
        cur_local_min = local_now.hour * 60 + local_now.minute
        if ws_start_min < ws_end_min and ws_start_min <= cur_local_min < ws_end_min:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Редагування робочих змін дозволено виключно у неробочий час "
                    f"(поза графіком {ws_start_str}–{ws_end_str}), щоб уникнути конфліктів обліку."
                ),
            )

    # 2. Generator must be stopped & no active run
    if generator.status == "RUNNING":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Неможливо редагувати зміну під час роботи генератора. Спочатку зупиніть генератор."
        )
    active_check = await db.execute(
        select(GeneratorRun.id).where(
            GeneratorRun.generator_id == generator.id,
            GeneratorRun.status == "RUNNING",
        ).limit(1)
    )
    if active_check.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Неможливо редагувати зміну: генератор має активний незавершений запуск."
        )

    # 3. Measurement / inventory lock guard
    await ensure_facility_not_locked_by_measurement(db, generator.facility_id, "generator_run")
    if await is_generator_in_measurement_mode(db, generator.id):
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail="Редагування змін заблоковано під час активного контрольного заміру витрат палива."
        )

    # 4. Run status & 48-hour edit window
    if run.status != "COMPLETED" or bool(getattr(run, "is_test", False)) or not run.end_time:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Редагувати час дозволено лише для завершених робочих змін (не тестових і не активних)."
        )
    age = now_u - run.end_time
    if age > datetime.timedelta(hours=48):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Редагування зміни доступне лише протягом 48 годин після її завершення."
        )

    # 5. Normalize & validate new timestamps
    new_start = _normalize_to_utc_naive(start_time, generator.timezone)
    new_end = _normalize_to_utc_naive(end_time, generator.timezone)
    if new_end <= new_start:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Час зупинки має бути пізніше часу запуску."
        )
    if new_end > now_u + datetime.timedelta(minutes=2):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Час зупинки не може бути у майбутньому."
        )
    new_dur_sec = int(round((new_end - new_start).total_seconds()))
    if new_dur_sec > 24 * 3600:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Тривалість однієї зміни не може перевищувати 24 години."
        )

    # 6. Check overlap with other non-test runs of the same generator
    overlap_res = await db.execute(
        select(GeneratorRun).where(
            GeneratorRun.generator_id == generator.id,
            GeneratorRun.id != run.id,
            GeneratorRun.is_test == False,
            GeneratorRun.status != "TEST",
            GeneratorRun.end_time.is_not(None),
            GeneratorRun.start_time < new_end,
            GeneratorRun.end_time > new_start,
        ).limit(1)
    )
    overlap_run = overlap_res.scalars().first()
    if overlap_run:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Новий часовий інтервал перетинається з іншою зміною (#{overlap_run.id})."
        )

    # 7. Calculate deltas & update run + generator + fuel tank + overflow to stock/reserve
    import json
    from decimal import Decimal
    from backend.app.models.audit import AuditLog

    old_start = run.start_time
    old_end = run.end_time
    old_dur_sec = run.duration_seconds if run.duration_seconds is not None else max(0, int(round((old_end - old_start).total_seconds())))
    old_dur_h = Decimal(str(run.duration_hours if run.duration_hours is not None else (old_dur_sec / 3600.0)))
    old_cons_l = Decimal(str(run.calculated_consumption_l if run.calculated_consumption_l is not None else 0)).quantize(Decimal("0.001"))

    nominal = Decimal(str(generator.nominal_consumption_l_per_h or 0))
    new_dur_h = (Decimal(new_dur_sec) / Decimal(3600)).quantize(Decimal("0.0001"))
    delta_h = (new_dur_h - old_dur_h).quantize(Decimal("0.0001"))
    new_end_hours_dec = (Decimal(str(run.start_hours or 0)) + new_dur_h).quantize(Decimal("0.0001"))

    # Check chronological counter consistency with succeeding non-test runs
    next_run_res = await db.execute(
        select(GeneratorRun)
        .where(
            GeneratorRun.generator_id == generator.id,
            GeneratorRun.id != run.id,
            GeneratorRun.is_test == False,  # noqa: E712
            GeneratorRun.status != "TEST",
            GeneratorRun.start_time >= new_end,
            GeneratorRun.start_hours.is_not(None),
        )
        .order_by(GeneratorRun.start_time.asc())
        .limit(1)
    )
    next_run = next_run_res.scalars().first()
    if next_run and new_end_hours_dec > Decimal(str(next_run.start_hours)) + Decimal("0.01"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Нові кінцеві мотогодини ({float(new_end_hours_dec):.2f}) перевищують початкові "
                f"мотогодини наступної зміни #{next_run.id} ({float(next_run.start_hours):.2f})."
            ),
        )

    # Load net previous stock refunds and unfunded shortage for this run (conservation invariant)
    net_stock_refunds: Dict[int, Decimal] = {}
    net_unfunded_shortage = Decimal("0.000")
    edit_logs = (
        await db.execute(
            select(AuditLog)
            .where(
                AuditLog.entity_type == "GeneratorRun",
                AuditLog.entity_id == str(run.id),
                AuditLog.action == "GENERATOR_RUN_TIME_EDITED",
            )
            .order_by(AuditLog.id.asc())
        )
    ).scalars().all()
    for lg in edit_logs:
        try:
            det = json.loads(lg.details_json or "{}")
        except Exception:
            continue
        sid = det.get("stock_refunded_id")
        ovf = Decimal(str(det.get("overflow_to_stock_l") or 0))
        rec = Decimal(str(det.get("reclaimed_from_stock_l") or 0))
        if sid is not None and ovf > 0:
            net_stock_refunds[int(sid)] = net_stock_refunds.get(int(sid), Decimal("0.000")) + ovf
        if sid is not None and rec > 0:
            net_stock_refunds[int(sid)] = max(Decimal("0.000"), net_stock_refunds.get(int(sid), Decimal("0.000")) - rec)
        net_unfunded_shortage += Decimal(str(det.get("unfunded_shortage_delta_l") or 0))
    net_unfunded_shortage = max(Decimal("0.000"), net_unfunded_shortage)

    # Also include initial unfunded fuel deficit logged when the run was stopped
    if not edit_logs:
        deficit_logs = (
            await db.execute(
                select(AuditLog.details_json).where(
                    AuditLog.entity_type == "Generator",
                    AuditLog.entity_id == str(generator.id),
                    AuditLog.action == "GENERATOR_FUEL_DEFICIT",
                )
            )
        ).scalars().all()
        for raw_d in deficit_logs:
            try:
                det_d = json.loads(raw_d or "{}")
                if det_d.get("run_id") == run.id:
                    net_unfunded_shortage += Decimal(str(det_d.get("fuel_shortage_l") or 0))
            except Exception:
                continue

    # Use run's own historical rate (prevents spurious jumps if generator.nominal_consumption_l_per_h changed later)
    theoretical_old_cons = (old_cons_l + net_unfunded_shortage).quantize(Decimal("0.001"))
    if old_dur_h > Decimal("0") and theoretical_old_cons > Decimal("0"):
        effective_rate = theoretical_old_cons / old_dur_h
    else:
        effective_rate = nominal

    theoretical_new_cons = (new_dur_h * effective_rate).quantize(Decimal("0.001"))
    theoretical_delta = (theoretical_new_cons - theoretical_old_cons).quantize(Decimal("0.001"))

    # Update fuel tank & overflow refund/reclaim strictly conserving fuel mass
    tank_before = Decimal(str(generator.fuel_tank_level_l or 0)).quantize(Decimal("0.001"))
    tank_cap = Decimal(str(generator.tank_capacity_l or 25)).quantize(Decimal("0.001"))
    tank_delta_l = Decimal("0.000")
    overflow_to_stock_l = Decimal("0.000")
    reclaimed_from_stock_l = Decimal("0.000")
    stock_refunded_id: Optional[int] = None
    canister_pool_id: Optional[int] = None
    canisters_promoted = 0
    unfunded_shortage_delta_l = Decimal("0.000")
    actual_cons_delta = Decimal("0.000")

    gen_family = normalize_fuel_family(generator.fuel_type)

    if theoretical_delta < Decimal("0"):
        # Shift shortened -> absorb unfunded shortage FIRST, then refund only real deducted fuel
        reduce_l = (-theoretical_delta).quantize(Decimal("0.001"))
        shortage_absorbed = min(reduce_l, net_unfunded_shortage)
        unfunded_shortage_delta_l = -shortage_absorbed
        refund_l = min(old_cons_l, (reduce_l - shortage_absorbed).quantize(Decimal("0.001")))
        actual_cons_delta = -refund_l

        if refund_l > Decimal("0.000"):
            free_space = max(Decimal("0"), (tank_cap - tank_before).quantize(Decimal("0.001")))
            tank_add = min(refund_l, free_space)
            overflow_l = (refund_l - tank_add).quantize(Decimal("0.001"))

            if overflow_l > Decimal("0.001"):
                # Strictly match generator fuel_type / fuel family — never refund diesel into petrol!
                cand_stocks = (
                    await db.execute(
                        select(FuelStock)
                        .where(
                            FuelStock.facility_id == generator.facility_id,
                            FuelStock.is_active == True,  # noqa: E712
                        )
                        .order_by(FuelStock.id.asc())
                        .with_for_update()
                    )
                ).scalars().all()
                stock = next(
                    (s for s in cand_stocks if (s.fuel_type or "").strip().lower() == (generator.fuel_type or "").strip().lower()),
                    None,
                )
                if not stock:
                    stock = next(
                        (s for s in cand_stocks if normalize_fuel_family(s.fuel_type) == gen_family),
                        None,
                    )
                if not stock:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=(
                            f"На об'єкті відсутній активний склад ПММ із сумісним типом пального "
                            f"('{generator.fuel_type}') для повернення надлишку {float(overflow_l):.2f} л."
                        ),
                    )

                stock.current_balance_l = (Decimal(str(stock.current_balance_l or 0)) + overflow_l).quantize(Decimal("0.001"))
                overflow_to_stock_l = overflow_l
                stock_refunded_id = stock.id

                pool_res = await db.execute(
                    select(CanisterPool)
                    .where(
                        CanisterPool.stock_id == stock.id,
                        CanisterPool.is_active == True,  # noqa: E712
                    )
                    .order_by(CanisterPool.id.asc())
                    .with_for_update()
                )
                pool = pool_res.scalars().first()
                if pool:
                    canister_pool_id = pool.id
                    full_b = int(pool.full_count or 0)
                    empty_b = int(pool.empty_count or 0)
                    away_b = int(pool.away_refill_count or 0)
                    res_b = Decimal(str(pool.reserve_liters or 0))
                    new_res = (res_b + overflow_l).quantize(Decimal("0.001"))
                    vol = Decimal(str(pool.canister_volume_l or 20))
                    if vol > Decimal("0") and new_res >= vol and empty_b > 0:
                        prom = min(int(new_res // vol), empty_b)
                        pool.full_count = full_b + prom
                        pool.empty_count = empty_b - prom
                        new_res = (new_res - Decimal(prom) * vol).quantize(Decimal("0.001"))
                        canisters_promoted = prom
                    pool.reserve_liters = new_res
                    db.add(CanisterTransaction(
                        facility_id=generator.facility_id,
                        pool_id=pool.id,
                        user_id=user.id,
                        operation="RUN_EDIT_REFUND",
                        count=canisters_promoted,
                        liters_delta=overflow_l,
                        used_from_reserve_l=Decimal("0"),
                        full_before=full_b,
                        full_after=int(pool.full_count or 0),
                        empty_before=empty_b,
                        empty_after=int(pool.empty_count or 0),
                        away_before=away_b,
                        away_after=away_b,
                        reserve_before=res_b,
                        reserve_after=new_res,
                        comment=f"Повернення надлишку палива у резерв після коригування зміни #{run.id}: {clean_reason}",
                    ))

            generator.fuel_tank_level_l = (tank_before + tank_add).quantize(Decimal("0.001"))
            tank_delta_l = tank_add

    elif theoretical_delta > Decimal("0"):
        # Shift lengthened -> reclaim any previously refunded stock overflow first, then deduct from tank
        rem_to_deduct = theoretical_delta
        for prev_sid, prev_ovf in list(net_stock_refunds.items()):
            if rem_to_deduct <= Decimal("0.000") or prev_ovf <= Decimal("0.000"):
                continue
            st_rec = (
                await db.execute(
                    select(FuelStock).where(FuelStock.id == prev_sid, FuelStock.is_active == True).with_for_update()  # noqa: E712
                )
            ).scalars().first()
            if not st_rec:
                continue
            st_bal = Decimal(str(st_rec.current_balance_l or 0))
            take = min(rem_to_deduct, prev_ovf, st_bal).quantize(Decimal("0.001"))
            if take <= Decimal("0.000"):
                continue
            st_rec.current_balance_l = (st_bal - take).quantize(Decimal("0.001"))
            stock_refunded_id = st_rec.id
            reclaimed_from_stock_l += take
            rem_to_deduct -= take

            pool_rec = (
                await db.execute(
                    select(CanisterPool)
                    .where(CanisterPool.stock_id == st_rec.id, CanisterPool.is_active == True)  # noqa: E712
                    .order_by(CanisterPool.id.asc())
                    .with_for_update()
                )
            ).scalars().first()
            if pool_rec:
                canister_pool_id = pool_rec.id
                full_b = int(pool_rec.full_count or 0)
                empty_b = int(pool_rec.empty_count or 0)
                away_b = int(pool_rec.away_refill_count or 0)
                res_b = Decimal(str(pool_rec.reserve_liters or 0))
                vol = Decimal(str(pool_rec.canister_volume_l or 20))
                if res_b >= take:
                    pool_rec.reserve_liters = (res_b - take).quantize(Decimal("0.001"))
                    opened = 0
                else:
                    need_from_full = take - res_b
                    opened = min(full_b, int((need_from_full + vol - Decimal("0.0001")) // vol)) if vol > Decimal("0") else 0
                    pool_rec.full_count = full_b - opened
                    pool_rec.empty_count = empty_b + opened
                    pool_rec.reserve_liters = max(Decimal("0.000"), (res_b + Decimal(opened) * vol - take).quantize(Decimal("0.001")))
                db.add(CanisterTransaction(
                    facility_id=generator.facility_id,
                    pool_id=pool_rec.id,
                    user_id=user.id,
                    operation="RUN_EDIT_RECLAIM",
                    count=opened,
                    liters_delta=-take,
                    used_from_reserve_l=min(res_b, take),
                    full_before=full_b,
                    full_after=int(pool_rec.full_count or 0),
                    empty_before=empty_b,
                    empty_after=int(pool_rec.empty_count or 0),
                    away_before=away_b,
                    away_after=away_b,
                    reserve_before=res_b,
                    reserve_after=Decimal(str(pool_rec.reserve_liters or 0)),
                    comment=f"Списання раніше поверненого надлишку при повторному коригуванні зміни #{run.id}: {clean_reason}",
                ))

        tank_deduct = min(tank_before, rem_to_deduct).quantize(Decimal("0.001"))
        generator.fuel_tank_level_l = (tank_before - tank_deduct).quantize(Decimal("0.001"))
        tank_delta_l = -tank_deduct
        actual_cons_delta = (reclaimed_from_stock_l + tank_deduct).quantize(Decimal("0.001"))
        unfunded_shortage_delta_l = (rem_to_deduct - tank_deduct).quantize(Decimal("0.001"))

    new_cons_l = max(Decimal("0.000"), (old_cons_l + actual_cons_delta).quantize(Decimal("0.001")))
    delta_cons_l = (new_cons_l - old_cons_l).quantize(Decimal("0.001"))

    run.start_time = new_start
    run.end_time = new_end
    run.duration_seconds = new_dur_sec
    run.duration_hours = float(new_dur_h)
    run.end_hours = float(new_end_hours_dec)
    run.calculated_consumption_l = float(new_cons_l)
    if run.start_fuel_level_l is not None:
        run.end_fuel_level_l = float(
            max(Decimal("0"), Decimal(str(run.start_fuel_level_l)) - new_cons_l).quantize(Decimal("0.001"))
        )
    edit_tag = f"[Коригування часу: {clean_reason}]"
    run.note = f"{run.note} {edit_tag}".strip() if run.note else edit_tag

    # Update generator operating hours
    old_gen_hours = Decimal(str(generator.current_operating_hours or 0))
    new_gen_hours = max(Decimal("0"), (old_gen_hours + delta_h).quantize(Decimal("0.0001")))
    generator.current_operating_hours = new_gen_hours

    # Update maintenance schedule status if needed (remaining hours are computed dynamically from current_operating_hours)
    m_res = await db.execute(
        select(MaintenanceSchedule).where(
            MaintenanceSchedule.generator_id == generator.id,
            MaintenanceSchedule.is_active == True,
        )
    )
    m_sched = m_res.scalars().first()
    if m_sched and generator.status in ("STOPPED", "MAINTENANCE_REQUIRED"):
        if float(new_gen_hours) >= float(m_sched.next_due_hours or 0):
            generator.status = "MAINTENANCE_REQUIRED"
        elif generator.status == "MAINTENANCE_REQUIRED":
            generator.status = "STOPPED"

    await log_audit(
        db=db,
        action="GENERATOR_RUN_TIME_EDITED",
        entity_type="GeneratorRun",
        entity_id=str(run.id),
        user_id=user.id,
        details={
            "generator_id": generator.id,
            "old_start_time": old_start.isoformat(),
            "old_end_time": old_end.isoformat(),
            "new_start_time": new_start.isoformat(),
            "new_end_time": new_end.isoformat(),
            "old_duration_seconds": old_dur_sec,
            "new_duration_seconds": new_dur_sec,
            "delta_hours": float(delta_h),
            "old_consumption_l": float(old_cons_l),
            "new_consumption_l": float(new_cons_l),
            "delta_consumption_l": float(delta_cons_l),
            "tank_before_l": float(tank_before),
            "tank_after_l": float(generator.fuel_tank_level_l),
            "tank_delta_l": float(tank_delta_l),
            "overflow_to_stock_l": float(overflow_to_stock_l),
            "reclaimed_from_stock_l": float(reclaimed_from_stock_l),
            "unfunded_shortage_delta_l": float(unfunded_shortage_delta_l),
            "stock_refunded_id": stock_refunded_id,
            "canister_pool_id": canister_pool_id,
            "canisters_promoted": canisters_promoted,
            "reason": clean_reason,
        },
        ip_address=ip_address,
    )
    await db.commit()
    await db.refresh(run)
    return {
        "run": run,
        "delta_hours": float(delta_h),
        "delta_consumption_l": float(delta_cons_l),
        "tank_after_l": float(generator.fuel_tank_level_l),
        "overflow_to_stock_l": float(overflow_to_stock_l),
        "canisters_promoted": canisters_promoted,
    }
