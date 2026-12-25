"""Regression guards for Web HttpOnly cookie auth and alerts.in.ua 5xx backoff."""
import logging
import re
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.services import alert_service

REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_JS_DIR = REPO_ROOT / "frontend" / "js"


def test_no_unconditional_bearer_or_blocking_token_guard_in_frontend():
    """Web browsers authenticate via HttpOnly cookie (`token === null`).

    Prevent regressions like v6.8.0 where `if (!token)` or unconditional
    `Authorization: Bearer ${token}` silently broke web features.
    """
    allowed_blocking_guards = {
        "auth-nav.js": {"if (isNative && !token) {"},
        "notifications.js": {"if (!token || !currentUser || localStorage.getItem(FCM_OPT_OUT_KEY) === '1') {"},
    }
    blocking_pattern = re.compile(r"if\s*\(\s*!\s*token\b|!\s*token\s*\|\|")
    unconditional_bearer = re.compile(r"['\"]Authorization['\"]\s*:\s*`Bearer\s+\$\{")

    violations = []
    for js_file in sorted(FRONTEND_JS_DIR.glob("*.js")):
        name = js_file.name
        for lineno, line in enumerate(js_file.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith("//"):
                continue
            if blocking_pattern.search(stripped):
                if stripped not in allowed_blocking_guards.get(name, set()):
                    violations.append(f"{name}:{lineno}: blocking token guard -> {stripped}")
            if unconditional_bearer.search(stripped):
                # Allow ternary `token ? { Authorization: ... } : ...`
                if "?" not in stripped:
                    violations.append(f"{name}:{lineno}: unconditional Bearer header -> {stripped}")

    assert not violations, "Found Web Cookie Auth regressions:\n" + "\n".join(violations)


@pytest.mark.asyncio
async def test_alerts_in_ua_502_fresh_cache_logs_info_and_sets_backoff(caplog):
    provider = alert_service.AlertsInUaProvider("test-token")
    orig_cache = dict(alert_service._GLOBAL_ALERTS_IN_UA_CACHE)
    try:
        alert_service._GLOBAL_ALERTS_IN_UA_CACHE.clear()
        alert_service._GLOBAL_ALERTS_IN_UA_CACHE.update({
            "alerts": [],
            "fetched_at": time.time() - 60,
            "last_modified": None,
            "consecutive_errors": 0,
            "backoff_until": 0.0,
        })

        mock_res = MagicMock()
        mock_res.status_code = 502
        mock_client = AsyncMock()
        mock_client.get.return_value = mock_res
        mock_client.__aenter__.return_value = mock_client
        mock_client.__aexit__.return_value = False

        with (
            patch.object(alert_service.httpx, "AsyncClient", return_value=mock_client),
            patch.object(alert_service, "get_effective_int_setting", return_value=10),
            caplog.at_level(logging.INFO, logger=alert_service.logger.name),
        ):
            await provider.fetch_alert("Київська область", "Київ")
            # Second immediate call must respect backoff and skip HTTP request
            await provider.fetch_alert("Київська область", "Київ")

        assert mock_client.get.await_count == 1
        assert alert_service._GLOBAL_ALERTS_IN_UA_CACHE["consecutive_errors"] == 1
        assert alert_service._GLOBAL_ALERTS_IN_UA_CACHE["backoff_until"] > time.time()
        assert any(r.levelno == logging.INFO and "502" in r.message for r in caplog.records)
        assert not any(r.levelno >= logging.WARNING for r in caplog.records)
    finally:
        alert_service._GLOBAL_ALERTS_IN_UA_CACHE.clear()
        alert_service._GLOBAL_ALERTS_IN_UA_CACHE.update(orig_cache)


@pytest.mark.asyncio
async def test_alerts_in_ua_502_stale_cache_escalates_to_warning(caplog):
    provider = alert_service.AlertsInUaProvider("test-token")
    orig_cache = dict(alert_service._GLOBAL_ALERTS_IN_UA_CACHE)
    try:
        alert_service._GLOBAL_ALERTS_IN_UA_CACHE.clear()
        alert_service._GLOBAL_ALERTS_IN_UA_CACHE.update({
            "alerts": [],
            "fetched_at": time.time() - 900,  # 15 min stale
            "last_modified": None,
            "consecutive_errors": 0,
            "backoff_until": 0.0,
        })

        mock_res = MagicMock()
        mock_res.status_code = 502
        mock_client = AsyncMock()
        mock_client.get.return_value = mock_res
        mock_client.__aenter__.return_value = mock_client
        mock_client.__aexit__.return_value = False

        with (
            patch.object(alert_service.httpx, "AsyncClient", return_value=mock_client),
            patch.object(alert_service, "get_effective_int_setting", return_value=10),
            caplog.at_level(logging.INFO, logger=alert_service.logger.name),
        ):
            await provider.fetch_alert("Київська область", "Київ")

        assert any(r.levelno == logging.WARNING and "502" in r.message for r in caplog.records)
    finally:
        alert_service._GLOBAL_ALERTS_IN_UA_CACHE.clear()
        alert_service._GLOBAL_ALERTS_IN_UA_CACHE.update(orig_cache)
