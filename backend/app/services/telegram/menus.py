# -*- coding: utf-8 -*-
"""
Telegram Bot Main Menu, Profile & Generator Start/Stop Control Menus.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.timezone import now_facility
from backend.app.models.user import User
from backend.app.services.fuel_service import compute_live_tank_levels_map
from backend.app.services.telegram.client import (
    _ROLE_LABELS_UA,
    _esc_html,
    _get_accessible_generators,
    _is_admin_or_super,
    _latest_apk_download_url,
    _smart_open_app_url,
    _user_has_permission,
)


def _build_main_menu_payload(user: Optional[User]) -> Tuple[str, Dict[str, Any]]:
    open_url = _smart_open_app_url()
    apk_url = _latest_apk_download_url()
    if not user:
        text = (
            "⚡ <b>SD-GEN016 — Service Desk Генератора</b>\n\n"
            "Ваш Telegram ще не прив'язаний до системи.\n"
            "Натисніть кнопку нижче, відкрийте систему та оберіть <b>«✈️ Увійти через Telegram»</b>."
        )
        kb = {
            "inline_keyboard": [
                [{"text": "⚡ Відкрити SD-GEN016", "url": open_url}],
                [{"text": "📲 Скачати APK", "url": apk_url}],
            ]
        }
        return text, kb

    is_admin_or_super = _is_admin_or_super(user)
    if not is_admin_or_super and user.facility_id is None:
        text = (
            f"👋 Вітаємо, <b>{_esc_html(user.full_name)}</b>!\n\n"
            "⏳ Ваш обліковий запис створено з роллю <b>Спостерігач</b>.\n"
            "Очікуйте, поки адміністратор прив'яже вас до об'єкта або до вашого робочого профілю.\n"
            "Як тільки доступ буде надано — я одразу напишу вам сюди!"
        )
        kb = {
            "inline_keyboard": [
                [{"text": "⚡ Відкрити SD-GEN016", "url": open_url}],
                [{"text": "🔄 Перевірити статус доступу", "callback_data": "menu"}],
                [{"text": "📲 Скачати APK", "url": apk_url}],
            ]
        }
        return text, kb

    fac_name = user.facility.name if getattr(user, "facility", None) else "Усі об'єкти"
    text = (
        f"⚡ <b>SD-GEN016</b> · <b>{_esc_html(user.full_name)}</b>\n"
        f"🏢 Об'єкт: <b>{_esc_html(fac_name)}</b>\n\n"
        "Оберіть розділ або дію нижче:"
    )
    rows: List[List[Dict[str, Any]]] = [
        [{"text": "⚡ Відкрити SD-GEN016", "url": open_url}],
    ]

    # Row 2: Active field operations (strictly RBAC-gated)
    can_operate = _user_has_permission(user, "generator:operate")
    can_refuel = _user_has_permission(user, "fuel:transfer")
    ops_row: List[Dict[str, Any]] = []
    if can_operate:
        ops_row.append({"text": "⚡ Старт / Стоп", "callback_data": "gen_ctrl"})
    if can_refuel:
        ops_row.append({"text": "⛽ Заправити бак", "callback_data": "refuel_menu"})
    if ops_row:
        rows.append(ops_row)

    # Row 3: Live monitoring & environment
    rows.append([
        {"text": "📊 Стан", "callback_data": "gen_status"},
        {"text": "⛽ Паливо", "callback_data": "fuel_status"},
        {"text": "🌤️ Обстановка", "callback_data": "env_status"},
    ])

    # Row 4: Faults / Maintenance & Reports
    tools_row: List[Dict[str, Any]] = [{"text": "🔧 Поломки / ТО", "callback_data": "faults_hub"}]
    if _user_has_permission(user, "reports:view") or is_admin_or_super:
        tools_row.append({"text": "📈 Звіти та PDF", "callback_data": "reports_menu"})
    elif _user_has_permission(user, "faults:create"):
        tools_row.append({"text": "⚠️ Нова поломка", "callback_data": "fault_new"})
    rows.append(tools_row)

    # Row 5: Admin Network Overview (read-only cross-facility pulse, no user approval in bot)
    if is_admin_or_super:
        rows.append([{"text": "🏢 Зведення мережі", "callback_data": "network_summary"}])

    # Row 6: Profile & APK
    rows.append([
        {"text": "👤 Мій профіль", "callback_data": "my_profile"},
        {"text": "📲 Скачати APK", "url": apk_url},
    ])
    kb = {"inline_keyboard": rows}
    return text, kb


def _render_profile_payload(user: User) -> Tuple[str, Dict[str, Any]]:
    roles_ua = ", ".join(
        _ROLE_LABELS_UA.get((r.name or "").lower(), r.name) for r in (user.roles or [])
    ) or "—"
    fac_name = user.facility.name if getattr(user, "facility", None) else (
        "Усі об'єкти" if _is_admin_or_super(user) else "Не призначено"
    )
    tg_notif_on = bool(getattr(user, "telegram_notifications_enabled", False))
    quiet_on = bool(getattr(user, "quiet_mode_outside_work_hours", False))

    text = (
        f"👤 <b>Мій профіль у SD-GEN016</b>\n\n"
        f"• ПІБ: <b>{_esc_html(user.full_name)}</b>\n"
        f"• Логін: <code>{_esc_html(user.login)}</code>\n"
        f"• Роль: <b>{_esc_html(roles_ua)}</b>\n"
        f"• Об'єкт: <b>{_esc_html(fac_name)}</b>\n"
        f"• Сповіщення в бот: <b>{'🔔 Увімкнено' if tg_notif_on else '🔕 Вимкнено'}</b>\n"
        f"• Тихий режим (поза графіком): <b>{'🌙 Увімкнено' if quiet_on else '☀️ Вимкнено'}</b>\n\n"
        f"<i>🕒 {now_facility().strftime('%H:%M:%S')}</i>"
    )
    kb = {
        "inline_keyboard": [
            [
                {
                    "text": "🔕 Вимкнути сповіщення в бот" if tg_notif_on else "🔔 Увімкнути сповіщення в бот",
                    "callback_data": "toggle_tg_notif",
                }
            ],
            [
                {
                    "text": "☀️ Вимкнути тихий режим" if quiet_on else "🌙 Увімкнути тихий режим",
                    "callback_data": "toggle_quiet_mode",
                }
            ],
            [
                {"text": "🏠 Головне меню", "callback_data": "menu"},
                {"text": "⚡ Відкрити", "url": _smart_open_app_url()},
            ],
        ]
    }
    return text, kb


async def _render_gen_ctrl_payload(db: AsyncSession, user: User) -> Tuple[str, Dict[str, Any]]:
    if not _user_has_permission(user, "generator:operate"):
        return (
            "🔒 У вашої ролі немає прав на запуск/зупинку генераторів.",
            {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]},
        )
    gens = await _get_accessible_generators(db, user)
    if not gens:
        return (
            "⚡ Активних генераторів не знайдено.",
            {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]},
        )
    live_map = await compute_live_tank_levels_map(db, gens)
    lines = ["⚡ <b>Керування генераторами</b>\nОберіть генератор для запуску або зупинки:\n"]
    rows: List[List[Dict[str, Any]]] = []
    for g in gens:
        st = str(g.status or "STOPPED").upper()
        fac = g.facility.name if g.facility else ""
        fuel_l = float(live_map.get(g.id, float(getattr(g, "fuel_tank_level_l", 0) or 0)))
        cap_l = float(getattr(g, "tank_capacity_l", 0) or 0)
        rate = float(getattr(g, "nominal_fuel_consumption_l_per_h", 0) or 0)
        rem_h = (fuel_l / rate) if rate > 0 else 0.0
        rem_str = f" (~{rem_h:.1f} год)" if rate > 0 else ""
        if st == "RUNNING":
            lines.append(f"• 🟢 <b>{_esc_html(g.name)}</b>" + (f" ({_esc_html(fac)})" if fac else "") + f" — ПРАЦЮЄ · ⛽ {fuel_l:.1f}/{cap_l:.0f} л{rem_str}")
            rows.append([{"text": f"⏹️ Зупинити {g.name}", "callback_data": f"gen_ask_stop:{g.id}"}])
        elif st in ("FAULTY", "BLOCKED"):
            lines.append(f"• 🔴 <b>{_esc_html(g.name)}</b>" + (f" ({_esc_html(fac)})" if fac else "") + " — НЕСПРАВНИЙ (запуск заблоковано)")
        else:
            lines.append(f"• ⚪ <b>{_esc_html(g.name)}</b>" + (f" ({_esc_html(fac)})" if fac else "") + f" — ЗУПИНЕНО · ⛽ {fuel_l:.1f}/{cap_l:.0f} л{rem_str}")
            rows.append([{"text": f"▶️ Запустити {g.name}", "callback_data": f"gen_ask_start:{g.id}"}])

    rows.append([
        {"text": "🔄 Оновити", "callback_data": "gen_ctrl"},
        {"text": "🏠 Меню", "callback_data": "menu"},
    ])
    return "\n".join(lines), {"inline_keyboard": rows}
