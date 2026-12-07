import hashlib
import hmac
import json
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.core.security import create_access_token
from app.db.models import (
    Booking,
    BookingAllocation,
    Offer,
    OwnerPayoutAccount,
    Payment,
    Refund,
    Slot,
    Tournament,
    TournamentRegistration,
    Turf,
    User,
    Wallet,
    WalletTransaction,
)
from app.services.payment_gateway import (
    GatewayAccountResult,
    GatewayError,
    GatewayOrderResult,
    GatewayPaymentResult,
    GatewayRefundResult,
    GatewayTransferResult,
    RazorpayGateway,
)


async def _seed_marketplace(test_engine):
    SessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    async with SessionLocal() as db:
        admin = User(firebase_uid="uid_pay_admin", email="payadmin@test.com", full_name="Pay Admin", role="admin", owner_status="approved", is_verified=True)
        owner = User(firebase_uid="uid_pay_owner", email="payowner@test.com", full_name="Pay Owner", role="owner", owner_status="approved", is_verified=True, business_name="Arena Corp")
        cust1 = User(firebase_uid="uid_pay_c1", email="payc1@test.com", full_name="Cust One", role="user", is_verified=True)
        cust2 = User(firebase_uid="uid_pay_c2", email="payc2@test.com", full_name="Cust Two", role="user", is_verified=True)
        db.add_all([admin, owner, cust1, cust2])
        await db.flush()

        turf = Turf(
            name="Prime Arena",
            location="Indiranagar, Bengaluru",
            price_per_hour=Decimal("1000.00"),
            currency="INR",
            owner_id=owner.id,
            status="approved",
        )
        db.add(turf)
        await db.flush()

        now = datetime.utcnow()
        slot_far = Slot(turf_id=turf.id, start_time=now + timedelta(hours=24), end_time=now + timedelta(hours=25), capacity=1)
        slot_mid = Slot(turf_id=turf.id, start_time=now + timedelta(hours=5), end_time=now + timedelta(hours=6), capacity=1)
        slot_near = Slot(turf_id=turf.id, start_time=now + timedelta(minutes=30), end_time=now + timedelta(minutes=90), capacity=1)
        db.add_all([slot_far, slot_mid, slot_near])

        offer = Offer(
            code="SAVE100",
            title="Flat 100 Off",
            description="Save 100 on 500+",
            discount_value=Decimal("100.00"),
            discount_type="flat",
            min_booking_amount=Decimal("500.00"),
            is_active=True,
        )
        db.add(offer)
        await db.commit()
        return {
            "admin_id": admin.id,
            "admin_tok": create_access_token({"uid": admin.firebase_uid, "user_id": admin.id, "role": "admin"}),
            "owner_id": owner.id,
            "owner_tok": create_access_token({"uid": owner.firebase_uid, "user_id": owner.id, "role": "owner"}),
            "cust1_id": cust1.id,
            "cust1_tok": create_access_token({"uid": cust1.firebase_uid, "user_id": cust1.id, "role": "user"}),
            "cust2_id": cust2.id,
            "cust2_tok": create_access_token({"uid": cust2.firebase_uid, "user_id": cust2.id, "role": "user"}),
            "turf_id": turf.id,
            "slot_far_id": slot_far.id,
            "slot_mid_id": slot_mid.id,
            "slot_near_id": slot_near.id,
        }


def _sign_webhook(body_bytes: bytes, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()


@pytest.mark.asyncio
async def test_gateway_booking_webhook_verify_and_commission_snapshot(async_client, test_engine, monkeypatch):
    ctx = await _seed_marketplace(test_engine)
    monkeypatch.setattr(settings, "RAZORPAY_KEY_ID", "rzp_test_123")
    monkeypatch.setattr(settings, "RAZORPAY_KEY_SECRET", "secret_test_123")
    monkeypatch.setattr(settings, "RAZORPAY_WEBHOOK_SECRET", "whsec_test_123")

    async def fake_create_order(self, *, amount, currency, receipt, notes=None, transfers=None):
        return GatewayOrderResult(provider="razorpay", order_id="order_test_001", amount_minor=int(amount * 100), currency=currency, status="created", checkout_key="rzp_test_123")

    async def fake_fetch_payment(self, payment_id):
        return GatewayPaymentResult(provider="razorpay", payment_id=payment_id, order_id="order_test_001", amount_minor=90000, currency="INR", status="captured", fee_minor=1800, tax_minor=324, method="upi")

    monkeypatch.setattr(RazorpayGateway, "create_order", fake_create_order)
    monkeypatch.setattr(RazorpayGateway, "fetch_payment", fake_fetch_payment)

    # 1. Initiate booking with coupon SAVE100 (1000 - 100 = 900)
    init_res = await async_client.post(
        "/api/v1/payments/bookings/initiate",
        json={"turf_id": ctx["turf_id"], "slot_id": ctx["slot_far_id"], "coupon_code": "SAVE100", "idempotency_key": "idem_bk_1"},
        headers={"Authorization": f"Bearer {ctx['cust1_tok']}"},
    )
    assert init_res.status_code == 200, init_res.text
    data = init_res.json()
    assert data["order_id"] == "order_test_001"
    assert data["amount"] == 900.0
    assert data["booking_status"] == "pending_payment"

    # 2. Invalid webhook signature is rejected
    bad_wh = await async_client.post(
        "/api/v1/webhooks/razorpay",
        content=b'{"event":"payment.captured"}',
        headers={"X-Razorpay-Signature": "bad_sig"},
    )
    assert bad_wh.status_code == 400

    # 3. Valid webhook confirms payment & booking
    wh_payload = json.dumps({
        "event": "payment.captured",
        "payload": {"payment": {"entity": {"id": "pay_test_001", "order_id": "order_test_001", "amount": 90000, "currency": "INR", "status": "captured", "fee": 1800, "tax": 324, "method": "upi"}}},
    }).encode("utf-8")
    wh_sig = _sign_webhook(wh_payload, "whsec_test_123")
    wh_res = await async_client.post(
        "/api/v1/webhooks/razorpay",
        content=wh_payload,
        headers={"X-Razorpay-Signature": wh_sig, "X-Razorpay-Event-Id": "evt_001"},
    )
    assert wh_res.status_code == 200
    assert wh_res.json()["status"] == "processed"

    # 4. Duplicate webhook is ignored idempotently
    dup_res = await async_client.post(
        "/api/v1/webhooks/razorpay",
        content=wh_payload,
        headers={"X-Razorpay-Signature": wh_sig, "X-Razorpay-Event-Id": "evt_001"},
    )
    assert dup_res.status_code == 200
    assert dup_res.json()["status"] == "duplicate_ignored"

    # 5. Verify owner earnings & commission snapshot (10% of 900 = 90; owner = 810; gateway fee not silently deducted)
    earn_res = await async_client.get("/api/v1/owner/earnings", headers={"Authorization": f"Bearer {ctx['owner_tok']}"})
    assert earn_res.status_code == 200
    earn = earn_res.json()
    assert earn["total_booking_revenue"] == 900.0
    assert earn["platform_commission_deducted"] == 90.0
    assert earn["gateway_fees_allocated"] == 0.0
    assert earn["net_owner_earnings"] == 810.0

    # 6. Admin changes commission to 20% -> historical allocation remains 10% (90 / 810)
    cfg_res = await async_client.post(
        "/api/v1/admin/payments/commission-configs",
        json={"scope": "platform", "commission_rate": 20.0},
        headers={"Authorization": f"Bearer {ctx['admin_tok']}"},
    )
    assert cfg_res.status_code == 200
    earn_after = (await async_client.get("/api/v1/owner/earnings", headers={"Authorization": f"Bearer {ctx['owner_tok']}"})).json()
    assert earn_after["net_owner_earnings"] == 810.0
    assert earn_after["current_commission_rate"] == 20.0


@pytest.mark.asyncio
async def test_incorrect_amount_and_failed_payment_releases_lock(async_client, test_engine, monkeypatch):
    ctx = await _seed_marketplace(test_engine)
    monkeypatch.setattr(settings, "RAZORPAY_KEY_ID", "rzp_test_123")
    monkeypatch.setattr(settings, "RAZORPAY_KEY_SECRET", "secret_test_123")

    async def fake_create_order(self, *, amount, currency, receipt, notes=None, transfers=None):
        return GatewayOrderResult(provider="razorpay", order_id="order_amt_1", amount_minor=int(amount * 100), currency=currency, status="created")

    async def fake_fetch_wrong_amount(self, payment_id):
        return GatewayPaymentResult(provider="razorpay", payment_id=payment_id, order_id="order_amt_1", amount_minor=100, currency="INR", status="captured")

    monkeypatch.setattr(RazorpayGateway, "create_order", fake_create_order)
    monkeypatch.setattr(RazorpayGateway, "fetch_payment", fake_fetch_wrong_amount)

    init_res = await async_client.post(
        "/api/v1/payments/bookings/initiate",
        json={"turf_id": ctx["turf_id"], "slot_id": ctx["slot_far_id"], "idempotency_key": "idem_wrong_amt"},
        headers={"Authorization": f"Bearer {ctx['cust1_tok']}"},
    )
    pay_id = init_res.json()["payment_id"]
    sig = hmac.new(b"secret_test_123", b"order_amt_1|pay_wrong_1", hashlib.sha256).hexdigest()

    verify_res = await async_client.post(
        "/api/v1/payments/verify",
        json={"payment_id": pay_id, "razorpay_order_id": "order_amt_1", "razorpay_payment_id": "pay_wrong_1", "razorpay_signature": sig},
        headers={"Authorization": f"Bearer {ctx['cust1_tok']}"},
    )
    assert verify_res.status_code == 400
    assert "amount mismatch" in verify_res.json()["detail"].lower()

    # Fail endpoint releases lock
    fail_res = await async_client.post(
        f"/api/v1/payments/{pay_id}/fail",
        json={"reason": "User cancelled"},
        headers={"Authorization": f"Bearer {ctx['cust1_tok']}"},
    )
    assert fail_res.status_code == 200
    assert fail_res.json()["status"] == "failed"


@pytest.mark.asyncio
async def test_wallet_ledger_and_cancellation_refunds(async_client, test_engine, monkeypatch):
    ctx = await _seed_marketplace(test_engine)

    # New wallet starts at 0.00 (no hardcoded 500)
    w_res = await async_client.get("/api/v1/users/wallet", headers={"Authorization": f"Bearer {ctx['cust1_tok']}"})
    assert w_res.status_code == 200
    assert float(w_res.json()["balance"]) == 0.0

    # Admin credits 2500
    cr_res = await async_client.post(
        "/api/v1/users/wallet/add-money",
        params={"amount": 2500, "target_user_id": ctx["cust1_id"], "reason": "Test credit"},
        headers={"Authorization": f"Bearer {ctx['admin_tok']}"},
    )
    assert cr_res.status_code == 200
    assert float(cr_res.json()["balance"]) == 2500.0

    # Book far slot (>12h) with wallet -> cancel -> 100% refund
    bk_far = await async_client.post(
        "/api/v1/payments/bookings/initiate",
        json={"turf_id": ctx["turf_id"], "slot_id": ctx["slot_far_id"], "use_wallet": True, "idempotency_key": "idem_w_far"},
        headers={"Authorization": f"Bearer {ctx['cust1_tok']}"},
    )
    assert bk_far.status_code == 200
    c_far = await async_client.post(
        f"/api/v1/bookings/{bk_far.json()['booking_id']}/cancel",
        headers={"Authorization": f"Bearer {ctx['cust1_tok']}"},
    )
    assert c_far.status_code == 200
    assert c_far.json()["refund_percentage"] == 100.0
    assert c_far.json()["refund_amount"] == 1000.0

    # Book mid slot (5h -> 2h..12h) with wallet -> cancel -> 50% partial refund
    bk_mid = await async_client.post(
        "/api/v1/payments/bookings/initiate",
        json={"turf_id": ctx["turf_id"], "slot_id": ctx["slot_mid_id"], "use_wallet": True, "idempotency_key": "idem_w_mid"},
        headers={"Authorization": f"Bearer {ctx['cust1_tok']}"},
    )
    assert bk_mid.status_code == 200
    c_mid = await async_client.post(
        f"/api/v1/bookings/{bk_mid.json()['booking_id']}/cancel",
        headers={"Authorization": f"Bearer {ctx['cust1_tok']}"},
    )
    assert c_mid.status_code == 200
    assert c_mid.json()["refund_percentage"] == 50.0
    assert c_mid.json()["refund_amount"] == 500.0
    assert c_mid.json()["penalty_amount"] == 500.0


@pytest.mark.asyncio
async def test_failed_gateway_refund_does_not_mark_completed(async_client, test_engine, monkeypatch):
    ctx = await _seed_marketplace(test_engine)
    monkeypatch.setattr(settings, "RAZORPAY_KEY_ID", "rzp_test_123")
    monkeypatch.setattr(settings, "RAZORPAY_KEY_SECRET", "secret_test_123")

    async def fake_order(self, *, amount, currency, receipt, notes=None, transfers=None):
        return GatewayOrderResult(provider="razorpay", order_id="order_rf_1", amount_minor=int(amount * 100), currency=currency, status="created")

    async def fake_fetch(self, payment_id):
        return GatewayPaymentResult(provider="razorpay", payment_id=payment_id, order_id="order_rf_1", amount_minor=100000, currency="INR", status="captured")

    async def fake_refund_fail(self, *, payment_id, amount, currency, notes=None, reverse_all_transfers=False):
        raise GatewayError("Gateway refund rejected", status_code=502)

    monkeypatch.setattr(RazorpayGateway, "create_order", fake_order)
    monkeypatch.setattr(RazorpayGateway, "fetch_payment", fake_fetch)
    monkeypatch.setattr(RazorpayGateway, "create_refund", fake_refund_fail)

    init_res = await async_client.post(
        "/api/v1/payments/bookings/initiate",
        json={"turf_id": ctx["turf_id"], "slot_id": ctx["slot_far_id"], "idempotency_key": "idem_rf_fail"},
        headers={"Authorization": f"Bearer {ctx['cust1_tok']}"},
    )
    pay_id = init_res.json()["payment_id"]
    booking_id = init_res.json()["booking_id"]
    sig = hmac.new(b"secret_test_123", b"order_rf_1|pay_rf_1", hashlib.sha256).hexdigest()
    await async_client.post(
        "/api/v1/payments/verify",
        json={"payment_id": pay_id, "razorpay_order_id": "order_rf_1", "razorpay_payment_id": "pay_rf_1", "razorpay_signature": sig},
        headers={"Authorization": f"Bearer {ctx['cust1_tok']}"},
    )

    c_res = await async_client.post(f"/api/v1/bookings/{booking_id}/cancel", headers={"Authorization": f"Bearer {ctx['cust1_tok']}"})
    assert c_res.status_code == 200
    assert c_res.json()["refund_status"] == "failed"


@pytest.mark.asyncio
async def test_owner_payout_verification_and_rbac(async_client, test_engine, monkeypatch):
    ctx = await _seed_marketplace(test_engine)

    # Unauthorized financial access checks
    assert (await async_client.get("/api/v1/admin/payments/overview", headers={"Authorization": f"Bearer {ctx['cust1_tok']}"})).status_code == 403
    assert (await async_client.get("/api/v1/admin/payments/overview", headers={"Authorization": f"Bearer {ctx['owner_tok']}"})).status_code == 403
    assert (await async_client.get("/api/v1/owner/earnings", headers={"Authorization": f"Bearer {ctx['cust1_tok']}"})).status_code == 403
    assert (await async_client.get("/api/v1/owner/payout-account", headers={"Authorization": f"Bearer {ctx['cust1_tok']}"})).status_code == 403

    # Unverified owner cannot receive payout
    bad_payout = await async_client.post(
        "/api/v1/admin/payments/payouts/initiate",
        json={"owner_id": ctx["owner_id"]},
        headers={"Authorization": f"Bearer {ctx['admin_tok']}"},
    )
    assert bad_payout.status_code == 400

    # Owner submits payout account -> verification_pending
    setup_res = await async_client.post(
        "/api/v1/owner/payout-account",
        json={"account_holder_name": "Pay Owner", "account_number": "123456789012", "ifsc_code": "HDFC0000240", "bank_name": "HDFC"},
        headers={"Authorization": f"Bearer {ctx['owner_tok']}"},
    )
    assert setup_res.status_code == 200
    assert setup_res.json()["verification_status"] == "verification_pending"
    assert setup_res.json()["payouts_enabled"] is False
    acc_id = setup_res.json()["id"]

    # Admin verifies payout account
    rev_res = await async_client.post(
        f"/api/v1/admin/payments/payout-accounts/{acc_id}/review",
        json={"verification_status": "verified"},
        headers={"Authorization": f"Bearer {ctx['admin_tok']}"},
    )
    assert rev_res.status_code == 200
    assert rev_res.json()["payouts_enabled"] is True


@pytest.mark.asyncio
async def test_tournament_entry_payment_flow(async_client, test_engine, monkeypatch):
    ctx = await _seed_marketplace(test_engine)
    monkeypatch.setattr(settings, "RAZORPAY_KEY_ID", "rzp_test_123")
    monkeypatch.setattr(settings, "RAZORPAY_KEY_SECRET", "secret_test_123")

    async def fake_order(self, *, amount, currency, receipt, notes=None, transfers=None):
        return GatewayOrderResult(provider="razorpay", order_id="order_tourn_1", amount_minor=int(amount * 100), currency=currency, status="created")

    async def fake_fetch(self, payment_id):
        return GatewayPaymentResult(provider="razorpay", payment_id=payment_id, order_id="order_tourn_1", amount_minor=50000, currency="INR", status="captured")

    monkeypatch.setattr(RazorpayGateway, "create_order", fake_order)
    monkeypatch.setattr(RazorpayGateway, "fetch_payment", fake_fetch)

    t_res = await async_client.post(
        "/api/v1/tournaments/",
        json={"title": "Paid Cup", "entry_fee": 500.0, "total_teams": 8},
        headers={"Authorization": f"Bearer {ctx['owner_tok']}"},
    )
    assert t_res.status_code == 200
    tourn_id = t_res.json()["id"]

    # Direct unpaid registration rejected with 402
    direct_res = await async_client.post(
        f"/api/v1/tournaments/{tourn_id}/register",
        json={"team_name": "Free Riders", "captain_name": "Cap", "contact_phone": "+919999999999"},
        headers={"Authorization": f"Bearer {ctx['cust1_tok']}"},
    )
    assert direct_res.status_code == 402

    # Initiate paid registration
    init_res = await async_client.post(
        "/api/v1/payments/tournaments/initiate",
        json={"tournament_id": tourn_id, "team_name": "Paid Stars", "captain_name": "Cap", "contact_phone": "+919999999999"},
        headers={"Authorization": f"Bearer {ctx['cust1_tok']}"},
    )
    assert init_res.status_code == 200
    assert init_res.json()["registration_status"] == "Pending"

    sig = hmac.new(b"secret_test_123", b"order_tourn_1|pay_tourn_1", hashlib.sha256).hexdigest()
    ver_res = await async_client.post(
        "/api/v1/payments/verify",
        json={"payment_id": init_res.json()["payment_id"], "razorpay_order_id": "order_tourn_1", "razorpay_payment_id": "pay_tourn_1", "razorpay_signature": sig},
        headers={"Authorization": f"Bearer {ctx['cust1_tok']}"},
    )
    assert ver_res.status_code == 200
    assert ver_res.json()["status"] == "captured"


@pytest.mark.asyncio
async def test_controlled_simulation_mode_and_prod_guard(async_client, test_engine, monkeypatch):
    ctx = await _seed_marketplace(test_engine)
    monkeypatch.setattr(settings, "RAZORPAY_KEY_ID", None)
    monkeypatch.setattr(settings, "RAZORPAY_KEY_SECRET", None)
    monkeypatch.setattr(settings, "ALLOW_TEST_PAYMENT_SIMULATION", True)

    # 1. Initiate simulated booking payment
    init_res = await async_client.post(
        "/api/v1/payments/bookings/initiate",
        json={"turf_id": ctx["turf_id"], "slot_id": ctx["slot_far_id"], "idempotency_key": "idem_sim_1"},
        headers={"Authorization": f"Bearer {ctx['cust1_tok']}"},
    )
    assert init_res.status_code == 200, init_res.text
    assert init_res.json()["provider"] == "test_simulation"
    assert init_res.json()["order_id"].startswith("order_sim_")
    pay_id = init_res.json()["payment_id"]

    # 2. Simulate failure -> releases slot lock
    fail_res = await async_client.post(
        "/api/v1/payments/simulate",
        json={"payment_id": pay_id, "outcome": "failure", "reason": "Simulated card decline"},
        headers={"Authorization": f"Bearer {ctx['cust1_tok']}"},
    )
    assert fail_res.status_code == 200
    assert fail_res.json()["status"] == "failed"

    # 3. Re-initiate and simulate success -> confirms booking
    init_ok = await async_client.post(
        "/api/v1/payments/bookings/initiate",
        json={"turf_id": ctx["turf_id"], "slot_id": ctx["slot_far_id"], "idempotency_key": "idem_sim_2"},
        headers={"Authorization": f"Bearer {ctx['cust1_tok']}"},
    )
    assert init_ok.status_code == 200
    sim_ok = await async_client.post(
        "/api/v1/payments/simulate",
        json={"payment_id": init_ok.json()["payment_id"], "outcome": "success"},
        headers={"Authorization": f"Bearer {ctx['cust1_tok']}"},
    )
    assert sim_ok.status_code == 200
    assert sim_ok.json()["status"] == "captured"
    assert sim_ok.json()["simulated"] is True

    # 4. In production, simulation endpoint is strictly forbidden (403)
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    prod_res = await async_client.post(
        "/api/v1/payments/simulate",
        json={"payment_id": init_ok.json()["payment_id"], "outcome": "success"},
        headers={"Authorization": f"Bearer {ctx['cust1_tok']}"},
    )
    assert prod_res.status_code == 403
