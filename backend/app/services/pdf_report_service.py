import asyncio
import datetime
import io
import json
from typing import Optional, List, Sequence, Any
from fpdf import FPDF
from sqlalchemy import select, or_, and_
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.timezone import to_facility_time, now_facility
from backend.app.models.generator import Generator, GeneratorRun
from backend.app.models.fuel import FuelStock, FuelReceipt, FuelTransfer
from backend.app.models.maintenance import MaintenanceRecord, MaintenanceSchedule
from backend.app.models.fault import Fault
from backend.app.models.facility import Facility
from backend.app.models.measurement import FuelMeasurement
from backend.app.services.measurement_service import _resolve_cyrillic_font_pair, _pdf_safe_text
from backend.app.services.pdf_signing_service import (
    ReportUidCollisionError,
    SignedReportResult,
    build_verify_url,
    generate_qr_png_bytes,
    generate_report_uid,
    sign_and_register_pdf,
)
from backend.app.services.report_service import (
    generate_operational_report,
    resolve_report_scope,
    validate_report_date_range,
    fmt_dt,
    fmt_date,
    fmt_time,
    fmt_duration,
    fmt_hours_human,
    GENERATOR_STATUS_UA,
    FAULT_STATUS_UA,
    FAULT_PRIORITY_UA,
)
from backend.app.services.settings_service import get_runtime_setting


def _fmt_num(val: Any, decimals: int = 2) -> str:
    if val is None:
        return "—"
    try:
        f = float(val)
    except (TypeError, ValueError):
        return str(val)
    if decimals == 0:
        return f"{f:,.0f}".replace(",", " ")
    return f"{f:,.{decimals}f}".replace(",", " ")


def _clean_note(note: Optional[str]) -> str:
    if not note:
        return "—"
    s = " ".join(str(note).split()).strip()
    if not s:
        return "—"
    # Shorten verbose auto-stop note for clean print layout
    if s.startswith("Автоматична зупинка за розкладом закінчення робочого дня"):
        return "Автозупинка за розкладом кінця зміни"
    return s


class OperationalReportPDF(FPDF):
    def __init__(self, org_name: str, period_str: str, generated_str: str, font_family: str, has_utf8: bool):
        super().__init__(orientation="L", unit="mm", format="A4")
        self.org_name = org_name
        self.period_str = period_str
        self.generated_str = generated_str
        self.font_family_name = font_family
        self.has_utf8 = has_utf8
        self.set_auto_page_break(auto=True, margin=14)
        self.set_margins(12, 10, 12)
        self.alias_nb_pages()

    def t(self, text: Any) -> str:
        return _pdf_safe_text(text if text not in (None, "") else "—", self.has_utf8)

    def footer(self):
        self.set_y(-10.5)
        self.set_draw_color(203, 213, 225)
        self.line(12, self.get_y(), 285, self.get_y())
        self.ln(1.2)
        self.set_font(self.font_family_name, "", 7.5)
        self.set_text_color(100, 116, 139)
        left_txt = f"SD-GEN016 • {self.org_name} • Період: {self.period_str} • Сформовано: {self.generated_str}"
        self.cell(220, 4.5, self.t(left_txt), border=0, align="L")
        self.cell(53, 4.5, self.t(f"Сторінка {self.page_no()} з {{nb}}"), border=0, align="R")
        self.set_text_color(15, 23, 42)

    def draw_section_banner(self, title: str, fill_rgb=(30, 58, 138)):
        if self.get_y() > 176:
            self.add_page()
        self.ln(2.5)
        self.set_fill_color(*fill_rgb)
        self.set_text_color(255, 255, 255)
        self.set_font(self.font_family_name, "B", 9.5)
        self.cell(273, 6.8, self.t(f"  {title}"), border=0, align="L", fill=True, new_x="LMARGIN", new_y="NEXT")
        self.set_text_color(15, 23, 42)
        self.ln(1.2)

    def _measure_row_height(self, cells: Sequence[str], widths: Sequence[float], line_h: float, font_size: float, bold: bool = False) -> float:
        self.set_font(self.font_family_name, "B" if bold else "", font_size)
        max_lines = 1
        for text, w in zip(cells, widths):
            txt = self.t(text)
            usable_w = max(w - 2.0, 4.0)
            lines = self.multi_cell(usable_w, line_h, txt, dry_run=True, output="LINES")
            max_lines = max(max_lines, len(lines) if lines else 1)
        return max(line_h + 1.6, max_lines * line_h + 1.6)

    def _draw_row(
        self,
        cells: Sequence[str],
        widths: Sequence[float],
        aligns: Sequence[str],
        row_h: float,
        line_h: float,
        font_size: float,
        bold: bool = False,
        fill_rgb: Optional[tuple] = None,
        text_rgb: tuple = (15, 23, 42),
    ):
        x0 = self.get_x()
        y0 = self.get_y()
        self.set_font(self.font_family_name, "B" if bold else "", font_size)
        self.set_text_color(*text_rgb)
        self.set_draw_color(203, 213, 225)
        if fill_rgb is not None:
            self.set_fill_color(*fill_rgb)

        cur_x = x0
        for text, w, al in zip(cells, widths, aligns):
            self.set_xy(cur_x, y0)
            self.rect(cur_x, y0, w, row_h, style="DF" if fill_rgb is not None else "D")
            self.set_xy(cur_x + 1.0, y0 + 0.8)
            self.multi_cell(max(w - 2.0, 4.0), line_h, self.t(text), border=0, align=al)
            cur_x += w

        self.set_xy(x0, y0 + row_h)
        self.set_text_color(15, 23, 42)

    def draw_table(
        self,
        headers: Sequence[str],
        widths: Sequence[float],
        aligns: Sequence[str],
        rows: Sequence[Sequence[str]],
        total_row: Optional[Sequence[str]] = None,
        empty_message: str = "За обраний період записів не знайдено.",
        font_size: float = 7.4,
        header_fill=(37, 99, 235),
    ):
        line_h = 3.7 if font_size <= 7.5 else 4.2
        header_h = self._measure_row_height(headers, widths, line_h, font_size, bold=True)

        if not rows:
            self.set_font(self.font_family_name, "", 8.2)
            self.set_text_color(100, 116, 139)
            self.cell(sum(widths), 6.5, self.t(empty_message), border=0, align="L", new_x="LMARGIN", new_y="NEXT")
            self.set_text_color(15, 23, 42)
            return

        if self.get_y() + header_h + 8 > self.page_break_trigger:
            self.add_page()
        self._draw_row(headers, widths, ["C"] * len(headers), header_h, line_h, font_size, bold=True, fill_rgb=header_fill, text_rgb=(255, 255, 255))

        for idx, row in enumerate(rows):
            rh = self._measure_row_height(row, widths, line_h, font_size, bold=False)
            if self.get_y() + rh > self.page_break_trigger:
                self.add_page()
                self._draw_row(headers, widths, ["C"] * len(headers), header_h, line_h, font_size, bold=True, fill_rgb=header_fill, text_rgb=(255, 255, 255))
            fill = (248, 250, 252) if idx % 2 == 1 else (255, 255, 255)
            self._draw_row(row, widths, aligns, rh, line_h, font_size, bold=False, fill_rgb=fill)

        if total_row is not None:
            th = self._measure_row_height(total_row, widths, line_h, font_size, bold=True)
            if self.get_y() + th > self.page_break_trigger:
                self.add_page()
            self._draw_row(total_row, widths, aligns, th, line_h, font_size, bold=True, fill_rgb=(226, 232, 240))


def draw_electronic_seal_box(
    pdf: FPDF,
    font_family: str,
    has_utf8: bool,
    report_uid: str,
    generated_str: str,
    issued_by: str,
    verify_url: str,
) -> None:
    """Draw a compact visual Electronic Seal + QR verification block on A4 Landscape PDF."""
    t = lambda text: _pdf_safe_text(text if text not in (None, "") else "—", has_utf8)
    if pdf.get_y() > 158:
        pdf.add_page()
    pdf.ln(3)
    box_x = 12.0
    box_y = pdf.get_y()
    box_w = 273.0
    box_h = 27.0

    # Background & border
    pdf.set_fill_color(248, 250, 252)
    pdf.set_draw_color(30, 58, 138)
    pdf.set_line_width(0.4)
    pdf.rect(box_x, box_y, box_w, box_h, style="DF")

    # Left navy accent bar
    pdf.set_fill_color(30, 58, 138)
    pdf.rect(box_x, box_y, 3.0, box_h, style="F")

    # QR code image (23x23 mm)
    qr_x = box_x + 5.0
    qr_y = box_y + 2.0
    try:
        qr_bytes = generate_qr_png_bytes(verify_url, scale=4, border=1)
        pdf.image(io.BytesIO(qr_bytes), x=qr_x, y=qr_y, w=23.0, h=23.0)
    except Exception:
        pass

    # Text block right of QR
    tx = box_x + 31.0
    tw = box_w - 34.0

    pdf.set_xy(tx, box_y + 2.2)
    pdf.set_font(font_family, "B", 8.4)
    pdf.set_text_color(30, 58, 138)
    pdf.cell(tw, 4.4, t("ЕЛЕКТРОННА ПЕЧАТКА СИСТЕМИ SD-GEN016 (PAdES / SHA-256)"), border=0, align="L")

    pdf.set_xy(tx, box_y + 7.0)
    pdf.set_font(font_family, "B", 7.6)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(tw, 4.0, t(f"Код документа: {report_uid}   •   Сформовано: {generated_str} (Europe/Kyiv)"), border=0, align="L")

    pdf.set_xy(tx, box_y + 11.4)
    pdf.set_font(font_family, "", 7.5)
    pdf.set_text_color(51, 65, 85)
    pdf.cell(tw, 4.0, t(f"Ініціатор: {issued_by}"), border=0, align="L")

    pdf.set_xy(tx, box_y + 15.8)
    pdf.set_font(font_family, "", 7.4)
    pdf.set_text_color(29, 78, 216)
    pdf.cell(tw, 4.0, t(f"Перевірка автентичності (QR / файл): {verify_url}"), border=0, align="L", link=verify_url)

    pdf.set_xy(tx, box_y + 20.5)
    pdf.set_font(font_family, "", 6.8)
    pdf.set_text_color(100, 116, 139)
    pdf.cell(
        tw,
        3.8,
        t("Захищено криптографічним підписом PAdES (DocMDP). Будь-яка модифікація файлу порушує підпис та побайтовий SHA-256."),
        border=0,
        align="L",
    )

    pdf.set_text_color(15, 23, 42)
    pdf.set_line_width(0.2)
    pdf.set_xy(box_x, box_y + box_h + 1.0)


async def generate_signed_pdf_report(
    db: AsyncSession,
    generator_id: Optional[int] = None,
    facility_id: Optional[int] = None,
    start_date: Optional[datetime.datetime] = None,
    end_date: Optional[datetime.datetime] = None,
    issued_by: str = "Система SD-GEN016",
    report_type: str = "OPERATIONAL_PDF",
) -> SignedReportResult:
    """
    Генерує багатосторінковий експлуатаційний звіт у форматі A4 Landscape PDF (fpdf2)
    з повною підтримкою української кирилиці, 6 розділами (ідентично Excel-звіту),
    автоматичним перенесенням тексту, повторенням заголовків таблиць,
    візуальною електронною печаткою з QR-кодом та криптографічним підписом PAdES.
    Не включає тестові пуски, обліковий дефіцит чи адмін-метрику місячної середньої витрати.
    """
    validate_report_date_range(start_date, end_date)
    if not end_date:
        end_date = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    if not start_date:
        start_date = end_date - datetime.timedelta(days=30)

    gens, generator, eff_facility_id, facility = await resolve_report_scope(
        db=db,
        generator_id=generator_id,
        facility_id=facility_id,
    )
    primary_gen = generator or (gens[0] if len(gens) == 1 else None)

    op_report = await generate_operational_report(
        db=db,
        generator_id=generator.id if generator else None,
        facility_id=eff_facility_id,
        start_date=start_date,
        end_date=end_date,
    )

    # Maintenance schedule for single-generator scope
    ms_interval = 300.0
    last_perf_hours = 0.0
    next_due_hours = 300.0
    if primary_gen:
        ms_obj = (
            await db.execute(select(MaintenanceSchedule).where(MaintenanceSchedule.generator_id == primary_gen.id))
        ).scalars().first()
        if ms_obj:
            ms_interval = float(ms_obj.interval_hours or 300.0)
            last_perf_hours = float(ms_obj.last_performed_hours or 0.0)
            next_due_hours = float(ms_obj.next_due_hours or 300.0)
        current_hours = float(primary_gen.current_operating_hours or 0.0)
        hours_remaining = round(next_due_hours - current_hours, 1)
    else:
        current_hours = sum(float(g.current_operating_hours or 0.0) for g in gens)
        hours_remaining = 0.0

    # Fetch strictly COMPLETED non-test Generator Runs (matches KPI)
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
    runs = (await db.execute(runs_q.order_by(GeneratorRun.start_time.asc()))).scalars().all()

    # Fetch Fuel Receipts
    rec_q = select(FuelReceipt).options(
        selectinload(FuelReceipt.user),
        selectinload(FuelReceipt.stock).selectinload(FuelStock.facility),
    ).where(
        FuelReceipt.created_at >= start_date,
        FuelReceipt.created_at <= end_date,
    )
    if eff_facility_id is not None:
        rec_q = rec_q.outerjoin(FuelStock, FuelReceipt.stock_id == FuelStock.id).where(
            or_(
                FuelReceipt.facility_id == eff_facility_id,
                FuelStock.facility_id == eff_facility_id,
                and_(eff_facility_id == 1, FuelReceipt.facility_id.is_(None), FuelStock.facility_id.is_(None)),
            )
        )
    receipts = (await db.execute(rec_q.order_by(FuelReceipt.created_at.asc()))).scalars().all()

    # Fetch Fuel Transfers
    tr_q = select(FuelTransfer).options(
        selectinload(FuelTransfer.user),
        selectinload(FuelTransfer.stock).selectinload(FuelStock.facility),
        selectinload(FuelTransfer.generator),
    ).where(
        FuelTransfer.created_at >= start_date,
        FuelTransfer.created_at <= end_date,
    )
    if generator:
        tr_q = tr_q.where(FuelTransfer.generator_id == generator.id)
    elif eff_facility_id is not None:
        tr_q = tr_q.outerjoin(Generator, FuelTransfer.generator_id == Generator.id).where(
            or_(
                FuelTransfer.facility_id == eff_facility_id,
                Generator.facility_id == eff_facility_id,
            )
        )
    transfers = (await db.execute(tr_q.order_by(FuelTransfer.created_at.asc()))).scalars().all()

    # Fetch Stocks
    stocks_q = select(FuelStock).options(selectinload(FuelStock.facility)).where(FuelStock.is_active == True)  # noqa: E712
    if eff_facility_id is not None:
        stocks_q = stocks_q.where(FuelStock.facility_id == eff_facility_id)
    stocks_list = (await db.execute(stocks_q.order_by(FuelStock.id.asc()))).scalars().all()

    # Fetch Maintenance
    m_q = select(MaintenanceRecord).options(
        selectinload(MaintenanceRecord.user),
        selectinload(MaintenanceRecord.generator),
    ).where(
        MaintenanceRecord.created_at >= start_date,
        MaintenanceRecord.created_at <= end_date,
    )
    if generator:
        m_q = m_q.where(MaintenanceRecord.generator_id == generator.id)
    elif eff_facility_id is not None:
        m_q = m_q.join(Generator).where(Generator.facility_id == eff_facility_id)
    maint_records = (await db.execute(m_q.order_by(MaintenanceRecord.created_at.asc()))).scalars().all()

    # Fetch Faults
    f_q = select(Fault).options(selectinload(Fault.user), selectinload(Fault.generator)).where(
        Fault.created_at >= start_date,
        Fault.created_at <= end_date,
    )
    if generator:
        f_q = f_q.where(Fault.generator_id == generator.id)
    elif eff_facility_id is not None:
        f_q = f_q.join(Generator).where(Generator.facility_id == eff_facility_id)
    faults = (await db.execute(f_q.order_by(Fault.created_at.asc()))).scalars().all()

    # Fetch ALL Approved Fuel Measurements (no .limit(100) truncation in official PDF)
    meas_q = (
        select(FuelMeasurement)
        .options(selectinload(FuelMeasurement.generator), selectinload(FuelMeasurement.approved_by))
        .where(
            FuelMeasurement.status == "APPROVED",
            FuelMeasurement.approved_at >= start_date,
            FuelMeasurement.approved_at <= end_date,
        )
    )
    if generator:
        meas_q = meas_q.where(FuelMeasurement.generator_id == generator.id)
    elif eff_facility_id is not None:
        meas_q = meas_q.where(FuelMeasurement.facility_id == eff_facility_id)
    measurements = (await db.execute(meas_q.order_by(FuelMeasurement.approved_at.asc()))).scalars().all()

    # Setup PDF metadata
    reg_font, bold_font = _resolve_cyrillic_font_pair()
    org_name = str(get_runtime_setting("organization_name", "MAXI-UA LLC") or "MAXI-UA LLC")
    period_str = f"{fmt_date(start_date)} — {fmt_date(end_date)}"
    generated_str = now_facility().strftime("%d.%m.%Y, %H:%M:%S")
    fac_label = f"{facility.name} ({facility.address or 'без адреси'})" if facility else "Усі об'єкти"
    gen_label = f"{generator.name} ({generator.model})" if generator else (op_report.generator_name or "Усі генератори")
    sn_label = (generator.serial_number or "б/н") if generator else ((primary_gen.serial_number or "б/н") if primary_gen else "—")
    st_label = GENERATOR_STATUS_UA.get(str(primary_gen.status).upper(), str(primary_gen.status)) if primary_gen else "—"

    summary_data = {
        "total_hours": round(float(op_report.total_operating_hours or 0.0), 2),
        "total_fuel_consumed_l": round(float(op_report.total_calculated_consumption_l or 0.0), 2),
        "total_fuel_cost_uah": round(float(op_report.total_fuel_receipts_cost_uah or 0.0), 2),
        "runs_count": op_report.total_runs_count,
        "maintenance_count": len(maint_records),
        "faults_count": len(faults),
    }

    def _build_pdf_bytes(report_uid: str, verify_url: str) -> bytes:

        font_family = "CyrFont" if reg_font else "Helvetica"
        has_utf8 = bool(reg_font)
        pdf = OperationalReportPDF(org_name, period_str, generated_str, font_family, has_utf8)
        if reg_font:
            pdf.add_font("CyrFont", "", reg_font)
            pdf.add_font("CyrFont", "B", bold_font or reg_font)

        pdf.add_page()

        # ── Header / Title Banner ──
        pdf.set_fill_color(15, 23, 42)
        pdf.set_text_color(255, 255, 255)
        pdf.set_font(font_family, "B", 13)
        pdf.cell(273, 9, pdf.t("  SERVICE DESK (СЕРВІС ДЕСК) ГЕНЕРАТОРА — ЗАГАЛЬНИЙ ЗВІТ"), border=0, align="L", fill=True, new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(15, 23, 42)
        pdf.ln(2)

        # Meta labels prepared outside thread builder

        meta_rows = [
            ("Організація:", org_name, "Період звіту:", period_str),
            ("Об'єкт (локація):", fac_label, "Дата експорту:", generated_str),
            ("Генератор:", gen_label, "Поточний статус:", st_label),
            ("Серійний номер:", sn_label, "Мотогодини / Бак:", f"{_fmt_num(current_hours, 2)} год  |  {_fmt_num(op_report.current_tank_level_l, 2)} л"),
        ]
        meta_w = [36, 100, 38, 99]
        for k1, v1, k2, v2 in meta_rows:
            y = pdf.get_y()
            pdf.set_draw_color(226, 232, 240)
            pdf.set_fill_color(248, 250, 252)
            pdf.set_font(font_family, "B", 8.2)
            pdf.cell(meta_w[0], 5.8, pdf.t(k1), border=1, align="L", fill=True)
            pdf.set_font(font_family, "", 8.2)
            pdf.cell(meta_w[1], 5.8, pdf.t(v1), border=1, align="L")
            pdf.set_font(font_family, "B", 8.2)
            pdf.cell(meta_w[2], 5.8, pdf.t(k2), border=1, align="L", fill=True)
            pdf.set_font(font_family, "", 8.2)
            pdf.cell(meta_w[3], 5.8, pdf.t(v2), border=1, align="L", new_x="LMARGIN", new_y="NEXT")

        # ── Section 1: Executive KPI Summary (2-column compact layout) ──
        pdf.draw_section_banner("1. Зведені показники експлуатації, палива, ТО та інцидентів", fill_rgb=(30, 58, 138))

        total_run_sec = sum(
            int(r.duration_seconds) if r.duration_seconds is not None
            else (max(0, int((r.end_time - r.start_time).total_seconds())) if (r.start_time and r.end_time) else int(round(float(r.duration_hours or 0) * 3600)))
            for r in runs
        )
        left_kpi = [
            ("1.1 Експлуатація та напрацювання", None),
            ("Кількість робочих циклів (пусків)", f"{op_report.total_runs_count} шт"),
            ("Відпрацьовано мотогодин за період", f"{op_report.total_operating_hours_human} ({fmt_duration(total_run_sec, None)})"),
            ("Розрахункова витрата палива", f"{_fmt_num(op_report.total_calculated_consumption_l, 2)} л"),
            ("Поточні загальні мотогодини", f"{_fmt_num(current_hours, 1)} год"),
            ("1.3 Технічне обслуговування (ТО)", None),
            ("Проведено ТО (планових / проміжних)", f"{op_report.scheduled_maintenance_count} / {op_report.intermediate_maintenance_count} шт"),
            ("Загальні витрати на ТО та матеріали", f"{_fmt_num(op_report.total_maintenance_cost_uah, 2)} грн"),
            ("Інтервал / Останнє / Наступне ТО", f"{_fmt_num(ms_interval, 0)} / {_fmt_num(last_perf_hours, 0)} / {_fmt_num(next_due_hours, 0)} год"),
            ("Залишилося до наступного ТО", f"{_fmt_num(hours_remaining, 1)} год"),
        ]
        right_kpi = [
            ("1.2 Паливо, запаси та собівартість", None),
            ("Оприбутковано палива на склад", f"{_fmt_num(op_report.total_fuel_received_l, 2)} л ({_fmt_num(op_report.total_fuel_receipts_cost_uah, 2)} грн)"),
            ("Середня закупівельна ціна літра", f"{_fmt_num(op_report.avg_fuel_price_per_liter, 2)} грн/л"),
            ("Вартість спаленого палива", f"{_fmt_num(op_report.fuel_consumed_cost_uah, 2)} грн"),
            ("Собівартість експлуатації (паливо + ТО)", f"{_fmt_num(op_report.operating_total_cost_uah, 2)} грн"),
            ("Собівартість 1 мотогодини роботи", f"{_fmt_num(op_report.cost_per_operating_hour_uah, 2)} грн/год"),
            ("Заправлено зі складу в бак", f"{_fmt_num(op_report.total_fuel_transferred_to_tank_l, 2)} л"),
            ("Поточні залишки (Склад / Бак)", f"{_fmt_num(op_report.current_stock_balance_l, 2)} л  /  {_fmt_num(op_report.current_tank_level_l, 2)} л"),
            ("1.4 Несправності та інциденти", None),
            ("Зареєстровано / Усунено / Відкрито", f"{op_report.total_faults_count} / {op_report.resolved_faults_count} / {op_report.open_faults_count} шт"),
        ]

        kpi_col_w = [84, 50, 5, 84, 50]
        for i in range(max(len(left_kpi), len(right_kpi))):
            lk, lv = left_kpi[i] if i < len(left_kpi) else ("", "")
            rk, rv = right_kpi[i] if i < len(right_kpi) else ("", "")
            pdf.set_draw_color(203, 213, 225)
            # Left side
            if lv is None:
                pdf.set_fill_color(15, 118, 110)
                pdf.set_text_color(255, 255, 255)
                pdf.set_font(font_family, "B", 8.0)
                pdf.cell(kpi_col_w[0] + kpi_col_w[1], 5.6, pdf.t(f"  {lk}"), border=1, align="L", fill=True)
                pdf.set_text_color(15, 23, 42)
            else:
                pdf.set_fill_color(248, 250, 252)
                pdf.set_font(font_family, "", 7.8)
                pdf.cell(kpi_col_w[0], 5.4, pdf.t(lk), border=1, align="L", fill=True)
                pdf.set_font(font_family, "B", 7.8)
                pdf.cell(kpi_col_w[1], 5.4, pdf.t(lv), border=1, align="R")
            # Spacer
            pdf.cell(kpi_col_w[2], 5.4, "", border=0)
            # Right side
            if rv is None:
                pdf.set_fill_color(15, 118, 110)
                pdf.set_text_color(255, 255, 255)
                pdf.set_font(font_family, "B", 8.0)
                pdf.cell(kpi_col_w[3] + kpi_col_w[4], 5.6, pdf.t(f"  {rk}"), border=1, align="L", fill=True, new_x="LMARGIN", new_y="NEXT")
                pdf.set_text_color(15, 23, 42)
            else:
                pdf.set_fill_color(248, 250, 252)
                pdf.set_font(font_family, "", 7.8)
                pdf.cell(kpi_col_w[3], 5.4, pdf.t(rk), border=1, align="L", fill=True)
                pdf.set_font(font_family, "B", 7.8)
                pdf.cell(kpi_col_w[4], 5.4, pdf.t(rv), border=1, align="R", new_x="LMARGIN", new_y="NEXT")

        # ── Section 2: Generator Runs Journal ──
        pdf.draw_section_banner("2. Журнал роботи генератора (робочі цикли за період)", fill_rgb=(30, 58, 138))

        # Map daily transfers & receipts to runs (same logic as Excel Sheet 2)
        tr_by_day: dict[str, float] = {}
        for tr in transfers:
            dkey = fmt_date(tr.created_at)
            tr_by_day[dkey] = round(tr_by_day.get(dkey, 0.0) + float(tr.liters or 0.0), 2)
        rec_by_day: dict[str, float] = {}
        for rc in receipts:
            dkey = fmt_date(rc.created_at)
            rec_by_day[dkey] = round(rec_by_day.get(dkey, 0.0) + float(rc.liters or 0.0), 2)

        used_days: set[str] = set()
        run_rows: List[List[str]] = []
        sum_dur_sec = 0
        sum_cons = 0.0
        sum_tr_day = 0.0
        sum_rec_day = 0.0

        for idx, r in enumerate(runs, start=1):
            dkey = fmt_date(r.start_time)
            dur_sec = (
                int(r.duration_seconds)
                if r.duration_seconds is not None
                else (max(0, int((r.end_time - r.start_time).total_seconds())) if (r.start_time and r.end_time) else int(round(float(r.duration_hours or 0) * 3600)))
            )
            sum_dur_sec += dur_sec
            cons_val = float(r.calculated_consumption_l or 0.0)
            sum_cons += cons_val

            day_tr = 0.0
            day_rec = 0.0
            if dkey not in used_days:
                used_days.add(dkey)
                day_tr = tr_by_day.get(dkey, 0.0)
                day_rec = rec_by_day.get(dkey, 0.0)
                sum_tr_day += day_tr
                sum_rec_day += day_rec

            tr_rec_str = "—"
            if day_tr > 0 and day_rec > 0:
                tr_rec_str = f"+{_fmt_num(day_tr, 1)} / +{_fmt_num(day_rec, 1)}"
            elif day_tr > 0:
                tr_rec_str = f"Бак +{_fmt_num(day_tr, 1)}"
            elif day_rec > 0:
                tr_rec_str = f"Скл +{_fmt_num(day_rec, 1)}"

            u_name = r.user.full_name if r.user else (r.user.login if r.user else "—")
            hrs_str = f"{_fmt_num(r.start_hours, 1)} → {_fmt_num(r.end_hours, 1)}" if r.end_hours is not None else f"{_fmt_num(r.start_hours, 1)} → ..."
            tank_str = f"{_fmt_num(r.start_fuel_level_l, 1)} → {_fmt_num(r.end_fuel_level_l, 1)}"
            time_str = f"{fmt_time(r.start_time)[:5]}–{fmt_time(r.end_time)[:5] if r.end_time else '...'}"

            run_rows.append([
                str(idx),
                dkey,
                time_str,
                f"{fmt_duration(dur_sec, None)} ({fmt_hours_human(dur_sec / 3600.0)})",
                hrs_str,
                tank_str,
                _fmt_num(cons_val, 2),
                tr_rec_str,
                u_name,
                _clean_note(r.note),
            ])

        # Include non-run days that had fuel transfers or receipts so RAZOM matches Section 3
        extra_days = sorted(
            (set(tr_by_day.keys()) | set(rec_by_day.keys())) - used_days,
            key=lambda ds: datetime.datetime.strptime(ds, "%d.%m.%Y").date(),
        )
        for dkey in extra_days:
            day_tr = tr_by_day.get(dkey, 0.0)
            day_rec = rec_by_day.get(dkey, 0.0)
            if day_tr <= 0 and day_rec <= 0:
                continue
            sum_tr_day += day_tr
            sum_rec_day += day_rec
            if day_tr > 0 and day_rec > 0:
                tr_rec_str = f"+{_fmt_num(day_tr, 1)} / +{_fmt_num(day_rec, 1)}"
            elif day_tr > 0:
                tr_rec_str = f"Бак +{_fmt_num(day_tr, 1)}"
            else:
                tr_rec_str = f"Скл +{_fmt_num(day_rec, 1)}"
            run_rows.append([
                str(len(run_rows) + 1),
                dkey,
                "—",
                "—",
                "—",
                "—",
                "0.00",
                tr_rec_str,
                "Склад ПММ",
                "Рух палива без пуску генератора",
            ])

        pdf.draw_table(
            headers=["№", "Дата", "Старт–Стоп", "Тривалість", "Мотогодини", "Бак (л)", "Витрата (л)", "Запр. / Склад", "Оператор", "Примітки"],
            widths=[9, 19, 22, 31, 27, 25, 19, 24, 33, 64],
            aligns=["C", "C", "C", "C", "C", "C", "R", "C", "L", "L"],
            rows=run_rows,
            total_row=[
                "", "РАЗОМ", f"{len(runs)} ц.", f"{fmt_duration(sum_dur_sec, None)} ({fmt_hours_human(sum_dur_sec / 3600.0)})",
                "—", "—", _fmt_num(sum_cons, 2), f"{_fmt_num(sum_tr_day, 1)} / {_fmt_num(sum_rec_day, 1)}", "", ""
            ] if run_rows else None,
            empty_message="За обраний період робочих циклів генератора не зафіксовано.",
            font_size=7.0,
        )

        # ── Section 3: Fuel Movement (Receipts, Transfers, Current Stocks) ──
        pdf.draw_section_banner("3. Рух палива (оприбуткування, заправки в бак та залишки складів ПММ)", fill_rgb=(15, 118, 110))

        # 3.1 Receipts
        pdf.set_font(font_family, "B", 8.5)
        pdf.cell(273, 5.5, pdf.t("3.1 Оприбуткування палива на склад ПММ (чеки / накладні)"), new_x="LMARGIN", new_y="NEXT")
        rec_rows: List[List[str]] = []
        tot_rec_l = 0.0
        tot_rec_cost = 0.0
        for idx, rc in enumerate(receipts, start=1):
            liters = float(rc.liters or 0.0)
            cost = float(rc.cost_total or 0.0)
            ppl = round(cost / liters, 2) if liters > 0 else 0.0
            tot_rec_l += liters
            tot_rec_cost += cost
            u_name = rc.user.full_name if rc.user else (rc.user.login if rc.user else "—")
            prov = str(getattr(rc, "fuel_provider", "wog") or "wog").upper()
            rec_rows.append([
                str(idx),
                fmt_dt(rc.created_at),
                str(rc.receipt_number or "—"),
                prov,
                str(rc.driver_name or "—"),
                str(rc.fuel_type or "—"),
                _fmt_num(liters, 1),
                _fmt_num(cost, 2),
                _fmt_num(ppl, 2),
                u_name,
                _clean_note(rc.comment),
            ])
        avg_rec_ppl = round(tot_rec_cost / tot_rec_l, 2) if tot_rec_l > 0 else 0.0
        pdf.draw_table(
            headers=["№", "Дата / Час", "Чек №", "АЗС", "Водій", "Тип", "Об'єм (л)", "Сума (грн)", "Ціна/л", "Прийняв", "Коментар"],
            widths=[8, 30, 18, 13, 24, 14, 17, 21, 16, 32, 80],
            aligns=["C", "C", "C", "C", "L", "C", "R", "R", "R", "L", "L"],
            rows=rec_rows,
            total_row=["", "РАЗОМ", "", "", "", "", _fmt_num(tot_rec_l, 1), _fmt_num(tot_rec_cost, 2), _fmt_num(avg_rec_ppl, 2), "", ""] if rec_rows else None,
            empty_message="За обраний період надходжень палива на склад не зафіксовано.",
            font_size=7.0,
            header_fill=(15, 118, 110),
        )
        pdf.ln(2.5)

        # 3.2 Transfers
        pdf.set_font(font_family, "B", 8.5)
        pdf.cell(273, 5.5, pdf.t("3.2 Заправки зі складу ПММ у бак генератора"), new_x="LMARGIN", new_y="NEXT")
        tr_rows: List[List[str]] = []
        tot_tr_l = 0.0
        for idx, tr in enumerate(transfers, start=1):
            liters = float(tr.liters or 0.0)
            tot_tr_l += liters
            st_name = tr.stock.name if tr.stock else "—"
            g_name = tr.generator.name if tr.generator else "—"
            u_name = tr.user.full_name if tr.user else (tr.user.login if tr.user else "—")
            tr_rows.append([
                str(idx),
                fmt_dt(tr.created_at),
                st_name,
                g_name,
                _fmt_num(liters, 1),
                f"{_fmt_num(tr.source_balance_before, 1)} → {_fmt_num(tr.source_balance_after, 1)}",
                f"{_fmt_num(tr.tank_balance_before, 1)} → {_fmt_num(tr.tank_balance_after, 1)}",
                u_name,
                _clean_note(tr.comment),
            ])
        pdf.draw_table(
            headers=["№", "Дата / Час", "Зі складу", "Генератор", "Запр. (л)", "Склад (до→після)", "Бак (до→після)", "Оператор", "Коментар"],
            widths=[9, 32, 38, 28, 19, 34, 34, 34, 45],
            aligns=["C", "C", "L", "L", "R", "C", "C", "L", "L"],
            rows=tr_rows,
            total_row=["", "РАЗОМ", "", "", _fmt_num(tot_tr_l, 1), "", "", "", ""] if tr_rows else None,
            empty_message="За обраний період заправок у бак не зафіксовано.",
            font_size=7.0,
            header_fill=(15, 118, 110),
        )
        pdf.ln(2.5)

        # 3.3 Current Stocks
        pdf.set_font(font_family, "B", 8.5)
        pdf.cell(273, 5.5, pdf.t("3.3 Поточні залишки на складах ПММ"), new_x="LMARGIN", new_y="NEXT")
        st_rows: List[List[str]] = []
        tot_st_l = 0.0
        for idx, st in enumerate(stocks_list, start=1):
            bal = float(st.current_balance_l or 0.0)
            tot_st_l += bal
            st_rows.append([
                str(idx),
                str(st.name),
                st.facility.name if st.facility else "—",
                str(st.fuel_type or "—"),
                _fmt_num(bal, 2),
                fmt_dt(st.updated_at),
            ])
        pdf.draw_table(
            headers=["№", "Назва складу ПММ", "Об'єкт", "Тип палива", "Залишок (л)", "Останнє оновлення"],
            widths=[10, 82, 65, 28, 34, 54],
            aligns=["C", "L", "L", "C", "R", "C"],
            rows=st_rows,
            total_row=["", "РАЗОМ НА СКЛАДАХ", "", "", _fmt_num(tot_st_l, 2), ""] if st_rows else None,
            empty_message="Активних складів ПММ не знайдено.",
            font_size=7.4,
            header_fill=(15, 118, 110),
        )

        # ── Section 4: Maintenance ──
        pdf.draw_section_banner("4. Журнал технічного обслуговування (ТО)", fill_rgb=(30, 58, 138))
        m_rows: List[List[str]] = []
        tot_m_cost = 0.0
        for idx, m in enumerate(maint_records, start=1):
            cost = float(m.cost or 0.0)
            tot_m_cost += cost
            g_name = m.generator.name if m.generator else "—"
            u_name = m.user.full_name if m.user else (m.user.login if m.user else "—")
            m_type = "Регламентне ТО" if m.maintenance_type == "SCHEDULED" else "Проміжне ТО"
            m_rows.append([
                str(idx),
                fmt_dt(m.created_at),
                g_name,
                m_type,
                _fmt_num(m.operating_hours, 1),
                _clean_note(m.work_description),
                _clean_note(m.consumables_used),
                _fmt_num(cost, 2),
                u_name,
            ])
        pdf.draw_table(
            headers=["№", "Дата / Час", "Генератор", "Тип ТО", "Мотогод", "Опис виконаних робіт", "Матеріали", "Вартість (грн)", "Виконавець"],
            widths=[9, 30, 26, 28, 18, 66, 38, 24, 34],
            aligns=["C", "C", "L", "C", "R", "L", "L", "R", "L"],
            rows=m_rows,
            total_row=["", "РАЗОМ", "", "", "", "", "", _fmt_num(tot_m_cost, 2), ""] if m_rows else None,
            empty_message="За обраний період робіт технічного обслуговування не зафіксовано.",
            font_size=7.2,
        )

        # ── Section 5: Faults ──
        pdf.draw_section_banner("5. Журнал несправностей та інцидентів", fill_rgb=(180, 83, 9))
        f_rows: List[List[str]] = []
        for idx, fl in enumerate(faults, start=1):
            g_name = fl.generator.name if fl.generator else "—"
            u_name = fl.user.full_name if fl.user else (fl.user.login if fl.user else "—")
            raw_imp = getattr(fl, "operational_impact", fl.priority)
            f_rows.append([
                str(idx),
                fmt_dt(fl.created_at),
                g_name,
                FAULT_STATUS_UA.get(str(fl.status).upper(), str(fl.status)),
                FAULT_PRIORITY_UA.get(str(raw_imp).upper(), str(raw_imp)),
                _clean_note(fl.description),
                _clean_note(getattr(fl, "resolution_actions", None) or fl.resolution_notes),
                u_name,
                fmt_dt(fl.resolved_at) if fl.resolved_at else "Не усунено",
            ])
        pdf.draw_table(
            headers=["№", "Дата / Час", "Генератор", "Статус", "Вплив", "Опис несправності", "Дії з усунення", "Зафіксував", "Вирішено"],
            widths=[9, 29, 25, 22, 20, 56, 52, 31, 29],
            aligns=["C", "C", "L", "C", "C", "L", "L", "L", "C"],
            rows=f_rows,
            empty_message="За обраний період несправностей та інцидентів не зафіксовано.",
            font_size=7.1,
            header_fill=(180, 83, 9),
        )

        # ── Section 6: Measurements & Inventory Acts ──
        pdf.draw_section_banner("6. Контрольні заміри витрат палива та акти інвентаризації ПММ", fill_rgb=(15, 118, 110))
        ms_rows: List[List[str]] = []
        for idx, fm in enumerate(measurements, start=1):
            comm_text = "—"
            if fm.commission_members_json:
                try:
                    cm_arr = json.loads(fm.commission_members_json)
                    comm_text = ", ".join(f"{c.get('name', '-')} ({c.get('role', '-')})" for c in cm_arr)
                except Exception:
                    comm_text = "—"
            approved_by_name = (fm.approved_by.full_name or fm.approved_by.login) if fm.approved_by else "Суперадмін"
            ms_rows.append([
                str(idx),
                fmt_dt(fm.approved_at),
                str(fm.statement_number or f"ІНВ-{fm.id:03d}"),
                str(fm.generator.name if fm.generator else gen_label),
                _fmt_num(fm.total_fuel_consumed_l, 2),
                _fmt_num(fm.total_hours_elapsed, 2),
                f"{_fmt_num(fm.old_nominal_consumption_l_per_h, 3)} → {_fmt_num(fm.calculated_consumption_l_per_h, 3)}",
                _clean_note(comm_text),
                str(approved_by_name),
            ])
        pdf.draw_table(
            headers=["№", "Дата погодження", "Номер відомості", "Генератор", "Спалено (л)", "Годин", "Норма (було→стало)", "Склад комісії", "Погодив"],
            widths=[9, 32, 30, 24, 19, 17, 30, 78, 34],
            aligns=["C", "C", "C", "L", "R", "R", "C", "L", "L"],
            rows=ms_rows,
            empty_message="За обраний період погоджених актів контрольного заміру / інвентаризації немає.",
            font_size=7.1,
            header_fill=(15, 118, 110),
        )

        # Signature line + Electronic Seal at bottom
        if pdf.get_y() > 148:
            pdf.add_page()
        pdf.ln(5)
        pdf.set_font(font_family, "", 8.5)
        pdf.cell(135, 6, pdf.t("Відповідальна особа: _____________________________ / ___________________ /"), border=0, align="L")
        pdf.cell(138, 6, pdf.t(f"Дата підпису: «____» _______________ {now_facility().year} р."), border=0, align="R", new_x="LMARGIN", new_y="NEXT")

        draw_electronic_seal_box(
            pdf=pdf,
            font_family=font_family,
            has_utf8=has_utf8,
            report_uid=report_uid,
            generated_str=generated_str,
            issued_by=issued_by,
            verify_url=verify_url,
        )

        return bytes(pdf.output())

    from backend.app.models.issued_report import IssuedReport
    last_collision: Optional[Exception] = None
    for _attempt in range(3):
        report_uid = generate_report_uid("SD")
        exists = (await db.execute(select(IssuedReport.id).where(IssuedReport.report_uid == report_uid))).scalar_one_or_none()
        if exists is not None:
            continue
        verify_url = build_verify_url(report_uid)
        raw_pdf_bytes = await asyncio.to_thread(_build_pdf_bytes, report_uid, verify_url)
        try:
            return await sign_and_register_pdf(
                db=db,
                raw_pdf_bytes=raw_pdf_bytes,
                report_uid=report_uid,
                report_type=report_type,
                title="Експлуатаційний звіт роботи генераторів",
                period_label=period_str,
                issued_by=issued_by,
                facility_id=eff_facility_id,
                facility_name=facility.name if facility else "Усі об'єкти",
                generator_id=generator.id if generator else None,
                generator_name=generator.name if generator else None,
                summary_data=summary_data,
            )
        except ReportUidCollisionError as exc:
            last_collision = exc
            continue
    raise RuntimeError("Не вдалося згенерувати унікальний код звіту") from last_collision


async def generate_pdf_report(
    db: AsyncSession,
    generator_id: Optional[int] = None,
    facility_id: Optional[int] = None,
    start_date: Optional[datetime.datetime] = None,
    end_date: Optional[datetime.datetime] = None,
    issued_by: str = "Система SD-GEN016",
    report_type: str = "OPERATIONAL_PDF",
) -> bytes:
    """Backward-compatible wrapper returning signed PDF bytes directly."""
    signed = await generate_signed_pdf_report(
        db=db,
        generator_id=generator_id,
        facility_id=facility_id,
        start_date=start_date,
        end_date=end_date,
        issued_by=issued_by,
        report_type=report_type,
    )
    return signed.pdf_bytes
