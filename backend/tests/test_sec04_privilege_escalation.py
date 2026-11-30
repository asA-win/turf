import secrets
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import sessionmaker

from app.core.security import create_access_token, hash_password, verify_password
from app.db.models import User


@pytest.mark.asyncio
async def test_self_promotion_endpoints_removed(async_client: AsyncClient):
    """SEC-04: /users/become-admin and /users/become-owner must not exist."""
    reg_res = await async_client.post(
        "/api/v1/auth/register",
        json={
            "email": "sec04_normal@example.com",
            "password": f"UserPass!_{secrets.token_hex(6)}",
            "full_name": "Normal User",
        },
    )
    assert reg_res.status_code == 200
    token = reg_res.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    for path in ("/api/v1/users/become-admin", "/api/v1/users/become-owner"):
        unauth_res = await async_client.post(path)
        assert unauth_res.status_code == 404, f"Expected 404 for unauth {path}, got {unauth_res.status_code}"

        auth_res = await async_client.post(path, headers=headers)
        assert auth_res.status_code == 404, f"Expected 404 for auth {path}, got {auth_res.status_code}"


@pytest.mark.asyncio
async def test_create_user_requires_verified_firebase_identity_and_blocks_spoofing(
    async_client: AsyncClient, test_engine, monkeypatch
):
    """SEC-04: POST /users/ preserves verified Firebase customer registration while rejecting unauthenticated, JWT, unverified-email, and mismatched claims."""
    # 1. Unauthenticated -> 401
    unauth = await async_client.post(
        "/api/v1/users/",
        json={"firebase_uid": "unauth_uid", "email": "unauth@example.com", "full_name": "Unauth"},
    )
    assert unauth.status_code == 401

    # 2. Backend JWT -> 401 (POST /users/ strictly requires Firebase ID token)
    jwt_token = create_access_token({"uid": "jwt_only_uid", "email": "jwtonly@example.com", "role": "user"})
    jwt_res = await async_client.post(
        "/api/v1/users/",
        headers={"Authorization": f"Bearer {jwt_token}"},
        json={"firebase_uid": "jwt_only_uid", "email": "jwtonly@example.com", "full_name": "JWT Only"},
    )
    assert jwt_res.status_code == 401

    # Mock Firebase verify_id_token for different token classes
    tokens = {
        "fb-google-token": {
            "uid": "fb_google_uid_1",
            "email": "google.player@example.com",
            "email_verified": True,
            "name": "Google Player",
        },
        "fb-phone-token": {
            "uid": "fb_phone_uid_1",
            "phone_number": "+919900112233",
        },
        "fb-unverified-email": {
            "uid": "fb_unverified_uid",
            "email": "unverified@example.com",
            "email_verified": False,
        },
        "fb-admin-email-impersonation": {
            "uid": "fb_special_email_uid",
            "email": "admin@example.com",
            "email_verified": True,
        },
        "fb-owner-email-impersonation": {
            "uid": "fb_owner_email_uid",
            "email": "owner@example.com",
            "email_verified": True,
        },
    }

    def fake_verify(tok: str):
        if tok in tokens:
            return tokens[tok]
        raise ValueError("Invalid Firebase token")

    monkeypatch.setattr("app.core.security.auth.verify_id_token", fake_verify)

    # 3. Unverified Firebase email -> 403
    unverified_res = await async_client.post(
        "/api/v1/users/",
        headers={"Authorization": "Bearer fb-unverified-email"},
        json={"firebase_uid": "fb_unverified_uid", "email": "unverified@example.com"},
    )
    assert unverified_res.status_code == 403

    # 4. Mismatched firebase_uid / email -> 403
    mismatch_uid = await async_client.post(
        "/api/v1/users/",
        headers={"Authorization": "Bearer fb-google-token"},
        json={"firebase_uid": "other_uid", "email": "google.player@example.com"},
    )
    assert mismatch_uid.status_code == 403

    mismatch_email = await async_client.post(
        "/api/v1/users/",
        headers={"Authorization": "Bearer fb-google-token"},
        json={"firebase_uid": "fb_google_uid_1", "email": "victim@example.com"},
    )
    assert mismatch_email.status_code == 403

    # 5. Legitimate Google Firebase customer registration succeeds strictly as role='user'
    google_ok = await async_client.post(
        "/api/v1/users/",
        headers={"Authorization": "Bearer fb-google-token"},
        json={
            "firebase_uid": "fb_google_uid_1",
            "email": "google.player@example.com",
            "full_name": "Google Player",
            "password": "ShouldBeIgnoredPassword123!",
        },
    )
    assert google_ok.status_code == 200, google_ok.text
    g_data = google_ok.json()
    assert g_data["firebase_uid"] == "fb_google_uid_1"
    assert g_data["email"] == "google.player@example.com"
    assert g_data["role"] == "user"

    # Duplicate registration with same Firebase identity -> 409 Conflict (never mutates existing row)
    google_dup = await async_client.post(
        "/api/v1/users/",
        headers={"Authorization": "Bearer fb-google-token"},
        json={"firebase_uid": "fb_google_uid_1", "email": "google.player@example.com", "full_name": "Changed"},
    )
    assert google_dup.status_code == 409

    # 6. Legitimate Firebase Phone Auth customer registration succeeds strictly as role='user'
    phone_ok = await async_client.post(
        "/api/v1/users/",
        headers={"Authorization": "Bearer fb-phone-token"},
        json={"firebase_uid": "fb_phone_uid_1", "full_name": "Phone Player"},
    )
    assert phone_ok.status_code == 200, phone_ok.text
    p_data = phone_ok.json()
    assert p_data["firebase_uid"] == "fb_phone_uid_1"
    assert p_data["phone"] == "+919900112233"
    assert p_data["role"] == "user"

    # 7. Special emails admin@example.com / owner@example.com must NEVER auto-grant elevated roles
    adm_email_res = await async_client.post(
        "/api/v1/users/",
        headers={"Authorization": "Bearer fb-admin-email-impersonation"},
        json={"email": "admin@example.com", "full_name": "Not Admin"},
    )
    assert adm_email_res.status_code == 200
    assert adm_email_res.json()["role"] == "user"

    own_email_res = await async_client.post(
        "/api/v1/users/",
        headers={"Authorization": "Bearer fb-owner-email-impersonation"},
        json={"email": "owner@example.com", "full_name": "Not Owner"},
    )
    assert own_email_res.status_code == 200
    assert own_email_res.json()["role"] == "user"

    # Verify password field passed to /users/ was ignored (hashed_password remains None)
    TestingSessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    async with TestingSessionLocal() as session:
        g_user = (
            await session.execute(select(User).filter(User.email == "google.player@example.com"))
        ).scalar_one()
        assert g_user.hashed_password is None


@pytest.mark.asyncio
async def test_register_blocks_existing_and_unpassworded_account_takeover(
    async_client: AsyncClient, test_engine
):
    """SEC-04: /auth/register must return 409 on existing email/phone and never set password on an existing passwordless account."""
    TestingSessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    original_pw = f"Original!_{secrets.token_hex(6)}"

    async with TestingSessionLocal() as session:
        passworded = User(
            firebase_uid="sec04_pw_uid",
            email="existing_pw@example.com",
            phone="+919800000001",
            full_name="Existing Passworded",
            hashed_password=hash_password(original_pw),
            role="admin",
            owner_status="approved",
            is_verified=True,
        )
        passwordless = User(
            firebase_uid="sec04_nopw_uid",
            email="existing_nopw@example.com",
            phone="+919800000002",
            full_name="Existing Passwordless",
            hashed_password=None,
            role="user",
            owner_status="approved",
            is_verified=True,
        )
        session.add_all([passworded, passwordless])
        await session.commit()

    # Attempt takeover of passwordless account via /auth/register -> 409
    takeover_res = await async_client.post(
        "/api/v1/auth/register",
        json={
            "email": "existing_nopw@example.com",
            "password": "AttackerPassword123!",
            "full_name": "Attacker",
        },
    )
    assert takeover_res.status_code == 409

    # Attempt collision on existing email -> 409
    dup_email_res = await async_client.post(
        "/api/v1/auth/register",
        json={
            "email": "existing_pw@example.com",
            "password": "AttackerPassword123!",
            "full_name": "Attacker",
        },
    )
    assert dup_email_res.status_code == 409

    # Attempt collision on existing phone -> 409
    dup_phone_res = await async_client.post(
        "/api/v1/auth/register",
        json={
            "email": "brandnew_phone_collision@example.com",
            "phone": "+919800000001",
            "password": "AttackerPassword123!",
            "full_name": "Attacker",
        },
    )
    assert dup_phone_res.status_code == 409

    # Verify DB rows were completely untouched
    async with TestingSessionLocal() as session:
        u_pw = (await session.execute(select(User).filter(User.email == "existing_pw@example.com"))).scalar_one()
        u_nopw = (await session.execute(select(User).filter(User.email == "existing_nopw@example.com"))).scalar_one()
        assert verify_password(original_pw, u_pw.hashed_password)
        assert u_pw.role == "admin"
        assert u_nopw.hashed_password is None


@pytest.mark.asyncio
async def test_verify_otp_ignores_role_escalation(async_client: AsyncClient, test_engine, monkeypatch):
    """SEC-04: /auth/verify-otp must keep existing and new accounts strictly at role='user' even if role='owner' or 'admin' is sent."""
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import update
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from app.db.models import OTPCode

    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC_test_sid")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "test_auth_token")
    monkeypatch.setenv("TWILIO_PHONE_NUMBER", "+15005550006")
    captured_codes: list[str] = []

    async def _fake_dispatch(phone_number: str, otp_code: str):
        captured_codes.append(otp_code)
        return True, "twilio", None

    monkeypatch.setattr("app.api.api_v1.endpoints.auth.dispatch_sms_to_phone", _fake_dispatch)

    async def _issue_real_otp() -> str:
        async_session = async_sessionmaker(test_engine, expire_on_commit=False)
        async with async_session() as session:
            await session.execute(
                update(OTPCode)
                .where(OTPCode.identifier == "+919877665544")
                .values(created_at=datetime.now(timezone.utc) - timedelta(minutes=2))
            )
            await session.commit()
        send_res = await async_client.post(
            "/api/v1/auth/send-otp",
            json={"identifier": "+919877665544"},
        )
        assert send_res.status_code == 200
        return captured_codes[-1]

    # New user requesting role='owner' via verify-otp stays 'user'
    new_otp_res = await async_client.post(
        "/api/v1/auth/verify-otp",
        json={"identifier": "+919877665544", "code": await _issue_real_otp(), "role": "owner"},
    )
    assert new_otp_res.status_code == 200
    assert new_otp_res.json()["user"]["role"] == "user"

    # Existing user requesting role='owner' via verify-otp stays 'user'
    existing_otp_res = await async_client.post(
        "/api/v1/auth/verify-otp",
        json={"identifier": "+919877665544", "code": await _issue_real_otp(), "role": "owner"},
    )
    assert existing_otp_res.status_code == 200
    assert existing_otp_res.json()["user"]["role"] == "user"

    # Existing user requesting role='admin' via verify-otp stays 'user'
    admin_attempt_res = await async_client.post(
        "/api/v1/auth/verify-otp",
        json={"identifier": "+919877665544", "code": await _issue_real_otp(), "role": "admin"},
    )
    assert admin_attempt_res.status_code == 200
    assert admin_attempt_res.json()["user"]["role"] == "user"


@pytest.mark.asyncio
async def test_unverified_firebase_email_cannot_hijack_existing_admin_or_user(
    async_client: AsyncClient, test_engine, monkeypatch
):
    """SEC-04: A Firebase token with email_verified=False must never match an existing user or admin by email."""
    TestingSessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    async with TestingSessionLocal() as session:
        admin = User(
            firebase_uid="admin_real_uid",
            email="real.admin@turfplatform.com",
            full_name="Real Admin",
            hashed_password=hash_password(f"Adm!_{secrets.token_hex(6)}"),
            role="admin",
            owner_status="approved",
            is_verified=True,
        )
        session.add(admin)
        await session.commit()

    monkeypatch.setattr(
        "app.core.security.auth.verify_id_token",
        lambda tok: {
            "uid": "attacker_fb_uid",
            "email": "real.admin@turfplatform.com",
            "email_verified": False,
        }
        if tok == "spoof-unverified-admin"
        else (_ for _ in ()).throw(ValueError("bad")),
    )

    me_res = await async_client.get(
        "/api/v1/users/me",
        headers={"Authorization": "Bearer spoof-unverified-admin"},
    )
    assert me_res.status_code == 404

    admin_res = await async_client.get(
        "/api/v1/admin/overview",
        headers={"Authorization": "Bearer spoof-unverified-admin"},
    )
    assert admin_res.status_code in (401, 403, 404)

    # Also verify non-admin cannot call PATCH /users/{id}/role
    reg_res = await async_client.post(
        "/api/v1/auth/register",
        json={
            "email": "regular.player@example.com",
            "password": f"Player!_{secrets.token_hex(6)}",
            "full_name": "Regular Player",
        },
    )
    player_id = reg_res.json()["user"]["id"]
    player_token = reg_res.json()["access_token"]
    patch_res = await async_client.patch(
        f"/api/v1/users/{player_id}/role",
        headers={"Authorization": f"Bearer {player_token}"},
        json={"role": "admin"},
    )
    assert patch_res.status_code == 403
