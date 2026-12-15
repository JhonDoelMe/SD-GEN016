# -*- coding: utf-8 -*-
"""
Rich Live Views for Telegram Bot:
- Live Generators Status (active run duration, operator, live tank level, autonomy hours, TO, open faults)
- Live Fuel Status (warehouse autonomy hours, canister pools breakdown, WOG/OKKO prices)
- Operational Environment (YASNO outages + fuel readiness, Air Alerts, Weather & UHMC warnings)
- Admin Network Overview (cross-facility health radar)
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core.timezone import now_facility, now_utc
from backend.app.models.facility import Facility
from backend.app.models.fault import Fault
from backend.app.models.fuel import FuelStock
from backend.app.models.generator import Generator, GeneratorRun
from backend.app.models.maintenance import MaintenanceSchedule
from backend.app.models.user import User
from backend.app.services.canister_service import get_stock_canister_aggregates
from backend.app.services.fuel_service import compute_live_tank_levels_map
from backend.app.services.settings_service import get_runtime_setting
from backend.app.services.telegram.client import (
    _esc_html,
    _get_accessible_facilities,
    _get_accessible_generators,
    _is_admin_or_super,
    _smart_open_app_url,
    _user_has_permission,
)

LOW_TANK_HOURS_THRESHOLD = 2.0
LOW_STOCK_HOURS_THRESHOLD = 10.0
MAINTENANCE_WARN_HOURS = 25.0


def _fmt_duration_short(total_seconds: float) -> str:
    sec = max(0, int(total_seconds))
    h = sec // 3600
    m = (sec % 3600) // 60
    if h > 0:
        return f"{h} год {m:02d} хв"
    return f"{m} хв"


def _fmt_hours_badge(hours: float, warn_threshold: float) -> str:
    if hours <= 0:
        return "🔴 0.0 год"
    if hours < warn_threshold:
        return f"🔴 {hours:.1f} год"
    return f"{hours:.1f} год"


async def _load_active_runs_map(db: AsyncSession, gen_ids: List[int]) -> Dict[int, GeneratorRun]:
    if not gen_ids:
        return {}
    res = await db.execute(
        select(GeneratorRun)
        .options(selectinload(GeneratorRun.user))
        .where(GeneratorRun.generator_id.in_(gen_ids), GeneratorRun.status == "RUNNING")
        .order_by(GeneratorRun.start_time.desc())
    )
    out: Dict[int, GeneratorRun] = {}
    for run in res.scalars().all():
        if run.generator_id not in out:
            out[run.generator_id] = run
    return out


async def _load_maintenance_map(db: AsyncSession, gen_ids: List[int]) -> Dict[int, MaintenanceSchedule]:
    if not gen_ids:
        return {}
    res = await db.execute(
        select(MaintenanceSchedule).where(MaintenanceSchedule.generator_id.in_(gen_ids))
    )
    return {m.generator_id: m for m in res.scalars().all()}


async def _load_open_faults_count_map(db: AsyncSession, gen_ids: List[int]) -> Dict[int, Tuple[int, int]]:
    """Returns generator_id -> (open_count, critical_open_count)."""
    if not gen_ids:
        return {}
    res = await db.execute(
        select(Fault.generator_id, Fault.priority)
        .where(
            Fault.generator_id.in_(gen_ids),
            Fault.status.notin_(["RESOLVED", "CLOSED"]),
        )
    )
    counts: Dict[int, List[int]] = {}
    for gid, prio in res.all():
        arr = counts.setdefault(gid, [0, 0])
        arr[0] += 1
        if str(prio or "").upper() == "CRITICAL":
            arr[1] += 1
    return {gid: (arr[0], arr[1]) for gid, arr in counts.items()}


async def _render_generators_status_text(db: AsyncSession, user: User) -> str:
    if not _is_admin_or_super(user) and user.facility_id is None:
        return "⏳ Об'єкт ще не призначено адміністратором."

    gens = await _get_accessible_generators(db, user, limit=12)
    if not gens:
        return "📊 Активних генераторів не знайдено."

    gen_ids = [g.id for g in gens]
    live_map = await compute_live_tank_levels_map(db, gens)
    active_runs = await _load_active_runs_map(db, gen_ids)
    maint_map = await _load_maintenance_map(db, gen_ids)
    faults_map = await _load_open_faults_count_map(db, gen_ids)
    now_u = now_utc(naive=True)

    lines = ["📊 <b>Оперативний стан генераторів:</b>\n"]
    for g in gens:
        st = str(g.status or "STOPPED").upper()
        if st == "RUNNING":
            icon = "🟢 ПРАЦЮЄ"
        elif st in ("MAINTENANCE", "MAINTENANCE_REQUIRED"):
            icon = "🔧 ПОТРІБНЕ ТО"
        elif st in ("FAULTY", "BLOCKED"):
            icon = "🔴 НЕСПРАВНИЙ"
        else:
            icon = "⚪ ЗУПИНЕНО"

        fac = g.facility.name if g.facility else ""
        fuel_l = float(live_map.get(g.id, float(getattr(g, "fuel_tank_level_l", 0) or 0)))
        cap_l = float(getattr(g, "tank_capacity_l", 0) or 0)
        rate = float(getattr(g, "nominal_fuel_consumption_l_per_h", 0) or 0)
        hrs = float(getattr(g, "current_operating_hours", 0) or 0)

        autonomy_str = ""
        if rate > 0:
            autonomy_h = fuel_l / rate
            autonomy_str = f" ({_fmt_hours_badge(autonomy_h, LOW_TANK_HOURS_THRESHOLD)})"

        block = [
            f"• <b>{_esc_html(g.name)}</b>" + (f" · {_esc_html(fac)}" if fac else ""),
            f"  {icon} · ⛽ {fuel_l:.1f}/{cap_l:.0f} л{autonomy_str}",
        ]

        # Active run details
        run = active_runs.get(g.id)
        if st == "RUNNING" and run and run.start_time:
            elapsed = max(0.0, (now_u - run.start_time).total_seconds())
            op_name = (run.user.full_name or run.user.login) if run.user else "Оператор"
            block.append(f"  🕒 Зміна: <b>{_fmt_duration_short(elapsed)}</b> · {_esc_html(op_name)}")

        # Operating hours + TO remaining
        ms = maint_map.get(g.id)
        if ms:
            rem_to = round(float(ms.next_due_hours or 0) - hrs, 1)
            if rem_to <= 0:
                to_tag = f"🔴 ТО прострочено на {abs(rem_to):.1f} год"
            elif rem_to <= MAINTENANCE_WARN_HOURS:
                to_tag = f"🟠 До ТО: {rem_to:.1f} год"
            else:
                to_tag = f"🔧 До ТО: {rem_to:.1f} год"
            block.append(f"  ⏱ {hrs:.1f} год · {to_tag}")
        else:
            block.append(f"  ⏱ Мотогодини: {hrs:.1f} год")

        # Open faults indicator
        f_cnt, f_crit = faults_map.get(g.id, (0, 0))
        if f_cnt > 0:
            crit_txt = f" (критичних: {f_crit})" if f_crit > 0 else ""
            block.append(f"  ⚠️ Відкритих поломок: <b>{f_cnt}</b>{crit_txt}")

        lines.append("\n".join(block))

    lines.append(f"\n<i>🕒 Оновлено: {now_facility().strftime('%H:%M:%S')}</i>")
    return "\n".join(lines)


async def _render_fuel_status_text(db: AsyncSession, user: User) -> str:
    is_admin = _is_admin_or_super(user)
    if not is_admin and user.facility_id is None:
        return "⏳ Об'єкт ще не призначено адміністратором."

    q = select(FuelStock).options(selectinload(FuelStock.facility)).where(FuelStock.is_active == True)
    if not is_admin:
        q = q.where(FuelStock.facility_id == user.facility_id)
    stocks = list((await db.execute(q.order_by(FuelStock.id.asc()).limit(12))).scalars().all())
    if not stocks:
        return "⛽ Складів ПММ не знайдено."

    # Compute facility consumption rates to estimate warehouse autonomy hours
    gens = await _get_accessible_generators(db, user, limit=50)
    fac_rate_map: Dict[Optional[int], float] = {}
    for g in gens:
        rate = float(getattr(g, "nominal_fuel_consumption_l_per_h", 0) or 0)
        if rate > 0:
            cur = fac_rate_map.get(g.facility_id, 0.0)
            fac_rate_map[g.facility_id] = max(cur, rate)

    canister_agg = await get_stock_canister_aggregates(db, [s.id for s in stocks])

    lines = ["⛽ <b>Залишки ПММ, каністри та автономність:</b>\n"]
    for st in stocks:
        fac = st.facility.name if st.facility else ""
        bal = float(st.current_balance_l or 0)
        rate = fac_rate_map.get(st.facility_id, 0.0)
        auto_str = ""
        if rate > 0:
            hrs_left = bal / rate
            auto_str = f" · {_fmt_hours_badge(hrs_left, LOW_STOCK_HOURS_THRESHOLD)}"

        item_lines = [
            f"• <b>{_esc_html(st.name)}</b>" + (f" ({_esc_html(fac)})" if fac else ""),
            f"  🛢 <b>{bal:.1f} л</b> ({_esc_html(st.fuel_type)}){auto_str}",
        ]
        agg = canister_agg.get(st.id)
        if agg and agg.get("has_canister_pools"):
            full_c = int(agg.get("canisters_full") or 0)
            tot_c = int(agg.get("canisters_total") or 0)
            empty_c = int(agg.get("canisters_empty") or 0)
            away_c = int(agg.get("canisters_away") or 0)
            res_l = float(agg.get("canister_reserve_l") or 0.0)
            away_txt = f", на АЗС: {away_c}" if away_c > 0 else ""
            res_txt = f" + {res_l:.1f} л резерв" if res_l > 0.05 else ""
            item_lines.append(f"  🧰 Каністри: <b>{full_c}/{tot_c}</b> повн. (порожн.: {empty_c}{away_txt}){res_txt}")

        lines.append("\n".join(item_lines))

    # Compact fuel prices footer (if present in runtime settings)
    p_a95 = get_runtime_setting("internet_price_a95") or get_runtime_setting("fuel_price_a95")
    p_dp = get_runtime_setting("internet_price_dp") or get_runtime_setting("fuel_price_dp")
    price_parts = []
    if p_a95:
        price_parts.append(f"А-95: {float(p_a95):.2f} ₴")
    if p_dp:
        price_parts.append(f"ДП: {float(p_dp):.2f} ₴")
    if price_parts:
        lines.append(f"\n💳 Орієнтир цін: {' · '.join(price_parts)}")

    lines.append(f"<i>🕒 Оновлено: {now_facility().strftime('%H:%M:%S')}</i>")
    return "\n".join(lines)


def _format_yasno_slots(slots: List[Dict[str, Any]], max_items: int = 5) -> str:
    outage_ranges: List[str] = []
    for s in slots or []:
        if not isinstance(s, dict):
            continue
        stype = str(s.get("type") or "").lower()
        if stype in ("definite", "possible", "outage"):
            st_min = s.get("start")
            en_min = s.get("end")
            if isinstance(st_min, (int, float)) and isinstance(en_min, (int, float)):
                sh, sm = divmod(int(st_min), 60)
                eh, em = divmod(int(en_min), 60)
                outage_ranges.append(f"{sh:02d}:{sm:02d}–{eh:02d}:{em:02d}")
    if not outage_ranges:
        return "відключень не заплановано"
    shown = outage_ranges[:max_items]
    extra = f" (+{len(outage_ranges) - max_items})" if len(outage_ranges) > max_items else ""
    return ", ".join(shown) + extra


async def _render_environment_payload(
    db: AsyncSession,
    user: User,
    facility_id: Optional[int] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Рендерить зведення обстановки: Повітряна тривога + YASNO + Погода / УкрГМЦ."""
    if not _is_admin_or_super(user) and user.facility_id is None:
        return (
            "⏳ Об'єкт ще не призначено адміністратором.",
            {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]},
        )

    facilities = await _get_accessible_facilities(db, user, limit=12)
    if not facilities:
        return (
            "🌤️ Активних об'єктів не знайдено.",
            {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]},
        )

    target_fac: Optional[Facility] = None
    if facility_id is not None:
        target_fac = next((f for f in facilities if f.id == facility_id), None)
    if target_fac is None:
        target_fac = facilities[0]

    from backend.app.services.alert_service import get_facility_alert
    from backend.app.services.weather_service import get_facility_weather
    from backend.app.services.yasno_service import (
        fetch_raw_yasno_schedule,
        get_facility_outage_schedule,
        resolve_yasno_region_id,
    )

    async def _safe_alert() -> Optional[Dict[str, Any]]:
        try:
            return await asyncio.wait_for(get_facility_alert(db, target_fac.id), timeout=6.0)
        except Exception:
            return None

    async def _safe_weather() -> Optional[Dict[str, Any]]:
        try:
            return await asyncio.wait_for(get_facility_weather(db, target_fac.id), timeout=6.0)
        except Exception:
            return None

    async def _safe_yasno() -> Optional[Dict[str, Any]]:
        try:
            if not getattr(target_fac, "yasno_enabled", False):
                return get_facility_outage_schedule(target_fac, None)
            dso_id = int(getattr(target_fac, "yasno_dso_id", None) or 902)
            region_id = resolve_yasno_region_id(dso_id, getattr(target_fac, "yasno_region_id", None))
            raw = await asyncio.wait_for(fetch_raw_yasno_schedule(region_id, dso_id, timeout_sec=5.0), timeout=6.0)
            return get_facility_outage_schedule(target_fac, raw)
        except Exception:
            return get_facility_outage_schedule(target_fac, None)

    alert_res, weather_res, yasno_res = await asyncio.gather(
        _safe_alert(), _safe_weather(), _safe_yasno()
    )

    lines = [f"🌤️ <b>Оперативна обстановка · {_esc_html(target_fac.name)}</b>\n"]

    # 1. Air Alerts
    if isinstance(alert_res, dict):
        a_icon = alert_res.get("icon", "🟢")
        a_title = alert_res.get("threat_title") or alert_res.get("level_label_ua") or "Спокійно"
        a_loc = alert_res.get("location_title") or alert_res.get("region_name") or ""
        if alert_res.get("is_active"):
            dur_m = int(alert_res.get("duration_minutes") or 0)
            dur_txt = f" ({dur_m} хв)" if dur_m > 0 else ""
            lines.append(f"🚨 <b>Тривога:</b> {a_icon} {_esc_html(a_title)}{dur_txt}" + (f" · {_esc_html(a_loc)}" if a_loc else ""))
            advice = alert_res.get("operator_advice")
            if advice:
                lines.append(f"   <i>{_esc_html(advice)}</i>")
        else:
            lines.append(f"🛡️ <b>Тривога:</b> {a_icon} {_esc_html(a_title)}" + (f" ({_esc_html(a_loc)})" if a_loc else ""))
    else:
        lines.append("🛡️ <b>Тривога:</b> дані тимчасово недоступні")

    # 2. YASNO Outages
    if isinstance(yasno_res, dict):
        if not yasno_res.get("enabled"):
            lines.append("\n💡 <b>Графік YASNO:</b> вимкнено для об'єкта")
        elif not yasno_res.get("configured"):
            lines.append("\n💡 <b>Графік YASNO:</b> групу не налаштовано")
        else:
            grp = yasno_res.get("group") or "—"
            st_lbl = yasno_res.get("status_label") or yasno_res.get("status") or "—"
            today_str = _format_yasno_slots(yasno_res.get("slots_today") or [])
            lines.append(f"\n💡 <b>YASNO (група {_esc_html(grp)}):</b> {_esc_html(st_lbl)}")
            lines.append(f"   • Сьогодні: {_esc_html(today_str)}")
            if yasno_res.get("slots_tomorrow"):
                tmrw_str = _format_yasno_slots(yasno_res.get("slots_tomorrow") or [])
                lines.append(f"   • Завтра: {_esc_html(tmrw_str)}")
            nxt = yasno_res.get("next_outage")
            if isinstance(nxt, dict) and nxt.get("label"):
                lines.append(f"   • Найближче: <b>{_esc_html(nxt['label'])}</b>")
    else:
        lines.append("\n💡 <b>Графік YASNO:</b> тимчасово недоступний")

    # 3. Weather + UHMC warnings
    if isinstance(weather_res, dict) and weather_res.get("temp_c") is not None:
        w_emoji = weather_res.get("icon_emoji") or "🌤️"
        t_fmt = weather_res.get("temp_formatted") or f"{weather_res.get('temp_c')}°C"
        f_fmt = weather_res.get("feels_like_formatted") or ""
        w_desc = weather_res.get("description") or ""
        wind = weather_res.get("wind_speed_mps")
        wind_txt = f" · 💨 {wind:.1f} м/с" if isinstance(wind, (int, float)) else ""
        feels_txt = f" (відчув. {f_fmt})" if f_fmt else ""
        lines.append(f"\n{w_emoji} <b>Погода ({_esc_html(weather_res.get('city') or '')}):</b> <b>{_esc_html(t_fmt)}</b>{feels_txt}, {_esc_html(w_desc)}{wind_txt}")
        warns = weather_res.get("warnings") or []
        if warns:
            top_w = warns[0]
            lines.append(f"   ⚠️ <b>УкрГМЦ ({_esc_html(top_w.get('level_ua', ''))}):</b> {_esc_html(top_w.get('event', ''))}")
        tip = weather_res.get("generator_tip")
        if tip:
            lines.append(f"   🔧 <i>{_esc_html(tip)}</i>")
    else:
        lines.append("\n🌤️ <b>Погода:</b> тимчасово недоступна")

    lines.append(f"\n<i>🕒 Оновлено: {now_facility().strftime('%H:%M:%S')}</i>")

    rows: List[List[Dict[str, Any]]] = []
    if len(facilities) > 1:
        fac_btns: List[Dict[str, Any]] = []
        for f in facilities[:6]:
            prefix = "✅ " if f.id == target_fac.id else "🏢 "
            fac_btns.append({"text": f"{prefix}{f.name[:16]}", "callback_data": f"env_fac:{f.id}"})
            if len(fac_btns) == 2:
                rows.append(fac_btns)
                fac_btns = []
        if fac_btns:
            rows.append(fac_btns)

    rows.append([
        {"text": "🔄 Оновити", "callback_data": f"env_fac:{target_fac.id}"},
        {"text": "📊 Стан", "callback_data": "gen_status"},
    ])
    rows.append([
        {"text": "🏠 Меню", "callback_data": "menu"},
        {"text": "⚡ Відкрити", "url": _smart_open_app_url()},
    ])
    return "\n".join(lines), {"inline_keyboard": rows}


async def _render_network_summary_payload(db: AsyncSession, user: User) -> Tuple[str, Dict[str, Any]]:
    """Зведена карта всіх об'єктів мережі (тільки для Admin / SuperAdmin)."""
    if not _is_admin_or_super(user):
        return (
            "🔒 Зведення мережі доступне лише адміністраторам.",
            {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]},
        )

    facilities = list(
        (await db.execute(select(Facility).order_by(Facility.id.asc()))).scalars().all()
    )
    gens = list(
        (await db.execute(select(Generator).where(Generator.is_active == True).order_by(Generator.id.asc()))).scalars().all()
    )
    stocks = list(
        (await db.execute(select(FuelStock).where(FuelStock.is_active == True).order_by(FuelStock.id.asc()))).scalars().all()
    )
    gen_ids = [g.id for g in gens]
    live_map = await compute_live_tank_levels_map(db, gens)
    maint_map = await _load_maintenance_map(db, gen_ids)
    faults_map = await _load_open_faults_count_map(db, gen_ids)

    running_cnt = sum(1 for g in gens if str(g.status or "").upper() == "RUNNING")
    low_tank_cnt = 0
    low_stock_cnt = 0
    to_warn_cnt = 0
    total_open_faults = sum(v[0] for v in faults_map.values())

    fac_lines: List[str] = []
    for fac in facilities:
        f_gens = [g for g in gens if g.facility_id == fac.id]
        f_stocks = [s for s in stocks if s.facility_id == fac.id]
        f_running = sum(1 for g in f_gens if str(g.status or "").upper() == "RUNNING")
        f_faults = sum(faults_map.get(g.id, (0, 0))[0] for g in f_gens)
        f_flags: List[str] = []

        max_rate = 0.0
        for g in f_gens:
            rate = float(getattr(g, "nominal_fuel_consumption_l_per_h", 0) or 0)
            max_rate = max(max_rate, rate)
            lvl = float(live_map.get(g.id, float(g.fuel_tank_level_l or 0)))
            if rate > 0 and (lvl / rate) < LOW_TANK_HOURS_THRESHOLD:
                low_tank_cnt += 1
                f_flags.append(f"🔴 бак &lt;2 год ({g.name})")
            ms = maint_map.get(g.id)
            if ms and (float(ms.next_due_hours or 0) - float(g.current_operating_hours or 0)) <= MAINTENANCE_WARN_HOURS:
                to_warn_cnt += 1
                f_flags.append(f"🔧 ТО ({g.name})")

        tot_stock_l = sum(float(s.current_balance_l or 0) for s in f_stocks)
        if max_rate > 0 and (tot_stock_l / max_rate) < LOW_STOCK_HOURS_THRESHOLD:
            low_stock_cnt += 1
            f_flags.append("🟠 склад &lt;10 год")
        if f_faults > 0:
            f_flags.append(f"⚠️ поломок: {f_faults}")

        status_icon = "🟢" if f_running > 0 else ("🔴" if f_flags else "⚪")
        flags_str = " · " + ", ".join(f_flags) if f_flags else " · ✅ норма"
        fac_lines.append(
            f"{status_icon} <b>{_esc_html(fac.name)}</b>: "
            f"{f_running}/{len(f_gens)} прац. · 🛢 {tot_stock_l:.0f} л{flags_str}"
        )

    header = (
        f"🏢 <b>Зведення мережі ({len(facilities)} об'єктів · {len(gens)} ген.)</b>\n"
        f"• Працює зараз: <b>{running_cnt}</b>\n"
        f"• Увага: баків &lt;2 год: <b>{low_tank_cnt}</b> · складів &lt;10 год: <b>{low_stock_cnt}</b> · ТО: <b>{to_warn_cnt}</b> · поломок: <b>{total_open_faults}</b>\n"
    )
    body = "\n".join(fac_lines[:15]) if fac_lines else "Активних об'єктів не знайдено."
    footer = f"\n\n<i>🕒 Оновлено: {now_facility().strftime('%H:%M:%S')}</i>"

    kb = {
        "inline_keyboard": [
            [
                {"text": "🔄 Оновити", "callback_data": "network_summary"},
                {"text": "📈 Звіти та PDF", "callback_data": "reports_menu"},
            ],
            [
                {"text": "📊 Стан", "callback_data": "gen_status"},
                {"text": "🔧 Поломки / ТО", "callback_data": "faults_hub"},
            ],
            [
                {"text": "🏠 Меню", "callback_data": "menu"},
                {"text": "⚡ Відкрити", "url": _smart_open_app_url()},
            ],
        ]
    }
    return f"{header}\n{body}{footer}", kb
