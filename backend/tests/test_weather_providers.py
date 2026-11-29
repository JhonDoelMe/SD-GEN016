import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

import backend.app.services.weather_service as ws


def test_resolve_provider_order():
    assert ws._resolve_provider_order("auto", has_owm_key=False) == ["open_meteo", "met_no"]
    assert ws._resolve_provider_order("auto", has_owm_key=True) == ["openweather", "open_meteo", "met_no"]
    assert ws._resolve_provider_order("open_meteo", has_owm_key=False) == ["open_meteo", "met_no"]
    assert ws._resolve_provider_order("met_no", has_owm_key=True) == ["met_no", "open_meteo", "openweather"]
    assert ws._resolve_provider_order("openweather", has_owm_key=False) == ["open_meteo", "met_no"]


def test_detect_weather_discrepancies():
    primary_clear = {
        "provider": "open_meteo",
        "provider_label": "Open-Meteo",
        "temp_c": 1.0,
        "wind_speed_mps": 3.0,
        "description": "Ясно",
        "condition_group": "clear",
    }
    sec_snow = {
        "provider": "met_no",
        "provider_label": "Yr.no (Met.no)",
        "temp_c": -0.5,
        "wind_speed_mps": 4.0,
        "description": "Сніг",
        "condition_group": "snow",
    }
    notices = ws.detect_weather_discrepancies(primary_clear, [sec_snow])
    assert len(notices) == 1
    assert "Yr.no (Met.no)" in notices[0]
    assert "Сніг" in notices[0]

    # Agreeing providers -> zero discrepancy notices
    sec_agree = {
        "provider": "met_no",
        "provider_label": "Yr.no (Met.no)",
        "temp_c": 2.0,
        "wind_speed_mps": 3.5,
        "description": "Мінлива хмарність",
        "condition_group": "cloudy",
    }
    assert ws.detect_weather_discrepancies(primary_clear, [sec_agree]) == []

    # Large temperature gap (>= 4°C)
    sec_cold = {
        "provider": "met_no",
        "provider_label": "Yr.no (Met.no)",
        "temp_c": -4.0,
        "wind_speed_mps": 3.0,
        "description": "Хмарно",
        "condition_group": "cloudy",
    }
    temp_notices = ws.detect_weather_discrepancies(primary_clear, [sec_cold])
    assert len(temp_notices) == 1
    assert "-4.0°C" in temp_notices[0]

    # Strong wind mismatch
    sec_windy = {
        "provider": "met_no",
        "provider_label": "Yr.no (Met.no)",
        "temp_c": 1.5,
        "wind_speed_mps": 14.2,
        "description": "Хмарно",
        "condition_group": "cloudy",
    }
    wind_notices = ws.detect_weather_discrepancies(primary_clear, [sec_windy])
    assert len(wind_notices) == 1
    assert "14.2 м/с" in wind_notices[0]


@pytest.mark.asyncio
async def test_facility_weather_zero_key_crosscheck_and_fallback(
    db_session: AsyncSession,
    monkeypatch,
):
    ws.clear_weather_cache()
    monkeypatch.setattr(ws, "get_effective_str_setting", lambda k, env, default="": "auto" if k == "weather_provider" else "")

    async def fake_open_meteo(city, lat_lon=None):
        return {
            "provider": "open_meteo",
            "provider_label": "Open-Meteo",
            "temp_c": 2.0,
            "feels_like_c": 0.5,
            "humidity_percent": 65,
            "wind_speed_mps": 3.2,
            "pressure_mmhg": 755,
            "description": "Ясно",
            "icon_code": "01d",
            "icon_emoji": "☀️",
            "condition_group": "clear",
            "is_rain": False,
            "forecast": [{"date": "2026-11-29", "day_label": "Сьогодні", "temp_min": 0, "temp_max": 3, "temp_min_formatted": "0°", "temp_max_formatted": "+3°", "icon_code": "01d", "icon_emoji": "☀️", "description": "Ясно", "pop_percent": 0}],
            "lat_lon": (48.6358, 35.2595),
        }

    async def fake_met_no(city, lat_lon=None):
        return {
            "provider": "met_no",
            "provider_label": "Yr.no (Met.no)",
            "temp_c": -1.0,
            "feels_like_c": -4.0,
            "humidity_percent": 82,
            "wind_speed_mps": 5.0,
            "pressure_mmhg": 753,
            "description": "Сніг",
            "icon_code": "13d",
            "icon_emoji": "❄️",
            "condition_group": "snow",
            "is_rain": False,
            "forecast": [{"date": "2026-11-29", "day_label": "Сьогодні", "temp_min": -2, "temp_max": 0, "temp_min_formatted": "-2°", "temp_max_formatted": "0°", "icon_code": "13d", "icon_emoji": "❄️", "description": "Сніг", "pop_percent": 80}],
            "lat_lon": (48.6358, 35.2595),
        }

    async def fake_warnings(force=False):
        return []

    monkeypatch.setattr(ws, "fetch_open_meteo_weather", fake_open_meteo)
    monkeypatch.setattr(ws, "fetch_met_no_weather", fake_met_no)
    monkeypatch.setattr(ws, "fetch_meteoalarm_ukraine_warnings", fake_warnings)

    res = await ws.get_facility_weather(db_session, facility_id=1, force=True)
    assert res["is_available"] is True
    assert res["provider"] == "open_meteo"
    assert res["is_fallback"] is False
    assert len(res["secondary_sources"]) == 1
    assert res["secondary_sources"][0]["provider"] == "met_no"
    assert len(res["discrepancy_notices"]) == 1
    assert "Сніг" in res["discrepancy_notices"][0]

    # Fallback: if Open-Meteo fails, Yr.no takes over cleanly
    async def broken_open_meteo(city, lat_lon=None):
        return None

    monkeypatch.setattr(ws, "fetch_open_meteo_weather", broken_open_meteo)
    res_fb = await ws.get_facility_weather(db_session, facility_id=1, force=True)
    assert res_fb["is_available"] is True
    assert res_fb["provider"] == "met_no"
    assert res_fb["is_fallback"] is True
    assert res_fb["description"] == "Сніг"


@pytest.mark.asyncio
async def test_server_config_weather_provider_roundtrip(
    client: AsyncClient,
    superadmin_auth: dict,
):
    res = await client.put(
        "/api/v1/system/server-config",
        json={"weather_provider": "met_no"},
        headers=superadmin_auth,
    )
    assert res.status_code == 200
    assert res.json()["config"]["weather_provider"] == "met_no"

    res_back = await client.put(
        "/api/v1/system/server-config",
        json={"weather_provider": "auto"},
        headers=superadmin_auth,
    )
    assert res_back.status_code == 200
    assert res_back.json()["config"]["weather_provider"] == "auto"
