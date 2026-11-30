import pytest
from httpx import AsyncClient


def _mock_sms_delivery(monkeypatch, captured_codes: list[str], *, succeed: bool = True, gateway: str = "twilio"):
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC_test_sid")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "test_auth_token")
    monkeypatch.setenv("TWILIO_PHONE_NUMBER", "+15005550006")

    async def _fake_dispatch(phone_number: str, otp_code: str):
        captured_codes.append(otp_code)
        if succeed:
            return True, gateway, None
        return False, gateway, "Mock SMS failure"

    monkeypatch.setattr("app.api.api_v1.endpoints.auth.dispatch_sms_to_phone", _fake_dispatch)


@pytest.mark.asyncio
async def test_send_and_verify_otp(async_client: AsyncClient, monkeypatch):
    captured_codes: list[str] = []
    _mock_sms_delivery(monkeypatch, captured_codes)

    # 1. Send OTP via SMS gateway (must not expose OTP in response)
    send_res = await async_client.post(
        "/api/v1/auth/send-otp",
        json={"identifier": "+919876543210"}
    )
    assert send_res.status_code == 200
    data = send_res.json()
    assert data["success"] is True
    assert "otp" not in data
    assert len(captured_codes) == 1
    otp_code = captured_codes[0]

    # 2. Verify OTP
    verify_res = await async_client.post(
        "/api/v1/auth/verify-otp",
        json={"identifier": "+919876543210", "code": otp_code}
    )
    assert verify_res.status_code == 200
    verify_data = verify_res.json()
    assert "access_token" in verify_data
    assert verify_data["token_type"] == "bearer"
    assert verify_data["user"]["phone"] == "+919876543210"

@pytest.mark.asyncio
async def test_forgot_and_reset_password(async_client: AsyncClient, monkeypatch):
    # Register a phone-enabled customer first
    reg_res = await async_client.post(
        "/api/v1/auth/register",
        json={
            "name": "Reset Customer",
            "email": "testreset@example.com",
            "phone": "+919876543219",
            "password": "OldSecretPassword123"
        }
    )
    assert reg_res.status_code == 200

    # Forgot password via SMS (mocked delivery, no OTP exposed in API response)
    captured_codes: list[str] = []
    _mock_sms_delivery(monkeypatch, captured_codes)
    forgot_res = await async_client.post(
        "/api/v1/auth/forgot-password",
        json={"identifier": "+919876543219"}
    )
    assert forgot_res.status_code == 200
    forgot_data = forgot_res.json()
    assert "otp" not in forgot_data
    assert len(captured_codes) == 1
    reset_otp = captured_codes[0]

    # Reset password
    reset_res = await async_client.post(
        "/api/v1/auth/reset-password",
        json={
            "identifier": "+919876543219",
            "code": reset_otp,
            "new_password": "NewSecretPassword123"
        }
    )
    assert reset_res.status_code == 200
    assert reset_res.json()["success"] is True

    # Login with new password
    login_res = await async_client.post(
        "/api/v1/auth/login",
        json={
            "email": "testreset@example.com",
            "password": "NewSecretPassword123"
        }
    )
    assert login_res.status_code == 200
    assert "access_token" in login_res.json()

@pytest.mark.asyncio
async def test_user_wallet_and_referral(async_client: AsyncClient):
    # Register customer
    res = await async_client.post(
        "/api/v1/auth/register",
        json={
            "name": "Wallet Customer",
            "email": "walletuser@example.com",
            "password": "WalletPassword123"
        }
    )
    assert res.status_code == 200
    token = res.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Fetch wallet
    wallet_res = await async_client.get("/api/v1/users/wallet", headers=headers)
    assert wallet_res.status_code == 200
    assert wallet_res.json()["balance"] >= 0

    # Add money without verified payment gateway or admin role -> blocked cleanly (403)
    topup_res = await async_client.post("/api/v1/users/wallet/add-money?amount=250", headers=headers)
    assert topup_res.status_code == 403

    # Referral info
    ref_res = await async_client.get("/api/v1/users/referral", headers=headers)
    assert ref_res.status_code == 200
    assert "referral_code" in ref_res.json()
