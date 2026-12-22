# -*- coding: utf-8 -*-
"""
Telegram Bot Operational Reports & Signed PAdES PDF Delivery (`reports:view`, `reports:export`).
"""

from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.timezone import now_facility, now_utc
from backend.app.models.user import User
from backend.app.services.pdf_report_service import generate_signed_pdf_report
from backend.app.services.report_service import generate_operational_report
from backend.app.services.telegram.client import (
    _esc_html,
    _is_admin_or_super,
    _smart_open_app_url,
    _user_has_permission,
    report_telegram_error,
    send_telegram_document,
)

_PERIOD_LABELS = {
    1: "за сьогодні (24 год)",
    7: "за останні 7 днів",
    30: "за останні 30 днів",
}


def _can_view_reports(user: Optional[User]) -> bool:
    return bool(user and (_is_admin_or_super(user) or _user_has_permission(user, "reports:view")))


def _can_export_reports(user: Optional[User]) -> bool:
    return bool(user and (_is_admin_or_super(user) or _user_has_permission(user, "reports:export")))


def _render_reports_menu_payload(user: User) -> Tuple[str, Dict[str, Any]]:
    if not _can_view_reports(user):
        return (
            "🔒 У вашої ролі немає прав на перегляд звітів.",
            {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]},
        )
    if not _is_admin_or_super(user) and user.facility_id is None:
        return (
            "⏳ Об'єкт ще не призначено адміністратором.",
            {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]},
        )

    fac_label = user.facility.name if getattr(user, "facility", None) else "Усі об'єкти мережі"
    text = (
        f"📈 <b>Оперативні звіти та PDF (PAdES)</b>\n"
        f"🏢 Область: <b>{_esc_html(fac_label)}</b>\n\n"
        "Оберіть період для миттєвого зведення або завантаження підписаного PDF-звіту:"
    )
    rows: List[List[Dict[str, Any]]] = [
        [
            {"text": "📅 Сьогодні", "callback_data": "rep_sum:1"},
            {"text": "📆 7 днів", "callback_data": "rep_sum:7"},
            {"text": "🗓️ 30 днів", "callback_data": "rep_sum:30"},
        ],
    ]
    if _can_export_reports(user):
        rows.append([
            {"text": "📄 PDF (7 днів · PAdES)", "callback_data": "rep_pdf:7"},
            {"text": "📄 PDF (30 днів · PAdES)", "callback_data": "rep_pdf:30"},
        ])
    rows.append([
        {"text": "🏠 Меню", "callback_data": "menu"},
        {"text": "⚡ Відкрити", "url": _smart_open_app_url()},
    ])
    return text, {"inline_keyboard": rows}


async def _render_report_summary_payload(db: AsyncSession, user: User, days: int) -> Tuple[str, Dict[str, Any]]:
    if not _can_view_reports(user):
        return (
            "🔒 Недостатньо прав на перегляд звітів.",
            {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]},
        )
    if not _is_admin_or_super(user) and user.facility_id is None:
        return (
            "🔒 До вашого профілю не прив'язано жодного об'єкта.",
            {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]},
        )
    days = days if days in (1, 7, 30) else 7
    end_dt = now_utc(naive=True)
    start_dt = end_dt - datetime.timedelta(days=days)
    fac_scope = None if _is_admin_or_super(user) else user.facility_id

    rep = await generate_operational_report(
        db=db,
        facility_id=fac_scope,
        start_date=start_dt,
        end_date=end_dt,
    )

    period_lbl = _PERIOD_LABELS.get(days, f"за {days} дн.")
    lines = [
        f"📈 <b>Зведення {period_lbl}</b>",
        f"🏢 {_esc_html(rep.facility_name)} · {_esc_html(rep.start_date_human)} — {_esc_html(rep.end_date_human)}\n",
        f"• Робочих змін: <b>{rep.total_runs_count}</b> ({_esc_html(rep.total_operating_hours_human)})",
        f"• Витрата палива: <b>{rep.total_calculated_consumption_l:.1f} л</b> (середня: {rep.avg_consumption_l_per_hour:.2f} л/год)",
        f"• Заправлено в бак: <b>{rep.total_fuel_transferred_to_tank_l:.1f} л</b> · Надійшло: <b>{rep.total_fuel_received_l:.1f} л</b>",
        f"• Економіка: <b>{rep.operating_total_cost_uah:,.0f} ₴</b> · Собівартість: <b>{rep.cost_per_operating_hour_uah:.1f} ₴/год</b>",
        f"• ТО: <b>{rep.total_maintenance_count}</b> ({rep.total_maintenance_cost_uah:,.0f} ₴) · Поломок: <b>{rep.total_faults_count}</b> (відкр.: {rep.open_faults_count})",
    ]

    if rep.runs:
        lines.append("\n🕒 <b>Останні завершені зміни:</b>")
        for r in rep.runs[:5]:
            lines.append(
                f"• {_esc_html(r.start_time)} — <b>{_esc_html(r.duration_human)}</b> · {r.calculated_consumption_l:.1f} л ({_esc_html(r.operator_name)})"
            )

    lines.append(f"\n<i>🕒 Сформовано: {now_facility().strftime('%H:%M:%S')}</i>")

    rows: List[List[Dict[str, Any]]] = []
    if _can_export_reports(user):
        rows.append([{"text": f"📄 Надіслати підписаний PDF ({days} дн.)", "callback_data": f"rep_pdf:{days}"}])
    rows.append([
        {"text": "📅 1 дн.", "callback_data": "rep_sum:1"},
        {"text": "📆 7 дн.", "callback_data": "rep_sum:7"},
        {"text": "🗓️ 30 дн.", "callback_data": "rep_sum:30"},
    ])
    rows.append([
        {"text": "🏠 Меню", "callback_data": "menu"},
        {"text": "⚡ Відкрити", "url": _smart_open_app_url()},
    ])
    return "\n".join(lines), {"inline_keyboard": rows}


async def _send_signed_pdf_report_to_chat(
    db: AsyncSession,
    user: User,
    chat_id: int,
    days: int,
) -> Tuple[bool, str]:
    """Генерує підписаний PDF (PAdES + QR) і надсилає його документом у Telegram."""
    if not _can_export_reports(user):
        return False, "🔒 У вашої ролі немає права експорту PDF-звітів (`reports:export`)."
    if not _is_admin_or_super(user) and user.facility_id is None:
        return False, "🔒 До вашого профілю не прив'язано жодного об'єкта."

    days = days if days in (1, 7, 30) else 7
    end_dt = now_utc(naive=True)
    start_dt = end_dt - datetime.timedelta(days=days)
    fac_scope = None if _is_admin_or_super(user) else user.facility_id

    try:
        signed = await generate_signed_pdf_report(
            db=db,
            facility_id=fac_scope,
            start_date=start_dt,
            end_date=end_dt,
            issued_by=f"{user.full_name} (Telegram)",
        )
        date_tag = now_facility().strftime("%Y-%m-%d")
        filename = f"SD-GEN016_report_{days}d_{date_tag}.pdf"
        short_hash = (signed.sha256_hash or "")[:16]
        seal_txt = "🛡️ Електронна печатка PAdES" if signed.signed_pades else "📄 PDF-звіт"
        caption = (
            f"{seal_txt} · <b>{_PERIOD_LABELS.get(days, f'{days} дн.')}</b>\n"
            f"• Код документа: <code>{_esc_html(signed.report_uid)}</code>\n"
            f"• SHA-256: <code>{_esc_html(short_hash)}…</code>"
        )
        kb_rows: List[List[Dict[str, Any]]] = []
        if signed.verify_url:
            kb_rows.append([{"text": "🔍 Перевірити автентичність PDF", "url": signed.verify_url}])
        kb_rows.append([{"text": "📈 Інші звіти", "callback_data": "reports_menu"}, {"text": "🏠 Меню", "callback_data": "menu"}])

        ok = await send_telegram_document(
            chat_id=chat_id,
            filename=filename,
            file_bytes=signed.pdf_bytes,
            caption=caption,
            reply_markup={"inline_keyboard": kb_rows},
        )
        if not ok:
            return False, "⚠️ Не вдалося доставити PDF-файл у Telegram. Спробуйте завантажити у веб-інтерфейсі."
        return True, f"✅ Підписаний PDF-звіт <code>{_esc_html(signed.report_uid)}</code> надіслано в чат!"
    except Exception as exc:
        report_telegram_error(exc, action="pdf_report", user=user, extra={"days": days})
        return False, f"⚠️ Помилка формування PDF: {_esc_html(str(exc))}"
