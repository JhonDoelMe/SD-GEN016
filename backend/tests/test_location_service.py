"""Tests for opt-in coarse geolocation, district/region diffing, and per-user alert routing."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.models.user import User
from backend.app.services import alert_service
from backend.app.services.location_service import (
    haversine_km,
    is_significant_location_change,
    round_coords,
)


def test_round_coords_privacy_grid():
    assert round_coords(50.450123, 30.523456) == (50.45, 30.52)


def test_same_district_40km_apart_is_not_significant():
    assert (
        is_significant_location_change(
            current_region="Вінницька область",
            current_district="Вінницький район",
            current_city="Вінниця",
            new_region="Вінницька область",
            new_district="Вінницький район",
            new_city="Калинівка",
            distance_km=40.0,
        )
        is False
    )


def test_different_region_or_district_triggers_prompt():
    assert (
        is_significant_location_change(
            current_region="Вінницька область",
            current_district="Вінницький район",
            current_city="Вінниця",
            new_region="м. Київ",
            new_district="Київ",
            new_city="Київ",
            distance_km=200.0,
        )
        is True
    )
    # Border hysteresis: < 15 km suppresses prompt even if districts differ
    assert (
        is_significant_location_change(
            current_region="Дніпропетровська область",
            current_district="Дніпровський район",
            current_city="Дніпро",
            new_region="Дніпропетровська область",
            new_district="Новомосковський район",
            new_city="Самар",
            distance_km=8.0,
        )
        is False
    )


def test_kyiv_city_vs_kyiv_oblast():
    assert (
        is_significant_location_change(
            current_region="Київська область",
            current_district="Бучанський район",
            current_city="Ірпінь",
            new_region="м. Київ",
            new_district="Київ",
            new_city="Київ",
            distance_km=25.0,
        )
        is True
    )


def test_haversine_distance_sanity():
    dist = haversine_km(49.2331, 28.4682, 50.4501, 30.5234)  # Vinnytsia -> Kyiv
    assert 195 < dist < 215


@pytest.mark.asyncio
async def test_put_alert_location_persists_and_clears(client, superadmin_auth):
    # Set confirmed location
    r1 = await client.put(
        "/api/v1/auth/me/alert-location",
        json={"region": "м. Київ", "district": "Київ", "city": "Київ"},
        headers=superadmin_auth,
    )
    assert r1.status_code == 200
    body1 = r1.json()
    assert body1["alert_city"] == "Київ"
    assert body1["alert_region"] == "м. Київ"
    assert body1["alert_district"] == "Київ"

    # Reset back to facility
    r2 = await client.put(
        "/api/v1/auth/me/alert-location",
        json={"region": None, "district": None, "city": None},
        headers=superadmin_auth,
    )
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["alert_city"] is None
    assert body2["alert_region"] is None
    assert body2["alert_district"] is None


@pytest.mark.asyncio
async def test_resolve_location_endpoint_returns_admin_area(client, superadmin_auth):
    fake_geo = {
        "city": "Київ",
        "district": "Київ",
        "region": "м. Київ",
        "country_code": "ua",
        "is_ukraine": True,
        "country": "Україна",
    }
    with patch("backend.app.api.v1.location.reverse_geocode", new=AsyncMock(return_value=fake_geo)):
        res = await client.get("/api/v1/location/resolve?lat=50.4501&lon=30.5234", headers=superadmin_auth)
    assert res.status_code == 200
    assert res.json()["city"] == "Київ"
    assert res.json()["is_ukraine"] is True


@pytest.mark.asyncio
async def test_user_override_alert_transition_sends_push(db_session):
    u = User(
        login="geo_override_user",
        full_name="Geo User",
        password_hash="x",
        is_active=True,
        alert_region="м. Київ",
        alert_city="Київ",
    )
    db_session.add(u)
    await db_session.flush()

    orig = dict(alert_service._USER_OVERRIDE_ALERT_HISTORY)
    try:
        alert_service._USER_OVERRIDE_ALERT_HISTORY.clear()
        with (
            patch(
                "backend.app.services.location_service.get_alert_for_location",
                new=AsyncMock(
                    side_effect=[
                        {"level": "green", "threat_title": "Відбій", "threat_icon": "🟢"},
                        {"level": "red", "threat_title": "Ракетна небезпека", "threat_icon": "🚨"},
                    ]
                ),
            ),
            patch(
                "backend.app.services.notification_service.send_push_notification",
                new=AsyncMock(return_value={"sent": 1, "failed": 0}),
            ) as mock_push,
        ):
            # 1st poll seeds baseline (green) -> no alert sent
            await alert_service.check_user_location_override_alerts(db_session)
            assert mock_push.call_count == 0

            # 2nd poll transitions green -> red -> alert sent ONLY to matching user IDs
            await alert_service.check_user_location_override_alerts(db_session)
            assert mock_push.call_count == 1
            kwargs = mock_push.call_args.kwargs
            assert kwargs["event_type"] == "AIR_ALERT_START"
            assert u.id in kwargs["target_user_ids"]
    finally:
        alert_service._USER_OVERRIDE_ALERT_HISTORY.clear()
        alert_service._USER_OVERRIDE_ALERT_HISTORY.update(orig)


@pytest.mark.asyncio
async def test_reverse_geocode_parses_nominatim_and_sends_valid_user_agent():
    from backend.app.services import location_service

    orig_cache = dict(location_service._GEOCODE_CACHE)
    try:
        location_service._GEOCODE_CACHE.clear()
        mock_res = MagicMock()
        mock_res.status_code = 200
        mock_res.json.return_value = {
            "address": {
                "city": "Самар",
                "county": "Самарівський район",
                "state": "Дніпропетровська область",
                "country_code": "ua",
                "country": "Україна",
            }
        }
        mock_client = AsyncMock()
        mock_client.get.return_value = mock_res
        mock_client.__aenter__.return_value = mock_client
        mock_client.__aexit__.return_value = False

        with patch.object(location_service.httpx, "AsyncClient", return_value=mock_client):
            info = await location_service.reverse_geocode(48.6512, 35.2619)

        assert info is not None
        assert info["city"] == "Самар"
        assert info["district"] == "Самарівський район"
        assert info["region"] == "Дніпропетровська область"
        assert info["is_ukraine"] is True
        sent_headers = mock_client.get.call_args.kwargs["headers"]
        assert "SD-GEN016" in sent_headers["User-Agent"]
    finally:
        location_service._GEOCODE_CACHE.clear()
        location_service._GEOCODE_CACHE.update(orig_cache)
