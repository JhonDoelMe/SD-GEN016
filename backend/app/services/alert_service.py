# -*- coding: utf-8 -*-
import asyncio
import re
import time
import logging
from datetime import datetime, timezone
from enum import Enum
from typing import Dict, Any, Optional, Tuple, List
import httpx
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.config import settings
from backend.app.models.facility import Facility
from backend.app.core.timezone import now_utc, now_facility
from backend.app.services.settings_service import get_effective_str_setting, get_effective_int_setting

logger = logging.getLogger("sd_gen016.alerts")


class AlertLevel(str, Enum):
    GREEN = "green"    # Чисте небо / Відбій
    YELLOW = "yellow"  # Підвищена загроза (БПЛА / Шахеди, тактична авіація)
    RED = "red"        # Критична загроза (Балістика, крилаті ракети, МіГ-31К, КАБ, артобстріл)


class AlertThreatType(str, Enum):
    NONE = "none"
    DRONES = "drones"
    TACTIC_AIRCRAFT = "tactic_aircraft"
    AIR_DEFENSE = "air_defense"
    MISSILE_DANGER = "missile_danger"
    CRUISE = "cruise"
    STRATEGIC_AIRCRAFT = "strategic_aircraft"
    BOMBS = "bombs"
    MIG31K = "mig31k"
    BALLISTIC = "ballistic"
    ARTILLERY = "artillery"
    URBAN_FIGHTS = "urban_fights"
    CHEMICAL = "chemical"
    NUCLEAR = "nuclear"
    UNKNOWN = "unknown"


ALERT_LEVEL_RANK: Dict[str, int] = {
    AlertLevel.GREEN.value: 0,
    AlertLevel.YELLOW.value: 1,
    AlertLevel.RED.value: 2,
}

ALERT_LEVEL_LABELS_UA: Dict[str, str] = {
    AlertLevel.GREEN.value: "Зелений рівень (Відбій)",
    AlertLevel.YELLOW.value: "Жовтий рівень",
    AlertLevel.RED.value: "Червоний рівень",
}

ALERT_LEVEL_EMOJI: Dict[str, str] = {
    AlertLevel.GREEN.value: "🟢",
    AlertLevel.YELLOW.value: "🟡",
    AlertLevel.RED.value: "🔴",
}

THREAT_SPECIFICITY_RANK: Dict[str, int] = {
    AlertThreatType.NONE.value: 0,
    AlertThreatType.UNKNOWN.value: 1,
    AlertThreatType.AIR_DEFENSE.value: 2,
    AlertThreatType.TACTIC_AIRCRAFT.value: 3,
    AlertThreatType.DRONES.value: 4,
    AlertThreatType.MISSILE_DANGER.value: 5,
    AlertThreatType.STRATEGIC_AIRCRAFT.value: 6,
    AlertThreatType.CRUISE.value: 7,
    AlertThreatType.BOMBS.value: 8,
    AlertThreatType.MIG31K.value: 9,
    AlertThreatType.BALLISTIC.value: 10,
    AlertThreatType.ARTILLERY.value: 11,
    AlertThreatType.URBAN_FIGHTS.value: 12,
    AlertThreatType.CHEMICAL.value: 13,
    AlertThreatType.NUCLEAR.value: 14,
}


def normalize_threat_type(raw_threat: Optional[str]) -> str:
    """Нормалізує сирий тип загрози з API провайдерів у канонічний AlertThreatType."""
    t = (raw_threat or "").strip().lower()
    if not t or t == "none":
        return AlertThreatType.NONE.value
    if t in ("ballistic_missiles", "ballistic"):
        return AlertThreatType.BALLISTIC.value
    if t in ("cruise_missiles", "cruise"):
        return AlertThreatType.CRUISE.value
    if t in ("unspecified_missiles", "missile_danger"):
        return AlertThreatType.MISSILE_DANGER.value
    if t in ("mig31k_departure", "mig31k"):
        return AlertThreatType.MIG31K.value
    if t in ("strategic_aircraft_activity", "strategic_aircraft"):
        return AlertThreatType.STRATEGIC_AIRCRAFT.value
    if t in ("tactic_aircraft_activity", "tactic_aircraft"):
        return AlertThreatType.TACTIC_AIRCRAFT.value
    if t in ("guided_aerial_bombs", "bombs", "kab"):
        return AlertThreatType.BOMBS.value
    if t in ("artillery", "artillery_shelling", "shelling"):
        return AlertThreatType.ARTILLERY.value
    if t in ("urban_fights",):
        return AlertThreatType.URBAN_FIGHTS.value
    if t in ("chemical", "chemical_threat"):
        return AlertThreatType.CHEMICAL.value
    if t in ("nuclear", "nuclear_threat"):
        return AlertThreatType.NUCLEAR.value
    if t in ("drones", "uav"):
        return AlertThreatType.DRONES.value
    if t in ("air_defense",):
        return AlertThreatType.AIR_DEFENSE.value
    return AlertThreatType.UNKNOWN.value

# In-memory cache: facility_cache_key -> (timestamp, alert_dict)
_ALERTS_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}

# Maximum age of cached alert data accepted during upstream outages (prevents false green/all-clear)
MAX_STALE_ALERT_SECONDS = 300  # 5 minutes

# Global in-memory cache for alerts.in.ua API payload to preserve rate limits
_GLOBAL_ALERTS_IN_UA_CACHE: Dict[str, Any] = {
    "fetched_at": 0.0,
    "last_modified": None,
    "alerts": []
}

# Global in-memory cache for api.ukrainealarm.com v3 payload (strictly 1 req / 60s rate limit)
_GLOBAL_UKRAINE_ALARM_CACHE: Dict[str, Any] = {
    "fetched_at": 0.0,
    "blocked_until": 0.0,
    "data": []
}

# Mapping of city names/stems to alias keywords (for matching raions, hromadas, and renames)
CITY_SEARCH_ALIASES: Dict[str, List[str]] = {
    "самар": ["самар", "новомосковськ"],
    "новомосковськ": ["самар", "новомосковськ"],
    "дніпро": ["дніпро", "дніпровськ"],
    "кам'янське": ["кам'янськ", "камянськ", "дніпродзержинськ"],
    "кривий ріг": ["кривий ріг", "криворізьк"],
    "нікополь": ["нікополь", "нікопол"],
    "павлоград": ["павлоград", "павлоградськ"],
    "синельникове": ["синельников", "синельниківськ"],
    "київ": ["київ", "м. київ"],
    "біла церква": ["біла церква", "білоцерківськ"],
    "бровари": ["бровари", "броварськ"],
    "бориспіль": ["бориспіль", "бориспільськ"],
    "ірпінь": ["ірпінь", "ірпінськ"],
    "буча": ["буча", "бучанськ"],
    "кременчук": ["кременчук", "кременчуцьк"],
    "умань": ["умань", "уманськ"],
    "ізмаїл": ["ізмаїл", "ізмаїльськ"],
    "дрогобич": ["дрогобич", "дрогобицьк"],
    "стрий": ["стрий", "стрийськ"],
    "червоноград": ["червоноград", "шептицьк"],
    "шептицький": ["шептицьк", "червоноград"],
}

# Demo mock state for manual testing & automated test verification
_DEMO_ALERT_STATE: Dict[str, Any] = {
    "is_active": False,
    "level": "green",
    "threat_type": "none",
    "threat_title": "Чисте небо (Відбій тривоги)",
    "threat_icon": "🛡️",
    "started_at": None,
    "duration_minutes": 0,
}


def get_threat_display_info(threat_type: str, level: str) -> Tuple[str, str]:
    """Повертає точну назву загрози та відповідну іконку для плашки й модального вікна."""
    t = (threat_type or "").lower()
    if t in ("nuclear", "nuclear_threat"):
        return "Радіаційна / ядерна загроза", "☢️"
    if t in ("chemical", "chemical_threat"):
        return "Хімічна загроза в регіоні", "☣️"
    if t in ("urban_fights",):
        return "Загроза вуличних боїв", "⚔️"
    if t in ("ballistic", "ballistic_missiles"):
        return "Загроза застосування балістичного озброєння", "🚀"
    if t in ("cruise", "cruise_missiles"):
        return "Зафіксовано рух крилатих ракет", "🚀"
    if t in ("missile_danger", "unspecified_missiles"):
        return "Ракетна небезпека в регіоні", "🚨"
    if t in ("mig31k", "mig31k_departure"):
        return "Зліт МіГ-31К (носій «Кинджал»)", "🚀"
    if t in ("strategic_aircraft", "strategic_aircraft_activity"):
        return "Зліт стратегічної авіації", "✈️"
    if t in ("tactic_aircraft", "tactic_aircraft_activity"):
        return "Активність ворожої тактичної авіації", "✈️"
    if t in ("drones", "uav"):
        return "Загроза ударних БПЛА (Шахед)", "🛸"
    if t in ("bombs", "guided_aerial_bombs", "kab"):
        return "Загроза пусків керованих авіабомб (КАБ)", "💣"
    if t in ("artillery", "artillery_shelling", "shelling"):
        return "Загроза артилерійського обстрілу", "💥"
    if t in ("air_defense",):
        return "Робота сил ППО", "🛡️"
    if level == "red":
        return "Активна повітряна тривога в регіоні", "🚨"
    if level == "yellow":
        return "Підвищена загроза (БПЛА / авіація)", "🛸"
    return "Небо чисте (Відбій)", "🟢"


def get_operator_safety_advice(level: str, threat_type: str) -> str:
    """Формує обов'язкову інструкцію безпеки для оператора генератора."""
    t = (threat_type or "").lower()
    if t in ("nuclear", "nuclear_threat"):
        return (
            "РАДІАЦІЙНА ЗАГРОЗА! "
            "Негайно перейдіть у герметичне укриття, зачиніть вікна та вентиляцію. "
            "Робота біля генератора на відкритому повітрі категорично заборонена!"
        )
    if t in ("chemical", "chemical_threat"):
        return (
            "ХІМІЧНА ЗАГРОЗА! "
            "Негайно перейдіть у закрите приміщення, герметизуйте вікна й двері та дотримуйтесь інструкцій ДСНС. "
            "Вихід до генератора заборонено!"
        )
    if t in ("urban_fights",):
        return (
            "ЗАГРОЗА ВУЛИЧНИХ БОЇВ! "
            "Заборонено залишати захищене укриття та виходити до обладнання на відкритій території!"
        )
    if t in ("artillery", "artillery_shelling", "shelling"):
        return (
            "НЕБЕЗПЕКА АРТОБСТРІЛУ! "
            "Операторам категорично заборонено перебувати біля генератора та паливних ємностей. "
            "Негайно прямуйте до капітального укриття!"
        )
    if level == "red":
        return (
            "КРИТИЧНА НЕБЕЗПЕКА! Миттєвий підліт швидкісних цілей. "
            "Операторам суворо заборонено перебувати просто неба біля генератора чи баків пального. "
            "Негайно прямуйте в укриття!"
        )
    elif level == "yellow":
        if t in ("tactic_aircraft", "tactic_aircraft_activity"):
            return (
                "ПІДВИЩЕНА ЗАГРОЗА (Тактична авіація). "
                "Будьте готові до можливого переходу в червоний рівень (КАБ / ракети). "
                "Обмежте перебування біля генератора та паливних складів."
            )
        if t in ("air_defense",):
            return (
                "ПІДВИЩЕНА ЗАГРОЗА (Робота ППО). "
                "Можливе падіння уламків — утримайтесь від перебування просто неба біля генератора та ємностей пального."
            )
        return (
            "ПІДВИЩЕНА ЗАГРОЗА (БПЛА / Дрони). "
            "Обмежте перебування біля генератора та паливних складів. "
            "Перевірте готовність системи аварійного резерву на випадок пошкодження мереж."
        )
    else:
        return "Тривоги немає. Дозволено всі штатні регламентні роботи, заправку бака та оприбуткування палива."


def match_target_alert(
    alerts: List[Dict[str, Any]],
    region_name: str,
    city_name: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """
    Знаходить найбільш релевантну та пріоритетну активну тривогу для локації об'єкта.
    Підтримує ієрархічний пошук:
    1. Локальна тривога (громада / місто / район) з найвищим рівнем небезпеки (RED > YELLOW).
    2. Загальнообласна тривога (oblast).
    """
    if not alerts:
        return None

    import re
    r_clean = (region_name or "").lower().strip()
    c_clean = (city_name or "").lower().strip()

    c_clean = re.sub(r'^(?:м\.|місто|смт|с\.)\s*', '', c_clean).strip()
    r_clean = re.sub(r'^(?:м\.|місто)\s*', '', r_clean).strip()

    city_keywords = set()
    if c_clean:
        city_keywords.add(c_clean)
        if c_clean in CITY_SEARCH_ALIASES:
            city_keywords.update(CITY_SEARCH_ALIASES[c_clean])
        if len(c_clean) >= 5:
            city_keywords.add(c_clean[:5])

    matching_local_alerts: List[Dict[str, Any]] = []
    matching_oblast_alerts: List[Dict[str, Any]] = []

    is_kyiv_city = (c_clean == "київ" or ("київ" in r_clean and "область" not in r_clean))

    for a in alerts:
        loc_title = (a.get("location_title") or "").lower()
        loc_oblast = (a.get("location_oblast") or "").lower()
        loc_raion = (a.get("location_raion") or "").lower()
        loc_type = (a.get("location_type") or "").lower()

        # Спеціальний випадок: м. Київ
        if is_kyiv_city:
            if "м. київ" in loc_title or loc_title == "київ" or (loc_oblast == "м. київ" and loc_type in ("oblast", "city")):
                matching_local_alerts.append(a)
            continue

        # Перевірка належності до однієї області
        same_oblast = False
        if r_clean:
            obl_stem = r_clean.replace("область", "").strip()
            if obl_stem and (obl_stem in loc_oblast or obl_stem in loc_title):
                same_oblast = True

        if not same_oblast:
            continue

        # Якщо це тривога на всю область
        if loc_type == "oblast":
            matching_oblast_alerts.append(a)
            continue

        # Якщо це тривога на рівні району, міста чи громади
        matched_city = False
        for kw in city_keywords:
            if kw and (kw in loc_title or kw in loc_raion):
                matched_city = True
                break

        if matched_city:
            matching_local_alerts.append(a)

    def alert_priority(al: Dict[str, Any]) -> Tuple[int, int, str]:
        lvl = (al.get("alert_level") or "").lower()
        lvl_score = 2 if lvl == "red" else (1 if lvl == "yellow" else 0)
        has_red_threat = 1 if any((th.get("level") == "red") for th in (al.get("threats") or [])) else 0
        started = al.get("started_at") or ""
        return (lvl_score, has_red_threat, started)

    if matching_local_alerts:
        matching_local_alerts.sort(key=alert_priority, reverse=True)
        return matching_local_alerts[0]

    if matching_oblast_alerts:
        matching_oblast_alerts.sort(key=alert_priority, reverse=True)
        return matching_oblast_alerts[0]

    return None


def parse_alert_payload(target_alert: Optional[Dict[str, Any]], provider_name: str = "alerts.in.ua") -> Dict[str, Any]:
    """
    Розбирає структуру тривоги API alerts.in.ua на єдині системні сутності SD-GEN016.
    Передає офіційний alert_level (yellow/red) «як є» без штучного підвищення рівня.
    """
    if not target_alert:
        return {
            "is_active": False,
            "level": AlertLevel.GREEN.value,
            "threat_type": AlertThreatType.NONE.value,
            "provider": provider_name,
            "level_explicit": True,
        }

    raw_level = (target_alert.get("alert_level") or "").strip().lower()
    alert_type_raw = (target_alert.get("alert_type") or "").strip().lower()
    level_explicit = raw_level in (AlertLevel.YELLOW.value, AlertLevel.RED.value)

    main_threat_type = AlertThreatType.UNKNOWN.value
    if alert_type_raw in ("artillery_shelling", "shelling"):
        main_threat_type = AlertThreatType.ARTILLERY.value
    elif alert_type_raw in ("urban_fights",):
        main_threat_type = AlertThreatType.URBAN_FIGHTS.value
    elif alert_type_raw in ("chemical",):
        main_threat_type = AlertThreatType.CHEMICAL.value
    elif alert_type_raw in ("nuclear",):
        main_threat_type = AlertThreatType.NUCLEAR.value

    threats = target_alert.get("threats") or []
    threat_levels_seen: set[str] = set()
    parsed_threats: List[Tuple[str, str]] = []  # (norm_type, th_level)

    for th in threats:
        if not isinstance(th, dict):
            continue
        th_norm = normalize_threat_type(th.get("threat_type"))
        th_lvl = str(th.get("level") or "").strip().lower()
        if th_lvl in (AlertLevel.YELLOW.value, AlertLevel.RED.value):
            threat_levels_seen.add(th_lvl)
        if th_norm != AlertThreatType.NONE.value:
            parsed_threats.append((th_norm, th_lvl))

    # Визначаємо рівень тривоги: якщо API передав явний alert_level — поважаємо його без ескалації
    if level_explicit:
        final_level = raw_level
    elif alert_type_raw in ("artillery_shelling", "shelling", "urban_fights", "chemical", "nuclear"):
        final_level = AlertLevel.RED.value
    elif AlertLevel.RED.value in threat_levels_seen:
        final_level = AlertLevel.RED.value
    elif AlertLevel.YELLOW.value in threat_levels_seen:
        final_level = AlertLevel.YELLOW.value
    else:
        final_level = AlertLevel.RED.value

    def set_best_threat(candidate: str):
        nonlocal main_threat_type
        if THREAT_SPECIFICITY_RANK.get(candidate, 0) > THREAT_SPECIFICITY_RANK.get(main_threat_type, 0):
            main_threat_type = candidate

    # Обираємо тип загрози, пріоритезуючи загрози відповідного рівня
    if parsed_threats:
        same_level_threats = [t for t, l in parsed_threats if l == final_level]
        pool = same_level_threats if same_level_threats else [t for t, _ in parsed_threats]
        for cand in pool:
            set_best_threat(cand)

    if final_level == AlertLevel.YELLOW.value and main_threat_type == AlertThreatType.UNKNOWN.value:
        main_threat_type = AlertThreatType.DRONES.value

    return {
        "is_active": True,
        "level": final_level,
        "threat_type": main_threat_type,
        "started_at": target_alert.get("started_at"),
        "location_title": target_alert.get("location_title"),
        "provider": provider_name,
        "level_explicit": level_explicit,
    }


class BaseAlertProvider:
    async def fetch_alert(
        self,
        region_name: str,
        city_name: Optional[str] = None,
        force: bool = False
    ) -> Optional[Dict[str, Any]]:
        raise NotImplementedError


class AlertsInUaProvider(BaseAlertProvider):
    def __init__(self, token: str):
        self.token = token.strip()

    async def fetch_alert(
        self,
        region_name: str,
        city_name: Optional[str] = None,
        force: bool = False
    ) -> Optional[Dict[str, Any]]:
        if not self.token:
            return None
        global _GLOBAL_ALERTS_IN_UA_CACHE

        now_ts = time.time()
        cache_ttl = get_effective_int_setting("alerts_cache_seconds", "ALERTS_CACHE_SECONDS", settings.ALERTS_CACHE_SECONDS, min_value=5)
        cached_alerts = _GLOBAL_ALERTS_IN_UA_CACHE.get("alerts", [])
        fetched_at = _GLOBAL_ALERTS_IN_UA_CACHE.get("fetched_at", 0.0)
        backoff_until = _GLOBAL_ALERTS_IN_UA_CACHE.get("backoff_until", 0.0)

        # Повторне використання кешованого запиту всієї карти тривог для збереження лімітів
        # (при force=True дозволяємо запит з If-Modified-Since, але не частіше ніж раз на 3 сек)
        should_fetch = (
            now_ts >= backoff_until
            and (
                fetched_at == 0.0
                or (now_ts - fetched_at) >= cache_ttl
                or (force and (now_ts - fetched_at) >= 3.0)
            )
        )
        if should_fetch:
            url = "https://api.alerts.in.ua/v1/alerts/active.json"
            headers = {"Authorization": f"Bearer {self.token}"}
            last_mod = _GLOBAL_ALERTS_IN_UA_CACHE.get("last_modified")
            if last_mod and cached_alerts:
                headers["If-Modified-Since"] = last_mod

            try:
                async with httpx.AsyncClient(timeout=6.0) as client:
                    res = await client.get(url, headers=headers)
                    if res.status_code == 304:
                        # Дані не змінилися (HTTP 304 Not Modified)
                        _GLOBAL_ALERTS_IN_UA_CACHE["fetched_at"] = now_ts
                        _GLOBAL_ALERTS_IN_UA_CACHE["consecutive_errors"] = 0
                        _GLOBAL_ALERTS_IN_UA_CACHE["backoff_until"] = 0.0
                    elif res.status_code == 200:
                        data = res.json()
                        _GLOBAL_ALERTS_IN_UA_CACHE["alerts"] = data.get("alerts", [])
                        _GLOBAL_ALERTS_IN_UA_CACHE["last_modified"] = res.headers.get("last-modified")
                        _GLOBAL_ALERTS_IN_UA_CACHE["fetched_at"] = now_ts
                        _GLOBAL_ALERTS_IN_UA_CACHE["consecutive_errors"] = 0
                        _GLOBAL_ALERTS_IN_UA_CACHE["backoff_until"] = 0.0
                        cached_alerts = _GLOBAL_ALERTS_IN_UA_CACHE["alerts"]
                    elif res.status_code == 429:
                        retry_hdr = res.headers.get("retry-after", "60")
                        try:
                            retry_sec = min(300, max(10, int(float(retry_hdr))))
                        except ValueError:
                            retry_sec = 60
                        _GLOBAL_ALERTS_IN_UA_CACHE["backoff_until"] = now_ts + retry_sec
                        logger.warning(
                            "alerts.in.ua API rate limit (429), cooldown %ds", retry_sec
                        )
                        if fetched_at == 0.0 or (now_ts - fetched_at) > MAX_STALE_ALERT_SECONDS:
                            return None
                    else:
                        if res.status_code in (500, 502, 503, 504):
                            err_count = _GLOBAL_ALERTS_IN_UA_CACHE.get("consecutive_errors", 0) + 1
                            _GLOBAL_ALERTS_IN_UA_CACHE["consecutive_errors"] = err_count
                            backoff_sec = min(120, 15 * (2 ** min(err_count - 1, 3)))
                            _GLOBAL_ALERTS_IN_UA_CACHE["backoff_until"] = now_ts + backoff_sec
                            cache_age = (now_ts - fetched_at) if fetched_at > 0.0 else None
                            if fetched_at > 0.0 and cache_age < 600 and err_count < 5:
                                logger.info(
                                    "Тимчасова помилка alerts.in.ua (HTTP %s, спроба #%d, пауза %ds) — використовуємо кеш (вік %.0fs)",
                                    res.status_code,
                                    err_count,
                                    backoff_sec,
                                    cache_age,
                                )
                            else:
                                age_info = f"кеш віком {cache_age:.0f}s" if cache_age is not None else "кеш порожній"
                                logger.warning(
                                    "alerts.in.ua API status: %s (спроба #%d, %s, пауза %ds)",
                                    res.status_code,
                                    err_count,
                                    age_info,
                                    backoff_sec,
                                )
                        else:
                            logger.warning(f"alerts.in.ua API status: {res.status_code}")
                        if fetched_at == 0.0 or (now_ts - fetched_at) > MAX_STALE_ALERT_SECONDS:
                            return None
            except httpx.RequestError as e:
                err_desc = f"{type(e).__name__}: {e}" if str(e).strip() else type(e).__name__
                if fetched_at == 0.0 or (now_ts - fetched_at) > MAX_STALE_ALERT_SECONDS:
                    logger.warning("Помилка alerts.in.ua запиту (кеш відсутній або застарів): %s", err_desc)
                    return None
                logger.info("Тимчасова мережева помилка alerts.in.ua (%s) — використовуємо кеш", err_desc)
                cached_alerts = _GLOBAL_ALERTS_IN_UA_CACHE["alerts"]
            except Exception as e:
                err_desc = f"{type(e).__name__}: {e}" if str(e).strip() else type(e).__name__
                logger.error("Неочікувана помилка alerts.in.ua запиту: %s", err_desc)
                if fetched_at == 0.0 or (now_ts - fetched_at) > MAX_STALE_ALERT_SECONDS:
                    return None
                cached_alerts = _GLOBAL_ALERTS_IN_UA_CACHE["alerts"]
        elif now_ts < backoff_until and (fetched_at == 0.0 or (now_ts - fetched_at) > MAX_STALE_ALERT_SECONDS):
            return None

        target_alert = match_target_alert(cached_alerts, region_name, city_name)
        return parse_alert_payload(target_alert, provider_name="alerts.in.ua")


def match_ukraine_alarm_regions(
    data: List[Dict[str, Any]],
    region_name: str,
    city_name: Optional[str] = None
) -> List[Dict[str, Any]]:
    """
    Ієрархічний пошук релевантних регіонів у відповіді api.ukrainealarm.com (/api/v3/alerts).
    Підтримує:
    1. Локальні регіони (Community / District) за назвою міста, району або історичним аліасом (Самар/Новомосковськ тощо).
    2. Обласні регіони (State) за назвою області (або м. Київ / м. Харків / м. Запоріжжя).
    """
    if not data or not isinstance(data, list):
        return []

    r_clean = (region_name or "").lower().strip()
    c_clean = (city_name or "").lower().strip()

    c_clean = re.sub(r'^(?:м\.|місто|смт|с\.)\s*', '', c_clean).strip()
    r_clean = re.sub(r'^(?:м\.|місто)\s*', '', r_clean).strip()

    city_keywords = set()
    if c_clean:
        city_keywords.add(c_clean)
        if c_clean in CITY_SEARCH_ALIASES:
            city_keywords.update(CITY_SEARCH_ALIASES[c_clean])
        if len(c_clean) >= 5:
            city_keywords.add(c_clean[:5])

    is_kyiv_city = (c_clean == "київ" or ("київ" in r_clean and "область" not in r_clean))
    obl_stem = r_clean.replace("область", "").strip()

    local_matches: List[Dict[str, Any]] = []
    state_matches: List[Dict[str, Any]] = []

    for reg in data:
        if not isinstance(reg, dict) or not reg.get("activeAlerts"):
            continue
        reg_name = (reg.get("regionName") or "").lower().strip()
        reg_type = (reg.get("regionType") or "").lower().strip()

        if is_kyiv_city:
            if reg_name in ("м. київ", "київ") or "м. київ" in reg_name:
                local_matches.append(reg)
            continue

        # Якщо це Київська область, виключаємо м. Київ
        if reg_name in ("м. київ", "київ"):
            continue

        # 1. Перевірка State (області або міст зі спеціальним статусом у UkraineAlarm)
        if reg_type == "state":
            if c_clean and (f"м. {c_clean}" == reg_name or c_clean == reg_name):
                local_matches.append(reg)
                continue
            if obl_stem and (obl_stem in reg_name or reg_name in r_clean):
                state_matches.append(reg)
            continue

        # 2. Перевірка District / Community (райони та громади)
        matched_kw = False
        for kw in city_keywords:
            if kw and kw in reg_name:
                matched_kw = True
                break
        if matched_kw:
            local_matches.append(reg)
            continue

        # Якщо місто не задане, але назва області входить у назву району/громади
        if not c_clean and obl_stem and obl_stem in reg_name:
            state_matches.append(reg)

    return local_matches if local_matches else state_matches


def parse_ukraine_alarm_payload(
    matched_regions: List[Dict[str, Any]],
    provider_name: str = "ukrainealarm.com"
) -> Dict[str, Any]:
    """
    Розбирає список знайдених регіонів api.ukrainealarm.com (/api/v3/alerts)
    з урахуванням v3 структури activeAlerts -> activeAlertLevels (alertLevel: Red/Yellow, reason, createdAt)
    та типів загроз (AIR, ARTILLERY, URBAN_FIGHTS, CHEMICAL, NUCLEAR).
    """
    if not matched_regions:
        return {
            "is_active": False,
            "level": AlertLevel.GREEN.value,
            "threat_type": AlertThreatType.NONE.value,
            "provider": provider_name,
            "level_explicit": True,
        }

    has_red = False
    has_yellow = False
    level_explicit = False
    best_threat = AlertThreatType.UNKNOWN.value
    earliest_started: Optional[str] = None
    best_loc_title: Optional[str] = None

    def update_threat(candidate: str):
        nonlocal best_threat
        if THREAT_SPECIFICITY_RANK.get(candidate, 0) > THREAT_SPECIFICITY_RANK.get(best_threat, 0):
            best_threat = candidate

    for reg in matched_regions:
        reg_title = reg.get("regionName")
        if reg_title and not best_loc_title:
            best_loc_title = reg_title

        active_alerts = reg.get("activeAlerts") or []
        for a in active_alerts:
            al_type = str(a.get("type") or "").upper()
            last_upd = a.get("lastUpdate") or reg.get("lastUpdate")

            # Визначаємо тип загрози з поля type (UkraineAlarm v3)
            if al_type == "ARTILLERY":
                has_red = True
                level_explicit = True
                update_threat(AlertThreatType.ARTILLERY.value)
            elif al_type == "URBAN_FIGHTS":
                has_red = True
                level_explicit = True
                update_threat(AlertThreatType.URBAN_FIGHTS.value)
            elif al_type == "CHEMICAL":
                has_red = True
                level_explicit = True
                update_threat(AlertThreatType.CHEMICAL.value)
            elif al_type == "NUCLEAR":
                has_red = True
                level_explicit = True
                update_threat(AlertThreatType.NUCLEAR.value)

            # Розбір вкладеного масиву activeAlertLevels (схема v3)
            level_items = a.get("activeAlertLevels") or []
            if level_items:
                for lvl_obj in level_items:
                    al_lvl = str(lvl_obj.get("alertLevel") or "").strip().lower()
                    reason = str(lvl_obj.get("reason") or "").lower()
                    created_at = lvl_obj.get("createdAt") or last_upd
                    if created_at and (not earliest_started or str(created_at) < str(earliest_started)):
                        earliest_started = str(created_at)

                    # Збагачення типу загрози з поля reason без примусової зміни офіційного alertLevel
                    if "ballistic" in reason or "баліст" in reason:
                        update_threat(AlertThreatType.BALLISTIC.value)
                    elif "mig" in reason or "міг" in reason or "кинджал" in reason:
                        update_threat(AlertThreatType.MIG31K.value)
                    elif "strategic" in reason or "стратег" in reason or "ту-95" in reason or "ту-22" in reason:
                        update_threat(AlertThreatType.STRATEGIC_AIRCRAFT.value)
                    elif "tactic" in reason or "тактичн" in reason:
                        update_threat(AlertThreatType.TACTIC_AIRCRAFT.value)
                    elif "kab" in reason or "каб" in reason or "бомб" in reason:
                        update_threat(AlertThreatType.BOMBS.value)
                    elif "cruise" in reason or "крилат" in reason:
                        update_threat(AlertThreatType.CRUISE.value)
                    elif "missile" in reason or "ракет" in reason:
                        update_threat(AlertThreatType.MISSILE_DANGER.value)
                    elif "drone" in reason or "uav" in reason or "бпла" in reason or "шахед" in reason:
                        update_threat(AlertThreatType.DRONES.value)
                    elif "ппо" in reason or "air_defense" in reason:
                        update_threat(AlertThreatType.AIR_DEFENSE.value)

                    if al_lvl == "yellow":
                        has_yellow = True
                        level_explicit = True
                    elif al_lvl == "red":
                        has_red = True
                        level_explicit = True
                    else:
                        has_red = True
            else:
                # Зворотна сумісність із полем level або стандартною тривогою без підрівнів
                legacy_lvl = str(a.get("level") or "").strip().lower()
                if last_upd and (not earliest_started or str(last_upd) < str(earliest_started)):
                    earliest_started = str(last_upd)
                if legacy_lvl == "yellow" or "drone" in al_type.lower():
                    has_yellow = True
                    level_explicit = True
                    update_threat(AlertThreatType.DRONES.value)
                elif legacy_lvl == "red":
                    has_red = True
                    level_explicit = True
                else:
                    has_red = True

    final_level = AlertLevel.RED.value if has_red else (AlertLevel.YELLOW.value if has_yellow else AlertLevel.RED.value)
    if final_level == AlertLevel.YELLOW.value and best_threat == AlertThreatType.UNKNOWN.value:
        best_threat = AlertThreatType.DRONES.value

    return {
        "is_active": True,
        "level": final_level,
        "threat_type": best_threat,
        "started_at": earliest_started,
        "location_title": best_loc_title,
        "provider": provider_name,
        "level_explicit": level_explicit,
    }


class UkraineAlarmProvider(BaseAlertProvider):
    def __init__(self, api_key: str):
        self.api_key = api_key.strip()

    async def fetch_alert(
        self,
        region_name: str,
        city_name: Optional[str] = None,
        force: bool = False
    ) -> Optional[Dict[str, Any]]:
        if not self.api_key:
            return None
        global _GLOBAL_UKRAINE_ALARM_CACHE

        now_ts = time.time()
        # Ліміт api.ukrainealarm.com — суворо 1 запит на 60 секунд
        cache_ttl = get_effective_int_setting(
            "ukraine_alarm_cache_seconds",
            "UKRAINE_ALARM_CACHE_SECONDS",
            getattr(settings, "UKRAINE_ALARM_CACHE_SECONDS", 60),
            min_value=15,
        )
        fetched_at = _GLOBAL_UKRAINE_ALARM_CACHE.get("fetched_at", 0.0)
        blocked_until = _GLOBAL_UKRAINE_ALARM_CACHE.get("blocked_until", 0.0)
        cached_data = _GLOBAL_UKRAINE_ALARM_CACHE.get("data", [])

        should_fetch = (
            (fetched_at == 0.0 or (now_ts - fetched_at) >= cache_ttl)
            and now_ts >= blocked_until
        )

        if should_fetch:
            url = "https://api.ukrainealarm.com/api/v3/alerts"
            headers = {
                "Authorization": self.api_key,
                "Accept": "application/json"
            }
            try:
                async with httpx.AsyncClient(timeout=6.0) as client:
                    res = await client.get(url, headers=headers)
                    if res.status_code == 200:
                        data = res.json()
                        if isinstance(data, list):
                            _GLOBAL_UKRAINE_ALARM_CACHE["data"] = data
                            _GLOBAL_UKRAINE_ALARM_CACHE["fetched_at"] = now_ts
                            _GLOBAL_UKRAINE_ALARM_CACHE["blocked_until"] = 0.0
                            cached_data = data
                            fetched_at = now_ts
                    elif res.status_code == 429:
                        retry_hdr = res.headers.get("retry-after", "60")
                        try:
                            retry_sec = max(10, int(float(retry_hdr)))
                        except ValueError:
                            retry_sec = 60
                        _GLOBAL_UKRAINE_ALARM_CACHE["blocked_until"] = now_ts + retry_sec
                        logger.info(
                            f"ukrainealarm API rate limit (429), cooldown {retry_sec}s — використовуємо кеш"
                        )
                        if fetched_at == 0.0 or (now_ts - fetched_at) > MAX_STALE_ALERT_SECONDS:
                            return None
                    elif res.status_code in (500, 502, 503, 504):
                        _GLOBAL_UKRAINE_ALARM_CACHE["blocked_until"] = now_ts + 30
                        if fetched_at == 0.0 or (now_ts - fetched_at) > MAX_STALE_ALERT_SECONDS:
                            logger.warning("ukrainealarm API status: %s (кеш відсутній або застарів)", res.status_code)
                            return None
                        logger.info("Тимчасова помилка ukrainealarm HTTP %s (cooldown 30s) — використовуємо кеш", res.status_code)
                    else:
                        logger.warning(f"ukrainealarm API status: {res.status_code}")
                        if fetched_at == 0.0 or (now_ts - fetched_at) > MAX_STALE_ALERT_SECONDS:
                            return None
            except httpx.RequestError as e:
                err_desc = f"{type(e).__name__}: {e}" if str(e).strip() else type(e).__name__
                if fetched_at == 0.0 or (now_ts - fetched_at) > MAX_STALE_ALERT_SECONDS:
                    logger.warning("Помилка ukrainealarm запиту (кеш відсутній або застарів): %s", err_desc)
                    return None
                logger.info("Тимчасова мережева помилка ukrainealarm (%s) — використовуємо кеш", err_desc)
            except Exception as e:
                err_desc = f"{type(e).__name__}: {e}" if str(e).strip() else type(e).__name__
                logger.error("Неочікувана помилка ukrainealarm запиту: %s", err_desc)
                if fetched_at == 0.0 or (now_ts - fetched_at) > MAX_STALE_ALERT_SECONDS:
                    return None
        elif now_ts < blocked_until and (fetched_at == 0.0 or (now_ts - fetched_at) > MAX_STALE_ALERT_SECONDS):
            return None

        matched_regs = match_ukraine_alarm_regions(cached_data, region_name, city_name)
        return parse_ukraine_alarm_payload(matched_regs, provider_name="ukrainealarm.com")


class MockAlertProvider(BaseAlertProvider):
    """Емулятор тривог для тестування UI та режимів роботи без бойових ключів."""
    async def fetch_alert(
        self,
        region_name: str,
        city_name: Optional[str] = None,
        force: bool = False
    ) -> Optional[Dict[str, Any]]:
        global _DEMO_ALERT_STATE
        res = dict(_DEMO_ALERT_STATE)
        res["provider"] = "mock"
        return res


def _build_source_summary(res: Dict[str, Any]) -> Dict[str, Any]:
    """Формує стандартизовану картку стану окремого сервісу оповіщень для прозорої звірки у модалці."""
    prov = str(res.get("provider") or "alerts.in.ua")
    prov_lower = prov.lower()
    if "ukrainealarm" in prov_lower:
        short_name = "UkraineAlarm"
    elif prov_lower == "mock":
        short_name = "Демо-режим"
    else:
        short_name = "Alerts.in.ua"

    lvl = str(res.get("level") or AlertLevel.GREEN.value).lower()
    th = str(res.get("threat_type") or AlertThreatType.NONE.value).lower()
    is_act = bool(res.get("is_active", False))
    title, icon = get_threat_display_info(th, lvl)
    return {
        "provider": short_name,
        "is_active": is_act,
        "level": lvl,
        "level_emoji": ALERT_LEVEL_EMOJI.get(lvl, "🟢"),
        "level_label_ua": ALERT_LEVEL_LABELS_UA.get(lvl, lvl),
        "threat_type": th,
        "threat_title": title,
        "threat_icon": icon,
        "location_title": res.get("location_title"),
    }


def fuse_provider_results(
    res_in_ua: Optional[Dict[str, Any]],
    res_ua_alarm: Optional[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    """
    Об'єднує результати двох незалежних провайдерів (alerts.in.ua та ukrainealarm.com):
    1. Якщо обидва сервіси погоджуються — статус 'verified'.
    2. Якщо обидва активні, але з різними рівнями — передає чесний рівень основного джерела (Alerts.in.ua)
       БЕЗ примусового підвищення, та додає примітку про розходження ('discrepancy')
       із деталізацією кожного сервісу у `sources`.
    3. Якщо один сервіс уже передає відбій, а другий ще утримує тривогу — діє страхування відбою
       ('insurance_hold') із чіткою вказівкою, який саме сервіс ще тримає тривогу.
    """
    valid_results = [r for r in (res_in_ua, res_ua_alarm) if isinstance(r, dict)]
    if not valid_results:
        return None

    # Якщо доступний лише один провайдер
    if len(valid_results) == 1:
        single = dict(valid_results[0])
        prov_name = single.get("provider", "alerts.in.ua")
        short_prov = "UkraineAlarm" if "ukrainealarm" in prov_name else "Alerts.in.ua"
        if prov_name == "mock":
            single["verification_status"] = "mock"
            single["verification_note"] = "Демо-режим (тестовий емулятор)"
        else:
            single["verification_status"] = "single_source"
            single["verification_note"] = f"Моніторинг за одним джерелом ({short_prov})"
        single["discrepancy_note"] = ""
        single["has_higher_alt_level"] = False
        single["sources"] = [_build_source_summary(single)]
        return single

    # Обидва провайдери повернули дані — виконуємо прозору звірку
    r1, r2 = res_in_ua, res_ua_alarm
    act1 = bool(r1.get("is_active", False))
    act2 = bool(r2.get("is_active", False))
    lvl1 = str(r1.get("level") or AlertLevel.GREEN.value).lower()
    lvl2 = str(r2.get("level") or AlertLevel.GREEN.value).lower()
    t1 = str(r1.get("threat_type") or AlertThreatType.NONE.value).lower()
    t2 = str(r2.get("threat_type") or AlertThreatType.NONE.value).lower()
    rank1 = ALERT_LEVEL_RANK.get(lvl1, 0)
    rank2 = ALERT_LEVEL_RANK.get(lvl2, 0)

    sources_list = [_build_source_summary(r1), _build_source_summary(r2)]
    discrepancy_note = ""
    has_higher_alt_level = False

    if act1 == act2 and lvl1 == lvl2:
        # Повна згода обох джерел
        final_active = act1
        final_level = lvl1
        if not final_active:
            final_threat = AlertThreatType.NONE.value
            verification_note = "Підтверджено обома джерелами (Alerts.in.ua + UkraineAlarm)"
        else:
            final_threat = max((t1, t2), key=lambda x: THREAT_SPECIFICITY_RANK.get(x, 0))
            verification_note = "Тривогу підтверджено обома джерелами (Alerts.in.ua + UkraineAlarm)"
        verification_status = "verified"

    elif act1 != act2:
        # Страхування відбою: один сервіс уже дав відбій, інший ще утримує тривогу
        active_r = r1 if act1 else r2
        active_short = "Alerts.in.ua" if act1 else "UkraineAlarm"
        inactive_short = "UkraineAlarm" if act1 else "Alerts.in.ua"
        final_active = True
        final_level = str(active_r.get("level") or AlertLevel.RED.value).lower()
        final_threat = str(active_r.get("threat_type") or AlertThreatType.UNKNOWN.value).lower()
        lvl_ua = ALERT_LEVEL_LABELS_UA.get(final_level, final_level).lower()
        lvl_em = ALERT_LEVEL_EMOJI.get(final_level, "🚨")
        verification_status = "insurance_hold"
        verification_note = (
            f"Страхування відбою: {inactive_short} вже передає відбій, "
            f"але {active_short} ще утримує тривогу ({lvl_em} {lvl_ua})."
        )
        discrepancy_note = f"{inactive_short} передає відбій, але {active_short} ще фіксує тривогу"

    else:
        # Обидва сервіси активні, але передають РІЗНІ рівні (напр. Alerts.in.ua = Жовтий, UkraineAlarm = Червоний).
        # Зберігаємо чесний рівень основного сервісу (Alerts.in.ua) БЕЗ штучного підвищення і повідомляємо про розходження.
        final_active = True
        final_level = lvl1
        final_threat = t1 if t1 != AlertThreatType.UNKNOWN.value else t2
        if final_level == AlertLevel.YELLOW.value and final_threat == AlertThreatType.UNKNOWN.value:
            final_threat = AlertThreatType.DRONES.value

        other_lvl_ua = ALERT_LEVEL_LABELS_UA.get(lvl2, lvl2).lower()
        other_emoji = ALERT_LEVEL_EMOJI.get(lvl2, "🚨")
        verification_status = "discrepancy"
        verification_note = (
            f"Зверніть увагу: інший сервіс (UkraineAlarm) передає {other_emoji} {other_lvl_ua}!"
        )
        discrepancy_note = f"Зверніть увагу: UkraineAlarm наразі передає {other_lvl_ua}"
        has_higher_alt_level = rank2 > rank1

    # Найраніший час початку активної тривоги
    starts = [str(r.get("started_at")) for r in (r1, r2) if r.get("is_active") and r.get("started_at")]
    earliest_start = min(starts) if starts else None

    # Локація (віддаємо перевагу більш точній назві району/громади)
    loc_title = (
        (r1.get("location_title") if act1 else None)
        or (r2.get("location_title") if act2 else None)
        or r1.get("location_title")
        or r2.get("location_title")
    )

    return {
        "is_active": final_active,
        "level": final_level,
        "threat_type": final_threat,
        "started_at": earliest_start,
        "location_title": loc_title,
        "provider": "Alerts.in.ua + UkraineAlarm",
        "verification_status": verification_status,
        "verification_note": verification_note,
        "discrepancy_note": discrepancy_note,
        "has_higher_alt_level": has_higher_alt_level,
        "sources": sources_list,
    }


def set_demo_alert(level: str, threat_type: str = "none", started_at: Optional[str] = None):
    """Встановлює стан демо-тривоги для перевірки UI."""
    global _DEMO_ALERT_STATE, _ALERTS_CACHE, _GLOBAL_ALERTS_IN_UA_CACHE, _GLOBAL_UKRAINE_ALARM_CACHE
    is_active = level in ("yellow", "red")
    title, icon = get_threat_display_info(threat_type, level)
    _DEMO_ALERT_STATE = {
        "is_active": is_active,
        "level": level,
        "threat_type": threat_type,
        "threat_title": title,
        "threat_icon": icon,
        "started_at": started_at or (now_utc().isoformat() if is_active else None),
        "duration_minutes": 15 if is_active else 0,
    }
    _ALERTS_CACHE.clear()
    _GLOBAL_ALERTS_IN_UA_CACHE["fetched_at"] = 0.0
    _GLOBAL_UKRAINE_ALARM_CACHE["fetched_at"] = 0.0


_FACILITY_ALERT_HISTORY: Dict[int, Dict[str, Any]] = {}


def clear_alerts_cache() -> None:
    """Очищує кеш статусів тривог."""
    global _ALERTS_CACHE, _GLOBAL_ALERTS_IN_UA_CACHE, _GLOBAL_UKRAINE_ALARM_CACHE
    _ALERTS_CACHE.clear()
    _GLOBAL_ALERTS_IN_UA_CACHE["fetched_at"] = 0.0
    _GLOBAL_UKRAINE_ALARM_CACHE["fetched_at"] = 0.0


def reset_alert_notification_state() -> None:
    """Скидає історію станів тривог по об'єктах (використовується у тестах)."""
    _FACILITY_ALERT_HISTORY.clear()


async def evaluate_and_notify_facility_alert_transition(
    db: AsyncSession,
    facility: Facility,
    alert_data: Dict[str, Any]
) -> None:
    """
    Відстежує переходи стану повітряної тривоги для об'єкта (GREEN <-> YELLOW/RED)
    та відправляє миттєві сповіщення про оголошення тривоги (AIR_ALERT_START)
    і про відбій тривоги (AIR_ALERT_END).
    """
    try:
        from sqlalchemy import select
        from backend.app.models.generator import Generator
        from backend.app.models.notification import NotificationLog
        from backend.app.services.notification_service import notify_air_alert_start, notify_air_alert_end

        fac_id = facility.id
        curr_level = str(alert_data.get("level") or AlertLevel.GREEN.value).lower()
        curr_dur = int(alert_data.get("duration_minutes") or 0)
        curr_started = alert_data.get("started_at")

        prev_state = _FACILITY_ALERT_HISTORY.get(fac_id)
        if prev_state is None:
            # Відновлюємо останній відомий стан з журналу сповіщень у БД (щоб перезапуск сервера не губив відбій)
            last_log_q = (
                select(NotificationLog)
                .where(
                    NotificationLog.facility_id == fac_id,
                    NotificationLog.event_type.in_(["AIR_ALERT_START", "AIR_ALERT_END"])
                )
                .order_by(NotificationLog.created_at.desc())
                .limit(1)
            )
            last_log_res = await db.execute(last_log_q)
            last_log = last_log_res.scalars().first()
            if last_log and last_log.event_type == "AIR_ALERT_START":
                title_lower = (last_log.title or "").lower()
                inferred_level = "yellow" if ("підвищена загроза" in title_lower or "жовтий рівень" in title_lower) else "red"
                prev_state = {
                    "level": inferred_level,
                    "started_at": last_log.created_at.isoformat() if last_log.created_at else None,
                    "duration_minutes": curr_dur,
                }
            else:
                prev_state = {
                    "level": "green",
                    "started_at": None,
                    "duration_minutes": 0,
                }
            _FACILITY_ALERT_HISTORY[fac_id] = dict(prev_state)

        prev_level = str(prev_state.get("level") or "green").lower()

        # 1. Оголошення тривоги (GREEN -> YELLOW/RED) або ескалація (YELLOW -> RED)
        if (prev_level == "green" and curr_level in ("yellow", "red")) or (prev_level == "yellow" and curr_level == "red"):
            _FACILITY_ALERT_HISTORY[fac_id] = {
                "level": curr_level,
                "started_at": curr_started or now_utc().isoformat(),
                "duration_minutes": curr_dur,
            }
            # Перевіряємо, чи є працюючі генератори на об'єкті
            gen_q = select(Generator.name).where(
                Generator.facility_id == fac_id,
                Generator.is_active == True,  # noqa: E712
                Generator.status == "RUNNING"
            )
            gen_res = await db.execute(gen_q)
            running_names = [row[0] for row in gen_res.all() if row[0]]

            await notify_air_alert_start(
                db=db,
                facility_id=fac_id,
                facility_name=facility.name,
                city_name=alert_data.get("city") or getattr(facility, "city", "") or "",
                level=curr_level,
                threat_title=alert_data.get("threat_title") or "Активна повітряна тривога",
                threat_icon=alert_data.get("threat_icon") or "🚨",
                location_title=alert_data.get("location_title") or alert_data.get("region_name") or "",
                operator_advice=alert_data.get("operator_advice") or "",
                running_generator_names=running_names,
                discrepancy_note=alert_data.get("discrepancy_note") or "",
            )

        # 2. Відбій повітряної тривоги (YELLOW/RED -> GREEN)
        elif prev_level in ("yellow", "red") and curr_level == "green":
            final_dur = int(prev_state.get("duration_minutes") or 0)
            prev_started = prev_state.get("started_at")
            if not final_dur and prev_started:
                try:
                    dt_s = datetime.fromisoformat(str(prev_started).replace("Z", "+00:00"))
                    if dt_s.tzinfo is None:
                        dt_s = dt_s.replace(tzinfo=timezone.utc)
                    diff_s = (now_utc(naive=False) - dt_s).total_seconds()
                    if diff_s > 0:
                        final_dur = max(1, int(diff_s // 60))
                except Exception:
                    final_dur = 0

            _FACILITY_ALERT_HISTORY[fac_id] = {
                "level": "green",
                "started_at": None,
                "duration_minutes": 0,
            }
            await notify_air_alert_end(
                db=db,
                facility_id=fac_id,
                facility_name=facility.name,
                city_name=alert_data.get("city") or getattr(facility, "city", "") or "",
                duration_minutes=final_dur
            )

        # 3. Тривога триває — оновлюємо тривалість для точного звіту при відбої
        elif curr_level in ("yellow", "red"):
            _FACILITY_ALERT_HISTORY[fac_id] = {
                "level": curr_level,
                "started_at": curr_started or prev_state.get("started_at") or now_utc().isoformat(),
                "duration_minutes": max(int(prev_state.get("duration_minutes") or 0), curr_dur),
            }
    except Exception as ex:
        logger.warning("Помилка обробки сповіщення повітряної тривоги для об'єкта %s: %s", getattr(facility, "id", None), ex)


async def get_facility_alert(db: AsyncSession, facility_id: int, force: bool = False) -> Dict[str, Any]:
    """
    Повертає статус повітряної тривоги для конкретного об'єкта
    з паралельним опитуванням та автоматичною звіркою двох провайдерів
    (alerts.in.ua + api.ukrainealarm.com) за правилом найгіршого сценарію (страхування від передчасного відбою).
    """
    facility = await db.get(Facility, facility_id)
    if not facility:
        return {
            "is_active": False,
            "level": AlertLevel.GREEN.value,
            "threat_title": "Об'єкт не знайдено",
            "region_name": "Україна",
            "icon": "🟢"
        }

    # Уніфіковане визначення чистого міста та області без дублювання
    from backend.app.services.weather_service import clean_city_and_region
    city_name, region_name = clean_city_and_region(
        city_raw=getattr(facility, "city", None),
        address_raw=facility.address,
        name_raw=facility.name
    )
    cache_key = f"alert_fac_{facility_id}_{region_name.lower()}_{city_name.lower()}"
    now_ts = time.time()
    cache_ttl = get_effective_int_setting("alerts_cache_seconds", "ALERTS_CACHE_SECONDS", settings.ALERTS_CACHE_SECONDS, min_value=5)

    # Перевірка кешу об'єкта (якщо не запрошено примусове оновлення)
    cached = _ALERTS_CACHE.get(cache_key)
    if not force and cached and (now_ts - cached[0]) < cache_ttl:
        return cached[1]

    # Ініціалізація провайдерів
    token_in_ua = get_effective_str_setting("alerts_in_ua_token", "ALERTS_IN_UA_TOKEN", "")
    key_alarm = get_effective_str_setting("ukraine_alarm_api_key", "UKRAINE_ALARM_API_KEY", "")

    res_in_ua: Optional[Dict[str, Any]] = None
    res_ua_alarm: Optional[Dict[str, Any]] = None

    tasks = []
    task_names = []
    if token_in_ua:
        tasks.append(AlertsInUaProvider(token_in_ua).fetch_alert(region_name, city_name, force=force))
        task_names.append("in_ua")
    if key_alarm:
        tasks.append(UkraineAlarmProvider(key_alarm).fetch_alert(region_name, city_name, force=force))
        task_names.append("ua_alarm")

    if tasks:
        outcomes = await asyncio.gather(*tasks, return_exceptions=True)
        for name, outcome in zip(task_names, outcomes):
            if isinstance(outcome, Exception):
                logger.warning(f"Збій провайдера тривог ({name}): {outcome}")
            elif isinstance(outcome, dict):
                if name == "in_ua":
                    res_in_ua = outcome
                elif name == "ua_alarm":
                    res_ua_alarm = outcome

    raw_result = fuse_provider_results(res_in_ua, res_ua_alarm)

    # Якщо бойових ключів немає або обидва зовнішні запити не дали результату
    if not raw_result:
        if cached and (token_in_ua or key_alarm):
            return cached[1]
        mock_res = await MockAlertProvider().fetch_alert(region_name, city_name, force=force)
        raw_result = fuse_provider_results(mock_res, None)

    level = raw_result.get("level", AlertLevel.GREEN.value)
    threat_type = raw_result.get("threat_type", AlertThreatType.NONE.value)
    title, threat_icon = get_threat_display_info(threat_type, level)

    icon_map = {
        "green": "🟢",
        "yellow": "🟡",
        "red": "🔴"
    }

    started_at_val = raw_result.get("started_at")
    duration_minutes = raw_result.get("duration_minutes", 0)
    if raw_result.get("is_active") and started_at_val and not duration_minutes:
        try:
            dt_start = datetime.fromisoformat(str(started_at_val).replace("Z", "+00:00"))
            if dt_start.tzinfo is None:
                dt_start = dt_start.replace(tzinfo=timezone.utc)
            diff_sec = (now_utc(naive=False) - dt_start).total_seconds()
            if diff_sec > 0:
                duration_minutes = max(1, int(diff_sec // 60))
        except Exception:
            duration_minutes = 0

    result = {
        "is_active": raw_result.get("is_active", False),
        "level": level,
        "level_label_ua": ALERT_LEVEL_LABELS_UA.get(level, level),
        "threat_type": threat_type,
        "threat_title": title,
        "threat_icon": threat_icon,
        "icon": icon_map.get(level, "🟢"),
        "city": city_name,
        "region_name": region_name,
        "location_title": raw_result.get("location_title") or region_name,
        "started_at": started_at_val,
        "duration_minutes": duration_minutes,
        "operator_advice": get_operator_safety_advice(level, threat_type),
        "provider": raw_result.get("provider", "local"),
        "verification_status": raw_result.get("verification_status", "single_source"),
        "verification_note": raw_result.get("verification_note", ""),
        "discrepancy_note": raw_result.get("discrepancy_note", ""),
        "has_higher_alt_level": bool(raw_result.get("has_higher_alt_level", False)),
        "sources": raw_result.get("sources") or [],
        "updated_at": now_facility().isoformat()
    }

    _ALERTS_CACHE[cache_key] = (now_ts, result)
    await evaluate_and_notify_facility_alert_transition(db, facility, result)
    return result


async def check_all_facilities_air_alerts(db: AsyncSession) -> None:
    """
    Перевіряє статус повітряної тривоги по всіх об'єктах
    та автоматично відправляє сповіщення при оголошенні тривоги або відбої.
    """
    from sqlalchemy import select
    res = await db.execute(select(Facility))
    facilities = res.scalars().all()
    for fac in facilities:
        try:
            await get_facility_alert(db, fac.id, force=False)
        except Exception as ex:
            logger.warning("Помилка фонової перевірки тривоги для об'єкта %s: %s", fac.id, ex)

    await check_user_location_override_alerts(db)


_USER_OVERRIDE_ALERT_HISTORY: Dict[Tuple[str, str], str] = {}


async def check_user_location_override_alerts(db: AsyncSession) -> None:
    """Poll air-alert status for unique confirmed user geo overrides and notify only matching users."""
    from sqlalchemy import select, or_
    from backend.app.models.user import User
    from backend.app.services.location_service import get_alert_for_location
    from backend.app.services.notification_service import send_push_notification

    q = select(User.id, User.alert_region, User.alert_city).where(
        User.is_active == True,  # noqa: E712
        or_(User.alert_city.isnot(None), User.alert_region.isnot(None)),
    )
    res = await db.execute(q)
    groups: Dict[Tuple[str, str], List[int]] = {}
    for uid, a_reg, a_city in res.all():
        r = (a_reg or "").strip()
        c = (a_city or "").strip()
        if not r and not c:
            continue
        groups.setdefault((r, c), []).append(int(uid))

    for (region, city), user_ids in groups.items():
        try:
            alert_data = await get_alert_for_location(city, region, force=False)
            curr_level = str(alert_data.get("level") or "green").lower()
            loc_key = (region.lower(), city.lower())
            prev_level = _USER_OVERRIDE_ALERT_HISTORY.get(loc_key)
            _USER_OVERRIDE_ALERT_HISTORY[loc_key] = curr_level
            if prev_level is None:
                # Seed baseline state on first check after restart to avoid false alarm storm
                continue

            loc_label = city or region
            if (prev_level == "green" and curr_level in ("yellow", "red")) or (prev_level == "yellow" and curr_level == "red"):
                # Cross-worker deduplication using persisted PERSONAL_AIR_ALERT_* log state
                from backend.app.models.notification import NotificationLog
                last_log = (
                    await db.execute(
                        select(NotificationLog.event_type)
                        .where(
                            NotificationLog.event_type.in_(["PERSONAL_AIR_ALERT_START", "PERSONAL_AIR_ALERT_END"]),
                            NotificationLog.title.like(f"%— 📍 {loc_label}"),
                        )
                        .order_by(NotificationLog.created_at.desc(), NotificationLog.id.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if last_log == "PERSONAL_AIR_ALERT_START" and prev_level == "green":
                    continue
                icon = alert_data.get("threat_icon") or "🚨"
                threat_title = alert_data.get("threat_title") or "Повітряна тривога"
                await send_push_notification(
                    db=db,
                    title=f"{icon} {threat_title} — 📍 {loc_label}",
                    body=f"Активна тривога для вашої підтвердженої локації ({loc_label}). Будьте обережні!",
                    event_type="AIR_ALERT_START",
                    url="/",
                    target_user_ids=user_ids,
                )
            elif prev_level in ("yellow", "red") and curr_level == "green":
                from backend.app.models.notification import NotificationLog
                last_log = (
                    await db.execute(
                        select(NotificationLog.event_type)
                        .where(
                            NotificationLog.event_type.in_(["PERSONAL_AIR_ALERT_START", "PERSONAL_AIR_ALERT_END"]),
                            NotificationLog.title.like(f"%— 📍 {loc_label}"),
                        )
                        .order_by(NotificationLog.created_at.desc(), NotificationLog.id.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if last_log == "PERSONAL_AIR_ALERT_END":
                    continue
                await send_push_notification(
                    db=db,
                    title=f"🟢 Відбій тривоги — 📍 {loc_label}",
                    body=f"Відбій повітряної тривоги для вашої підтвердженої локації ({loc_label}).",
                    event_type="AIR_ALERT_END",
                    url="/",
                    target_user_ids=user_ids,
                )
        except Exception as ex:
            logger.info("User override alert check skipped for %s/%s: %s", region, city, type(ex).__name__)


async def run_air_alert_checker_loop(interval_seconds: int = 45) -> None:
    """
    Фоновий цикл моніторингу повітряних тривог та відбоїв по всіх об'єктах.
    """
    from backend.app.database import AsyncSessionLocal
    logger.info("Air Alert notification checker loop started (interval: %ss)", interval_seconds)
    consecutive_failures = 0
    while True:
        try:
            await asyncio.sleep(interval_seconds)
            async with AsyncSessionLocal() as db:
                await check_all_facilities_air_alerts(db)
            consecutive_failures = 0
        except asyncio.CancelledError:
            break
        except Exception as ex:
            consecutive_failures += 1
            if consecutive_failures >= 3:
                logger.error(
                    "Persistent Air Alert checker loop failure (#%d): %s",
                    consecutive_failures,
                    ex,
                    exc_info=True,
                    extra={"component": "air_alert_checker", "operation": "poll"},
                )
            else:
                logger.warning(
                    "Transient Air Alert checker loop error (#%d): %s",
                    consecutive_failures,
                    ex,
                    exc_info=True,
                    extra={"component": "air_alert_checker", "operation": "poll"},
                )
