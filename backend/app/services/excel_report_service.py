"""Excel (.xlsx) operational and audit workbook generators (DSTU 4163:2020 compliant)."""

import asyncio
import io
import datetime
from typing import Optional
from sqlalchemy import select, or_, and_
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

from backend.app.core.timezone import to_facility_time, now_facility, get_facility_tz, utc_now
from backend.app.models.generator import Generator, GeneratorRun
from backend.app.models.fuel import FuelStock, FuelReceipt, FuelTransfer
from backend.app.models.maintenance import MaintenanceRecord, MaintenanceSchedule
from backend.app.models.fault import Fault
from backend.app.models.audit import AuditLog, SystemAdjustment
from backend.app.models.facility import Facility
from backend.app.models.measurement import FuelMeasurement
from backend.app.services.audit_format_service import (
    AUDIT_ACTION_UA,
    AUDIT_ENTITY_UA,
    ADJUSTMENT_FIELD_UA,
    format_audit_details_ua,
)
from backend.app.services.report_service import (
    fmt_dt,
    fmt_date,
    fmt_time,
    fmt_duration,
    fmt_duration_human,
    fmt_dt_ua,
    fmt_date_ua,
    fmt_hours_human,
    GENERATOR_STATUS_UA,
    RUN_STATUS_UA,
    FAULT_STATUS_UA,
    FAULT_PRIORITY_UA,
    generate_operational_report,
    resolve_report_scope,
    validate_report_date_range,
)


def sanitize_spreadsheet_cell(val):
    """Sanitize string values against CSV/Excel Formula Injection (=, +, -, @, tab, CR)."""
    if isinstance(val, str):
        if val == "-":
            return "—"
        if val and val[0] in ("=", "+", "-", "@", "\t", "\r"):
            return f"'{val}"
    return val


def auto_adjust_column_widths(ws, min_width=12, max_width=50, padding=3):
    for col in ws.columns:
        max_len = 0
        col_letter = get_column_letter(col[0].column)
        for cell in col:
            val_str = str(cell.value or "")
            if "\n" in val_str:
                lines = val_str.split("\n")
                max_len = max(max_len, max(len(l) for l in lines))
            else:
                max_len = max(max_len, len(val_str))
        ws.column_dimensions[col_letter].width = min(max(max_len + padding, min_width), max_width)


# Styling Definitions
PRIMARY_FILL = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")     # Deep Navy
SECONDARY_FILL = PatternFill(start_color="2563EB", end_color="2563EB", fill_type="solid")   # Blue
SECTION_FILL = PatternFill(start_color="0F766E", end_color="0F766E", fill_type="solid")     # Teal
ZEBRA_FILL = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")       # Light Slate
TOTAL_FILL = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")       # Total grey

HEADER_FONT = Font(name="Segoe UI", size=11, bold=True, color="FFFFFF")
TITLE_FONT = Font(name="Segoe UI", size=14, bold=True, color="1E3A8A")
SECTION_FONT = Font(name="Segoe UI", size=11, bold=True, color="FFFFFF")
BOLD_FONT = Font(name="Segoe UI", size=10, bold=True, color="0F172A")
REGULAR_FONT = Font(name="Segoe UI", size=10, color="0F172A")
TOTAL_FONT = Font(name="Segoe UI", size=10, bold=True, color="1E3A8A")

THIN_BORDER_SIDE = Side(border_style="thin", color="CBD5E1")
DOUBLE_BOTTOM_SIDE = Side(border_style="double", color="1E3A8A")

CELL_BORDER = Border(left=THIN_BORDER_SIDE, right=THIN_BORDER_SIDE, top=THIN_BORDER_SIDE, bottom=THIN_BORDER_SIDE)
TOTAL_BORDER = Border(left=THIN_BORDER_SIDE, right=THIN_BORDER_SIDE, top=THIN_BORDER_SIDE, bottom=DOUBLE_BOTTOM_SIDE)

ALIGN_LEFT = Alignment(horizontal="left", vertical="center")
ALIGN_CENTER = Alignment(horizontal="center", vertical="center")
ALIGN_RIGHT = Alignment(horizontal="right", vertical="center")



async def generate_excel_report(
    db: AsyncSession,
    generator_id: Optional[int] = None,
    facility_id: Optional[int] = None,
    start_date: Optional[datetime.datetime] = None,
    end_date: Optional[datetime.datetime] = None
) -> bytes:
    """
    Генерує повнофункціональний, професійно оформлений звіт у форматі Excel (.xlsx).
    Містить 5 тематичних вкладок:
    1. Загальний звіт (Дашборд KPI, параметри об'єкта та генератора)
    2. Звіт по днях (Детальні цикли роботи, години, паливо, тривалість)
    3. Рух палива та Склад ПММ (Надходження, заправки в бак, залишки)
    4. Технічне обслуговування (Журнал регламентних та проміжних ТО, витрати)
    5. Журнал несправностей та інцидентів (Облік несправностей, критичність та усунення)
    """
    validate_report_date_range(start_date, end_date)
    now = utc_now()
    if not end_date:
        end_date = now
    if not start_date:
        start_date = end_date - datetime.timedelta(days=30)

    # 1. Resolve Facility & Generator(s) consistently (never substitute Facility 1 for all-facilities scope)
    matched_gens, generator, eff_facility_id, facility = await resolve_report_scope(
        db=db,
        generator_id=generator_id,
        facility_id=facility_id,
    )
    primary_gen = generator or (matched_gens[0] if len(matched_gens) == 1 else None)

    if eff_facility_id is None:
        facility_name = "Усі об'єкти"
    elif facility is not None:
        facility_name = facility.name
    else:
        facility_name = "Основний об'єкт"

    if generator:
        generator_name = generator.name
        gen_model = generator.model or "-"
        gen_serial = generator.serial_number or "-"
    elif len(matched_gens) > 1:
        generator_name = f"Усі генератори ({len(matched_gens)} од.)"
        gen_model = ", ".join(g.model for g in matched_gens if g.model) or "-"
        gen_serial = ", ".join(g.serial_number for g in matched_gens if g.serial_number) or "-"
    elif len(matched_gens) == 1:
        only_gen = matched_gens[0]
        generator_name = only_gen.name
        gen_model = only_gen.model or "-"
        gen_serial = only_gen.serial_number or "-"
    else:
        generator_name = "Бензиновий генератор"
        gen_model = "-"
        gen_serial = "-"

    # 2. Fetch Operational Report Metrics
    op_report = await generate_operational_report(
        db=db,
        generator_id=generator.id if generator else None,
        facility_id=eff_facility_id,
        start_date=start_date,
        end_date=end_date
    )

    # 3. Fetch Maintenance Schedule
    interval_hours = 300.0
    last_maint_hours = 0.0
    next_due_hours = 300.0
    current_hours = 0.0
    if primary_gen:
        m_sched = (
            await db.execute(select(MaintenanceSchedule).where(MaintenanceSchedule.generator_id == primary_gen.id))
        ).scalars().first()
        interval_hours = m_sched.interval_hours if m_sched else 300.0
        last_maint_hours = m_sched.last_performed_hours if m_sched else 0.0
        next_due_hours = m_sched.next_due_hours if m_sched else 300.0
        current_hours = primary_gen.current_operating_hours or 0.0
    else:
        current_hours = sum(float(g.current_operating_hours or 0.0) for g in matched_gens)
    hours_remaining = round(next_due_hours - current_hours, 1) if primary_gen else 0.0

    # 4. Fetch Generator Runs (strictly COMPLETED & non-test to match KPI)
    runs_q = select(GeneratorRun).options(selectinload(GeneratorRun.user)).where(
        GeneratorRun.start_time >= start_date,
        GeneratorRun.start_time <= end_date,
        GeneratorRun.status == "COMPLETED",
        GeneratorRun.is_test == False,  # noqa: E712
    )
    if generator:
        runs_q = runs_q.where(GeneratorRun.generator_id == generator.id)
    elif eff_facility_id is not None:
        runs_q = runs_q.join(Generator).where(Generator.facility_id == eff_facility_id)
    runs_q = runs_q.order_by(GeneratorRun.start_time.asc())
    runs = (await db.execute(runs_q)).scalars().all()

    # 5. Fetch Fuel Receipts
    rec_q = select(FuelReceipt).options(
        selectinload(FuelReceipt.user),
        selectinload(FuelReceipt.stock).selectinload(FuelStock.facility)
    ).where(
        FuelReceipt.created_at >= start_date,
        FuelReceipt.created_at <= end_date
    )
    if eff_facility_id is not None:
        rec_q = rec_q.outerjoin(FuelStock, FuelReceipt.stock_id == FuelStock.id).where(
            or_(
                FuelReceipt.facility_id == eff_facility_id,
                FuelStock.facility_id == eff_facility_id,
                and_(eff_facility_id == 1, FuelReceipt.facility_id.is_(None), FuelStock.facility_id.is_(None))
            )
        )
    rec_q = rec_q.order_by(FuelReceipt.created_at.asc())
    receipts = (await db.execute(rec_q)).scalars().all()

    # 6. Fetch Fuel Transfers
    tr_q = select(FuelTransfer).options(
        selectinload(FuelTransfer.user),
        selectinload(FuelTransfer.stock).selectinload(FuelStock.facility),
        selectinload(FuelTransfer.generator)
    ).where(
        FuelTransfer.created_at >= start_date,
        FuelTransfer.created_at <= end_date
    )
    if generator:
        tr_q = tr_q.where(FuelTransfer.generator_id == generator.id)
    elif eff_facility_id is not None:
        tr_q = tr_q.outerjoin(Generator, FuelTransfer.generator_id == Generator.id).where(
            or_(
                FuelTransfer.facility_id == eff_facility_id,
                Generator.facility_id == eff_facility_id
            )
        )
    tr_q = tr_q.order_by(FuelTransfer.created_at.asc())
    transfers = (await db.execute(tr_q)).scalars().all()

    # 7. Fetch All Fuel Stocks
    stocks_q = select(FuelStock).options(selectinload(FuelStock.facility))
    if eff_facility_id is not None:
        stocks_q = stocks_q.where(FuelStock.facility_id == eff_facility_id)
    stocks_list = (await db.execute(stocks_q.order_by(FuelStock.id.asc()))).scalars().all()

    # 8. Fetch Maintenance Records
    m_q = select(MaintenanceRecord).options(
        selectinload(MaintenanceRecord.user),
        selectinload(MaintenanceRecord.generator)
    ).where(
        MaintenanceRecord.created_at >= start_date,
        MaintenanceRecord.created_at <= end_date
    )
    if generator:
        m_q = m_q.where(MaintenanceRecord.generator_id == generator.id)
    elif eff_facility_id is not None:
        m_q = m_q.join(Generator).where(Generator.facility_id == eff_facility_id)
    m_q = m_q.order_by(MaintenanceRecord.created_at.asc())
    maint_records = (await db.execute(m_q)).scalars().all()

    # 9. Fetch Faults
    f_q = select(Fault).options(selectinload(Fault.user), selectinload(Fault.generator)).where(
        Fault.created_at >= start_date,
        Fault.created_at <= end_date
    )
    if generator:
        f_q = f_q.where(Fault.generator_id == generator.id)
    elif eff_facility_id is not None:
        f_q = f_q.join(Generator).where(Generator.facility_id == eff_facility_id)
    f_q = f_q.order_by(Fault.created_at.asc())
    faults = (await db.execute(f_q)).scalars().all()

    def _build_workbook() -> bytes:
        # Create Workbook
        wb = openpyxl.Workbook()
        # Remove default sheet
        wb.remove(wb.active)

        # -------------------------------------------------------------
        # ВКЛАДКА 1: ЗАГАЛЬНИЙ ЗВІТ
        # -------------------------------------------------------------
        ws1 = wb.create_sheet(title="Загальний звіт")
        ws1.views.sheetView[0].showGridLines = True

        # Title
        ws1.merge_cells("A1:F1")
        title_cell = ws1["A1"]
        title_cell.value = "SERVICE DESK (СЕРВІС ДЕСК) БЕНЗИНОВОГО ГЕНЕРАТОРА — ЗАГАЛЬНИЙ ЗВІТ"
        title_cell.font = TITLE_FONT
        title_cell.alignment = ALIGN_LEFT
        ws1.row_dimensions[1].height = 28

        # Metadata Block
        export_now_str = fmt_dt(now_facility())
        start_fmt = fmt_date(start_date)
        end_fmt = fmt_date(end_date)
        current_status_ua = GENERATOR_STATUS_UA.get(str(primary_gen.status).upper(), str(primary_gen.status)) if primary_gen else "-"
        meta_info = [
            ("Об'єкт (локація):", facility_name, "Період звіту:", f"{start_fmt} — {end_fmt}"),
            ("Генератор:", f"{generator_name} ({gen_model})", "Дата експорту:", export_now_str),
            ("Серійний номер:", gen_serial, "Поточний статус:", current_status_ua),
            ("Поточні мотогодини:", f"{current_hours:.2f} год", "Запас палива в баку:", f"{op_report.current_tank_level_l:.2f} л"),
        ]
        for row_idx, (k1, v1, k2, v2) in enumerate(meta_info, start=3):
            ws1.cell(row=row_idx, column=1, value=k1).font = BOLD_FONT
            ws1.cell(row=row_idx, column=2, value=sanitize_spreadsheet_cell(v1)).font = REGULAR_FONT
            ws1.cell(row=row_idx, column=4, value=k2).font = BOLD_FONT
            ws1.cell(row=row_idx, column=5, value=sanitize_spreadsheet_cell(v2)).font = REGULAR_FONT
            ws1.row_dimensions[row_idx].height = 20

        # Summary KPI Tables
        tot_hours_val = op_report.total_operating_hours_human or fmt_duration_human(None, op_report.total_operating_hours)
        tot_hours_exact = f"({fmt_duration(None, op_report.total_operating_hours)})"

        kpi_sections = [
            (
                "1. Експлуатація та напрацювання",
                SECTION_FILL,
                [
                    ("Кількість робочих циклів (пусків)", op_report.total_runs_count, "шт"),
                    ("Відпрацьовано мотогодин за період", tot_hours_val, tot_hours_exact),
                    ("Розрахункова витрата бензину", round(op_report.total_calculated_consumption_l, 2), "л"),
                    ("Поточні загальні мотогодини генератора", round(current_hours, 2), "год"),
                ]
            ),
            (
                "2. Паливо та запаси",
                PRIMARY_FILL,
                [
                    ("Оприбутковано палива на склад", round(op_report.total_fuel_received_l, 2), "л"),
                    ("Загальна вартість закупленого палива", round(op_report.total_fuel_receipts_cost_uah, 2), "грн"),
                    ("Середня закупівельна ціна літра", round(op_report.avg_fuel_price_per_liter, 2), "грн/л"),
                    ("Розрахункова вартість спаленого палива", round(op_report.fuel_consumed_cost_uah, 2), "грн"),
                    ("Собівартість експлуатації (спалене паливо + ТО)", round(op_report.operating_total_cost_uah, 2), "грн"),
                    ("Собівартість 1 мотогодини роботи", round(op_report.cost_per_operating_hour_uah, 2), "грн/год"),
                    ("Заправлено з складу в бак генератора", round(op_report.total_fuel_transferred_to_tank_l, 2), "л"),
                    ("Поточний залишок на складі ПММ", round(op_report.current_stock_balance_l, 2), "л"),
                    ("Поточний рівень у паливному баку", round(op_report.current_tank_level_l, 2), "л"),
                ]
            ),
            (
                "3. Технічне обслуговування (ТО)",
                SECONDARY_FILL,
                [
                    ("Проведено планових регламентних ТО", op_report.scheduled_maintenance_count, "шт"),
                    ("Проведено проміжних (додаткових) ТО", op_report.intermediate_maintenance_count, "шт"),
                    ("Загальні витрати на ТО та матеріали", round(op_report.total_maintenance_cost_uah, 2), "грн"),
                    ("Нормативний інтервал ТО", round(interval_hours, 1), "год"),
                    ("Останнє пройдене ТО на відмітці", round(last_maint_hours, 2), "год"),
                    ("Наступне планове ТО на відмітці", round(next_due_hours, 2), "год"),
                    ("Залишилося мотогодин до наступного ТО", round(hours_remaining, 2), "год"),
                ]
            ),
            (
                "4. Несправності та інциденти",
                SECTION_FILL,
                [
                    ("Зареєстровано інцидентів / несправностей", op_report.total_faults_count, "шт"),
                    ("Усунено та закрито інцидентів", op_report.resolved_faults_count, "шт"),
                    ("Відкритих активних несправностей", op_report.open_faults_count, "шт"),
                ]
            )
        ]

        curr_row = 8
        for sec_title, fill_style, items in kpi_sections:
            ws1.merge_cells(start_row=curr_row, start_column=1, end_row=curr_row, end_column=3)
            h_cell = ws1.cell(row=curr_row, column=1, value=sec_title)
            h_cell.fill = fill_style
            h_cell.font = SECTION_FONT
            h_cell.alignment = ALIGN_LEFT
            ws1.row_dimensions[curr_row].height = 24
            curr_row += 1

            for label, val, unit in items:
                c1 = ws1.cell(row=curr_row, column=1, value=label)
                c2 = ws1.cell(row=curr_row, column=2, value=val)
                c3 = ws1.cell(row=curr_row, column=3, value=unit)
                c1.font = REGULAR_FONT
                c2.font = BOLD_FONT
                c3.font = REGULAR_FONT
                c1.border = CELL_BORDER
                c2.border = CELL_BORDER
                c3.border = CELL_BORDER
                c1.alignment = ALIGN_LEFT
                c2.alignment = ALIGN_RIGHT
                c3.alignment = ALIGN_CENTER
                if unit in ("грн", "грн/л", "грн/год"):
                    c2.number_format = "#,##0.00"
                elif isinstance(val, float):
                    c2.number_format = "#,##0.00"
                elif isinstance(val, int):
                    c2.number_format = "#,##0"
                ws1.row_dimensions[curr_row].height = 20
                curr_row += 1
            curr_row += 1

        auto_adjust_column_widths(ws1, min_width=15)

        # -------------------------------------------------------------
        # ВКЛАДКА 2: ЗВІТ ПО ДНЯХ (РОБОЧІ ЦИКЛИ ТА ОПЕРАЦІЇ)
        # -------------------------------------------------------------
        ws2 = wb.create_sheet(title="Звіт по днях")
        ws2.views.sheetView[0].showGridLines = True
        ws2.freeze_panes = "A2"

        headers2 = [
            "№", "Дата (ДД.ММ.РРРР)", "Час старту", "Час зупинки",
            "Тривалість (ГГ:ХХ:СС)", "Тривалість (год, хв)",
            "Початкові мотогодини", "Кінцеві мотогодини",
            "Початкове паливо в баку (л)", "Кінцеве паливо в баку (л)",
            "Витрата палива (л)", "Заправка в бак (л)", "Надходження на склад (л)",
            "Оператор", "Статус", "Примітки"
        ]
        ws2.row_dimensions[1].height = 26
        for col_idx, h in enumerate(headers2, start=1):
            cell = ws2.cell(row=1, column=col_idx, value=h)
            cell.fill = PRIMARY_FILL
            cell.font = HEADER_FONT
            cell.alignment = ALIGN_CENTER
            cell.border = CELL_BORDER

        # Map daily transfers and receipts by date (Kyiv date string DD.MM.YYYY)
        transfers_by_date = {}
        for tr in transfers:
            d_str = fmt_date(tr.created_at)
            transfers_by_date[d_str] = transfers_by_date.get(d_str, 0.0) + float(tr.liters or 0.0)

        receipts_by_date = {}
        for rc in receipts:
            d_str = fmt_date(rc.created_at)
            receipts_by_date[d_str] = receipts_by_date.get(d_str, 0.0) + float(rc.liters or 0.0)

        # Group runs by date string (DD.MM.YYYY)
        runs_by_date = {}
        for r in runs:
            d_str = fmt_date(r.start_time)
            if d_str not in runs_by_date:
                runs_by_date[d_str] = []
            runs_by_date[d_str].append(r)

        # Determine calendar range in facility timezone
        k_start = to_facility_time(start_date) if start_date else None
        k_end = to_facility_time(end_date) if end_date else None
        d_start = k_start.date() if k_start else datetime.date.today()
        d_end = k_end.date() if k_end else datetime.date.today()
        if d_start > d_end:
            d_start, d_end = d_end, d_start

        span_days = (d_end - d_start).days
        target_dates = []
        if span_days <= 93:
            # Standard calendar grid (every calendar day in sequence: 1st, 2nd, 3rd, ...)
            curr = d_start
            while curr <= d_end:
                target_dates.append(curr.strftime("%d.%m.%Y"))
                curr += datetime.timedelta(days=1)
        else:
            # Wide multi-year queries (e.g. 2020-2030 test queries):
            # include active dates with runs/movements, sorted strictly chronologically
            raw_dates = set(runs_by_date.keys()) | set(transfers_by_date.keys()) | set(receipts_by_date.keys())
            parsed_dates = []
            for ds in raw_dates:
                try:
                    dt_obj = datetime.datetime.strptime(ds, "%d.%m.%Y").date()
                    parsed_dates.append(dt_obj)
                except Exception:
                    pass
            parsed_dates.sort()
            target_dates = [dt.strftime("%d.%m.%Y") for dt in parsed_dates]

        tot_dur_hours = 0.0
        tot_cons_l = 0.0
        tot_fuel_added = 0.0
        tot_fuel_received = 0.0

        daily_rows = []

        for date_str in target_dates:
            day_runs = runs_by_date.get(date_str, [])
            fuel_added = round(transfers_by_date.get(date_str, 0.0), 2)
            fuel_rec = round(receipts_by_date.get(date_str, 0.0), 2)
            tot_fuel_added += fuel_added
            tot_fuel_received += fuel_rec

            if day_runs:
                for idx_r, r in enumerate(day_runs):
                    start_t = fmt_time(r.start_time)
                    end_t = fmt_time(r.end_time) if r.end_time else "-"
                    dur_str = getattr(r, "duration_formatted", None) or fmt_duration(r.duration_seconds, r.duration_hours)
                    dur_human = getattr(r, "duration_human", None) or fmt_duration_human(r.duration_seconds, r.duration_hours)
                    consumption = round(r.calculated_consumption_l or 0.0, 2)
                    op_name = r.user.full_name if r.user else "Оператор"

                    tot_dur_hours += (r.duration_hours or 0.0)
                    tot_cons_l += consumption

                    f_add_val = (fuel_added if fuel_added > 0 else "-") if idx_r == 0 else "-"
                    f_rec_val = (fuel_rec if fuel_rec > 0 else "-") if idx_r == 0 else "-"

                    daily_rows.append([
                        date_str,
                        start_t,
                        end_t,
                        dur_str,
                        dur_human,
                        round(r.start_hours, 3) if r.start_hours is not None else "-",
                        round(r.end_hours, 3) if r.end_hours is not None else "-",
                        round(r.start_fuel_level_l, 2) if r.start_fuel_level_l is not None else "-",
                        round(r.end_fuel_level_l, 2) if r.end_fuel_level_l is not None else "-",
                        consumption,
                        f_add_val,
                        f_rec_val,
                        op_name,
                        RUN_STATUS_UA.get(str(r.status).upper(), str(r.status)),
                        r.note or ""
                    ])
            else:
                if fuel_added > 0 or fuel_rec > 0:
                    st_label = "Рух палива (без пуску)"
                    nt_label = "Оприбуткування / заправка без пуску генератора"
                    op_label = "Склад ПММ"
                else:
                    st_label = "Черговий режим (без запусків)"
                    nt_label = "Генератор не запускався"
                    op_label = "-"

                daily_rows.append([
                    date_str,
                    "-",
                    "-",
                    "-",
                    "-",
                    "-",
                    "-",
                    "-",
                    "-",
                    0.0,
                    fuel_added if fuel_added > 0 else "-",
                    fuel_rec if fuel_rec > 0 else "-",
                    op_label,
                    st_label,
                    nt_label
                ])

        for idx, vals in enumerate(daily_rows, start=1):
            r_row = idx + 1
            ws2.row_dimensions[r_row].height = 20
            fill = ZEBRA_FILL if idx % 2 == 0 else PatternFill(fill_type=None)

            # №
            c_num = ws2.cell(row=r_row, column=1, value=idx)
            c_num.font = REGULAR_FONT
            c_num.border = CELL_BORDER
            c_num.alignment = ALIGN_CENTER
            if fill.fill_type:
                c_num.fill = fill

            for c_offset, val in enumerate(vals, start=2):
                cell = ws2.cell(row=r_row, column=c_offset, value=sanitize_spreadsheet_cell(val))
                cell.font = REGULAR_FONT
                cell.border = CELL_BORDER
                if fill.fill_type:
                    cell.fill = fill

                if c_offset in [2, 3, 4, 5, 6, 15]:
                    cell.alignment = ALIGN_CENTER
                elif c_offset in [7, 8, 9, 10, 11, 12, 13]:
                    cell.alignment = ALIGN_RIGHT
                    if isinstance(val, (int, float)):
                        cell.number_format = "#,##0.00"
                else:
                    cell.alignment = ALIGN_LEFT

        # Total row for Sheet 2
        last_r = len(daily_rows) + 2
        ws2.row_dimensions[last_r].height = 22
        for c_idx in range(1, len(headers2) + 1):
            cell = ws2.cell(row=last_r, column=c_idx)
            cell.fill = TOTAL_FILL
            cell.border = TOTAL_BORDER
            cell.font = TOTAL_FONT

        ws2.cell(row=last_r, column=1, value="РАЗОМ").alignment = ALIGN_CENTER
        tot_dur_formatted = fmt_duration(None, tot_dur_hours)
        tot_dur_human = fmt_duration_human(None, tot_dur_hours)

        c_tot_exact = ws2.cell(row=last_r, column=5, value=tot_dur_formatted)
        c_tot_exact.alignment = ALIGN_CENTER

        c_tot_human = ws2.cell(row=last_r, column=6, value=tot_dur_human)
        c_tot_human.alignment = ALIGN_CENTER

        c_tot_cons = ws2.cell(row=last_r, column=11, value=round(tot_cons_l, 2))
        c_tot_cons.alignment = ALIGN_RIGHT
        c_tot_cons.number_format = "#,##0.00"
        c_tot_cons.number_format = "#,##0.00"

        if tot_fuel_added > 0:
            c_tot_add = ws2.cell(row=last_r, column=12, value=round(tot_fuel_added, 2))
            c_tot_add.alignment = ALIGN_RIGHT
            c_tot_add.number_format = "#,##0.00"

        if tot_fuel_received > 0:
            c_tot_rec = ws2.cell(row=last_r, column=13, value=round(tot_fuel_received, 2))
            c_tot_rec.alignment = ALIGN_RIGHT
            c_tot_rec.number_format = "#,##0.00"

        ws2.auto_filter.ref = f"A1:{get_column_letter(len(headers2))}{last_r - 1}"
        auto_adjust_column_widths(ws2, min_width=12)

        # -------------------------------------------------------------
        # ВКЛАДКА 3: РУХ ПАЛИВА ТА СКЛАД ПММ
        # -------------------------------------------------------------
        ws3 = wb.create_sheet(title="Рух палива та Склад ПММ")
        ws3.views.sheetView[0].showGridLines = True
        ws3.freeze_panes = "A3"

        # Section 1: Receipts
        ws3.merge_cells("A1:M1")
        s1_title = ws3["A1"]
        s1_title.value = "1. Оприбуткування палива на склад ПММ (закупівля / чеки)"
        s1_title.font = SECTION_FONT
        s1_title.fill = PRIMARY_FILL
        s1_title.alignment = ALIGN_LEFT
        ws3.row_dimensions[1].height = 24

        headers3_rec = [
            "№", "Дата / Час", "Об'єкт (локація)", "Склад ПММ", "Чек / Накладна №",
            "Мережа АЗС", "Водій / Постачальник", "Тип палива", "Об'єм (л)",
            "Сума (грн)", "Ціна за літр (грн/л)", "Хто прийняв", "Коментар"
        ]
        ws3.row_dimensions[2].height = 24
        for c_idx, h in enumerate(headers3_rec, start=1):
            cell = ws3.cell(row=2, column=c_idx, value=h)
            cell.fill = SECONDARY_FILL
            cell.font = HEADER_FONT
            cell.alignment = ALIGN_CENTER
            cell.border = CELL_BORDER

        tot_rec_l = 0.0
        tot_rec_uah = 0.0
        row_cur = 3
        for idx, rc in enumerate(receipts, start=1):
            tot_rec_l += float(rc.liters or 0.0)
            tot_rec_uah += float(rc.cost_total or 0.0)
            fac_rec_name = rc.stock.facility.name if rc.stock and rc.stock.facility else facility_name
            stock_name = rc.stock.name if rc.stock else "Склад ПММ"
            rec_user = rc.user.full_name if rc.user else "Користувач"
            prov_label = (rc.fuel_provider or "wog").upper()
            vals = [
                idx,
                fmt_dt(rc.created_at),
                fac_rec_name,
                stock_name,
                rc.receipt_number,
                prov_label,
                rc.driver_name,
                rc.fuel_type,
                float(rc.liters or 0.0),
                float(rc.cost_total or 0.0),
                float(rc.price_per_liter or 0.0),
                rec_user,
                rc.comment or ""
            ]
            ws3.row_dimensions[row_cur].height = 20
            fill = ZEBRA_FILL if idx % 2 == 0 else PatternFill(fill_type=None)
            for c_idx, val in enumerate(vals, start=1):
                cell = ws3.cell(row=row_cur, column=c_idx, value=sanitize_spreadsheet_cell(val))
                cell.font = REGULAR_FONT
                cell.border = CELL_BORDER
                if fill.fill_type:
                    cell.fill = fill
                if c_idx in [1, 2, 5, 6, 8]:
                    cell.alignment = ALIGN_CENTER
                elif c_idx in [9, 10, 11]:
                    cell.alignment = ALIGN_RIGHT
                    if isinstance(val, (int, float)):
                        cell.number_format = "#,##0.00"
                else:
                    cell.alignment = ALIGN_LEFT
            row_cur += 1

        # Receipts Total Row
        ws3.row_dimensions[row_cur].height = 22
        for c_idx in range(1, len(headers3_rec) + 1):
            cell = ws3.cell(row=row_cur, column=c_idx)
            cell.fill = TOTAL_FILL
            cell.border = TOTAL_BORDER
            cell.font = TOTAL_FONT
        ws3.cell(row=row_cur, column=1, value="РАЗОМ").alignment = ALIGN_CENTER
        c_tot_l = ws3.cell(row=row_cur, column=9, value=round(tot_rec_l, 2))
        c_tot_l.alignment = ALIGN_RIGHT
        c_tot_l.number_format = "#,##0.00"
        c_tot_u = ws3.cell(row=row_cur, column=10, value=round(tot_rec_uah, 2))
        c_tot_u.alignment = ALIGN_RIGHT
        c_tot_u.number_format = "#,##0.00"
        if tot_rec_l > 0:
            c_avg = ws3.cell(row=row_cur, column=11, value=round(tot_rec_uah / tot_rec_l, 2))
            c_avg.alignment = ALIGN_RIGHT
            c_avg.number_format = "#,##0.00"
        row_cur += 3

        # Section 2: Transfers to Tank
        ws3.merge_cells(start_row=row_cur, start_column=1, end_row=row_cur, end_column=12)
        s2_title = ws3.cell(row=row_cur, column=1, value="2. Заправки зі складу ПММ у бак генератора")
        s2_title.font = SECTION_FONT
        s2_title.fill = PRIMARY_FILL
        s2_title.alignment = ALIGN_LEFT
        ws3.row_dimensions[row_cur].height = 24
        row_cur += 1

        headers3_tr = [
            "№", "Дата / Час", "Об'єкт (локація)", "Звідки (Склад ПММ)", "Куди (Генератор)",
            "Заправлено (л)", "Склад до (л)", "Склад після (л)",
            "Бак до (л)", "Бак після (л)", "Оператор", "Коментар"
        ]
        ws3.row_dimensions[row_cur].height = 24
        for c_idx, h in enumerate(headers3_tr, start=1):
            cell = ws3.cell(row=row_cur, column=c_idx, value=h)
            cell.fill = SECONDARY_FILL
            cell.font = HEADER_FONT
            cell.alignment = ALIGN_CENTER
            cell.border = CELL_BORDER
        row_cur += 1

        tot_tr_l = 0.0
        for idx, tr in enumerate(transfers, start=1):
            tot_tr_l += float(tr.liters or 0.0)
            fac_tr_name = tr.stock.facility.name if tr.stock and tr.stock.facility else facility_name
            stock_name = tr.stock.name if tr.stock else "Склад ПММ"
            gen_tr_name = tr.generator.name if tr.generator else generator_name
            tr_user = tr.user.full_name if tr.user else "Оператор"
            vals = [
                idx,
                fmt_dt(tr.created_at),
                fac_tr_name,
                stock_name,
                gen_tr_name,
                float(tr.liters or 0.0),
                float(tr.source_balance_before or 0.0),
                float(tr.source_balance_after or 0.0),
                float(tr.tank_balance_before or 0.0),
                float(tr.tank_balance_after or 0.0),
                tr_user,
                tr.comment or ""
            ]
            ws3.row_dimensions[row_cur].height = 20
            fill = ZEBRA_FILL if idx % 2 == 0 else PatternFill(fill_type=None)
            for c_idx, val in enumerate(vals, start=1):
                cell = ws3.cell(row=row_cur, column=c_idx, value=sanitize_spreadsheet_cell(val))
                cell.font = REGULAR_FONT
                cell.border = CELL_BORDER
                if fill.fill_type:
                    cell.fill = fill
                if c_idx in [1, 2]:
                    cell.alignment = ALIGN_CENTER
                elif c_idx in [6, 7, 8, 9, 10]:
                    cell.alignment = ALIGN_RIGHT
                    if isinstance(val, (int, float)):
                        cell.number_format = "#,##0.00"
                else:
                    cell.alignment = ALIGN_LEFT
            row_cur += 1

        # Transfers Total Row
        ws3.row_dimensions[row_cur].height = 22
        for c_idx in range(1, len(headers3_tr) + 1):
            cell = ws3.cell(row=row_cur, column=c_idx)
            cell.fill = TOTAL_FILL
            cell.border = TOTAL_BORDER
            cell.font = TOTAL_FONT
        ws3.cell(row=row_cur, column=1, value="РАЗОМ").alignment = ALIGN_CENTER
        c_tot_trl = ws3.cell(row=row_cur, column=6, value=round(tot_tr_l, 2))
        c_tot_trl.alignment = ALIGN_RIGHT
        c_tot_trl.number_format = "#,##0.00"
        row_cur += 3

        # Section 3: Current Balances of all Fuel Stocks
        ws3.merge_cells(start_row=row_cur, start_column=1, end_row=row_cur, end_column=6)
        s3_title = ws3.cell(row=row_cur, column=1, value="3. Поточні залишки на складах ПММ")
        s3_title.font = SECTION_FONT
        s3_title.fill = PRIMARY_FILL
        s3_title.alignment = ALIGN_LEFT
        ws3.row_dimensions[row_cur].height = 24
        row_cur += 1

        headers3_stk = [
            "№", "Назва складу ПММ", "Об'єкт (локація)", "Тип палива",
            "Поточний залишок (л)", "Дата останнього оновлення"
        ]
        ws3.row_dimensions[row_cur].height = 24
        for c_idx, h in enumerate(headers3_stk, start=1):
            cell = ws3.cell(row=row_cur, column=c_idx, value=h)
            cell.fill = SECONDARY_FILL
            cell.font = HEADER_FONT
            cell.alignment = ALIGN_CENTER
            cell.border = CELL_BORDER
        row_cur += 1

        tot_stk_l = 0.0
        for idx, stk in enumerate(stocks_list, start=1):
            tot_stk_l += float(stk.current_balance_l or 0.0)
            stk_fac = stk.facility.name if stk.facility else facility_name
            vals = [
                idx,
                stk.name,
                stk_fac,
                stk.fuel_type,
                float(stk.current_balance_l or 0.0),
                fmt_dt(stk.updated_at)
            ]
            ws3.row_dimensions[row_cur].height = 20
            fill = ZEBRA_FILL if idx % 2 == 0 else PatternFill(fill_type=None)
            for c_idx, val in enumerate(vals, start=1):
                cell = ws3.cell(row=row_cur, column=c_idx, value=sanitize_spreadsheet_cell(val))
                cell.font = REGULAR_FONT
                cell.border = CELL_BORDER
                if fill.fill_type:
                    cell.fill = fill
                if c_idx in [1, 4, 6]:
                    cell.alignment = ALIGN_CENTER
                elif c_idx == 5:
                    cell.alignment = ALIGN_RIGHT
                    if isinstance(val, (int, float)):
                        cell.number_format = "#,##0.00"
                else:
                    cell.alignment = ALIGN_LEFT
            row_cur += 1

        # Stocks Total Row
        ws3.row_dimensions[row_cur].height = 22
        for c_idx in range(1, len(headers3_stk) + 1):
            cell = ws3.cell(row=row_cur, column=c_idx)
            cell.fill = TOTAL_FILL
            cell.border = TOTAL_BORDER
            cell.font = TOTAL_FONT
        ws3.cell(row=row_cur, column=1, value="РАЗОМ НА СКЛАДАХ").alignment = ALIGN_CENTER
        c_tot_stk = ws3.cell(row=row_cur, column=5, value=round(tot_stk_l, 2))
        c_tot_stk.alignment = ALIGN_RIGHT
        c_tot_stk.number_format = "#,##0.00"

        auto_adjust_column_widths(ws3, min_width=12)

        # -------------------------------------------------------------
        # ВКЛАДКА 4: ТЕХНІЧНЕ ОБСЛУГОВУВАННЯ (ТО)
        # -------------------------------------------------------------
        ws4 = wb.create_sheet(title="Технічне обслуговування")
        ws4.views.sheetView[0].showGridLines = True
        ws4.freeze_panes = "A2"

        headers4 = [
            "№", "Дата / Час", "Генератор", "Тип ТО",
            "Мотогодини при ТО", "Опис виконаних робіт",
            "Використані матеріали / запчастини", "Вартість (грн)",
            "Виконавець", "Примітки"
        ]
        ws4.row_dimensions[1].height = 26
        for c_idx, h in enumerate(headers4, start=1):
            cell = ws4.cell(row=1, column=c_idx, value=h)
            cell.fill = PRIMARY_FILL
            cell.font = HEADER_FONT
            cell.alignment = ALIGN_CENTER
            cell.border = CELL_BORDER

        tot_maint_cost = 0.0
        for idx, mr in enumerate(maint_records, start=1):
            r_row = idx + 1
            tot_maint_cost += mr.cost or 0.0
            m_gen = mr.generator.name if mr.generator else generator_name
            m_user = mr.user.full_name if mr.user else "Майстер"
            type_trans = "Регламентне ТО" if mr.maintenance_type == "SCHEDULED" else "Проміжне ТО"
            vals = [
                idx,
                fmt_dt(mr.created_at),
                m_gen,
                type_trans,
                mr.operating_hours,
                mr.work_description,
                mr.consumables_used or "-",
                mr.cost,
                m_user,
                mr.comment or ""
            ]
            ws4.row_dimensions[r_row].height = 20
            fill = ZEBRA_FILL if idx % 2 == 0 else PatternFill(fill_type=None)
            for c_idx, val in enumerate(vals, start=1):
                cell = ws4.cell(row=r_row, column=c_idx, value=sanitize_spreadsheet_cell(val))
                cell.font = REGULAR_FONT
                cell.border = CELL_BORDER
                if fill.fill_type:
                    cell.fill = fill
                if c_idx in [1, 2, 4]:
                    cell.alignment = ALIGN_CENTER
                elif c_idx in [5, 8]:
                    cell.alignment = ALIGN_RIGHT
                    if isinstance(val, (int, float)):
                        cell.number_format = "#,##0.00"
                else:
                    cell.alignment = ALIGN_LEFT

        # Total row Sheet 4
        last_r4 = len(maint_records) + 2
        ws4.row_dimensions[last_r4].height = 22
        for c_idx in range(1, len(headers4) + 1):
            cell = ws4.cell(row=last_r4, column=c_idx)
            cell.fill = TOTAL_FILL
            cell.border = TOTAL_BORDER
            cell.font = TOTAL_FONT
        ws4.cell(row=last_r4, column=1, value="РАЗОМ").alignment = ALIGN_CENTER
        c_m_tot = ws4.cell(row=last_r4, column=8, value=round(tot_maint_cost, 2))
        c_m_tot.alignment = ALIGN_RIGHT
        c_m_tot.number_format = "#,##0.00"

        ws4.auto_filter.ref = f"A1:{get_column_letter(len(headers4))}{last_r4 - 1}"
        auto_adjust_column_widths(ws4, min_width=12)

        # -------------------------------------------------------------
        # ВКЛАДКА 5: ЖУРНАЛ НЕСПРАВНОСТЕЙ ТА ІНЦИДЕНТІВ (Ярлик: Несправності та інциденти, <=31 символ)
        # -------------------------------------------------------------
        ws5 = wb.create_sheet(title="Несправності та інциденти")
        ws5.views.sheetView[0].showGridLines = True
        ws5.freeze_panes = "A3"

        # Faults Section
        ws5.merge_cells("A1:I1")
        f_title = ws5["A1"]
        f_title.value = "Журнал несправностей та інцидентів"
        f_title.font = SECTION_FONT
        f_title.fill = PRIMARY_FILL
        f_title.alignment = ALIGN_LEFT
        ws5.row_dimensions[1].height = 24

        headers5_f = [
            "№", "Дата / Час", "Генератор", "Статус", "Вплив на роботу",
            "Опис несправності", "Дії з усунення", "Хто зафіксував", "Вирішено"
        ]
        ws5.row_dimensions[2].height = 24
        for c_idx, h in enumerate(headers5_f, start=1):
            cell = ws5.cell(row=2, column=c_idx, value=h)
            cell.fill = SECONDARY_FILL
            cell.font = HEADER_FONT
            cell.alignment = ALIGN_CENTER
            cell.border = CELL_BORDER

        row_f = 3
        for idx, fl in enumerate(faults, start=1):
            f_user = fl.user.full_name if fl.user else "Користувач"
            f_gen = fl.generator.name if fl.generator else generator_name
            resolved_t = fmt_dt(fl.resolved_at) if fl.resolved_at else "Не усунено"
            st_ua = FAULT_STATUS_UA.get(str(fl.status).upper(), str(fl.status))
            raw_imp = getattr(fl, "operational_impact", fl.priority)
            imp_ua = FAULT_PRIORITY_UA.get(str(raw_imp).upper(), str(raw_imp))
            vals = [
                idx,
                fmt_dt(fl.created_at),
                sanitize_spreadsheet_cell(f_gen),
                sanitize_spreadsheet_cell(st_ua),
                sanitize_spreadsheet_cell(imp_ua),
                sanitize_spreadsheet_cell(fl.description),
                sanitize_spreadsheet_cell(getattr(fl, "resolution_actions", fl.resolution_notes) or "-"),
                sanitize_spreadsheet_cell(f_user),
                resolved_t
            ]
            ws5.row_dimensions[row_f].height = 20
            fill = ZEBRA_FILL if idx % 2 == 0 else PatternFill(fill_type=None)
            for c_idx, val in enumerate(vals, start=1):
                cell = ws5.cell(row=row_f, column=c_idx, value=val)
                cell.font = REGULAR_FONT
                cell.border = CELL_BORDER
                if fill.fill_type:
                    cell.fill = fill
                if c_idx in [1, 2, 4, 5, 9]:
                    cell.alignment = ALIGN_CENTER
                else:
                    cell.alignment = ALIGN_LEFT
            row_f += 1

        if row_f > 3:
            ws5.auto_filter.ref = f"A2:I{row_f - 1}"

        auto_adjust_column_widths(ws5, min_width=12)

        # -------------------------------------------------------------
        # ВКЛАДКА 6: ЗАМІРИ ТА ІНВЕНТАРИЗАЦІЯ (<= 31 символ)
        # -------------------------------------------------------------
        ws6 = wb.create_sheet(title="Заміри та інвентаризація")
        ws6.views.sheetView[0].showGridLines = True
        ws6.freeze_panes = "A3"

        ws6.merge_cells("A1:J1")
        m_title = ws6["A1"]
        m_title.value = "Журнал контрольних замірів витрат палива та актів інвентаризації ПММ"
        m_title.font = SECTION_FONT
        m_title.fill = PRIMARY_FILL
        m_title.alignment = ALIGN_LEFT
        ws6.row_dimensions[1].height = 24

        headers6 = [
            "№", "Дата погодження", "Номер відомості", "Генератор",
            "Спалено за замір (л)", "Відпрацьовано (год)",
            "Було (л/год)", "Стало (л/год)", "Склад комісії", "Погодив"
        ]
        ws6.row_dimensions[2].height = 24
        for c_idx, h in enumerate(headers6, start=1):
            cell = ws6.cell(row=2, column=c_idx, value=h)
            cell.fill = SECONDARY_FILL
            cell.font = HEADER_FONT
            cell.alignment = ALIGN_CENTER
            cell.border = CELL_BORDER

        row_m = 3
        for idx, ms in enumerate(op_report.measurements, start=1):
            vals = [
                idx,
                ms.approved_at,
                sanitize_spreadsheet_cell(ms.statement_number),
                sanitize_spreadsheet_cell(ms.generator_name),
                ms.total_fuel_consumed_l,
                ms.total_hours_elapsed,
                ms.old_consumption_l_per_h,
                ms.new_consumption_l_per_h,
                sanitize_spreadsheet_cell(ms.commission_summary),
                sanitize_spreadsheet_cell(ms.approved_by_name),
            ]
            ws6.row_dimensions[row_m].height = 20
            fill = ZEBRA_FILL if idx % 2 == 0 else PatternFill(fill_type=None)
            for c_idx, val in enumerate(vals, start=1):
                cell = ws6.cell(row=row_m, column=c_idx, value=val)
                cell.font = REGULAR_FONT
                cell.border = CELL_BORDER
                if fill.fill_type:
                    cell.fill = fill
                if c_idx in [1, 2, 3]:
                    cell.alignment = ALIGN_CENTER
                elif c_idx in [5, 6, 7, 8]:
                    cell.alignment = ALIGN_RIGHT
                    cell.number_format = "#,##0.000" if c_idx in [7, 8] else "#,##0.00"
                else:
                    cell.alignment = ALIGN_LEFT
            row_m += 1

        if row_m > 3:
            ws6.auto_filter.ref = f"A2:J{row_m - 1}"
        auto_adjust_column_widths(ws6, min_width=12)

        # Save workbook to memory
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        return output.getvalue()

    return await asyncio.to_thread(_build_workbook)



async def generate_audit_excel_report(
    db: AsyncSession,
    facility_id: Optional[int] = None,
    start_date: Optional[datetime.datetime] = None,
    end_date: Optional[datetime.datetime] = None,
    action: Optional[str] = None,
    entity_type: Optional[str] = None
) -> bytes:
    """
    Генерує спеціалізований аудиторський звіт у форматі Excel (.xlsx) для Головного Суперадміністратора.
    Містить 2 окремі аркуші відповідно до стандартів ДСТУ 4163:2020:
    1. Журнал дій аудиту (Повний хронологічний аудит операцій персоналу)
    2. Системні коригування (Реєстр коригувань лічильників мотогодин та палива з підставами)
    """
    validate_report_date_range(start_date, end_date)
    now = utc_now()
    if not end_date:
        end_date = now

    # 1. Fetch Audit Logs
    audit_q = select(AuditLog).options(selectinload(AuditLog.user))
    if start_date:
        audit_q = audit_q.where(AuditLog.created_at >= start_date)
    if end_date:
        audit_q = audit_q.where(AuditLog.created_at <= end_date)
    if action:
        audit_q = audit_q.where(AuditLog.action == action)
    if entity_type:
        audit_q = audit_q.where(AuditLog.entity_type == entity_type)
    audit_q = audit_q.order_by(AuditLog.created_at.desc())
    audit_logs = (await db.execute(audit_q)).scalars().all()

    # 2. Fetch System Adjustments
    adj_q = select(SystemAdjustment).options(
        selectinload(SystemAdjustment.user),
        selectinload(SystemAdjustment.facility)
    )
    if start_date:
        adj_q = adj_q.where(SystemAdjustment.created_at >= start_date)
    if end_date:
        adj_q = adj_q.where(SystemAdjustment.created_at <= end_date)
    if facility_id:
        adj_q = adj_q.where(SystemAdjustment.facility_id == facility_id)
    adj_q = adj_q.order_by(SystemAdjustment.created_at.desc())
    adjustments = (await db.execute(adj_q)).scalars().all()

    # Create Workbook
    def _build_audit_workbook() -> bytes:
        wb = openpyxl.Workbook()
        wb.remove(wb.active)

        start_fmt = fmt_date_ua(start_date) if start_date else "Початок ведення журналу"
        end_fmt = fmt_date_ua(end_date)
        export_now_str = fmt_dt(now_facility())

        # -------------------------------------------------------------
        # ВКЛАДКА 1: ЖУРНАЛ ДІЙ АУДИТУ
        # -------------------------------------------------------------
        ws1 = wb.create_sheet(title="Журнал дій аудиту")
        ws1.views.sheetView[0].showGridLines = True
        ws1.freeze_panes = "A5"

        # Title
        ws1.merge_cells("A1:H1")
        t1 = ws1["A1"]
        t1.value = "SERVICE DESK SD-GEN016 — ЖУРНАЛ ОПЕРАЦІЙНОГО АУДИТУ"
        t1.font = TITLE_FONT
        t1.alignment = ALIGN_LEFT
        ws1.row_dimensions[1].height = 28

        # Metadata
        ws1.cell(row=2, column=1, value="Період звіту:").font = BOLD_FONT
        ws1.cell(row=2, column=2, value=f"{start_fmt} — {end_fmt}").font = REGULAR_FONT
        ws1.cell(row=2, column=4, value="Дата вивантаження:").font = BOLD_FONT
        ws1.cell(row=2, column=5, value=export_now_str).font = REGULAR_FONT

        ws1.cell(row=3, column=1, value="Рівень доступу:").font = BOLD_FONT
        ws1.cell(row=3, column=2, value="Суперадмін (загальносистемний журнал без фільтра за об'єктом)" if facility_id is not None else "Головний адміністратор (Суперадмін)").font = REGULAR_FONT
        ws1.cell(row=3, column=4, value="Всього записів аудиту:").font = BOLD_FONT
        ws1.cell(row=3, column=5, value=len(audit_logs)).font = REGULAR_FONT
        ws1.row_dimensions[2].height = 20
        ws1.row_dimensions[3].height = 20

        # Headers
        headers1 = [
            "№", "Дата / Час", "Користувач", "Дія", "Сутність", "ID сутності", "Деталі операції", "IP-адреса"
        ]
        ws1.row_dimensions[4].height = 24
        for c_idx, h in enumerate(headers1, start=1):
            cell = ws1.cell(row=4, column=c_idx, value=h)
            cell.fill = SECONDARY_FILL
            cell.font = HEADER_FONT
            cell.alignment = ALIGN_CENTER
            cell.border = CELL_BORDER

        row1 = 5
        for idx, al in enumerate(audit_logs, start=1):
            a_user = al.user.full_name if al.user else (al.user.login if al.user else "Система")
            details_str = format_audit_details_ua(al.details_json, str(al.action))
            act_ua = AUDIT_ACTION_UA.get(str(al.action), str(al.action))
            ent_ua = AUDIT_ENTITY_UA.get(str(al.entity_type), str(al.entity_type))
            vals = [
                idx,
                fmt_dt(al.created_at),
                sanitize_spreadsheet_cell(a_user),
                sanitize_spreadsheet_cell(act_ua),
                sanitize_spreadsheet_cell(ent_ua),
                sanitize_spreadsheet_cell(str(al.entity_id or "-")),
                sanitize_spreadsheet_cell(details_str),
                sanitize_spreadsheet_cell(al.ip_address or "-"),
            ]
            ws1.row_dimensions[row1].height = 20
            fill = ZEBRA_FILL if idx % 2 == 0 else PatternFill(fill_type=None)
            for c_idx, val in enumerate(vals, start=1):
                cell = ws1.cell(row=row1, column=c_idx, value=val)
                cell.font = REGULAR_FONT
                cell.border = CELL_BORDER
                if fill.fill_type:
                    cell.fill = fill
                if c_idx in [1, 2, 4, 5, 6, 8]:
                    cell.alignment = ALIGN_CENTER
                else:
                    cell.alignment = ALIGN_LEFT
            row1 += 1

        if row1 > 5:
            ws1.auto_filter.ref = f"A4:H{row1 - 1}"
        auto_adjust_column_widths(ws1, min_width=12)

        # -------------------------------------------------------------
        # ВКЛАДКА 2: СИСТЕМНІ КОРИГУВАННЯ
        # -------------------------------------------------------------
        ws2 = wb.create_sheet(title="Системні коригування")
        ws2.views.sheetView[0].showGridLines = True
        ws2.freeze_panes = "A5"

        # Title
        ws2.merge_cells("A1:J1")
        t2 = ws2["A1"]
        t2.value = "SERVICE DESK SD-GEN016 — РЕЄСТР СИСТЕМНИХ КОРИГУВАНЬ ЛІЧИЛЬНИКІВ"
        t2.font = TITLE_FONT
        t2.alignment = ALIGN_LEFT
        ws2.row_dimensions[1].height = 28

        # Metadata
        ws2.cell(row=2, column=1, value="Період звіту:").font = BOLD_FONT
        ws2.cell(row=2, column=2, value=f"{start_fmt} — {end_fmt}").font = REGULAR_FONT
        ws2.cell(row=2, column=4, value="Дата вивантаження:").font = BOLD_FONT
        ws2.cell(row=2, column=5, value=export_now_str).font = REGULAR_FONT

        ws2.cell(row=3, column=1, value="Підстава операцій:").font = BOLD_FONT
        ws2.cell(row=3, column=2, value="Акти інвентаризації та звірки показників").font = REGULAR_FONT
        ws2.cell(row=3, column=4, value="Всього коригувань:").font = BOLD_FONT
        ws2.cell(row=3, column=5, value=len(adjustments)).font = REGULAR_FONT
        ws2.row_dimensions[2].height = 20
        ws2.row_dimensions[3].height = 20

        # Headers
        headers2 = [
            "№", "Дата / Час", "Адміністратор", "Об'єкт (локація)", "Цільова сутність",
            "Тип сутності", "Поле коригування", "Старе значення", "Нове значення", "Причина (Акт інвентаризації)"
        ]
        ws2.row_dimensions[4].height = 24
        for c_idx, h in enumerate(headers2, start=1):
            cell = ws2.cell(row=4, column=c_idx, value=h)
            cell.fill = SECTION_FILL
            cell.font = HEADER_FONT
            cell.alignment = ALIGN_CENTER
            cell.border = CELL_BORDER

        row2 = 5
        for idx, adj in enumerate(adjustments, start=1):
            adj_user = adj.user.full_name if adj.user else (adj.user.login if adj.user else "Система")
            fac_name = adj.facility.name if adj.facility else (f"Об'єкт #{adj.facility_id}" if adj.facility_id else "-")
            ent_ua = AUDIT_ENTITY_UA.get(str(adj.entity_type), str(adj.entity_type))
            field_ua = ADJUSTMENT_FIELD_UA.get(str(adj.field_name), str(adj.field_name))
            target_disp = adj.target_name or f"{ent_ua} #{adj.entity_id}"
            vals = [
                idx,
                fmt_dt(adj.created_at),
                sanitize_spreadsheet_cell(adj_user),
                sanitize_spreadsheet_cell(fac_name),
                sanitize_spreadsheet_cell(target_disp),
                sanitize_spreadsheet_cell(ent_ua),
                sanitize_spreadsheet_cell(field_ua),
                sanitize_spreadsheet_cell(adj.old_value),
                sanitize_spreadsheet_cell(adj.new_value),
                sanitize_spreadsheet_cell(adj.reason),
            ]
            ws2.row_dimensions[row2].height = 20
            fill = ZEBRA_FILL if idx % 2 == 0 else PatternFill(fill_type=None)
            for c_idx, val in enumerate(vals, start=1):
                cell = ws2.cell(row=row2, column=c_idx, value=val)
                cell.font = REGULAR_FONT
                cell.border = CELL_BORDER
                if fill.fill_type:
                    cell.fill = fill
                if c_idx in [1, 2, 6, 8, 9]:
                    cell.alignment = ALIGN_CENTER
                else:
                    cell.alignment = ALIGN_LEFT
            row2 += 1

        if row2 > 5:
            ws2.auto_filter.ref = f"A4:J{row2 - 1}"
        auto_adjust_column_widths(ws2, min_width=12)

        # Save workbook to memory
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        return output.getvalue()

    return await asyncio.to_thread(_build_audit_workbook)
