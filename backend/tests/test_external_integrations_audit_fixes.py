import time
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

import backend.app.services.alert_service as als
import backend.app.services.yasno_service as ys


@pytest.mark.asyncio
async def test_k1_yasno_rejects_previous_day_cache_on_backoff_and_error():
    ys._YASNO_SCHEDULE_CACHE.clear()
    ys._YASNO_FETCH_BACKOFF.clear()
    yesterday_payload = {"1.1": {"today": {"date": "2020-01-01T00:00:00+02:00", "slots": []}}}
    ys._YASNO_SCHEDULE_CACHE[(3, 301)] = (time.time() - 3600, yesterday_payload)
    ys._YASNO_FETCH_BACKOFF[(3, 301)] = {"consecutive_errors": 2, "backoff_until": time.time() + 300}

    assert await ys.fetch_raw_yasno_schedule(region_id=3, dso_id=301) is None

    ys._YASNO_FETCH_BACKOFF.clear()
    mock_client = AsyncMock()
    mock_client.get.return_value = MagicMock(status_code=500)
    with patch("httpx.AsyncClient") as ac:
        ac.return_value.__aenter__.return_value = mock_client
        assert await ys.fetch_raw_yasno_schedule(region_id=3, dso_id=301) is None


@pytest.mark.asyncio
async def test_k2_k3_alerts_reject_stale_cache_and_backoff_on_429():
    # Alerts.in.ua stale cache (> MAX_STALE_ALERT_SECONDS) -> None on timeout
    als._GLOBAL_ALERTS_IN_UA_CACHE["fetched_at"] = time.time() - (als.MAX_STALE_ALERT_SECONDS + 60)
    als._GLOBAL_ALERTS_IN_UA_CACHE["alerts"] = []
    als._GLOBAL_ALERTS_IN_UA_CACHE["backoff_until"] = 0.0

    prov = als.AlertsInUaProvider("fake-token")
    mock_client = AsyncMock()
    mock_client.get.side_effect = httpx.ConnectTimeout("timeout")
    with patch("httpx.AsyncClient") as ac:
        ac.return_value.__aenter__.return_value = mock_client
        assert await prov.fetch_alert("Дніпропетровська область", "Самар") is None

    # Alerts.in.ua HTTP 429 sets backoff_until honoring Retry-After
    mock_429 = MagicMock(status_code=429, headers={"retry-after": "90"})
    mock_client2 = AsyncMock()
    mock_client2.get.return_value = mock_429
    before = time.time()
    with patch("httpx.AsyncClient") as ac2:
        ac2.return_value.__aenter__.return_value = mock_client2
        assert await prov.fetch_alert("Дніпропетровська область", "Самар") is None
    assert als._GLOBAL_ALERTS_IN_UA_CACHE["backoff_until"] >= before + 85

    # UkraineAlarm stale cache -> None on timeout
    als._GLOBAL_UKRAINE_ALARM_CACHE["fetched_at"] = time.time() - (als.MAX_STALE_ALERT_SECONDS + 60)
    als._GLOBAL_UKRAINE_ALARM_CACHE["data"] = []
    als._GLOBAL_UKRAINE_ALARM_CACHE["blocked_until"] = 0.0
    ua_prov = als.UkraineAlarmProvider("fake-ua-key")
    with patch("httpx.AsyncClient") as ac3:
        ac3.return_value.__aenter__.return_value = mock_client
        assert await ua_prov.fetch_alert("Дніпропетровська область", "Самар") is None


@pytest.mark.asyncio
async def test_ukrainealarm_502_warm_cache_cooldown_and_info_log(caplog):
    import logging

    als._GLOBAL_UKRAINE_ALARM_CACHE["fetched_at"] = time.time() - 90.0
    als._GLOBAL_UKRAINE_ALARM_CACHE["data"] = []
    als._GLOBAL_UKRAINE_ALARM_CACHE["blocked_until"] = 0.0

    ua_prov = als.UkraineAlarmProvider("fake-ua-key")
    mock_client = AsyncMock()
    mock_client.get.return_value = MagicMock(status_code=502)
    before = time.time()
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="sd_gen016.alerts"):
        with patch("httpx.AsyncClient") as ac:
            ac.return_value.__aenter__.return_value = mock_client
            res = await ua_prov.fetch_alert("Дніпропетровська область", "Самар")

    assert res is not None
    assert als._GLOBAL_UKRAINE_ALARM_CACHE["blocked_until"] >= before + 25
    assert any(r.levelno == logging.INFO and "502" in r.message for r in caplog.records)
    assert not any(r.levelno >= logging.WARNING for r in caplog.records)

    # Without warm cache, 502 still logs WARNING and returns None
    als._GLOBAL_UKRAINE_ALARM_CACHE["fetched_at"] = 0.0
    als._GLOBAL_UKRAINE_ALARM_CACHE["blocked_until"] = 0.0
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="sd_gen016.alerts"):
        with patch("httpx.AsyncClient") as ac2:
            ac2.return_value.__aenter__.return_value = mock_client
            res_cold = await ua_prov.fetch_alert("Дніпропетровська область", "Самар")

    assert res_cold is None
    assert any(r.levelno == logging.WARNING and "502" in r.message for r in caplog.records)
