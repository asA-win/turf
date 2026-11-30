import asyncio
import logging
from datetime import datetime, timedelta, timezone

import pytest
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.api_v1.endpoints import auth as auth_endpoint
from app.core.config import Settings
from app.db.models import OTPCode


def _configure_mock_sms(monkeypatch, captured_codes: list[str], *, succeed: bool = True, gateway: str = "twilio"):
    if gateway == "fast2sms":
        monkeypatch.delenv("TWILIO_ACCOUNT_SID", raising=False)
        monkeypatch.delenv("TWILIO_AUTH_TOKEN", raising=False)
        monkeypatch.delenv("TWILIO_PHONE_NUMBER", raising=False)
        monkeypatch.setenv("FAST2SMS_API_KEY", "test_fast2sms_key")
    else:
        monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC_test_sid")
        monkeypatch.setenv("TWILIO_AUTH_TOKEN", "test_auth_token")
        monkeypatch.setenv("TWILIO_PHONE_NUMBER", "+15005550006")

    async def _fake_dispatch(phone_number: str, otp_code: str):
        captured_codes.append(otp_code)
        if succeed:
            return True, gateway, None
        return False, gateway, "Mock SMS delivery failure"

    monkeypatch.setattr(auth_endpoint, "dispatch_sms_to_phone", _fake_dispatch)


def _clear_sms_env(monkeypatch):
    for key in (
        "TWILIO_ACCOUNT_SID",
        "TWILIO_AUTH_TOKEN",
        "TWILIO_PHONE_NUMBER",
        "FAST2SMS_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)


def test_production_rejects_allow_dev_otp(monkeypatch):
    monkeypatch.setenv("ALLOW_DEV_OTP", "true")
    with pytest.raises(ValidationError):
        Settings(
            ENVIRONMENT="production",
            SECRET_KEY="s" * 48,
            DATABASE_URL="postgresql+asyncpg://user:pass@localhost:5432/turf",
            ALLOWED_ORIGINS="https://app.example.com",
            ALLOW_DEV_OTP=True,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_code", ["123456", "1234"])
async def test_hardcoded_otp_codes_rejected_everywhere(
    async_client: AsyncClient, monkeypatch, bad_code: str
):
    # Even if ALLOW_DEV_OTP=true in local dev/test, hardcoded backdoor codes must NEVER pass.
    monkeypatch.setenv("ALLOW_DEV_OTP", "true")
    monkeypatch.setattr(auth_endpoint.settings, "ALLOW_DEV_OTP", True)

    phone = "+919800001111"
    await async_client.post(
        "/api/v1/auth/register",
        json={
            "name": "No Backdoor",
            "email": f"nobackdoor_{bad_code}@example.com",
            "phone": phone if bad_code == "123456" else "+919800001112",
            "password": "InitialPassword123",
        },
    )

    target_phone = phone if bad_code == "123456" else "+919800001112"

    # Attempt verify-otp without or with an issued challenge using hardcoded code
    await async_client.post("/api/v1/auth/send-otp", json={"identifier": target_phone})
    verify_res = await async_client.post(
        "/api/v1/auth/verify-otp",
        json={"identifier": target_phone, "code": bad_code},
    )
    assert verify_res.status_code == 400

    # Reset-password must also reject hardcoded backdoors even when SMS gateway is mocked
    captured: list[str] = []
    _configure_mock_sms(monkeypatch, captured)
    forgot_res = await async_client.post(
        "/api/v1/auth/forgot-password",
        json={"identifier": target_phone},
    )
    assert forgot_res.status_code == 200
    assert captured and captured[0] != bad_code

    reset_res = await async_client.post(
        "/api/v1/auth/reset-password",
        json={
            "identifier": target_phone,
            "code": bad_code,
            "new_password": "ShouldNotChange123",
        },
    )
    assert reset_res.status_code == 400


@pytest.mark.asyncio
async def test_otp_hashed_storage_and_secrecy_in_logs_and_responses(
    async_client: AsyncClient, test_engine, monkeypatch, caplog
):
    captured: list[str] = []
    _configure_mock_sms(monkeypatch, captured)
    phone = "+919800002222"

    with caplog.at_level(logging.DEBUG):
        send_res = await async_client.post(
            "/api/v1/auth/send-otp",
            json={"identifier": phone},
        )
    assert send_res.status_code == 200
    payload = send_res.json()
    assert "otp" not in payload
    assert "dev_mode" not in payload
    assert len(captured) == 1
    issued_code = captured[0]
    assert len(issued_code) == 6 and issued_code.isdigit()

    # Plaintext OTP must not appear in server logs
    combined_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert issued_code not in combined_logs

    # DB must hold keyed HMAC-SHA256 digest, never plaintext code
    async_session = async_sessionmaker(test_engine, expire_on_commit=False)
    async with async_session() as session:
        res = await session.execute(
            select(OTPCode).where(OTPCode.identifier == phone, OTPCode.purpose == "login")
        )
        record = res.scalar_one()
        assert record.code.startswith("hmac-sha256$")
        assert issued_code not in record.code
        assert record.attempts == 0
        assert record.is_used is False

    # Production runtime check: send-otp must never enter dev_mode even if ALLOW_DEV_OTP were set
    _clear_sms_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setattr(auth_endpoint.settings, "ENVIRONMENT", "production")
    monkeypatch.setenv("ALLOW_DEV_OTP", "true")
    monkeypatch.setattr(auth_endpoint.settings, "ALLOW_DEV_OTP", True)

    prod_res = await async_client.post(
        "/api/v1/auth/send-otp",
        json={"identifier": "+919800002223"},
    )
    assert prod_res.status_code == 503
    assert "otp" not in prod_res.json()


@pytest.mark.asyncio
async def test_identifier_normalization_across_send_verify_and_reset(
    async_client: AsyncClient, monkeypatch
):
    captured: list[str] = []
    _configure_mock_sms(monkeypatch, captured)

    # Register user with normalized phone
    reg_res = await async_client.post(
        "/api/v1/auth/register",
        json={
            "name": "Norm User",
            "email": "normuser@example.com",
            "phone": "+919800003333",
            "password": "StartPassword123",
        },
    )
    assert reg_res.status_code == 200

    # Send OTP with spaces/no country code, verify with +91 format
    send_res = await async_client.post(
        "/api/v1/auth/send-otp",
        json={"identifier": " 9800003333 "},
    )
    assert send_res.status_code == 200
    verify_res = await async_client.post(
        "/api/v1/auth/verify-otp",
        json={"identifier": "+919800003333", "code": captured[-1]},
    )
    assert verify_res.status_code == 200

    # Forgot password with +91 and spaces, reset with 10-digit format
    forgot_res = await async_client.post(
        "/api/v1/auth/forgot-password",
        json={"identifier": "+91 9800003333"},
    )
    assert forgot_res.status_code == 200
    assert "otp" not in forgot_res.json()

    reset_res = await async_client.post(
        "/api/v1/auth/reset-password",
        json={
            "identifier": "9800003333",
            "code": captured[-1],
            "new_password": "NormalizedReset123",
        },
    )
    assert reset_res.status_code == 200


@pytest.mark.asyncio
async def test_otp_expiry_attempt_lockout_and_send_rate_limit(
    async_client: AsyncClient, test_engine, monkeypatch
):
    captured: list[str] = []
    _configure_mock_sms(monkeypatch, captured)
    phone_exp = "+919800004444"

    # 1. Expiry enforcement
    send_exp = await async_client.post("/api/v1/auth/send-otp", json={"identifier": phone_exp})
    assert send_exp.status_code == 200
    exp_code = captured[-1]

    async_session = async_sessionmaker(test_engine, expire_on_commit=False)
    async with async_session() as session:
        await session.execute(
            update(OTPCode)
            .where(OTPCode.identifier == phone_exp, OTPCode.purpose == "login")
            .values(expires_at=datetime.now(timezone.utc) - timedelta(minutes=1))
        )
        await session.commit()

    verify_exp = await async_client.post(
        "/api/v1/auth/verify-otp",
        json={"identifier": phone_exp, "code": exp_code},
    )
    assert verify_exp.status_code == 400

    # 2. Send cooldown rate limit (60s)
    phone_rate = "+919800004445"
    first_send = await async_client.post("/api/v1/auth/send-otp", json={"identifier": phone_rate})
    assert first_send.status_code == 200
    second_send = await async_client.post("/api/v1/auth/send-otp", json={"identifier": phone_rate})
    assert second_send.status_code == 429

    # 3. Attempt limit (5 incorrect attempts triggers 15-minute lockout -> 429)
    valid_code = captured[-1]
    wrong_code = "000000" if valid_code != "000000" else "999999"
    for attempt in range(4):
        res = await async_client.post(
            "/api/v1/auth/verify-otp",
            json={"identifier": phone_rate, "code": wrong_code},
        )
        assert res.status_code == 400, f"Attempt {attempt + 1} expected 400, got {res.status_code}"

    # 5th incorrect attempt enforces lockout
    lock_res = await async_client.post(
        "/api/v1/auth/verify-otp",
        json={"identifier": phone_rate, "code": wrong_code},
    )
    assert lock_res.status_code == 429

    # Even the valid code is blocked while locked out, and send-otp is also blocked
    locked_valid = await async_client.post(
        "/api/v1/auth/verify-otp",
        json={"identifier": phone_rate, "code": valid_code},
    )
    assert locked_valid.status_code == 429

    locked_resend = await async_client.post(
        "/api/v1/auth/send-otp",
        json={"identifier": phone_rate},
    )
    assert locked_resend.status_code == 429


@pytest.mark.asyncio
async def test_email_reset_fails_closed_and_sms_provider_failures_never_expose_otp(
    async_client: AsyncClient, test_engine, monkeypatch
):
    # Register a user with both email and phone
    reg_res = await async_client.post(
        "/api/v1/auth/register",
        json={
            "name": "Provider Test",
            "email": "providerfail@example.com",
            "phone": "+919800005555",
            "password": "OldPassword123",
        },
    )
    assert reg_res.status_code == 200

    # Email OTP & Email forgot-password must fail closed with HTTP 503
    email_send = await async_client.post(
        "/api/v1/auth/send-otp",
        json={"identifier": "providerfail@example.com"},
    )
    assert email_send.status_code == 503

    email_forgot = await async_client.post(
        "/api/v1/auth/forgot-password",
        json={"identifier": "providerfail@example.com"},
    )
    assert email_forgot.status_code == 503

    # Phone forgot-password & send-otp without any SMS gateway configured -> 503
    _clear_sms_env(monkeypatch)
    no_gw_send = await async_client.post(
        "/api/v1/auth/send-otp",
        json={"identifier": "+919800005555"},
    )
    assert no_gw_send.status_code == 503
    no_gw_forgot = await async_client.post(
        "/api/v1/auth/forgot-password",
        json={"identifier": "+919800005555"},
    )
    assert no_gw_forgot.status_code == 503

    # SMS dispatch failure -> HTTP 502, no OTP leaked, challenge invalidated
    captured: list[str] = []
    _configure_mock_sms(monkeypatch, captured, succeed=False, gateway="twilio")
    failed_forgot = await async_client.post(
        "/api/v1/auth/forgot-password",
        json={"identifier": "+919800005555"},
    )
    assert failed_forgot.status_code == 502
    assert "otp" not in failed_forgot.json()

    # Even if attacker somehow saw the failed code, it must have been marked is_used=True
    reset_with_failed = await async_client.post(
        "/api/v1/auth/reset-password",
        json={
            "identifier": "+919800005555",
            "code": captured[-1],
            "new_password": "ShouldNotWork123",
        },
    )
    assert reset_with_failed.status_code == 400


@pytest.mark.asyncio
async def test_cross_purpose_isolation_and_fast2sms_reset_success(
    async_client: AsyncClient, monkeypatch, caplog
):
    captured: list[str] = []
    _configure_mock_sms(monkeypatch, captured, succeed=True, gateway="fast2sms")
    phone = "+919800006666"

    await async_client.post(
        "/api/v1/auth/register",
        json={
            "name": "Fast2SMS Customer",
            "email": "fast2sms@example.com",
            "phone": phone,
            "password": "BeforeResetPassword123",
        },
    )

    # Issue a login OTP and ensure it cannot be used to reset password
    login_send = await async_client.post("/api/v1/auth/send-otp", json={"identifier": phone})
    assert login_send.status_code == 200
    login_otp = captured[-1]

    cross_reset = await async_client.post(
        "/api/v1/auth/reset-password",
        json={
            "identifier": phone,
            "code": login_otp,
            "new_password": "CrossPurposeFail123",
        },
    )
    assert cross_reset.status_code == 400

    # Now issue forgot-password OTP via mocked Fast2SMS
    with caplog.at_level(logging.DEBUG):
        forgot_res = await async_client.post(
            "/api/v1/auth/forgot-password",
            json={"identifier": phone},
        )
    assert forgot_res.status_code == 200
    assert "otp" not in forgot_res.json()
    reset_otp = captured[-1]
    assert reset_otp not in "\n".join(rec.getMessage() for rec in caplog.records)

    # Complete password reset and log in with new password
    reset_res = await async_client.post(
        "/api/v1/auth/reset-password",
        json={
            "identifier": phone,
            "code": reset_otp,
            "new_password": "Fast2SmsResetPass123",
        },
    )
    assert reset_res.status_code == 200

    login_res = await async_client.post(
        "/api/v1/auth/login",
        json={"email": "fast2sms@example.com", "password": "Fast2SmsResetPass123"},
    )
    assert login_res.status_code == 200
    assert "access_token" in login_res.json()


@pytest.mark.asyncio
async def test_concurrent_wrong_otp_attempts_cannot_bypass_five_attempt_lockout(
    async_client: AsyncClient, test_engine, monkeypatch
):
    captured: list[str] = []
    _configure_mock_sms(monkeypatch, captured)
    phone = "+919800007777"

    send_res = await async_client.post("/api/v1/auth/send-otp", json={"identifier": phone})
    assert send_res.status_code == 200
    valid_code = captured[-1]
    wrong_code = "000000" if valid_code != "000000" else "999999"

    responses = await asyncio.gather(
        *[
            async_client.post(
                "/api/v1/auth/verify-otp",
                json={"identifier": phone, "code": wrong_code},
            )
            for _ in range(12)
        ]
    )
    statuses = [r.status_code for r in responses]
    assert all(code in (400, 429) for code in statuses)
    assert statuses.count(400) == 4
    assert statuses.count(429) == 8

    async_session = async_sessionmaker(test_engine, expire_on_commit=False)
    async with async_session() as session:
        res = await session.execute(
            select(OTPCode).where(OTPCode.identifier == phone, OTPCode.purpose == "login")
        )
        record = res.scalar_one()
        assert record.attempts == 5
        assert record.is_used is True
        assert record.locked_until is not None

    # Submitting even the real OTP after lockout must be rejected with 429
    valid_after_lock = await async_client.post(
        "/api/v1/auth/verify-otp",
        json={"identifier": phone, "code": valid_code},
    )
    assert valid_after_lock.status_code == 429


@pytest.mark.asyncio
async def test_concurrent_valid_otp_cannot_be_redeemed_twice(
    async_client: AsyncClient, monkeypatch
):
    captured: list[str] = []
    _configure_mock_sms(monkeypatch, captured)
    phone = "+919800007778"

    send_res = await async_client.post("/api/v1/auth/send-otp", json={"identifier": phone})
    assert send_res.status_code == 200
    valid_code = captured[-1]

    responses = await asyncio.gather(
        *[
            async_client.post(
                "/api/v1/auth/verify-otp",
                json={"identifier": phone, "code": valid_code},
            )
            for _ in range(10)
        ]
    )
    statuses = [r.status_code for r in responses]
    assert statuses.count(200) == 1
    assert statuses.count(400) == 9


@pytest.mark.asyncio
async def test_concurrent_reset_password_single_use_and_lockout(
    async_client: AsyncClient, test_engine, monkeypatch
):
    captured: list[str] = []
    _configure_mock_sms(monkeypatch, captured)
    phone = "+919800007779"

    reg_res = await async_client.post(
        "/api/v1/auth/register",
        json={
            "name": "Concurrent Reset User",
            "email": "concreset@example.com",
            "phone": phone,
            "password": "StartPassword123",
        },
    )
    assert reg_res.status_code == 200

    # 1. Parallel valid reset attempts: only 1 succeeds
    forgot_1 = await async_client.post("/api/v1/auth/forgot-password", json={"identifier": phone})
    assert forgot_1.status_code == 200
    valid_reset_otp = captured[-1]

    reset_responses = await asyncio.gather(
        *[
            async_client.post(
                "/api/v1/auth/reset-password",
                json={
                    "identifier": phone,
                    "code": valid_reset_otp,
                    "new_password": "ParallelReset123",
                },
            )
            for _ in range(10)
        ]
    )
    reset_statuses = [r.status_code for r in reset_responses]
    assert reset_statuses.count(200) == 1
    assert reset_statuses.count(400) == 9

    # Clear cooldown to test parallel wrong attempts on reset-password
    async_session = async_sessionmaker(test_engine, expire_on_commit=False)
    async with async_session() as session:
        await session.execute(
            update(OTPCode)
            .where(OTPCode.identifier == phone, OTPCode.purpose == "password_reset")
            .values(created_at=datetime.utcnow() - timedelta(minutes=2))
        )
        await session.commit()

    forgot_2 = await async_client.post("/api/v1/auth/forgot-password", json={"identifier": phone})
    assert forgot_2.status_code == 200
    valid_reset_otp_2 = captured[-1]
    wrong_code = "111111" if valid_reset_otp_2 != "111111" else "222222"

    wrong_responses = await asyncio.gather(
        *[
            async_client.post(
                "/api/v1/auth/reset-password",
                json={
                    "identifier": phone,
                    "code": wrong_code,
                    "new_password": "ShouldNotWork123",
                },
            )
            for _ in range(10)
        ]
    )
    wrong_statuses = [r.status_code for r in wrong_responses]
    assert wrong_statuses.count(400) == 4
    assert wrong_statuses.count(429) == 6

    valid_after_lock = await async_client.post(
        "/api/v1/auth/reset-password",
        json={
            "identifier": phone,
            "code": valid_reset_otp_2,
            "new_password": "StillLockedOut123",
        },
    )
    assert valid_after_lock.status_code == 429


@pytest.mark.asyncio
async def test_file_sqlite_concurrent_otp_verification_multi_connection(tmp_path, monkeypatch):
    """Verify atomic OTP attempt limits and single redemption using separate SQLite connections (no StaticPool)."""
    from httpx import ASGITransport
    from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
    from sqlalchemy.orm import sessionmaker
    from main import app
    from app.db.session import Base, get_db

    db_file = tmp_path / "concurrent_otp.db"
    file_engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 15},
    )
    async with file_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    FileSessionLocal = sessionmaker(file_engine, class_=AsyncSession, expire_on_commit=False)

    async def override_file_db():
        async with FileSessionLocal() as session:
            yield session

    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_file_db
    try:
        captured: list[str] = []
        _configure_mock_sms(monkeypatch, captured)
        phone = "+919800008888"

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            send_res = await client.post("/api/v1/auth/send-otp", json={"identifier": phone})
            assert send_res.status_code == 200
            valid_code = captured[-1]

            # 10 concurrent valid requests on independent file DB connections -> strictly 1 succeeds
            results = await asyncio.gather(
                *[
                    client.post(
                        "/api/v1/auth/verify-otp",
                        json={"identifier": phone, "code": valid_code},
                    )
                    for _ in range(10)
                ]
            )
            codes = [r.status_code for r in results]
            assert codes.count(200) == 1
            assert codes.count(400) == 9
    finally:
        if previous_override is not None:
            app.dependency_overrides[get_db] = previous_override
        else:
            app.dependency_overrides.pop(get_db, None)
        await file_engine.dispose()
