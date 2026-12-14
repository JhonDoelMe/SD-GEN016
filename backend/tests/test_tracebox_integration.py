import pytest
from httpx import ASGITransport, AsyncClient

from backend.app.config import settings
from backend.app.main import app


@pytest.mark.asyncio
async def test_tracebox_config_disabled_by_default(monkeypatch):
    monkeypatch.setattr(settings, "TRACEBOX_URL", "")
    monkeypatch.setattr(settings, "TRACEBOX_API_KEY", "tbx_server_secret_do_not_expose")
    monkeypatch.setattr(settings, "TRACEBOX_BROWSER_API_KEY", "")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://localhost") as client:
        resp = await client.get("/api/tracebox-config")

    assert resp.status_code == 200
    assert resp.json() == {"enabled": False}
    assert "tbx_server_secret_do_not_expose" not in resp.text
    assert "connect-src 'self';" in resp.headers.get("content-security-policy", "")


@pytest.mark.asyncio
async def test_tracebox_config_enabled_exposes_browser_key_and_updates_csp(monkeypatch):
    monkeypatch.setattr(settings, "TRACEBOX_URL", "https://fix.sdgen.pp.ua/")
    monkeypatch.setattr(settings, "TRACEBOX_API_KEY", "tbx_server_secret_do_not_expose")
    monkeypatch.setattr(settings, "TRACEBOX_BROWSER_API_KEY", "tbx_browser_public_key_123")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://localhost") as client:
        resp = await client.get("/api/tracebox-config")

    assert resp.status_code == 200
    data = resp.json()
    assert data["enabled"] is True
    assert data["url"] == "https://fix.sdgen.pp.ua"
    assert data["api_key"] == "tbx_browser_public_key_123"
    assert "tbx_server_secret_do_not_expose" not in resp.text
    assert "connect-src 'self' https://fix.sdgen.pp.ua;" in resp.headers.get(
        "content-security-policy", ""
    )
