# -*- coding: utf-8 -*-
"""Regression tests for multi-facility isolation on GET /api/v1/users."""

import pytest
from sqlalchemy import select

from backend.app.core.security import create_access_token, get_password_hash
from backend.app.models.facility import Facility
from backend.app.models.user import Role, User


def _auth_header(user: User) -> dict:
    token = create_access_token({"sub": str(user.id), "login": user.login})
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_list_users_facility_isolation(client, db_session, superadmin_auth):
    # Ensure facility 2 exists
    fac2 = await db_session.get(Facility, 2)
    if not fac2:
        fac2 = Facility(id=2, name="Об'єкт 2", address="Тест 2")
        db_session.add(fac2)
        await db_session.flush()

    admin_role = (await db_session.execute(select(Role).where(Role.name == "admin"))).scalars().first()
    operator_role = (await db_session.execute(select(Role).where(Role.name == "operator"))).scalars().first()
    assert admin_role is not None
    assert operator_role is not None

    pwd_hash = get_password_hash("TestPass123!")

    admin_fac1 = User(
        login="iso_admin_fac1",
        full_name="Admin Fac 1",
        password_hash=pwd_hash,
        facility_id=1,
        is_active=True,
        is_superadmin=False,
        roles=[admin_role],
    )
    op_fac1 = User(
        login="iso_op_fac1",
        full_name="Op Fac 1",
        password_hash=pwd_hash,
        facility_id=1,
        is_active=True,
        is_superadmin=False,
        roles=[operator_role],
    )
    op_fac2 = User(
        login="iso_op_fac2",
        full_name="Op Fac 2",
        password_hash=pwd_hash,
        facility_id=2,
        is_active=True,
        is_superadmin=False,
        roles=[operator_role],
    )
    admin_no_fac = User(
        login="iso_admin_nofac",
        full_name="Admin No Facility",
        password_hash=pwd_hash,
        facility_id=None,
        is_active=True,
        is_superadmin=False,
        roles=[admin_role],
    )
    db_session.add_all([admin_fac1, op_fac1, op_fac2, admin_no_fac])
    await db_session.commit()
    for u in (admin_fac1, op_fac1, op_fac2, admin_no_fac):
        await db_session.refresh(u)

    # 1. SuperAdmin sees users from ALL facilities
    sa_res = await client.get("/api/v1/users", headers=superadmin_auth)
    assert sa_res.status_code == 200
    sa_logins = {u["login"] for u in sa_res.json()}
    assert {"iso_admin_fac1", "iso_op_fac1", "iso_op_fac2", "iso_admin_nofac"}.issubset(sa_logins)

    # 2. Admin of facility #1 sees ONLY facility #1 users (never facility #2 or unassigned)
    a1_res = await client.get("/api/v1/users", headers=_auth_header(admin_fac1))
    assert a1_res.status_code == 200
    a1_users = a1_res.json()
    a1_logins = {u["login"] for u in a1_users}
    assert "iso_admin_fac1" in a1_logins
    assert "iso_op_fac1" in a1_logins
    assert "iso_op_fac2" not in a1_logins
    assert "iso_admin_nofac" not in a1_logins
    assert all(u["facility_id"] == 1 for u in a1_users)

    # 3. Admin without facility_id gets HTTP 403
    nf_res = await client.get("/api/v1/users", headers=_auth_header(admin_no_fac))
    assert nf_res.status_code == 403
