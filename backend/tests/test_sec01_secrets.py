import os
import secrets
from pathlib import Path
import pytest
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings
from app.core.security import hash_password
from app.db.models import User


def test_production_fails_when_required_secrets_missing():
    """Production settings validation must fail fast if SECRET_KEY or DB URL are missing/insecure."""
    # Missing SECRET_KEY
    with pytest.raises((ValidationError, ValueError), match="SECRET_KEY"):
        Settings(
            _env_file=None,
            ENVIRONMENT="production",
            SECRET_KEY="",
            DATABASE_URL="postgresql+asyncpg://user:pass@localhost:5432/turf",
        )

    # Too short SECRET_KEY
    with pytest.raises((ValidationError, ValueError), match="SECRET_KEY"):
        Settings(
            _env_file=None,
            ENVIRONMENT="production",
            SECRET_KEY="short_secret",
            DATABASE_URL="postgresql+asyncpg://user:pass@localhost:5432/turf",
        )

    # Known legacy hardcoded SECRET_KEY rejected
    with pytest.raises((ValidationError, ValueError), match="SECRET_KEY"):
        Settings(
            _env_file=None,
            ENVIRONMENT="production",
            SECRET_KEY="supersecretkey_turf_app_2026_production_secure_key_32bytes",
            DATABASE_URL="postgresql+asyncpg://user:pass@localhost:5432/turf",
        )

    # Local SQLite fallback rejected in production
    with pytest.raises((ValidationError, ValueError), match="DATABASE_URL"):
        Settings(
            _env_file=None,
            ENVIRONMENT="production",
            SECRET_KEY=secrets.token_urlsafe(48),
            DATABASE_URL="sqlite+aiosqlite:///./turf.db",
        )


@pytest.mark.asyncio
async def test_no_master_admin_fallback_passwords_accepted(async_client: AsyncClient, test_engine):
    """Master password backdoors and empty-hash password assignment must all return 401."""
    TestingSessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    real_pw = f"StrongAdm!n_{secrets.token_hex(8)}"
    async with TestingSessionLocal() as session:
        admin = User(
            email="sec01_admin@turfplatform.com",
            full_name="Sec01 Admin",
            firebase_uid="sec01_admin_uid",
            role="admin",
            owner_status="approved",
            is_verified=True,
            hashed_password=hash_password(real_pw),
        )
        otp_only_user = User(
            email="sec01_otponly@example.com",
            full_name="OTP User",
            firebase_uid="sec01_otp_uid",
            role="user",
            is_verified=True,
            hashed_password=None,
        )
        session.add_all([admin, otp_only_user])
        await session.commit()

    # Known legacy master passwords must be rejected
    for legacy_pw in ("AdminMaster@2026!", "admin123", "password123", "Admin@2026!"):
        res = await async_client.post(
            "/api/v1/auth/login",
            json={"email": "sec01_admin@turfplatform.com", "password": legacy_pw},
        )
        assert res.status_code == 401, f"Master backdoor accepted: {legacy_pw}"

    # Valid admin password still succeeds
    ok_res = await async_client.post(
        "/api/v1/auth/login",
        json={"email": "sec01_admin@turfplatform.com", "password": real_pw},
    )
    assert ok_res.status_code == 200

    # User without a hashed_password must NOT be able to claim the account via /auth/login
    otp_login_res = await async_client.post(
        "/api/v1/auth/login",
        json={"email": "sec01_otponly@example.com", "password": "abcd"},
    )
    assert otp_login_res.status_code == 401

    async with TestingSessionLocal() as session:
        refreshed = (
            await session.execute(select(User).filter(User.email == "sec01_otponly@example.com"))
        ).scalar_one()
        assert refreshed.hashed_password is None


@pytest.mark.asyncio
async def test_ensure_super_admin_preserves_changed_password_across_restarts(
    async_client: AsyncClient, test_engine, monkeypatch
):
    """Restarting bootstrap must never overwrite an existing administrator's changed password."""
    from main import ensure_super_admin

    email = "sec01_persist_admin@turfplatform.com"
    initial_pw = f"InitAdm!n_{secrets.token_hex(8)}"
    updated_pw = f"NewAdm!n_{secrets.token_hex(8)}"
    monkeypatch.setenv("ADMIN_EMAIL", email)
    monkeypatch.setenv("ADMIN_PASSWORD", initial_pw)

    TestingSessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)

    # First startup bootstraps the admin
    async with TestingSessionLocal() as session:
        await ensure_super_admin(session)

    # Log in with initial password and change password via admin endpoint
    login_res = await async_client.post("/api/v1/auth/login", json={"email": email, "password": initial_pw})
    assert login_res.status_code == 200
    token = login_res.json()["access_token"]

    change_res = await async_client.post(
        "/api/v1/admin/change-password",
        headers={"Authorization": f"Bearer {token}"},
        json={"current_password": initial_pw, "new_password": updated_pw},
    )
    assert change_res.status_code == 200

    # Simulate backend restart invoking ensure_super_admin again
    async with TestingSessionLocal() as session:
        await ensure_super_admin(session)

    # Changed password MUST still work, and old bootstrap password MUST NOT work
    new_login = await async_client.post("/api/v1/auth/login", json={"email": email, "password": updated_pw})
    assert new_login.status_code == 200

    old_login = await async_client.post("/api/v1/auth/login", json={"email": email, "password": initial_pw})
    assert old_login.status_code == 401


@pytest.mark.asyncio
async def test_ensure_super_admin_skips_when_env_unset(test_engine, monkeypatch):
    """Without ADMIN_EMAIL/ADMIN_PASSWORD env vars, startup bootstrap must not create default admins."""
    from main import ensure_super_admin
    from app.core.config import settings

    monkeypatch.delenv("ADMIN_EMAIL", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.setattr(settings, "ADMIN_EMAIL", None)
    monkeypatch.setattr(settings, "ADMIN_PASSWORD", None)

    TestingSessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    async with TestingSessionLocal() as session:
        await ensure_super_admin(session)
        admins = (
            await session.execute(
                select(User).filter(User.email.in_(["admin@turfplatform.com", "admin@example.com"]))
            )
        ).scalars().all()
        assert admins == []


def test_no_hardcoded_credential_files_or_master_secrets_remain():
    """Verify no Firebase key JSONs are loaded from repo and no hardcoded production secrets remain."""
    backend_dir = Path(__file__).resolve().parent.parent

    # Verify Settings fields default to empty/None rather than hardcoded credentials
    assert Settings.model_fields["SECRET_KEY"].default == ""
    assert Settings.model_fields["CLOUDINARY_CLOUD_NAME"].default is None
    assert Settings.model_fields["CLOUDINARY_API_KEY"].default is None
    assert Settings.model_fields["CLOUDINARY_API_SECRET"].default is None
    assert Settings.model_fields["ADMIN_PASSWORD"].default is None

    # Check runtime source files for legacy backdoor literals (including config.py)
    targets = [
        backend_dir / "app" / "core" / "config.py",
        backend_dir / "app" / "core" / "security.py",
        backend_dir / "app" / "api" / "api_v1" / "endpoints" / "auth.py",
        backend_dir / "main.py",
        backend_dir / "seed_db.py",
        backend_dir.parent / "docker-compose.yml",
    ]
    forbidden_runtime = [
        "AdminMaster@2026!",
        "Admin@2026!",
        "admin123",
        "password123",
        "owner123",
        "supersecretkey_turf_app_2026",
        "turf-d190a-firebase-adminsdk",
        "demo_secret",
        "demo_key",
    ]
    for target in targets:
        content = target.read_text(encoding="utf-8")
        for token in forbidden_runtime:
            assert token not in content, f"Forbidden literal '{token}' found in {target}"
