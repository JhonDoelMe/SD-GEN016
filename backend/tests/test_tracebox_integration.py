import pytest
from httpx import ASGITransport, AsyncClient

from backend.app.api.v1.system import SECRET_MASK, _build_server_config_payload
from backend.app.config import settings
from backend.app.core import tracebox as tracebox_sdk
from backend.app.main import app, sync_tracebox_runtime
from backend.app.services.settings_service import (
    RUNTIME_SETTINGS,
    SECRET_SETTING_KEYS,
)


@pytest.mark.asyncio
async def test_tracebox_config_disabled_by_default(monkeypatch):
    monkeypatch.setattr(settings, "TRACEBOX_URL", "")
    monkeypatch.setattr(settings, "TRACEBOX_API_KEY", "tbx_server_secret_do_not_expose")
    monkeypatch.setattr(settings, "TRACEBOX_BROWSER_API_KEY", "")
    monkeypatch.setitem(RUNTIME_SETTINGS, "tracebox_url", "")
    monkeypatch.setitem(RUNTIME_SETTINGS, "tracebox_api_key", "")
    monkeypatch.setitem(RUNTIME_SETTINGS, "tracebox_browser_api_key", "")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://localhost") as client:
        resp = await client.get("/api/tracebox-config")

    assert resp.status_code == 200
    assert resp.json() == {"enabled": False}
    assert "tbx_server_secret_do_not_expose" not in resp.text
    assert "connect-src 'self';" in resp.headers.get("content-security-policy", "")


@pytest.mark.asyncio
async def test_tracebox_db_settings_zero_env_and_masking(monkeypatch):
    # Simulate Zero-.env: all env vars empty, values stored in DB (RUNTIME_SETTINGS)
    monkeypatch.setattr(settings, "TRACEBOX_URL", "")
    monkeypatch.setattr(settings, "TRACEBOX_API_KEY", "")
    monkeypatch.setattr(settings, "TRACEBOX_BROWSER_API_KEY", "")
    monkeypatch.setitem(RUNTIME_SETTINGS, "tracebox_url", "https://fix.sdgen.pp.ua/")
    monkeypatch.setitem(RUNTIME_SETTINGS, "tracebox_api_key", "tbx_server_secret_from_db")
    monkeypatch.setitem(RUNTIME_SETTINGS, "tracebox_browser_api_key", "tbx_browser_public_from_db")

    assert "tracebox_api_key" in SECRET_SETTING_KEYS
    assert "tracebox_browser_api_key" in SECRET_SETTING_KEYS

    # Server config payload masks both keys
    srv_payload = _build_server_config_payload()
    cfg = srv_payload["config"]
    assert cfg["tracebox_url"] == "https://fix.sdgen.pp.ua"
    assert cfg["tracebox_api_key"] == SECRET_MASK
    assert cfg["tracebox_browser_api_key"] == SECRET_MASK
    assert cfg["tracebox_configured"] is True

    # Runtime SDK initializes from DB without restart
    sync_tracebox_runtime()
    assert tracebox_sdk._client is not None
    assert tracebox_sdk._client.ingest_url == "https://fix.sdgen.pp.ua/api/v1/ingest"

    # Public browser config exposes ONLY browser key and updates CSP
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://localhost") as client:
        resp = await client.get("/api/tracebox-config")

    assert resp.status_code == 200
    data = resp.json()
    assert data["enabled"] is True
    assert data["url"] == "https://fix.sdgen.pp.ua"
    assert data["api_key"] == "tbx_browser_public_from_db"
    assert "tbx_server_secret_from_db" not in resp.text
    assert "connect-src 'self' https://fix.sdgen.pp.ua;" in resp.headers.get(
        "content-security-policy", ""
    )

    # Clean up global client
    tracebox_sdk.init(url="", api_key="")
