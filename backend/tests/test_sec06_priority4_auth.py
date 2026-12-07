import asyncio
from datetime import datetime, timedelta
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.future import select
from sqlalchemy.orm import sessionmaker

from app.core.security import create_access_token
from app.db.models import Booking, Match, Slot, Turf, User
from app.db.session import Base, get_db
from main import app


async def _create_user(
    test_engine,
    *,
    email: str,
    full_name: str,
    role: str = "user",
    owner_status: str = "approved",
) -> tuple[User, dict[str, str]]:
    async_session = async_sessionmaker(test_engine, expire_on_commit=False)
    async with async_session() as session:
        user = User(
            firebase_uid=f"sec06_p4_{email.replace('@', '_').replace('.', '_')}",
            email=email,
            full_name=full_name,
            phone="+919900001234",
            role=role,
            owner_status=owner_status,
            is_verified=True,
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)

    token = create_access_token(
        {
            "uid": user.firebase_uid,
            "user_id": user.id,
            "email": user.email,
            "name": user.full_name,
            "role": user.role,
            "owner_status": user.owner_status,
        }
    )
    return user, {"Authorization": f"Bearer {token}"}


def _ghost_headers(role: str = "admin") -> dict[str, str]:
    tok = create_access_token(
        {
            "uid": "ghost_p4_uid",
            "user_id": 999888,
            "email": "ghost_p4@example.com",
            "role": role,
        }
    )
    return {"Authorization": f"Bearer {tok}"}


@pytest.mark.asyncio
async def test_bookings_auth_roles_transitions_and_concurrency(
    async_client: AsyncClient, test_engine, tmp_path
):
    cust_a, headers_a = await _create_user(
        test_engine, email="p4_book_a@example.com", full_name="Booker A"
    )
    cust_b, headers_b = await _create_user(
        test_engine, email="p4_book_b@example.com", full_name="Booker B"
    )
    owner_a, owner_a_headers = await _create_user(
        test_engine,
        email="p4_book_ownera@example.com",
        full_name="Turf Owner A",
        role="owner",
        owner_status="approved",
    )
    _, owner_b_headers = await _create_user(
        test_engine,
        email="p4_book_ownerb@example.com",
        full_name="Turf Owner B",
        role="owner",
        owner_status="approved",
    )
    _, pending_headers = await _create_user(
        test_engine,
        email="p4_book_pending@example.com",
        full_name="Pending Owner",
        role="owner",
        owner_status="pending",
    )

    async_session = async_sessionmaker(test_engine, expire_on_commit=False)
    async with async_session() as session:
        turf_approved = Turf(
            name="Approved Turf",
            location="BLR",
            price_per_hour=1200.0,
            owner_id=owner_a.id,
            status="approved",
        )
        turf_pending = Turf(
            name="Pending Turf",
            location="BLR",
            price_per_hour=1200.0,
            owner_id=owner_a.id,
            status="pending",
        )
        session.add_all([turf_approved, turf_pending])
        await session.flush()

        now = datetime.utcnow()
        slot_priv = Slot(
            turf_id=turf_approved.id,
            start_time=now + timedelta(hours=2),
            end_time=now + timedelta(hours=3),
            is_booked=False,
            capacity=1,
            current_bookings=0,
        )
        slot_join = Slot(
            turf_id=turf_approved.id,
            start_time=now + timedelta(hours=4),
            end_time=now + timedelta(hours=5),
            is_booked=False,
            capacity=3,
            current_bookings=0,
        )
        slot_blocked = Slot(
            turf_id=turf_approved.id,
            start_time=now + timedelta(hours=6),
            end_time=now + timedelta(hours=7),
            is_booked=False,
            capacity=1,
            current_bookings=0,
            locked_until=now + timedelta(days=30),
            locked_by=owner_a.id,
        )
        slot_pending_turf = Slot(
            turf_id=turf_pending.id,
            start_time=now + timedelta(hours=8),
            end_time=now + timedelta(hours=9),
            is_booked=False,
            capacity=1,
            current_bookings=0,
        )
        from app.db.models import Wallet
        session.add_all([slot_priv, slot_join, slot_blocked, slot_pending_turf, Wallet(user_id=cust_a.id, balance=5000.0), Wallet(user_id=cust_b.id, balance=5000.0)])
        await session.commit()
        for obj in (turf_approved, turf_pending, slot_priv, slot_join, slot_blocked, slot_pending_turf):
            await session.refresh(obj)

    # 1. Unauth and ghost tokens rejected without auto-creating Demo User
    for hdrs in ({}, _ghost_headers()):
        assert (await async_client.get("/api/v1/bookings/my-bookings", headers=hdrs)).status_code == 401
        assert (await async_client.post("/api/v1/bookings/", json={"turf_id": turf_approved.id, "slot_id": slot_priv.id}, headers=hdrs)).status_code == 401
        assert (await async_client.get("/api/v1/bookings/requests", headers=hdrs)).status_code == 401

    async with async_session() as session:
        ghost_row = (await session.execute(select(User).filter(User.firebase_uid == "ghost_p4_uid"))).scalar_one_or_none()
        assert ghost_row is None

    # 2. Validation & booking_type / turf approval / block checks + 402 payment enforcement
    assert (
        await async_client.post(
            "/api/v1/bookings/",
            json={"turf_id": turf_pending.id, "slot_id": slot_pending_turf.id, "booking_type": "full"},
            headers=headers_a,
        )
    ).status_code == 400
    assert (
        await async_client.post(
            "/api/v1/bookings/",
            json={"turf_id": turf_approved.id, "slot_id": slot_priv.id, "booking_type": "invalid_type"},
            headers=headers_a,
        )
    ).status_code == 400
    assert (
        await async_client.post(
            "/api/v1/bookings/",
            json={"turf_id": turf_approved.id, "slot_id": slot_priv.id, "booking_type": "full"},
            headers=headers_a,
        )
    ).status_code == 402
    assert (
        await async_client.post(
            "/api/v1/payments/bookings/initiate",
            json={"turf_id": turf_approved.id, "slot_id": slot_blocked.id, "booking_type": "full", "use_wallet": True},
            headers=headers_a,
        )
    ).status_code == 400

    # Join once, cannot book exclusively on partial slot
    join_ok = await async_client.post(
        "/api/v1/payments/bookings/initiate",
        json={"turf_id": turf_approved.id, "slot_id": slot_join.id, "booking_type": "join", "use_wallet": True},
        headers=headers_a,
    )
    assert join_ok.status_code == 200, join_ok.text
    assert (
        await async_client.post(
            "/api/v1/payments/bookings/initiate",
            json={"turf_id": turf_approved.id, "slot_id": slot_join.id, "booking_type": "full", "use_wallet": True},
            headers=headers_b,
        )
    ).status_code == 400

    # 3. Customer, pending owner, and other owner cannot view/respond/create manual bookings
    b1_id = join_ok.json()["booking_id"]
    for bad_hdrs in (headers_a, pending_headers, owner_b_headers):
        assert (
            await async_client.get(f"/api/v1/bookings/requests?turf_id={turf_approved.id}", headers=bad_hdrs)
        ).status_code == 403
        assert (
            await async_client.post(f"/api/v1/bookings/{b1_id}/respond", json={"action": "decline"}, headers=bad_hdrs)
        ).status_code == 403
        assert (
            await async_client.post(
                "/api/v1/bookings/manual",
                json={
                    "turf_id": turf_approved.id,
                    "customer_name": "WalkIn",
                    "customer_phone": "+919876543210",
                    "slot_time": "6 PM",
                    "amount": 500.0,
                },
                headers=bad_hdrs,
            )
        ).status_code == 403

    # 4. Customer B cannot cancel Customer A's booking
    assert (
        await async_client.post(f"/api/v1/bookings/{b1_id}/cancel", headers=headers_b)
    ).status_code == 403

    # 5. Owner A cannot pass garbage respond action or double-decline or decline cancelled booking
    assert (
        await async_client.post(f"/api/v1/bookings/{b1_id}/respond", json={"action": "bogus"}, headers=owner_a_headers)
    ).status_code == 400
    assert (
        await async_client.post(f"/api/v1/bookings/{b1_id}/respond", json={"action": "decline"}, headers=owner_a_headers)
    ).status_code == 200
    assert (
        await async_client.post(f"/api/v1/bookings/{b1_id}/respond", json={"action": "decline"}, headers=owner_a_headers)
    ).status_code == 400
    # Customer cannot cancel an already declined booking (no slot double-release)
    assert (
        await async_client.post(f"/api/v1/bookings/{b1_id}/cancel", headers=headers_a)
    ).status_code == 400

    # Manual walk-in rejects invalid amount/pending turf
    assert (
        await async_client.post(
            "/api/v1/bookings/manual",
            json={
                "turf_id": turf_approved.id,
                "customer_name": "WalkIn",
                "customer_phone": "+919876543210",
                "slot_time": "6 PM",
                "amount": -50.0,
            },
            headers=owner_a_headers,
        )
    ).status_code == 400

    # 6. Multi-connection concurrent booking race check on file SQLite DB
    db_file = tmp_path / "concurrent_bookings.db"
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

    prev = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_file_db
    try:
        u_race, race_headers = await _create_user(
            file_engine, email="p4_race@example.com", full_name="Race Booker"
        )
        async with FileSessionLocal() as session:
            t_race = Turf(name="Race Arena", location="BLR", price_per_hour=1000.0, status="approved")
            session.add(t_race)
            await session.flush()
            s_race = Slot(
                turf_id=t_race.id,
                start_time=datetime.utcnow() + timedelta(hours=3),
                end_time=datetime.utcnow() + timedelta(hours=4),
                is_booked=False,
                capacity=1,
                current_bookings=0,
            )
            from app.db.models import Wallet
            session.add(s_race)
            session.add(Wallet(user_id=u_race.id, balance=5000.0))
            await session.commit()
            await session.refresh(t_race)
            await session.refresh(s_race)
            t_id, s_id = t_race.id, s_race.id

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            results = await asyncio.gather(
                *[
                    client.post(
                        "/api/v1/payments/bookings/initiate",
                        json={"turf_id": t_id, "slot_id": s_id, "booking_type": "full", "use_wallet": True},
                        headers=race_headers,
                    )
                    for _ in range(10)
                ]
            )
            codes = [r.status_code for r in results]
            assert codes.count(200) == 1
            assert all(c in (400, 409) for c in codes if c != 200)
    finally:
        if prev is not None:
            app.dependency_overrides[get_db] = prev
        else:
            app.dependency_overrides.pop(get_db, None)
        await file_engine.dispose()


@pytest.mark.asyncio
async def test_slots_auth_validation_locks_and_concurrent_generation(
    async_client: AsyncClient, test_engine
):
    _, cust_headers = await _create_user(
        test_engine, email="p4_slot_cust@example.com", full_name="Slot Cust"
    )
    owner_a, owner_a_headers = await _create_user(
        test_engine,
        email="p4_slot_ownera@example.com",
        full_name="Slot Owner A",
        role="owner",
        owner_status="approved",
    )
    _, owner_b_headers = await _create_user(
        test_engine,
        email="p4_slot_ownerb@example.com",
        full_name="Slot Owner B",
        role="owner",
        owner_status="approved",
    )
    _, pending_headers = await _create_user(
        test_engine,
        email="p4_slot_pending@example.com",
        full_name="Pending Owner",
        role="owner",
        owner_status="pending",
    )

    async_session = async_sessionmaker(test_engine, expire_on_commit=False)
    async with async_session() as session:
        turf_a = Turf(name="Slots Turf A", location="BLR", price_per_hour=900.0, owner_id=owner_a.id, status="approved")
        turf_pending = Turf(name="Slots Turf Pending", location="BLR", price_per_hour=900.0, owner_id=owner_a.id, status="pending")
        session.add_all([turf_a, turf_pending])
        await session.commit()
        await session.refresh(turf_a)
        await session.refresh(turf_pending)

    # Non-approved turf slots hidden from public/customer/other-owner, visible to owning owner
    assert (await async_client.get(f"/api/v1/slots/?turf_id={turf_pending.id}")).status_code == 404
    assert (await async_client.get(f"/api/v1/slots/?turf_id={turf_pending.id}", headers=cust_headers)).status_code == 404
    assert (await async_client.get(f"/api/v1/slots/?turf_id={turf_pending.id}", headers=owner_a_headers)).status_code == 200

    # Invalid date rejected
    assert (await async_client.get(f"/api/v1/slots/?turf_id={turf_a.id}&date=not-a-date")).status_code == 400

    # Concurrent GET /slots/ for a fresh day generates strictly 17 unique slots (never 17 * 8)
    gen_responses = await asyncio.gather(
        *[
            async_client.get(f"/api/v1/slots/?turf_id={turf_a.id}&date=2026-12-20")
            for _ in range(8)
        ]
    )
    assert all(r.status_code == 200 for r in gen_responses)
    async with async_session() as session:
        cnt = (
            await session.execute(select(func.count(Slot.id)).filter(Slot.turf_id == turf_a.id))
        ).scalar_one()
        assert cnt == 17

    slot_id = gen_responses[0].json()[0]["id"]

    # Auth & role checks on create/toggle/lock
    slot_payload = {
        "turf_id": turf_a.id,
        "start_time": "2026-12-21T10:00:00",
        "end_time": "2026-12-21T11:00:00",
        "capacity": 4,
    }
    for bad in ({}, _ghost_headers()):
        assert (await async_client.post("/api/v1/slots/", json=slot_payload, headers=bad)).status_code == 401
        assert (await async_client.post(f"/api/v1/slots/{slot_id}/toggle", headers=bad)).status_code == 401
        assert (await async_client.post(f"/api/v1/slots/{slot_id}/lock", headers=bad)).status_code == 401

    for bad_role in (cust_headers, pending_headers, owner_b_headers):
        assert (await async_client.post("/api/v1/slots/", json=slot_payload, headers=bad_role)).status_code == 403
        assert (await async_client.post(f"/api/v1/slots/{slot_id}/toggle", headers=bad_role)).status_code == 403

    # Invalid slot times & capacity
    assert (
        await async_client.post(
            "/api/v1/slots/",
            json={**slot_payload, "end_time": "2026-12-21T09:00:00"},
            headers=owner_a_headers,
        )
    ).status_code == 400
    assert (
        await async_client.post(
            "/api/v1/slots/",
            json={**slot_payload, "capacity": 0},
            headers=owner_a_headers,
        )
    ).status_code == 400

    # Valid create + duplicate start_time 409
    assert (await async_client.post("/api/v1/slots/", json=slot_payload, headers=owner_a_headers)).status_code == 200
    assert (await async_client.post("/api/v1/slots/", json=slot_payload, headers=owner_a_headers)).status_code == 409


@pytest.mark.asyncio
async def test_favorites_and_reviews_auth_validation_and_pii_privacy(
    async_client: AsyncClient, test_engine
):
    cust, cust_headers = await _create_user(
        test_engine, email="p4_rev_cust@example.com", full_name="Reviewer One"
    )
    owner, _ = await _create_user(
        test_engine,
        email="p4_rev_owner@example.com",
        full_name="Rev Owner",
        role="owner",
        owner_status="approved",
    )

    async_session = async_sessionmaker(test_engine, expire_on_commit=False)
    async with async_session() as session:
        turf_ok = Turf(name="Fav Arena", location="BLR", price_per_hour=1000.0, owner_id=owner.id, status="approved")
        turf_pending = Turf(name="Draft Arena", location="BLR", price_per_hour=1000.0, owner_id=owner.id, status="pending")
        session.add_all([turf_ok, turf_pending])
        await session.commit()
        await session.refresh(turf_ok)
        await session.refresh(turf_pending)

    # Favorites auth, no demo user creation, turf validation
    for bad in ({}, _ghost_headers()):
        assert (await async_client.get("/api/v1/favorites/", headers=bad)).status_code == 401
        assert (await async_client.post("/api/v1/favorites/", json={"turf_id": turf_ok.id}, headers=bad)).status_code == 401

    assert (await async_client.post("/api/v1/favorites/", json={"turf_id": 999999}, headers=cust_headers)).status_code == 404
    assert (await async_client.post("/api/v1/favorites/", json={"turf_id": turf_pending.id}, headers=cust_headers)).status_code == 400

    fav_add = await async_client.post("/api/v1/favorites/", json={"turf_id": turf_ok.id}, headers=cust_headers)
    assert fav_add.status_code == 200
    assert fav_add.json()["user_id"] == cust.id
    assert len((await async_client.get("/api/v1/favorites/", headers=cust_headers)).json()) == 1
    assert (await async_client.post("/api/v1/favorites/", json={"turf_id": turf_ok.id}, headers=cust_headers)).status_code == 204

    # Reviews auth, rating/turf validation, and PII masking
    for bad in ({}, _ghost_headers()):
        assert (await async_client.post("/api/v1/reviews/", json={"turf_id": turf_ok.id, "rating": 5}, headers=bad)).status_code == 401

    for bad_rating in (0, 6):
        assert (
            await async_client.post(
                "/api/v1/reviews/",
                json={"turf_id": turf_ok.id, "rating": bad_rating, "comment": "Bad"},
                headers=cust_headers,
            )
        ).status_code == 400

    assert (await async_client.post("/api/v1/reviews/", json={"turf_id": 999999, "rating": 5}, headers=cust_headers)).status_code == 404
    assert (await async_client.post("/api/v1/reviews/", json={"turf_id": turf_pending.id, "rating": 5}, headers=cust_headers)).status_code == 400
    assert (await async_client.get("/api/v1/reviews/999999")).status_code == 404

    rev_ok = await async_client.post(
        "/api/v1/reviews/",
        json={"turf_id": turf_ok.id, "rating": 5, "comment": "Clean pitch!"},
        headers=cust_headers,
    )
    assert rev_ok.status_code == 200
    rev_user = rev_ok.json()["user"]
    assert rev_user["full_name"] == "Reviewer One"
    assert rev_user["email"] is None
    assert rev_user["phone"] is None
    assert rev_user["firebase_uid"] is None

    rev_list = await async_client.get(f"/api/v1/reviews/{turf_ok.id}")
    assert rev_list.status_code == 200
    assert rev_list.json()[0]["user"]["email"] is None
    assert rev_list.json()[0]["user"]["phone"] is None


@pytest.mark.asyncio
async def test_matches_strict_user_validation_transitions_and_concurrency(
    async_client: AsyncClient, test_engine
):
    host, host_headers = await _create_user(
        test_engine, email="p4_match_host@example.com", full_name="Match Host"
    )
    player_users = []
    for idx in range(6):
        u, hdrs = await _create_user(
            test_engine, email=f"p4_match_p{idx}@example.com", full_name=f"Player {idx}"
        )
        player_users.append((u, hdrs))

    # Ghost JWT (even with role='admin') must return 401 and never auto-create DB user
    assert (
        await async_client.post(
            "/api/v1/matches/",
            json={"title": "Ghost Match"},
            headers=_ghost_headers("admin"),
        )
    ).status_code == 401

    # Invalid match parameters rejected
    assert (
        await async_client.post(
            "/api/v1/matches/",
            json={"title": "Bad Cap", "max_players": 1},
            headers=host_headers,
        )
    ).status_code == 400
    assert (
        await async_client.post(
            "/api/v1/matches/",
            json={"title": "Neg Price", "price_per_player": -10},
            headers=host_headers,
        )
    ).status_code == 400
    assert (
        await async_client.post(
            "/api/v1/matches/",
            json={"title": "Bad Turf", "turf_id": 999999},
            headers=host_headers,
        )
    ).status_code == 404

    m_res = await async_client.post(
        "/api/v1/matches/",
        json={"title": "Race Match", "max_players": 3, "team_a_score": 99},
        headers=host_headers,
    )
    assert m_res.status_code == 200
    match_data = m_res.json()
    m_id = match_data["id"]
    assert match_data["creator_id"] == host.id
    assert match_data["team_a_score"] == 0

    # Concurrent joins when max_players=3 (host occupies 1 slot, so strictly 2 succeed)
    join_results = await asyncio.gather(
        *[
            async_client.post(
                f"/api/v1/matches/{m_id}/join",
                json={"team": "B"},
                headers=hdrs,
            )
            for _, hdrs in player_users
        ]
    )
    join_codes = [r.status_code for r in join_results]
    assert join_codes.count(200) == 2
    assert join_codes.count(400) == 4

    # Invalid team / negative score / invalid timeline blocked
    assert (
        await async_client.post(
            f"/api/v1/matches/{m_id}/join",
            json={"team": "Z"},
            headers=player_users[0][1],
        )
    ).status_code == 400
    assert (
        await async_client.put(
            f"/api/v1/matches/{m_id}/score",
            json={"team_a_score": -1},
            headers=host_headers,
        )
    ).status_code == 400
    assert (
        await async_client.post(
            f"/api/v1/matches/{m_id}/timeline",
            json={"event_type": "goal", "team": "C"},
            headers=host_headers,
        )
    ).status_code == 400

    # Cancel match then ensure score/timeline/finish are rejected
    assert (
        await async_client.put(
            f"/api/v1/matches/{m_id}",
            json={"status": "cancelled"},
            headers=host_headers,
        )
    ).status_code == 200
    assert (
        await async_client.put(
            f"/api/v1/matches/{m_id}/score",
            json={"team_a_score": 1},
            headers=host_headers,
        )
    ).status_code == 400


@pytest.mark.asyncio
async def test_tournaments_writes_validation_status_transitions_and_concurrency(
    async_client: AsyncClient, test_engine
):
    _, creator_headers = await _create_user(
        test_engine, email="p4_t_creator@example.com", full_name="T Creator"
    )
    applicants = []
    for idx in range(6):
        u, hdrs = await _create_user(
            test_engine, email=f"p4_t_app{idx}@example.com", full_name=f"App {idx}"
        )
        applicants.append((u, hdrs))

    # Ghost JWT rejected
    assert (
        await async_client.post(
            "/api/v1/tournaments/",
            json={"title": "Ghost Cup"},
            headers=_ghost_headers("admin"),
        )
    ).status_code == 401

    # Create tournament parameter validation
    for bad_t in (
        {"title": "   "},
        {"title": "Bad Pool", "prize_pool": -100},
        {"title": "Bad Teams", "total_teams": 1},
        {"title": "Bad Status", "status": "Completed"},
    ):
        assert (
            await async_client.post("/api/v1/tournaments/", json=bad_t, headers=creator_headers)
        ).status_code == 400

    t_res = await async_client.post(
        "/api/v1/tournaments/",
        json={"title": "Concurrency Cup", "total_teams": 3, "status": "Open Entry"},
        headers=creator_headers,
    )
    assert t_res.status_code == 200
    t_id = t_res.json()["id"]

    # Concurrent team registrations against capacity=3 -> strictly 3 succeed, 3 rejected
    reg_results = await asyncio.gather(
        *[
            async_client.post(
                f"/api/v1/tournaments/{t_id}/register",
                json={
                    "team_name": f"Squad {idx}",
                    "captain_name": f"Cap {idx}",
                    "contact_phone": f"+91980000010{idx}",
                },
                headers=hdrs,
            )
            for idx, (_, hdrs) in enumerate(applicants)
        ]
    )
    reg_codes = [r.status_code for r in reg_results]
    assert reg_codes.count(200) == 3
    assert reg_codes.count(400) == 3

    first_ok = next(r.json() for r in reg_results if r.status_code == 200)
    first_reg_id = first_ok["id"]
    first_owner_headers = next(
        hdrs for (u, hdrs) in applicants if u.id == first_ok["user_id"]
    )

    # Cannot shrink total_teams below active registrations (3)
    assert (
        await async_client.put(
            f"/api/v1/tournaments/{t_id}",
            json={"total_teams": 2},
            headers=creator_headers,
        )
    ).status_code == 400

    # Invalid registration status rejected; creator can reject then cannot re-approve if full
    assert (
        await async_client.put(
            f"/api/v1/tournaments/{t_id}/registrations/{first_reg_id}/status",
            json={"status": "Bogus"},
            headers=creator_headers,
        )
    ).status_code == 400

    # Registrant cancels once -> 200; double-cancel -> 400 (no double decrement)
    assert (
        await async_client.delete(
            f"/api/v1/tournaments/{t_id}/registrations/{first_reg_id}",
            headers=first_owner_headers,
        )
    ).status_code == 200
    assert (
        await async_client.delete(
            f"/api/v1/tournaments/{t_id}/registrations/{first_reg_id}",
            headers=first_owner_headers,
        )
    ).status_code == 400
    t_detail = (await async_client.get(f"/api/v1/tournaments/{t_id}")).json()
    assert t_detail["registered_teams_count"] == 2
