import json
import re
import sys
import math
import logging
import asyncio
import datetime
import httpx
from zoneinfo import ZoneInfo
from typing import Dict, Any, Optional, Tuple
from sqlalchemy import select, delete, update
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

from backend.app.config import settings
from backend.app.core.secrets import encrypt_secret, decrypt_secret, is_encrypted_secret

from backend.app.models.settings import SystemSetting
from backend.app.models.facility import Facility
from backend.app.models.generator import Generator, GeneratorSchedule, GeneratorRun
from backend.app.models.fuel import FuelStock, FuelReceipt, FuelTransfer
from backend.app.models.canister import CanisterPool, CanisterTransaction
from backend.app.models.maintenance import MaintenanceSchedule, MaintenanceRecord
from backend.app.models.fault import Fault
from backend.app.models.audit import AuditLog, SystemAdjustment
from backend.app.models.user import User, PasswordResetToken
from backend.app.models.idempotency import IdempotencyRecord
from backend.app.models.measurement import FuelMeasurement
from backend.app.models.notification import PushSubscription, NotificationLog
from backend.app.models.security import AuthAttempt, RevokedToken
from backend.app.services.avatar_service import delete_avatar_file

# Default WOG Ukraine retail fuel prices fallback (UAH per liter)
DEFAULT_INTERNET_PRICES: Dict[str, float] = {
    "А-95": 81.90,
    "А-95 Mustang": 84.90,
    "А-100 Mustang": 91.90,
    "А-92": 81.90,
    "ДП": 96.90,
    "ДП Mustang+": 104.90,
    "ГАЗ": 61.90,
    "AdBlue": 62.90,
}

DEFAULT_WOG_LINEUP = [
    {"type": "ДП", "brand": "Євро5", "label": "ДП Євро5", "price": 96.90},
    {"type": "ДП", "brand": "Mustang+", "label": "ДП Mustang+", "price": 104.90},
    {"type": "95", "brand": "Євро5-Е10", "label": "95 Євро5-Е10", "price": 81.90},
    {"type": "95", "brand": "Mustang Євро5-Е10", "label": "95 Mustang Євро5-Е10", "price": 84.90},
    {"type": "100", "brand": "Mustang Євро5-Е0", "label": "100 Mustang Євро5-Е0", "price": 91.90},
    {"type": "ГАЗ", "brand": "", "label": "ГАЗ", "price": 61.90},
    {"type": "AdBlue", "brand": "", "label": "AdBlue", "price": 62.90},
]

# Default OKKO Ukraine retail fuel prices fallback (UAH per liter)
DEFAULT_OKKO_PRICES: Dict[str, float] = {
    "А-95": 81.90,
    "А-95 Pulls": 84.90,
    "А-100 Pulls": 91.90,
    "А-92": 81.90,
    "ДП": 96.90,
    "ДП Pulls": 99.90,
    "ГАЗ": 61.90,
    "AdBlue": 62.90,
}

DEFAULT_OKKO_LINEUP = [
    {"type": "ДП", "brand": "Євро", "label": "ДП Євро", "price": 96.90},
    {"type": "ДП", "brand": "Pulls", "label": "Pulls Дизель", "price": 99.90},
    {"type": "95", "brand": "Євро", "label": "А-95 Євро", "price": 81.90},
    {"type": "95", "brand": "Pulls", "label": "Pulls 95", "price": 84.90},
    {"type": "100", "brand": "Pulls", "label": "Pulls 100", "price": 91.90},
    {"type": "ГАЗ", "brand": "СПБТ", "label": "ГАЗ (СПБТ)", "price": 61.90},
    {"type": "AdBlue", "brand": "", "label": "AdBlue", "price": 62.90},
]

FUEL_PRICES_TTL_SECONDS = 3 * 3600  # 3 hours auto-refresh TTL

# Default dynamic system settings (stored in DB table `system_settings`)
DEFAULT_SYSTEM_SETTINGS: Dict[str, Any] = {
    "organization_name": "MAXI-UA LLC",
    "facility_timezone": "Europe/Kyiv",
    "work_schedule_start": "08:00",
    "work_schedule_end": "20:00",
    "enforce_work_schedule": True,
    "apply_to_all_generators": False,
    "default_maintenance_interval_hours": 300.0,
    "login_max_attempts": 5,
    "login_lockout_seconds": 300,
    # Fuel pricing configuration (0.0 means "not manually set -> use WOG internet price")
    "fuel_price_a95": 0.0,
    "fuel_price_a92": 0.0,
    "fuel_price_dp": 0.0,
    "auto_fetch_fuel_prices": True,
    # Cached WOG internet prices
    "internet_price_a95": DEFAULT_INTERNET_PRICES["А-95"],
    "internet_price_a95_mustang": DEFAULT_INTERNET_PRICES["А-95 Mustang"],
    "internet_price_a100_mustang": DEFAULT_INTERNET_PRICES["А-100 Mustang"],
    "internet_price_a92": DEFAULT_INTERNET_PRICES["А-92"],
    "internet_price_dp": DEFAULT_INTERNET_PRICES["ДП"],
    "internet_price_dp_mustang": DEFAULT_INTERNET_PRICES["ДП Mustang+"],
    "internet_price_gas": DEFAULT_INTERNET_PRICES["ГАЗ"],
    "internet_price_adblue": DEFAULT_INTERNET_PRICES["AdBlue"],
    "wog_lineup": DEFAULT_WOG_LINEUP,
    "internet_prices_updated_at": "",
    "internet_prices_source": "АЗК WOG (https://wog.ua/ua/fuels/)",
    "internet_prices_is_live": True,
    # Cached OKKO internet prices
    "okko_price_a95": DEFAULT_OKKO_PRICES["А-95"],
    "okko_price_a95_pulls": DEFAULT_OKKO_PRICES["А-95 Pulls"],
    "okko_price_a100_pulls": DEFAULT_OKKO_PRICES["А-100 Pulls"],
    "okko_price_a92": DEFAULT_OKKO_PRICES["А-92"],
    "okko_price_dp": DEFAULT_OKKO_PRICES["ДП"],
    "okko_price_dp_pulls": DEFAULT_OKKO_PRICES["ДП Pulls"],
    "okko_price_gas": DEFAULT_OKKO_PRICES["ГАЗ"],
    "okko_price_adblue": DEFAULT_OKKO_PRICES["AdBlue"],
    "okko_lineup": DEFAULT_OKKO_LINEUP,
    "okko_prices_updated_at": "",
    "okko_prices_source": "АЗК OKKO (https://www.okko.ua/fuels)",
    "okko_prices_is_live": True,
    # Push Notifications configuration
    "notifications_enabled": True,
    "notify_generator_start": True,
    "notify_generator_stop": True,
    "notify_low_fuel": True,
    "low_fuel_threshold_l": 5.0,
    "notify_maintenance": True,
    "max_maintenance_notifications_per_day": 2,
    "notify_critical_faults": True,
    "notify_outside_schedule": True,
    "notify_yasno_outages": True,
    "notify_air_alerts": True,
    "notify_air_alert_end": True,
    "notify_weather_warnings": True,
    "weather_warning_min_level": "orange",
    "vapid_claims_sub": "mailto:maxiuallc@gmail.com",
    # Automated Backups configuration
    "backup_auto_enabled": False,
    "backup_schedule_time": "03:00",
    "backup_frequency": "daily",
    "backup_retention_count": 7,
    "backup_default_type": "full",
    "backup_last_auto_run_date": "",
    # Operational Safeguards ("Запобіжники")
    "max_continuous_run_hours": 12.0,
    "auto_stop_on_schedule_end": True,
    "notify_running_heartbeat": True,
    "heartbeat_interval_hours": 4.0,
    "warmup_reminder_enabled": True,
    "warmup_idle_days": 14,
    "warmup_duration_minutes": 15,
    "warmup_cold_temp_c": -10.0,
    "warmup_trigger_mode": "any",
    "fuel_receipt_max_liters_warning": 1000.0,
    "fuel_receipt_min_price": 15.0,
    "fuel_receipt_max_price": 250.0,
    "test_run_threshold_seconds": 120,
    # SMTP Email System & Failover Configuration
    "smtp_enabled": False,
    "smtp_primary_host": "smtp.gmail.com",
    "smtp_primary_port": 587,
    "smtp_primary_user": "",
    "smtp_primary_password": "",
    "smtp_primary_ssl": False,
    "smtp_primary_from": "",
    "smtp_fallback_enabled": False,
    "smtp_fallback_host": "smtp.ukr.net",
    "smtp_fallback_port": 465,
    "smtp_fallback_user": "",
    "smtp_fallback_password": "",
    "smtp_fallback_ssl": True,
    "smtp_fallback_from": "",
    # Email Notification Event Triggers
    "email_notify_password_change": True,
    "email_notify_new_user_registration": True,
    "email_notify_safety_stop": True,
    "email_notify_empty_tank": True,
    "email_notify_low_fuel": True,
    "email_notify_outside_schedule": True,
    "email_notify_critical_fault": True,
    "email_notify_maintenance_due": True,
    "email_weekly_report_enabled": False,
    "email_weekly_report_format": "pdf",
    "email_weekly_recipients": "",
    "email_weekly_send_day": 0,
    "email_weekly_send_time": "08:00",
    "last_weekly_digest_date": "",
    # Default Facility, Generator & Fuel Stock Chain (Fixed Binding)
    "default_facility_id": None,
    "default_generator_id": None,
    "default_fuel_stock_id": None,
    "email_weekly_facility_id": None,
    "email_weekly_generator_id": None,
    # Server, Domain, Auth & Integration Settings (DB overrides .env fallback)
    "primary_domain": "",
    "allowed_hosts": "",
    "cors_origins": "",
    "access_token_expire_minutes": None,
    "openweather_api_key": "",
    "weather_provider": "auto",
    "weather_cache_minutes": None,
    "alerts_in_ua_token": "",
    "ukraine_alarm_api_key": "",
    "alerts_cache_seconds": None,
    "ukraine_alarm_cache_seconds": None,
    "firebase_service_account_json": "",
    "telegram_bot_token": "",
    "telegram_bot_username": "",
    "telegram_webhook_secret": "",
    "telegram_auth_enabled": True,
    "google_client_id": "",
    "google_client_secret": "",
    "google_auth_enabled": True,
    "allow_external_self_registration": True,
    "allow_demo_mode_for_pending": True,
    "tracebox_url": "",
    "tracebox_api_key": "",
    "tracebox_browser_api_key": "",
}

# Settings strictly restricted to SuperAdmin server-config endpoints/UI
SERVER_ONLY_SETTING_KEYS: frozenset[str] = frozenset({
    "primary_domain",
    "allowed_hosts",
    "cors_origins",
    "access_token_expire_minutes",
    "openweather_api_key",
    "weather_provider",
    "weather_cache_minutes",
    "alerts_in_ua_token",
    "ukraine_alarm_api_key",
    "alerts_cache_seconds",
    "ukraine_alarm_cache_seconds",
    "firebase_service_account_json",
    "telegram_bot_token",
    "telegram_bot_username",
    "telegram_webhook_secret",
    "telegram_auth_enabled",
    "google_client_id",
    "google_client_secret",
    "google_auth_enabled",
    "allow_external_self_registration",
    "allow_demo_mode_for_pending",
    "tracebox_url",
    "tracebox_api_key",
    "tracebox_browser_api_key",
    "vapid_private_key_pem",
})

# Secret values encrypted at rest inside `system_settings` using Fernet (`enc:v1:`)
SECRET_SETTING_KEYS: frozenset[str] = frozenset({
    "smtp_primary_password",
    "smtp_fallback_password",
    "openweather_api_key",
    "alerts_in_ua_token",
    "ukraine_alarm_api_key",
    "firebase_service_account_json",
    "telegram_bot_token",
    "telegram_webhook_secret",
    "google_client_secret",
    "tracebox_api_key",
    "tracebox_browser_api_key",
    "vapid_private_key_pem",
})

# Mapping from DB key -> .env attribute name for seamless migration / fallback
SERVER_ENV_ATTR_MAP: Dict[str, str] = {
    "primary_domain": "PRIMARY_DOMAIN",
    "allowed_hosts": "ALLOWED_HOSTS",
    "cors_origins": "CORS_ORIGINS",
    "access_token_expire_minutes": "ACCESS_TOKEN_EXPIRE_MINUTES",
    "openweather_api_key": "OPENWEATHER_API_KEY",
    "weather_provider": "WEATHER_PROVIDER",
    "weather_cache_minutes": "WEATHER_CACHE_MINUTES",
    "alerts_in_ua_token": "ALERTS_IN_UA_TOKEN",
    "ukraine_alarm_api_key": "UKRAINE_ALARM_API_KEY",
    "alerts_cache_seconds": "ALERTS_CACHE_SECONDS",
    "ukraine_alarm_cache_seconds": "UKRAINE_ALARM_CACHE_SECONDS",
    "firebase_service_account_json": "FIREBASE_SERVICE_ACCOUNT_JSON",
    "telegram_bot_token": "TELEGRAM_BOT_TOKEN",
    "telegram_bot_username": "TELEGRAM_BOT_USERNAME",
    "telegram_webhook_secret": "TELEGRAM_WEBHOOK_SECRET",
    "google_client_id": "GOOGLE_CLIENT_ID",
    "google_client_secret": "GOOGLE_CLIENT_SECRET",
    "tracebox_url": "TRACEBOX_URL",
    "tracebox_api_key": "TRACEBOX_API_KEY",
    "tracebox_browser_api_key": "TRACEBOX_BROWSER_API_KEY",
}

# In-memory cache of runtime settings for fast synchronous reads (e.g. timezone.py)
RUNTIME_SETTINGS: Dict[str, Any] = dict(DEFAULT_SYSTEM_SETTINGS)

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)(?::[0-5]\d)?$")


def get_runtime_setting(key: str, default: Any = None) -> Any:
    return RUNTIME_SETTINGS.get(key, DEFAULT_SYSTEM_SETTINGS.get(key, default))


def set_runtime_setting(key: str, value: Any) -> None:
    RUNTIME_SETTINGS[key] = value


def get_effective_str_setting(key: str, env_attr: Optional[str] = None, default: str = "") -> str:
    """Resolve string setting with priority: runtime DB value -> .env attribute -> default."""
    val = RUNTIME_SETTINGS.get(key)
    if isinstance(val, str) and val.strip():
        return val.strip()
    attr = env_attr or SERVER_ENV_ATTR_MAP.get(key)
    if attr:
        env_val = getattr(settings, attr, None)
        if isinstance(env_val, str) and env_val.strip():
            return env_val.strip()
    return default


def get_effective_int_setting(
    key: str,
    env_attr: Optional[str] = None,
    default: int = 0,
    min_value: int = 1,
) -> int:
    """Resolve integer setting with priority: runtime DB value -> .env attribute -> default."""
    val = RUNTIME_SETTINGS.get(key)
    if val is not None and val != "":
        try:
            parsed = int(val)
            if parsed >= min_value:
                return parsed
        except (TypeError, ValueError):
            pass
    attr = env_attr or SERVER_ENV_ATTR_MAP.get(key)
    if attr:
        env_val = getattr(settings, attr, None)
        if env_val is not None and env_val != "":
            try:
                parsed = int(env_val)
                if parsed >= min_value:
                    return parsed
            except (TypeError, ValueError):
                pass
    return default


def get_effective_primary_domain() -> str:
    """Return active primary domain from DB or .env fallback."""
    return get_effective_str_setting("primary_domain", "PRIMARY_DOMAIN", "sdgen.pp.ua").strip("/") or "sdgen.pp.ua"


def get_effective_allowed_hosts() -> list[str]:
    """Derive trusted hosts dynamically from DB overrides or .env fallback."""
    hosts_override = get_effective_str_setting("allowed_hosts", "ALLOWED_HOSTS", "")
    if hosts_override:
        hosts = [h.strip() for h in hosts_override.split(",") if h.strip()]
    else:
        domain = get_effective_primary_domain()
        hosts = [
            domain,
            f"www.{domain}",
            "sdgen.pp.ua",
            "www.sdgen.pp.ua",
            "generator-016.pp.ua",
            "www.generator-016.pp.ua",
            "localhost",
            "127.0.0.1",
        ]
    for def_host in ("testserver", "test", "app", "nginx"):
        if def_host not in hosts:
            hosts.append(def_host)
    return list(dict.fromkeys(hosts))


def get_effective_cors_origins() -> list[str]:
    """Derive allowed CORS origins dynamically from DB overrides or .env fallback."""
    cors_override = get_effective_str_setting("cors_origins", "CORS_ORIGINS", "")
    if cors_override:
        return [o.strip() for o in cors_override.split(",") if o.strip()]
    domain = get_effective_primary_domain()
    origins = [
        f"https://{domain}",
        f"https://www.{domain}",
        f"http://{domain}",
        "https://sdgen.pp.ua",
        "https://www.sdgen.pp.ua",
        "http://sdgen.pp.ua",
        "https://generator-016.pp.ua",
        "https://www.generator-016.pp.ua",
        "http://generator-016.pp.ua",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ]
    return list(dict.fromkeys(origins))


def get_setting_source(key: str) -> str:
    """Describe where an effective server setting currently originates: db | env | default."""
    db_val = RUNTIME_SETTINGS.get(key)
    if key in SECRET_SETTING_KEYS:
        if isinstance(db_val, str) and db_val.strip():
            return "db"
    elif db_val not in (None, ""):
        return "db"
    attr = SERVER_ENV_ATTR_MAP.get(key)
    if attr:
        env_val = getattr(settings, attr, None)
        if env_val not in (None, ""):
            return "env"
    return "default"


def get_runtime_timezone() -> str:
    tz = str(RUNTIME_SETTINGS.get("facility_timezone") or "Europe/Kyiv").strip()
    try:
        ZoneInfo(tz)
        return tz
    except Exception:
        return "Europe/Kyiv"


def is_fuel_prices_stale(updated_at_str: Optional[str], ttl_seconds: int = FUEL_PRICES_TTL_SECONDS) -> bool:
    """Return True if fuel prices timestamp is missing, unparseable, or older than ttl_seconds."""
    raw = str(updated_at_str or "").strip()
    if not raw:
        return True
    try:
        tz = ZoneInfo(get_runtime_timezone())
        dt = datetime.datetime.strptime(raw, "%Y-%m-%d %H:%M:%S").replace(tzinfo=tz)
        now = datetime.datetime.now(tz)
        age_sec = (now - dt).total_seconds()
        return age_sec < 0 or age_sec >= ttl_seconds
    except Exception:
        return True


def _collect_wog_fuel_blocks(obj: Any, out: list) -> None:
    """Recursively collect WOG Next.js `block.fuels_fuel` items from __NEXT_DATA__."""
    if isinstance(obj, dict):
        if obj.get("i_am_page_element") == "block.fuels_fuel" and obj.get("price") is not None:
            out.append(obj)
            return
        for v in obj.values():
            _collect_wog_fuel_blocks(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _collect_wog_fuel_blocks(v, out)


def _parse_wog_fuel_html(html: str) -> Tuple[Dict[str, float], list]:
    """Parse fuel prices and lineup from wog.ua/ua/fuels HTML."""
    prices = dict(DEFAULT_INTERNET_PRICES)
    lineup = []

    # Method 1: Parse real JSON inside <script id="__NEXT_DATA__"> (handles optional brand for ГАЗ / AdBlue)
    next_m = re.search(r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if next_m:
        try:
            next_data = json.loads(next_m.group(1))
            blocks: list = []
            _collect_wog_fuel_blocks(next_data, blocks)
            for blk in blocks:
                try:
                    raw_p = float(blk.get("price"))
                    val_uah = round(raw_p / 100.0, 2) if raw_p >= 1000 else round(raw_p, 2)
                except (TypeError, ValueError):
                    continue
                if 10.0 <= val_uah <= 300.0:
                    f_type = str(blk.get("type") or "").strip()
                    f_brand = str(blk.get("brand") or "").strip()
                    if f_type:
                        lineup.append({
                            "type": f_type,
                            "brand": f_brand,
                            "label": f"{f_type} {f_brand}".strip(),
                            "price": val_uah,
                        })
        except Exception as e:
            logger.debug("WOG __NEXT_DATA__ JSON parse fallback: %s", e)

    # Method 2: Regex fallback for inline SSR JSON blocks (with optional "brand")
    if not lineup:
        json_matches = re.finditer(
            r'"price"\s*:\s*(\d+)\s*,\s*"cla"\s*:\s*"[^"]*"\s*,\s*"i_am_page_element"\s*:\s*"block\.fuels_fuel"\s*,\s*"type"\s*:\s*"([^"]*)"(?:\s*,\s*"brand"\s*:\s*"([^"]*)")?',
            html
        )
        for m in json_matches:
            val_uah = round(int(m.group(1)) / 100.0, 2)
            if 10.0 <= val_uah <= 300.0:
                f_type = m.group(2).strip()
                f_brand = (m.group(3) or "").strip()
                lineup.append({"type": f_type, "brand": f_brand, "label": f"{f_type} {f_brand}".strip(), "price": val_uah})

    # Method 3: Fallback to HTML blocks on https://wog.ua/ua/fuels/ if JSON layout changes
    if not lineup:
        html_matches = re.finditer(
            r'<div class="s_type__[^"]*">([^<]*)</div><div class="s_brand__[^"]*">([^<]*)</div></div><div class="s_price__[^"]*">([0-9]+(?:[.,][0-9]+)?)</div>',
            html
        )
        for m in html_matches:
            val_uah = round(float(m.group(3).replace(",", ".")), 2)
            if 10.0 <= val_uah <= 300.0:
                f_type = m.group(1).strip()
                f_brand = m.group(2).strip()
                lineup.append({"type": f_type, "brand": f_brand, "label": f"{f_type} {f_brand}".strip(), "price": val_uah})

    for item in lineup:
        ft = item["type"].upper()
        fb = item["brand"].upper()
        p = item["price"]
        if ft == "100" or "100" in ft:
            prices["А-100 Mustang"] = p
        elif ft == "95":
            if "MUSTANG" in fb:
                prices["А-95 Mustang"] = p
            else:
                prices["А-95"] = p
                # WOG no longer sells А-92; sync А-92 fallback to standard WOG 95 Euro5
                prices["А-92"] = p
        elif ft == "ДП":
            if "MUSTANG" in fb:
                prices["ДП Mustang+"] = p
            else:
                prices["ДП"] = p
        elif "ГАЗ" in ft or "LPG" in ft:
            prices["ГАЗ"] = p
        elif "ADBLUE" in ft or "ADBLUE" in fb:
            prices["AdBlue"] = p
        elif ft == "92" or "92" in fb:
            prices["А-92"] = p

    return prices, lineup


def _build_okko_payload(raw_floats: list[float]) -> Tuple[Dict[str, float], list]:
    """Build normalized OKKO price dict and lineup list from positional float prices (fallback)."""
    prices = dict(DEFAULT_OKKO_PRICES)
    p_pulls100 = raw_floats[0]
    p_pulls_dp = raw_floats[1]
    p_dp_euro = raw_floats[2]
    p_pulls95 = raw_floats[3]
    p_a95_euro = raw_floats[4]
    p_gas = raw_floats[5] if len(raw_floats) > 5 else DEFAULT_OKKO_PRICES["ГАЗ"]
    p_adblue = raw_floats[6] if len(raw_floats) > 6 else DEFAULT_OKKO_PRICES["AdBlue"]

    prices["А-100 Pulls"] = p_pulls100
    prices["ДП Pulls"] = p_pulls_dp
    prices["ДП"] = p_dp_euro
    prices["А-95 Pulls"] = p_pulls95
    prices["А-95"] = p_a95_euro
    prices["А-92"] = p_a95_euro
    prices["ГАЗ"] = p_gas
    prices["AdBlue"] = p_adblue

    lineup = [
        {"type": "ДП", "brand": "Євро", "label": "ДП Євро", "price": p_dp_euro},
        {"type": "ДП", "brand": "Pulls", "label": "Pulls Дизель", "price": p_pulls_dp},
        {"type": "95", "brand": "Євро", "label": "А-95 Євро", "price": p_a95_euro},
        {"type": "95", "brand": "Pulls", "label": "Pulls 95", "price": p_pulls95},
        {"type": "100", "brand": "Pulls", "label": "Pulls 100", "price": p_pulls100},
        {"type": "ГАЗ", "brand": "СПБТ", "label": "ГАЗ (СПБТ)", "price": p_gas},
        {"type": "AdBlue", "brand": "", "label": "AdBlue", "price": p_adblue},
    ]
    return prices, lineup


def _parse_okko_nuxt_semantic(html: str) -> Optional[Tuple[Dict[str, float], list]]:
    """
    Resolve window.__NUXT__ IIFE symbol table and map OKKO bullets.items
    semantically by fuel_code / title / type (resilient to card reordering).
    """
    nuxt_m = re.search(r"window\.__NUXT__=\(function\(([^)]+)\)\{", html)
    bm = re.search(r"bullets\s*:\s*\{items:\s*\[([^\]]*)\]", html)
    if not nuxt_m or not bm:
        return None
    end_m = re.search(r"\}\)?\(([^<]+?)\)\)?;?</script>", html[nuxt_m.start():])
    if not end_m:
        return None
    try:
        params = [p.strip() for p in nuxt_m.group(1).split(",")]
        raw_args = re.sub(r"\bvoid 0\b", "null", end_m.group(1))
        args = json.loads("[" + raw_args + "]")
        sym = dict(zip(params, args))
    except Exception:
        return None

    prices = dict(DEFAULT_OKKO_PRICES)
    matched_count = 0

    for item_m in re.finditer(r"\{([^{}]+)\}", bm.group(1)):
        body = item_m.group(1)
        rec: Dict[str, Any] = {}
        for k in ("title", "price", "type", "fuel_code"):
            km = re.search(rf'\b{k}\s*:\s*("[^"]*"|\'[^\']*\'|[A-Za-z0-9_$]+)', body)
            if km:
                v = km.group(1)
                if v[0] in ("'", '"'):
                    rec[k] = v[1:-1]
                elif v in sym:
                    rec[k] = sym[v]
                else:
                    rec[k] = v
        raw_p = rec.get("price")
        if raw_p is None:
            continue
        try:
            p = round(float(str(raw_p).replace(",", ".")), 2)
        except (TypeError, ValueError):
            continue
        if not (10.0 <= p <= 300.0):
            continue

        code = str(rec.get("fuel_code") or "").strip().upper()
        title = str(rec.get("title") or "").strip().upper()
        ftype = str(rec.get("type") or "").strip().upper()
        is_pulls = "PULLS" in code or "PULLS" in ftype

        if "100" in code or title == "100":
            prices["А-100 Pulls"] = p
            matched_count += 1
        elif code in ("DP", "PULLS DIESEL") or "DIESEL" in code or "ДП" in title:
            if is_pulls:
                prices["ДП Pulls"] = p
            else:
                prices["ДП"] = p
            matched_count += 1
        elif "95" in code or title == "95":
            if is_pulls:
                prices["А-95 Pulls"] = p
            else:
                prices["А-95"] = p
                prices["А-92"] = p
            matched_count += 1
        elif code == "SPBT" or "ГАЗ" in title or "LPG" in code:
            prices["ГАЗ"] = p
            matched_count += 1
        elif "ADBLUE" in code or "ADBLUE" in title:
            prices["AdBlue"] = p
            matched_count += 1

    if matched_count < 4:
        return None

    lineup = [
        {"type": "ДП", "brand": "Євро", "label": "ДП Євро", "price": prices["ДП"]},
        {"type": "ДП", "brand": "Pulls", "label": "Pulls Дизель", "price": prices["ДП Pulls"]},
        {"type": "95", "brand": "Євро", "label": "А-95 Євро", "price": prices["А-95"]},
        {"type": "95", "brand": "Pulls", "label": "Pulls 95", "price": prices["А-95 Pulls"]},
        {"type": "100", "brand": "Pulls", "label": "Pulls 100", "price": prices["А-100 Pulls"]},
        {"type": "ГАЗ", "brand": "СПБТ", "label": "ГАЗ (СПБТ)", "price": prices["ГАЗ"]},
        {"type": "AdBlue", "brand": "", "label": "AdBlue", "price": prices["AdBlue"]},
    ]
    return prices, lineup


def _parse_okko_fuel_html(html: str) -> Optional[Tuple[Dict[str, float], list]]:
    """Parse fuel prices and lineup from okko.ua/fuels HTML, or None if layout unavailable."""
    # Method 1: Semantic Nuxt SSR symbol resolution (resilient to order changes)
    semantic = _parse_okko_nuxt_semantic(html)
    if semantic:
        return semantic

    # Method 2: Extract prices positionally from bullets: { items: [...] }
    bm = re.search(r'bullets\s*:\s*\{items:\s*\[([^\]]*)\]', html)
    if bm:
        raw_items = re.findall(r'\{[^{}]*?price\s*:\s*["\']([0-9.]+)["\'][^{}]*?\}', bm.group(1))
        if len(raw_items) >= 5:
            return _build_okko_payload([float(x) for x in raw_items])

    # Method 3: Fallback to rendered DOM elements if Nuxt SSR layout differs
    dom_prices = re.findall(r'class="price"[^>]*>\s*(\d+)\s*<sup[^>]*>(\d+)</sup>\s*</span>', html)
    if len(dom_prices) >= 5:
        return _build_okko_payload([float(f"{a}.{b}") for a, b in dom_prices])

    return None


def _parse_minfin_fuel_html(html: str, provider: str = "wog") -> Optional[Tuple[Dict[str, float], list]]:
    """
    Parse live retail fuel prices from index.minfin.com.ua/ua/markets/fuel/tm/{wog|okko}/.
    Used as an automatic secondary live source when wog.ua / okko.ua blocks datacenter IPs (e.g. HTTP 204).
    """
    is_okko = provider.strip().lower() == "okko"
    base_prices = dict(DEFAULT_OKKO_PRICES if is_okko else DEFAULT_INTERNET_PRICES)
    found: Dict[str, float] = {}
    lineup: list = []

    for row_html in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
        raw_cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row_html, re.S)
        if len(raw_cells) < 2:
            continue
        cells = []
        for c in raw_cells:
            clean = c.replace("&shy;", "").replace("\u00ad", "").replace("&nbsp;", " ")
            clean = re.sub(r"<[^>]+>", " ", clean)
            cells.append(" ".join(clean.split()))
        label = cells[0]
        if not label:
            continue
        # Live Minfin HTML includes an empty spacer <td></td> between fuel name (cells[0])
        # and price (cells[2]); scan cells[1:] for the first valid numeric price cell.
        val = None
        for cell in cells[1:]:
            if not cell:
                continue
            pm = re.match(r"^(\d{2,3})[.,](\d{2})$", cell)
            if pm:
                cand = round(float(f"{pm.group(1)}.{pm.group(2)}"), 2)
                if 10.0 <= cand <= 300.0:
                    val = cand
                    break
            else:
                # Non-empty non-price cell before price (e.g. header row) — keep scanning only empty spacers
                break
        if val is None:
            continue
        lu = label.upper()
        # Only take the top summary table rows (skip regional rows like "Київська", "Дніпропетровська")
        if "А-100" in lu or "100" in lu and ("БЕНЗИН" in lu or "MUSTANG" in lu or "PULLS" in lu):
            key = "А-100 Pulls" if is_okko else "А-100 Mustang"
            if key not in found:
                found[key] = val
                lineup.append({"type": "100", "brand": "Pulls" if is_okko else "Mustang", "label": key, "price": val})
        elif "А-95" in lu or "95" in lu:
            if "MUSTANG" in lu or "PULLS" in lu or "+" in lu or "ПРЕМІУМ" in lu:
                key = "А-95 Pulls" if is_okko else "А-95 Mustang"
                if key not in found:
                    found[key] = val
                    lineup.append({"type": "95", "brand": "Pulls" if is_okko else "Mustang", "label": key, "price": val})
            else:
                if "А-95" not in found:
                    found["А-95"] = val
                    found["А-92"] = val
                    lineup.append({"type": "95", "brand": "Євро5", "label": "А-95 Євро5", "price": val})
        elif "ДИЗЕЛ" in lu or "ДП" in lu:
            if "MUSTANG" in lu or "PULLS" in lu or "+" in lu:
                key = "ДП Pulls" if is_okko else "ДП Mustang+"
                if key not in found:
                    found[key] = val
                    lineup.append({"type": "ДП", "brand": "Pulls" if is_okko else "Mustang+", "label": key, "price": val})
            else:
                if "ДП" not in found:
                    found["ДП"] = val
                    lineup.append({"type": "ДП", "brand": "Євро5", "label": "ДП Євро5", "price": val})
        elif "ГАЗ" in lu or "LPG" in lu or "СПБТ" in lu:
            if "ГАЗ" not in found:
                found["ГАЗ"] = val
                lineup.append({"type": "ГАЗ", "brand": "СПБТ" if is_okko else "", "label": "ГАЗ", "price": val})
        elif "ADBLUE" in lu:
            if "AdBlue" not in found:
                found["AdBlue"] = val
                lineup.append({"type": "AdBlue", "brand": "", "label": "AdBlue", "price": val})

    if "ДП" not in found and "А-95" not in found:
        return None

    base_prices.update(found)
    # Sort lineup cleanly: ДП, ДП+, А-95, А-95+, А-100, ГАЗ, AdBlue
    order = {"ДП": 0, "95": 1, "100": 2, "ГАЗ": 3, "AdBlue": 4}
    lineup.sort(key=lambda it: (order.get(it["type"], 9), 1 if ("Mustang" in it["brand"] or "Pulls" in it["brand"]) else 0))
    return base_prices, lineup


async def fetch_wog_fuel_prices_online(timeout: float = 10.0) -> Tuple[Dict[str, float], list, str, bool]:
    """
    Парсить офіційні актуальні ціни на пальне АЗК WOG:
    1) Основне джерело: https://wog.ua/ua/fuels/
    2) Резервне живе джерело (якщо wog.ua блокує IP дата-центру HTTP 204/403):
       https://index.minfin.com.ua/ua/markets/fuel/tm/wog/
    Повертає: (prices_dict, wog_lineup_list, source_label, is_live_from_internet)
    """
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
    }

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        # Primary: official wog.ua
        try:
            resp = await client.get("https://wog.ua/ua/fuels/", headers=headers)
            if resp.status_code == 200 and len(resp.text) > 500:
                prices, lineup = _parse_wog_fuel_html(resp.text)
                if lineup:
                    return prices, lineup, "АЗК WOG (wog.ua/ua/fuels)", True
            else:
                logger.info("WOG primary wog.ua returned HTTP %s (len=%d), trying live Minfin fallback", resp.status_code, len(resp.text))
        except Exception as e:
            logger.warning("INF-41: Помилка отримання цін АЗК WOG (wog.ua): %s", e)

        # Secondary live source: index.minfin.com.ua (accessible from VPS datacenters)
        try:
            resp_mf = await client.get("https://index.minfin.com.ua/ua/markets/fuel/tm/wog/", headers=headers)
            if resp_mf.status_code == 200 and len(resp_mf.text) > 1000:
                parsed_mf = _parse_minfin_fuel_html(resp_mf.text, provider="wog")
                if parsed_mf:
                    prices_mf, lineup_mf = parsed_mf
                    return prices_mf, lineup_mf, "АЗК WOG (index.minfin.com.ua)", True
        except Exception as e:
            logger.warning("INF-41: Помилка резервного парсингу WOG (index.minfin.com.ua): %s", e)

    logger.info("Використано резервний кеш цін для АЗК WOG")
    return dict(DEFAULT_INTERNET_PRICES), list(DEFAULT_WOG_LINEUP), "АЗК WOG (резервний кеш)", False


async def fetch_okko_fuel_prices_online(timeout: float = 10.0) -> Tuple[Dict[str, float], list, str, bool]:
    """
    Парсить офіційні актуальні ціни на пальне АЗК OKKO:
    1) Основне джерело: https://www.okko.ua/fuels
    2) Резервне живе джерело: https://index.minfin.com.ua/ua/markets/fuel/tm/okko/
    Повертає: (prices_dict, okko_lineup_list, source_label, is_live_from_internet)
    """
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
    }
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        # Primary: official okko.ua
        try:
            resp = await client.get("https://www.okko.ua/fuels", headers=headers)
            if resp.status_code == 200 and len(resp.text) > 500:
                parsed = _parse_okko_fuel_html(resp.text)
                if parsed:
                    prices, lineup = parsed
                    return prices, lineup, "АЗК OKKO (okko.ua/fuels)", True
            else:
                logger.info("OKKO primary okko.ua returned HTTP %s (len=%d), trying live Minfin fallback", resp.status_code, len(resp.text))
        except Exception as e:
            logger.warning("INF-41: Помилка отримання цін АЗК OKKO (okko.ua): %s", e)

        # Secondary live source: index.minfin.com.ua
        try:
            resp_mf = await client.get("https://index.minfin.com.ua/ua/markets/fuel/tm/okko/", headers=headers)
            if resp_mf.status_code == 200 and len(resp_mf.text) > 1000:
                parsed_mf = _parse_minfin_fuel_html(resp_mf.text, provider="okko")
                if parsed_mf:
                    prices_mf, lineup_mf = parsed_mf
                    return prices_mf, lineup_mf, "АЗК OKKO (index.minfin.com.ua)", True
        except Exception as e:
            logger.warning("INF-41: Помилка резервного парсингу OKKO (index.minfin.com.ua): %s", e)

    logger.info("Використано резервний кеш цін для АЗК OKKO")
    return dict(DEFAULT_OKKO_PRICES), list(DEFAULT_OKKO_LINEUP), "АЗК OKKO (резервний кеш)", False


async def load_system_settings(db: AsyncSession) -> Dict[str, Any]:
    """
    Завантажує системні налаштування з таблиці `system_settings`,
    ініціалізує відсутні ключі значеннями за замовчуванням та оновлює RUNTIME_SETTINGS.
    """
    res = await db.execute(select(SystemSetting))
    rows = res.scalars().all()
    existing_map = {r.key: r for r in rows}

    merged: Dict[str, Any] = dict(DEFAULT_SYSTEM_SETTINGS)
    needs_flush = False

    for k, default_val in DEFAULT_SYSTEM_SETTINGS.items():
        if k in existing_map:
            try:
                parsed_val = json.loads(existing_map[k].value_json)
                if k in SECRET_SETTING_KEYS and isinstance(parsed_val, str) and parsed_val:
                    decrypted = decrypt_secret(parsed_val)
                    merged[k] = decrypted
                    if decrypted and not is_encrypted_secret(parsed_val):
                        existing_map[k].value_json = json.dumps(encrypt_secret(decrypted), ensure_ascii=False)
                        needs_flush = True
                else:
                    merged[k] = parsed_val
            except Exception:
                merged[k] = default_val
        else:
            seed_val = default_val
            stored_seed = default_val
            # Seamless first-boot import of .env integration secrets into encrypted DB rows (non-test runtime)
            if "pytest" not in sys.modules and k in SECRET_SETTING_KEYS and k in SERVER_ENV_ATTR_MAP:
                env_raw = getattr(settings, SERVER_ENV_ATTR_MAP[k], "")
                if isinstance(env_raw, str) and env_raw.strip():
                    seed_val = env_raw.strip()
                    stored_seed = encrypt_secret(seed_val)
            merged[k] = seed_val
            db.add(SystemSetting(
                key=k,
                value_json=json.dumps(stored_seed, ensure_ascii=False),
                description=f"Системний параметр {k}"
            ))
            needs_flush = True

    # Авто-міграція старих не-WOG кешованих інтернет-цін на актуальне табло АЗК WOG
    if "WOG" not in str(merged.get("internet_prices_source") or "").upper():
        wog_keys = (
            "internet_price_a95",
            "internet_price_a95_mustang",
            "internet_price_a100_mustang",
            "internet_price_a92",
            "internet_price_dp",
            "internet_price_dp_mustang",
            "internet_price_gas",
            "internet_price_adblue",
            "wog_lineup",
            "internet_prices_source",
        )
        for wk in wog_keys:
            if wk in DEFAULT_SYSTEM_SETTINGS:
                merged[wk] = DEFAULT_SYSTEM_SETTINGS[wk]
                if wk in existing_map:
                    existing_map[wk].value_json = json.dumps(DEFAULT_SYSTEM_SETTINGS[wk], ensure_ascii=False)
                    needs_flush = True

    if needs_flush:
        await db.commit()

    RUNTIME_SETTINGS.update(merged)
    return dict(RUNTIME_SETTINGS)


async def update_system_settings(
    db: AsyncSession,
    updates: Dict[str, Any],
    apply_to_all_generators: Optional[bool] = None
) -> Dict[str, Any]:
    """
    Оновлює системні налаштування в БД та в RUNTIME_SETTINGS.
    Тільки за явної вказівки apply_to_all_generators=True синхронізує часовий пояс
    та робочий графік для всіх об'єктів та генераторів.
    Звичайне збереження налаштувань не видаляє індивідуальні графіки генераторів.
    """
    await load_system_settings(db)

    # INF-43: Валідація числових параметрів
    numeric_constraints = {
        "default_maintenance_interval_hours": {"min": 0.0, "allow_zero": False, "is_int": False},
        "low_fuel_threshold_l": {"min": 0.0, "allow_zero": True, "is_int": False},
        "max_maintenance_notifications_per_day": {"min": 1, "allow_zero": False, "is_int": True},
        "fuel_price_a95": {"min": 0.0, "allow_zero": True, "is_int": False},
        "fuel_price_a92": {"min": 0.0, "allow_zero": True, "is_int": False},
        "fuel_price_dp": {"min": 0.0, "allow_zero": True, "is_int": False},
        "login_max_attempts": {"min": 1, "allow_zero": False, "is_int": True},
        "login_lockout_seconds": {"min": 1, "allow_zero": False, "is_int": True},
        "max_continuous_run_hours": {"min": 0.0, "allow_zero": False, "is_int": False},
        "min_rest_hours_between_runs": {"min": 0.0, "allow_zero": True, "is_int": False},
        "access_token_expire_minutes": {"min": 5, "allow_zero": False, "is_int": True},
        "weather_cache_minutes": {"min": 1, "allow_zero": False, "is_int": True},
        "alerts_cache_seconds": {"min": 5, "allow_zero": False, "is_int": True},
        "ukraine_alarm_cache_seconds": {"min": 15, "allow_zero": False, "is_int": True},
        "test_run_threshold_seconds": {"min": 0, "allow_zero": True, "is_int": True},
    }
    for num_key, constraint in numeric_constraints.items():
        if num_key in updates and updates[num_key] is not None:
            raw_v = updates[num_key]
            try:
                val = int(raw_v) if constraint["is_int"] else float(raw_v)
            except (ValueError, TypeError):
                raise ValueError(f"Параметр '{num_key}' повинен бути дійсним числом, отримано: {raw_v}")
            if math.isnan(val) or math.isinf(val):
                raise ValueError(f"Параметр '{num_key}' не може бути NaN або нескінченністю")
            min_lim = constraint["min"]
            if constraint["allow_zero"] and val == 0:
                pass
            elif not constraint["allow_zero"] and val <= min_lim:
                if num_key in ("access_token_expire_minutes", "weather_cache_minutes", "alerts_cache_seconds", "ukraine_alarm_cache_seconds"):
                    if val < min_lim:
                        raise ValueError(f"Параметр '{num_key}' не може бути меншим ніж {min_lim}, отримано: {val}")
                else:
                    raise ValueError(f"Параметр '{num_key}' повинен бути більше ніж {min_lim}, отримано: {val}")
            elif val < min_lim:
                raise ValueError(f"Параметр '{num_key}' не може бути меншим ніж {min_lim}, отримано: {val}")
            updates[num_key] = val

    if apply_to_all_generators is not None:
        updates["apply_to_all_generators"] = bool(apply_to_all_generators)

    res = await db.execute(select(SystemSetting))
    existing_map = {r.key: r for r in res.scalars().all()}

    # Validate timezone if provided
    if "facility_timezone" in updates and updates["facility_timezone"]:
        tz_str = str(updates["facility_timezone"]).strip()
        try:
            ZoneInfo(tz_str)
            updates["facility_timezone"] = tz_str
        except Exception:
            raise ValueError(f"Невідомий часовий пояс: {tz_str}")

    # Validate schedule times if provided
    for time_key in ("work_schedule_start", "work_schedule_end", "email_weekly_send_time"):
        if time_key in updates and updates[time_key] is not None:
            t_val = str(updates[time_key]).strip()
            m = _TIME_RE.match(t_val)
            if not m:
                raise ValueError(f"Некоректний формат часу '{t_val}' для {time_key} (очікується ГГ:ХХ)")
            # Always normalize to HH:MM format
            updates[time_key] = f"{m.group(1)}:{m.group(2)}"

    # Validate Default Facility, Generator & Fuel Stock chain binding (Domain Integrity)
    chain_keys = {"default_facility_id", "default_generator_id", "default_fuel_stock_id"}
    if chain_keys.intersection(updates.keys()):
        target_fac_id = updates["default_facility_id"] if "default_facility_id" in updates else RUNTIME_SETTINGS.get("default_facility_id")
        target_gen_id = updates["default_generator_id"] if "default_generator_id" in updates else RUNTIME_SETTINGS.get("default_generator_id")
        target_stock_id = updates["default_fuel_stock_id"] if "default_fuel_stock_id" in updates else RUNTIME_SETTINGS.get("default_fuel_stock_id")

        if target_fac_id is not None:
            fac = await db.get(Facility, target_fac_id)
            if not fac:
                raise ValueError(f"Об'єкт за замовчуванням з ID {target_fac_id} не знайдено в системі")

            if target_gen_id is not None:
                gen = await db.get(Generator, target_gen_id)
                if not gen:
                    raise ValueError(f"Генератор за замовчуванням з ID {target_gen_id} не знайдено в системі")
                if gen.facility_id is None:
                    raise ValueError(
                        f"Генератор '{gen.name}' (ID {gen.id}) не закріплений за жодним об'єктом "
                        f"і не може бути генератором за замовчуванням для об'єкта ID {target_fac_id}"
                    )
                if int(gen.facility_id) != int(target_fac_id):
                    raise ValueError(
                        f"Генератор '{gen.name}' закріплений за об'єктом ID {gen.facility_id}, "
                        f"а не за вказаним об'єктом за замовчуванням ID {target_fac_id}"
                    )

            if target_stock_id is not None:
                stock = await db.get(FuelStock, target_stock_id)
                if not stock:
                    raise ValueError(f"Склад ПММ за замовчуванням з ID {target_stock_id} не знайдено в системі")
                if stock.facility_id is None:
                    raise ValueError(
                        f"Склад ПММ '{stock.name}' (ID {stock.id}) не закріплений за жодним об'єктом "
                        f"і не може бути складом за замовчуванням для об'єкта ID {target_fac_id}"
                    )
                if int(stock.facility_id) != int(target_fac_id):
                    raise ValueError(
                        f"Склад ПММ '{stock.name}' закріплений за об'єктом ID {stock.facility_id}, "
                        f"а не за вказаним об'єктом за замовчуванням ID {target_fac_id}"
                    )
        else:
            if target_gen_id is not None or target_stock_id is not None:
                raise ValueError("Неможливо встановити генератор або склад за замовчуванням без визначення об'єкта за замовчуванням")

    # Validate Weekly Email Report chain
    weekly_keys = {"email_weekly_facility_id", "email_weekly_generator_id"}
    if weekly_keys.intersection(updates.keys()):
        w_fac_id = updates["email_weekly_facility_id"] if "email_weekly_facility_id" in updates else RUNTIME_SETTINGS.get("email_weekly_facility_id")
        w_gen_id = updates["email_weekly_generator_id"] if "email_weekly_generator_id" in updates else RUNTIME_SETTINGS.get("email_weekly_generator_id")

        if w_fac_id is not None:
            fac = await db.get(Facility, w_fac_id)
            if not fac:
                raise ValueError(f"Об'єкт для щотижневого звіту з ID {w_fac_id} не знайдено в системі")

            if w_gen_id is not None:
                gen = await db.get(Generator, w_gen_id)
                if not gen:
                    raise ValueError(f"Генератор для щотижневого звіту з ID {w_gen_id} не знайдено в системі")
                if gen.facility_id is None:
                    raise ValueError(
                        f"Генератор для щотижневого звіту '{gen.name}' не закріплений за жодним об'єктом "
                        f"і не може бути призначений для об'єкта звіту ID {w_fac_id}"
                    )
                if int(gen.facility_id) != int(w_fac_id):
                    raise ValueError(
                        f"Генератор для щотижневого звіту '{gen.name}' закріплений за об'єктом ID {gen.facility_id}, "
                        f"а не за вказаним об'єктом звіту ID {w_fac_id}"
                    )
        else:
            if w_gen_id is not None:
                raise ValueError("Неможливо призначити генератор для щотижневого звіту без визначення об'єкта звіту")

    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

    # Collect valid updates into pending dict to guarantee atomic in-memory publish only after successful commit
    pending_updates: Dict[str, Any] = {}
    for k, val in updates.items():
        if k not in DEFAULT_SYSTEM_SETTINGS:
            continue
        pending_updates[k] = val
        stored_val = encrypt_secret(val) if (k in SECRET_SETTING_KEYS and isinstance(val, str) and val) else val
        json_str = json.dumps(stored_val, ensure_ascii=False)
        if k in existing_map:
            existing_map[k].value_json = json_str
            existing_map[k].updated_at = now
        else:
            db.add(SystemSetting(
                key=k,
                value_json=json_str,
                description=f"Системний параметр {k}",
                updated_at=now
            ))

    updated_generators_count = 0
    # INF-36: Масове застосування графіка виконується виключно за явної команди apply_to_all_generators=True
    if apply_to_all_generators is True:
        tz = pending_updates.get("facility_timezone", RUNTIME_SETTINGS.get("facility_timezone", "Europe/Kyiv"))
        w_start = pending_updates.get("work_schedule_start", RUNTIME_SETTINGS.get("work_schedule_start", "08:00"))
        w_end = pending_updates.get("work_schedule_end", RUNTIME_SETTINGS.get("work_schedule_end", "20:00"))
        maint_int = float(pending_updates.get("default_maintenance_interval_hours", RUNTIME_SETTINGS.get("default_maintenance_interval_hours", 300.0)))

        # Update all facilities timezone
        await db.execute(update(Facility).values(timezone=tz, updated_at=now))
        # Update all generators timezone
        await db.execute(update(Generator).values(timezone=tz, updated_at=now))

        # Update schedules for all generators
        gens_res = await db.execute(select(Generator))
        gens = gens_res.scalars().all()
        updated_generators_count = len(gens)
        for gen in gens:
            await db.execute(delete(GeneratorSchedule).where(GeneratorSchedule.generator_id == gen.id))
            db.add(GeneratorSchedule(
                generator_id=gen.id,
                weekday=-1,
                start_time=w_start,
                end_time=w_end,
                timezone=tz,
                is_active=True
            ))
            # Also update maintenance interval if schedule exists
            m_res = await db.execute(select(MaintenanceSchedule).where(MaintenanceSchedule.generator_id == gen.id))
            m_sched = m_res.scalars().first()
            if m_sched and maint_int > 0:
                m_sched.interval_hours = maint_int
                m_sched.next_due_hours = round(m_sched.last_performed_hours + maint_int, 1)
                if gen.status in ("STOPPED", "MAINTENANCE_REQUIRED"):
                    if m_sched.next_due_hours <= gen.current_operating_hours:
                        gen.status = "MAINTENANCE_REQUIRED"
                    else:
                        gen.status = "STOPPED"

    try:
        await db.commit()
    except Exception as db_err:
        await db.rollback()
        raise db_err

    # Atomic publish to in-memory runtime cache strictly AFTER successful commit
    RUNTIME_SETTINGS.update(pending_updates)
    res_dict = dict(RUNTIME_SETTINGS)
    res_dict["updated_generators_count"] = updated_generators_count
    return res_dict


async def refresh_internet_fuel_prices(db: AsyncSession, provider: str = "all") -> Dict[str, Any]:
    """
    Запитує актуальні ціни на пальне з офіційного сайту АЗК WOG (https://wog.ua/ua/fuels/)
    та/або АЗК OKKO (https://www.okko.ua/fuels) та зберігає їх у SystemSetting.
    Виконує неблокуючі асинхронні HTTP-запити через httpx.AsyncClient.
    Якщо запит завершується помилкою, останні дійсні ціни не перезаписуються резервними.
    provider: 'wog' | 'okko' | 'all'
    """
    now_str = datetime.datetime.now(ZoneInfo(get_runtime_timezone())).strftime("%Y-%m-%d %H:%M:%S")
    updates: Dict[str, Any] = {}
    p_norm = (provider or "all").lower().strip()

    fetch_wog = p_norm in ("wog", "all")
    fetch_okko = p_norm in ("okko", "all")

    wog_res = okko_res = None
    if fetch_wog and fetch_okko:
        wog_res, okko_res = await asyncio.gather(
            fetch_wog_fuel_prices_online(),
            fetch_okko_fuel_prices_online(),
        )
    elif fetch_wog:
        wog_res = await fetch_wog_fuel_prices_online()
    elif fetch_okko:
        okko_res = await fetch_okko_fuel_prices_online()

    if wog_res is not None:
        prices_wog, lineup_wog, source_wog, is_live_wog = wog_res
        if is_live_wog:
            updates.update({
                "internet_price_a95": prices_wog.get("А-95", DEFAULT_INTERNET_PRICES["А-95"]),
                "internet_price_a95_mustang": prices_wog.get("А-95 Mustang", DEFAULT_INTERNET_PRICES["А-95 Mustang"]),
                "internet_price_a100_mustang": prices_wog.get("А-100 Mustang", DEFAULT_INTERNET_PRICES["А-100 Mustang"]),
                "internet_price_a92": prices_wog.get("А-92", DEFAULT_INTERNET_PRICES["А-92"]),
                "internet_price_dp": prices_wog.get("ДП", DEFAULT_INTERNET_PRICES["ДП"]),
                "internet_price_dp_mustang": prices_wog.get("ДП Mustang+", DEFAULT_INTERNET_PRICES["ДП Mustang+"]),
                "internet_price_gas": prices_wog.get("ГАЗ", DEFAULT_INTERNET_PRICES["ГАЗ"]),
                "internet_price_adblue": prices_wog.get("AdBlue", DEFAULT_INTERNET_PRICES["AdBlue"]),
                "wog_lineup": lineup_wog,
                "internet_prices_updated_at": now_str,
                "internet_prices_source": source_wog,
                "internet_prices_is_live": True,
            })
        else:
            logger.warning("INF-35: Отримання цін з АЗК WOG неуспішне. Останні збережені ціни залишаються без змін.")
            # If prices were never loaded before, set default fallback
            if not RUNTIME_SETTINGS.get("internet_price_a95"):
                updates.update({
                    "internet_price_a95": DEFAULT_INTERNET_PRICES["А-95"],
                    "internet_price_a95_mustang": DEFAULT_INTERNET_PRICES["А-95 Mustang"],
                    "internet_price_a100_mustang": DEFAULT_INTERNET_PRICES["А-100 Mustang"],
                    "internet_price_a92": DEFAULT_INTERNET_PRICES["А-92"],
                    "internet_price_dp": DEFAULT_INTERNET_PRICES["ДП"],
                    "internet_price_dp_mustang": DEFAULT_INTERNET_PRICES["ДП Mustang+"],
                    "internet_price_gas": DEFAULT_INTERNET_PRICES["ГАЗ"],
                    "internet_price_adblue": DEFAULT_INTERNET_PRICES["AdBlue"],
                    "wog_lineup": list(DEFAULT_WOG_LINEUP),
                    "internet_prices_source": source_wog,
                    "internet_prices_is_live": False,
                })

    if okko_res is not None:
        prices_okko, lineup_okko, source_okko, is_live_okko = okko_res
        if is_live_okko:
            updates.update({
                "okko_price_a95": prices_okko.get("А-95", DEFAULT_OKKO_PRICES["А-95"]),
                "okko_price_a95_pulls": prices_okko.get("А-95 Pulls", DEFAULT_OKKO_PRICES["А-95 Pulls"]),
                "okko_price_a100_pulls": prices_okko.get("А-100 Pulls", DEFAULT_OKKO_PRICES["А-100 Pulls"]),
                "okko_price_a92": prices_okko.get("А-92", DEFAULT_OKKO_PRICES["А-92"]),
                "okko_price_dp": prices_okko.get("ДП", DEFAULT_OKKO_PRICES["ДП"]),
                "okko_price_dp_pulls": prices_okko.get("ДП Pulls", DEFAULT_OKKO_PRICES["ДП Pulls"]),
                "okko_price_gas": prices_okko.get("ГАЗ", DEFAULT_OKKO_PRICES["ГАЗ"]),
                "okko_price_adblue": prices_okko.get("AdBlue", DEFAULT_OKKO_PRICES["AdBlue"]),
                "okko_lineup": lineup_okko,
                "okko_prices_updated_at": now_str,
                "okko_prices_source": source_okko,
                "okko_prices_is_live": True,
            })
        else:
            logger.warning("INF-35: Отримання цін з АЗК OKKO неуспішне. Останні збережені ціни залишаються без змін.")
            if not RUNTIME_SETTINGS.get("okko_price_a95"):
                updates.update({
                    "okko_price_a95": DEFAULT_OKKO_PRICES["А-95"],
                    "okko_price_a95_pulls": DEFAULT_OKKO_PRICES["А-95 Pulls"],
                    "okko_price_a100_pulls": DEFAULT_OKKO_PRICES["А-100 Pulls"],
                    "okko_price_a92": DEFAULT_OKKO_PRICES["А-92"],
                    "okko_price_dp": DEFAULT_OKKO_PRICES["ДП"],
                    "okko_price_dp_pulls": DEFAULT_OKKO_PRICES["ДП Pulls"],
                    "okko_price_gas": DEFAULT_OKKO_PRICES["ГАЗ"],
                    "okko_price_adblue": DEFAULT_OKKO_PRICES["AdBlue"],
                    "okko_lineup": list(DEFAULT_OKKO_LINEUP),
                    "okko_prices_source": source_okko,
                    "okko_prices_is_live": False,
                })

    if updates:
        await update_system_settings(db, updates)
    return get_fuel_prices_info()


def get_fuel_prices_info() -> Dict[str, Any]:
    """
    Повертає повну інформацію про ціни на пальне:
    налаштовані вручну, ціни з мережі WOG (https://wog.ua/ua/fuels/) та OKKO (https://www.okko.ua/fuels),
    а також діючі ціни для розрахунку.
    INF-37: ГАЗ повністю відв'язано від ручної ціни А-92.
    """
    mapping_wog = [
        ("А-95", "fuel_price_a95", "internet_price_a95"),
        ("А-95 Mustang", "fuel_price_a95", "internet_price_a95_mustang"),
        ("А-100 Mustang", None, "internet_price_a100_mustang"),
        ("ДП", "fuel_price_dp", "internet_price_dp"),
        ("ДП Mustang+", "fuel_price_dp", "internet_price_dp_mustang"),
        ("ГАЗ", None, "internet_price_gas"),
        ("AdBlue", None, "internet_price_adblue"),
        ("А-92", "fuel_price_a92", "internet_price_a92"),
    ]
    fuels: Dict[str, Dict[str, Any]] = {}
    for label, conf_key, net_key in mapping_wog:
        conf_val = float(RUNTIME_SETTINGS.get(conf_key) or 0.0) if conf_key else 0.0
        net_val = float(RUNTIME_SETTINGS.get(net_key) or DEFAULT_INTERNET_PRICES.get(label, 92.90))
        if conf_val > 0 and label in ("А-95", "ДП", "А-92"):
            effective = round(conf_val, 2)
            source = "settings"
            source_name = "Встановлено в налаштуваннях"
        else:
            effective = round(net_val, 2)
            source = "internet"
            source_name = str(RUNTIME_SETTINGS.get("internet_prices_source") or "АЗК WOG (wog.ua/ua/fuels/)")

        fuels[label] = {
            "fuel_type": label,
            "effective_price": effective,
            "configured_price": round(conf_val, 2) if label in ("А-95", "ДП", "А-92") else 0.0,
            "internet_price": round(net_val, 2),
            "source": source,
            "source_name": source_name,
        }

    mapping_okko = [
        ("А-95", "fuel_price_a95", "okko_price_a95"),
        ("А-95 Pulls", "fuel_price_a95", "okko_price_a95_pulls"),
        ("ДП", "fuel_price_dp", "okko_price_dp"),
        ("ДП Pulls", "fuel_price_dp", "okko_price_dp_pulls"),
        ("А-100 Pulls", None, "okko_price_a100_pulls"),
        ("ГАЗ", None, "okko_price_gas"),
        ("AdBlue", None, "okko_price_adblue"),
        ("А-92", "fuel_price_a92", "okko_price_a92"),
    ]
    okko_fuels: Dict[str, Dict[str, Any]] = {}
    for label, conf_key, net_key in mapping_okko:
        conf_val = float(RUNTIME_SETTINGS.get(conf_key) or 0.0) if conf_key else 0.0
        net_val = float(RUNTIME_SETTINGS.get(net_key) or DEFAULT_OKKO_PRICES.get(label, 92.90))
        if conf_val > 0 and label in ("А-95", "ДП", "А-92"):
            effective = round(conf_val, 2)
            source = "settings"
            source_name = "Встановлено в налаштуваннях"
        else:
            effective = round(net_val, 2)
            source = "internet"
            source_name = str(RUNTIME_SETTINGS.get("okko_prices_source") or "АЗК OKKO (okko.ua/fuels)")

        okko_fuels[label] = {
            "fuel_type": label,
            "effective_price": effective,
            "configured_price": round(conf_val, 2) if label in ("А-95", "ДП", "А-92") else 0.0,
            "internet_price": round(net_val, 2),
            "source": source,
            "source_name": source_name,
        }

    return {
        "fuels": fuels,
        "okko_fuels": okko_fuels,
        "wog_lineup": RUNTIME_SETTINGS.get("wog_lineup") or list(DEFAULT_WOG_LINEUP),
        "okko_lineup": RUNTIME_SETTINGS.get("okko_lineup") or list(DEFAULT_OKKO_LINEUP),
        "auto_fetch_fuel_prices": bool(RUNTIME_SETTINGS.get("auto_fetch_fuel_prices", True)),
        "internet_prices_updated_at": RUNTIME_SETTINGS.get("internet_prices_updated_at") or "",
        "internet_prices_source": RUNTIME_SETTINGS.get("internet_prices_source") or "АЗК WOG (wog.ua/ua/fuels/)",
        "internet_prices_is_live": bool(RUNTIME_SETTINGS.get("internet_prices_is_live", True)),
        "okko_prices_updated_at": RUNTIME_SETTINGS.get("okko_prices_updated_at") or "",
        "okko_prices_source": RUNTIME_SETTINGS.get("okko_prices_source") or "АЗК OKKO (https://www.okko.ua/fuels)",
        "okko_prices_is_live": bool(RUNTIME_SETTINGS.get("okko_prices_is_live", True)),
    }


async def resolve_fuel_price_per_liter(
    db: AsyncSession,
    fuel_type: str,
    provider: str = "wog"
) -> Tuple[float, str]:
    """
    Визначає ціну за літр для оприбуткування палива, якщо сума чека не була вказана:
    1) Якщо в налаштуваннях задана власна ціна > 0 для базового типу палива -> використовує її.
    2) Інакше використовує актуальну ціну з обраної мережі АЗК (WOG або OKKO).
    """
    await load_system_settings(db)
    ft = (fuel_type or "А-95").strip().upper()
    prov = (provider or "wog").strip().lower()

    is_premium = "MUSTANG" in ft or "PULLS" in ft or "+" in ft
    is_okko = "okko" in prov

    if is_okko:
        if "100" in ft:
            norm_ft = "А-100 Pulls"
            conf_key = None
            net_key = "okko_price_a100_pulls"
            fallback_val = DEFAULT_OKKO_PRICES["А-100 Pulls"]
        elif "ГАЗ" in ft or "LPG" in ft or "GAS" in ft or "СПБТ" in ft:
            norm_ft = "ГАЗ"
            conf_key = None
            net_key = "okko_price_gas"
            fallback_val = DEFAULT_OKKO_PRICES["ГАЗ"]
        elif "ADBLUE" in ft:
            norm_ft = "AdBlue"
            conf_key = None
            net_key = "okko_price_adblue"
            fallback_val = DEFAULT_OKKO_PRICES["AdBlue"]
        elif "92" in ft:
            norm_ft = "А-92"
            conf_key = "fuel_price_a92"
            net_key = "okko_price_a92"
            fallback_val = DEFAULT_OKKO_PRICES["А-92"]
        elif "ДП" in ft or "ДИЗ" in ft or "DIESEL" in ft:
            if is_premium:
                norm_ft = "ДП Pulls"
                conf_key = None
                net_key = "okko_price_dp_pulls"
                fallback_val = DEFAULT_OKKO_PRICES["ДП Pulls"]
            else:
                norm_ft = "ДП"
                conf_key = "fuel_price_dp"
                net_key = "okko_price_dp"
                fallback_val = DEFAULT_OKKO_PRICES["ДП"]
        else:
            if is_premium:
                norm_ft = "А-95 Pulls"
                conf_key = None
                net_key = "okko_price_a95_pulls"
                fallback_val = DEFAULT_OKKO_PRICES["А-95 Pulls"]
            else:
                norm_ft = "А-95"
                conf_key = "fuel_price_a95"
                net_key = "okko_price_a95"
                fallback_val = DEFAULT_OKKO_PRICES["А-95"]
    else:
        # WOG or default fallback
        if "100" in ft:
            norm_ft = "А-100 Mustang"
            conf_key = None
            net_key = "internet_price_a100_mustang"
            fallback_val = DEFAULT_INTERNET_PRICES["А-100 Mustang"]
        elif "ГАЗ" in ft or "LPG" in ft or "GAS" in ft:
            norm_ft = "ГАЗ"
            conf_key = None
            net_key = "internet_price_gas"
            fallback_val = DEFAULT_INTERNET_PRICES["ГАЗ"]
        elif "ADBLUE" in ft:
            norm_ft = "AdBlue"
            conf_key = None
            net_key = "internet_price_adblue"
            fallback_val = DEFAULT_INTERNET_PRICES["AdBlue"]
        elif "92" in ft:
            norm_ft = "А-92"
            conf_key = "fuel_price_a92"
            net_key = "internet_price_a92"
            fallback_val = DEFAULT_INTERNET_PRICES["А-92"]
        elif "ДП" in ft or "ДИЗ" in ft or "DIESEL" in ft:
            if is_premium:
                norm_ft = "ДП Mustang+"
                conf_key = None
                net_key = "internet_price_dp_mustang"
                fallback_val = DEFAULT_INTERNET_PRICES["ДП Mustang+"]
            else:
                norm_ft = "ДП"
                conf_key = "fuel_price_dp"
                net_key = "internet_price_dp"
                fallback_val = DEFAULT_INTERNET_PRICES["ДП"]
        else:
            if is_premium:
                norm_ft = "А-95 Mustang"
                conf_key = None
                net_key = "internet_price_a95_mustang"
                fallback_val = DEFAULT_INTERNET_PRICES["А-95 Mustang"]
            else:
                norm_ft = "А-95"
                conf_key = "fuel_price_a95"
                net_key = "internet_price_a95"
                fallback_val = DEFAULT_INTERNET_PRICES["А-95"]

    if conf_key:
        conf_price = float(RUNTIME_SETTINGS.get(conf_key) or 0.0)
        if conf_price > 0:
            return round(conf_price, 2), "system_settings"

    # Auto-fetch if never updated or older than TTL (3h)
    if RUNTIME_SETTINGS.get("auto_fetch_fuel_prices", True):
        upd_key = "okko_prices_updated_at" if is_okko else "internet_prices_updated_at"
        if is_fuel_prices_stale(RUNTIME_SETTINGS.get(upd_key)):
            try:
                await refresh_internet_fuel_prices(db, provider="okko" if is_okko else "wog")
            except Exception:
                pass

    net_price = float(RUNTIME_SETTINGS.get(net_key) or fallback_val)
    if net_price <= 0:
        net_price = fallback_val

    source_tag = "internet_okko" if is_okko else "internet"
    return round(net_price, 2), source_tag


async def perform_system_reset(
    db: AsyncSession,
    mode: str,
    user_id: int,
    facility_id: Optional[int] = None,
    ip_address: Optional[str] = None
) -> Dict[str, Any]:
    """
    Виконує очищення експлуатаційних даних, скидання налаштувань або повне заводське скидання БД.
    Доступні режими (`mode`):
      - `facility_clean`: очищення журналів/звітів та обнулення лічильників обраного об'єкта (`facility_id`).
      - `reports_clean`: очищення всіх журналів та звітів по всій системі зі збереженням об'єктів, генераторів і користувачів.
      - `settings_reset`: скидання системних налаштувань до стандартних заводських параметрів.
      - `factory_reset`: повне очищення БД до заводського стану (перед продажем або передачею в експлуатацію).
    """
    from backend.app.services.audit_service import log_audit

    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

    if mode == "facility_clean":
        if not facility_id:
            raise ValueError("Для режиму 'facility_clean' необхідно вказати facility_id")

        gens_res = await db.execute(select(Generator).where(Generator.facility_id == facility_id))
        gens = gens_res.scalars().all()
        gen_ids = [g.id for g in gens]

        stocks_res = await db.execute(select(FuelStock).where(FuelStock.facility_id == facility_id))
        stocks = stocks_res.scalars().all()
        stock_ids = [s.id for s in stocks]

        if gen_ids:
            await db.execute(delete(GeneratorRun).where(GeneratorRun.generator_id.in_(gen_ids)))
            await db.execute(delete(MaintenanceRecord).where(MaintenanceRecord.generator_id.in_(gen_ids)))
            await db.execute(delete(Fault).where(Fault.generator_id.in_(gen_ids)))
            await db.execute(delete(FuelTransfer).where(FuelTransfer.generator_id.in_(gen_ids)))

            for g in gens:
                g.current_operating_hours = 0.0
                g.fuel_tank_level_l = 0.0
                g.status = "STOPPED" if getattr(g, "is_active", True) else "ARCHIVED"
                g.updated_at = now

            m_res = await db.execute(select(MaintenanceSchedule).where(MaintenanceSchedule.generator_id.in_(gen_ids)))
            for ms in m_res.scalars().all():
                ms.last_performed_hours = 0.0
                ms.next_due_hours = ms.interval_hours

        await db.execute(delete(CanisterTransaction).where(CanisterTransaction.facility_id == facility_id))
        await db.execute(delete(FuelMeasurement).where(FuelMeasurement.facility_id == facility_id))
        pools_res = await db.execute(select(CanisterPool).where(CanisterPool.facility_id == facility_id))
        for cp in pools_res.scalars().all():
            cp.full_count = 0
            cp.away_refill_count = 0
            cp.empty_count = int(cp.total_count)
            cp.reserve_liters = 0.0
            cp.updated_at = now
        await db.execute(delete(FuelTransfer).where(FuelTransfer.facility_id == facility_id))
        await db.execute(delete(FuelReceipt).where(FuelReceipt.facility_id == facility_id))
        if stock_ids:
            await db.execute(delete(FuelReceipt).where(FuelReceipt.stock_id.in_(stock_ids)))
            for s in stocks:
                s.current_balance_l = 0.0
                s.updated_at = now

        await log_audit(
            db=db,
            action="SYSTEM_FACILITY_CLEAN",
            entity_type="Facility",
            entity_id=str(facility_id),
            user_id=user_id,
            details={"mode": mode, "facility_id": facility_id, "generators_reset": len(gen_ids)},
            ip_address=ip_address
        )
        await db.commit()
        return {"status": "ok", "mode": mode, "message": f"Журнали та лічильники об'єкта #{facility_id} успішно очищено для чистих звітів."}

    elif mode == "reports_clean":
        await db.execute(delete(CanisterTransaction))
        await db.execute(delete(FuelMeasurement))
        await db.execute(delete(GeneratorRun))
        await db.execute(delete(FuelTransfer))
        await db.execute(delete(FuelReceipt))
        await db.execute(delete(MaintenanceRecord))
        await db.execute(delete(Fault))
        await db.execute(delete(SystemAdjustment))
        await db.execute(delete(AuditLog))
        await db.execute(delete(IdempotencyRecord))

        await db.execute(
            update(Generator)
            .where(Generator.is_active == True)  # noqa: E712
            .values(
                current_operating_hours=0.0,
                fuel_tank_level_l=0.0,
                status="STOPPED",
                updated_at=now
            )
        )
        await db.execute(
            update(Generator)
            .where(Generator.is_active == False)  # noqa: E712
            .values(
                current_operating_hours=0.0,
                fuel_tank_level_l=0.0,
                status="ARCHIVED",
                updated_at=now
            )
        )
        await db.execute(update(FuelStock).values(
            current_balance_l=0.0,
            updated_at=now
        ))
        pools_all = (await db.execute(select(CanisterPool))).scalars().all()
        for cp in pools_all:
            cp.full_count = 0
            cp.away_refill_count = 0
            cp.empty_count = int(cp.total_count)
            cp.reserve_liters = 0.0
            cp.updated_at = now
        m_res = await db.execute(select(MaintenanceSchedule))
        for ms in m_res.scalars().all():
            ms.last_performed_hours = 0.0
            ms.next_due_hours = ms.interval_hours

        await log_audit(
            db=db,
            action="SYSTEM_REPORTS_CLEAN",
            entity_type="System",
            entity_id="all",
            user_id=user_id,
            details={"mode": mode, "description": "Повне очищення експлуатаційних журналів і лічильників для чистих звітів"},
            ip_address=ip_address
        )
        await db.commit()
        return {"status": "ok", "mode": mode, "message": "Усі експлуатаційні журнали, історія та лічильники очищено. Звіти чисті."}

    elif mode == "settings_reset":
        # INF-39: Атомарне скидання налаштувань в єдиній транзакції
        try:
            await db.execute(delete(SystemSetting))
            for k, default_val in DEFAULT_SYSTEM_SETTINGS.items():
                db.add(SystemSetting(
                    key=k,
                    value_json=json.dumps(default_val, ensure_ascii=False),
                    description=f"Системний параметр {k}"
                ))
            await log_audit(
                db=db,
                action="SYSTEM_SETTINGS_RESET",
                entity_type="SystemSetting",
                entity_id="all",
                user_id=user_id,
                details={"mode": mode},
                ip_address=ip_address
            )
            await db.commit()
            # Оновлюємо RUNTIME_SETTINGS виключно після успішного коміту
            RUNTIME_SETTINGS.clear()
            RUNTIME_SETTINGS.update(DEFAULT_SYSTEM_SETTINGS)
            return {"status": "ok", "mode": mode, "message": "Системні налаштування скинуто до заводських значень."}
        except Exception as e:
            await db.rollback()
            logger.error("INF-39: Помилка скидання налаштувань settings_reset: %s", e)
            raise e

    elif mode == "factory_reset":
        # Complete wipe of operational & structural data except superadmin
        await db.execute(delete(GeneratorRun))
        await db.execute(delete(FuelTransfer))
        await db.execute(delete(FuelReceipt))
        await db.execute(delete(MaintenanceRecord))
        await db.execute(delete(MaintenanceSchedule))
        await db.execute(delete(Fault))
        await db.execute(delete(GeneratorSchedule))
        await db.execute(delete(SystemAdjustment))
        await db.execute(delete(AuditLog))
        await db.execute(delete(CanisterTransaction))
        await db.execute(delete(FuelMeasurement))
        await db.execute(delete(CanisterPool))
        await db.execute(delete(Generator))
        await db.execute(delete(FuelStock))
        await db.execute(delete(SystemSetting))
        await db.execute(delete(IdempotencyRecord))
        await db.execute(delete(PushSubscription))
        await db.execute(delete(NotificationLog))
        await db.execute(delete(PasswordResetToken))
        await db.execute(delete(AuthAttempt))
        await db.execute(delete(RevokedToken))

        # Remove non-superadmin users (with eager-loaded roles and avatar cleanup)
        non_admins_res = await db.execute(
            select(User).options(selectinload(User.roles)).where(User.is_superadmin == False)
        )
        avatars_to_delete = []
        for u in non_admins_res.scalars().all():
            if getattr(u, "avatar_path", None):
                avatars_to_delete.append(u.avatar_path)
            u.roles.clear()
            await db.delete(u)

        # Unbind remaining superadmins from non-root/deleted facilities
        await db.execute(
            update(User).where(User.is_superadmin == True).values(facility_id=None)
        )
        await db.flush()

        # Keep or recreate Facility #1
        facs_res = await db.execute(select(Facility))
        for f in facs_res.scalars().all():
            if f.id != 1:
                await db.delete(f)
        await db.flush()

        fac1 = await db.get(Facility, 1)
        if not fac1:
            fac1 = Facility(
                id=1,
                name="Основний об'єкт",
                address="вул. Центральна, 1",
                description="Головна виробничо-офісна локація",
                timezone="Europe/Kyiv",
                created_at=now,
                updated_at=now
            )
            db.add(fac1)
        else:
            fac1.name = "Основний об'єкт"
            fac1.address = "вул. Центральна, 1"
            fac1.description = "Головна виробничо-офісна локація"
            fac1.timezone = "Europe/Kyiv"
            fac1.updated_at = now
        await db.flush()

        # Recreate default FuelStock & default unconfigured Generator
        db.add(FuelStock(
            facility_id=1,
            name="Основний склад ПММ",
            fuel_type="А-95",
            current_balance_l=0.0,
            updated_at=now
        ))
        factory_gen = Generator(
            facility_id=1,
            name="Бензиновий генератор 5кВт",
            model="PG-6500",
            manufacturer="PowerGen",
            serial_number="GEN-2026-001",
            rated_power_kw=5.0,
            tank_capacity_l=25.0,
            fuel_type="А-95",
            nominal_consumption_l_per_h=2.2,
            current_operating_hours=0.0,
            fuel_tank_level_l=0.0,
            status="STOPPED",
            is_configured=False,  # INF-38: Потребує первинного налаштування майстром перед експлуатацією
            timezone="Europe/Kyiv",
            created_at=now,
            updated_at=now
        )
        db.add(factory_gen)
        await db.flush()

        db.add(GeneratorSchedule(
            generator_id=factory_gen.id,
            weekday=-1,
            start_time="08:00",
            end_time="20:00",
            timezone="Europe/Kyiv",
            is_active=True
        ))
        db.add(MaintenanceSchedule(
            generator_id=factory_gen.id,
            interval_hours=300.0,
            last_performed_hours=0.0,
            next_due_hours=300.0,
            is_active=True
        ))
        await db.flush()

        RUNTIME_SETTINGS.clear()
        RUNTIME_SETTINGS.update(DEFAULT_SYSTEM_SETTINGS)
        await load_system_settings(db)

        await log_audit(
            db=db,
            action="SYSTEM_FACTORY_RESET",
            entity_type="System",
            entity_id="factory",
            user_id=user_id,
            details={"mode": mode, "description": "Повне заводське скидання бази даних (чиста система)"},
            ip_address=ip_address
        )
        await db.commit()
        for av_path in avatars_to_delete:
            delete_avatar_file(av_path)
        return {"status": "ok", "mode": mode, "message": "Виконано повне заводське скидання БД. Система повністю чиста і готова до роботи або передачі замовнику."}

    else:
        raise ValueError(f"Невідомий режим очищення: {mode}")


async def run_fuel_prices_refresh_loop(interval_seconds: int = FUEL_PRICES_TTL_SECONDS) -> None:
    """
    Фоновий планувальник автоматичного оновлення цін на пальне з офіційних табло WOG та OKKO.
    Запускається через 45с після старту сервера (якщо кеш застарілий) і далі кожні `interval_seconds`.
    """
    from backend.app.database import AsyncSessionLocal

    initial_wait = True
    consecutive_failures = 0
    while True:
        try:
            await asyncio.sleep(45 if initial_wait else interval_seconds)
            initial_wait = False
            async with AsyncSessionLocal() as session:
                await load_system_settings(session)
                if not get_runtime_setting("auto_fetch_fuel_prices", True):
                    continue
                wog_stale = is_fuel_prices_stale(get_runtime_setting("internet_prices_updated_at"))
                okko_stale = is_fuel_prices_stale(get_runtime_setting("okko_prices_updated_at"))
                if wog_stale and okko_stale:
                    await refresh_internet_fuel_prices(session, provider="all")
                elif wog_stale:
                    await refresh_internet_fuel_prices(session, provider="wog")
                elif okko_stale:
                    await refresh_internet_fuel_prices(session, provider="okko")
            consecutive_failures = 0
        except asyncio.CancelledError:
            break
        except Exception as e:
            consecutive_failures += 1
            if consecutive_failures >= 3:
                logger.error(
                    "Persistent fuel prices refresh failure (#%d): %s",
                    consecutive_failures,
                    e,
                    exc_info=True,
                    extra={"component": "fuel_prices_refresh", "operation": "refresh"},
                )
            else:
                logger.warning(
                    "Transient fuel prices background refresh error (#%d): %s",
                    consecutive_failures,
                    e,
                    exc_info=True,
                    extra={"component": "fuel_prices_refresh", "operation": "refresh"},
                )


