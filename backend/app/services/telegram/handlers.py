# -*- coding: utf-8 -*-
"""
Main Telegram Webhook Update Dispatcher (Zero-Command Modern Inline Button UX).
"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.services.telegram.auth import handle_auth_callback, handle_start_deep_link
from backend.app.services.telegram.client import (
    _PRIORITY_LABELS_UA,
    _esc_html,
    _find_user_by_telegram_id,
    _get_accessible_generators,
    _is_admin_or_super,
    _smart_open_app_url,
    _user_has_permission,
    call_telegram_api,
    clear_pending_draft,
    pop_pending_draft,
    report_telegram_error,
    send_telegram_dm,
    set_pending_draft,
)
from backend.app.services.telegram.menus import (
    _build_main_menu_payload,
    _render_gen_ctrl_payload,
    _render_profile_payload,
)
from backend.app.services.telegram.operations import (
    _execute_fault_resolve,
    _execute_refuel,
    _render_fault_resolve_prompt,
    _render_faults_hub_payload,
    _render_refuel_confirm_payload,
    _render_refuel_gen_payload,
    _render_refuel_menu_payload,
    handle_pending_draft_message,
)
from backend.app.services.telegram.reports import (
    _render_report_summary_payload,
    _render_reports_menu_payload,
    _send_signed_pdf_report_to_chat,
)
from backend.app.services.telegram.status import (
    _render_environment_payload,
    _render_fuel_status_text,
    _render_generators_status_text,
    _render_network_summary_payload,
)


async def handle_telegram_update(db: AsyncSession, update: Dict[str, Any]) -> Dict[str, Any]:
    """Main Telegram Webhook update dispatcher (modern button-driven UX, zero commands)."""
    if not isinstance(update, dict):
        return {"ok": True}

    # 1. Handle Inline Button Callbacks
    cb = update.get("callback_query")
    if isinstance(cb, dict):
        cb_id = str(cb.get("id") or "")
        cb_data = str(cb.get("data") or "")
        from_user = cb.get("from") or {}
        tg_id = from_user.get("id")
        tg_username = from_user.get("username")
        tg_full_name = " ".join(
            p for p in [from_user.get("first_name"), from_user.get("last_name")] if p
        ).strip() or (f"@{tg_username}" if tg_username else f"User {tg_id}")
        msg = cb.get("message") or {}
        chat_id = (msg.get("chat") or {}).get("id") or tg_id
        msg_id = msg.get("message_id")

        if cb_id:
            await call_telegram_api("answerCallbackQuery", {"callback_query_id": cb_id})

        if cb_data.startswith("auth_ok:") or cb_data.startswith("auth_no:"):
            return await handle_auth_callback(db, cb_data, tg_id, tg_username, tg_full_name, chat_id, msg_id)

        linked_user = await _find_user_by_telegram_id(db, int(tg_id)) if tg_id else None

        async def _edit_or_send(msg_text: str, reply_kb: Dict[str, Any]) -> None:
            if chat_id and msg_id:
                res = await call_telegram_api(
                    "editMessageText",
                    {
                        "chat_id": chat_id,
                        "message_id": msg_id,
                        "text": msg_text,
                        "parse_mode": "HTML",
                        "disable_web_page_preview": True,
                        "reply_markup": reply_kb,
                    },
                )
                # Fallback if editing a document/caption message fails
                if not res.get("ok") and "message is not modified" not in str(res.get("description") or "").lower():
                    await send_telegram_dm(chat_id, msg_text, reply_markup=reply_kb)
            elif chat_id:
                await send_telegram_dm(chat_id, msg_text, reply_markup=reply_kb)

        if cb_data == "fault_cancel":
            clear_pending_draft(tg_id)
            txt, kb = _build_main_menu_payload(linked_user)
            await _edit_or_send(txt, kb)
            return {"ok": True}

        if not linked_user:
            txt, kb = _build_main_menu_payload(None)
            await _edit_or_send(txt, kb)
            return {"ok": True}

        # Profile & Notification Toggles
        if cb_data == "my_profile":
            txt, kb = _render_profile_payload(linked_user)
            await _edit_or_send(txt, kb)
            return {"ok": True}

        if cb_data == "toggle_tg_notif":
            linked_user.telegram_notifications_enabled = not bool(getattr(linked_user, "telegram_notifications_enabled", False))
            await db.commit()
            txt, kb = _render_profile_payload(linked_user)
            await _edit_or_send(txt, kb)
            return {"ok": True}

        if cb_data == "toggle_quiet_mode":
            linked_user.quiet_mode_outside_work_hours = not bool(getattr(linked_user, "quiet_mode_outside_work_hours", False))
            await db.commit()
            txt, kb = _render_profile_payload(linked_user)
            await _edit_or_send(txt, kb)
            return {"ok": True}

        # Generator Start / Stop Control
        if cb_data == "gen_ctrl":
            txt, kb = await _render_gen_ctrl_payload(db, linked_user)
            await _edit_or_send(txt, kb)
            return {"ok": True}

        if cb_data.startswith("gen_ask_start:") or cb_data.startswith("gen_ask_stop:"):
            if not _user_has_permission(linked_user, "generator:operate"):
                await _edit_or_send("🔒 Недостатньо прав для керування генератором.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})
                return {"ok": True}
            is_start = cb_data.startswith("gen_ask_start:")
            try:
                gid = int(cb_data.split(":", 1)[1])
            except ValueError:
                return {"ok": True}
            gens = await _get_accessible_generators(db, linked_user)
            gen = next((g for g in gens if g.id == gid), None)
            if not gen:
                await _edit_or_send("⚠️ Генератор не знайдено або немає доступу.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})
                return {"ok": True}
            action_word = "запустити" if is_start else "зупинити"
            confirm_cb = f"gen_do_start:{gen.id}" if is_start else f"gen_do_stop:{gen.id}"
            confirm_btn = "✅ Так, запустити" if is_start else "✅ Так, зупинити"
            await _edit_or_send(
                f"⚡ <b>Підтвердження дії</b>\n\nВи дійсно хочете <b>{action_word}</b> генератор <b>{_esc_html(gen.name)}</b>?\n"
                f"⛽ Бак: {float(gen.fuel_tank_level_l or 0):.1f} / {float(gen.tank_capacity_l or 0):.0f} л · ⏱ {float(gen.current_operating_hours or 0):.1f} год",
                {
                    "inline_keyboard": [
                        [{"text": confirm_btn, "callback_data": confirm_cb}, {"text": "❌ Скасувати", "callback_data": "gen_ctrl"}],
                    ]
                },
            )
            return {"ok": True}

        if cb_data.startswith("gen_do_start:") or cb_data.startswith("gen_do_stop:"):
            if not _user_has_permission(linked_user, "generator:operate"):
                await _edit_or_send("🔒 Недостатньо прав для керування генератором.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})
                return {"ok": True}
            is_start = cb_data.startswith("gen_do_start:")
            try:
                gid = int(cb_data.split(":", 1)[1])
            except ValueError:
                return {"ok": True}
            gens = await _get_accessible_generators(db, linked_user)
            gen = next((g for g in gens if g.id == gid), None)
            if not gen:
                await _edit_or_send("⚠️ Генератор не знайдено або немає доступу.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})
                return {"ok": True}
            from backend.app.services.generator_service import start_generator, stop_generator
            fac_scope = None if _is_admin_or_super(linked_user) else linked_user.facility_id
            try:
                if is_start:
                    await start_generator(
                        db=db,
                        generator_id=gen.id,
                        user_id=linked_user.id,
                        ip_address="telegram-bot",
                        facility_id=fac_scope,
                    )
                    res_txt = f"🟢 <b>Генератор {_esc_html(gen.name)} ЗАПУЩЕНО!</b>"
                else:
                    await stop_generator(
                        db=db,
                        generator_id=gen.id,
                        user_id=linked_user.id,
                        ip_address="telegram-bot",
                        reason="MANUAL",
                        facility_id=fac_scope,
                    )
                    res_txt = f"⚪ <b>Генератор {_esc_html(gen.name)} ЗУПИНЕНО!</b>"
            except HTTPException as he:
                await db.rollback()
                res_txt = f"⚠️ <b>Не вдалося виконати дію:</b>\n{_esc_html(he.detail)}"
            except Exception as exc:
                await db.rollback()
                report_telegram_error(
                    exc,
                    action="gen_start" if is_start else "gen_stop",
                    user=linked_user,
                    extra={"generator_id": gen.id},
                )
                res_txt = f"⚠️ <b>Помилка:</b> {_esc_html(str(exc))}"
            await _edit_or_send(
                res_txt,
                {
                    "inline_keyboard": [
                        [{"text": "⚡ Старт / Стоп", "callback_data": "gen_ctrl"}, {"text": "📊 Стан", "callback_data": "gen_status"}],
                        [{"text": "🏠 Меню", "callback_data": "menu"}],
                    ]
                },
            )
            return {"ok": True}

        # Tank Refuel Flow (Warehouse -> Tank only, NO Fuel Receipt)
        if cb_data == "refuel_menu":
            txt, kb = await _render_refuel_menu_payload(db, linked_user)
            await _edit_or_send(txt, kb)
            return {"ok": True}

        if cb_data.startswith("refuel_gen:"):
            try:
                gid = int(cb_data.split(":", 1)[1])
            except ValueError:
                return {"ok": True}
            txt, kb = await _render_refuel_gen_payload(db, linked_user, gid)
            await _edit_or_send(txt, kb)
            return {"ok": True}

        if cb_data.startswith("refuel_custom:"):
            if not _user_has_permission(linked_user, "fuel:transfer"):
                await _edit_or_send("🔒 Недостатньо прав для заправки бака.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})
                return {"ok": True}
            try:
                gid = int(cb_data.split(":", 1)[1])
            except ValueError:
                return {"ok": True}
            gens = await _get_accessible_generators(db, linked_user)
            gen = next((g for g in gens if g.id == gid), None)
            if not gen:
                return {"ok": True}
            set_pending_draft(int(tg_id), {"kind": "refuel_custom", "generator_id": gen.id, "generator_name": gen.name})
            await _edit_or_send(
                f"⛽ <b>Заправка {_esc_html(gen.name)}</b>\n\n✍️ Надішліть об'єм у літрах наступним повідомленням (наприклад: <code>15</code> або <code>12.5</code>):",
                {"inline_keyboard": [[{"text": "❌ Скасувати", "callback_data": "fault_cancel"}]]},
            )
            return {"ok": True}

        if cb_data.startswith("refuel_ask:"):
            parts = cb_data.split(":")
            if len(parts) == 3:
                try:
                    gid, liters = int(parts[1]), float(parts[2])
                except ValueError:
                    return {"ok": True}
                txt, kb = await _render_refuel_confirm_payload(db, linked_user, gid, liters)
                await _edit_or_send(txt, kb)
            return {"ok": True}

        if cb_data.startswith("refuel_do:"):
            parts = cb_data.split(":")
            if len(parts) == 3:
                try:
                    gid, liters = int(parts[1]), float(parts[2])
                except ValueError:
                    return {"ok": True}
                txt, kb = await _execute_refuel(db, linked_user, gid, liters)
                await _edit_or_send(txt, kb)
            return {"ok": True}

        # Faults & Maintenance Hub
        if cb_data == "faults_hub":
            txt, kb = await _render_faults_hub_payload(db, linked_user)
            await _edit_or_send(txt, kb)
            return {"ok": True}

        if cb_data.startswith("fault_ask_res:"):
            try:
                fid = int(cb_data.split(":", 1)[1])
            except ValueError:
                return {"ok": True}
            txt, kb = await _render_fault_resolve_prompt(db, linked_user, fid)
            await _edit_or_send(txt, kb)
            return {"ok": True}

        if cb_data.startswith("fault_do_res:"):
            try:
                fid = int(cb_data.split(":", 1)[1])
            except ValueError:
                return {"ok": True}
            txt, kb = await _execute_fault_resolve(db, linked_user, fid, "Усунено (закрито через Telegram-бот)")
            await _edit_or_send(txt, kb)
            return {"ok": True}

        if cb_data.startswith("fault_res_note:"):
            if not (_user_has_permission(linked_user, "faults:manage") or _is_admin_or_super(linked_user)):
                return {"ok": True}
            try:
                fid = int(cb_data.split(":", 1)[1])
            except ValueError:
                return {"ok": True}
            set_pending_draft(int(tg_id), {"kind": "fault_resolve", "fault_id": fid})
            await _edit_or_send(
                f"✍️ <b>Закриття несправності #{fid}</b>\n\nНадішліть коментар щодо виконаного ремонту наступним повідомленням:",
                {"inline_keyboard": [[{"text": "❌ Скасувати", "callback_data": "fault_cancel"}]]},
            )
            return {"ok": True}

        if cb_data == "fault_new":
            if not _user_has_permission(linked_user, "faults:create"):
                await _edit_or_send("🔒 Недостатньо прав для реєстрації несправностей.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})
                return {"ok": True}
            gens = await _get_accessible_generators(db, linked_user)
            if not gens:
                await _edit_or_send("⚠️ Активних генераторів не знайдено.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})
                return {"ok": True}
            if len(gens) == 1:
                g = gens[0]
                await _edit_or_send(
                    f"⚠️ <b>Повідомити про несправність</b>\nГенератор: <b>{_esc_html(g.name)}</b>\n\nОберіть рівень критичності:",
                    {
                        "inline_keyboard": [
                            [{"text": "🟡 Середня (попередження)", "callback_data": f"fault_sev:{g.id}:MEDIUM"}],
                            [{"text": "🟠 Висока", "callback_data": f"fault_sev:{g.id}:HIGH"}],
                            [{"text": "🔴 Критична (блокує запуск)", "callback_data": f"fault_sev:{g.id}:CRITICAL"}],
                            [{"text": "❌ Скасувати", "callback_data": "fault_cancel"}],
                        ]
                    },
                )
                return {"ok": True}
            rows = [[{"text": f"⚡ {g.name}", "callback_data": f"fault_gen:{g.id}"}] for g in gens]
            rows.append([{"text": "❌ Скасувати", "callback_data": "fault_cancel"}])
            await _edit_or_send("⚠️ <b>Повідомити про несправність</b>\n\nОберіть генератор:", {"inline_keyboard": rows})
            return {"ok": True}

        if cb_data.startswith("fault_gen:"):
            if not _user_has_permission(linked_user, "faults:create"):
                return {"ok": True}
            try:
                gid = int(cb_data.split(":", 1)[1])
            except ValueError:
                return {"ok": True}
            gens = await _get_accessible_generators(db, linked_user)
            g = next((x for x in gens if x.id == gid), None)
            if not g:
                return {"ok": True}
            await _edit_or_send(
                f"⚠️ <b>Повідомити про несправність</b>\nГенератор: <b>{_esc_html(g.name)}</b>\n\nОберіть рівень критичності:",
                {
                    "inline_keyboard": [
                        [{"text": "🟡 Середня (попередження)", "callback_data": f"fault_sev:{g.id}:MEDIUM"}],
                        [{"text": "🟠 Висока", "callback_data": f"fault_sev:{g.id}:HIGH"}],
                        [{"text": "🔴 Критична (блокує запуск)", "callback_data": f"fault_sev:{g.id}:CRITICAL"}],
                        [{"text": "❌ Скасувати", "callback_data": "fault_cancel"}],
                    ]
                },
            )
            return {"ok": True}

        if cb_data.startswith("fault_sev:"):
            if not _user_has_permission(linked_user, "faults:create"):
                return {"ok": True}
            parts = cb_data.split(":")
            if len(parts) != 3:
                return {"ok": True}
            try:
                gid = int(parts[1])
            except ValueError:
                return {"ok": True}
            prio = parts[2].upper()
            if prio not in ("MEDIUM", "HIGH", "CRITICAL"):
                prio = "MEDIUM"
            gens = await _get_accessible_generators(db, linked_user)
            g = next((x for x in gens if x.id == gid), None)
            if not g:
                return {"ok": True}
            set_pending_draft(
                int(tg_id),
                {"kind": "fault_create", "generator_id": g.id, "generator_name": g.name, "priority": prio},
            )
            await _edit_or_send(
                f"⚠️ <b>Реєстрація несправності</b>\n"
                f"• Генератор: <b>{_esc_html(g.name)}</b>\n"
                f"• Критичність: <b>{_PRIORITY_LABELS_UA.get(prio, prio)}</b>\n\n"
                "✍️ Надішліть <b>короткий опис поломки</b> наступним повідомленням у цей чат:",
                {"inline_keyboard": [[{"text": "❌ Скасувати", "callback_data": "fault_cancel"}]]},
            )
            return {"ok": True}

        # Live Status, Fuel, Environment & Network Overview
        if cb_data == "gen_status":
            txt = await _render_generators_status_text(db, linked_user)
            rows = [
                [
                    {"text": "🔄 Оновити", "callback_data": "gen_status"},
                    {"text": "⛽ Паливо", "callback_data": "fuel_status"},
                    {"text": "🌤️ Обстановка", "callback_data": "env_status"},
                ],
                [{"text": "🏠 Меню", "callback_data": "menu"}, {"text": "⚡ Відкрити", "url": _smart_open_app_url()}],
            ]
            await _edit_or_send(txt, {"inline_keyboard": rows})
            return {"ok": True}

        if cb_data == "fuel_status":
            txt = await _render_fuel_status_text(db, linked_user)
            top_row = [{"text": "🔄 Оновити", "callback_data": "fuel_status"}]
            if _user_has_permission(linked_user, "fuel:transfer"):
                top_row.append({"text": "⛽ Заправити бак", "callback_data": "refuel_menu"})
            top_row.append({"text": "📊 Стан", "callback_data": "gen_status"})
            kb = {
                "inline_keyboard": [
                    top_row,
                    [{"text": "🏠 Меню", "callback_data": "menu"}, {"text": "⚡ Відкрити", "url": _smart_open_app_url()}],
                ]
            }
            await _edit_or_send(txt, kb)
            return {"ok": True}

        if cb_data == "env_status" or cb_data.startswith("env_fac:"):
            fac_id = None
            if cb_data.startswith("env_fac:"):
                try:
                    fac_id = int(cb_data.split(":", 1)[1])
                except ValueError:
                    fac_id = None
            txt, kb = await _render_environment_payload(db, linked_user, facility_id=fac_id)
            await _edit_or_send(txt, kb)
            return {"ok": True}

        if cb_data == "network_summary":
            txt, kb = await _render_network_summary_payload(db, linked_user)
            await _edit_or_send(txt, kb)
            return {"ok": True}

        # Reports & Signed PDF
        if cb_data == "reports_menu":
            txt, kb = _render_reports_menu_payload(linked_user)
            await _edit_or_send(txt, kb)
            return {"ok": True}

        if cb_data.startswith("rep_sum:"):
            try:
                days = int(cb_data.split(":", 1)[1])
            except ValueError:
                days = 7
            txt, kb = await _render_report_summary_payload(db, linked_user, days)
            await _edit_or_send(txt, kb)
            return {"ok": True}

        if cb_data.startswith("rep_pdf:"):
            try:
                days = int(cb_data.split(":", 1)[1])
            except ValueError:
                days = 7
            if chat_id:
                ok, status_msg = await _send_signed_pdf_report_to_chat(db, linked_user, int(chat_id), days)
                if not ok:
                    await _edit_or_send(status_msg, {"inline_keyboard": [[{"text": "📈 Звіти", "callback_data": "reports_menu"}, {"text": "🏠 Меню", "callback_data": "menu"}]]})
            return {"ok": True}

        # Default: main menu
        txt, kb = _build_main_menu_payload(linked_user)
        await _edit_or_send(txt, kb)
        return {"ok": True}

    # 2. Handle incoming Private Messages (deep-link /start auth_..., draft replies, or menu)
    msg = update.get("message")
    if isinstance(msg, dict):
        chat = msg.get("chat") or {}
        if chat.get("type") != "private":
            return {"ok": True}
        chat_id = chat.get("id")
        from_user = msg.get("from") or {}
        tg_id = from_user.get("id")
        text = str(msg.get("text") or "").strip()

        if text.startswith("/start "):
            payload_arg = text[len("/start "):].strip()
            handled = await handle_start_deep_link(db, int(chat_id), payload_arg)
            if handled:
                return {"ok": True}

        linked_user = await _find_user_by_telegram_id(db, int(tg_id)) if tg_id else None
        if linked_user and tg_id and text and not text.startswith("/"):
            draft = pop_pending_draft(int(tg_id))
            if draft:
                reply_txt, reply_kb = await handle_pending_draft_message(db, linked_user, draft, text)
                await send_telegram_dm(chat_id, reply_txt, reply_markup=reply_kb)
                return {"ok": True}

        txt, kb = _build_main_menu_payload(linked_user)
        if chat_id:
            await send_telegram_dm(chat_id, txt, reply_markup=kb)

    return {"ok": True}
