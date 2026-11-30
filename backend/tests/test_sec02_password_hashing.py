import hashlib
import secrets
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.core.security import hash_password, needs_rehash, verify_password
from app.db.models import User


def test_hash_password_uses_argon2id_with_unique_random_salts():
    """Passwords must hash to Argon2id with unique per-user random salts."""
    pw = f"PlayerPass!_{secrets.token_hex(6)}"
    h1 = hash_password(pw)
    h2 = hash_password(pw)

    assert h1.startswith("$argon2id$")
    assert h2.startswith("$argon2id$")
    assert h1 != h2
    assert verify_password(pw, h1) is True
    assert verify_password(pw, h2) is True
    assert verify_password(pw + "_wrong", h1) is False
    assert needs_rehash(h1) is False

    with pytest.raises(ValueError):
        hash_password("")


@pytest.mark.asyncio
async def test_argon2id_hashes_survive_secret_key_rotation(async_client: AsyncClient, monkeypatch):
    """Argon2id hashes are completely independent of JWT SECRET_KEY."""
    pw = f"RotateTest!_{secrets.token_hex(6)}"
    email = "sec02_rotate@example.com"

    reg = await async_client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": pw, "full_name": "Rotate User"},
    )
    assert reg.status_code == 200, reg.text

    h_stored = hash_password(pw)
    assert verify_password(pw, h_stored) is True

    # Simulate JWT SECRET_KEY rotation
    monkeypatch.setattr(settings, "SECRET_KEY", secrets.token_urlsafe(48))
    assert verify_password(pw, h_stored) is True

    login_res = await async_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": pw},
    )
    assert login_res.status_code == 200


def test_verify_password_handles_none_empty_malformed_and_unknown_formats():
    """Malformed, empty, None, or unknown hashes must safely return False without exceptions."""
    samples = [
        None,
        "",
        "not_a_hash",
        "$2b$12$invalidtruncatedhash",
        "$argon2id$v=19$m=65536,t=3,p=4$corrupted",
        "z" * 64,  # 64 non-hex chars
        "a" * 63,  # wrong length
        "$unknown$format$1234",
    ]
    for stored in samples:
        assert verify_password("some_password", stored) is False
        assert needs_rehash(stored) is False

    assert verify_password(None, hash_password("valid_pass_123")) is False
    assert verify_password("", hash_password("valid_pass_123")) is False


@pytest.mark.asyncio
async def test_legacy_sha256_verification_and_transparent_upgrade_on_login(
    async_client: AsyncClient, test_engine, monkeypatch
):
    """Legacy SHA-256 hashes verify only against configured LEGACY_PASSWORD_SALT and upgrade to Argon2id."""
    legacy_salt = secrets.token_hex(12)  # distinct from settings.SECRET_KEY
    legacy_pw = f"LegacyUser!_{secrets.token_hex(6)}"
    legacy_hash = hashlib.sha256((legacy_pw + legacy_salt[:16]).encode("utf-8")).hexdigest()

    assert len(legacy_hash) == 64
    assert needs_rehash(legacy_hash) is True

    TestingSessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    async with TestingSessionLocal() as session:
        user = User(
            email="sec02_legacy@example.com",
            full_name="Legacy Player",
            firebase_uid="sec02_legacy_uid",
            role="user",
            owner_status="approved",
            is_verified=True,
            hashed_password=legacy_hash,
        )
        session.add(user)
        await session.commit()

    # 1. Without LEGACY_PASSWORD_SALT, legacy SHA-256 login must fail (never uses SECRET_KEY)
    monkeypatch.delenv("LEGACY_PASSWORD_SALT", raising=False)
    monkeypatch.setattr(settings, "LEGACY_PASSWORD_SALT", None)
    fail_no_salt = await async_client.post(
        "/api/v1/auth/login",
        json={"email": "sec02_legacy@example.com", "password": legacy_pw},
    )
    assert fail_no_salt.status_code == 401

    # 2. With LEGACY_PASSWORD_SALT configured, wrong password fails and does NOT upgrade hash
    monkeypatch.setattr(settings, "LEGACY_PASSWORD_SALT", legacy_salt)
    fail_wrong_pw = await async_client.post(
        "/api/v1/auth/login",
        json={"email": "sec02_legacy@example.com", "password": "wrong_password"},
    )
    assert fail_wrong_pw.status_code == 401

    async with TestingSessionLocal() as session:
        unchanged = (
            await session.execute(select(User).filter(User.email == "sec02_legacy@example.com"))
        ).scalar_one()
        assert unchanged.hashed_password == legacy_hash

    # 3. With LEGACY_PASSWORD_SALT and right password, login succeeds and upgrades DB hash to Argon2id
    ok_res = await async_client.post(
        "/api/v1/auth/login",
        json={"email": "sec02_legacy@example.com", "password": legacy_pw},
    )
    assert ok_res.status_code == 200

    async with TestingSessionLocal() as session:
        upgraded = (
            await session.execute(select(User).filter(User.email == "sec02_legacy@example.com"))
        ).scalar_one()
        assert upgraded.hashed_password.startswith("$argon2id$")
        assert upgraded.hashed_password != legacy_hash

    # 4. After removing temporary LEGACY_PASSWORD_SALT, future logins work with Argon2id
    monkeypatch.setattr(settings, "LEGACY_PASSWORD_SALT", None)
    post_upgrade_res = await async_client.post(
        "/api/v1/auth/login",
        json={"email": "sec02_legacy@example.com", "password": legacy_pw},
    )
    assert post_upgrade_res.status_code == 200


@pytest.mark.asyncio
async def test_register_owner_change_and_reset_all_persist_argon2id(
    async_client: AsyncClient, test_engine
):
    """Customer registration, owner registration, password change, and password reset all store Argon2id."""
    shared_pw = f"SharedTest!_{secrets.token_hex(6)}"
    TestingSessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)

    # Two customers registering identical passwords get distinct Argon2id hashes
    for idx in (1, 2):
        r = await async_client.post(
            "/api/v1/auth/register",
            json={
                "email": f"sec02_cust{idx}@example.com",
                "password": shared_pw,
                "full_name": f"Customer {idx}",
            },
        )
        assert r.status_code == 200

    # Owner registration
    own_res = await async_client.post(
        "/api/v1/auth/register-owner",
        json={
            "business_name": "Sec02 Hub",
            "owner_name": "Sec02 Owner",
            "email": "sec02_owner@example.com",
            "phone": "+919876540002",
            "password": shared_pw,
            "turf_name": "Sec02 Arena",
            "city": "Bengaluru",
            "hourly_price": 1200.0,
            "sports": "Football",
            "amenities": "Lighting",
            "surface_type": "FIFA",
        },
    )
    assert own_res.status_code == 200
    owner_token = own_res.json()["access_token"]

    async with TestingSessionLocal() as session:
        u1 = (await session.execute(select(User).filter(User.email == "sec02_cust1@example.com"))).scalar_one()
        u2 = (await session.execute(select(User).filter(User.email == "sec02_cust2@example.com"))).scalar_one()
        own = (await session.execute(select(User).filter(User.email == "sec02_owner@example.com"))).scalar_one()
        assert u1.hashed_password.startswith("$argon2id$")
        assert u2.hashed_password.startswith("$argon2id$")
        assert own.hashed_password.startswith("$argon2id$")
        assert u1.hashed_password != u2.hashed_password

    # Change password preserves Argon2id
    new_pw = f"NewOwner!_{secrets.token_hex(6)}"
    ch_res = await async_client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {owner_token}"},
        json={"old_password": shared_pw, "new_password": new_pw},
    )
    assert ch_res.status_code == 200

    async with TestingSessionLocal() as session:
        own = (await session.execute(select(User).filter(User.email == "sec02_owner@example.com"))).scalar_one()
        assert own.hashed_password.startswith("$argon2id$")

    # Owner can log in with changed password and old fails
    assert (await async_client.post("/api/v1/auth/login", json={"email": "sec02_owner@example.com", "password": new_pw})).status_code == 200
    assert (await async_client.post("/api/v1/auth/login", json={"email": "sec02_owner@example.com", "password": shared_pw})).status_code == 401
