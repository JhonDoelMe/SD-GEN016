import datetime
from typing import Optional, List, Tuple
from fastapi import HTTPException, status
from sqlalchemy import select, func, or_, and_
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.timezone import to_facility_time, now_facility, get_facility_tz, utc_now
from backend.app.models.generator import Generator, GeneratorRun
from backend.app.models.fuel import FuelStock, FuelReceipt, FuelTransfer
from backend.app.models.maintenance import MaintenanceRecord, MaintenanceSchedule
from backend.app.models.fault import Fault
from backend.app.models.facility import Facility
from backend.app.models.measurement import FuelMeasurement
from backend.app.schemas.report import (
    OperationalReportOut,
    ReportRunItem,
    ReportFuelReceiptItem,
    ReportFuelTransferItem,
    ReportMaintenanceItem,
    ReportMeasurementItem,
)
from backend.app.services.audit_format_service import (  # noqa: F401
    AUDIT_ACTION_UA,
    AUDIT_ENTITY_UA,
    ADJUSTMENT_FIELD_UA,
    format_audit_details_ua,
)


MAX_REPORT_SPAN_DAYS = 365 * 20


def parse_report_dt(dt_str: Optional[str], is_end: bool = False) -> Optional[datetime.datetime]:
    if not dt_str:
        return None
    raw = dt_str.strip()
    if not raw:
        return None
    try:
        dt = datetime.datetime.fromisoformat(raw)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Некоректний формат дати '{raw}'. Очікується ISO-8601 (YYYY-MM-DD або YYYY-MM-DDTHH:MM:SS).",
        )
    if dt.tzinfo is not None:
        return dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    if len(raw) <= 10:
        if is_end:
            dt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
        else:
            dt = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    local_dt = dt.replace(tzinfo=get_facility_tz())
    return local_dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)


def validate_report_date_range(
    start_date: Optional[datetime.datetime],
    end_date: Optional[datetime.datetime],
) -> None:
    if start_date and end_date:
        if start_date > end_date:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Початкова дата звіту не може бути пізнішою за кінцеву дату.",
            )
        if (end_date - start_date).days > MAX_REPORT_SPAN_DAYS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Період звіту не може перевищувати {MAX_REPORT_SPAN_DAYS // 365} років.",
            )


async def resolve_report_scope(
    db: AsyncSession,
    generator_id: Optional[int] = None,
    facility_id: Optional[int] = None,
) -> Tuple[List[Generator], Optional[Generator], Optional[int], Optional[Facility]]:
    """
    Resolve report scope consistently across JSON summary, Excel, and PDF exports:
    - Validates contradictory (facility_id, generator_id) pairs with HTTP 400.
    - Preserves facility_id=None for all-facilities exports (never substitutes Facility 1).
    """
    gen_query = select(Generator).options(selectinload(Generator.facility)).order_by(Generator.id.asc())
    if generator_id is not None:
        gen_query = gen_query.where(Generator.id == generator_id)
    elif facility_id is not None:
        gen_query = gen_query.where(Generator.facility_id == facility_id)
    matched_gens = list((await db.execute(gen_query)).scalars().all())

    generator: Optional[Generator] = None
    effective_facility_id: Optional[int] = facility_id
    facility_obj: Optional[Facility] = None

    if generator_id is not None:
        generator = matched_gens[0] if matched_gens else None
        if generator is not None:
            if facility_id is not None and generator.facility_id != facility_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Вказаний генератор не належить до обраного об'єкта.",
                )
            if effective_facility_id is None and generator.facility_id is not None:
                effective_facility_id = generator.facility_id
            facility_obj = generator.facility
    elif facility_id is not None:
        # Single-facility scope: bind generator only if strictly one exists on that facility
        if len(matched_gens) == 1:
            generator = matched_gens[0]
        facility_obj = (
            await db.execute(select(Facility).where(Facility.id == facility_id))
        ).scalars().first()
    else:
        # All-facilities scope: never bind facility_id or a single generator implicitly
        generator = None
        effective_facility_id = None
        facility_obj = None

    if facility_obj is None and effective_facility_id is not None:
        facility_obj = (
            await db.execute(select(Facility).where(Facility.id == effective_facility_id))
        ).scalars().first()

    return matched_gens, generator, effective_facility_id, facility_obj


def fmt_dt(dt: Optional[datetime.datetime]) -> str:
    if not dt:
        return "-"
    return to_facility_time(dt).strftime("%d.%m.%Y, %H:%M:%S")


def fmt_date(dt: Optional[datetime.datetime]) -> str:
    if not dt:
        return "-"
    return to_facility_time(dt).strftime("%d.%m.%Y")


def fmt_time(dt: Optional[datetime.datetime]) -> str:
    if not dt:
        return "-"
    return to_facility_time(dt).strftime("%H:%M:%S")


def fmt_duration(seconds: Optional[int], hours: Optional[float]) -> str:
    if seconds is not None and seconds >= 0:
        h = seconds // 3600
        m = (seconds % 3600) // 60
        s = seconds % 60
        return f"{h:02d}:{m:02d}:{s:02d}"
    if hours is not None and hours >= 0:
        tot_sec = int(round(hours * 3600))
        h = tot_sec // 3600
        m = (tot_sec % 3600) // 60
        s = tot_sec % 60
        return f"{h:02d}:{m:02d}:{s:02d}"
    return "00:00:00"


def fmt_duration_human(seconds: Optional[int], hours: Optional[float]) -> str:
    if seconds is None and hours is not None:
        seconds = int(round(hours * 3600))
    if seconds is None or seconds <= 0:
        return "0 хв"
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    if h > 0:
        if m > 0:
            return f"{h} год {m:02d} хв"
        return f"{h} год"
    if m > 0:
        if s > 0:
            return f"{m} хв {s:02d} с"
        return f"{m} хв"
    return f"{s} с"


MONTHS_UA_SHORT = {
    1: "січ.", 2: "лют.", 3: "бер.", 4: "квіт.", 5: "трав.", 6: "черв.",
    7: "лип.", 8: "серп.", 9: "вер.", 10: "жовт.", 11: "лист.", 12: "груд."
}


def fmt_dt_ua(dt: Optional[datetime.datetime]) -> str:
    if not dt:
        return "-"
    d = to_facility_time(dt)
    m = MONTHS_UA_SHORT.get(d.month, "")
    return f"{d.day} {m} {d.year} р., {d.strftime('%H:%M:%S')}"


def fmt_date_ua(dt: Optional[datetime.datetime]) -> str:
    if not dt:
        return "-"
    d = to_facility_time(dt)
    m = MONTHS_UA_SHORT.get(d.month, "")
    return f"{d.day} {m} {d.year} р."


def fmt_hours_human(hours: Optional[float]) -> str:
    if hours is None or hours <= 0:
        return "0 хв"
    total_minutes = int(round(hours * 60))
    h = total_minutes // 60
    m = total_minutes % 60
    if h == 0:
        return f"{m} хв"
    return f"{h} год {m:02d} хв"




# Українські мапування статусів та системних дій для звітів Excel
GENERATOR_STATUS_UA = {
    "STOPPED": "Зупинено",
    "RUNNING": "В роботі",
    "MAINTENANCE": "На обслуговуванні",
    "MAINTENANCE_REQUIRED": "Потрібне ТО",
    "FAULT": "Несправність / Аварія",
    "FAULTY": "Несправний / Аварія",
    "BLOCKED": "Заблоковано",
    "ARCHIVED": "В архіві",
}

RUN_STATUS_UA = {
    "ACTIVE": "В роботі",
    "RUNNING": "В роботі",
    "COMPLETED": "Завершено",
}

FAULT_STATUS_UA = {
    "NEW": "Нова",
    "ACCEPTED": "Прийнято",
    "OPEN": "Відкрито",
    "IN_PROGRESS": "В роботі",
    "PENDING": "В очікуванні",
    "RESOLVED": "Усунено",
    "CLOSED": "Закрито",
}

FAULT_PRIORITY_UA = {
    "LOW": "Низький",
    "MEDIUM": "Середній",
    "HIGH": "Високий",
    "CRITICAL": "Критичний",
}


async def generate_operational_report(
    db: AsyncSession,
    generator_id: Optional[int] = None,
    facility_id: Optional[int] = None,
    start_date: Optional[datetime.datetime] = None,
    end_date: Optional[datetime.datetime] = None
) -> OperationalReportOut:
    validate_report_date_range(start_date, end_date)
    matched_gens, generator, facility_id, facility_obj = await resolve_report_scope(
        db=db,
        generator_id=generator_id,
        facility_id=facility_id,
    )

    if generator:
        gen_name = generator.name
    elif len(matched_gens) > 1:
        gen_name = f"Усі генератори ({len(matched_gens)} од.)"
    elif len(matched_gens) == 1:
        gen_name = matched_gens[0].name
    else:
        gen_name = "Генератор"

    if facility_id is None:
        facility_name = "Усі об'єкти"
    elif facility_obj is not None:
        facility_name = facility_obj.name
    elif generator and generator.facility:
        facility_name = generator.facility.name
    else:
        facility_name = None

    now = utc_now()
    if not end_date:
        end_date = now
    if not start_date:
        start_date = end_date - datetime.timedelta(days=30)

    # 1. Runs aggregate
    runs_q = select(
        func.count(GeneratorRun.id),
        func.coalesce(func.sum(GeneratorRun.duration_hours), 0.0),
        func.coalesce(func.sum(GeneratorRun.calculated_consumption_l), 0.0)
    ).where(
        GeneratorRun.start_time >= start_date,
        GeneratorRun.start_time <= end_date,
        GeneratorRun.status == "COMPLETED",
        GeneratorRun.is_test == False
    )
    if generator_id or generator:
        target_gid = generator.id if generator else generator_id
        runs_q = runs_q.where(GeneratorRun.generator_id == target_gid)
    elif facility_id:
        runs_q = runs_q.join(Generator, GeneratorRun.generator_id == Generator.id).where(
            Generator.facility_id == facility_id
        )
    runs_res = await db.execute(runs_q)
    total_runs, total_hours, total_cons = runs_res.first()

    # 2. Fuel receipts aggregate
    rec_q = select(
        func.coalesce(func.sum(FuelReceipt.liters), 0.0),
        func.coalesce(func.sum(FuelReceipt.cost_total), 0.0)
    ).where(
        FuelReceipt.created_at >= start_date,
        FuelReceipt.created_at <= end_date
    )
    if facility_id:
        rec_q = rec_q.outerjoin(FuelStock, FuelReceipt.stock_id == FuelStock.id).where(
            or_(
                FuelReceipt.facility_id == facility_id,
                FuelStock.facility_id == facility_id,
                and_(facility_id == 1, FuelReceipt.facility_id.is_(None), FuelStock.facility_id.is_(None))
            )
        )
    rec_res = await db.execute(rec_q)
    raw_rec_l, raw_rec_cost = rec_res.first()
    fuel_rec_l = float(raw_rec_l or 0.0)
    fuel_rec_cost = float(raw_rec_cost or 0.0)
    avg_price = round(fuel_rec_cost / fuel_rec_l, 2) if fuel_rec_l > 0 else 0.0

    # 3. Fuel transfers aggregate
    tr_q = select(
        func.coalesce(func.sum(FuelTransfer.liters), 0.0)
    ).where(
        FuelTransfer.created_at >= start_date,
        FuelTransfer.created_at <= end_date
    )
    if generator_id or generator:
        target_gid = generator.id if generator else generator_id
        tr_q = tr_q.where(FuelTransfer.generator_id == target_gid)
    elif facility_id:
        tr_q = tr_q.outerjoin(Generator, FuelTransfer.generator_id == Generator.id).where(
            or_(FuelTransfer.facility_id == facility_id, Generator.facility_id == facility_id)
        )
    tr_res = await db.execute(tr_q)
    fuel_transferred_l = float(tr_res.scalar_one() or 0.0)

    # Stock & tank
    if facility_id:
        stock_bal_q = select(func.coalesce(func.sum(FuelStock.current_balance_l), 0.0)).where(
            FuelStock.facility_id == facility_id,
            FuelStock.is_active == True,  # noqa: E712
        )
        stock_bal = float((await db.execute(stock_bal_q)).scalar_one() or 0.0)
    else:
        stock_bal_q = select(func.coalesce(func.sum(FuelStock.current_balance_l), 0.0)).where(
            FuelStock.is_active == True  # noqa: E712
        )
        stock_bal = float((await db.execute(stock_bal_q)).scalar_one() or 0.0)

    if generator:
        tank_bal = float(generator.fuel_tank_level_l or 0.0)
    else:
        tank_bal = sum(
            float(g.fuel_tank_level_l or 0.0)
            for g in matched_gens
            if getattr(g, "is_active", True)
        )

    # 4. Maintenance aggregate
    m_all_q = select(func.count(MaintenanceRecord.id), func.coalesce(func.sum(MaintenanceRecord.cost), 0.0)).where(
        MaintenanceRecord.created_at >= start_date,
        MaintenanceRecord.created_at <= end_date
    )
    if generator_id or generator:
        target_gid = generator.id if generator else generator_id
        m_all_q = m_all_q.where(MaintenanceRecord.generator_id == target_gid)
    elif facility_id:
        m_all_q = m_all_q.join(Generator, MaintenanceRecord.generator_id == Generator.id).where(
            Generator.facility_id == facility_id
        )
    m_all_res = await db.execute(m_all_q)
    m_count, m_cost = m_all_res.first()

    m_sched_q = select(func.count(MaintenanceRecord.id)).where(
        MaintenanceRecord.created_at >= start_date,
        MaintenanceRecord.created_at <= end_date,
        MaintenanceRecord.maintenance_type == "SCHEDULED"
    )
    if generator_id or generator:
        target_gid = generator.id if generator else generator_id
        m_sched_q = m_sched_q.where(MaintenanceRecord.generator_id == target_gid)
    elif facility_id:
        m_sched_q = m_sched_q.join(Generator, MaintenanceRecord.generator_id == Generator.id).where(
            Generator.facility_id == facility_id
        )
    m_sched_cnt = (await db.execute(m_sched_q)).scalar_one()
    m_inter_cnt = m_count - m_sched_cnt

    # 5. Faults aggregate
    f_total_q = select(func.count(Fault.id)).where(
        Fault.created_at >= start_date,
        Fault.created_at <= end_date
    )
    if generator_id or generator:
        target_gid = generator.id if generator else generator_id
        f_total_q = f_total_q.where(Fault.generator_id == target_gid)
    elif facility_id:
        f_total_q = f_total_q.join(Generator, Fault.generator_id == Generator.id).where(
            Generator.facility_id == facility_id
        )
    f_total = (await db.execute(f_total_q)).scalar_one()

    f_res_q = select(func.count(Fault.id)).where(
        Fault.created_at >= start_date,
        Fault.created_at <= end_date,
        Fault.status.in_(["RESOLVED", "CLOSED"])
    )
    if generator_id or generator:
        target_gid = generator.id if generator else generator_id
        f_res_q = f_res_q.where(Fault.generator_id == target_gid)
    elif facility_id:
        f_res_q = f_res_q.join(Generator, Fault.generator_id == Generator.id).where(
            Generator.facility_id == facility_id
        )
    f_resolved = (await db.execute(f_res_q)).scalar_one()

    # 6. Detailed records for the period
    # 6a. Generator runs
    runs_detail_q = select(GeneratorRun).options(selectinload(GeneratorRun.user)).where(
        GeneratorRun.start_time >= start_date,
        GeneratorRun.start_time <= end_date,
        GeneratorRun.status == "COMPLETED",
        GeneratorRun.is_test == False
    )
    if generator_id or generator:
        target_gid = generator.id if generator else generator_id
        runs_detail_q = runs_detail_q.where(GeneratorRun.generator_id == target_gid)
    elif facility_id:
        runs_detail_q = runs_detail_q.join(Generator).where(Generator.facility_id == facility_id)
    runs_detail_q = runs_detail_q.order_by(GeneratorRun.start_time.desc()).limit(200)
    runs_rows = (await db.execute(runs_detail_q)).scalars().all()
    runs_list = [
        ReportRunItem(
            id=r.id,
            start_time=fmt_dt_ua(r.start_time),
            end_time=fmt_dt_ua(r.end_time) if r.end_time else None,
            duration_hours=round(r.duration_hours or 0.0, 2),
            duration_formatted=fmt_duration(r.duration_seconds, r.duration_hours),
            duration_human=fmt_hours_human(r.duration_hours),
            calculated_consumption_l=round(r.calculated_consumption_l or 0.0, 2),
            start_hours=round(r.start_hours or 0.0, 2),
            end_hours=round(r.end_hours or 0.0, 2) if r.end_hours is not None else None,
            operator_name=(r.user.full_name or r.user.login) if r.user else "Система",
            status=r.status or "COMPLETED"
        )
        for r in runs_rows
    ]

    # 6b. Fuel receipts
    rec_detail_q = select(FuelReceipt).options(
        selectinload(FuelReceipt.user),
        selectinload(FuelReceipt.stock)
    ).where(
        FuelReceipt.created_at >= start_date,
        FuelReceipt.created_at <= end_date
    )
    if facility_id:
        rec_detail_q = rec_detail_q.outerjoin(FuelStock, FuelReceipt.stock_id == FuelStock.id).where(
            or_(
                FuelReceipt.facility_id == facility_id,
                FuelStock.facility_id == facility_id,
                and_(facility_id == 1, FuelReceipt.facility_id.is_(None), FuelStock.facility_id.is_(None))
            )
        )
    rec_detail_q = rec_detail_q.order_by(FuelReceipt.created_at.desc()).limit(200)
    receipts_rows = (await db.execute(rec_detail_q)).scalars().all()
    receipts_list = [
        ReportFuelReceiptItem(
            id=rec.id,
            created_at=fmt_dt_ua(rec.created_at),
            liters=round(float(rec.liters or 0.0), 2),
            price_per_liter=round(float(rec.price_per_liter or 0.0), 2),
            cost_total=round(float(rec.cost_total or 0.0), 2),
            receipt_number=rec.receipt_number or "-",
            driver_name=rec.driver_name or "-",
            supplier=f"АЗК {rec.fuel_provider.upper()}" if getattr(rec, "fuel_provider", None) else "АЗК WOG",
            fuel_provider=getattr(rec, "fuel_provider", "wog") or "wog",
            stock_name=rec.stock.name if rec.stock else "Склад ПММ",
            operator_name=(rec.user.full_name or rec.user.login) if rec.user else "Система"
        )
        for rec in receipts_rows
    ]

    # 6c. Fuel transfers
    tr_detail_q = select(FuelTransfer).options(
        selectinload(FuelTransfer.user),
        selectinload(FuelTransfer.stock),
        selectinload(FuelTransfer.generator)
    ).where(
        FuelTransfer.created_at >= start_date,
        FuelTransfer.created_at <= end_date
    )
    if generator_id or generator:
        target_gid = generator.id if generator else generator_id
        tr_detail_q = tr_detail_q.where(FuelTransfer.generator_id == target_gid)
    elif facility_id:
        tr_detail_q = tr_detail_q.outerjoin(Generator, FuelTransfer.generator_id == Generator.id).where(
            or_(FuelTransfer.facility_id == facility_id, Generator.facility_id == facility_id)
        )
    tr_detail_q = tr_detail_q.order_by(FuelTransfer.created_at.desc()).limit(200)
    transfers_rows = (await db.execute(tr_detail_q)).scalars().all()
    transfers_list = [
        ReportFuelTransferItem(
            id=tr.id,
            created_at=fmt_dt_ua(tr.created_at),
            liters=round(float(tr.liters or 0.0), 2),
            stock_name=tr.stock.name if tr.stock else "Склад ПММ",
            generator_name=tr.generator.name if tr.generator else (gen_name or "Генератор"),
            operator_name=(tr.user.full_name or tr.user.login) if tr.user else "Система"
        )
        for tr in transfers_rows
    ]

    # 6d. Maintenance records
    m_detail_q = select(MaintenanceRecord).options(
        selectinload(MaintenanceRecord.user),
        selectinload(MaintenanceRecord.generator)
    ).where(
        MaintenanceRecord.created_at >= start_date,
        MaintenanceRecord.created_at <= end_date
    )
    if generator_id or generator:
        target_gid = generator.id if generator else generator_id
        m_detail_q = m_detail_q.where(MaintenanceRecord.generator_id == target_gid)
    elif facility_id:
        m_detail_q = m_detail_q.join(Generator, MaintenanceRecord.generator_id == Generator.id).where(
            Generator.facility_id == facility_id
        )
    m_detail_q = m_detail_q.order_by(MaintenanceRecord.created_at.desc()).limit(200)
    m_rows = (await db.execute(m_detail_q)).scalars().all()
    maintenance_list = [
        ReportMaintenanceItem(
            id=m.id,
            created_at=fmt_dt_ua(m.created_at),
            maintenance_type="Регламентне ТО" if m.maintenance_type == "SCHEDULED" else "Проміжне ТО",
            operating_hours=round(m.operating_hours or 0.0, 2),
            work_description=m.work_description or "-",
            cost=round(m.cost or 0.0, 2),
            technician=m.user.full_name if (m.user and m.user.full_name) else (m.comment or "-"),
            operator_name=(m.user.full_name or m.user.login) if m.user else "Система"
        )
        for m in m_rows
    ]

    # 6e. Approved Fuel Measurements & Inventories
    import json as _json
    meas_q = (
        select(FuelMeasurement)
        .options(selectinload(FuelMeasurement.generator), selectinload(FuelMeasurement.approved_by))
        .where(
            FuelMeasurement.status == "APPROVED",
            FuelMeasurement.approved_at >= start_date,
            FuelMeasurement.approved_at <= end_date,
        )
    )
    if generator_id or generator:
        target_gid = generator.id if generator else generator_id
        meas_q = meas_q.where(FuelMeasurement.generator_id == target_gid)
    elif facility_id:
        meas_q = meas_q.where(FuelMeasurement.facility_id == facility_id)
    meas_q = meas_q.order_by(FuelMeasurement.approved_at.desc()).limit(100)
    meas_rows = (await db.execute(meas_q)).scalars().all()
    measurements_list = []
    for fm in meas_rows:
        comm_text = "-"
        if fm.commission_members_json:
            try:
                cm_arr = _json.loads(fm.commission_members_json)
                comm_text = ", ".join(f"{c.get('name', '-')} ({c.get('role', '-')})" for c in cm_arr)
            except Exception:
                comm_text = "-"
        measurements_list.append(
            ReportMeasurementItem(
                id=fm.id,
                approved_at=fmt_dt_ua(fm.approved_at),
                statement_number=fm.statement_number or f"ІНВ-{fm.id:03d}",
                generator_name=fm.generator.name if fm.generator else gen_name,
                total_fuel_consumed_l=round(float(fm.total_fuel_consumed_l or 0.0), 2),
                total_hours_elapsed=round(float(fm.total_hours_elapsed or 0.0), 2),
                old_consumption_l_per_h=round(float(fm.old_nominal_consumption_l_per_h or 0.0), 3),
                new_consumption_l_per_h=round(float(fm.calculated_consumption_l_per_h or 0.0), 3),
                commission_summary=comm_text,
                approved_by_name=(fm.approved_by.full_name or fm.approved_by.login) if fm.approved_by else "Суперадмін",
            )
        )

    # 7. Additional calculations (including cost per operating hour based on consumed fuel + maintenance)
    eff_price = avg_price
    if eff_price <= 0 and float(total_cons or 0.0) > 0:
        hist_q = select(
            func.coalesce(func.sum(FuelReceipt.liters), 0.0),
            func.coalesce(func.sum(FuelReceipt.cost_total), 0.0),
        ).where(FuelReceipt.created_at <= end_date)
        if facility_id:
            hist_q = hist_q.outerjoin(FuelStock, FuelReceipt.stock_id == FuelStock.id).where(
                or_(
                    FuelReceipt.facility_id == facility_id,
                    FuelStock.facility_id == facility_id,
                    and_(facility_id == 1, FuelReceipt.facility_id.is_(None), FuelStock.facility_id.is_(None)),
                )
            )
        h_l, h_c = (await db.execute(hist_q)).first()
        if float(h_l or 0.0) > 0 and float(h_c or 0.0) > 0:
            eff_price = round(float(h_c) / float(h_l), 2)
        else:
            from backend.app.services.settings_service import resolve_fuel_price_per_liter
            ft = generator.fuel_type if generator else (matched_gens[0].fuel_type if matched_gens else "А-95")
            resolved_p, _ = await resolve_fuel_price_per_liter(db, ft)
            eff_price = round(float(resolved_p or 0.0), 2)

    fuel_consumed_cost = round(float(total_cons or 0.0) * eff_price, 2)
    maint_cost_val = round(float(m_cost or 0.0), 2)
    operating_total_cost = round(fuel_consumed_cost + maint_cost_val, 2)
    if float(total_hours or 0.0) > 0:
        fuel_cost_per_h = round(fuel_consumed_cost / float(total_hours), 2)
        maint_cost_per_h = round(maint_cost_val / float(total_hours), 2)
        cost_per_hour = round(operating_total_cost / float(total_hours), 2)
    else:
        fuel_cost_per_h = 0.0
        maint_cost_per_h = 0.0
        cost_per_hour = 0.0

    total_costs = round((fuel_rec_cost or 0.0) + (m_cost or 0.0), 2)
    avg_cons = round(total_cons / total_hours, 2) if total_hours > 0 else 0.0
    avg_run_dur = round(total_hours / total_runs, 2) if total_runs > 0 else 0.0

    # Admin UI-only live monthly actual consumption (tank balance; never exported to Excel/PDF)
    from backend.app.services.fuel_service import compute_live_tank_levels_map, compute_monthly_fuel_analytics
    monthly_gens: list = []
    if generator:
        monthly_gens = [generator]
    elif generator_id:
        g_obj = await db.get(Generator, generator_id)
        if g_obj:
            monthly_gens = [g_obj]
    elif facility_id:
        monthly_gens = list((await db.execute(select(Generator).where(Generator.facility_id == facility_id))).scalars().all())
    else:
        monthly_gens = list((await db.execute(select(Generator))).scalars().all())

    live_map_m = await compute_live_tank_levels_map(db, monthly_gens) if monthly_gens else {}
    monthly_analytics = await compute_monthly_fuel_analytics(db, monthly_gens, live_map_m)
    nominal_rate_val = (
        round(float(monthly_gens[0].nominal_consumption_l_per_h), 2)
        if len(monthly_gens) == 1 and monthly_gens[0].nominal_consumption_l_per_h is not None
        else None
    )

    return OperationalReportOut(
        start_date=to_facility_time(start_date).strftime("%Y-%m-%d"),
        end_date=to_facility_time(end_date).strftime("%Y-%m-%d"),
        start_date_human=fmt_date_ua(start_date),
        end_date_human=fmt_date_ua(end_date),
        generator_name=gen_name,
        facility_name=facility_name,
        total_runs_count=total_runs,
        total_operating_hours=round(total_hours, 2),
        total_operating_hours_human=fmt_hours_human(total_hours),
        total_calculated_consumption_l=round(total_cons, 2),
        total_fuel_received_l=round(fuel_rec_l, 2),
        total_fuel_receipts_cost_uah=round(fuel_rec_cost, 2),
        avg_fuel_price_per_liter=avg_price,
        total_fuel_transferred_to_tank_l=round(fuel_transferred_l, 2),
        current_stock_balance_l=round(stock_bal, 2),
        current_tank_level_l=round(tank_bal, 2),
        total_maintenance_count=m_count,
        scheduled_maintenance_count=m_sched_cnt,
        intermediate_maintenance_count=m_inter_cnt,
        total_maintenance_cost_uah=round(m_cost, 2),
        total_faults_count=f_total,
        resolved_faults_count=f_resolved,
        open_faults_count=(f_total - f_resolved),
        total_costs_uah=total_costs,
        effective_fuel_price_per_liter=eff_price,
        fuel_consumed_cost_uah=fuel_consumed_cost,
        operating_total_cost_uah=operating_total_cost,
        cost_per_operating_hour_uah=cost_per_hour,
        fuel_cost_per_hour_uah=fuel_cost_per_h,
        maintenance_cost_per_hour_uah=maint_cost_per_h,
        avg_consumption_l_per_hour=avg_cons,
        avg_run_duration_hours=avg_run_dur,
        avg_run_duration_human=fmt_hours_human(avg_run_dur),
        monthly_actual_avg_consumption_l_per_h=monthly_analytics["monthly_avg_consumption_l_per_h"],
        monthly_actual_burned_fuel_l=monthly_analytics["monthly_burned_fuel_l"],
        monthly_actual_operating_hours=monthly_analytics["monthly_operating_hours"],
        monthly_actual_period_label=monthly_analytics["monthly_period_label"],
        nominal_consumption_l_per_h=nominal_rate_val,
        runs=runs_list,
        fuel_receipts=receipts_list,
        fuel_transfers=transfers_list,
        maintenance_records=maintenance_list,
        measurements=measurements_list,
    )



# Backward-compatible re-exports for Excel workbooks & spreadsheet helpers
from backend.app.services.excel_report_service import (  # noqa: E402, F401
    sanitize_spreadsheet_cell,
    auto_adjust_column_widths,
    PRIMARY_FILL,
    SECONDARY_FILL,
    SECTION_FILL,
    ZEBRA_FILL,
    TOTAL_FILL,
    HEADER_FONT,
    TITLE_FONT,
    SECTION_FONT,
    BOLD_FONT,
    REGULAR_FONT,
    TOTAL_FONT,
    THIN_BORDER_SIDE,
    DOUBLE_BOTTOM_SIDE,
    CELL_BORDER,
    TOTAL_BORDER,
    ALIGN_LEFT,
    ALIGN_CENTER,
    ALIGN_RIGHT,
    generate_excel_report,
    generate_audit_excel_report,
)
