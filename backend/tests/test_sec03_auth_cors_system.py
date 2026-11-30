from datetime import timedelta
import secrets
import pytest
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.core.config import Settings
from app.core.security import create_access_token
from main import build_cors_options


@pytest.mark.asyncio
async def test_protected_endpoints_reject_missing_and_invalid_tokens_even_in_dev(
    async_client: AsyncClient, monkeypatch
):
    """SEC-03: get_current_user must fail closed (401) in dev/test with no demo-user-id fallback."""
    for env_mode in ("test", "development"):
        monkeypatch.setenv("ENVIRONMENT", env_mode)

        # 1. Missing Authorization header
        for path in ("/api/v1/users/me", "/api/v1/bookings/my-bookings", "/api/v1/admin/overview"):
            res = await async_client.get(path)
            assert res.status_code == 401, f"{env_mode} allowed unauthenticated {path}: {res.status_code}"

        # 2. Forged/malformed Bearer token
        bad_headers = {"Authorization": "Bearer totally-invalid-token"}
        res_bad = await async_client.get("/api/v1/users/me", headers=bad_headers)
        assert res_bad.status_code == 401

        # 3. Expired JWT token
        expired_token = create_access_token(
            {"uid": "expired_uid", "email": "expired@example.com", "role": "user"},
            expires_delta=timedelta(minutes=-5),
        )
        res_exp = await async_client.get(
            "/api/v1/users/me",
            headers={"Authorization": f"Bearer {expired_token}"},
        )
        assert res_exp.status_code == 401


@pytest.mark.asyncio
async def test_valid_jwt_and_firebase_id_token_still_authenticate(
    async_client: AsyncClient, monkeypatch
):
    """Valid backend JWTs and valid Firebase ID tokens continue authenticating cleanly."""
    # Backend JWT flow via /auth/register
    create_res = await async_client.post(
        "/api/v1/auth/register",
        json={
            "email": "sec03_jwt@example.com",
            "password": "Sec03JwtPass!123",
            "full_name": "SEC03 JWT User",
        },
    )
    assert create_res.status_code == 200
    jwt_token = create_res.json()["access_token"]
    expected_uid = create_res.json()["user"]["firebase_uid"]
    me_jwt = await async_client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {jwt_token}"})
    assert me_jwt.status_code == 200
    assert me_jwt.json()["firebase_uid"] == expected_uid

    # Firebase ID token verification fallback flow (mocked verify_id_token)
    monkeypatch.setattr(
        "app.core.security.auth.verify_id_token",
        lambda token: (
            {
                "uid": "sec03_fb_uid",
                "email": "sec03_fb@example.com",
                "email_verified": True,
            }
            if token == "valid-fb-id-token"
            else (_ for _ in ()).throw(ValueError("bad"))
        ),
    )
    fb_user_res = await async_client.post(
        "/api/v1/users/",
        headers={"Authorization": "Bearer valid-fb-id-token"},
        json={
            "firebase_uid": "sec03_fb_uid",
            "email": "sec03_fb@example.com",
            "full_name": "SEC03 Firebase User",
        },
    )
    assert fb_user_res.status_code == 200

    me_fb = await async_client.get("/api/v1/users/me", headers={"Authorization": "Bearer valid-fb-id-token"})
    assert me_fb.status_code == 200
    assert me_fb.json()["firebase_uid"] == "sec03_fb_uid"


@pytest.mark.asyncio
async def test_cors_blocks_disallowed_origins_and_allows_configured_origins(async_client: AsyncClient):
    """Disallowed external origins must not receive wildcard or reflected CORS allow headers."""
    # Disallowed origin on live app (test env)
    evil_preflight = await async_client.options(
        "/health",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert evil_preflight.headers.get("access-control-allow-origin") is None

    evil_get = await async_client.get("/health", headers={"Origin": "https://evil.example"})
    assert evil_get.headers.get("access-control-allow-origin") is None

    # Localhost allowed in non-production dev/test mode when ALLOWED_ORIGINS is empty
    local_preflight = await async_client.options(
        "/health",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert local_preflight.headers.get("access-control-allow-origin") == "http://localhost:5173"

    # Production CORS options reject wildcard '*' in Settings
    with pytest.raises(ValidationError, match="ALLOWED_ORIGINS"):
        Settings(
            _env_file=None,
            ENVIRONMENT="production",
            SECRET_KEY=secrets.token_urlsafe(48),
            DATABASE_URL="postgresql+asyncpg://u:p@localhost:5432/turf",
            ALLOWED_ORIGINS="*",
        )

    # Explicit production origins allowlist
    prod_settings = Settings(
        _env_file=None,
        ENVIRONMENT="production",
        SECRET_KEY=secrets.token_urlsafe(48),
        DATABASE_URL="postgresql+asyncpg://u:p@localhost:5432/turf",
        ALLOWED_ORIGINS="https://app.turf.example, https://owner.turf.example/",
    )
    prod_cors = build_cors_options(prod_settings)
    assert prod_cors["allow_origins"] == ["https://app.turf.example", "https://owner.turf.example"]
    assert prod_cors["allow_origin_regex"] is None

    test_prod_app = FastAPI()
    test_prod_app.add_middleware(CORSMiddleware, **prod_cors)

    @test_prod_app.get("/ping")
    def _ping():
        return {"ok": True}

    async with AsyncClient(transport=ASGITransport(app=test_prod_app), base_url="http://test") as client:
        allowed_res = await client.get("/ping", headers={"Origin": "https://app.turf.example"})
        assert allowed_res.headers.get("access-control-allow-origin") == "https://app.turf.example"

        blocked_localhost = await client.get("/ping", headers={"Origin": "http://localhost:5173"})
        assert blocked_localhost.headers.get("access-control-allow-origin") is None

        blocked_evil = await client.get("/ping", headers={"Origin": "https://evil.example"})
        assert blocked_evil.headers.get("access-control-allow-origin") is None


@pytest.mark.asyncio
async def test_system_migrate_and_seed_endpoints_removed(async_client: AsyncClient):
    """Unauthenticated /api/v1/system/migrate and /system/seed endpoints must not be exposed."""
    for method in ("get", "post"):
        for path in ("/api/v1/system/migrate", "/api/v1/system/seed"):
            res = await getattr(async_client, method)(path)
            assert res.status_code == 404, f"{method.upper()} {path} returned {res.status_code}"
