from datetime import datetime, timedelta
from types import SimpleNamespace
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import sessionmaker

from app.core.notifications import send_to_user
from app.core.security import create_access_token
from app.db.models import (
    Booking,
    CommunityPost,
    DirectMessage,
    FCMToken,
    Favorite,
    Match,
    MatchParticipant,
    OTPCode,
    ParkingReservation,
    Review,
    Slot,
    StockHolding,
    StockShare,
    Team,
    TeamMember,
    Tournament,
    TournamentRegistration,
    Turf,
    User,
    Wallet,
    WalletTransaction,
)


@pytest.mark.asyncio
async def test_fcm_token_upsert_rebind_multidevice_and_pruning(
    async_client: AsyncClient, test_engine, monkeypatch
):
    TestingSessionLocal = sessionmaker(
        test_engine, class_=AsyncSession, expire_on_commit=False
    )
    async with TestingSessionLocal() as session:
        user_a = User(
            firebase_uid="usr_fcm_a",
            email="fcma@test.com",
            full_name="FCM User A",
            role="user",
            owner_status="approved",
        )
        user_b = User(
            firebase_uid="usr_fcm_b",
            email="fcmb@test.com",
            full_name="FCM User B",
            role="user",
            owner_status="approved",
        )
        session.add_all([user_a, user_b])
        await session.commit()
        await session.refresh(user_a)
        await session.refresh(user_b)
        user_a_id, user_b_id = user_a.id, user_b.id

    headers_a = {
        "Authorization": f"Bearer {create_access_token({'user_id': user_a_id, 'uid': 'usr_fcm_a', 'role': 'user', 'token_version': 1})}"
    }
    headers_b = {
        "Authorization": f"Bearer {create_access_token({'user_id': user_b_id, 'uid': 'usr_fcm_b', 'role': 'user', 'token_version': 1})}"
    }

    # Invalid/blank tokens rejected
    bad_res = await async_client.post(
        "/api/v1/users/fcm-token", json={"token": "   "}, headers=headers_a
    )
    assert bad_res.status_code == 400

    # Register token1 for User A
    shared_device_token = "fcm_device_token_shared_123456"
    r1 = await async_client.post(
        "/api/v1/users/fcm-token",
        json={"token": shared_device_token},
        headers=headers_a,
    )
    assert r1.status_code == 200
    assert r1.json()["user_id"] == user_a_id

    # Idempotent repeat for User A
    r2 = await async_client.post(
        "/api/v1/users/fcm-token",
        json={"token": shared_device_token},
        headers=headers_a,
    )
    assert r2.status_code == 200
    assert r2.json()["id"] == r1.json()["id"]

    # Shared device switch: User B registers the SAME token -> rebinds without 500
    r3 = await async_client.post(
        "/api/v1/users/fcm-token",
        json={"token": shared_device_token},
        headers=headers_b,
    )
    assert r3.status_code == 200
    assert r3.json()["user_id"] == user_b_id

    # Multiple devices for User B
    second_device_token = "fcm_device_token_second_987654"
    r4 = await async_client.post(
        "/api/v1/users/fcm-token",
        json={"token": second_device_token},
        headers=headers_b,
    )
    assert r4.status_code == 200

    async with TestingSessionLocal() as session:
        rows_a = (
            await session.execute(select(FCMToken).filter(FCMToken.user_id == user_a_id))
        ).scalars().all()
        rows_b = (
            await session.execute(select(FCMToken).filter(FCMToken.user_id == user_b_id))
        ).scalars().all()
        assert len(rows_a) == 0
        assert {r.token for r in rows_b} == {shared_device_token, second_device_token}

    # Prune expired/invalid tokens automatically during send_to_user
    class _FakeUnregisteredError(Exception):
        code = "UNREGISTERED"

    async def _fake_send_fcm(tokens, title, body, data=None):
        return SimpleNamespace(
            success_count=1,
            failure_count=1,
            responses=[
                SimpleNamespace(success=False, exception=_FakeUnregisteredError("expired")),
                SimpleNamespace(success=True, exception=None),
            ],
        )

    monkeypatch.setattr("app.core.notifications.send_fcm_notification", _fake_send_fcm)
    async with TestingSessionLocal() as session:
        await send_to_user(session, user_b_id, "Test", "Hello")
        remaining = (
            await session.execute(select(FCMToken).filter(FCMToken.user_id == user_b_id))
        ).scalars().all()
        assert len(remaining) == 1

    # Unregister remaining token on logout
    del_res = await async_client.delete(
        "/api/v1/users/fcm-token",
        params={"token": remaining[0].token},
        headers=headers_b,
    )
    assert del_res.status_code == 200
    async with TestingSessionLocal() as session:
        assert (
            await session.execute(select(FCMToken).filter(FCMToken.user_id == user_b_id))
        ).scalars().all() == []


@pytest.mark.asyncio
async def test_account_deletion_cascades_safely_and_blocks_active_bookings(
    async_client: AsyncClient, test_engine, monkeypatch
):
    TestingSessionLocal = sessionmaker(
        test_engine, class_=AsyncSession, expire_on_commit=False
    )
    now = datetime.utcnow()
    deleted_fb_uids = []

    monkeypatch.setattr("app.api.api_v1.endpoints.users.firebase_admin._apps", {"default": object()})
    monkeypatch.setattr(
        "app.api.api_v1.endpoints.users.firebase_auth.delete_user",
        lambda uid: deleted_fb_uids.append(uid),
    )

    async with TestingSessionLocal() as session:
        user = User(
            firebase_uid="realFirebaseUid123",
            email="deluser@test.com",
            phone="+919911223344",
            full_name="Delete User",
            role="user",
            owner_status="approved",
        )
        owner = User(
            firebase_uid="own_del_owner",
            email="delowner@test.com",
            full_name="Delete Owner",
            role="owner",
            owner_status="approved",
        )
        session.add_all([user, owner])
        await session.flush()

        turf = Turf(
            name="Retention Arena",
            location="Bengaluru",
            price_per_hour=1000.0,
            owner_id=owner.id,
            status="approved",
        )
        session.add(turf)
        await session.flush()

        past_slot = Slot(
            turf_id=turf.id,
            start_time=now - timedelta(days=2),
            end_time=now - timedelta(days=2) + timedelta(hours=1),
            is_booked=True,
            capacity=1,
            current_bookings=1,
        )
        future_slot = Slot(
            turf_id=turf.id,
            start_time=now + timedelta(days=2),
            end_time=now + timedelta(days=2) + timedelta(hours=1),
            is_booked=True,
            capacity=1,
            current_bookings=1,
        )
        held_slot = Slot(
            turf_id=turf.id,
            start_time=now + timedelta(days=3),
            end_time=now + timedelta(days=3) + timedelta(hours=1),
            locked_by=user.id,
            locked_until=now + timedelta(minutes=10),
        )
        session.add_all([past_slot, future_slot, held_slot])
        await session.flush()

        past_booking = Booking(
            user_id=user.id,
            turf_id=turf.id,
            slot_id=past_slot.id,
            total_price=1000.0,
            status="confirmed",
        )
        future_booking = Booking(
            user_id=user.id,
            turf_id=turf.id,
            slot_id=future_slot.id,
            total_price=1000.0,
            status="confirmed",
        )
        wallet = Wallet(user_id=user.id, balance=250.0, coins=50)
        wtxn = WalletTransaction(
            user_id=user.id, title="Retained Txn", amount=250.0, transaction_type="credit"
        )
        fcm = FCMToken(user_id=user.id, token="fcm_delete_user_token_12345")
        fav = Favorite(user_id=user.id, turf_id=turf.id)
        rev = Review(user_id=user.id, turf_id=turf.id, rating=5, comment="Nice")
        otp = OTPCode(
            identifier="deluser@test.com",
            code="hash",
            purpose="login",
            expires_at=now + timedelta(minutes=5),
        )
        match = Match(creator_id=user.id, turf_id=turf.id, current_players_count=2)
        stock = StockShare(turf_id=turf.id)
        team = Team(name="Temp Team", captain_id=user.id)
        tourn = Tournament(title="Cup", creator_id=user.id)
        post = CommunityPost(user_id=user.id, content="Hello")
        dm = DirectMessage(
            room_id="dm_u1_u2",
            sender_id=user.id,
            recipient_id=owner.id,
            sender_name="Delete User",
            message="Hi",
        )
        park = ParkingReservation(user_id=user.id, turf_id=turf.id, status="reserved")
        session.add_all(
            [
                past_booking,
                future_booking,
                wallet,
                wtxn,
                fcm,
                fav,
                rev,
                otp,
                match,
                stock,
                team,
                tourn,
                post,
                dm,
                park,
            ]
        )
        await session.flush()

        mp = MatchParticipant(match_id=match.id, user_id=user.id, player_name="Delete User")
        sh = StockHolding(user_id=user.id, stock_id=stock.id, shares_owned=2)
        tm = TeamMember(team_id=team.id, user_id=user.id, member_name="Delete User")
        treg = TournamentRegistration(
            tournament_id=tourn.id,
            user_id=user.id,
            team_name="Del Squad",
            captain_name="Delete User",
            contact_phone="+919911223344",
            contact_email="deluser@test.com",
        )
        session.add_all([mp, sh, tm, treg])
        await session.commit()

        user_id = user.id
        owner_id = owner.id
        future_booking_id = future_booking.id
        wtxn_id = wtxn.id
        past_booking_id = past_booking.id
        held_slot_id = held_slot.id
        dm_id = dm.id
        treg_id = treg.id
        turf_id = turf.id

    user_headers = {
        "Authorization": f"Bearer {create_access_token({'user_id': user_id, 'uid': 'realFirebaseUid123', 'role': 'user', 'token_version': 1})}"
    }
    owner_headers = {
        "Authorization": f"Bearer {create_access_token({'user_id': owner_id, 'uid': 'own_del_owner', 'role': 'owner', 'token_version': 1})}"
    }

    # Blocked while user has active upcoming confirmed booking
    blocked_res = await async_client.delete("/api/v1/users/me", headers=user_headers)
    assert blocked_res.status_code == 409

    # Blocked for owner while venue has active upcoming confirmed booking
    owner_blocked_res = await async_client.delete("/api/v1/users/me", headers=owner_headers)
    assert owner_blocked_res.status_code == 409

    # Cancel upcoming booking -> user deletion succeeds
    cancel_res = await async_client.post(
        f"/api/v1/bookings/{future_booking_id}/cancel", headers=user_headers
    )
    assert cancel_res.status_code == 200

    del_res = await async_client.delete("/api/v1/users/me", headers=user_headers)
    assert del_res.status_code == 200, del_res.text
    assert deleted_fb_uids == ["realFirebaseUid123"]

    # Subsequent /users/me fails cleanly
    assert (await async_client.get("/api/v1/users/me", headers=user_headers)).status_code in (401, 404)

    async with TestingSessionLocal() as session:
        assert (await session.execute(select(User).filter(User.id == user_id))).scalar_one_or_none() is None
        assert (await session.execute(select(FCMToken).filter(FCMToken.user_id == user_id))).scalars().all() == []
        assert (await session.execute(select(Favorite).filter(Favorite.user_id == user_id))).scalars().all() == []
        assert (await session.execute(select(Review).filter(Review.user_id == user_id))).scalars().all() == []
        assert (await session.execute(select(StockHolding).filter(StockHolding.user_id == user_id))).scalars().all() == []
        assert (await session.execute(select(MatchParticipant).filter(MatchParticipant.user_id == user_id))).scalars().all() == []
        assert (await session.execute(select(TeamMember).filter(TeamMember.user_id == user_id))).scalars().all() == []

        # Retained operational/financial rows with detached PII
        retained_wtxn = (await session.execute(select(WalletTransaction).filter(WalletTransaction.id == wtxn_id))).scalar_one()
        assert retained_wtxn.user_id is None
        retained_booking = (await session.execute(select(Booking).filter(Booking.id == past_booking_id))).scalar_one()
        assert retained_booking.user_id is None
        retained_dm = (await session.execute(select(DirectMessage).filter(DirectMessage.id == dm_id))).scalar_one()
        assert retained_dm.sender_id is None
        assert retained_dm.sender_name == "Deleted User"
        retained_treg = (await session.execute(select(TournamentRegistration).filter(TournamentRegistration.id == treg_id))).scalar_one()
        assert retained_treg.user_id is None
        assert retained_treg.contact_email is None
        released_slot = (await session.execute(select(Slot).filter(Slot.id == held_slot_id))).scalar_one()
        assert released_slot.locked_by is None

    # Now owner has zero upcoming bookings -> owner deletion succeeds and suspends orphaned approved turf
    owner_del_res = await async_client.delete("/api/v1/users/me", headers=owner_headers)
    assert owner_del_res.status_code == 200, owner_del_res.text
    async with TestingSessionLocal() as session:
        orphaned_turf = (await session.execute(select(Turf).filter(Turf.id == turf_id))).scalar_one()
        assert orphaned_turf.owner_id is None
        assert orphaned_turf.status == "suspended"
