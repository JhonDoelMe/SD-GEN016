"""Location resolution and personalized weather / air-alert indicators.

Privacy principles:
- Raw GPS coordinates are NEVER persisted to the database or written to logs.
- Coordinates are rounded to 2 decimal places (~1.1 km grid) before caching
  and reverse geocoding so multiple users in the same area share one cache entry.
- Administrative unit comparison (region + district) avoids noisy prompts when
  moving inside the same district (e.g. 40 km within one raion).
"""
import asyncio
import datetime
import logging
import math
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx

from backend.app.config import settings
from backend.app.services.settings_service import get_effective_int_setting, get_effective_str_setting

logger = logging.getLogger("sd_gen016.location")

_GEOCODE_CACHE: Dict[Tuple[float, float], Tuple[float, Dict[str, Any]]] = {}
_GEOCODE_TTL_SECONDS = 86400  # 24h
_LOC_WEATHER_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_LOC_ALERT_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}

_CITY_PREFIX_RE = re.compile(r"^(?:м\.|місто|смт\.?|с\.|село|селище)\s*", re.IGNORECASE)
_DISTRICT_SUFFIX_RE = re.compile(r"\s*(?:район|р-н|district)\.?$", re.IGNORECASE)
_REGION_SUFFIX_RE = re.compile(r"\s*(?:область|обл\.|region)\.?$", re.IGNORECASE)


def round_coords(lat: float, lon: float) -> Tuple[float, float]:
    """Round coordinates to 2 decimal places (~1.1 km grid) for privacy & caching."""
    return round(float(lat), 2), round(float(lon), 2)


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance between two coordinates in kilometers."""
    r = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def normalize_city_name(val: Optional[str]) -> str:
    s = (val or "").strip()
    s = _CITY_PREFIX_RE.sub("", s).strip()
    return s


def normalize_district_name(val: Optional[str]) -> str:
    s = (val or "").strip()
    s = _DISTRICT_SUFFIX_RE.sub("", s).strip()
    return s


def normalize_region_name(val: Optional[str]) -> str:
    s = (val or "").strip()
    low = s.lower()
    if low in ("київ", "м. київ", "місто київ", "kyiv", "kyiv city"):
        return "м. Київ"
    s = _REGION_SUFFIX_RE.sub("", s).strip()
    if not s:
        return ""
    if s.lower() == "київ":
        return "м. Київ"
    return s


def _is_kyiv_city(region: str, city: str) -> bool:
    r_low = (region or "").lower()
    c_low = normalize_city_name(city).lower()
    if "область" in r_low or r_low == "київська":
        return False
    return c_low in ("київ", "kyiv") or r_low in ("м. київ", "kyiv", "kyiv city")


def is_significant_location_change(
    current_region: Optional[str],
    current_district: Optional[str],
    current_city: Optional[str],
    new_region: Optional[str],
    new_district: Optional[str],
    new_city: Optional[str],
    distance_km: Optional[float] = None,
    min_distance_km: float = 15.0,
) -> bool:
    """Return True only when user moved to a different region/district (or Kyiv city <-> oblast).

    Suppresses prompts when moving inside the same district (even 40 km apart)
    and applies a minimum distance hysteresis near district borders.
    """
    cur_r = normalize_region_name(current_region).lower()
    new_r = normalize_region_name(new_region).lower()
    cur_d = normalize_district_name(current_district).lower()
    new_d = normalize_district_name(new_district).lower()
    cur_c = normalize_city_name(current_city).lower()
    new_c = normalize_city_name(new_city).lower()

    if not new_r and not new_c:
        return False

    # Special case: Kyiv city has alerts separate from Kyiv Oblast
    cur_kyiv_city = _is_kyiv_city(current_region or "", current_city or "")
    new_kyiv_city = _is_kyiv_city(new_region or "", new_city or "")
    if cur_kyiv_city != new_kyiv_city and (cur_kyiv_city or new_kyiv_city):
        if distance_km is not None and distance_km < min_distance_km:
            return False
        return True

    # Border hysteresis check
    if distance_km is not None and distance_km < min_distance_km:
        return False

    if cur_r and new_r and cur_r != new_r:
        return True

    if cur_d and new_d:
        return cur_d != new_d

    # Fallback when district is unavailable: compare normalized city names
    if cur_c and new_c:
        return cur_c != new_c

    return cur_r != new_r


async def reverse_geocode(lat: float, lon: float) -> Optional[Dict[str, Any]]:
    """Resolve rounded coordinates to {city, district, region, country_code, is_ukraine}."""
    rlat, rlon = round_coords(lat, lon)
    key = (rlat, rlon)
    now_ts = time.time()

    cached = _GEOCODE_CACHE.get(key)
    if cached and (now_ts - cached[0]) < _GEOCODE_TTL_SECONDS:
        return cached[1]

    url = "https://nominatim.openstreetmap.org/reverse"
    params = {
        "format": "jsonv2",
        "lat": f"{rlat:.2f}",
        "lon": f"{rlon:.2f}",
        "accept-language": "uk",
        "zoom": "10",
    }
    headers = {"User-Agent": f"SD-GEN016 ({settings.PRIMARY_DOMAIN}; weather-alerts-locator)"}

    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            resp = await client.get(url, params=params, headers=headers)
            if resp.status_code != 200:
                logger.info("Reverse geocode returned HTTP %s", resp.status_code)
                return cached[1] if cached else None
            data = resp.json()
    except Exception as exc:
        logger.info("Reverse geocode unavailable: %s", type(exc).__name__)
        return cached[1] if cached else None

    addr = data.get("address") or {}
    country_code = str(addr.get("country_code") or "").lower()
    raw_city = (
        addr.get("city")
        or addr.get("town")
        or addr.get("village")
        or addr.get("municipality")
        or addr.get("county")
        or ""
    )
    raw_district = addr.get("county") or addr.get("state_district") or addr.get("district") or ""
    raw_region = addr.get("state") or addr.get("region") or ""

    city = normalize_city_name(raw_city)
    if _is_kyiv_city(raw_region, city) or (not raw_region and city.lower() == "київ"):
        region = "м. Київ"
        city = "Київ"
        district = "Київ"
    else:
        region = raw_region.strip()
        if region and "область" not in region.lower() and country_code == "ua":
            region = f"{region} область"
        district = raw_district.strip() or city

    result = {
        "city": city,
        "district": district,
        "region": region,
        "country_code": country_code,
        "is_ukraine": country_code == "ua",
        "country": addr.get("country") or "",
    }
    _GEOCODE_CACHE[key] = (now_ts, result)
    return result


async def get_weather_for_location(
    city_name: str,
    region_name: str = "",
    force: bool = False,
) -> Dict[str, Any]:
    """Fetch normalized weather & MeteoAlarm warnings for an arbitrary city/region."""
    from backend.app.services import weather_service as ws

    clean_city = normalize_city_name(city_name) or (region_name or "").strip()
    if not clean_city:
        return {"is_available": False, "city": "Невідомо", "region": "", "warnings": [], "has_warnings": False, "max_warning_level": "none"}

    configured_provider = (get_effective_str_setting("weather_provider", "WEATHER_PROVIDER", "auto") or "auto").strip().lower()
    api_key = get_effective_str_setting("openweather_api_key", "OPENWEATHER_API_KEY", "")
    provider_order = ws._resolve_provider_order(configured_provider, bool(api_key))

    cache_key = f"loc_{configured_provider}_{clean_city.lower()}"
    now_ts = time.time()
    cache_minutes = get_effective_int_setting("weather_cache_minutes", "WEATHER_CACHE_MINUTES", settings.WEATHER_CACHE_MINUTES, min_value=1)
    cache_ttl = cache_minutes * 60

    cached = _LOC_WEATHER_CACHE.get(cache_key)
    if not force and cached and (now_ts - cached[0]) < cache_ttl:
        return cached[1]

    resolved_coords = ws.KNOWN_COORDINATES.get(clean_city.lower())
    if not resolved_coords and any(p in ("open_meteo", "met_no") for p in provider_order):
        resolved_coords = await ws.resolve_city_coordinates(clean_city)

    async def _fetch(prov: str) -> Optional[Dict[str, Any]]:
        if prov == "openweather":
            return await ws.fetch_openweather_normalized(clean_city, api_key)
        if prov == "open_meteo":
            return await ws.fetch_open_meteo_weather(clean_city, lat_lon=resolved_coords)
        if prov == "met_no":
            return await ws.fetch_met_no_weather(clean_city, lat_lon=resolved_coords)
        return None

    gathered = await asyncio.gather(
        *[_fetch(p) for p in provider_order],
        ws.fetch_meteoalarm_ukraine_warnings(force=force),
        return_exceptions=True,
    )
    provider_results = [r for r in gathered[:-1] if isinstance(r, dict)]
    all_warnings = gathered[-1] if not isinstance(gathered[-1], Exception) else []

    if not provider_results:
        return cached[1] if cached else {
            "is_available": False,
            "city": clean_city,
            "region": region_name or "",
            "warnings": [],
            "has_warnings": False,
            "max_warning_level": "none",
        }

    primary = dict(provider_results[0])
    primary["is_available"] = True
    primary["city"] = clean_city
    if region_name:
        primary["region"] = region_name

    # Filter MeteoAlarm warnings for this location
    try:
        matched_warnings = ws.match_meteoalarm_warnings(all_warnings, region_name or "", clean_city) if hasattr(ws, "match_meteoalarm_warnings") else []
    except Exception:
        matched_warnings = []
    primary["warnings"] = matched_warnings
    primary["has_warnings"] = bool(matched_warnings)
    if matched_warnings:
        lvl_rank = {"yellow": 1, "orange": 2, "red": 3}
        primary["max_warning_level"] = max(
            (str(w.get("level") or "yellow").lower() for w in matched_warnings),
            key=lambda lv: lvl_rank.get(lv, 0),
        )
    else:
        primary["max_warning_level"] = "none"

    primary["is_user_location"] = True
    _LOC_WEATHER_CACHE[cache_key] = (now_ts, primary)
    return primary


async def get_alert_for_location(
    city_name: str,
    region_name: str = "",
    force: bool = False,
) -> Dict[str, Any]:
    """Fetch fused air-alert state for an arbitrary confirmed Ukrainian city/region."""
    from backend.app.services import alert_service as als

    clean_city = normalize_city_name(city_name)
    clean_region = region_name.strip() or ("м. Київ" if clean_city.lower() == "київ" else "")
    cache_key = f"loc_alert_{clean_region.lower()}_{clean_city.lower()}"
    now_ts = time.time()
    cache_ttl = get_effective_int_setting("alerts_cache_seconds", "ALERTS_CACHE_SECONDS", settings.ALERTS_CACHE_SECONDS, min_value=5)

    cached = _LOC_ALERT_CACHE.get(cache_key)
    if not force and cached and (now_ts - cached[0]) < cache_ttl:
        return cached[1]

    token_in_ua = get_effective_str_setting("alerts_in_ua_token", "ALERTS_IN_UA_TOKEN", "")
    key_alarm = get_effective_str_setting("ukraine_alarm_api_key", "UKRAINE_ALARM_API_KEY", "")

    tasks = []
    task_names: List[str] = []
    if token_in_ua:
        tasks.append(als.AlertsInUaProvider(token_in_ua).fetch_alert(clean_region, clean_city, force=force))
        task_names.append("in_ua")
    if key_alarm:
        tasks.append(als.UkraineAlarmProvider(key_alarm).fetch_alert(clean_region, clean_city, force=force))
        task_names.append("ua_alarm")

    res_in_ua: Optional[Dict[str, Any]] = None
    res_ua_alarm: Optional[Dict[str, Any]] = None
    if tasks:
        outcomes = await asyncio.gather(*tasks, return_exceptions=True)
        for name, outcome in zip(task_names, outcomes):
            if isinstance(outcome, dict):
                if name == "in_ua":
                    res_in_ua = outcome
                elif name == "ua_alarm":
                    res_ua_alarm = outcome

    raw_result = als.fuse_provider_results(res_in_ua, res_ua_alarm)
    if not raw_result:
        if cached and (token_in_ua or key_alarm):
            return cached[1]
        mock_res = await als.MockAlertProvider().fetch_alert(clean_region, clean_city, force=force)
        raw_result = als.fuse_provider_results(mock_res, None)

    level = raw_result.get("level", als.AlertLevel.GREEN.value)
    threat_type = raw_result.get("threat_type", als.AlertThreatType.NONE.value)
    title, threat_icon = als.get_threat_display_info(threat_type, level)
    icon_map = {"green": "🟢", "yellow": "🟡", "red": "🔴"}

    started_at_val = raw_result.get("started_at")
    duration_minutes = raw_result.get("duration_minutes", 0)
    if raw_result.get("is_active") and started_at_val and not duration_minutes:
        try:
            dt_start = datetime.datetime.fromisoformat(str(started_at_val).replace("Z", "+00:00"))
            now_dt = datetime.datetime.now(datetime.timezone.utc)
            duration_minutes = max(0, int((now_dt - dt_start).total_seconds() // 60))
        except Exception:
            duration_minutes = 0

    alert_data = {
        "level": level,
        "is_active": bool(raw_result.get("is_active", False)),
        "threat_type": threat_type,
        "threat_title": title,
        "threat_icon": threat_icon,
        "icon": icon_map.get(level, "🟢"),
        "city": clean_city or clean_region,
        "region_name": clean_region or clean_city,
        "location_title": raw_result.get("location_title") or clean_city or clean_region,
        "started_at": started_at_val,
        "duration_minutes": duration_minutes,
        "source": raw_result.get("source") or "",
        "is_user_location": True,
    }
    _LOC_ALERT_CACHE[cache_key] = (now_ts, alert_data)
    return alert_data
