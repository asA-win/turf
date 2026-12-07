import pytest
from datetime import datetime, timedelta
from app.core.security import create_access_token
from app.db.models import Turf, Slot, Wallet

@pytest.mark.asyncio
async def test_full_auth_to_booking_flow(async_client, test_engine):
    # Step 1: User Signup via /auth/register
    signup_payload = {
        "email": "testuser@example.com",
        "password": "TestUserPass!123",
        "full_name": "Test User",
        "phone": "+1234567890"
    }
    signup_res = await async_client.post("/api/v1/auth/register", json=signup_payload)
    assert signup_res.status_code == 200, signup_res.text
    auth_payload = signup_res.json()
    user_data = auth_payload["user"]
    assert user_data["email"] == "testuser@example.com"
    assert user_data["role"] == "user"

    # Issue real signed Bearer token for the authenticated user
    auth_token = auth_payload["access_token"]
    auth_headers = {"Authorization": f"Bearer {auth_token}"}

    # Unauthenticated /users/me must be rejected with 401
    unauth_me_res = await async_client.get("/api/v1/users/me")
    assert unauth_me_res.status_code == 401

    # Authenticated /users/me succeeds
    me_res = await async_client.get("/api/v1/users/me", headers=auth_headers)
    assert me_res.status_code == 200
    assert me_res.json()["firebase_uid"] == user_data["firebase_uid"]

    # Step 3: Create a turf & slot in test DB
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.ext.asyncio import AsyncSession
    TestingSessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    
    async with TestingSessionLocal() as session:
        turf = Turf(
            name="Apex Arena",
            location="Downtown Sports Hub",
            latitude=12.9716,
            longitude=77.5946,
            price_per_hour=1500.0,
            sport_types="Football,Cricket",
            image_url="https://example.com/turf.jpg",
            amenities="Lighting,Parking,Water",
            status="approved"
        )
        session.add(turf)
        await session.commit()
        await session.refresh(turf)
        turf_id = turf.id

        now = datetime.utcnow()
        slot = Slot(
            turf_id=turf_id,
            start_time=now + timedelta(hours=1),
            end_time=now + timedelta(hours=2),
            is_booked=False,
            capacity=10,
            current_bookings=0
        )
        session.add(slot)
        await session.commit()
        await session.refresh(slot)
        slot_id = slot.id

    # Step 4: List Turfs
    turfs_res = await async_client.get("/api/v1/turfs/")
    assert turfs_res.status_code == 200
    assert len(turfs_res.json()) >= 1

    # Step 5: List Slots for Turf
    slots_res = await async_client.get(f"/api/v1/slots/?turf_id={turf_id}")
    assert slots_res.status_code == 200
    assert len(slots_res.json()) >= 1

    # Step 6: Direct booking without payment returns 402; paid booking via /payments/bookings/initiate succeeds
    booking_payload = {
        "turf_id": turf_id,
        "slot_id": slot_id,
        "booking_type": "full"
    }
    unpaid_res = await async_client.post("/api/v1/bookings/", json=booking_payload, headers=auth_headers)
    assert unpaid_res.status_code == 402

    # Credit user's wallet in DB for checkout
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy import select
    SessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    async with SessionLocal() as session:
        w = (await session.execute(select(Wallet).filter(Wallet.user_id == user_data["id"]))).scalar_one()
        w.balance = 5000.0
        session.add(w)
        await session.commit()

    booking_res = await async_client.post(
        "/api/v1/payments/bookings/initiate",
        json={**booking_payload, "use_wallet": True},
        headers=auth_headers,
    )
    assert booking_res.status_code == 200, booking_res.text
    booking_data = booking_res.json()
    assert booking_data["booking_status"] == "confirmed"
    booking_id = booking_data["booking_id"]

    # Step 7: Retrieve My Bookings
    my_bookings_res = await async_client.get("/api/v1/bookings/my-bookings", headers=auth_headers)
    assert my_bookings_res.status_code == 200
    my_bookings = my_bookings_res.json()
    assert any(b["id"] == booking_id for b in my_bookings)

    # Step 8: Cancel Booking
    cancel_res = await async_client.post(f"/api/v1/bookings/{booking_id}/cancel", headers=auth_headers)
    assert cancel_res.status_code == 200
    assert cancel_res.json()["message"] == "Booking cancelled successfully"
