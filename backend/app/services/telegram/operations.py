# -*- coding: utf-8 -*-
"""
Telegram Bot Interactive Operations:
- Tank Refueling from Warehouse (`fuel:transfer`, presets + custom liters, stopped-generator guard)
- Faults & Maintenance Hub (view open faults, TO schedule, create fault, resolve fault via `faults:manage`)
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core.timezone import now_facility
from backend.app.models.fault import Fault
from backend.app.models.fuel import FuelStock
from backend.app.models.generator import Generator
from backend.app.models.maintenance import MaintenanceSchedule
from backend.app.models.user import User
from backend.app.schemas.fault import FaultCreate, FaultStatusUpdate
from backend.app.schemas.fuel import FuelTransferCreate
from backend.app.services.fault_service import create_fault, update_fault_status
from backend.app.services.fuel_service import normalize_fuel_family, transfer_fuel_to_tank
from backend.app.services.telegram.client import (
    _PRIORITY_LABELS_UA,
    _esc_html,
    _get_accessible_generators,
    _is_admin_or_super,
    _smart_open_app_url,
    _user_has_permission,
    report_telegram_error,
    set_pending_draft,
)


async def _find_compatible_stock(db: AsyncSession, gen: Generator) -> Optional[FuelStock]:
    """Шукає активний склад ПММ об'єкта із сумісним типом палива та найбільшим залишком."""
    res = await db.execute(
        select(FuelStock)
        .where(FuelStock.facility_id == gen.facility_id, FuelStock.is_active == True)
        .order_by(FuelStock.current_balance_l.desc())
    )
    stocks = list(res.scalars().all())
    if not stocks:
        return None
    gen_fam = normalize_fuel_family(gen.fuel_type)
    for st in stocks:
        if normalize_fuel_family(st.fuel_type) == gen_fam:
            return st
    return stocks[0]


async def _render_refuel_menu_payload(db: AsyncSession, user: User) -> Tuple[str, Dict[str, Any]]:
    if not _user_has_permission(user, "fuel:transfer"):
        return (
            "🔒 У вашої ролі немає прав на заправку бака генератора.",
            {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]},
        )
    gens = await _get_accessible_generators(db, user)
    if not gens:
        return (
            "⛽ Активних генераторів не знайдено.",
            {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]},
        )
    if len(gens) == 1:
        return await _render_refuel_gen_payload(db, user, gens[0].id)

    lines = ["⛽ <b>Заправка бака генератора зі складу</b>\n\nОберіть генератор:"]
    rows: List[List[Dict[str, Any]]] = []
    for g in gens:
        st_lbl = "🟢 працює" if str(g.status or "").upper() == "RUNNING" else "⚪ зуп."
        lvl = float(g.fuel_tank_level_l or 0)
        cap = float(g.tank_capacity_l or 0)
        rows.append([{
            "text": f"⛽ {g.name} ({lvl:.0f}/{cap:.0f} л · {st_lbl})",
            "callback_data": f"refuel_gen:{g.id}",
        }])
    rows.append([{"text": "🏠 Меню", "callback_data": "menu"}])
    return "\n".join(lines), {"inline_keyboard": rows}


async def _render_refuel_gen_payload(db: AsyncSession, user: User, generator_id: int) -> Tuple[str, Dict[str, Any]]:
    if not _user_has_permission(user, "fuel:transfer"):
        return (
            "🔒 Недостатньо прав для заправки бака.",
            {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]},
        )
    gens = await _get_accessible_generators(db, user)
    gen = next((g for g in gens if g.id == generator_id), None)
    if not gen:
        return (
            "⚠️ Генератор не знайдено або немає доступу.",
            {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]},
        )

    if str(gen.status or "").upper() == "RUNNING":
        return (
            f"⛔ <b>Заправка під час роботи заборонена!</b>\n\n"
            f"Генератор <b>{_esc_html(gen.name)}</b> зараз працює.\n"
            "Спочатку зупиніть генератор із міркувань пожежної безпеки.",
            {
                "inline_keyboard": [
                    [{"text": f"⏹️ Зупинити {gen.name}", "callback_data": f"gen_ask_stop:{gen.id}"}],
                    [{"text": "🏠 Меню", "callback_data": "menu"}],
                ]
            },
        )

    stock = await _find_compatible_stock(db, gen)
    lvl = float(gen.fuel_tank_level_l or 0)
    cap = float(gen.tank_capacity_l or 0)
    free_l = max(0.0, round(cap - lvl, 1))
    stock_l = float(stock.current_balance_l or 0) if stock else 0.0
    max_possible = round(min(free_l, stock_l), 1)

    if free_l < 0.2:
        return (
            f"✅ <b>Бак генератора {_esc_html(gen.name)} вже повний</b> ({lvl:.1f}/{cap:.0f} л).",
            {
                "inline_keyboard": [
                    [{"text": "📊 Стан", "callback_data": "gen_status"}, {"text": "🏠 Меню", "callback_data": "menu"}],
                ]
            },
        )
    if not stock or stock_l < 0.2:
        return (
            f"⚠️ <b>На складі ПММ немає палива для заправки {_esc_html(gen.name)}</b>\n"
            f"• Бак: {lvl:.1f}/{cap:.0f} л (вільно {free_l:.1f} л)\n"
            f"• Склад: {stock_l:.1f} л",
            {
                "inline_keyboard": [
                    [{"text": "⛽ Залишки палива", "callback_data": "fuel_status"}, {"text": "🏠 Меню", "callback_data": "menu"}],
                ]
            },
        )

    text = (
        f"⛽ <b>Заправка бака · {_esc_html(gen.name)}</b>\n\n"
        f"• Бак зараз: <b>{lvl:.1f} / {cap:.0f} л</b> (вільно <b>{free_l:.1f} л</b>)\n"
        f"• Склад «{_esc_html(stock.name)}»: <b>{stock_l:.1f} л</b> ({_esc_html(stock.fuel_type)})\n\n"
        "Оберіть об'єм заправки:"
    )

    rows: List[List[Dict[str, Any]]] = []
    if max_possible >= 0.5:
        lbl = f"💧 До повного (+{max_possible:g} л)" if free_l <= stock_l else f"💧 Весь залишок (+{max_possible:g} л)"
        rows.append([{"text": lbl, "callback_data": f"refuel_ask:{gen.id}:{max_possible:g}"}])

    preset_row: List[Dict[str, Any]] = []
    for amt in (5, 10, 20):
        if amt < max_possible - 0.1:
            preset_row.append({"text": f"+{amt} л", "callback_data": f"refuel_ask:{gen.id}:{amt}"})
    if preset_row:
        rows.append(preset_row)

    rows.append([{"text": "✏️ Ввести свій об'єм (л)", "callback_data": f"refuel_custom:{gen.id}"}])
    rows.append([{"text": "❌ Скасувати", "callback_data": "menu"}])
    return text, {"inline_keyboard": rows}


async def _render_refuel_confirm_payload(
    db: AsyncSession, user: User, generator_id: int, liters: float
) -> Tuple[str, Dict[str, Any]]:
    if not _user_has_permission(user, "fuel:transfer"):
        return ("🔒 Недостатньо прав.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})
    gens = await _get_accessible_generators(db, user)
    gen = next((g for g in gens if g.id == generator_id), None)
    if not gen:
        return ("⚠️ Генератор не знайдено.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})
    stock = await _find_compatible_stock(db, gen)
    lvl = float(gen.fuel_tank_level_l or 0)
    cap = float(gen.tank_capacity_l or 0)
    stock_l = float(stock.current_balance_l or 0) if stock else 0.0
    liters = round(float(liters), 2)
    return (
        f"⛽ <b>Підтвердження заправки</b>\n\n"
        f"• Генератор: <b>{_esc_html(gen.name)}</b>\n"
        f"• Об'єм: <b>+{liters:g} л</b>\n"
        f"• Бак стане: <b>{lvl + liters:.1f} / {cap:.0f} л</b>\n"
        f"• На складі лишиться: <b>{max(0.0, stock_l - liters):.1f} л</b>\n\n"
        "Підтвердити заправку бака?",
        {
            "inline_keyboard": [
                [
                    {"text": f"✅ Заправити +{liters:g} л", "callback_data": f"refuel_do:{gen.id}:{liters:g}"},
                    {"text": "❌ Скасувати", "callback_data": f"refuel_gen:{gen.id}"},
                ]
            ]
        },
    )


async def _execute_refuel(
    db: AsyncSession, user: User, generator_id: int, liters: float
) -> Tuple[str, Dict[str, Any]]:
    if not _user_has_permission(user, "fuel:transfer"):
        return ("🔒 Недостатньо прав для заправки бака.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})
    gens = await _get_accessible_generators(db, user)
    gen = next((g for g in gens if g.id == generator_id), None)
    if not gen:
        return ("⚠️ Генератор не знайдено або немає доступу.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})
    stock = await _find_compatible_stock(db, gen)
    if not stock:
        return ("⚠️ Активний склад ПММ для цього об'єкта не знайдено.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})

    try:
        tr = await transfer_fuel_to_tank(
            db=db,
            transfer_data=FuelTransferCreate(
                facility_id=gen.facility_id,
                stock_id=stock.id,
                generator_id=gen.id,
                liters=round(float(liters), 2),
                comment="Заправка через Telegram-бот",
            ),
            user_id=user.id,
            ip_address="telegram-bot",
        )
        can_note = ""
        opened = getattr(tr, "opened_canisters_count", None)
        if opened:
            can_note = f"\n• Відкрито каністр: <b>{opened}</b>"
        txt = (
            f"✅ <b>Бак генератора {_esc_html(gen.name)} заправлено (+{float(tr.liters):g} л)!</b>\n\n"
            f"• Бак: {float(tr.tank_balance_before):.1f} → <b>{float(tr.tank_balance_after):.1f} л</b>\n"
            f"• Склад: {float(tr.source_balance_before):.1f} → <b>{float(tr.source_balance_after):.1f} л</b>"
            f"{can_note}"
        )
    except HTTPException as he:
        await db.rollback()
        txt = f"⚠️ <b>Не вдалося заправити бак:</b>\n{_esc_html(he.detail)}"
    except Exception as exc:
        await db.rollback()
        report_telegram_error(exc, action="refuel", user=user, extra={"generator_id": gen.id, "liters": liters})
        txt = f"⚠️ <b>Помилка заправки:</b> {_esc_html(str(exc))}"

    kb = {
        "inline_keyboard": [
            [
                {"text": "📊 Стан", "callback_data": "gen_status"},
                {"text": "⛽ Паливо", "callback_data": "fuel_status"},
            ],
            [{"text": "🏠 Меню", "callback_data": "menu"}],
        ]
    }
    return txt, kb


async def _render_faults_hub_payload(db: AsyncSession, user: User) -> Tuple[str, Dict[str, Any]]:
    """Хаб поломок та графіка ТО: відкриті несправності, залишок до ТО, кнопки створення/вирішення."""
    if not _is_admin_or_super(user) and user.facility_id is None:
        return (
            "⏳ Об'єкт ще не призначено адміністратором.",
            {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]},
        )

    gens = await _get_accessible_generators(db, user, limit=15)
    gen_ids = [g.id for g in gens]
    gen_map = {g.id: g for g in gens}

    open_faults: List[Fault] = []
    if gen_ids:
        res_f = await db.execute(
            select(Fault)
            .where(Fault.generator_id.in_(gen_ids), Fault.status.notin_(["RESOLVED", "CLOSED"]))
            .order_by(Fault.created_at.desc())
            .limit(8)
        )
        open_faults = list(res_f.scalars().all())

    maint_map: Dict[int, MaintenanceSchedule] = {}
    if gen_ids:
        res_m = await db.execute(select(MaintenanceSchedule).where(MaintenanceSchedule.generator_id.in_(gen_ids)))
        maint_map = {m.generator_id: m for m in res_m.scalars().all()}

    lines = ["🔧 <b>Несправності та регламентне ТО</b>\n"]

    if open_faults:
        lines.append(f"⚠️ <b>Відкриті поломки ({len(open_faults)}):</b>")
        for f in open_faults:
            g = gen_map.get(f.generator_id)
            gname = g.name if g else f"Ген. #{f.generator_id}"
            plbl = _PRIORITY_LABELS_UA.get(str(f.priority or "MEDIUM").upper(), str(f.priority))
            lines.append(f"• <b>#{f.id}</b> {plbl} · <b>{_esc_html(gname)}</b>\n  {_esc_html((f.title or f.description or '')[:100])}")
    else:
        lines.append("✅ <b>Відкритих несправностей немає.</b>")

    if gens:
        lines.append("\n🛠️ <b>Регламентне ТО:</b>")
        for g in gens[:8]:
            ms = maint_map.get(g.id)
            hrs = float(g.current_operating_hours or 0)
            if ms:
                rem = round(float(ms.next_due_hours or 0) - hrs, 1)
                if rem <= 0:
                    badge = f"🔴 прострочено ({abs(rem):.1f} год)"
                elif rem <= 25.0:
                    badge = f"🟠 залишилось {rem:.1f} год"
                else:
                    badge = f"🟢 залишилось {rem:.1f} год"
                lines.append(f"• <b>{_esc_html(g.name)}</b>: {hrs:.1f}/{float(ms.next_due_hours or 0):.0f} год · {badge}")
            else:
                lines.append(f"• <b>{_esc_html(g.name)}</b>: {hrs:.1f} год (графік ТО не налаштовано)")

    lines.append(f"\n<i>🕒 Оновлено: {now_facility().strftime('%H:%M:%S')}</i>")

    rows: List[List[Dict[str, Any]]] = []
    if _user_has_permission(user, "faults:create"):
        rows.append([{"text": "➕ Повідомити про поломку", "callback_data": "fault_new"}])

    can_manage = _user_has_permission(user, "faults:manage") or _is_admin_or_super(user)
    if can_manage and open_faults:
        res_btns: List[Dict[str, Any]] = []
        for f in open_faults[:4]:
            res_btns.append({"text": f"✅ Вирішити #{f.id}", "callback_data": f"fault_ask_res:{f.id}"})
            if len(res_btns) == 2:
                rows.append(res_btns)
                res_btns = []
        if res_btns:
            rows.append(res_btns)

    rows.append([
        {"text": "🔄 Оновити", "callback_data": "faults_hub"},
        {"text": "📊 Стан", "callback_data": "gen_status"},
    ])
    rows.append([
        {"text": "🏠 Меню", "callback_data": "menu"},
        {"text": "⚡ Відкрити", "url": _smart_open_app_url()},
    ])
    return "\n".join(lines), {"inline_keyboard": rows}


async def _render_fault_resolve_prompt(db: AsyncSession, user: User, fault_id: int) -> Tuple[str, Dict[str, Any]]:
    can_manage = _user_has_permission(user, "faults:manage") or _is_admin_or_super(user)
    if not can_manage:
        return ("🔒 Недостатньо прав для закриття несправностей.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})

    fault = await db.get(Fault, fault_id)
    if not fault:
        return ("⚠️ Несправність не знайдено.", {"inline_keyboard": [[{"text": "🔧 Поломки / ТО", "callback_data": "faults_hub"}]]})

    gens = await _get_accessible_generators(db, user, limit=50)
    gen = next((g for g in gens if g.id == fault.generator_id), None)
    if not gen:
        return ("🔒 Немає доступу до цього об'єкта.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})

    return (
        f"✅ <b>Закриття несправності #{fault.id}</b>\n\n"
        f"• Генератор: <b>{_esc_html(gen.name)}</b>\n"
        f"• Опис: {_esc_html((fault.title or fault.description or '')[:200])}\n\n"
        "Оберіть спосіб закриття:",
        {
            "inline_keyboard": [
                [{"text": "✅ Закрити зараз (усунено)", "callback_data": f"fault_do_res:{fault.id}"}],
                [{"text": "✍️ Закрити з коментарем", "callback_data": f"fault_res_note:{fault.id}"}],
                [{"text": "❌ Скасувати", "callback_data": "faults_hub"}],
            ]
        },
    )


async def _execute_fault_resolve(
    db: AsyncSession, user: User, fault_id: int, note: str
) -> Tuple[str, Dict[str, Any]]:
    can_manage = _user_has_permission(user, "faults:manage") or _is_admin_or_super(user)
    if not can_manage:
        return ("🔒 Недостатньо прав.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})
    fault = await db.get(Fault, fault_id)
    if not fault:
        return ("⚠️ Несправність не знайдено.", {"inline_keyboard": [[{"text": "🔧 Поломки / ТО", "callback_data": "faults_hub"}]]})
    gens = await _get_accessible_generators(db, user, limit=50)
    if not any(g.id == fault.generator_id for g in gens):
        return ("🔒 Немає доступу до цього об'єкта.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})

    try:
        updated = await update_fault_status(
            db=db,
            fault_id=fault.id,
            status_data=FaultStatusUpdate(status="RESOLVED", resolution_notes=note[:500]),
            user_id=user.id,
            ip_address="telegram-bot",
        )
        txt = (
            f"✅ <b>Несправність #{updated.id} позначено як вирішену!</b>\n"
            f"• Коментар: {_esc_html(updated.resolution_notes or note)}"
        )
    except HTTPException as he:
        await db.rollback()
        txt = f"⚠️ Помилка закриття: {_esc_html(he.detail)}"
    except Exception as exc:
        await db.rollback()
        report_telegram_error(exc, action="fault_resolve", user=user, extra={"fault_id": fault.id})
        txt = f"⚠️ Помилка: {_esc_html(str(exc))}"

    return txt, {
        "inline_keyboard": [
            [{"text": "🔧 Поломки / ТО", "callback_data": "faults_hub"}, {"text": "📊 Стан", "callback_data": "gen_status"}],
            [{"text": "🏠 Меню", "callback_data": "menu"}],
        ]
    }


async def handle_pending_draft_message(
    db: AsyncSession,
    user: User,
    draft: Dict[str, Any],
    text: str,
) -> Tuple[str, Dict[str, Any]]:
    """Обробляє текстову відповідь користувача на активний чернетковий крок (поломка / коментар / літри)."""
    kind = str(draft.get("kind") or "fault_create")

    if kind == "refuel_custom":
        raw_num = text.replace(",", ".").strip()
        try:
            liters = float(raw_num)
        except ValueError:
            set_pending_draft(int(user.telegram_id), draft)
            return (
                "⚠️ Введіть коректне число літрів (наприклад: <code>12.5</code>) або натисніть «Скасувати»:",
                {"inline_keyboard": [[{"text": "❌ Скасувати", "callback_data": "fault_cancel"}]]},
            )
        if liters <= 0 or liters > 5000:
            set_pending_draft(int(user.telegram_id), draft)
            return (
                "⚠️ Об'єм має бути більшим за 0 л. Спробуйте ще раз:",
                {"inline_keyboard": [[{"text": "❌ Скасувати", "callback_data": "fault_cancel"}]]},
            )
        return await _render_refuel_confirm_payload(db, user, int(draft["generator_id"]), liters)

    if kind == "fault_resolve":
        return await _execute_fault_resolve(db, user, int(draft["fault_id"]), text.strip()[:500])

    # Default: fault_create
    if not _user_has_permission(user, "faults:create"):
        return ("🔒 Недостатньо прав для реєстрації несправностей.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})

    clean_desc = text[:1000]
    title = clean_desc[:80] if len(clean_desc) > 80 else clean_desc
    fac_scope = None if _is_admin_or_super(user) else user.facility_id
    try:
        fault = await create_fault(
            db=db,
            fault_data=FaultCreate(
                generator_id=int(draft["generator_id"]),
                title=title,
                description=clean_desc,
                priority=str(draft.get("priority") or "MEDIUM"),
            ),
            user_id=user.id,
            ip_address="telegram-bot",
            facility_id=fac_scope,
        )
        return (
            f"✅ <b>Несправність #{fault.id} зареєстровано!</b>\n"
            f"• Генератор: <b>{_esc_html(draft.get('generator_name'))}</b>\n"
            f"• Критичність: <b>{_PRIORITY_LABELS_UA.get(fault.priority, fault.priority)}</b>\n"
            f"• Опис: {_esc_html(clean_desc)}",
            {
                "inline_keyboard": [
                    [{"text": "🔧 Поломки / ТО", "callback_data": "faults_hub"}, {"text": "📊 Стан", "callback_data": "gen_status"}],
                    [{"text": "🏠 Меню", "callback_data": "menu"}],
                ]
            },
        )
    except HTTPException as he:
        await db.rollback()
        return (
            f"⚠️ Помилка реєстрації: {_esc_html(he.detail)}",
            {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]},
        )
