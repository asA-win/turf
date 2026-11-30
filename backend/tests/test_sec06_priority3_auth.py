import asyncio
import pytest
from httpx import AsyncClient
from sqlalchemy import func, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.future import select
from sqlalchemy.schema import CreateTable

from app.core.security import create_access_token
from app.db.models import (
    ParkingReservation,
    StockHolding,
    StockShare,
    Team,
    TeamMember,
    Turf,
    User,
    Wallet,
    WalletTransaction,
)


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
            firebase_uid=f"sec06_p3_{email.replace('@', '_').replace('.', '_')}",
            email=email,
            full_name=full_name,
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


def _ghost_headers() -> dict[str, str]:
    tok = create_access_token(
        {
            "uid": "ghost_p3_uid",
            "user_id": 999991,
            "email": "ghost_p3@example.com",
            "role": "admin",
        }
    )
    return {"Authorization": f"Bearer {tok}"}


@pytest.mark.asyncio
async def test_offers_authorization_and_validation(async_client: AsyncClient, test_engine):
    _, cust_headers = await _create_user(
        test_engine, email="p3_offer_cust@example.com", full_name="Offer Cust"
    )
    owner_a, owner_a_headers = await _create_user(
        test_engine,
        email="p3_offer_ownera@example.com",
        full_name="Offer Owner A",
        role="owner",
        owner_status="approved",
    )
    owner_b, _ = await _create_user(
        test_engine,
        email="p3_offer_ownerb@example.com",
        full_name="Offer Owner B",
        role="owner",
        owner_status="approved",
    )
    _, pending_headers = await _create_user(
        test_engine,
        email="p3_offer_pending@example.com",
        full_name="Pending Owner",
        role="owner",
        owner_status="pending",
    )
    _, admin_headers = await _create_user(
        test_engine,
        email="p3_offer_admin@example.com",
        full_name="Offer Admin",
        role="admin",
    )

    async_session = async_sessionmaker(test_engine, expire_on_commit=False)
    async with async_session() as session:
        turf_a = Turf(name="Owner A Arena", location="BLR", price_per_hour=1000.0, owner_id=owner_a.id, status="approved")
        turf_b = Turf(name="Owner B Arena", location="BLR", price_per_hour=1200.0, owner_id=owner_b.id, status="approved")
        session.add_all([turf_a, turf_b])
        await session.commit()
        await session.refresh(turf_a)
        await session.refresh(turf_b)

    valid_offer = {
        "turf_id": turf_a.id,
        "title": "Weekend 20% Off",
        "description": "Save 20% on weekend slots",
        "discount_value": 20.0,
        "discount_type": "percentage",
        "min_booking_amount": 500.0,
    }

    # Unauthenticated & ghost -> 401
    for hdrs in ({}, _ghost_headers()):
        assert (await async_client.post("/api/v1/offers/", json=valid_offer, headers=hdrs)).status_code == 401

    # Customer & pending owner -> 403
    for hdrs in (cust_headers, pending_headers):
        assert (await async_client.post("/api/v1/offers/", json=valid_offer, headers=hdrs)).status_code == 403

    # Owner A cannot create global offers or offers on Owner B's turf
    assert (
        await async_client.post(
            "/api/v1/offers/",
            json={**valid_offer, "turf_id": None},
            headers=owner_a_headers,
        )
    ).status_code == 403
    assert (
        await async_client.post(
            "/api/v1/offers/",
            json={**valid_offer, "turf_id": turf_b.id},
            headers=owner_a_headers,
        )
    ).status_code == 403
    assert (
        await async_client.post(
            "/api/v1/offers/",
            json={**valid_offer, "turf_id": 999999},
            headers=owner_a_headers,
        )
    ).status_code == 404

    # Invalid numbers/types rejected -> 400
    for bad_payload in (
        {**valid_offer, "title": "   "},
        {**valid_offer, "discount_value": 0},
        {**valid_offer, "discount_value": -50},
        {**valid_offer, "discount_type": "percentage", "discount_value": 120},
        {**valid_offer, "discount_type": "freebie"},
        {**valid_offer, "min_booking_amount": -1},
    ):
        assert (
            await async_client.post("/api/v1/offers/", json=bad_payload, headers=owner_a_headers)
        ).status_code == 400

    # Approved Owner A creates offer on own turf; Admin creates global offer
    ok_owner = await async_client.post("/api/v1/offers/", json=valid_offer, headers=owner_a_headers)
    assert ok_owner.status_code == 200
    assert ok_owner.json()["turf_id"] == turf_a.id

    ok_admin = await async_client.post(
        "/api/v1/offers/",
        json={**valid_offer, "turf_id": None, "title": "Global Flat 100", "discount_type": "flat", "discount_value": 100.0},
        headers=admin_headers,
    )
    assert ok_admin.status_code == 200
    assert ok_admin.json()["turf_id"] is None

    # Public read remains accessible
    pub_list = await async_client.get(f"/api/v1/offers/?turf_id={turf_a.id}")
    assert pub_list.status_code == 200
    assert len(pub_list.json()) >= 2


@pytest.mark.asyncio
async def test_rentals_and_coaches_authorization_and_validation(async_client: AsyncClient, test_engine):
    _, cust_headers = await _create_user(
        test_engine, email="p3_cat_cust@example.com", full_name="Catalog Cust"
    )
    _, pending_headers = await _create_user(
        test_engine,
        email="p3_cat_pending@example.com",
        full_name="Catalog Pending",
        role="owner",
        owner_status="pending",
    )
    _, owner_headers = await _create_user(
        test_engine,
        email="p3_cat_owner@example.com",
        full_name="Catalog Owner",
        role="owner",
        owner_status="approved",
    )

    rental_payload = {"name": "Pro Shin Guards", "price_per_day": 90.0, "category": "Football"}
    coach_payload = {"full_name": "Sunil Chhetri", "role": "Striker Coach", "rating": 4.9, "price_per_session": 2000.0}

    for hdrs in ({}, _ghost_headers()):
        assert (await async_client.post("/api/v1/rentals/", json=rental_payload, headers=hdrs)).status_code == 401
        assert (await async_client.post("/api/v1/coaches/", json=coach_payload, headers=hdrs)).status_code == 401

    for hdrs in (cust_headers, pending_headers):
        assert (await async_client.post("/api/v1/rentals/", json=rental_payload, headers=hdrs)).status_code == 403
        assert (await async_client.post("/api/v1/coaches/", json=coach_payload, headers=hdrs)).status_code == 403

    # Validation checks
    for bad_rental in (
        {**rental_payload, "name": "  "},
        {**rental_payload, "price_per_day": 0},
        {**rental_payload, "price_per_day": -25},
    ):
        assert (await async_client.post("/api/v1/rentals/", json=bad_rental, headers=owner_headers)).status_code == 400

    for bad_coach in (
        {**coach_payload, "full_name": ""},
        {**coach_payload, "price_per_session": 0},
        {**coach_payload, "rating": 5.5},
        {**coach_payload, "rating": -0.5},
    ):
        assert (await async_client.post("/api/v1/coaches/", json=bad_coach, headers=owner_headers)).status_code == 400

    assert (await async_client.post("/api/v1/rentals/", json=rental_payload, headers=owner_headers)).status_code == 200
    assert (await async_client.post("/api/v1/coaches/", json=coach_payload, headers=owner_headers)).status_code == 200


@pytest.mark.asyncio
async def test_parking_auth_ownership_and_price_integrity(async_client: AsyncClient, test_engine):
    user_a, headers_a = await _create_user(
        test_engine, email="p3_park_a@example.com", full_name="Park A"
    )
    user_b, headers_b = await _create_user(
        test_engine, email="p3_park_b@example.com", full_name="Park B"
    )
    _, admin_headers = await _create_user(
        test_engine, email="p3_park_admin@example.com", full_name="Park Admin", role="admin"
    )

    # Unauthenticated & ghost -> 401
    for hdrs in ({}, _ghost_headers()):
        assert (await async_client.post("/api/v1/parking/reserve", json={"vehicle_type": "Car"}, headers=hdrs)).status_code == 401
        assert (await async_client.post("/api/v1/parking/release", headers=hdrs)).status_code == 401

    # Spoofed user_id, invalid vehicle, negative price, missing turf
    assert (
        await async_client.post(
            "/api/v1/parking/reserve",
            json={"user_id": user_b.id, "vehicle_type": "Car"},
            headers=headers_a,
        )
    ).status_code == 403
    assert (
        await async_client.post(
            "/api/v1/parking/reserve",
            json={"vehicle_type": "Helicopter"},
            headers=headers_a,
        )
    ).status_code == 400
    assert (
        await async_client.post(
            "/api/v1/parking/reserve",
            json={"vehicle_type": "Car", "price": -10},
            headers=headers_a,
        )
    ).status_code == 400
    assert (
        await async_client.post(
            "/api/v1/parking/reserve",
            json={"vehicle_type": "Car", "turf_id": 999999},
            headers=headers_a,
        )
    ).status_code == 404

    # Valid reservation binds server user_id and authoritative server price (50.0)
    ok_res = await async_client.post(
        "/api/v1/parking/reserve",
        json={"vehicle_type": "ev", "price": 1.0},
        headers=headers_a,
    )
    assert ok_res.status_code == 200
    res_data = ok_res.json()["reservation"]
    res_id = res_data["id"]
    assert res_data["user_id"] == user_a.id
    assert res_data["vehicle_type"] == "EV"
    assert res_data["price"] == 50.0

    # User B cannot release User A's reservation
    assert (await async_client.post("/api/v1/parking/release", headers=headers_b)).status_code == 404
    assert (
        await async_client.post(f"/api/v1/parking/release?reservation_id={res_id}", headers=headers_b)
    ).status_code == 403

    # User A releases own reservation cleanly
    ok_rel = await async_client.post("/api/v1/parking/release", headers=headers_a)
    assert ok_rel.status_code == 200

    # Admin can release specific reservation
    res2 = await async_client.post(
        "/api/v1/parking/reserve",
        json={"vehicle_type": "Bike"},
        headers=headers_b,
    )
    res2_id = res2.json()["reservation"]["id"]
    assert (
        await async_client.post(f"/api/v1/parking/release?reservation_id={res2_id}", headers=admin_headers)
    ).status_code == 200


@pytest.mark.asyncio
async def test_stocks_auth_and_quantity_validation(async_client: AsyncClient, test_engine):
    investor_a, headers_a = await _create_user(
        test_engine, email="p3_stock_cust@example.com", full_name="Stock Investor A"
    )
    investor_b, headers_b = await _create_user(
        test_engine, email="p3_stock_other@example.com", full_name="Stock Investor B"
    )

    async_session = async_sessionmaker(test_engine, expire_on_commit=False)
    async with async_session() as session:
        session.add(Wallet(user_id=investor_a.id, balance=1000.0, coins=50))
        await session.commit()

    # Unauthenticated and freshly created users start with 0 owned shares (never hardcoded 120)
    unauth_stocks = await async_client.get("/api/v1/stocks/")
    assert unauth_stocks.status_code == 200
    stock = unauth_stocks.json()[0]
    stock_id = stock["id"]
    initial_avail = stock["available_shares"]
    assert stock["user_owned_shares"] == 0

    auth_stocks_a = await async_client.get("/api/v1/stocks/", headers=headers_a)
    assert auth_stocks_a.status_code == 200
    assert auth_stocks_a.json()[0]["user_owned_shares"] == 0

    # Unauthenticated & ghost -> 401
    for hdrs in ({}, _ghost_headers()):
        assert (await async_client.post("/api/v1/stocks/buy", json={"stock_id": stock_id, "shares": 1}, headers=hdrs)).status_code == 401
        assert (await async_client.post("/api/v1/stocks/sell", json={"stock_id": stock_id, "shares": 1}, headers=hdrs)).status_code == 401

    # Selling without ownership fails cleanly with 400 and does not inflate supply
    no_own_sell = await async_client.post(
        "/api/v1/stocks/sell",
        json={"stock_id": stock_id, "shares": 1},
        headers=headers_a,
    )
    assert no_own_sell.status_code == 400
    assert (await async_client.get("/api/v1/stocks/")).json()[0]["available_shares"] == initial_avail

    # Zero, negative, oversized quantities rejected on buy and sell
    for bad_shares in (0, -5, 10001):
        assert (
            await async_client.post("/api/v1/stocks/buy", json={"stock_id": stock_id, "shares": bad_shares}, headers=headers_a)
        ).status_code == 400
        assert (
            await async_client.post("/api/v1/stocks/sell", json={"stock_id": stock_id, "shares": bad_shares}, headers=headers_a)
        ).status_code == 400

    assert (
        await async_client.post("/api/v1/stocks/buy", json={"stock_id": 999999, "shares": 1}, headers=headers_a)
    ).status_code == 404
    assert (
        await async_client.post("/api/v1/stocks/buy", json={"stock_id": stock_id, "shares": initial_avail + 1}, headers=headers_a)
    ).status_code == 400

    # Valid buy tracks actual per-user holdings and preserves Wallet
    buy_res = await async_client.post(
        "/api/v1/stocks/buy",
        json={"stock_id": stock_id, "shares": 5},
        headers=headers_a,
    )
    assert buy_res.status_code == 200
    assert buy_res.json()["remaining_shares"] == initial_avail - 5
    assert buy_res.json()["user_owned_shares"] == 5

    # Investor A sees 5 shares; Investor B still sees 0 and cannot sell Investor A's shares
    assert (await async_client.get("/api/v1/stocks/", headers=headers_a)).json()[0]["user_owned_shares"] == 5
    assert (await async_client.get("/api/v1/stocks/", headers=headers_b)).json()[0]["user_owned_shares"] == 0
    assert (
        await async_client.post("/api/v1/stocks/sell", json={"stock_id": stock_id, "shares": 1}, headers=headers_b)
    ).status_code == 400

    # Investor A cannot sell more shares than owned (6 > 5)
    oversell_res = await async_client.post(
        "/api/v1/stocks/sell",
        json={"stock_id": stock_id, "shares": 6},
        headers=headers_a,
    )
    assert oversell_res.status_code == 400

    # Valid partial sale updates holdings and available shares without altering wallet
    sell_res = await async_client.post(
        "/api/v1/stocks/sell",
        json={"stock_id": stock_id, "shares": 2},
        headers=headers_a,
    )
    assert sell_res.status_code == 200
    assert sell_res.json()["remaining_shares"] == initial_avail - 3
    assert sell_res.json()["user_owned_shares"] == 3
    assert (await async_client.get("/api/v1/stocks/", headers=headers_a)).json()[0]["user_owned_shares"] == 3

    # Verify wallet balance untouched and zero fake transactions created; DB constraints hold
    async with async_session() as session:
        wallet_row = (await session.execute(select(Wallet).filter(Wallet.user_id == investor_a.id))).scalar_one()
        assert wallet_row.balance == 1000.0
        tx_rows = (await session.execute(select(WalletTransaction).filter(WalletTransaction.user_id == investor_a.id))).scalars().all()
        assert tx_rows == []

        # Duplicate (user_id, stock_id) rejected by unique constraint
        session.add(StockHolding(user_id=investor_a.id, stock_id=stock_id, shares_owned=1))
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

        # Negative shares_owned rejected by DB CHECK constraint
        session.add(StockHolding(user_id=investor_b.id, stock_id=stock_id, shares_owned=-1))
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()


@pytest.mark.asyncio
async def test_teams_auth_captain_ownership_and_invitations(async_client: AsyncClient, test_engine):
    user_a, headers_a = await _create_user(
        test_engine, email="p3_team_a@example.com", full_name="Captain A"
    )
    user_b, headers_b = await _create_user(
        test_engine, email="p3_team_b@example.com", full_name="Player B"
    )
    _, admin_headers = await _create_user(
        test_engine, email="p3_team_admin@example.com", full_name="Team Admin", role="admin"
    )

    # Unauthenticated & ghost -> 401
    for hdrs in ({}, _ghost_headers()):
        assert (await async_client.get("/api/v1/teams/", headers=hdrs)).status_code == 401
        assert (await async_client.post("/api/v1/teams/", json={"name": "Rogue Squad"}, headers=hdrs)).status_code == 401
        assert (await async_client.post("/api/v1/teams/1/members", json={"name": "X"}, headers=hdrs)).status_code == 401

    # Seeded legacy team has no fabricated placeholder members
    initial_teams = await async_client.get("/api/v1/teams/", headers=headers_a)
    assert initial_teams.status_code == 200
    assert initial_teams.json()[0]["members"] == []

    # Validation on team name
    assert (
        await async_client.post("/api/v1/teams/", json={"name": "A"}, headers=headers_a)
    ).status_code == 400

    # Captain A creates a team -> server assigns captain_id & auto-persists Captain TeamMember
    create_res = await async_client.post(
        "/api/v1/teams/",
        json={"name": "Bengaluru Strikers"},
        headers=headers_a,
    )
    assert create_res.status_code == 200
    team_data = create_res.json()
    team_id = team_data["id"]
    assert team_data["captain_id"] == user_a.id
    assert len(team_data["members"]) == 1
    assert team_data["members"][0]["user_id"] == user_a.id
    assert team_data["members"][0]["role"] == "Captain"
    assert team_data["members"][0]["status"] == "active"

    # Non-captain User B cannot invite into Captain A's team
    assert (
        await async_client.post(
            f"/api/v1/teams/{team_id}/members",
            json={"name": "Intruder"},
            headers=headers_b,
        )
    ).status_code == 403

    # Missing team returns 404, missing target user returns 404, invalid/empty invite returns 400
    assert (
        await async_client.post("/api/v1/teams/999999/members", json={"name": "Nobody"}, headers=headers_a)
    ).status_code == 404
    assert (
        await async_client.post(f"/api/v1/teams/{team_id}/members", json={"user_id": 999999}, headers=headers_a)
    ).status_code == 404
    assert (
        await async_client.post(f"/api/v1/teams/{team_id}/members", json={"user_id": 0}, headers=headers_a)
    ).status_code == 400
    assert (
        await async_client.post(f"/api/v1/teams/{team_id}/members", json={}, headers=headers_a)
    ).status_code == 400

    # Inviting the captain again must return 409 Conflict
    assert (
        await async_client.post(
            f"/api/v1/teams/{team_id}/members",
            json={"user_id": user_a.id},
            headers=headers_a,
        )
    ).status_code == 409

    # Captain A invites via user_id (invite_members_screen) and via name+role (team_management_screen)
    inv_uid = await async_client.post(
        f"/api/v1/teams/{team_id}/members",
        json={"user_id": user_b.id},
        headers=headers_a,
    )
    assert inv_uid.status_code == 200
    assert "Player B" in inv_uid.json()["message"]

    # Duplicate user_id invitation rejected with 409
    assert (
        await async_client.post(
            f"/api/v1/teams/{team_id}/members",
            json={"user_id": user_b.id},
            headers=headers_a,
        )
    ).status_code == 409

    inv_name = await async_client.post(
        f"/api/v1/teams/{team_id}/members",
        json={"name": "Rohan GK", "role": "Goalkeeper"},
        headers=headers_a,
    )
    assert inv_name.status_code == 200
    assert inv_name.json()["role"] == "Goalkeeper"

    # Duplicate name-based invitation (case-insensitive) rejected with 409
    assert (
        await async_client.post(
            f"/api/v1/teams/{team_id}/members",
            json={"name": "rohan gk", "role": "Forward"},
            headers=headers_a,
        )
    ).status_code == 409

    # Admin can invite cleanly and GET /teams/ returns all persisted members
    inv_admin = await async_client.post(
        f"/api/v1/teams/{team_id}/members",
        json={"name": "Admin Sub", "role": "Sub"},
        headers=admin_headers,
    )
    assert inv_admin.status_code == 200

    list_res = await async_client.get("/api/v1/teams/", headers=headers_b)
    assert list_res.status_code == 200
    team_entry = next(t for t in list_res.json() if t["id"] == team_id)
    member_names = [m["name"] for m in team_entry["members"]]
    assert member_names == ["Captain A", "Player B", "Rohan GK", "Admin Sub"]


@pytest.mark.asyncio
async def test_parking_concurrent_reservations_cannot_exceed_capacity(
    async_client: AsyncClient, test_engine
):
    user, headers = await _create_user(
        test_engine, email="p3_park_conc@example.com", full_name="Parking Racer"
    )

    async_session = async_sessionmaker(test_engine, expire_on_commit=False)
    async with async_session() as session:
        session.add_all(
            [
                ParkingReservation(
                    user_id=user.id,
                    vehicle_type="Car",
                    price=50.0,
                    status="reserved",
                )
                for _ in range(47)
            ]
        )
        await session.commit()

    responses = await asyncio.gather(
        *[
            async_client.post(
                "/api/v1/parking/reserve",
                json={"vehicle_type": "Car"},
                headers=headers,
            )
            for _ in range(10)
        ]
    )
    statuses = [r.status_code for r in responses]
    assert statuses.count(200) == 3
    assert statuses.count(400) == 7

    async with async_session() as session:
        total = (
            await session.execute(select(func.count(ParkingReservation.id)))
        ).scalar_one()
        assert total == 50


@pytest.mark.asyncio
async def test_parking_file_sqlite_concurrent_reservations_multi_connection(tmp_path):
    """Verify atomic 50-slot parking cap across separate SQLite DB connections (no StaticPool)."""
    from httpx import ASGITransport
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import sessionmaker
    from main import app
    from app.db.session import Base, get_db

    db_file = tmp_path / "concurrent_parking.db"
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
        user, headers = await _create_user(
            file_engine, email="p3_park_file@example.com", full_name="File Parking Racer"
        )
        async with FileSessionLocal() as session:
            session.add_all(
                [
                    ParkingReservation(
                        user_id=user.id,
                        vehicle_type="Bike",
                        price=50.0,
                        status="reserved",
                    )
                    for _ in range(48)
                ]
            )
            await session.commit()

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            responses = await asyncio.gather(
                *[
                    client.post(
                        "/api/v1/parking/reserve",
                        json={"vehicle_type": "EV"},
                        headers=headers,
                    )
                    for _ in range(10)
                ]
            )
            statuses = [r.status_code for r in responses]
            assert statuses.count(200) == 2
            assert statuses.count(400) == 8

        async with FileSessionLocal() as session:
            total = (
                await session.execute(select(func.count(ParkingReservation.id)))
            ).scalar_one()
            assert total == 50
    finally:
        if previous_override is not None:
            app.dependency_overrides[get_db] = previous_override
        else:
            app.dependency_overrides.pop(get_db, None)
        await file_engine.dispose()


@pytest.mark.asyncio
async def test_stocks_concurrent_buy_and_sell_prevent_overselling(tmp_path):
    """Verify atomic stock purchases and sales on separate file SQLite connections and PostgreSQL SQL shape."""
    from httpx import ASGITransport
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import sessionmaker
    from main import app
    from app.db.session import Base, get_db

    db_file = tmp_path / "concurrent_stocks.db"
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
        user_a, headers_a = await _create_user(
            file_engine, email="p3_stock_conc_a@example.com", full_name="Concurrent Buyer"
        )
        async with FileSessionLocal() as session:
            stock = StockShare(share_price=150.0, price_change_percentage=2.5, available_shares=5)
            session.add(stock)
            await session.commit()
            await session.refresh(stock)
            stock_id = stock.id

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 10 concurrent buys of 2 shares against 5 available -> strictly 2 succeed (4 bought, 1 left)
            buy_results = await asyncio.gather(
                *[
                    client.post(
                        "/api/v1/stocks/buy",
                        json={"stock_id": stock_id, "shares": 2},
                        headers=headers_a,
                    )
                    for _ in range(10)
                ]
            )
            buy_codes = [r.status_code for r in buy_results]
            assert buy_codes.count(200) == 2
            assert buy_codes.count(400) == 8

            # 10 concurrent sells of 3 shares when user owns 4 -> strictly 1 succeeds (1 owned left)
            sell_results = await asyncio.gather(
                *[
                    client.post(
                        "/api/v1/stocks/sell",
                        json={"stock_id": stock_id, "shares": 3},
                        headers=headers_a,
                    )
                    for _ in range(10)
                ]
            )
            sell_codes = [r.status_code for r in sell_results]
            assert sell_codes.count(200) == 1
            assert sell_codes.count(400) == 9

        async with FileSessionLocal() as session:
            stock_row = (await session.execute(select(StockShare).filter(StockShare.id == stock_id))).scalar_one()
            hold_row = (
                await session.execute(
                    select(StockHolding).filter(
                        StockHolding.user_id == user_a.id,
                        StockHolding.stock_id == stock_id,
                    )
                )
            ).scalar_one()
            assert hold_row.shares_owned == 1
            assert stock_row.available_shares == 4
    finally:
        if previous_override is not None:
            app.dependency_overrides[get_db] = previous_override
        else:
            app.dependency_overrides.pop(get_db, None)
        await file_engine.dispose()

    # Verify PostgreSQL row-lock & DDL compatibility
    pg_stmt = str(
        select(StockHolding)
        .filter(StockHolding.user_id == 1, StockHolding.stock_id == 1)
        .with_for_update()
        .compile(dialect=postgresql.dialect())
    )
    assert "FOR UPDATE" in pg_stmt
    pg_holding_ddl = str(CreateTable(StockHolding.__table__).compile(dialect=postgresql.dialect()))
    pg_member_ddl = str(CreateTable(TeamMember.__table__).compile(dialect=postgresql.dialect()))
    assert "uq_stock_holding_user_stock" in pg_holding_ddl
    assert "shares_owned >= 0" in pg_holding_ddl
    assert "uq_team_member_team_user" in pg_member_ddl


@pytest.mark.asyncio
async def test_existing_db_auto_migration_preserves_data_and_is_idempotent(tmp_path):
    """Verify run_auto_migrations adds stock_holdings & team_members without altering legacy records."""
    from httpx import ASGITransport
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import sessionmaker
    import main as main_module
    from app.db.session import get_db

    db_file = tmp_path / "legacy_pre_mig.db"
    legacy_engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 15},
    )

    # Seed pre-migration database WITHOUT stock_holdings or team_members
    async with legacy_engine.begin() as conn:
        for ddl in (
            """CREATE TABLE users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                firebase_uid VARCHAR UNIQUE,
                email VARCHAR UNIQUE,
                full_name VARCHAR,
                role VARCHAR DEFAULT 'user',
                phone VARCHAR,
                hashed_password VARCHAR,
                is_verified BOOLEAN DEFAULT 1,
                owner_status VARCHAR DEFAULT 'approved'
            )""",
            """CREATE TABLE turfs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name VARCHAR,
                location VARCHAR,
                price_per_hour FLOAT
            )""",
            """CREATE TABLE slots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                turf_id INTEGER REFERENCES turfs(id),
                start_time TIMESTAMP,
                end_time TIMESTAMP
            )""",
            """CREATE TABLE matches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title VARCHAR
            )""",
            """CREATE TABLE tournaments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title VARCHAR
            )""",
            """CREATE TABLE otp_codes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                identifier VARCHAR,
                code VARCHAR,
                created_at TIMESTAMP,
                expires_at TIMESTAMP,
                is_used BOOLEAN DEFAULT 0
            )""",
            """CREATE TABLE teams (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name VARCHAR,
                captain_id INTEGER REFERENCES users(id),
                matches_played INTEGER DEFAULT 12,
                wins INTEGER DEFAULT 9,
                goals_scored INTEGER DEFAULT 32,
                rank INTEGER DEFAULT 2
            )""",
            """CREATE TABLE stock_shares (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                turf_id INTEGER REFERENCES turfs(id),
                share_price FLOAT DEFAULT 128.75,
                price_change_percentage FLOAT DEFAULT 6.99,
                available_shares INTEGER DEFAULT 1000
            )""",
            """CREATE TABLE parking_reservations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER REFERENCES users(id),
                turf_id INTEGER REFERENCES turfs(id),
                vehicle_type VARCHAR DEFAULT 'Car',
                price FLOAT DEFAULT 50.0,
                status VARCHAR DEFAULT 'reserved'
            )""",
        ):
            await conn.execute(text(ddl))

        await conn.execute(
            text("INSERT INTO users (id, firebase_uid, email, full_name, role) VALUES (1, 'legacy_u1', 'legacy@example.com', 'Legacy Player', 'user')")
        )
        await conn.execute(
            text("INSERT INTO turfs (id, name, location, price_per_hour) VALUES (1, 'Legacy Turf', 'BLR', 1000.0)")
        )
        await conn.execute(
            text("INSERT INTO stock_shares (id, turf_id, share_price, price_change_percentage, available_shares) VALUES (1, 1, 200.0, 4.5, 500)")
        )
        await conn.execute(
            text("INSERT INTO teams (id, name, captain_id, matches_played, wins, goals_scored, rank) VALUES (1, 'Legacy United', 1, 5, 3, 12, 4)")
        )
        await conn.execute(
            text("INSERT INTO parking_reservations (id, user_id, turf_id, vehicle_type, price, status) VALUES (1, 1, 1, 'Car', 50.0, 'reserved')")
        )

    LegacySessionLocal = sessionmaker(legacy_engine, class_=AsyncSession, expire_on_commit=False)

    async def override_legacy_db():
        async with LegacySessionLocal() as session:
            yield session

    orig_engine = main_module.engine
    prev_override = main_module.app.dependency_overrides.get(get_db)
    main_module.engine = legacy_engine
    main_module.app.dependency_overrides[get_db] = override_legacy_db
    try:
        # Run auto-migrations twice to verify idempotency and safety
        await main_module.run_auto_migrations()
        await main_module.run_auto_migrations()

        async with legacy_engine.connect() as conn:
            tables_res = await conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
            table_names = {row[0] for row in tables_res.fetchall()}
            assert "stock_holdings" in table_names
            assert "team_members" in table_names

            # All pre-existing rows intact and zero invented holdings/members
            assert (await conn.execute(text("SELECT full_name FROM users WHERE id = 1"))).scalar_one() == "Legacy Player"
            assert (await conn.execute(text("SELECT available_shares FROM stock_shares WHERE id = 1"))).scalar_one() == 500
            assert (await conn.execute(text("SELECT name FROM teams WHERE id = 1"))).scalar_one() == "Legacy United"
            assert (await conn.execute(text("SELECT COUNT(*) FROM parking_reservations"))).scalar_one() == 1
            assert (await conn.execute(text("SELECT COUNT(*) FROM stock_holdings"))).scalar_one() == 0
            assert (await conn.execute(text("SELECT COUNT(*) FROM team_members"))).scalar_one() == 0

        legacy_tok = create_access_token(
            {"uid": "legacy_u1", "user_id": 1, "email": "legacy@example.com", "role": "user"}
        )
        legacy_headers = {"Authorization": f"Bearer {legacy_tok}"}
        async with AsyncClient(transport=ASGITransport(app=main_module.app), base_url="http://test") as client:
            # Existing user starts with 0 owned shares and cannot sell shares they do not own
            st = await client.get("/api/v1/stocks/", headers=legacy_headers)
            assert st.status_code == 200
            assert st.json()[0]["user_owned_shares"] == 0
            assert (
                await client.post("/api/v1/stocks/sell", json={"stock_id": 1, "shares": 1}, headers=legacy_headers)
            ).status_code == 400

            # Legacy team returns empty members (never fabricated) and allows captain invite to persist
            tm = await client.get("/api/v1/teams/", headers=legacy_headers)
            assert tm.status_code == 200
            assert tm.json()[0]["name"] == "Legacy United"
            assert tm.json()[0]["members"] == []

            inv = await client.post(
                "/api/v1/teams/1/members",
                json={"name": "First Persisted Recruit", "role": "Striker"},
                headers=legacy_headers,
            )
            assert inv.status_code == 200
            tm_after = await client.get("/api/v1/teams/", headers=legacy_headers)
            assert len(tm_after.json()[0]["members"]) == 1
            assert tm_after.json()[0]["members"][0]["name"] == "First Persisted Recruit"
    finally:
        main_module.engine = orig_engine
        if prev_override is not None:
            main_module.app.dependency_overrides[get_db] = prev_override
        else:
            main_module.app.dependency_overrides.pop(get_db, None)
        await legacy_engine.dispose()
