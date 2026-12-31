# -*- coding: utf-8 -*-
import asyncio
import time
import re
import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from typing import Dict, Any, Optional, Tuple, List
import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.config import settings
from backend.app.models.facility import Facility
from backend.app.core.timezone import now_utc, now_facility
from backend.app.services.settings_service import get_effective_str_setting, get_effective_int_setting, get_runtime_timezone

logger = logging.getLogger("sd_gen016.weather")

UA_WEEKDAYS_SHORT = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Нд"]

METEOALARM_UA_FEED_URL = "https://feeds.meteoalarm.org/api/v1/warnings/feeds-ukraine"
METEOALARM_CACHE_TTL_SEC = 900  # 15 minutes
MET_NO_USER_AGENT = "SD-GEN016/6.1 (https://sdgen.pp.ua; contact@sdgen.pp.ua)"

WEATHER_PROVIDER_LABELS: Dict[str, str] = {
    "open_meteo": "Open-Meteo",
    "met_no": "Yr.no (Met.no)",
    "openweather": "OpenWeatherMap",
}

# In-memory cache: city_key -> (timestamp, weather_dict)
_WEATHER_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
# In-memory geocoding cache: city_lower -> (lat, lon)
_GEO_CACHE: Dict[str, Tuple[float, float]] = {}
# Feed-level MeteoAlarm cache: (timestamp, parsed_warnings_list)
_METEOALARM_CACHE: Optional[Tuple[float, List[Dict[str, Any]]]] = None
# Deduplication cache for dispatched weather push warnings: (facility_id, signature) -> dispatched_ts
_DISPATCHED_WEATHER_WARNINGS: Dict[Tuple[int, str], float] = {}

# Known coordinates for major Ukrainian cities to avoid extra geocoding calls
KNOWN_COORDINATES: Dict[str, Tuple[float, float]] = {
    "самар": (48.6358, 35.2595),
    "новомосковськ": (48.6358, 35.2595),
    "дніпро": (48.4647, 35.0462),
    "київ": (50.4501, 30.5234),
    "львів": (49.8397, 24.0297),
    "харків": (49.9935, 36.2304),
    "одеса": (46.4825, 30.7233),
    "запоріжжя": (47.8388, 35.1396),
    "кривий ріг": (47.9105, 33.3918),
    "миколаїв": (46.9750, 31.9946),
    "вінниця": (49.2331, 28.4682),
    "полтава": (49.5883, 34.5514),
    "чернігів": (51.4982, 31.2893),
    "черкаси": (49.4444, 32.0598),
    "житомир": (50.2547, 28.6587),
    "суми": (50.9077, 34.7981),
    "хмельницький": (49.4230, 26.9871),
    "чернівці": (48.2921, 25.9358),
    "рівне": (50.6199, 26.2516),
    "івано-франківськ": (48.9226, 24.7111),
    "тернопіль": (49.5535, 25.5948),
    "луцьк": (50.7472, 25.3254),
    "ужгород": (48.6208, 22.2879),
    "нікополь": (47.5760, 34.3980),
    "павлоград": (48.5167, 35.8667),
    "кам'янське": (48.5132, 34.6139),
    "кременчук": (49.0630, 33.4040),
    "біла церква": (49.7989, 30.1153),
    "бровари": (50.5113, 30.7900),
    "бориспіль": (50.3540, 30.9570),
    "ірпінь": (50.5186, 30.2397),
    "буча": (50.5489, 30.2208),
}


def map_icon_to_emoji(icon_code: str) -> str:
    """Конвертує OpenWeather icon код у зрозумілий емодзі для плашки."""
    code = (icon_code or "").lower()
    if code.startswith("01"):
        return "☀️" if "d" in code else "🌙"
    if code.startswith("02"):
        return "⛅"
    if code.startswith("03") or code.startswith("04"):
        return "☁️"
    if code.startswith("09") or code.startswith("10"):
        return "🌧️"
    if code.startswith("11"):
        return "⛈️"
    if code.startswith("13"):
        return "❄️"
    if code.startswith("50"):
        return "🌫️"
    return "⛅"


# Mapping oblast patterns to official Ukrainian oblast names
OBLAST_MAP: Dict[str, str] = {
    "дніпропетровськ": "Дніпропетровська область",
    "київськ": "Київська область",
    "львівськ": "Львівська область",
    "харківськ": "Харківська область",
    "одеськ": "Одеська область",
    "запорізьк": "Запорізька область",
    "миколаївськ": "Миколаївська область",
    "вінницьк": "Вінницька область",
    "полтавськ": "Полтавська область",
    "чернігівськ": "Чернігівська область",
    "черкаськ": "Черкаська область",
    "житомирськ": "Житомирська область",
    "сумськ": "Сумська область",
    "хмельницьк": "Хмельницька область",
    "чернівецьк": "Чернівецька область",
    "рівненськ": "Рівненська область",
    "івано-франківськ": "Івано-Франківська область",
    "тернопільськ": "Тернопільська область",
    "волинськ": "Волинська область",
    "закарпатськ": "Закарпатська область",
    "кіровоградськ": "Кіровоградська область",
    "донецьк": "Донецька область",
    "луганськ": "Луганська область",
    "херсонськ": "Херсонська область",
    "крим": "Автономна Республіка Крим",
}

OBLAST_EN_MAP: Dict[str, Tuple[str, ...]] = {
    "Дніпропетровська область": ("dnipropetrovsk", "дніпропетровськ"),
    "Київська область": ("kyiv oblast", "київській області", "київськ"),
    "м. Київ": ("kyiv", "київ"),
    "Львівська область": ("lviv", "львівськ"),
    "Харківська область": ("kharkiv", "харківськ"),
    "Одеська область": ("odessa", "odesa", "одеськ"),
    "Запорізька область": ("zaporizhia", "zaporizhzhia", "запорізьк"),
    "Миколаївська область": ("mykolaiv", "миколаївськ"),
    "Вінницька область": ("vinnytsia", "вінницьк"),
    "Полтавська область": ("poltava", "полтавськ"),
    "Чернігівська область": ("chernihiv", "чернігівськ"),
    "Черкаська область": ("cherkasy", "черкаськ"),
    "Житомирська область": ("zhytomyr", "житомирськ"),
    "Сумська область": ("sumy", "сумськ"),
    "Хмельницька область": ("khmelnytskyi", "хмельницьк"),
    "Чернівецька область": ("chernivtsi", "чернівецьк"),
    "Рівненська область": ("rivne", "рівненськ"),
    "Івано-Франківська область": ("ivano-frankivsk", "івано-франківськ"),
    "Тернопільська область": ("ternopil", "тернопільськ"),
    "Волинська область": ("volyn", "волинськ"),
    "Закарпатська область": ("zakarpattia", "закарпатськ"),
    "Кіровоградська область": ("kirovohrad", "кіровоградськ"),
    "Донецька область": ("donetsk", "донецьк"),
    "Луганська область": ("luhansk", "луганськ"),
    "Херсонська область": ("kherson", "херсонськ"),
    "Автономна Республіка Крим": ("crimea", "крим"),
}

AWARENESS_TYPE_ICONS: Dict[str, str] = {
    "1": "🌬️",   # wind
    "2": "❄️",    # snow-ice
    "3": "⛈️",   # thunderstorm
    "4": "🌫️",   # fog
    "5": "🌡️",   # high-temperature
    "6": "🥶",   # low-temperature
    "7": "🌊",   # coastal-event
    "8": "🔥",   # forest-fire
    "9": "🏔️",   # avalanches
    "10": "🌧️",  # rain
    "12": "🌊",  # flooding
    "13": "🌊",  # rain-flood
}

CITY_CANONICAL: Dict[str, str] = {
    "самар": "Самар",
    "новомосковськ": "Самар",
    "дніпро": "Дніпро",
    "кривий ріг": "Кривий Ріг",
    "павлоград": "Павлоград",
    "нікополь": "Нікополь",
    "кам'янське": "Кам'янське",
    "київ": "Київ",
    "біла церква": "Біла Церква",
    "бровари": "Бровари",
    "бориспіль": "Бориспіль",
    "ірпінь": "Ірпінь",
    "буча": "Буча",
    "львів": "Львів",
    "харків": "Харків",
    "одеса": "Одеса",
    "запоріжжя": "Запоріжжя",
    "миколаїв": "Миколаїв",
    "вінниця": "Вінниця",
    "полтава": "Полтава",
    "кременчук": "Кременчук",
    "чернігів": "Чернігів",
    "черкаси": "Черкаси",
    "житомир": "Житомир",
    "суми": "Суми",
    "хмельницький": "Хмельницький",
    "чернівці": "Чернівці",
    "рівне": "Рівне",
    "івано-франківськ": "Івано-Франківськ",
    "тернопіль": "Тернопіль",
    "луцьк": "Луцьк",
    "ужгород": "Ужгород",
    "кропивницький": "Кропивницький",
    "херсон": "Херсон",
}

CITY_TO_REGION: Dict[str, str] = {
    "самар": "Дніпропетровська область",
    "новомосковськ": "Дніпропетровська область",
    "дніпро": "Дніпропетровська область",
    "кривий ріг": "Дніпропетровська область",
    "павлоград": "Дніпропетровська область",
    "нікополь": "Дніпропетровська область",
    "кам'янське": "Дніпропетровська область",
    "київ": "м. Київ",
    "біла церква": "Київська область",
    "бровари": "Київська область",
    "бориспіль": "Київська область",
    "ірпінь": "Київська область",
    "буча": "Київська область",
    "львів": "Львівська область",
    "харків": "Харківська область",
    "одеса": "Одеська область",
    "запоріжжя": "Запорізька область",
    "миколаїв": "Миколаївська область",
    "вінниця": "Вінницька область",
    "полтава": "Полтавська область",
    "кременчук": "Полтавська область",
    "чернігів": "Чернігівська область",
    "черкаси": "Черкаська область",
    "житомир": "Житомирська область",
    "суми": "Сумська область",
    "хмельницький": "Хмельницька область",
    "чернівці": "Чернівецька область",
    "рівне": "Рівненська область",
    "івано-франківськ": "Івано-Франківська область",
    "тернопіль": "Тернопільська область",
    "луцьк": "Волинська область",
    "ужгород": "Закарпатська область",
    "кропивницький": "Кіровоградська область",
    "херсон": "Херсонська область",
}


def clean_city_and_region(
    city_raw: Optional[str] = None,
    address_raw: Optional[str] = None,
    name_raw: Optional[str] = None
) -> Tuple[str, str]:
    """
    Очищує та уніфікує назву міста й області для об'єкта,
    усуваючи дублювання та префікси (напр. 'Самар, Дніпропетровська область.' -> ('Самар', 'Дніпропетровська область')).
    """
    all_text = f"{city_raw or ''} {address_raw or ''} {name_raw or ''}"
    lower_all = all_text.lower()

    # 1. Пошук назви області
    detected_region: Optional[str] = None
    for pattern, reg_name in OBLAST_MAP.items():
        if pattern in lower_all:
            detected_region = reg_name
            break

    # 2. Виділення чистого міста
    clean_city: Optional[str] = None
    if city_raw and city_raw.strip():
        city_clean = re.sub(r'^(?:м\.|місто|смт|с\.)\s*', '', city_raw.strip(), flags=re.I)
        city_clean = re.sub(r'[,;].*$', '', city_clean).strip(' .,')

        for k, canon in CITY_CANONICAL.items():
            if re.search(r'\b' + re.escape(k) + r'\b', city_raw.lower()):
                clean_city = canon
                break

        if not clean_city and city_clean:
            if not any(obl in city_clean.lower() for obl in ["область", "обл", "район"]):
                clean_city = city_clean.title()

    if not clean_city:
        for k, canon in CITY_CANONICAL.items():
            if re.search(r'\b' + re.escape(k) + r'\b', lower_all):
                clean_city = canon
                break

    if not clean_city:
        m = re.search(r'(?:м\.|місто|смт)\s*([А-Яа-яІіЇїЄєҐґ\'-]+)', all_text, re.I)
        if m:
            found = m.group(1).strip()
            if not any(obl in found.lower() for obl in ["область", "обл"]):
                clean_city = found.title()

    if not clean_city:
        clean_city = "Київ"

    # 3. Узгодження області
    if not detected_region:
        detected_region = CITY_TO_REGION.get(clean_city.lower())

    if clean_city.lower() == "київ":
        detected_region = "м. Київ"

    if not detected_region:
        detected_region = "Україна"

    return clean_city, detected_region


def clear_weather_cache(city: Optional[str] = None) -> None:
    """Очищує оперативний кеш погоди та попереджень MeteoAlarm."""
    global _WEATHER_CACHE, _METEOALARM_CACHE
    if city:
        _WEATHER_CACHE.pop(f"weather_{city.lower()}", None)
    else:
        _WEATHER_CACHE.clear()
        _METEOALARM_CACHE = None


def extract_city_from_facility(facility: Facility) -> str:
    """Визначає чисту назву міста для об'єкта без дублювання області."""
    clean_c, _ = clean_city_and_region(
        city_raw=getattr(facility, "city", None),
        address_raw=facility.address,
        name_raw=facility.name
    )
    return clean_c


def get_generator_weather_tip(
    temp_c: float,
    humidity: int,
    rain: bool,
    forecast_days: Optional[List[Dict[str, Any]]] = None
) -> str:
    """Формує корисну інженерну пораду для оператора генератора з урахуванням прогнозу на 5 днів."""
    if temp_c < -10.0:
        base_tip = "Сильний мороз! Загусання ДП, перевірте заряд АКБ та підігрів картера перед пуском."
    elif temp_c < 0.0:
        base_tip = "Заморозки: використовуйте зимове ДП. Рекомендується короткий прогрів двигуна (3–5 хв)."
    elif temp_c > 30.0:
        base_tip = "Спека: підвищений ризик перегріву. Контролюйте рівень оливи та вільний приплив повітря."
    elif rain:
        base_tip = "Опади: забезпечте надійне укриття панелі керування та електробезпеку контактів."
    else:
        base_tip = "Оптимальні погодні умови для стабільної експлуатації генератора."

    if forecast_days and temp_c >= 0.0:
        min_future = min((d.get("temp_min_c", temp_c) for d in forecast_days), default=temp_c)
        if min_future < -8.0:
            base_tip += f" Увага: у найближчі дні очікується сильний мороз (до {min_future:.0f}°C) — завчасно підготуйте зимове ДП та АКБ."
        elif min_future < 0.0:
            base_tip += f" Прогноз: у найближчі дні очікуються заморозки (до {min_future:.0f}°C) — перевірте зимове паливо."

    return base_tip


def parse_5day_forecast(forecast_data: Optional[Dict[str, Any]], max_days: int = 5) -> List[Dict[str, Any]]:
    """
    Агрегує 3-годинні інтервали OpenWeather (/data/2.5/forecast) у щоденний прогноз на 5 днів
    (мін/макс температура, денна іконка, опис та ймовірність опадів).
    """
    if not forecast_data or not isinstance(forecast_data, dict):
        return []
    slots = forecast_data.get("list")
    if not slots or not isinstance(slots, list):
        return []

    by_date: Dict[str, List[Dict[str, Any]]] = {}
    for item in slots:
        dt_txt = str(item.get("dt_txt") or "")
        if len(dt_txt) < 10:
            continue
        day_str = dt_txt[:10]  # YYYY-MM-DD
        by_date.setdefault(day_str, []).append(item)

    if not by_date:
        return []

    sorted_dates = sorted(by_date.keys())
    today_str = now_facility().strftime("%Y-%m-%d")

    # Якщо для сьогодні залишилось лише 1-2 нічні слоти і попереду є повні 5 днів — показуємо наступні 5 днів
    if len(sorted_dates) > max_days and sorted_dates[0] == today_str and len(by_date[today_str]) <= 2:
        sorted_dates = sorted_dates[1:1 + max_days]
    else:
        sorted_dates = sorted_dates[:max_days]

    result_days: List[Dict[str, Any]] = []
    for d_str in sorted_dates:
        day_slots = by_date[d_str]
        temps_min = []
        temps_max = []
        pops = []
        chosen_slot = day_slots[len(day_slots) // 2]

        for s in day_slots:
            m = s.get("main") or {}
            t = m.get("temp")
            t_min = m.get("temp_min", t)
            t_max = m.get("temp_max", t)
            if t_min is not None:
                temps_min.append(float(t_min))
            if t_max is not None:
                temps_max.append(float(t_max))
            pop_val = s.get("pop", 0.0)
            if pop_val is not None:
                pops.append(float(pop_val))

            # Віддаємо перевагу денному слоту (12:00 або 15:00) для репрезентативної іконки дня
            dt_t = str(s.get("dt_txt") or "")
            if "12:00:00" in dt_t or "15:00:00" in dt_t:
                chosen_slot = s

        if not temps_min or not temps_max:
            continue

        min_c = round(min(temps_min), 1)
        max_c = round(max(temps_max), 1)
        min_int = int(round(min_c))
        max_int = int(round(max_c))

        w_arr = chosen_slot.get("weather") or [{}]
        w_first = w_arr[0] if w_arr else {}
        raw_icon = str(w_first.get("icon") or "02d")
        # Для денної картки прогнозу використовуємо денну іконку (☀️ замість 🌙)
        day_icon = raw_icon.replace("n", "d") if len(day_icon := raw_icon) == 3 else "02d"
        desc = str(w_first.get("description") or "Хмарно").capitalize()
        pop_pct = int(round(max(pops) * 100)) if pops else 0

        try:
            dt_obj = datetime.strptime(d_str, "%Y-%m-%d")
            wd_short = UA_WEEKDAYS_SHORT[dt_obj.weekday()]
            day_label = f"{wd_short}, {dt_obj.strftime('%d.%m')}"
        except Exception:
            day_label = d_str

        result_days.append({
            "date": d_str,
            "day_label": day_label,
            "temp_min_c": min_c,
            "temp_max_c": max_c,
            "temp_min_formatted": f"{'+' if min_int > 0 else ''}{min_int}°",
            "temp_max_formatted": f"{'+' if max_int > 0 else ''}{max_int}°",
            "icon_code": day_icon,
            "icon_emoji": map_icon_to_emoji(day_icon),
            "description": desc,
            "pop_percent": pop_pct,
        })

    return result_days


async def fetch_openweather_data(
    city: str,
    api_key: str
) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Виконує паралельний асинхронний запит до OpenWeatherMap:
    1) Поточна погода (/data/2.5/weather)
    2) Прогноз на 5 днів (/data/2.5/forecast)
    """
    city_clean = city.strip()
    city_lower = city_clean.lower()

    lat_lon = KNOWN_COORDINATES.get(city_lower)

    async with httpx.AsyncClient(timeout=6.0) as client:
        # Якщо координат немає у словнику — запитуємо через Geocoding API
        if not lat_lon:
            try:
                geo_url = f"https://api.openweathermap.org/geo/1.0/direct?q={city_clean},UA&limit=1&appid={api_key}"
                geo_res = await client.get(geo_url)
                if geo_res.status_code == 200:
                    geo_data = geo_res.json()
                    if geo_data and len(geo_data) > 0:
                        lat_lon = (geo_data[0]["lat"], geo_data[0]["lon"])
            except Exception as e:
                logger.warning(f"Помилка геокодування OpenWeather для міста {city_clean}: {e}")

        if lat_lon:
            q_params = f"lat={lat_lon[0]}&lon={lat_lon[1]}&units=metric&lang=ua&appid={api_key}"
        else:
            q_params = f"q={city_clean},UA&units=metric&lang=ua&appid={api_key}"

        weather_url = f"https://api.openweathermap.org/data/2.5/weather?{q_params}"
        forecast_url = f"https://api.openweathermap.org/data/2.5/forecast?{q_params}"

        current_data: Optional[Dict[str, Any]] = None
        forecast_days: List[Dict[str, Any]] = []

        try:
            w_res, f_res = await asyncio.gather(
                client.get(weather_url),
                client.get(forecast_url),
                return_exceptions=True
            )

            if not isinstance(w_res, Exception):
                if w_res.status_code == 200:
                    current_data = w_res.json()
                elif w_res.status_code == 404 and city_lower != "київ":
                    fb_url = f"https://api.openweathermap.org/data/2.5/weather?q=Kyiv,UA&units=metric&lang=ua&appid={api_key}"
                    fb_res = await client.get(fb_url)
                    if fb_res.status_code == 200:
                        current_data = fb_res.json()

            if not isinstance(f_res, Exception):
                if f_res.status_code == 200:
                    forecast_days = parse_5day_forecast(f_res.json())
                elif f_res.status_code == 404 and city_lower != "київ":
                    fb_fc_url = f"https://api.openweathermap.org/data/2.5/forecast?q=Kyiv,UA&units=metric&lang=ua&appid={api_key}"
                    fb_fc_res = await client.get(fb_fc_url)
                    if fb_fc_res.status_code == 200:
                        forecast_days = parse_5day_forecast(fb_fc_res.json())
        except Exception as e:
            logger.error(f"Помилка запиту погоди OpenWeather: {e}")
            return None, []

    return current_data, forecast_days


def _format_signed_temp(temp_c: float) -> str:
    return f"{'+' if temp_c > 0 else ''}{temp_c:.1f}°C"


def _compute_feels_like_c(temp_c: float, humidity: int, wind_mps: float) -> float:
    """Standard meteorological apparent temperature (Wind Chill for cold, Heat Index for hot)."""
    wind_kmh = max(0.0, wind_mps * 3.6)
    if temp_c <= 10.0 and wind_kmh >= 4.8:
        wc = 13.12 + 0.6215 * temp_c - 11.37 * (wind_kmh ** 0.16) + 0.3965 * temp_c * (wind_kmh ** 0.16)
        return round(wc, 1)
    if temp_c >= 27.0 and humidity >= 40:
        rh = float(humidity)
        t = temp_c
        hi = (
            -8.78469475556
            + 1.61139411 * t
            + 2.33854883889 * rh
            - 0.14611605 * t * rh
            - 0.012308094 * t * t
            - 0.0164248277778 * rh * rh
            + 0.002211732 * t * t * rh
            + 0.00072546 * t * rh * rh
            - 0.000003582 * t * t * rh * rh
        )
        return round(hi, 1)
    return round(temp_c, 1)


def _condition_group_from_owm_icon(icon_code: str, description: str = "") -> str:
    prefix = str(icon_code or "02d")[:2]
    desc_low = str(description or "").lower()
    if prefix == "11" or "гроз" in desc_low or "thunder" in desc_low:
        return "thunderstorm"
    if prefix == "13" or "сніг" in desc_low or "snow" in desc_low or "sleet" in desc_low:
        return "snow"
    if prefix in ("09", "10") or "дощ" in desc_low or "злив" in desc_low or "мряк" in desc_low or "rain" in desc_low:
        return "rain"
    if prefix == "50" or "туман" in desc_low or "fog" in desc_low or "mist" in desc_low:
        return "fog"
    if prefix == "01":
        return "clear"
    return "cloudy"


def _map_wmo_code(code: int, is_day: bool = True) -> Tuple[str, str, str]:
    """Maps Open-Meteo WMO weather interpretation code to (description_uk, owm_icon_code, condition_group)."""
    suffix = "d" if is_day else "n"
    if code == 0:
        return "Ясно", f"01{suffix}", "clear"
    if code == 1:
        return "Переважно ясно", f"02{suffix}", "clear"
    if code == 2:
        return "Мінлива хмарність", f"03{suffix}", "cloudy"
    if code == 3:
        return "Хмарно", f"04{suffix}", "cloudy"
    if code in (45, 48):
        return "Туман", f"50{suffix}", "fog"
    if code in (51, 53, 55):
        return "Мряка", f"09{suffix}", "rain"
    if code in (56, 57):
        return "Крижана мряка", f"09{suffix}", "rain"
    if code in (61, 80):
        return "Невеликий дощ", f"10{suffix}", "rain"
    if code in (63, 81):
        return "Дощ", f"10{suffix}", "rain"
    if code in (65, 82):
        return "Сильний дощ", f"09{suffix}", "rain"
    if code in (66, 67):
        return "Крижаний дощ", f"09{suffix}", "rain"
    if code in (71, 77, 85):
        return "Невеликий сніг", f"13{suffix}", "snow"
    if code == 73:
        return "Сніг", f"13{suffix}", "snow"
    if code in (75, 86):
        return "Снігопад", f"13{suffix}", "snow"
    if code in (95, 96, 99):
        return "Гроза", f"11{suffix}", "thunderstorm"
    return "Хмарно з проясненнями", f"02{suffix}", "cloudy"


def _map_met_no_symbol(symbol_code: str) -> Tuple[str, str, str]:
    """Maps Yr.no (Met.no) symbol_code to (description_uk, owm_icon_code, condition_group)."""
    sym = str(symbol_code or "partlycloudy_day").lower()
    suffix = "n" if sym.endswith("_night") else "d"
    base = sym.replace("_day", "").replace("_night", "").replace("_polartwilight", "")
    if "thunder" in base:
        return "Гроза", f"11{suffix}", "thunderstorm"
    if "heavysnow" in base:
        return "Снігопад", f"13{suffix}", "snow"
    if "snow" in base:
        return "Сніг", f"13{suffix}", "snow"
    if "sleet" in base:
        return "Мокрий сніг", f"13{suffix}", "snow"
    if "heavyrain" in base:
        return "Сильний дощ", f"09{suffix}", "rain"
    if "lightrain" in base:
        return "Невеликий дощ", f"10{suffix}", "rain"
    if "rain" in base:
        return "Дощ", f"10{suffix}", "rain"
    if "fog" in base:
        return "Туман", f"50{suffix}", "fog"
    if base == "clearsky":
        return "Ясно", f"01{suffix}", "clear"
    if base == "fair":
        return "Переважно ясно", f"02{suffix}", "clear"
    if base == "partlycloudy":
        return "Мінлива хмарність", f"03{suffix}", "cloudy"
    if base == "cloudy":
        return "Хмарно", f"04{suffix}", "cloudy"
    return "Хмарно з проясненнями", f"02{suffix}", "cloudy"


async def resolve_city_coordinates(city: str) -> Tuple[float, float]:
    """Resolves Ukrainian city coordinates using KNOWN_COORDINATES -> cache -> Open-Meteo geocoding -> Kyiv."""
    city_clean = str(city or "").strip()
    city_lower = city_clean.lower()
    if city_lower in KNOWN_COORDINATES:
        return KNOWN_COORDINATES[city_lower]
    if city_lower in _GEO_CACHE:
        return _GEO_CACHE[city_lower]
    if city_clean:
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                r = await client.get(
                    "https://geocoding-api.open-meteo.com/v1/search",
                    params={"name": city_clean, "count": 1, "language": "uk", "format": "json", "countryCode": "UA"},
                )
                if r.status_code == 200:
                    results = r.json().get("results") or []
                    if results:
                        coords = (float(results[0]["latitude"]), float(results[0]["longitude"]))
                        _GEO_CACHE[city_lower] = coords
                        return coords
        except Exception as exc:
            logger.debug("Open-Meteo geocoding fallback failed for %s: %s", city_clean, exc)
    return KNOWN_COORDINATES["київ"]


async def fetch_open_meteo_weather(
    city: str,
    lat_lon: Optional[Tuple[float, float]] = None,
) -> Optional[Dict[str, Any]]:
    """Fetches current weather + 5-day forecast from Open-Meteo (free, no API key)."""
    lat, lon = lat_lon or await resolve_city_coordinates(city)
    tz_name = get_runtime_timezone() or "Europe/Kyiv"
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": f"{lat:.4f}",
                    "longitude": f"{lon:.4f}",
                    "current": "temperature_2m,relative_humidity_2m,apparent_temperature,is_day,weather_code,surface_pressure,wind_speed_10m",
                    "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                    "wind_speed_unit": "ms",
                    "timezone": tz_name,
                    "forecast_days": 6,
                },
            )
        if r.status_code != 200:
            return None
        payload = r.json()
        cur = payload.get("current") or {}
        if "temperature_2m" not in cur:
            return None

        temp_c = round(float(cur.get("temperature_2m", 0.0)), 1)
        feels_like_c = round(float(cur.get("apparent_temperature", temp_c)), 1)
        humidity = int(round(float(cur.get("relative_humidity_2m", 0))))
        wind_mps = round(float(cur.get("wind_speed_10m", 0.0)), 1)
        pressure_hpa = float(cur.get("surface_pressure", 1013.0))
        pressure_mmhg = int(round(pressure_hpa * 0.750062))
        wmo_code = int(cur.get("weather_code", 2))
        is_day = bool(cur.get("is_day", 1))
        desc, icon_code, cond_group = _map_wmo_code(wmo_code, is_day=is_day)

        daily = payload.get("daily") or {}
        dates = daily.get("time") or []
        d_codes = daily.get("weather_code") or []
        d_max = daily.get("temperature_2m_max") or []
        d_min = daily.get("temperature_2m_min") or []
        d_pop = daily.get("precipitation_probability_max") or []

        today_str = now_facility(tz_name).strftime("%Y-%m-%d")
        forecast_days: List[Dict[str, Any]] = []
        for idx, d_str in enumerate(dates):
            if len(forecast_days) >= 5:
                break
            try:
                dt_obj = datetime.strptime(d_str, "%Y-%m-%d")
                if d_str == today_str:
                    day_label = "Сьогодні"
                else:
                    day_label = f"{UA_WEEKDAYS_SHORT[dt_obj.weekday()]}, {dt_obj.strftime('%d.%m')}"
            except Exception:
                day_label = d_str
            t_max_v = round(float(d_max[idx]), 1) if idx < len(d_max) and d_max[idx] is not None else temp_c
            t_min_v = round(float(d_min[idx]), 1) if idx < len(d_min) and d_min[idx] is not None else temp_c
            code_v = int(d_codes[idx]) if idx < len(d_codes) and d_codes[idx] is not None else wmo_code
            pop_v = int(round(float(d_pop[idx]))) if idx < len(d_pop) and d_pop[idx] is not None else 0
            d_desc, d_icon, _ = _map_wmo_code(code_v, is_day=True)
            forecast_days.append({
                "date": d_str,
                "day_label": day_label,
                "temp_min": t_min_v,
                "temp_max": t_max_v,
                "temp_min_formatted": f"{'+' if t_min_v > 0 else ''}{int(round(t_min_v))}°",
                "temp_max_formatted": f"{'+' if t_max_v > 0 else ''}{int(round(t_max_v))}°",
                "icon_code": d_icon,
                "icon_emoji": map_icon_to_emoji(d_icon),
                "description": d_desc,
                "pop_percent": max(0, min(100, pop_v)),
            })

        return {
            "provider": "open_meteo",
            "provider_label": WEATHER_PROVIDER_LABELS["open_meteo"],
            "temp_c": temp_c,
            "feels_like_c": feels_like_c,
            "humidity_percent": humidity,
            "wind_speed_mps": wind_mps,
            "pressure_mmhg": pressure_mmhg,
            "description": desc,
            "icon_code": icon_code,
            "icon_emoji": map_icon_to_emoji(icon_code),
            "condition_group": cond_group,
            "is_rain": cond_group in ("rain", "thunderstorm"),
            "forecast": forecast_days,
            "lat_lon": (lat, lon),
        }
    except httpx.RequestError as exc:
        err_desc = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
        logger.info("Open-Meteo transient network error for %s (%s) — falling back", city, err_desc)
        return None
    except Exception as exc:
        err_desc = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
        logger.warning("Open-Meteo weather fetch failed for %s: %s", city, err_desc)
        return None


async def fetch_met_no_weather(
    city: str,
    lat_lon: Optional[Tuple[float, float]] = None,
) -> Optional[Dict[str, Any]]:
    """Fetches current weather + 5-day forecast from Yr.no / Met.no (free, no API key)."""
    lat, lon = lat_lon or await resolve_city_coordinates(city)
    tz_name = get_runtime_timezone() or "Europe/Kyiv"
    try:
        tz_obj = ZoneInfo(tz_name)
    except Exception:
        tz_obj = ZoneInfo("Europe/Kyiv")

    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.get(
                "https://api.met.no/weatherapi/locationforecast/2.0/compact",
                params={"lat": f"{lat:.4f}", "lon": f"{lon:.4f}"},
                headers={"User-Agent": MET_NO_USER_AGENT, "Accept": "application/json"},
            )
        if r.status_code != 200:
            return None
        payload = r.json()
        series = (payload.get("properties") or {}).get("timeseries") or []
        if not series:
            return None

        first = series[0]
        f_data = first.get("data") or {}
        inst = (f_data.get("instant") or {}).get("details") or {}
        if "air_temperature" not in inst:
            return None

        temp_c = round(float(inst.get("air_temperature", 0.0)), 1)
        humidity = int(round(float(inst.get("relative_humidity", 0))))
        wind_mps = round(float(inst.get("wind_speed", 0.0)), 1)
        pressure_hpa = float(inst.get("air_pressure_at_sea_level", 1013.0))
        pressure_mmhg = int(round(pressure_hpa * 0.750062))
        feels_like_c = _compute_feels_like_c(temp_c, humidity, wind_mps)

        next_1h = f_data.get("next_1_hours") or {}
        next_6h = f_data.get("next_6_hours") or {}
        sym_code = (
            (next_1h.get("summary") or {}).get("symbol_code")
            or (next_6h.get("summary") or {}).get("symbol_code")
            or "partlycloudy_day"
        )
        desc, icon_code, cond_group = _map_met_no_symbol(sym_code)

        # Group timeseries by local date for 5-day forecast
        daily_buckets: Dict[str, Dict[str, Any]] = {}
        today_str = now_facility(tz_name).strftime("%Y-%m-%d")
        for item in series:
            dt_utc = _parse_iso_aware(item.get("time"))
            if not dt_utc:
                continue
            dt_loc = dt_utc.astimezone(tz_obj)
            d_str = dt_loc.strftime("%Y-%m-%d")
            if d_str not in daily_buckets and len(daily_buckets) >= 5:
                continue
            d_inst = ((item.get("data") or {}).get("instant") or {}).get("details") or {}
            if "air_temperature" not in d_inst:
                continue
            t_val = float(d_inst["air_temperature"])
            n1 = (item.get("data") or {}).get("next_1_hours") or {}
            n6 = (item.get("data") or {}).get("next_6_hours") or {}
            sym = (n1.get("summary") or {}).get("symbol_code") or (n6.get("summary") or {}).get("symbol_code")
            precip_mm = float(
                (n1.get("details") or {}).get("precipitation_amount")
                or (n6.get("details") or {}).get("precipitation_amount")
                or 0.0
            )
            bucket = daily_buckets.setdefault(
                d_str,
                {"dt": dt_loc, "temps": [], "best_sym": sym, "best_dist": 99, "has_precip": False, "max_precip": 0.0},
            )
            bucket["temps"].append(t_val)
            if precip_mm > 0.1:
                bucket["has_precip"] = True
                bucket["max_precip"] = max(bucket["max_precip"], precip_mm)
            dist = abs(dt_loc.hour - 13)
            if sym and dist < bucket["best_dist"]:
                bucket["best_dist"] = dist
                bucket["best_sym"] = sym

        forecast_days: List[Dict[str, Any]] = []
        for d_str in sorted(daily_buckets.keys())[:5]:
            b = daily_buckets[d_str]
            t_min_v = round(min(b["temps"]), 1)
            t_max_v = round(max(b["temps"]), 1)
            d_desc, d_icon, d_group = _map_met_no_symbol(b["best_sym"] or "partlycloudy_day")
            d_icon_day = f"{d_icon[:2]}d"
            dt_obj = b["dt"]
            day_label = "Сьогодні" if d_str == today_str else f"{UA_WEEKDAYS_SHORT[dt_obj.weekday()]}, {dt_obj.strftime('%d.%m')}"
            pop_est = 0
            if b["has_precip"] or d_group in ("rain", "snow", "thunderstorm"):
                pop_est = 80 if b["max_precip"] >= 1.0 else 50
            forecast_days.append({
                "date": d_str,
                "day_label": day_label,
                "temp_min": t_min_v,
                "temp_max": t_max_v,
                "temp_min_formatted": f"{'+' if t_min_v > 0 else ''}{int(round(t_min_v))}°",
                "temp_max_formatted": f"{'+' if t_max_v > 0 else ''}{int(round(t_max_v))}°",
                "icon_code": d_icon_day,
                "icon_emoji": map_icon_to_emoji(d_icon_day),
                "description": d_desc,
                "pop_percent": pop_est,
            })

        return {
            "provider": "met_no",
            "provider_label": WEATHER_PROVIDER_LABELS["met_no"],
            "temp_c": temp_c,
            "feels_like_c": feels_like_c,
            "humidity_percent": humidity,
            "wind_speed_mps": wind_mps,
            "pressure_mmhg": pressure_mmhg,
            "description": desc,
            "icon_code": icon_code,
            "icon_emoji": map_icon_to_emoji(icon_code),
            "condition_group": cond_group,
            "is_rain": cond_group in ("rain", "thunderstorm"),
            "forecast": forecast_days,
            "lat_lon": (lat, lon),
        }
    except Exception as exc:
        logger.warning("Met.no (Yr.no) weather fetch failed for %s: %s", city, exc)
        return None


async def fetch_openweather_normalized(
    city: str,
    api_key: str,
) -> Optional[Dict[str, Any]]:
    """Wraps fetch_openweather_data into the normalized multi-provider weather payload."""
    if not api_key:
        return None
    data, forecast_days = await fetch_openweather_data(city, api_key)
    if not data or "main" not in data:
        return None
    main = data.get("main", {})
    weather_arr = data.get("weather", [{}])
    weather_first = weather_arr[0] if weather_arr else {}
    icon_code = weather_first.get("icon", "02d")
    desc = str(weather_first.get("description", "Хмарно з проясненнями")).capitalize()
    temp_c = round(float(main.get("temp", 0.0)), 1)
    feels_like_c = round(float(main.get("feels_like", temp_c)), 1)
    humidity = int(main.get("humidity", 0))
    wind = data.get("wind", {})
    wind_mps = round(float(wind.get("speed", 0.0)), 1)
    pressure_hpa = int(main.get("pressure", 1013))
    pressure_mmhg = int(round(pressure_hpa * 0.750062))
    cond_group = _condition_group_from_owm_icon(icon_code, desc)
    is_rain = "rain" in data or cond_group in ("rain", "thunderstorm") or "drizzle" in desc.lower() or "дощ" in desc.lower()
    lat_lon = None
    if isinstance(data.get("coord"), dict):
        try:
            lat_lon = (float(data["coord"]["lat"]), float(data["coord"]["lon"]))
        except (TypeError, ValueError, KeyError):
            lat_lon = None

    return {
        "provider": "openweather",
        "provider_label": WEATHER_PROVIDER_LABELS["openweather"],
        "temp_c": temp_c,
        "feels_like_c": feels_like_c,
        "humidity_percent": humidity,
        "wind_speed_mps": wind_mps,
        "pressure_mmhg": pressure_mmhg,
        "description": desc,
        "icon_code": icon_code,
        "icon_emoji": map_icon_to_emoji(icon_code),
        "condition_group": cond_group,
        "is_rain": is_rain,
        "forecast": forecast_days,
        "lat_lon": lat_lon,
    }


def detect_weather_discrepancies(
    primary: Dict[str, Any],
    secondaries: List[Dict[str, Any]],
) -> List[str]:
    """
    Silently compares primary weather provider against secondary provider(s) and returns
    concise Ukrainian user-facing notices only when there is a meaningful discrepancy
    (precipitation/hazard mismatch, >= 4.0°C temp difference, or strong wind mismatch).
    """
    notices: List[str] = []
    p_group = str(primary.get("condition_group") or "cloudy")
    p_temp = float(primary.get("temp_c") or 0.0)
    p_wind = float(primary.get("wind_speed_mps") or 0.0)
    calm_groups = {"clear", "cloudy"}
    hazard_groups = {"thunderstorm", "snow", "rain", "fog"}

    for sec in secondaries:
        if not sec:
            continue
        s_label = str(sec.get("provider_label") or sec.get("provider") or "інший сервіс")
        s_group = str(sec.get("condition_group") or "cloudy")
        s_desc = str(sec.get("description") or "").strip()
        s_temp = float(sec.get("temp_c") or 0.0)
        s_temp_fmt = _format_signed_temp(s_temp)
        s_wind = float(sec.get("wind_speed_mps") or 0.0)

        # 1. Significant weather / precipitation mismatch
        if p_group in calm_groups and s_group in hazard_groups:
            notices.append(
                f"Зверніть увагу: сервіс {s_label} прогнозує «{s_desc}» ({s_temp_fmt})."
            )
            continue
        if (
            (p_group == "rain" and s_group in ("snow", "thunderstorm"))
            or (p_group == "snow" and s_group == "thunderstorm")
        ):
            notices.append(
                f"Зверніть увагу: сервіс {s_label} прогнозує «{s_desc}» ({s_temp_fmt})."
            )
            continue
        if p_group in ("thunderstorm", "snow", "rain") and s_group == "clear":
            notices.append(
                f"Інший прогноз: сервіс {s_label} показує «{s_desc}» ({s_temp_fmt})."
            )
            continue

        # 2. Large temperature discrepancy (>= 4.0°C)
        if abs(p_temp - s_temp) >= 4.0:
            notices.append(
                f"Зверніть увагу: сервіс {s_label} показує іншу температуру — {s_temp_fmt} ({s_desc})."
            )
            continue

        # 3. Strong wind warning mismatch
        if p_wind < 10.0 and s_wind >= 12.0 and (s_wind - p_wind) >= 5.0:
            notices.append(
                f"Зверніть увагу: сервіс {s_label} прогнозує сильний вітер ({s_wind:.1f} м/с)."
            )

    return notices


def _resolve_provider_order(configured_provider: str, has_owm_key: bool) -> List[str]:
    mode = str(configured_provider or "auto").strip().lower()
    if mode == "open_meteo":
        order = ["open_meteo", "met_no"]
        if has_owm_key:
            order.append("openweather")
        return order
    if mode == "met_no":
        order = ["met_no", "open_meteo"]
        if has_owm_key:
            order.append("openweather")
        return order
    if mode == "openweather":
        return (["openweather", "open_meteo", "met_no"] if has_owm_key else ["open_meteo", "met_no"])
    # Default: "auto" -> OpenWeatherMap if key configured, otherwise Open-Meteo primary + Met.no cross-check/fallback
    if has_owm_key:
        return ["openweather", "open_meteo", "met_no"]
    return ["open_meteo", "met_no"]


def _parse_iso_aware(raw_val: Any) -> Optional[datetime]:
    if not raw_val:
        return None
    try:
        s = str(raw_val).strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _parse_polygon_coords(poly_str: Any) -> List[Tuple[float, float]]:
    if not poly_str or not isinstance(poly_str, str):
        return []
    pts: List[Tuple[float, float]] = []
    for token in poly_str.strip().split():
        parts = token.split(",")
        if len(parts) == 2:
            try:
                pts.append((float(parts[0]), float(parts[1])))
            except ValueError:
                continue
    return pts


def _point_in_polygon(lat: float, lon: float, polygon: List[Tuple[float, float]]) -> bool:
    if len(polygon) < 3:
        return False
    inside = False
    j = len(polygon) - 1
    for i in range(len(polygon)):
        yi, xi = polygon[i]
        yj, xj = polygon[j]
        if ((yi > lat) != (yj > lat)) and (lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _extract_cap_param(info_obj: Dict[str, Any], name: str) -> str:
    for p in info_obj.get("parameter") or []:
        if isinstance(p, dict) and p.get("valueName") == name:
            return str(p.get("value") or "").strip()
    return ""


def _map_awareness_level(raw_level: str, severity: str) -> Tuple[str, int, str]:
    text = f"{raw_level} {severity}".lower()
    if raw_level.startswith("4") or "red" in text or "extreme" in text:
        return "red", 3, "Червоний (III рівень)"
    if raw_level.startswith("3") or "orange" in text or "severe" in text:
        return "orange", 2, "Помаранчевий (II рівень)"
    if raw_level.startswith("2") or "yellow" in text or "moderate" in text:
        return "yellow", 1, "Жовтий (I рівень)"
    return "none", 0, ""


def _format_kyiv_period(onset_dt: Optional[datetime], expires_dt: Optional[datetime]) -> str:
    try:
        tz = ZoneInfo(get_runtime_timezone())
    except Exception:
        tz = ZoneInfo("Europe/Kyiv")
    parts: List[str] = []
    if onset_dt:
        parts.append(f"з {onset_dt.astimezone(tz).strftime('%d.%m %H:%M')}")
    if expires_dt:
        parts.append(f"до {expires_dt.astimezone(tz).strftime('%d.%m %H:%M')}")
    return " ".join(parts)


def parse_meteoalarm_warnings(
    raw_data: Optional[Dict[str, Any]],
    now_dt: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """
    Парсить JSON-фід MeteoAlarm для України (УкрГМЦ), фільтрує активні небезпечні явища
    та повертає уніфікований список попереджень українською мовою.
    """
    if not raw_data or not isinstance(raw_data, dict):
        return []
    now_ref = now_dt.astimezone(timezone.utc) if now_dt else now_utc(naive=False)
    parsed: List[Dict[str, Any]] = []

    for item in raw_data.get("warnings") or []:
        if not isinstance(item, dict):
            continue
        alert = item.get("alert") or {}
        if str(alert.get("status") or "").lower() != "actual":
            continue
        if str(alert.get("msgType") or "").lower() == "cancel":
            continue

        infos = alert.get("info") or []
        if not isinstance(infos, list) or not infos:
            continue

        uk_info = next((i for i in infos if str(i.get("language") or "").lower().startswith("uk")), None)
        en_info = next((i for i in infos if str(i.get("language") or "").lower().startswith("en")), None)
        primary = uk_info or en_info or infos[0]
        ref_en = en_info or primary

        expires_dt = _parse_iso_aware(primary.get("expires") or ref_en.get("expires"))
        if expires_dt and expires_dt <= now_ref:
            continue

        onset_dt = _parse_iso_aware(
            primary.get("onset") or primary.get("effective") or ref_en.get("onset") or ref_en.get("effective")
        )
        raw_level = _extract_cap_param(primary, "awareness_level") or _extract_cap_param(ref_en, "awareness_level")
        level, level_num, level_ua = _map_awareness_level(raw_level, str(primary.get("severity") or ""))
        if level_num <= 0:
            continue

        raw_type = _extract_cap_param(primary, "awareness_type") or _extract_cap_param(ref_en, "awareness_type")
        type_code = raw_type.split(";")[0].strip() if raw_type else ""
        icon = AWARENESS_TYPE_ICONS.get(type_code, "⚠️")

        areas_uk = [str(a.get("areaDesc") or "").strip() for a in (primary.get("area") or []) if a.get("areaDesc")]
        areas_en = [str(a.get("areaDesc") or "").strip() for a in (ref_en.get("area") or []) if a.get("areaDesc")]

        polygons: List[List[Tuple[float, float]]] = []
        for area_obj in (ref_en.get("area") or []) + (primary.get("area") or []):
            raw_poly = area_obj.get("polygon")
            if isinstance(raw_poly, list):
                for ps in raw_poly:
                    pts = _parse_polygon_coords(ps)
                    if pts:
                        polygons.append(pts)
            elif isinstance(raw_poly, str):
                pts = _parse_polygon_coords(raw_poly)
                if pts:
                    polygons.append(pts)

        event_text = str(primary.get("event") or ref_en.get("event") or "Небезпечне метеорологічне явище").strip()
        desc_text = str(primary.get("description") or ref_en.get("description") or "").strip()
        sender_name = str(primary.get("senderName") or "Український гідрометеорологічний центр").strip()

        parsed.append({
            "id": str(item.get("uuid") or alert.get("identifier") or ""),
            "level": level,
            "level_num": level_num,
            "level_ua": level_ua,
            "icon": icon,
            "event": event_text,
            "description": desc_text,
            "sender": sender_name,
            "areas_uk": areas_uk,
            "areas_en": areas_en,
            "polygons": polygons,
            "onset": onset_dt.isoformat() if onset_dt else None,
            "expires": expires_dt.isoformat() if expires_dt else None,
            "period_formatted": _format_kyiv_period(onset_dt, expires_dt),
            "source": "УкрГМЦ · MeteoAlarm",
        })

    return parsed


def filter_warnings_for_location(
    warnings: List[Dict[str, Any]],
    region_ua: str,
    city_ua: str = "",
    lat_lon: Optional[Tuple[float, float]] = None,
) -> List[Dict[str, Any]]:
    """Відбирає та дедуплікує активні метеопопередження для області або координат об'єкта."""
    if not warnings:
        return []

    stems = [s.lower() for s in OBLAST_EN_MAP.get(region_ua, ())]
    if city_ua:
        c_low = city_ua.strip().lower()
        if c_low and c_low not in stems:
            stems.append(c_low)

    matched: List[Dict[str, Any]] = []
    seen_keys = set()

    for w in warnings:
        area_blob = " ".join((w.get("areas_uk") or []) + (w.get("areas_en") or [])).lower()
        # Exclude pure maritime/port warnings unless coordinates fall inside the polygon
        region_hit = False
        if stems and "порт" not in area_blob and "sea" not in area_blob:
            region_hit = any(st in area_blob for st in stems)

        poly_hit = False
        if not region_hit and lat_lon is not None:
            lat, lon = lat_lon
            for poly in w.get("polygons") or []:
                if _point_in_polygon(lat, lon, poly):
                    poly_hit = True
                    break

        if not (region_hit or poly_hit):
            continue

        dedup_key = (w.get("level_num"), w.get("event"), w.get("description"), w.get("expires"))
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)

        matched.append({
            "id": w.get("id"),
            "level": w.get("level"),
            "level_num": w.get("level_num"),
            "level_ua": w.get("level_ua"),
            "icon": w.get("icon"),
            "event": w.get("event"),
            "description": w.get("description"),
            "areas": w.get("areas_uk") or w.get("areas_en") or [],
            "onset": w.get("onset"),
            "expires": w.get("expires"),
            "period_formatted": w.get("period_formatted"),
            "source": w.get("source"),
        })

    matched.sort(key=lambda x: (-int(x.get("level_num", 0)), str(x.get("onset") or "")))
    return matched


async def fetch_meteoalarm_ukraine_warnings(force: bool = False) -> List[Dict[str, Any]]:
    """Завантажує та кешує активні попередження УкрГМЦ з MeteoAlarm (15 хв кеш)."""
    global _METEOALARM_CACHE
    now_ts = time.time()
    if not force and _METEOALARM_CACHE and (now_ts - _METEOALARM_CACHE[0]) < METEOALARM_CACHE_TTL_SEC:
        return _METEOALARM_CACHE[1]

    try:
        async with httpx.AsyncClient(timeout=6.0, follow_redirects=True) as client:
            res = await client.get(METEOALARM_UA_FEED_URL)
            if res.status_code == 200:
                parsed = parse_meteoalarm_warnings(res.json())
                _METEOALARM_CACHE = (now_ts, parsed)
                return parsed
            logger.warning(f"MeteoAlarm повернув HTTP {res.status_code}")
    except Exception as e:
        logger.warning(f"Не вдалося отримати попередження MeteoAlarm: {e}")

    return _METEOALARM_CACHE[1] if _METEOALARM_CACHE else []


async def get_facility_weather(db: AsyncSession, facility_id: int, force: bool = False) -> Dict[str, Any]:
    """
    Повертає структуровані погодні дані, 5-денний прогноз та офіційні метеопопередження УкрГМЦ для об'єкта.
    """
    facility = await db.get(Facility, facility_id)
    if not facility:
        return {
            "is_available": False,
            "city": "Невідомо",
            "region": "Україна",
            "temp_c": None,
            "description": "Об'єкт не знайдено",
            "forecast": [],
            "warnings": [],
            "has_warnings": False,
            "max_warning_level": "none",
        }

    city_name, region_name = clean_city_and_region(
        city_raw=getattr(facility, "city", None),
        address_raw=facility.address,
        name_raw=facility.name,
    )
    lat_lon = KNOWN_COORDINATES.get(city_name.lower())
    configured_provider = (get_effective_str_setting("weather_provider", "WEATHER_PROVIDER", "auto") or "auto").strip().lower()
    api_key = get_effective_str_setting("openweather_api_key", "OPENWEATHER_API_KEY", "")
    provider_order = _resolve_provider_order(configured_provider, bool(api_key))

    cache_key = f"weather_{configured_provider}_{city_name.lower()}"
    now_ts = time.time()
    cache_minutes = get_effective_int_setting("weather_cache_minutes", "WEATHER_CACHE_MINUTES", settings.WEATHER_CACHE_MINUTES, min_value=1)
    cache_ttl = cache_minutes * 60

    # Перевірка кешу (якщо не запрошено примусове оновлення і в кеші вже є 5-денний прогноз)
    cached = _WEATHER_CACHE.get(cache_key)
    if not force and cached and (now_ts - cached[0]) < cache_ttl and cached[1].get("forecast"):
        if "warnings" in cached[1] and "discrepancy_notices" in cached[1]:
            return cached[1]

    # Resolve coordinates once if any free provider is in the chain
    resolved_coords = lat_lon
    if not resolved_coords and any(p in ("open_meteo", "met_no") for p in provider_order):
        resolved_coords = await resolve_city_coordinates(city_name)

    async def _fetch_by_name(prov: str) -> Optional[Dict[str, Any]]:
        if prov == "openweather":
            return await fetch_openweather_normalized(city_name, api_key)
        if prov == "open_meteo":
            return await fetch_open_meteo_weather(city_name, lat_lon=resolved_coords)
        if prov == "met_no":
            return await fetch_met_no_weather(city_name, lat_lon=resolved_coords)
        return None

    provider_tasks = [_fetch_by_name(p) for p in provider_order]
    gathered = await asyncio.gather(
        *provider_tasks,
        fetch_meteoalarm_ukraine_warnings(force=force),
        return_exceptions=True,
    )
    provider_results_raw = gathered[:-1]
    ma_res = gathered[-1]
    all_warnings = ma_res if not isinstance(ma_res, Exception) else []

    successful_providers: List[Dict[str, Any]] = []
    for res in provider_results_raw:
        if not isinstance(res, Exception) and isinstance(res, dict) and res.get("temp_c") is not None:
            successful_providers.append(res)

    if not resolved_coords:
        for sp in successful_providers:
            if sp.get("lat_lon"):
                resolved_coords = sp["lat_lon"]
                break

    loc_warnings = filter_warnings_for_location(all_warnings, region_name, city_name, lat_lon=resolved_coords)
    max_lvl = loc_warnings[0]["level"] if loc_warnings else "none"

    if not successful_providers:
        # Якщо свіжий запит не вдався, але в пам'яті є попередні дані — повертаємо їх зі свіжими попередженнями
        if cached:
            fallback_res = dict(cached[1])
            fallback_res["warnings"] = loc_warnings
            fallback_res["has_warnings"] = bool(loc_warnings)
            fallback_res["max_warning_level"] = max_lvl
            return fallback_res
        return {
            "is_available": False,
            "city": city_name,
            "region": region_name,
            "temp_c": None,
            "description": "Погодні дані тимчасово недоступні",
            "icon_emoji": "⛅",
            "generator_tip": "Не вдалося отримати дані від погодних сервісів. Перевірте з'єднання з інтернетом.",
            "forecast": [],
            "warnings": loc_warnings,
            "has_warnings": bool(loc_warnings),
            "max_warning_level": max_lvl,
            "provider": provider_order[0] if provider_order else "open_meteo",
            "provider_label": WEATHER_PROVIDER_LABELS.get(provider_order[0], "Open-Meteo") if provider_order else "Open-Meteo",
            "configured_provider": configured_provider,
            "is_fallback": False,
            "secondary_sources": [],
            "discrepancy_notices": [],
            "updated_at": now_facility().isoformat(),
        }

    primary = successful_providers[0]
    secondaries = successful_providers[1:]
    is_fallback = primary["provider"] != provider_order[0]

    temp_c = primary["temp_c"]
    feels_like_c = primary["feels_like_c"]
    humidity = primary["humidity_percent"]
    wind_mps = primary["wind_speed_mps"]
    pressure_mmhg = primary["pressure_mmhg"]
    desc = primary["description"]
    icon_code = primary["icon_code"]
    is_rain = bool(primary.get("is_rain"))
    forecast_days = primary.get("forecast") or []

    if not forecast_days:
        for sec in secondaries:
            if sec.get("forecast"):
                forecast_days = sec["forecast"]
                break
    if not forecast_days and cached and cached[1].get("forecast"):
        forecast_days = cached[1]["forecast"]

    tip = get_generator_weather_tip(temp_c, humidity, is_rain, forecast_days=forecast_days)
    if loc_warnings and int(loc_warnings[0].get("level_num", 0)) >= 2:
        top_w = loc_warnings[0]
        tip += f" Штормове попередження ({top_w['level_ua']}): {top_w['event']}."

    discrepancy_notices = detect_weather_discrepancies(primary, secondaries)
    secondary_sources = [
        {
            "provider": s["provider"],
            "provider_label": s["provider_label"],
            "temp_c": s["temp_c"],
            "temp_formatted": _format_signed_temp(s["temp_c"]),
            "description": s["description"],
            "icon_emoji": s["icon_emoji"],
            "condition_group": s["condition_group"],
        }
        for s in secondaries
    ]

    result = {
        "is_available": True,
        "city": city_name,
        "region": region_name,
        "temp_c": temp_c,
        "temp_formatted": _format_signed_temp(temp_c),
        "feels_like_c": feels_like_c,
        "feels_like_formatted": _format_signed_temp(feels_like_c),
        "humidity_percent": humidity,
        "wind_speed_mps": wind_mps,
        "pressure_mmhg": pressure_mmhg,
        "description": desc,
        "icon_code": icon_code,
        "icon_emoji": primary["icon_emoji"],
        "generator_tip": tip,
        "forecast": forecast_days,
        "warnings": loc_warnings,
        "has_warnings": bool(loc_warnings),
        "max_warning_level": max_lvl,
        "provider": primary["provider"],
        "provider_label": primary["provider_label"],
        "configured_provider": configured_provider,
        "is_fallback": is_fallback,
        "secondary_sources": secondary_sources,
        "discrepancy_notices": discrepancy_notices,
        "updated_at": now_facility().isoformat(),
    }

    _WEATHER_CACHE[cache_key] = (now_ts, result)
    return result


async def check_all_facilities_weather_warnings(db: AsyncSession) -> int:
    """
    Перевіряє активні попередження УкрГМЦ для всіх активних об'єктів та
    надсилає Push-сповіщення (з дедуплікацією за подією і порогом рівня).
    Повертає кількість надісланих сповіщень.
    """
    from datetime import timedelta
    from sqlalchemy import select
    from backend.app.models.notification import NotificationLog
    from backend.app.services.settings_service import get_runtime_setting
    from backend.app.services.notification_service import notify_weather_warning

    if not get_runtime_setting("notifications_enabled", True):
        return 0
    if not get_runtime_setting("notify_weather_warnings", True):
        return 0

    min_lvl_str = str(get_runtime_setting("weather_warning_min_level", "orange") or "orange").strip().lower()
    min_level_num = {"yellow": 1, "orange": 2, "red": 3}.get(min_lvl_str, 2)

    all_warnings = await fetch_meteoalarm_ukraine_warnings(force=False)
    if not all_warnings:
        return 0

    facs = list((await db.execute(select(Facility).order_by(Facility.id.asc()))).scalars().all())
    if not facs:
        return 0

    now_naive = now_utc(naive=True)
    cutoff = now_naive - timedelta(hours=48)
    recent_logs = list(
        (
            await db.execute(
                select(NotificationLog).where(
                    NotificationLog.event_type == "WEATHER_WARNING",
                    NotificationLog.created_at >= cutoff,
                )
            )
        ).scalars().all()
    )

    now_ts = time.time()
    # Prune old in-memory deduplication entries (>48h)
    stale = [k for k, ts in _DISPATCHED_WEATHER_WARNINGS.items() if (now_ts - ts) > 48 * 3600]
    for k in stale:
        _DISPATCHED_WEATHER_WARNINGS.pop(k, None)

    sent_total = 0
    for fac in facs:
        city_name, region_name = clean_city_and_region(
            city_raw=getattr(fac, "city", None),
            address_raw=fac.address,
            name_raw=fac.name,
        )
        lat_lon = KNOWN_COORDINATES.get(city_name.lower())
        loc_warnings = filter_warnings_for_location(all_warnings, region_name, city_name, lat_lon=lat_lon)
        eligible = [w for w in loc_warnings if int(w.get("level_num") or 0) >= min_level_num]
        if not eligible:
            continue

        for w in eligible:
            sig = f"{w.get('level')}|{w.get('event')}|{w.get('expires')}"
            mem_key = (fac.id, sig)
            if mem_key in _DISPATCHED_WEATHER_WARNINGS:
                continue

            # Persistent deduplication across restarts via recent NotificationLog
            already_logged = any(
                lg.facility_id == fac.id
                and str(w.get("event") or "") in (lg.body or "")
                and str(w.get("level_ua") or "") in (lg.title or "")
                and (not w.get("period_formatted") or str(w.get("period_formatted")) in (lg.body or ""))
                for lg in recent_logs
            )
            if already_logged:
                _DISPATCHED_WEATHER_WARNINGS[mem_key] = now_ts
                continue

            res = await notify_weather_warning(
                db=db,
                facility_id=fac.id,
                facility_name=fac.name,
                city_name=city_name,
                level=str(w.get("level") or "yellow"),
                level_ua=str(w.get("level_ua") or "Попередження"),
                icon=str(w.get("icon") or "⚠️"),
                event=str(w.get("event") or "Небезпечне метеорологічне явище"),
                description=str(w.get("description") or ""),
                period_formatted=str(w.get("period_formatted") or ""),
            )
            _DISPATCHED_WEATHER_WARNINGS[mem_key] = now_ts
            if res and not res.get("skipped"):
                sent_total += 1

    return sent_total


async def run_weather_warning_checker_loop(interval_seconds: int = 900) -> None:
    """Фоновий цикл перевірки штормових попереджень УкрГМЦ по всіх об'єктах."""
    from backend.app.database import AsyncSessionLocal
    logger.info("Weather warning checker loop started (interval: %ss)", interval_seconds)
    # Initial short delay after boot so startup completes smoothly
    initial_wait = True
    consecutive_failures = 0
    while True:
        try:
            await asyncio.sleep(60 if initial_wait else interval_seconds)
            initial_wait = False
            async with AsyncSessionLocal() as db:
                await check_all_facilities_weather_warnings(db)
            consecutive_failures = 0
        except asyncio.CancelledError:
            break
        except Exception as ex:
            initial_wait = False
            consecutive_failures += 1
            if consecutive_failures >= 3:
                logger.error(
                    "Persistent Weather warning checker loop failure (#%d): %s",
                    consecutive_failures,
                    ex,
                    exc_info=True,
                    extra={"component": "weather_checker", "operation": "poll"},
                )
            else:
                logger.warning(
                    "Transient Weather warning checker loop error (#%d): %s",
                    consecutive_failures,
                    ex,
                    exc_info=True,
                    extra={"component": "weather_checker", "operation": "poll"},
                )
