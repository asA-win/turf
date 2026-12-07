import secrets
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import sessionmaker

from app.core.security import create_access_token
from app.db.models import User


@pytest.mark.asyncio
async def test_customer_change_password_validation_and_token_rotation(
    async_client: AsyncClient, test_engine
):
    reg_res = await async_client.post(
        "/api/v1/auth/register",
        json={
            "email": "pwuser@test.com",
            "password": "OldPassword@123",
            "full_name": "PW User",
            "phone": "+919876500111",
        },
    )
    assert reg_res.status_code == 200
    old_token = reg_res.json()["access_token"]
    headers = {"Authorization": f"Bearer {old_token}"}

    # Unauthenticated rejected
    assert (
        await async_client.post(
            "/api/v1/auth/change-password",
            json={"old_password": "OldPassword@123", "new_password": "NewPassword@123"},
        )
    ).status_code == 401

    # Wrong old password rejected
    wrong_res = await async_client.post(
        "/api/v1/auth/change-password",
        headers=headers,
        json={"old_password": "WrongPassword", "new_password": "NewPassword@123"},
    )
    assert wrong_res.status_code == 400

    # Short new password rejected
    short_res = await async_client.post(
        "/api/v1/auth/change-password",
        headers=headers,
        json={"old_password": "OldPassword@123", "new_password": "123"},
    )
    assert short_res.status_code == 400

    # Same password rejected
    same_res = await async_client.post(
        "/api/v1/auth/change-password",
        headers=headers,
        json={"old_password": "OldPassword@123", "new_password": "OldPassword@123"},
    )
    assert same_res.status_code == 400

    # Valid change succeeds and issues fresh token while invalidating old token
    ok_res = await async_client.post(
        "/api/v1/auth/change-password",
        headers=headers,
        json={"old_password": "OldPassword@123", "new_password": "NewPassword@123"},
    )
    assert ok_res.status_code == 200, ok_res.text
    body = ok_res.json()
    assert body["success"] is True
    fresh_token = body["access_token"]
    assert fresh_token and fresh_token != old_token

    # Old token is revoked; fresh token works immediately
    assert (await async_client.get("/api/v1/users/me", headers=headers)).status_code == 401
    assert (
        await async_client.get(
            "/api/v1/users/me", headers={"Authorization": f"Bearer {fresh_token}"}
        )
    ).status_code == 200

    # Login works only with new password
    assert (
        await async_client.post(
            "/api/v1/auth/login",
            json={"email": "pwuser@test.com", "password": "OldPassword@123"},
        )
    ).status_code == 401
    assert (
        await async_client.post(
            "/api/v1/auth/login",
            json={"email": "pwuser@test.com", "password": "NewPassword@123"},
        )
    ).status_code == 200

    # Account with unset hashed_password cannot bypass old password check
    TestingSessionLocal = sessionmaker(
        test_engine, class_=AsyncSession, expire_on_commit=False
    )
    async with TestingSessionLocal() as session:
        otp_user = User(
            firebase_uid="usr_nopw",
            email="nopw@test.com",
            full_name="NoPW",
            role="user",
            owner_status="approved",
            hashed_password=None,
        )
        session.add(otp_user)
        await session.commit()
        await session.refresh(otp_user)
        otp_user_id = otp_user.id

    nopw_tok = create_access_token(
        {"user_id": otp_user_id, "uid": "usr_nopw", "role": "user", "token_version": 1}
    )
    nopw_res = await async_client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {nopw_tok}"},
        json={"old_password": "anything", "new_password": "NewPassword@123"},
    )
    assert nopw_res.status_code == 400


@pytest.mark.asyncio
async def test_admin_change_password_requires_current_password_and_rotates_token(
    async_client: AsyncClient, test_engine, monkeypatch
):
    from main import ensure_super_admin

    admin_email = "admin.pw@turfplatform.com"
    old_pw = f"AdmOld_{secrets.token_hex(6)}"
    new_pw = f"AdmNew_{secrets.token_hex(6)}"
    monkeypatch.setenv("ADMIN_EMAIL", admin_email)
    monkeypatch.setenv("ADMIN_PASSWORD", old_pw)

    TestingSessionLocal = sessionmaker(
        test_engine, class_=AsyncSession, expire_on_commit=False
    )
    async with TestingSessionLocal() as session:
        await ensure_super_admin(session)

    login_res = await async_client.post(
        "/api/v1/auth/login", json={"email": admin_email, "password": old_pw}
    )
    assert login_res.status_code == 200
    old_admin_token = login_res.json()["access_token"]
    old_headers = {"Authorization": f"Bearer {old_admin_token}"}

    # Legacy mismatched field name 'old_password' is rejected by schema (422)
    mismatch_res = await async_client.post(
        "/api/v1/admin/change-password",
        headers=old_headers,
        json={"old_password": old_pw, "new_password": new_pw},
    )
    assert mismatch_res.status_code == 422

    # Incorrect current_password rejected (400)
    bad_pw_res = await async_client.post(
        "/api/v1/admin/change-password",
        headers=old_headers,
        json={"current_password": "WrongMasterPassword", "new_password": new_pw},
    )
    assert bad_pw_res.status_code == 400

    # Valid change succeeds and returns fresh token
    ok_res = await async_client.post(
        "/api/v1/admin/change-password",
        headers=old_headers,
        json={"current_password": old_pw, "new_password": new_pw},
    )
    assert ok_res.status_code == 200, ok_res.text
    fresh_admin_token = ok_res.json()["access_token"]
    assert fresh_admin_token and fresh_admin_token != old_admin_token

    # Old token revoked; fresh token continues working
    assert (
        await async_client.get("/api/v1/admin/overview", headers=old_headers)
    ).status_code == 401
    assert (
        await async_client.get(
            "/api/v1/admin/overview",
            headers={"Authorization": f"Bearer {fresh_admin_token}"},
        )
    ).status_code == 200
