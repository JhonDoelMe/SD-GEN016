import time
import datetime
from datetime import timedelta
import asyncio
import logging
from zoneinfo import ZoneInfo
from typing import Dict, Any, Optional, Tuple, List, Set
import httpx
from sqlalchemy import select, and_, func
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.facility import Facility
from backend.app.models.notification import NotificationLog

logger = logging.getLogger("sd_gen016.yasno")

# Mapping of known Distribution System Operators (ОСР)
DSO_MAP: Dict[int, str] = {
    301: "ДТЕК Дніпровські електромережі (ДнЕМ)",
    303: "ЦЕК (Центральна енергетична компанія)",
    902: "ПрАТ «ДТЕК Київські електромережі»"
}

# Mapping of DSO ID -> YASNO Region ID
DSO_REGION_MAP: Dict[int, int] = {
    301: 3,
    303: 3,
    902: 25,
}

DEFAULT_YASNO_REGIONS: List[Dict[str, Any]] = [
    {
        "id": 3,
        "name": "Дніпро",
        "dsos": [
            {"id": 301, "name": "ДТЕК Дніпровські електромережі (ДнЕМ)", "region_id": 3},
            {"id": 303, "name": "ЦЕК (Центральна енергетична компанія)", "region_id": 3},
        ],
    },
    {
        "id": 25,
        "name": "Київ",
        "dsos": [
            {"id": 902, "name": "ПрАТ «ДТЕК Київські електромережі»", "region_id": 25},
        ],
    },
]

# In-memory cache: (region_id, dso_id) -> (timestamp, data_dict)
_YASNO_SCHEDULE_CACHE: Dict[Tuple[int, int], Tuple[float, Dict[str, Any]]] = {}
_YASNO_FETCH_BACKOFF: Dict[Tuple[int, int], Dict[str, float]] = {}
_YASNO_REGIONS_CACHE: Optional[Tuple[float, List[Dict[str, Any]]]] = None
CACHE_TTL_SECONDS = 900  # 15 minutes cache to protect upstream API
REGIONS_CACHE_TTL_SECONDS = 6 * 3600  # 6 hours cache for regions/DSOs metadata


def resolve_yasno_region_id(dso_id: Optional[int], explicit_region_id: Optional[int] = None) -> int:
    """Resolve correct YASNO region_id for a DSO (e.g. DSO 902 -> region 25 Kyiv, 301/303 -> region 3 Dnipro)."""
    if dso_id is not None and int(dso_id) in DSO_REGION_MAP:
        return DSO_REGION_MAP[int(dso_id)]
    if explicit_region_id is not None and int(explicit_region_id) > 0:
        return int(explicit_region_id)
    return 3


def _natural_group_sort_key(group_key: str) -> Tuple[int, int, str]:
    """Sort queue keys naturally: '1.1', '1.2', '2.1', ..., '10.1', '18.1', '60.1'."""
    parts = str(group_key).strip().split(".")
    try:
        major = int(parts[0])
        minor = int(parts[1]) if len(parts) > 1 else 0
        return (major, minor, str(group_key))
    except (ValueError, TypeError):
        return (9999, 9999, str(group_key))


async def fetch_yasno_regions_and_dsos(force_refresh: bool = False, timeout_sec: float = 8.0) -> Tuple[List[Dict[str, Any]], bool]:
    """Fetch available YASNO regions and DSOs dynamically from public API (with static fallback)."""
    global _YASNO_REGIONS_CACHE
    now_ts = time.time()
    if not force_refresh and _YASNO_REGIONS_CACHE is not None:
        ts, cached_regions = _YASNO_REGIONS_CACHE
        if (now_ts - ts) < REGIONS_CACHE_TTL_SECONDS:
            return cached_regions, True

    url = "https://app.yasno.ua/api/blackout-service/public/shutdowns/addresses/v2/regions"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "application/json",
        "Accept-Language": "uk-UA,uk;q=0.9",
    }
    try:
        async with httpx.AsyncClient(timeout=timeout_sec, follow_redirects=True) as client:
            resp = await client.get(url, headers=headers)
            if resp.status_code == 200:
                payload = resp.json()
                if isinstance(payload, list) and payload:
                    regions: List[Dict[str, Any]] = []
                    for reg in payload:
                        if not isinstance(reg, dict) or "id" not in reg:
                            continue
                        reg_id = int(reg["id"])
                        reg_name = str(reg.get("value") or reg.get("name") or f"Регіон #{reg_id}").strip()
                        dsos_out = []
                        for dso in (reg.get("dsos") or []):
                            if not isinstance(dso, dict) or "id" not in dso:
                                continue
                            dso_id = int(dso["id"])
                            raw_name = str(dso.get("name") or DSO_MAP.get(dso_id) or f"ОСР #{dso_id}").strip()
                            display_name = DSO_MAP.get(dso_id) or raw_name
                            DSO_REGION_MAP[dso_id] = reg_id
                            DSO_MAP[dso_id] = display_name
                            dsos_out.append({"id": dso_id, "name": display_name, "raw_name": raw_name, "region_id": reg_id})
                        if dsos_out:
                            regions.append({"id": reg_id, "name": reg_name, "dsos": dsos_out})
                    if regions:
                        _YASNO_REGIONS_CACHE = (now_ts, regions)
                        return regions, True
    except Exception as exc:
        logger.warning(f"Error fetching YASNO regions metadata: {exc}")

    if _YASNO_REGIONS_CACHE is not None:
        return _YASNO_REGIONS_CACHE[1], False
    return list(DEFAULT_YASNO_REGIONS), False


async def fetch_yasno_available_groups(
    region_id: Optional[int] = None,
    dso_id: int = 301,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """
    Fetch the live list of outage queue/group identifiers directly from YASNO planned-outages API.
    Automatically adapts whenever YASNO changes queue numbering (e.g. 1.1..18.1 or 1.1..60.1).
    """
    regions, regions_live = await fetch_yasno_regions_and_dsos(force_refresh=force_refresh)
    resolved_region = resolve_yasno_region_id(dso_id, region_id)
    raw = await fetch_raw_yasno_schedule(region_id=resolved_region, dso_id=dso_id, force_refresh=force_refresh)

    groups: List[str] = []
    is_live = False
    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(v, dict) and ("today" in v or "tomorrow" in v or "slots" in v):
                groups.append(str(k).strip())
        groups = sorted(set(groups), key=_natural_group_sort_key)
        is_live = len(groups) > 0

    all_dsos = []
    for r in regions:
        for d in r.get("dsos", []):
            all_dsos.append({
                "id": d["id"],
                "name": d["name"],
                "region_id": r["id"],
                "region_name": r["name"],
            })

    return {
        "region_id": resolved_region,
        "dso_id": int(dso_id),
        "dso_name": DSO_MAP.get(int(dso_id), f"ОСР #{dso_id}"),
        "groups": groups,
        "is_live": is_live,
        "regions": regions,
        "dsos": all_dsos,
        "regions_is_live": regions_live,
    }

# Set of already successfully dispatched alert keys: (facility_id, date_iso, slot_start_minute)
_SENT_YASNO_ALERTS: Set[Tuple[int, str, int]] = set()
# Counter of delivery attempts per alert key for bounded retries when sent == 0
_YASNO_ALERT_ATTEMPTS: Dict[Tuple[int, str, int], int] = {}
MAX_YASNO_ALERT_RETRIES = 3


def _format_minutes(mins: int) -> str:
    """Convert minutes from midnight (0..1440) to HH:MM format."""
    if mins >= 1440:
        return "24:00"
    h = mins // 60
    m = mins % 60
    return f"{h:02d}:{m:02d}"


def _format_time_left(total_minutes: int) -> str:
    """Format duration into friendly Ukrainian text, e.g. '2 год 15 хв' or '30 хв'."""
    if total_minutes <= 0:
        return "зараз"
    hours = total_minutes // 60
    minutes = total_minutes % 60
    parts = []
    if hours > 0:
        parts.append(f"{hours} год")
    if minutes > 0 or hours == 0:
        parts.append(f"{minutes} хв")
    return " ".join(parts)


def _extract_date_iso(day_obj: Any) -> Optional[str]:
    """Extract YYYY-MM-DD from YASNO day object's 'date' field if present."""
    if not isinstance(day_obj, dict):
        return None
    raw_date = day_obj.get("date")
    if isinstance(raw_date, str) and len(raw_date) >= 10:
        return raw_date[:10]
    return None


def _is_cached_schedule_current_day(cached_data: Dict[str, Any], today_iso: str) -> bool:
    """
    Verify that cached YASNO schedule's 'today' date matches current local date.
    Returns False if the cache contains a pre-midnight schedule from a previous day.
    """
    if not isinstance(cached_data, dict):
        return False
    for group_val in cached_data.values():
        if isinstance(group_val, dict) and "today" in group_val:
            today_date = _extract_date_iso(group_val.get("today"))
            if today_date and today_date != today_iso:
                return False
            if today_date == today_iso:
                return True
    return True


def _normalize_slot_type(raw_type: Any) -> str:
    """Normalize slot type string to 'Definite', 'Probable', or 'NotPlanned'."""
    val = str(raw_type or "NotPlanned").strip().lower()
    if val == "definite":
        return "Definite"
    if val == "probable":
        return "Probable"
    return "NotPlanned"


def _build_24h_timeline(
    slots: List[Dict[str, Any]],
    current_hour: Optional[int] = None
) -> List[Dict[str, Any]]:
    """Construct a 24-hour visual timeline array from YASNO slots."""
    timeline = []
    for h in range(24):
        h_start = h * 60
        h_end = (h + 1) * 60

        overlapping_types = []
        for s in (slots or []):
            if not isinstance(s, dict):
                continue
            try:
                s_start = int(float(s.get("start", 0)))
                s_end = int(float(s.get("end", 1440)))
            except (ValueError, TypeError):
                continue
            if max(s_start, h_start) < min(s_end, h_end):
                overlapping_types.append(_normalize_slot_type(s.get("type")))

        if "Definite" in overlapping_types:
            h_status = "DEFINITE"
        elif "Probable" in overlapping_types:
            h_status = "PROBABLE"
        else:
            h_status = "NOT_PLANNED"

        timeline.append({
            "hour": h,
            "label": f"{h:02d}",
            "time_range": f"{h:02d}:00 – {h+1:02d}:00",
            "status": h_status,
            "is_current": (current_hour == h)
        })
    return timeline


async def fetch_raw_yasno_schedule(
    region_id: int = 3,
    dso_id: int = 301,
    force_refresh: bool = False,
    timeout_sec: float = 8.0
) -> Optional[Dict[str, Any]]:
    """
    Fetch planned outages from YASNO public microservice with in-memory caching.
    Automatically invalidates pre-midnight cache when the local calendar day changes.
    """
    cache_key = (region_id, dso_id)
    now_ts = time.time()
    today_kyiv_iso = datetime.datetime.now(ZoneInfo("Europe/Kyiv")).strftime("%Y-%m-%d")

    if not force_refresh and cache_key in _YASNO_SCHEDULE_CACHE:
        cached_ts, cached_data = _YASNO_SCHEDULE_CACHE[cache_key]
        if (now_ts - cached_ts) < CACHE_TTL_SECONDS and _is_cached_schedule_current_day(cached_data, today_kyiv_iso):
            return cached_data

    backoff_state = _YASNO_FETCH_BACKOFF.get(cache_key)
    if not force_refresh and backoff_state and now_ts < backoff_state.get("backoff_until", 0.0):
        if cache_key in _YASNO_SCHEDULE_CACHE:
            cached_data = _YASNO_SCHEDULE_CACHE[cache_key][1]
            if _is_cached_schedule_current_day(cached_data, today_kyiv_iso):
                return cached_data
        return None

    url = f"https://app.yasno.ua/api/blackout-service/public/shutdowns/regions/{region_id}/dsos/{dso_id}/planned-outages"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/json",
        "Accept-Language": "uk-UA,uk;q=0.9"
    }

    try:
        async with httpx.AsyncClient(timeout=timeout_sec, follow_redirects=True) as client:
            resp = await client.get(url, headers=headers)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict):
                    _YASNO_SCHEDULE_CACHE[cache_key] = (now_ts, data)
                    _YASNO_FETCH_BACKOFF.pop(cache_key, None)
                    return data
            if resp.status_code in (403, 429, 500, 502, 503, 504):
                prev_errs = int((_YASNO_FETCH_BACKOFF.get(cache_key) or {}).get("consecutive_errors", 0))
                err_count = prev_errs + 1
                backoff_sec = min(900, 60 * (2 ** min(err_count - 1, 4)))
                _YASNO_FETCH_BACKOFF[cache_key] = {
                    "consecutive_errors": err_count,
                    "backoff_until": now_ts + backoff_sec,
                }
                cached_entry = _YASNO_SCHEDULE_CACHE.get(cache_key)
                cache_age = (now_ts - cached_entry[0]) if cached_entry else None
                if cached_entry and cache_age is not None and cache_age < 3600 and err_count < 5:
                    logger.info(
                        "YASNO API temporarily returned status %s for region %s, dso %s "
                        "(attempt #%d, backoff %ds) — using cache (age %.0fs)",
                        resp.status_code,
                        region_id,
                        dso_id,
                        err_count,
                        backoff_sec,
                        cache_age,
                    )
                else:
                    age_info = f"cache age {cache_age:.0f}s" if cache_age is not None else "cache empty"
                    logger.warning(
                        "YASNO API returned status %s for region %s, dso %s "
                        "(attempt #%d, %s, backoff %ds)",
                        resp.status_code,
                        region_id,
                        dso_id,
                        err_count,
                        age_info,
                        backoff_sec,
                    )
            else:
                logger.warning(f"YASNO API returned status {resp.status_code} for region {region_id}, dso {dso_id}")
    except httpx.RequestError as exc:
        err_desc = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
        prev_errs = int((_YASNO_FETCH_BACKOFF.get(cache_key) or {}).get("consecutive_errors", 0))
        err_count = prev_errs + 1
        backoff_sec = min(900, 60 * (2 ** min(err_count - 1, 4)))
        _YASNO_FETCH_BACKOFF[cache_key] = {
            "consecutive_errors": err_count,
            "backoff_until": now_ts + backoff_sec,
        }
        cached_entry = _YASNO_SCHEDULE_CACHE.get(cache_key)
        cache_age = (now_ts - cached_entry[0]) if cached_entry else None
        if cached_entry and cache_age is not None and cache_age < 3600 and err_count < 5:
            logger.info(
                "YASNO API transient error (%s) for region %s, dso %s "
                "(attempt #%d, backoff %ds) — using cache (age %.0fs)",
                err_desc,
                region_id,
                dso_id,
                err_count,
                backoff_sec,
                cache_age,
            )
        else:
            age_info = f"cache age {cache_age:.0f}s" if cache_age is not None else "cache empty"
            logger.warning(
                "Error requesting YASNO API (%s): %s (attempt #%d, %s, backoff %ds)",
                url,
                err_desc,
                err_count,
                age_info,
                backoff_sec,
            )
    except Exception as exc:
        err_desc = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
        logger.warning("Error requesting YASNO API (%s): %s", url, err_desc)

    # Fallback to cache ONLY if it belongs to the current local day (TZ15 K-1)
    if cache_key in _YASNO_SCHEDULE_CACHE:
        cached_data = _YASNO_SCHEDULE_CACHE[cache_key][1]
        if _is_cached_schedule_current_day(cached_data, today_kyiv_iso):
            return cached_data

    return None


def get_facility_outage_schedule(
    facility: Facility,
    raw_schedule: Optional[Dict[str, Any]] = None,
    current_dt: Optional[datetime.datetime] = None
) -> Dict[str, Any]:
    """
    Parse the outage schedule specifically for the given facility and group.
    Generates a full dashboard payload with 24-hour timeline, countdown and statuses.
    """
    facility_tz = ZoneInfo(facility.timezone or "Europe/Kyiv")
    now_local = current_dt or datetime.datetime.now(facility_tz)
    cur_minute = now_local.hour * 60 + now_local.minute

    dso_id = facility.yasno_dso_id or 301
    region_id = resolve_yasno_region_id(dso_id, facility.yasno_region_id)
    dso_name = DSO_MAP.get(dso_id, f"ОСР #{dso_id}")
    group_str = (facility.yasno_group or "").strip()

    base_response = {
        "enabled": bool(facility.yasno_enabled),
        "configured": bool(facility.yasno_enabled and group_str),
        "facility_id": facility.id,
        "facility_name": facility.name,
        "region_id": region_id,
        "dso_id": dso_id,
        "dso_name": dso_name,
        "group": group_str,
        "status": "DISABLED" if not facility.yasno_enabled else "NO_SCHEDULE",
        "status_label": "Вимкнено" if not facility.yasno_enabled else "Графік відсутній",
        "status_color": "muted",
        "message": "Моніторинг графіків вимкнено для цього об'єкта" if not facility.yasno_enabled else "Групу відключень не налаштовано",
        "next_outage": None,
        "timeline_today": [],
        "timeline_tomorrow": [],
        "timeline_day": "today",
        "slots_today": [],
        "slots_tomorrow": [],
        "today_status": None,
        "tomorrow_status": None,
        "updated_at": None,
        "yasno_updated_on": None,
        "checked_at": now_local.isoformat(),
        "is_cached": False,
    }

    if not facility.yasno_enabled or not group_str:
        return base_response

    if raw_schedule is None:
        cache_key = (region_id, dso_id)
        if cache_key in _YASNO_SCHEDULE_CACHE:
            raw_schedule = _YASNO_SCHEDULE_CACHE[cache_key][1]
            base_response["is_cached"] = True

    if not raw_schedule or not isinstance(raw_schedule, dict):
        base_response["message"] = "Дані YASNO тимчасово недоступні (очікується відповідь сервера)"
        return base_response

    # Look up matching group in raw_schedule
    group_data = raw_schedule.get(group_str)
    if not group_data and "." in group_str:
        # Fallback to main group if subgroup not listed
        main_group = group_str.split(".")[0]
        group_data = raw_schedule.get(main_group)
    if not group_data:
        # Try matching any sub-key starting with group (e.g. '3' matches '3.1')
        for k in raw_schedule.keys():
            if k == group_str or k.startswith(f"{group_str}."):
                group_data = raw_schedule[k]
                break

    if not group_data or not isinstance(group_data, dict):
        base_response["message"] = f"Групу «{group_str}» не знайдено в поточному розкладі YASNO"
        return base_response

    today_iso = now_local.strftime("%Y-%m-%d")
    raw_today = group_data.get("today") if isinstance(group_data.get("today"), dict) else {}
    raw_tomorrow = group_data.get("tomorrow") if isinstance(group_data.get("tomorrow"), dict) else {}

    raw_tomorrow_date = _extract_date_iso(raw_tomorrow)
    if raw_tomorrow_date == today_iso:
        # Midnight rollover: 'tomorrow' in the payload is actually today in local time
        today_data = raw_tomorrow
        tomorrow_data = {}
    else:
        today_data = raw_today
        tomorrow_data = raw_tomorrow

    slots_today = today_data.get("slots", []) if isinstance(today_data.get("slots"), list) else []
    slots_tomorrow = tomorrow_data.get("slots", []) if isinstance(tomorrow_data.get("slots"), list) else []
    updated_on = group_data.get("updatedOn")

    base_response["slots_today"] = slots_today
    base_response["slots_tomorrow"] = slots_tomorrow
    base_response["today_status"] = today_data.get("status") if isinstance(today_data, dict) else None
    base_response["tomorrow_status"] = tomorrow_data.get("status") if isinstance(tomorrow_data, dict) else None
    base_response["updated_at"] = updated_on
    base_response["yasno_updated_on"] = updated_on
    base_response["checked_at"] = now_local.isoformat()

    # 1. Determine current slot and status right now
    current_slot = None
    for s in slots_today:
        if not isinstance(s, dict):
            continue
        start_m = int(float(s.get("start", 0)))
        end_m = int(float(s.get("end", 1440)))
        if start_m <= cur_minute < end_m:
            current_slot = s
            break

    slot_type = _normalize_slot_type(current_slot.get("type", "NotPlanned")) if current_slot else "NotPlanned"
    base_response["is_outage_now"] = slot_type in ("Definite", "Probable")
    base_response["current_outage"] = None

    if slot_type == "Definite":
        base_response["status"] = "DEFINITE"
        base_response["status_label"] = "Відключення 🔴"
        base_response["status_color"] = "danger"
        start_val = int(float(current_slot.get("start", 0)))
        end_val = int(float(current_slot.get("end", 1440)))
        remaining = max(0, end_val - cur_minute)
        base_response["current_outage"] = {
            "start": _format_minutes(start_val),
            "end": _format_minutes(end_val),
            "type": slot_type,
            "remaining_minutes": remaining,
            "human_remaining": _format_time_left(remaining),
        }
        base_response["message"] = f"Планове відключення до {_format_minutes(end_val)} (залишилось {_format_time_left(remaining)})"
    elif slot_type == "Probable":
        base_response["status"] = "PROBABLE"
        base_response["status_label"] = "Можливе відключення 🟡"
        base_response["status_color"] = "warning"
        start_val = int(float(current_slot.get("start", 0)))
        end_val = int(float(current_slot.get("end", 1440)))
        remaining = max(0, end_val - cur_minute)
        base_response["current_outage"] = {
            "start": _format_minutes(start_val),
            "end": _format_minutes(end_val),
            "type": slot_type,
            "remaining_minutes": remaining,
            "human_remaining": _format_time_left(remaining),
        }
        base_response["message"] = f"Сіра зона: можливе знеструмлення до {_format_minutes(end_val)} (залишилось {_format_time_left(remaining)})"
    else:
        base_response["status"] = "NOT_PLANNED"
        base_response["status_label"] = "Світло є 🟢"
        base_response["status_color"] = "success"
        base_response["message"] = "Електропостачання в нормі (відключення не заплановано)"

    # 2. Find next upcoming outage today or tomorrow
    next_outage = None
    # Check remaining slots today
    for s in slots_today:
        if not isinstance(s, dict):
            continue
        st_type = _normalize_slot_type(s.get("type", "NotPlanned"))
        st_start = int(float(s.get("start", 0)))
        st_end = int(float(s.get("end", 1440)))
        if st_type in ("Definite", "Probable") and st_start > cur_minute:
            mins_until = st_start - cur_minute
            next_outage = {
                "day": "today",
                "start": _format_minutes(st_start),
                "end": _format_minutes(st_end),
                "type": st_type,
                "type_label": "Гарантоване" if st_type == "Definite" else "Можливе",
                "minutes_until": mins_until,
                "human_until": _format_time_left(mins_until)
            }
            break

    # If no upcoming outages today, look into tomorrow
    if not next_outage and slots_tomorrow:
        for s in slots_tomorrow:
            if not isinstance(s, dict):
                continue
            st_type = _normalize_slot_type(s.get("type", "NotPlanned"))
            if st_type in ("Definite", "Probable"):
                st_start = int(float(s.get("start", 0)))
                st_end = int(float(s.get("end", 1440)))
                mins_until = (1440 - cur_minute) + st_start
                next_outage = {
                    "day": "tomorrow",
                    "start": _format_minutes(st_start),
                    "end": _format_minutes(st_end),
                    "type": st_type,
                    "type_label": "Гарантоване" if st_type == "Definite" else "Можливе",
                    "minutes_until": mins_until,
                    "human_until": _format_time_left(mins_until)
                }
                break

    base_response["next_outage"] = next_outage
    if base_response["status"] == "NOT_PLANNED" and next_outage:
        day_word = "сьогодні" if next_outage["day"] == "today" else "завтра"
        base_response["message"] = f"Світло є. Наступне знеструмлення {day_word} о {next_outage['start']} (через {next_outage['human_until']})"

    # 3. Construct 24-hour visual timelines for today and tomorrow
    timeline_today = _build_24h_timeline(slots_today, current_hour=now_local.hour)
    timeline_tomorrow = _build_24h_timeline(slots_tomorrow, current_hour=None) if slots_tomorrow else []
    has_tomorrow_outages = any(h["status"] in ("DEFINITE", "PROBABLE") for h in timeline_tomorrow)

    timeline_day = "tomorrow" if (next_outage and next_outage.get("day") == "tomorrow" and has_tomorrow_outages) else "today"

    base_response["timeline_today"] = timeline_today
    base_response["timeline_tomorrow"] = timeline_tomorrow
    base_response["timeline_day"] = timeline_day
    return base_response


async def check_and_notify_yasno_outages(db: AsyncSession) -> List[Dict[str, Any]]:
    """
    Scans all facilities with YASNO monitoring enabled.
    Sends push notification to facility operators 20-35 minutes prior to scheduled outages.
    Persistent anti-duplicate protection via NotificationLog + bounded retry on delivery failure.
    """
    from backend.app.services.notification_service import send_push_notification

    result = await db.execute(
        select(Facility).where(
            Facility.yasno_enabled == True,  # noqa: E712
            Facility.yasno_group.isnot(None),
            Facility.yasno_group != ""
        )
    )
    facilities = result.scalars().all()
    if not facilities:
        return []

    dispatched = []
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_local = now_utc.astimezone(ZoneInfo("Europe/Kyiv"))
    today_iso = now_local.strftime("%Y-%m-%d")
    today_start_naive_utc = (
        now_local.replace(hour=0, minute=0, second=0, microsecond=0)
        .astimezone(datetime.timezone.utc)
        .replace(tzinfo=None)
    )

    for fac in facilities:
        try:
            dso_id = fac.yasno_dso_id or 301
            region_id = resolve_yasno_region_id(dso_id, fac.yasno_region_id)
            raw = await fetch_raw_yasno_schedule(region_id, dso_id)
            if not raw:
                continue

            parsed = get_facility_outage_schedule(fac, raw)
            next_outage = parsed.get("next_outage")
            if not next_outage or next_outage.get("day") != "today":
                continue

            mins_until = next_outage.get("minutes_until", 999)
            # Notification window: 20 to 35 minutes before start
            if 20 <= mins_until <= 35:
                # Slot start minute for deduplication
                start_str = next_outage.get("start", "00:00")
                try:
                    sh, sm = map(int, start_str.split(":"))
                    start_minute = sh * 60 + sm
                except Exception:
                    start_minute = 0

                alert_key = (fac.id, today_iso, start_minute)
                if alert_key in _SENT_YASNO_ALERTS:
                    continue

                slot_marker = f"(о {start_str})"
                # Persistent DB check: verify if already delivered today or count failed attempts
                existing_logs_res = await db.execute(
                    select(NotificationLog).where(
                        and_(
                            NotificationLog.event_type == "YASNO_OUTAGE_ALERT",
                            NotificationLog.facility_id == fac.id,
                            NotificationLog.created_at >= today_start_naive_utc,
                            NotificationLog.body.contains(slot_marker)
                        )
                    )
                )
                existing_logs = existing_logs_res.scalars().all()
                if any((lg.success_count or 0) > 0 for lg in existing_logs):
                    _SENT_YASNO_ALERTS.add(alert_key)
                    continue

                db_failed_attempts = len(existing_logs)
                mem_attempts = _YASNO_ALERT_ATTEMPTS.get(alert_key, 0)
                total_attempts = max(mem_attempts, db_failed_attempts)
                if total_attempts >= MAX_YASNO_ALERT_RETRIES:
                    _SENT_YASNO_ALERTS.add(alert_key)
                    continue

                type_label = "планове знеструмлення" if next_outage.get("type") == "Definite" else "можливе відключення"
                title = f"⚡ YASNO: {type_label.capitalize()} (Черга {fac.yasno_group})"
                body = (
                    f"Через {next_outage.get('human_until', '30 хв')} (о {start_str}) на об'єкті «{fac.name}» "
                    f"очікується {type_label}. Перевірте готовність генератора та рівень палива!"
                )

                push_res = await send_push_notification(
                    db=db,
                    title=title,
                    body=body,
                    event_type="YASNO_OUTAGE_ALERT",
                    facility_id=fac.id,
                    url="/"
                )
                sent_count = int((push_res or {}).get("sent", 0))
                if sent_count > 0:
                    # Ensure persistent NotificationLog exists even when send_push_notification is mocked in tests
                    check_after = await db.execute(
                        select(func.count(NotificationLog.id)).where(
                            and_(
                                NotificationLog.event_type == "YASNO_OUTAGE_ALERT",
                                NotificationLog.facility_id == fac.id,
                                NotificationLog.created_at >= today_start_naive_utc,
                                NotificationLog.body.contains(slot_marker),
                                NotificationLog.success_count > 0
                            )
                        )
                    )
                    if (check_after.scalar() or 0) == 0:
                        db.add(NotificationLog(
                            event_type="YASNO_OUTAGE_ALERT",
                            facility_id=fac.id,
                            title=title,
                            body=body,
                            recipients_count=sent_count,
                            success_count=sent_count,
                            failure_count=int((push_res or {}).get("failed", 0)),
                            created_at=now_utc.replace(tzinfo=None)
                        ))
                        await db.commit()

                    _SENT_YASNO_ALERTS.add(alert_key)
                    _YASNO_ALERT_ATTEMPTS.pop(alert_key, None)
                    dispatched.append({"facility_id": fac.id, "slot": start_str, "push": push_res})
                    logger.info(f"Dispatched YASNO outage alert for facility {fac.id} (group {fac.yasno_group}) at {start_str}")
                else:
                    failed_count = int((push_res or {}).get("failed", 0))
                    recipients_count = int((push_res or {}).get("recipients", 0))
                    is_skipped = bool((push_res or {}).get("skipped", False))
                    if failed_count == 0 and (is_skipped or recipients_count == 0):
                        reason = (push_res or {}).get("reason") or "no active recipients"
                        _SENT_YASNO_ALERTS.add(alert_key)
                        _YASNO_ALERT_ATTEMPTS.pop(alert_key, None)
                        logger.info(
                            f"YASNO outage alert for facility {fac.id} at {start_str} skipped/suppressed ({reason})."
                        )
                    else:
                        new_attempts = total_attempts + 1
                        _YASNO_ALERT_ATTEMPTS[alert_key] = new_attempts
                        if new_attempts >= MAX_YASNO_ALERT_RETRIES:
                            _SENT_YASNO_ALERTS.add(alert_key)
                        logger.warning(
                            f"YASNO outage alert for facility {fac.id} at {start_str} returned sent=0 "
                            f"(failed={failed_count}, attempt {new_attempts}/{MAX_YASNO_ALERT_RETRIES}); will retry if within window."
                        )
        except Exception as ex:
            logger.error(f"Error checking YASNO outage for facility {fac.id}: {ex}")

    return dispatched


async def run_yasno_checker_loop(interval_seconds: int = 180):
    """
    Background worker loop that checks upcoming YASNO outages periodically.
    """
    from backend.app.database import AsyncSessionLocal

    logger.info("Starting YASNO blackout outage checker loop...")
    consecutive_failures = 0
    while True:
        try:
            async with AsyncSessionLocal() as session:
                await check_and_notify_yasno_outages(session)
            consecutive_failures = 0
        except asyncio.CancelledError:
            logger.info("YASNO checker loop cancelled.")
            break
        except Exception as e:
            consecutive_failures += 1
            if consecutive_failures >= 3:
                logger.error(
                    "Persistent YASNO checker loop failure (#%d): %s",
                    consecutive_failures,
                    e,
                    exc_info=True,
                    extra={"component": "yasno_checker", "operation": "poll"},
                )
            else:
                logger.warning(
                    "Transient YASNO checker loop error (#%d): %s",
                    consecutive_failures,
                    e,
                    exc_info=True,
                    extra={"component": "yasno_checker", "operation": "poll"},
                )

        await asyncio.sleep(interval_seconds)
