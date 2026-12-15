import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import sessionmaker

from app.core.security import create_access_token
from app.db.models import Booking, BookingAllocation, Payment, Slot, Turf, User, Wallet


async def _seed_venue_and_users(test_engine, *, price_per_hour: float = 1000.0):
    TestingSessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    async with TestingSessionLocal() as session:
        owner = User(
            firebase_uid="flex_owner_uid",
            email="flex_owner@turftest.com",
            full_name="Flex Owner",
            role="owner",
            owner_status="approved",
            is_verified=True,
        )
        user_a = User(
            firebase_uid="flex_user_a",
            email="flex_a@turftest.com",
            full_name="John Doe",
            role="user",
            is_verified=True,
        )
        user_b = User(
            firebase_uid="flex_user_b",
            email="flex_b@turftest.com",
            full_name="Jane Roe",
            role="user",
            is_verified=True,
        )
        admin = User(
            firebase_uid="flex_admin",
            email="flex_admin@turftest.com",
            full_name="Admin User",
            role="admin",
            is_verified=True,
        )
        session.add_all([owner, user_a, user_b, admin])
        await session.flush()

        turf = Turf(
            name="Flex Arena",
            location="Indiranagar, Bengaluru",
            price_per_hour=price_per_hour,
            owner_id=owner.id,
            status="approved",
        )
        session.add(turf)
        await session.flush()

        base_day = (datetime.utcnow() + timedelta(days=2)).replace(hour=0, minute=0, second=0, microsecond=0)
        slots = []
        for hour in range(6, 23):
            s = Slot(
                turf_id=turf.id,
                start_time=base_day.replace(hour=hour),
                end_time=base_day.replace(hour=hour) + timedelta(hours=1),
                is_booked=False,
                capacity=10,
                current_bookings=0,
            )
            session.add(s)
            slots.append(s)

        session.add_all([
            Wallet(user_id=user_a.id, balance=50000.0, coins=0),
            Wallet(user_id=user_b.id, balance=50000.0, coins=0),
        ])
        await session.commit()
        for obj in [owner, user_a, user_b, admin, turf, *slots]:
            await session.refresh(obj)

        return {
            "owner": owner,
            "user_a": user_a,
            "user_b": user_b,
            "admin": admin,
            "turf": turf,
            "slots": slots,
            "base_day": base_day,
            "owner_headers": {"Authorization": f"Bearer {create_access_token({'uid': owner.firebase_uid, 'sub': owner.email, 'role': 'owner'})}"},
            "user_a_headers": {"Authorization": f"Bearer {create_access_token({'uid': user_a.firebase_uid, 'sub': user_a.email, 'role': 'user'})}"},
            "user_b_headers": {"Authorization": f"Bearer {create_access_token({'uid': user_b.firebase_uid, 'sub': user_b.email, 'role': 'user'})}"},
            "admin_headers": {"Authorization": f"Bearer {create_access_token({'uid': admin.firebase_uid, 'sub': admin.email, 'role': 'admin'})}"},
        }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "duration_minutes,expected_price",
    [
        (60, 1000.0),
        (90, 1500.0),
        (120, 2000.0),
        (150, 2500.0),
        (180, 3000.0),
        (210, 3500.0),
        (240, 4000.0),
    ],
)
async def test_all_supported_booking_durations_and_pricing(
    async_client: AsyncClient, test_engine, duration_minutes: int, expected_price: float
):
    data = await _seed_venue_and_users(test_engine, price_per_hour=1000.0)
    turf = data["turf"]
    slot_6pm = next(s for s in data["slots"] if s.start_time.hour == 18)

    # Quote verification
    quote_res = await async_client.post(
        "/api/v1/payments/bookings/quote",
        json={"turf_id": turf.id, "duration_minutes": duration_minutes},
        headers=data["user_a_headers"],
    )
    assert quote_res.status_code == 200, quote_res.text
    assert quote_res.json()["final_payable_amount"] == expected_price

    # Initiate & confirm via wallet
    init_res = await async_client.post(
        "/api/v1/payments/bookings/initiate",
        json={
            "turf_id": turf.id,
            "slot_id": slot_6pm.id,
            "duration_minutes": duration_minutes,
            "use_wallet": True,
        },
        headers=data["user_a_headers"],
    )
    assert init_res.status_code == 200, init_res.text
    body = init_res.json()
    assert body["amount"] == expected_price
    assert body["booking_status"] == "confirmed"
    assert body["duration_minutes"] == duration_minutes

    TestingSessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    async with TestingSessionLocal() as session:
        bookings = (await session.execute(select(Booking).filter(Booking.id == body["booking_id"]))).scalars().all()
        assert len(bookings) == 1
        b = bookings[0]
        assert b.start_time == slot_6pm.start_time
        assert b.end_time == slot_6pm.start_time + timedelta(minutes=duration_minutes)
        assert float(b.total_price) == expected_price

        alloc = (await session.execute(select(BookingAllocation).filter(BookingAllocation.booking_id == b.id))).scalar_one()
        assert float(alloc.gross_amount) == expected_price
        assert float(alloc.commission_amount) == round(expected_price * 0.10, 2)
        assert float(alloc.owner_net_earnings) == round(expected_price * 0.90, 2)


@pytest.mark.asyncio
async def test_overlap_detection_and_multi_slot_blocking(async_client: AsyncClient, test_engine):
    data = await _seed_venue_and_users(test_engine, price_per_hour=1000.0)
    turf = data["turf"]
    slots_by_hr = {s.start_time.hour: s for s in data["slots"]}

    # Book 6:00 PM - 8:30 PM (150 minutes)
    res_book = await async_client.post(
        "/api/v1/payments/bookings/initiate",
        json={
            "turf_id": turf.id,
            "slot_id": slots_by_hr[18].id,
            "duration_minutes": 150,
            "use_wallet": True,
        },
        headers=data["user_a_headers"],
    )
    assert res_book.status_code == 200, res_book.text

    # 6:00-7:00, 7:00-8:00, 8:00-9:00 underlying slots must all be marked booked
    TestingSessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    async with TestingSessionLocal() as session:
        for hr in (18, 19, 20):
            s = (await session.execute(select(Slot).filter(Slot.id == slots_by_hr[hr].id))).scalar_one()
            assert s.is_booked is True
        s21 = (await session.execute(select(Slot).filter(Slot.id == slots_by_hr[21].id))).scalar_one()
        assert s21.is_booked is False

    # Overlapping attempts must fail:
    # 1) 7:00 PM - 8:00 PM
    r1 = await async_client.post(
        "/api/v1/payments/bookings/initiate",
        json={"turf_id": turf.id, "slot_id": slots_by_hr[19].id, "duration_minutes": 60, "use_wallet": True},
        headers=data["user_b_headers"],
    )
    assert r1.status_code == 400

    # 2) 8:00 PM - 9:00 PM
    r2 = await async_client.post(
        "/api/v1/payments/bookings/initiate",
        json={"turf_id": turf.id, "slot_id": slots_by_hr[20].id, "duration_minutes": 60, "use_wallet": True},
        headers=data["user_b_headers"],
    )
    assert r2.status_code == 400

    # 3) 5:30 PM - 6:30 PM (overlaps 6:00-6:30)
    r3 = await async_client.post(
        "/api/v1/payments/bookings/initiate",
        json={
            "turf_id": turf.id,
            "slot_id": slots_by_hr[17].id,
            "start_time": (slots_by_hr[17].start_time + timedelta(minutes=30)).isoformat(),
            "duration_minutes": 60,
            "use_wallet": True,
        },
        headers=data["user_b_headers"],
    )
    assert r3.status_code == 400

    # 4) 8:30 PM - 9:30 PM does NOT overlap 6:00-8:30 PM -> must succeed!
    r4 = await async_client.post(
        "/api/v1/payments/bookings/initiate",
        json={
            "turf_id": turf.id,
            "slot_id": slots_by_hr[20].id,
            "start_time": (slots_by_hr[20].start_time + timedelta(minutes=30)).isoformat(),
            "duration_minutes": 60,
            "use_wallet": True,
        },
        headers=data["user_b_headers"],
    )
    assert r4.status_code == 200, r4.text

    # Invalid duration (e.g. 45 mins) must be rejected
    r_bad_dur = await async_client.post(
        "/api/v1/payments/bookings/initiate",
        json={"turf_id": turf.id, "slot_id": slots_by_hr[10].id, "duration_minutes": 45, "use_wallet": True},
        headers=data["user_b_headers"],
    )
    assert r_bad_dur.status_code in (400, 422)


@pytest.mark.asyncio
async def test_simultaneous_flexible_booking_race_condition(async_client: AsyncClient, test_engine):
    data = await _seed_venue_and_users(test_engine, price_per_hour=1000.0)
    turf = data["turf"]
    slot_5pm = next(s for s in data["slots"] if s.start_time.hour == 17)
    slot_6pm = next(s for s in data["slots"] if s.start_time.hour == 18)

    # User A books 5:00-7:00 PM while User B simultaneously books 6:00-7:30 PM (overlapping 6:00-7:00)
    res_a, res_b = await asyncio.gather(
        async_client.post(
            "/api/v1/payments/bookings/initiate",
            json={"turf_id": turf.id, "slot_id": slot_5pm.id, "duration_minutes": 120, "use_wallet": True},
            headers=data["user_a_headers"],
        ),
        async_client.post(
            "/api/v1/payments/bookings/initiate",
            json={"turf_id": turf.id, "slot_id": slot_6pm.id, "duration_minutes": 90, "use_wallet": True},
            headers=data["user_b_headers"],
        ),
    )
    statuses = sorted([res_a.status_code, res_b.status_code])
    assert statuses == [200, 400] or statuses == [200, 409], (res_a.text, res_b.text)


@pytest.mark.asyncio
async def test_payment_success_failure_cancellation_ws_and_owner_dashboard(async_client: AsyncClient, test_engine):
    data = await _seed_venue_and_users(test_engine, price_per_hour=1000.0)
    turf = data["turf"]
    slots_by_hr = {s.start_time.hour: s for s in data["slots"]}

    with patch("app.services.payment_orchestrator.ws_manager.broadcast", new_callable=AsyncMock) as mock_ws:
        # 1. Gateway payment initiation (18:00 - 20:30 = 2500 INR) -> failure releases all 3 locked slots
        fail_init = await async_client.post(
            "/api/v1/payments/bookings/initiate",
            json={"turf_id": turf.id, "slot_id": slots_by_hr[18].id, "duration_minutes": 150, "use_wallet": False},
            headers=data["user_a_headers"],
        )
        assert fail_init.status_code == 200, fail_init.text
        fail_pay_id = fail_init.json()["payment_id"]
        assert fail_init.json()["booking_status"] == "pending_payment"

        fail_res = await async_client.post(
            f"/api/v1/payments/{fail_pay_id}/fail",
            json={"reason": "Card declined"},
            headers=data["user_a_headers"],
        )
        assert fail_res.status_code == 200

        # Verify slots 18, 19, 20 are unlocked
        TestingSessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
        async with TestingSessionLocal() as session:
            for hr in (18, 19, 20):
                s = (await session.execute(select(Slot).filter(Slot.id == slots_by_hr[hr].id))).scalar_one()
                assert s.is_booked is False
                assert s.locked_until is None

        # 2. Successful gateway simulation payment for 6:00 PM - 8:30 PM
        ok_init = await async_client.post(
            "/api/v1/payments/bookings/initiate",
            json={"turf_id": turf.id, "slot_id": slots_by_hr[18].id, "duration_minutes": 150, "use_wallet": False},
            headers=data["user_a_headers"],
        )
        assert ok_init.status_code == 200
        ok_pay_id = ok_init.json()["payment_id"]
        ok_booking_id = ok_init.json()["booking_id"]

        sim_res = await async_client.post(
            "/api/v1/payments/simulate",
            json={"payment_id": ok_pay_id, "outcome": "success"},
            headers=data["user_a_headers"],
        )
        assert sim_res.status_code == 200, sim_res.text
        assert sim_res.json()["status"] == "captured"

        # Verify WebSocket slot_booked broadcasts include start_time, end_time, duration_minutes
        booked_calls = [
            c.args for c in mock_ws.await_args_list
            if len(c.args) >= 2 and isinstance(c.args[1], dict) and c.args[1].get("type") == "slot_booked"
        ]
        assert len(booked_calls) >= 3
        assert all(payload.get("duration_minutes") == 150 for _, payload in booked_calls)

        # 3. Verify owner dashboard /requests shows single booking with full time range & duration
        req_res = await async_client.get("/api/v1/bookings/requests", headers=data["owner_headers"])
        assert req_res.status_code == 200
        items = [x for x in req_res.json() if x["id"] == ok_booking_id]
        assert len(items) == 1
        item = items[0]
        assert item["name"] == "John Doe"
        assert item["duration_minutes"] == 150
        assert item["duration_label"] == "2.5 Hours"
        assert item["amount"] == 2500.0
        assert item["payment_status"] == "paid"
        assert item["status"] == "confirmed"

        # 4. Verify admin transactions endpoint shows booking duration & commission
        admin_tx_res = await async_client.get("/api/v1/admin/payments/transactions", headers=data["admin_headers"])
        assert admin_tx_res.status_code == 200
        tx = next(t for t in admin_tx_res.json() if t["booking_id"] == ok_booking_id)
        assert tx["duration_minutes"] == 150
        assert tx["duration_label"] == "2.5 Hours"
        assert tx["commission_amount"] == 250.0
        assert tx["owner_share_amount"] == 2250.0

        # 5. Cancel booking and verify all 3 slots are released & availability restored
        cancel_res = await async_client.post(
            f"/api/v1/bookings/{ok_booking_id}/cancel",
            headers=data["user_a_headers"],
        )
        assert cancel_res.status_code == 200, cancel_res.text
        assert cancel_res.json()["refund_amount"] == 2500.0

        avail_res = await async_client.get(
            f"/api/v1/slots/availability?turf_id={turf.id}&date={data['base_day'].strftime('%Y-%m-%d')}"
        )
        assert avail_res.status_code == 200
        opt_6pm = next(
            o for o in avail_res.json()["start_options"]
            if o["start_time"] == slots_by_hr[18].start_time.isoformat()
        )
        assert 150 in opt_6pm["available_durations"]


@pytest.mark.asyncio
async def test_legacy_one_hour_booking_compatibility(async_client: AsyncClient, test_engine):
    data = await _seed_venue_and_users(test_engine, price_per_hour=1000.0)
    turf = data["turf"]
    slot_4pm = next(s for s in data["slots"] if s.start_time.hour == 16)

    # Legacy payload omits duration_minutes and start_time -> defaults to 60 minutes
    res = await async_client.post(
        "/api/v1/payments/bookings/initiate",
        json={"turf_id": turf.id, "slot_id": slot_4pm.id, "use_wallet": True},
        headers=data["user_a_headers"],
    )
    assert res.status_code == 200, res.text
    assert res.json()["amount"] == 1000.0
    assert res.json()["duration_minutes"] == 60
    assert res.json()["booking_status"] == "confirmed"
