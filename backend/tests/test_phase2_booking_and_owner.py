import pytest
from datetime import datetime, timedelta
from sqlalchemy.orm import sessionmaker
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token
from app.db.models import Turf, Slot, Booking, User, Wallet


async def _seed_owner_and_users(test_engine):
    TestingSessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    async with TestingSessionLocal() as session:
        owner = User(
            firebase_uid="uid_p2_owner",
            email="p2owner@turftest.com",
            full_name="Phase2 Owner",
            role="owner",
            owner_status="approved",
            is_verified=True,
        )
        other_owner = User(
            firebase_uid="uid_p2_other_owner",
            email="p2other@turftest.com",
            full_name="Other Owner",
            role="owner",
            owner_status="approved",
            is_verified=True,
        )
        cust_a = User(
            firebase_uid="uid_p2_custa",
            email="custa@turftest.com",
            full_name="Customer Alpha",
            phone="+919876543210",
            role="user",
            is_verified=True,
        )
        cust_b = User(
            firebase_uid="uid_p2_custb",
            email="custb@turftest.com",
            full_name="Customer Beta",
            phone="+919876543211",
            role="user",
            is_verified=True,
        )
        session.add_all([owner, other_owner, cust_a, cust_b])
        await session.flush()

        session.add_all([
            Wallet(user_id=cust_a.id, balance=5000.0, coins=0),
            Wallet(user_id=cust_b.id, balance=5000.0, coins=0),
        ])

        turf = Turf(
            name="Phase2 Arena",
            location="HSR Layout, Bengaluru",
            price_per_hour=1500.0,
            sport_types="Football,Cricket",
            owner_id=owner.id,
            status="approved",
        )
        session.add(turf)
        await session.commit()
        await session.refresh(owner)
        await session.refresh(other_owner)
        await session.refresh(cust_a)
        await session.refresh(cust_b)
        await session.refresh(turf)

        return {
            "owner_id": owner.id,
            "owner_token": create_access_token({"uid": owner.firebase_uid, "sub": owner.email, "role": "owner"}),
            "other_owner_token": create_access_token({"uid": other_owner.firebase_uid, "sub": other_owner.email, "role": "owner"}),
            "cust_a_id": cust_a.id,
            "cust_a_token": create_access_token({"uid": cust_a.firebase_uid, "sub": cust_a.email, "role": "user"}),
            "cust_b_id": cust_b.id,
            "cust_b_token": create_access_token({"uid": cust_b.firebase_uid, "sub": cust_b.email, "role": "user"}),
            "turf_id": turf.id,
        }


@pytest.mark.asyncio
async def test_slot_lock_unlock_and_expiry(async_client, test_engine):
    ctx = await _seed_owner_and_users(test_engine)
    turf_id = ctx["turf_id"]
    tomorrow = (datetime.utcnow() + timedelta(days=1)).strftime("%Y-%m-%d")

    slots_res = await async_client.get(f"/api/v1/slots/?turf_id={turf_id}&date={tomorrow}")
    assert slots_res.status_code == 200
    slots = slots_res.json()
    assert len(slots) == 17  # 06:00 to 23:00
    slot_id = slots[0]["id"]

    # Customer A locks slot
    lock_res = await async_client.post(
        f"/api/v1/slots/{slot_id}/lock",
        headers={"Authorization": f"Bearer {ctx['cust_a_token']}"},
    )
    assert lock_res.status_code == 200
    assert lock_res.json()["locked_by"] == ctx["cust_a_id"]

    # Customer B cannot lock or unlock Customer A's slot
    lock_b = await async_client.post(
        f"/api/v1/slots/{slot_id}/lock",
        headers={"Authorization": f"Bearer {ctx['cust_b_token']}"},
    )
    assert lock_b.status_code == 400

    unlock_b = await async_client.post(
        f"/api/v1/slots/{slot_id}/unlock",
        headers={"Authorization": f"Bearer {ctx['cust_b_token']}"},
    )
    assert unlock_b.status_code == 403

    # Customer A unlocks slot (abandoned checkout)
    unlock_a = await async_client.post(
        f"/api/v1/slots/{slot_id}/unlock",
        headers={"Authorization": f"Bearer {ctx['cust_a_token']}"},
    )
    assert unlock_a.status_code == 200
    assert unlock_a.json()["locked_until"] is None

    # Customer B can now lock & book it
    lock_b2 = await async_client.post(
        f"/api/v1/slots/{slot_id}/lock",
        headers={"Authorization": f"Bearer {ctx['cust_b_token']}"},
    )
    assert lock_b2.status_code == 200

    # Simulate expired lock in DB -> Customer A can still book after expiry
    TestingSessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    async with TestingSessionLocal() as session:
        from sqlalchemy.future import select
        slot_obj = (await session.execute(select(Slot).filter(Slot.id == slot_id))).scalar_one()
        slot_obj.locked_until = datetime.utcnow() - timedelta(minutes=1)
        await session.commit()

    book_a = await async_client.post(
        "/api/v1/payments/bookings/initiate",
        json={
            "turf_id": turf_id,
            "slot_id": slot_id,
            "booking_type": "full",
            "duration_minutes": 90,
            "player_count": 6,
            "extras": "Flood Lights, Water",
            "use_wallet": True,
        },
        headers={"Authorization": f"Bearer {ctx['cust_a_token']}"},
    )
    assert book_a.status_code == 200, book_a.text
    assert book_a.json()["booking_status"] == "confirmed"
    my_bookings = (await async_client.get(
        "/api/v1/bookings/my-bookings",
        headers={"Authorization": f"Bearer {ctx['cust_a_token']}"},
    )).json()
    b_data = my_bookings[0]
    assert b_data["turf_name"] == "Phase2 Arena"
    assert b_data["turf_location"] == "HSR Layout, Bengaluru"
    assert b_data["slot_start_time"] is not None
    assert b_data["slot_end_time"] is not None
    assert b_data["duration_minutes"] == 90
    assert b_data["player_count"] == 6
    assert b_data["extras"] == "Flood Lights, Water"
    assert b_data["pass_code"].startswith("BYS-")


@pytest.mark.asyncio
async def test_qr_checkin_and_owner_permissions(async_client, test_engine):
    ctx = await _seed_owner_and_users(test_engine)
    turf_id = ctx["turf_id"]
    tomorrow = (datetime.utcnow() + timedelta(days=1)).strftime("%Y-%m-%d")

    slots = (await async_client.get(f"/api/v1/slots/?turf_id={turf_id}&date={tomorrow}")).json()
    slot_id = slots[2]["id"]

    book_res = await async_client.post(
        "/api/v1/payments/bookings/initiate",
        json={"turf_id": turf_id, "slot_id": slot_id, "booking_type": "full", "player_count": 8, "use_wallet": True},
        headers={"Authorization": f"Bearer {ctx['cust_a_token']}"},
    )
    assert book_res.status_code == 200, book_res.text
    my_bookings = (await async_client.get(
        "/api/v1/bookings/my-bookings",
        headers={"Authorization": f"Bearer {ctx['cust_a_token']}"},
    )).json()
    booking = my_bookings[0]
    pass_code = booking["pass_code"]

    # Customer cannot check in
    cust_ci = await async_client.post(
        "/api/v1/bookings/check-in",
        json={"pass_code": pass_code},
        headers={"Authorization": f"Bearer {ctx['cust_a_token']}"},
    )
    assert cust_ci.status_code == 403

    # Other owner cannot check in
    other_ci = await async_client.post(
        "/api/v1/bookings/check-in",
        json={"pass_code": pass_code},
        headers={"Authorization": f"Bearer {ctx['other_owner_token']}"},
    )
    assert other_ci.status_code == 403

    # Real owner checks in via pass_code
    owner_ci = await async_client.post(
        "/api/v1/bookings/check-in",
        json={"pass_code": pass_code},
        headers={"Authorization": f"Bearer {ctx['owner_token']}"},
    )
    assert owner_ci.status_code == 200, owner_ci.text
    assert owner_ci.json()["success"] is True
    assert owner_ci.json()["booking_id"] == booking["id"]

    # Duplicate check-in is rejected with 409
    dup_ci = await async_client.post(
        "/api/v1/bookings/check-in",
        json={"pass_code": pass_code},
        headers={"Authorization": f"Bearer {ctx['owner_token']}"},
    )
    assert dup_ci.status_code == 409


@pytest.mark.asyncio
async def test_owner_date_toggle_and_manual_walkin(async_client, test_engine):
    ctx = await _seed_owner_and_users(test_engine)
    turf_id = ctx["turf_id"]
    today = datetime.utcnow().strftime("%Y-%m-%d")
    tomorrow = (datetime.utcnow() + timedelta(days=1)).strftime("%Y-%m-%d")

    today_slots = (await async_client.get(f"/api/v1/slots/?turf_id={turf_id}&date={today}")).json()
    tomorrow_slots = (await async_client.get(f"/api/v1/slots/?turf_id={turf_id}&date={tomorrow}")).json()
    assert len(today_slots) == 17
    assert len(tomorrow_slots) == 17

    # Toggle a tomorrow slot; today's slots must remain unblocked
    target_slot = tomorrow_slots[4]
    toggle_res = await async_client.post(
        f"/api/v1/slots/{target_slot['id']}/toggle",
        headers={"Authorization": f"Bearer {ctx['owner_token']}"},
    )
    assert toggle_res.status_code == 200
    assert toggle_res.json()["locked_until"] is not None

    # Customer cannot unlock an owner-blocked slot
    unlock_blocked = await async_client.post(
        f"/api/v1/slots/{target_slot['id']}/unlock",
        headers={"Authorization": f"Bearer {ctx['cust_a_token']}"},
    )
    assert unlock_blocked.status_code == 403

    # Verify today's slots were NOT touched
    today_after = (await async_client.get(f"/api/v1/slots/?turf_id={turf_id}&date={today}")).json()
    assert all(s["locked_until"] is None for s in today_after)

    # Manual walk-in booking for a specific tomorrow slot
    walkin_slot = tomorrow_slots[5]
    start_dt = datetime.fromisoformat(walkin_slot["start_time"])
    end_dt = datetime.fromisoformat(walkin_slot["end_time"])
    slot_label = f"{start_dt.strftime('%I:%M %p')} - {end_dt.strftime('%I:%M %p')}"

    manual_res = await async_client.post(
        "/api/v1/bookings/manual",
        json={
            "turf_id": turf_id,
            "customer_name": "Walkin Player",
            "customer_phone": "+919988776655",
            "slot_time": slot_label,
            "date": tomorrow,
            "sport": "Football",
            "amount": 1500.0,
        },
        headers={"Authorization": f"Bearer {ctx['owner_token']}"},
    )
    assert manual_res.status_code == 200, manual_res.text

    # Re-booking the same slot must fail
    manual_dup = await async_client.post(
        "/api/v1/bookings/manual",
        json={
            "turf_id": turf_id,
            "customer_name": "Walkin Player 2",
            "customer_phone": "+919988776656",
            "slot_time": slot_label,
            "date": tomorrow,
            "sport": "Football",
            "amount": 1500.0,
        },
        headers={"Authorization": f"Bearer {ctx['owner_token']}"},
    )
    assert manual_dup.status_code == 400


@pytest.mark.asyncio
async def test_image_upload_validation_and_storage(async_client, test_engine, monkeypatch, tmp_path):
    monkeypatch.setattr("app.api.api_v1.endpoints.upload._get_cloudinary_config", lambda: None)
    monkeypatch.setattr("app.core.config.settings.UPLOAD_DIR", str(tmp_path))
    ctx = await _seed_owner_and_users(test_engine)

    # Unauthenticated upload must fail with 401
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    unauth = await async_client.post(
        "/api/v1/upload/",
        files={"file": ("test.png", png_bytes, "image/png")},
    )
    assert unauth.status_code == 401

    # Invalid file signature (e.g. text disguised as .png) must fail with 415
    bad_sig = await async_client.post(
        "/api/v1/upload/",
        files={"file": ("fake.png", b"not-an-image", "image/png")},
        headers={"Authorization": f"Bearer {ctx['owner_token']}"},
    )
    assert bad_sig.status_code == 415

    # Oversized (> 5 MB) must fail with 413
    oversized = b"\x89PNG\r\n\x1a\n" + (b"\x00" * (5 * 1024 * 1024 + 10))
    too_big = await async_client.post(
        "/api/v1/upload/",
        files={"file": ("big.png", oversized, "image/png")},
        headers={"Authorization": f"Bearer {ctx['owner_token']}"},
    )
    assert too_big.status_code == 413

    # Valid PNG upload returns backend URL
    ok = await async_client.post(
        "/api/v1/upload/",
        files={"file": ("valid.png", png_bytes, "image/png")},
        headers={"Authorization": f"Bearer {ctx['owner_token']}"},
    )
    assert ok.status_code == 200, ok.text
    url = ok.json()["url"]
    assert "/uploads/" in url and url.endswith(".png")


@pytest.mark.asyncio
async def test_sqlite_booking_migration_fresh_existing_and_idempotent(tmp_path, monkeypatch):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    import main as main_module
    from app.db.session import Base

    # 1. Existing SQLite database with legacy bookings table (no Phase 2 columns) and an existing row
    legacy_db_path = tmp_path / "legacy_turf.db"
    legacy_engine = create_async_engine(f"sqlite+aiosqlite:///{legacy_db_path}")
    async with legacy_engine.begin() as conn:
        await conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, firebase_uid VARCHAR, email VARCHAR, full_name VARCHAR, role VARCHAR, phone VARCHAR, hashed_password VARCHAR, is_verified BOOLEAN, owner_status VARCHAR, rejection_reason VARCHAR, business_name VARCHAR, city VARCHAR, token_version INTEGER DEFAULT 1, created_at TIMESTAMP)"))
        await conn.execute(text("CREATE TABLE turfs (id INTEGER PRIMARY KEY, name VARCHAR, location VARCHAR, price_per_hour FLOAT, status VARCHAR, owner_id INTEGER)"))
        await conn.execute(text("CREATE TABLE slots (id INTEGER PRIMARY KEY, turf_id INTEGER, start_time TIMESTAMP, end_time TIMESTAMP, is_booked BOOLEAN, capacity INTEGER, current_bookings INTEGER, locked_until TIMESTAMP, locked_by INTEGER)"))
        await conn.execute(text("CREATE TABLE bookings (id INTEGER PRIMARY KEY, user_id INTEGER, turf_id INTEGER, slot_id INTEGER, booking_date TIMESTAMP, total_price FLOAT, status VARCHAR, booking_type VARCHAR)"))
        await conn.execute(text("CREATE TABLE tournaments (id INTEGER PRIMARY KEY, name VARCHAR)"))
        await conn.execute(text("CREATE TABLE otp_codes (id INTEGER PRIMARY KEY, email VARCHAR)"))
        await conn.execute(text("CREATE TABLE stock_shares (id INTEGER PRIMARY KEY, name VARCHAR)"))
        await conn.execute(text("CREATE TABLE teams (id INTEGER PRIMARY KEY, name VARCHAR)"))
        await conn.execute(text("INSERT INTO users (id, email, full_name, role) VALUES (1, 'old@test.com', 'Old User', 'user')"))
        await conn.execute(text("INSERT INTO turfs (id, name, location, price_per_hour, status, owner_id) VALUES (1, 'Old Turf', 'BLR', 1000.0, 'approved', 1)"))
        await conn.execute(text("INSERT INTO slots (id, turf_id, start_time, end_time, is_booked, capacity, current_bookings) VALUES (1, 1, '2026-12-05 10:00:00', '2026-12-05 11:00:00', 1, 1, 1)"))
        await conn.execute(text("INSERT INTO bookings (id, user_id, turf_id, slot_id, booking_date, total_price, status, booking_type) VALUES (10, 1, 1, 1, '2026-12-05 10:00:00', 1200.0, 'confirmed', 'full')"))

    monkeypatch.setattr(main_module, "engine", legacy_engine)

    # Run migration twice to verify idempotency
    await main_module.run_auto_migrations()
    await main_module.run_auto_migrations()

    async with legacy_engine.connect() as conn:
        cols = {row[1] for row in (await conn.execute(text("PRAGMA table_info(bookings)"))).fetchall()}
        for expected in ("duration_minutes", "player_count", "extras", "pass_code", "checked_in_at", "checked_in_by"):
            assert expected in cols, f"Missing migrated column: {expected}"

        old_row = (await conn.execute(text("SELECT id, total_price, status, duration_minutes, player_count FROM bookings WHERE id = 10"))).fetchone()
        assert old_row is not None
        assert old_row[1] == 1200.0
        assert old_row[2] == "confirmed"
        assert old_row[3] == 60
        assert old_row[4] == 1

    # Query and insert via ORM with all new fields
    LegacySession = sessionmaker(legacy_engine, class_=AsyncSession, expire_on_commit=False)
    async with LegacySession() as session:
        from sqlalchemy.future import select
        existing = (await session.execute(select(Booking).filter(Booking.id == 10))).scalar_one()
        assert existing.total_price == 1200.0

        new_b = Booking(
            user_id=1,
            turf_id=1,
            slot_id=1,
            total_price=1500.0,
            status="confirmed",
            booking_type="full",
            duration_minutes=90,
            player_count=8,
            extras="Flood Lights",
            pass_code="BYS-000011-ABCD",
        )
        session.add(new_b)
        await session.commit()
        await session.refresh(new_b)
        assert new_b.duration_minutes == 90
        assert new_b.pass_code == "BYS-000011-ABCD"

    await legacy_engine.dispose()

    # 2. Fresh SQLite database
    fresh_db_path = tmp_path / "fresh_turf.db"
    fresh_engine = create_async_engine(f"sqlite+aiosqlite:///{fresh_db_path}")
    async with fresh_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    monkeypatch.setattr(main_module, "engine", fresh_engine)
    await main_module.run_auto_migrations()
    await main_module.run_auto_migrations()

    async with fresh_engine.connect() as conn:
        cols = {row[1] for row in (await conn.execute(text("PRAGMA table_info(bookings)"))).fetchall()}
        for expected in ("duration_minutes", "player_count", "extras", "pass_code", "checked_in_at", "checked_in_by"):
            assert expected in cols

    await fresh_engine.dispose()
