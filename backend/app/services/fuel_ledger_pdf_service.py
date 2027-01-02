"""A4 Landscape Fuel Receipts Cash-Book Ledger PDF generator (`Журнал приходів палива`)."""

from __future__ import annotations

import asyncio
import datetime
import io
import logging
import math
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException, status
from fpdf import FPDF
from PIL import Image, ImageOps
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.config import settings
from backend.app.core.timezone import now_facility, to_facility_time as to_facility
from backend.app.models.facility import Facility
from backend.app.models.fuel import FuelReceipt, FuelStock
from backend.app.models.issued_report import IssuedReport
from backend.app.services.measurement_service import _pdf_safe_text, _resolve_cyrillic_font_pair
from backend.app.services.pdf_report_service import draw_electronic_seal_box
from backend.app.services.pdf_signing_service import (
    ReportUidCollisionError,
    SignedReportResult,
    build_verify_url,
    generate_report_uid,
    sign_and_register_pdf,
)
from backend.app.services.receipt_photo_service import (
    ALLOWED_RECEIPT_FORMATS,
    MAX_RECEIPT_PHOTO_PIXELS,
    resolve_receipt_photo_path,
)
from backend.app.services.report_service import validate_report_date_range

logger = logging.getLogger("fuel_ledger_pdf")

MAX_LEDGER_RECEIPTS = 100
_REGISTER_FIRST_PAGE_START_Y = 46.0
_REGISTER_CONT_PAGE_START_Y = 18.0
_REGISTER_HEADER_H = 6.5
_REGISTER_ROW_H = 5.8
_REGISTER_MAX_Y = 186.0

SLATE_NAVY = (30, 41, 59)       # #1e293b
ACCENT_BLUE = (2, 132, 199)     # #0284c7
BG_LIGHT = (248, 250, 252)      # #f8fafc
BORDER_GRAY = (203, 213, 225)   # #cbd5e1
TEXT_DARK = (15, 23, 42)        # #0f172a
TEXT_MUTED = (100, 116, 139)    # #64748b

_PROVIDER_LABELS = {
    "wog": "WOG",
    "okko": "OKKO",
    "upg": "UPG",
    "socar": "SOCAR",
    "brsm": "БРСМ-Нафта",
    "klo": "KLO",
    "ukrnafta": "Укрнафта",
    "other": "Інший",
}


class _FuelLedgerPDF(FPDF):
    def __init__(
        self,
        title_text: str,
        facility_label: str,
        period_str: str,
        generated_str: str,
        font_family: str,
        has_utf8: bool,
    ):
        super().__init__(orientation="L", unit="mm", format="A4")
        self.title_text = title_text
        self.facility_label = facility_label
        self.period_str = period_str
        self.generated_str = generated_str
        self.font_family_name = font_family
        self.has_utf8 = has_utf8
        self.set_margins(10, 18, 10)
        self.set_auto_page_break(auto=False)
        self.alias_nb_pages()
        self.page_subtotal_text = ""

    def t(self, text: Any) -> str:
        return _pdf_safe_text(text if text not in (None, "") else "—", self.has_utf8)

    def header(self) -> None:
        self.set_fill_color(*SLATE_NAVY)
        self.rect(0, 0, 297, 13, style="F")
        self.set_text_color(255, 255, 255)
        self.set_xy(10, 3.2)
        self.set_font(self.font_family_name, "B", 10)
        self.cell(125, 6.5, self.t(self.title_text), align="L")
        self.set_font(self.font_family_name, "", 8.2)
        right = f"{self.facility_label}  •  {self.period_str}  •  Стор. {self.page_no()} / {{nb}}"
        self.cell(152, 6.5, self.t(right), align="R")
        self.set_text_color(*TEXT_DARK)
        self.set_y(17)

    def footer(self) -> None:
        self.set_draw_color(*BORDER_GRAY)
        self.set_line_width(0.25)
        self.line(10, 198, 287, 198)
        self.set_xy(10, 199.2)
        self.set_font(self.font_family_name, "", 7.8)
        self.set_text_color(*TEXT_MUTED)
        left = self.page_subtotal_text or f"Згенеровано: {self.generated_str}"
        self.cell(190, 5.5, self.t(left), align="L")
        self.cell(87, 5.5, self.t(f"SD-GEN016  •  {self.generated_str}"), align="R")
        self.set_text_color(*TEXT_DARK)


def _safe_dec(val: Any) -> Decimal:
    if val is None:
        return Decimal("0")
    try:
        d = Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal("0")
    return d if d.is_finite() else Decimal("0")


def _fmt_money(val: Any) -> str:
    d = float(_safe_dec(val))
    if not math.isfinite(d):
        d = 0.0
    return f"{d:,.2f}".replace(",", " ") + " ₴"


def _fmt_liters(val: Any) -> str:
    d = float(_safe_dec(val))
    if not math.isfinite(d):
        d = 0.0
    return f"{d:,.2f}".replace(",", " ") + " л"


def _estimate_register_page_count(receipt_count: int) -> int:
    """Compute exact number of summary register pages so card page references stay accurate."""
    if receipt_count <= 0:
        return 1
    first_cap = int((_REGISTER_MAX_Y - (_REGISTER_FIRST_PAGE_START_Y + _REGISTER_HEADER_H)) // _REGISTER_ROW_H) + 1
    cont_cap = int((_REGISTER_MAX_Y - (_REGISTER_CONT_PAGE_START_Y + _REGISTER_HEADER_H)) // _REGISTER_ROW_H) + 1
    if receipt_count <= first_cap:
        return 1
    rem = receipt_count - first_cap
    return 1 + math.ceil(rem / max(cont_cap, 1))


def _load_receipt_image_jpeg(
    photo_path: Optional[str],
    grayscale: bool = False,
    max_side: int = 1100,
) -> Optional[Tuple[bytes, int, int]]:
    """
    Safely load, validate, EXIF-orient (and strip metadata), resize, and JPEG-compress a receipt image.
    Restricts reads strictly to UPLOAD_DIR/receipts and rejects symlinks, invalid formats, and pixel bombs.
    """
    if not photo_path:
        return None
    rel = str(photo_path).strip().lstrip("/\\")
    if rel.startswith("uploads/"):
        rel = rel[len("uploads/"):]

    # Reject symlinks before resolving
    try:
        raw_candidate = Path(settings.UPLOAD_DIR) / rel
        if raw_candidate.is_symlink():
            logger.warning("Refusing symlink receipt photo path: %s", rel)
            return None
    except OSError:
        return None

    candidate = resolve_receipt_photo_path(rel)
    if candidate is None:
        return None

    try:
        with Image.open(candidate) as img:
            fmt = (img.format or "").upper()
            if fmt not in ALLOWED_RECEIPT_FORMATS:
                logger.warning("Skipping unsupported receipt image format %s (%s)", fmt, rel)
                return None
            width, height = img.size
            if width <= 0 or height <= 0 or (width * height) > MAX_RECEIPT_PHOTO_PIXELS:
                logger.warning("Skipping oversized receipt image %sx%s (%s)", width, height, rel)
                return None
            img = ImageOps.exif_transpose(img)
            if grayscale:
                # Slight autocontrast keeps thermal receipt text crisp for B/W printing
                img = ImageOps.autocontrast(img.convert("L"), cutoff=1)
            elif img.mode == "RGBA":
                bg = Image.new("RGB", img.size, (255, 255, 255))
                bg.paste(img, mask=img.split()[3])
                img = bg
            elif img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            # Re-encoding without exif= automatically strips GPS/camera EXIF metadata
            img.save(buf, format="JPEG", quality=72, optimize=True)
            return buf.getvalue(), img.width, img.height
    except (Image.DecompressionBombError, OSError, ValueError) as exc:
        logger.warning("Failed to embed receipt image %s: %s", rel, exc)
        return None


def _draw_receipt_card(
    pdf: _FuelLedgerPDF,
    x: float,
    y: float,
    w: float,
    h: float,
    idx: int,
    receipt: FuelReceipt,
    img_data: Optional[Tuple[bytes, int, int]],
    font_family: str,
) -> None:
    """Draw a single receipt card (photo on left, structured table on right)."""
    pdf.set_fill_color(255, 255, 255)
    pdf.set_draw_color(*BORDER_GRAY)
    pdf.set_line_width(0.3)
    pdf.rect(x, y, w, h, style="DF")

    hdr_h = 8.5
    pdf.set_fill_color(*BG_LIGHT)
    pdf.rect(x, y, w, hdr_h, style="F")
    pdf.set_draw_color(*ACCENT_BLUE)
    pdf.set_line_width(0.6)
    pdf.line(x, y + hdr_h, x + w, y + hdr_h)

    dt_local = to_facility(receipt.created_at) if receipt.created_at else None
    dt_str = dt_local.strftime("%d.%m.%Y %H:%M") if dt_local else "—"
    pdf.set_xy(x + 3, y + 1.5)
    pdf.set_font(font_family, "B", 8.8)
    pdf.set_text_color(*ACCENT_BLUE)
    pdf.cell(w - 6, 5.5, pdf.t(f"#{idx}  •  {dt_str}"), align="L")
    pdf.set_text_color(*TEXT_DARK)

    pad = 3.0
    inner_y = y + hdr_h + pad
    inner_h = h - hdr_h - pad * 2
    img_w = w * 0.48
    img_x = x + pad
    info_x = img_x + img_w + pad
    info_w = w - img_w - pad * 3

    pdf.set_draw_color(*BORDER_GRAY)
    pdf.set_line_width(0.2)
    pdf.set_fill_color(*BG_LIGHT)
    pdf.rect(img_x, inner_y, img_w, inner_h, style="DF")

    if img_data is not None:
        jpeg_bytes, iw, ih = img_data
        scale = min((img_w - 2) / max(iw, 1), (inner_h - 2) / max(ih, 1))
        draw_w = iw * scale
        draw_h = ih * scale
        dx = img_x + (img_w - draw_w) / 2
        dy = inner_y + (inner_h - draw_h) / 2
        pdf.image(io.BytesIO(jpeg_bytes), x=dx, y=dy, w=draw_w, h=draw_h)
    else:
        pdf.set_xy(img_x + 2, inner_y + inner_h / 2 - 4)
        pdf.set_font(font_family, "", 8.2)
        pdf.set_text_color(*TEXT_MUTED)
        pdf.multi_cell(img_w - 4, 4.5, pdf.t("Фото чека відсутнє"), align="C")
        pdf.set_text_color(*TEXT_DARK)

    operator_name = receipt.driver_name or (
        (receipt.user.full_name or receipt.user.login) if receipt.user else "—"
    )
    prov_key = str(receipt.fuel_provider or "other").strip().lower()
    prov_label = _PROVIDER_LABELS.get(prov_key, prov_key.upper() or "—")

    rows: List[Tuple[str, str, bool]] = [
        ("Оператор", str(operator_name), False),
        ("Постачальник", prov_label, False),
        ("Паливо", str(receipt.fuel_type or "—"), False),
        ("№ чека", str(receipt.receipt_number or "—"), False),
        ("Об'єм", _fmt_liters(receipt.liters), False),
        ("Ціна за л", _fmt_money(receipt.price_per_liter), False),
        ("Сума", _fmt_money(receipt.cost_total), True),
    ]

    row_h = 8.2 if h > 100 else 6.8
    cur_y = inner_y
    label_w = info_w * 0.40
    val_w = info_w * 0.60

    for label, value, highlight in rows:
        if cur_y + row_h > y + h - pad:
            break
        pdf.set_fill_color(*((224, 242, 254) if highlight else (255, 255, 255)))
        pdf.set_draw_color(*BORDER_GRAY)
        pdf.set_line_width(0.18)
        pdf.set_xy(info_x, cur_y)
        pdf.set_font(font_family, "B" if highlight else "", 7.8)
        pdf.set_text_color(*(TEXT_DARK if highlight else TEXT_MUTED))
        pdf.cell(label_w, row_h, pdf.t(label), border=1, align="L", fill=True)
        pdf.set_font(font_family, "B" if highlight else "", 8.2 if highlight else 7.8)
        pdf.set_text_color(*(SLATE_NAVY if highlight else TEXT_DARK))
        pdf.cell(val_w, row_h, pdf.t(value[:28]), border=1, align="R", fill=True)
        cur_y += row_h

    comment_txt = (receipt.comment or "").strip()
    rem_h = (y + h - pad) - cur_y - 2
    if rem_h >= 10:
        pdf.set_xy(info_x, cur_y + 2)
        pdf.set_font(font_family, "B", 7.3)
        pdf.set_text_color(*TEXT_MUTED)
        pdf.cell(info_w, 4.2, pdf.t("Коментар:"), new_x="LMARGIN", new_y="NEXT")
        pdf.set_x(info_x)
        pdf.set_font(font_family, "", 7.5)
        pdf.set_text_color(*TEXT_DARK)
        pdf.multi_cell(info_w, 4.0, pdf.t(comment_txt[:160] if comment_txt else "—"), align="L")


def _build_ledger_pdf_bytes(
    receipts: List[FuelReceipt],
    facility_label: str,
    period_str: str,
    generated_str: str,
    issued_by: str,
    per_page: int,
    grayscale: bool,
    include_without_photo: bool,
    report_uid: str,
    verify_url: str,
) -> bytes:
    """Pure synchronous PDF builder executed inside a worker thread via asyncio.to_thread."""
    reg_path, bold_path = _resolve_cyrillic_font_pair()
    font_family = "CyrFont" if reg_path else "Helvetica"
    has_utf8 = bool(reg_path)
    pdf = _FuelLedgerPDF(
        title_text="SD-GEN016  •  ЖУРНАЛ ПРИХОДІВ ПАЛИВА",
        facility_label=facility_label,
        period_str=period_str,
        generated_str=generated_str,
        font_family=font_family,
        has_utf8=has_utf8,
    )
    if reg_path:
        pdf.add_font("CyrFont", "", reg_path)
        pdf.add_font("CyrFont", "B", bold_path or reg_path)

    total_liters = sum((_safe_dec(r.liters) for r in receipts), Decimal("0"))
    total_cost = sum((_safe_dec(r.cost_total) for r in receipts), Decimal("0"))
    avg_price = (total_cost / total_liters) if total_liters > 0 else Decimal("0")
    with_photo_count = sum(1 for r in receipts if (r.photo_path or "").strip())

    by_provider: Dict[str, Tuple[Decimal, Decimal, int]] = {}
    for r in receipts:
        key = _PROVIDER_LABELS.get(str(r.fuel_provider or "other").strip().lower(), str(r.fuel_provider or "Інший"))
        pl, pc, pn = by_provider.get(key, (Decimal("0"), Decimal("0"), 0))
        by_provider[key] = (pl + _safe_dec(r.liters), pc + _safe_dec(r.cost_total), pn + 1)

    register_pages = _estimate_register_page_count(len(receipts))

    # --- Page 1+: Summary Ledger Register ---
    pdf.add_page()
    pdf.page_subtotal_text = (
        f"Всього за період: {len(receipts)} чеків  •  {_fmt_liters(total_liters)}  •  {_fmt_money(total_cost)}"
    )

    kpi_items = [
        ("Всього приходів", f"{len(receipts)} (з фото: {with_photo_count})"),
        ("Загальний об'єм", _fmt_liters(total_liters)),
        ("Загальна сума", _fmt_money(total_cost)),
        ("Середня ціна / л", _fmt_money(avg_price)),
    ]
    kpi_w = 66.5
    for i, (lbl, val) in enumerate(kpi_items):
        kx = 10 + i * (kpi_w + 3.6)
        pdf.set_fill_color(*BG_LIGHT)
        pdf.set_draw_color(*BORDER_GRAY)
        pdf.rect(kx, 18, kpi_w, 17, style="DF")
        pdf.set_xy(kx + 3, 20.5)
        pdf.set_font(font_family, "", 7.8)
        pdf.set_text_color(*TEXT_MUTED)
        pdf.cell(kpi_w - 6, 4.5, pdf.t(lbl), align="L")
        pdf.set_xy(kx + 3, 25.5)
        pdf.set_font(font_family, "B", 11.2)
        pdf.set_text_color(*SLATE_NAVY)
        pdf.cell(kpi_w - 6, 7, pdf.t(val), align="L")

    pdf.set_xy(10, 38.5)
    pdf.set_font(font_family, "B", 8.5)
    pdf.set_text_color(*TEXT_DARK)
    if by_provider:
        prov_parts = [f"{k}: {n} шт. ({_fmt_liters(l)}, {_fmt_money(c)})" for k, (l, c, n) in by_provider.items()]
        pdf.multi_cell(277, 5, pdf.t("Постачальники: " + "  |  ".join(prov_parts)), align="L")
    else:
        empty_note = (
            "За обраний період приходів палива з фото не знайдено."
            if not include_without_photo
            else "За обраний період приходів палива не знайдено."
        )
        pdf.cell(277, 5, pdf.t(empty_note), align="L")

    reg_y = max(pdf.get_y() + 2, _REGISTER_FIRST_PAGE_START_Y)
    cols = [
        ("№", 12, "C"),
        ("Дата", 30, "C"),
        ("№ чека", 34, "L"),
        ("Постачальник", 28, "L"),
        ("Паливо", 26, "L"),
        ("Оператор", 52, "L"),
        ("Об'єм", 26, "R"),
        ("Ціна/л", 24, "R"),
        ("Сума", 28, "R"),
        ("Стор.", 17, "C"),
    ]

    def _draw_reg_header(ypos: float) -> float:
        pdf.set_fill_color(*SLATE_NAVY)
        pdf.set_text_color(255, 255, 255)
        pdf.set_font(font_family, "B", 7.6)
        cx = 10.0
        for name, cw, align in cols:
            pdf.set_xy(cx, ypos)
            pdf.cell(cw, _REGISTER_HEADER_H, pdf.t(name), border=1, align=align, fill=True)
            cx += cw
        pdf.set_text_color(*TEXT_DARK)
        return ypos + _REGISTER_HEADER_H

    cur_y = _draw_reg_header(reg_y)
    pdf.set_font(font_family, "", 7.3)
    for idx, r in enumerate(receipts, start=1):
        if cur_y > _REGISTER_MAX_Y:
            pdf.add_page()
            cur_y = _draw_reg_header(_REGISTER_CONT_PAGE_START_Y)
            pdf.set_font(font_family, "", 7.3)
        dt_s = to_facility(r.created_at).strftime("%d.%m.%Y %H:%M") if r.created_at else "—"
        prov = _PROVIDER_LABELS.get(str(r.fuel_provider or "other").strip().lower(), str(r.fuel_provider or "—"))
        op = r.driver_name or ((r.user.full_name or r.user.login) if r.user else "—")
        card_page_num = register_pages + 1 + ((idx - 1) // per_page)
        vals = [
            str(idx),
            dt_s,
            str(r.receipt_number or "—")[:18],
            prov[:14],
            str(r.fuel_type or "—")[:14],
            str(op)[:28],
            _fmt_liters(r.liters),
            _fmt_money(r.price_per_liter),
            _fmt_money(r.cost_total),
            f"ст. {card_page_num}",
        ]
        fill = (idx % 2 == 0)
        pdf.set_fill_color(*(BG_LIGHT if fill else (255, 255, 255)))
        cx = 10.0
        for (_, cw, align), val in zip(cols, vals):
            pdf.set_xy(cx, cur_y)
            pdf.cell(cw, _REGISTER_ROW_H, pdf.t(val), border=1, align=align, fill=True)
            cx += cw
        cur_y += _REGISTER_ROW_H

    # --- Receipt Card Pages ---
    for chunk_start in range(0, len(receipts), per_page):
        chunk = receipts[chunk_start: chunk_start + per_page]
        pdf.add_page()
        page_l = sum((_safe_dec(r.liters) for r in chunk), Decimal("0"))
        page_c = sum((_safe_dec(r.cost_total) for r in chunk), Decimal("0"))
        pdf.page_subtotal_text = (
            f"Проміжний підсумок сторінки: {_fmt_liters(page_l)}  •  {_fmt_money(page_c)}"
        )

        card_y = 18.0
        card_h = 175.0
        if per_page == 2:
            gap = 5.0
            card_w = (277.0 - gap) / 2.0
            for j, r in enumerate(chunk):
                img_data = _load_receipt_image_jpeg(r.photo_path, grayscale=grayscale)
                _draw_receipt_card(
                    pdf,
                    x=10.0 + j * (card_w + gap),
                    y=card_y,
                    w=card_w,
                    h=card_h,
                    idx=chunk_start + j + 1,
                    receipt=r,
                    img_data=img_data,
                    font_family=font_family,
                )
        else:
            r = chunk[0]
            img_data = _load_receipt_image_jpeg(r.photo_path, grayscale=grayscale, max_side=1400)
            _draw_receipt_card(
                pdf,
                x=10.0,
                y=card_y,
                w=277.0,
                h=card_h,
                idx=chunk_start + 1,
                receipt=r,
                img_data=img_data,
                font_family=font_family,
            )

    # --- Final Seal Page ---
    pdf.add_page()
    pdf.page_subtotal_text = (
        f"Підсумок журналу: {len(receipts)} чеків  •  {_fmt_liters(total_liters)}  •  {_fmt_money(total_cost)}"
    )
    pdf.set_xy(10, 26)
    pdf.set_font(font_family, "B", 12)
    pdf.set_text_color(*SLATE_NAVY)
    pdf.cell(277, 8, pdf.t("ПІДСУМКОВА ВІДОМІСТЬ ТА ЗАСВІДЧЕННЯ ЖУРНАЛУ"), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font(font_family, "", 9.2)
    pdf.set_text_color(*TEXT_DARK)
    pdf.ln(3)
    mode_lbl = "Ч/Б (для друку)" if grayscale else "Кольоровий"
    filter_lbl = "Усі чеки" if include_without_photo else "Лише чеки з фото"
    pdf.cell(277, 6.5, pdf.t(f"• Період: {period_str}  ({facility_label})"), new_x="LMARGIN", new_y="NEXT")
    pdf.cell(277, 6.5, pdf.t(f"• Параметри друку: {filter_lbl}  •  {per_page} чек(и) на аркуш  •  {mode_lbl}"), new_x="LMARGIN", new_y="NEXT")
    pdf.cell(277, 6.5, pdf.t(f"• Всього записів: {len(receipts)} (із фото чека: {with_photo_count})"), new_x="LMARGIN", new_y="NEXT")
    pdf.cell(277, 6.5, pdf.t(f"• Загальний об'єм: {_fmt_liters(total_liters)}  •  Загальна сума: {_fmt_money(total_cost)}"), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(10)
    pdf.set_font(font_family, "", 8.8)
    pdf.cell(140, 6, pdf.t("Відповідальна особа: _____________________________ / ___________________ /"), align="L")
    pdf.cell(137, 6, pdf.t(f"Дата підпису: «____» _______________ {now_facility().year} р."), align="R", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(6)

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


async def generate_fuel_receipt_ledger_pdf(
    db: AsyncSession,
    facility_id: Optional[int],
    start_date: Optional[datetime.datetime],
    end_date: Optional[datetime.datetime],
    issued_by: str,
    per_page: int = 2,
    grayscale: bool = False,
    include_without_photo: bool = True,
) -> SignedReportResult:
    """Generate a signed A4 Landscape cash-book ledger PDF of fuel receipts with photos."""
    validate_report_date_range(start_date, end_date)
    if per_page not in (1, 2):
        raise ValueError("Параметр per_page може бути лише 1 або 2.")

    facility_obj: Optional[Facility] = None
    if facility_id is not None:
        facility_obj = await db.get(Facility, facility_id)
        if facility_obj is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Об'єкт не знайдено.",
            )

    stmt = (
        select(FuelReceipt)
        .options(selectinload(FuelReceipt.user), selectinload(FuelReceipt.stock))
        .order_by(FuelReceipt.created_at.asc(), FuelReceipt.id.asc())
    )
    if facility_id is not None:
        stmt = stmt.outerjoin(FuelStock, FuelReceipt.stock_id == FuelStock.id).where(
            or_(
                FuelReceipt.facility_id == facility_id,
                FuelStock.facility_id == facility_id,
                and_(facility_id == 1, FuelReceipt.facility_id.is_(None), FuelStock.facility_id.is_(None)),
            )
        )
    if start_date is not None:
        stmt = stmt.where(FuelReceipt.created_at >= start_date)
    if end_date is not None:
        stmt = stmt.where(FuelReceipt.created_at <= end_date)
    if not include_without_photo:
        stmt = stmt.where(FuelReceipt.photo_path.isnot(None), FuelReceipt.photo_path != "")

    res = await db.execute(stmt.limit(MAX_LEDGER_RECEIPTS + 1))
    receipts: List[FuelReceipt] = list(res.scalars().all())
    if len(receipts) > MAX_LEDGER_RECEIPTS:
        raise ValueError(
            f"Занадто багато чеків за обраний період (> {MAX_LEDGER_RECEIPTS}). "
            "Оберіть коротший період (наприклад, один місяць)."
        )

    facility_label = f"Об'єкт: {facility_obj.name}" if facility_obj else "Усі об'єкти мережі"
    facility_name_meta = facility_obj.name if facility_obj else "Усі об'єкти"

    if start_date and end_date:
        period_str = f"{to_facility(start_date).strftime('%d.%m.%Y')} — {to_facility(end_date).strftime('%d.%m.%Y')}"
    elif start_date:
        period_str = f"від {to_facility(start_date).strftime('%d.%m.%Y')}"
    elif end_date:
        period_str = f"до {to_facility(end_date).strftime('%d.%m.%Y')}"
    else:
        period_str = "Весь період"

    generated_str = now_facility().strftime("%d.%m.%Y %H:%M")

    total_liters = sum((_safe_dec(r.liters) for r in receipts), Decimal("0"))
    total_cost = sum((_safe_dec(r.cost_total) for r in receipts), Decimal("0"))
    with_photo_count = sum(1 for r in receipts if (r.photo_path or "").strip())

    summary_data: Dict[str, Any] = {
        "total_receipts": len(receipts),
        "with_photo": with_photo_count,
        "total_liters": float(total_liters),
        "total_cost_uah": float(total_cost),
        "per_page": per_page,
        "grayscale": bool(grayscale),
        "include_without_photo": bool(include_without_photo),
    }

    last_collision: Optional[Exception] = None
    for _attempt in range(3):
        report_uid = generate_report_uid("FL")
        exists = (
            await db.execute(select(IssuedReport.id).where(IssuedReport.report_uid == report_uid))
        ).scalar_one_or_none()
        if exists is not None:
            continue
        verify_url = build_verify_url(report_uid)
        raw_pdf_bytes = await asyncio.to_thread(
            _build_ledger_pdf_bytes,
            receipts,
            facility_label,
            period_str,
            generated_str,
            issued_by,
            per_page,
            bool(grayscale),
            bool(include_without_photo),
            report_uid,
            verify_url,
        )
        try:
            return await sign_and_register_pdf(
                db=db,
                raw_pdf_bytes=raw_pdf_bytes,
                report_uid=report_uid,
                report_type="FUEL_LEDGER_PDF",
                title="Журнал приходів палива з чеками (A4 Альбом)",
                period_label=period_str,
                issued_by=issued_by,
                facility_id=facility_obj.id if facility_obj else None,
                facility_name=facility_name_meta,
                generator_id=None,
                summary_data=summary_data,
            )
        except ReportUidCollisionError as exc:
            last_collision = exc
            continue

    raise RuntimeError("Не вдалося згенерувати унікальний код журналу чеків") from last_collision
