import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

import backend.app.services.google_auth_service as gas
from backend.app.models.user import User
from backend.app.services.settings_service import update_system_settings


@pytest.mark.asyncio
async def test_google_login_variant_b_and_admin_linking(
    client: AsyncClient,
    superadmin_auth: dict,
    operator_auth: dict,
    db_session: AsyncSession,
    monkeypatch,
):
    await update_system_settings(
        db=db_session,
        updates={
            "google_client_id": "test-client-id.apps.googleusercontent.com",
            "google_client_secret": "GOCSPX-TEST-FAKE-SECRET",
            "google_auth_enabled": True,
        },
    )

    async def fake_exchange(code: str):
        assert code == "fake-auth-code-1"
        return {
            "sub": "google-sub-999001",
            "email": "new.google.user@example.com",
            "email_verified": True,
            "name": "Іван Гугл",
        }

    monkeypatch.setattr(gas, "exchange_google_code_for_profile", fake_exchange)

    # 1. Public providers endpoint shows Google enabled
    prov = await client.get("/api/v1/auth/providers")
    assert prov.status_code == 200
    assert prov.json()["google_enabled"] is True

    # 2. Start Google OAuth session
    start_res = await client.post("/api/v1/auth/google/start")
    assert start_res.status_code == 200
    start_data = start_res.json()
    sess_token = start_data["session_token"]
    assert "accounts.google.com/o/oauth2/v2/auth" in start_data["auth_url"]
    assert f"state={sess_token}" in start_data["auth_url"]

    # 3. Google redirects back to /api/v1/auth/google/callback
    cb_res = await client.get(
        f"/api/v1/auth/google/callback?code=fake-auth-code-1&state={sess_token}"
    )
    assert cb_res.status_code == 200
    assert "Авторизацію підтверджено" in cb_res.text

    # 4. Client polls -> receives JWT and Variant B viewer profile (facility_id is None)
    poll_res = await client.get(f"/api/v1/auth/google/poll?token={sess_token}")
    assert poll_res.status_code == 200
    poll_data = poll_res.json()
    assert poll_data["status"] == "confirmed"
    assert poll_data["access_token"]
    new_user = poll_data["user"]
    assert new_user["google_linked"] is True
    assert new_user["facility_id"] is None
    assert "viewer" in new_user["roles"]

    # 5. SuperAdmin links this Google viewer to existing operator1
    me_op = (await client.get("/api/v1/auth/me", headers=operator_auth)).json()
    op_id = me_op["id"]

    link_res = await client.post(
        f"/api/v1/users/{new_user['id']}/link-to/{op_id}",
        headers=superadmin_auth,
    )
    assert link_res.status_code == 200
    linked = link_res.json()
    assert linked["id"] == op_id
    assert linked["google_sub"] == "google-sub-999001"

    # Temporary viewer user was cleanly removed
    gone = await db_session.get(User, new_user["id"])
    assert gone is None

    # 6. Operator can unlink their own Google account
    unlink_res = await client.delete("/api/v1/auth/me/google", headers=operator_auth)
    assert unlink_res.status_code == 200
    assert unlink_res.json()["google_linked"] is False


@pytest.mark.asyncio
async def test_google_login_auto_links_existing_verified_email(
    client: AsyncClient,
    operator_auth: dict,
    db_session: AsyncSession,
    monkeypatch,
):
    await update_system_settings(
        db=db_session,
        updates={
            "google_client_id": "test-client-id.apps.googleusercontent.com",
            "google_client_secret": "GOCSPX-TEST-FAKE-SECRET",
            "google_auth_enabled": True,
        },
    )

    me_op = (await client.get("/api/v1/auth/me", headers=operator_auth)).json()
    op_user = await db_session.get(User, me_op["id"])
    op_user.email = "operator.verified@example.com"
    op_user.google_sub = None
    await db_session.commit()

    async def fake_exchange(code: str):
        return {
            "sub": "google-sub-verified-777",
            "email": "operator.verified@example.com",
            "email_verified": True,
            "name": "Operator Google",
        }

    monkeypatch.setattr(gas, "exchange_google_code_for_profile", fake_exchange)

    start_res = await client.post("/api/v1/auth/google/start")
    sess_token = start_res.json()["session_token"]

    cb_res = await client.get(
        f"/api/v1/auth/google/callback?code=any-code&state={sess_token}"
    )
    assert cb_res.status_code == 200

    poll_res = await client.get(f"/api/v1/auth/google/poll?token={sess_token}")
    assert poll_res.status_code == 200
    poll_data = poll_res.json()
    assert poll_data["status"] == "confirmed"
    assert poll_data["user"]["id"] == me_op["id"]
    assert poll_data["user"]["google_linked"] is True


@pytest.mark.asyncio
async def test_google_security_hardening_pkce_self_reg_block_superadmin_and_rate_limit(
    client: AsyncClient,
    superadmin_auth: dict,
    db_session: AsyncSession,
    monkeypatch,
):
    from backend.app.api.v1.auth import _OAUTH_RATE_BUCKETS

    _OAUTH_RATE_BUCKETS.clear()
    await update_system_settings(
        db=db_session,
        updates={
            "google_client_id": "test-client-id.apps.googleusercontent.com",
            "google_client_secret": "GOCSPX-TEST-FAKE-SECRET",
            "google_auth_enabled": True,
            "allow_external_self_registration": False,
        },
    )

    # Set superadmin email to test that SuperAdmin is NOT auto-linked by email
    me_sa = (await client.get("/api/v1/auth/me", headers=superadmin_auth)).json()
    sa_user = await db_session.get(User, me_sa["id"])
    sa_user.email = "superadmin.guard@example.com"
    sa_user.google_sub = None
    await db_session.commit()

    captured_verifiers = []

    async def fake_exchange(code: str, code_verifier=None):
        captured_verifiers.append(code_verifier)
        return {
            "sub": "google-sub-stranger-999",
            "email": "superadmin.guard@example.com",
            "email_verified": True,
            "name": "Stranger Attempting SuperAdmin",
        }

    monkeypatch.setattr(gas, "exchange_google_code_for_profile", fake_exchange)

    # 1. Start returns PKCE S256 parameters in auth_url
    start_res = await client.post("/api/v1/auth/google/start")
    assert start_res.status_code == 200
    auth_url = start_res.json()["auth_url"]
    sess_token = start_res.json()["session_token"]
    assert "code_challenge=" in auth_url
    assert "code_challenge_method=S256" in auth_url

    # 2. Callback passes PKCE code_verifier, refuses to auto-link SuperAdmin, AND blocks self-reg
    cb_res = await client.get(f"/api/v1/auth/google/callback?code=c1&state={sess_token}")
    assert cb_res.status_code == 200
    assert captured_verifiers and captured_verifiers[0]
    assert "Самореєстрацію нових користувачів вимкнено" in cb_res.text

    poll_res = await client.get(f"/api/v1/auth/google/poll?token={sess_token}")
    assert poll_res.json()["status"] == "cancelled"

    await db_session.refresh(sa_user)
    assert sa_user.google_sub is None

    # 3. Rate-limit kicks in after 15 requests/min from same IP
    _OAUTH_RATE_BUCKETS.clear()
    for _ in range(15):
        r = await client.post("/api/v1/auth/google/start")
        assert r.status_code == 200
    r_429 = await client.post("/api/v1/auth/google/start")
    assert r_429.status_code == 429
    _OAUTH_RATE_BUCKETS.clear()
