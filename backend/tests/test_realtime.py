import json
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import sessionmaker

from app.core.security import create_access_token
from app.core.websocket_manager import ws_manager
from app.db.models import DirectMessage, Team, TeamMember, Turf, User
from app.db.session import get_db
from main import app


def _override_db_for_test(test_engine):
    TestingSessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)

    async def override_get_db():
        async with TestingSessionLocal() as session:
            yield session

    return TestingSessionLocal, override_get_db


async def _seed_user(session_maker, *, email: str, role: str = "user", owner_status: str = "approved", full_name: str = "Test Player"):
    async with session_maker() as session:
        user = User(
            firebase_uid=f"rt_{email}",
            email=email,
            full_name=full_name,
            role=role,
            owner_status=owner_status,
            is_verified=True,
            token_version=1,
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        token = create_access_token({
            "uid": user.firebase_uid,
            "user_id": user.id,
            "email": user.email,
            "role": user.role,
            "token_version": user.token_version,
        })
        return user, token


@pytest.mark.asyncio
async def test_websocket_requires_auth_and_blocks_client_domain_spoofing(test_engine):
    TestingSessionLocal, override_get_db = _override_db_for_test(test_engine)
    app.dependency_overrides[get_db] = override_get_db
    try:
        user, token = await _seed_user(TestingSessionLocal, email="rt_player@example.com")
        client = TestClient(app)

        # Unauthenticated WS connection must be rejected
        with pytest.raises(Exception):
            with client.websocket_connect("/api/v1/ws/scoreboard"):
                pass

        # Authenticated WS ignores spoofed client domain event and replies to ping
        with client.websocket_connect(
            "/api/v1/ws/scoreboard",
            headers={"Authorization": f"Bearer {token}"},
        ) as ws:
            ws.send_json({"type": "score_update", "match_id": 1, "team_a_score": 99, "team_b_score": 0})
            ws.send_json({"type": "ping"})
            data = ws.receive_json()
            assert data == {"type": "pong"}
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_backend_broadcast_reaches_authorized_websocket_clients(test_engine):
    TestingSessionLocal, override_get_db = _override_db_for_test(test_engine)
    app.dependency_overrides[get_db] = override_get_db
    try:
        player, player_token = await _seed_user(TestingSessionLocal, email="rt_slots@example.com")
        owner, owner_token = await _seed_user(
            TestingSessionLocal,
            email="rt_owner@example.com",
            role="owner",
            owner_status="approved",
            full_name="Turf Owner",
        )
        async with TestingSessionLocal() as session:
            turf = Turf(
                id=99,
                name="Realtime Arena",
                location="Bengaluru",
                price_per_hour=1200.0,
                owner_id=owner.id,
                status="approved",
            )
            team = Team(id=1, name="Titans", captain_id=player.id)
            session.add_all([turf, team])
            await session.flush()
            session.add(
                TeamMember(
                    team_id=1,
                    user_id=player.id,
                    member_name=player.full_name,
                    role="Captain",
                    status="active",
                    invited_by=player.id,
                )
            )
            await session.commit()

        client = TestClient(app)

        with client.websocket_connect(
            "/api/v1/ws/slots/99",
            headers={"Authorization": f"Bearer {player_token}"},
        ) as ws:
            await ws_manager.broadcast("slots_99", {
                "type": "slot_locked",
                "slot_id": 100,
                "turf_id": 99,
                "locked_by": player.id,
            })
            received = ws.receive_json()
            assert received["type"] == "slot_locked"
            assert received["slot_id"] == 100
            assert received["turf_id"] == 99

        # Authorized user receives personal session events
        with client.websocket_connect(
            f"/api/v1/ws/user/{player.id}",
            headers={"Authorization": f"Bearer {player_token}"},
        ) as ws_user:
            await ws_manager.send_to_user(player.id, {"type": "wallet_updated", "balance": 750.0, "coins": 120})
            received_user = ws_user.receive_json()
            assert received_user["type"] == "wallet_updated"
            assert received_user["balance"] == 750.0

        # Approved owner receives booking requests only for their turf
        with client.websocket_connect(
            "/api/v1/ws/booking_requests",
            headers={"Authorization": f"Bearer {owner_token}"},
        ) as ws_owner:
            await ws_manager.broadcast_booking_request_for_turf(
                99,
                owner.id,
                {"type": "new_booking_request", "id": 777, "turf_id": 99, "name": "Alwin"},
            )
            req_event = ws_owner.receive_json()
            assert req_event["type"] == "new_booking_request"
            assert req_event["id"] == 777

        # Actual team member can exchange server-authenticated chat messages on team room 1
        with client.websocket_connect(
            "/api/v1/ws/chat/1",
            headers={"Authorization": f"Bearer {player_token}"},
        ) as ws_team:
            ws_team.send_json({"sender": "Spoofed Admin", "sender_id": 99999, "text": "Let's play!"})
            chat_evt = ws_team.receive_json()
            assert chat_evt["sender_id"] == player.id
            assert chat_evt["sender"] == player.full_name
            assert chat_evt["text"] == "Let's play!"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_check_availability_endpoint(async_client):
    res = await async_client.get("/api/v1/users/check-availability?email=unique_player_999@example.com")
    assert res.status_code == 200
    assert res.json()["available"] is True


async def _assert_public_channel_hardening(
    test_engine,
    *,
    ws_path: str,
    channel_name: str,
    spoof_payload: dict,
    server_payload: dict,
    email: str,
    approved_turf_id: int | None = None,
    pending_turf_id: int | None = None,
):
    TestingSessionLocal, override_get_db = _override_db_for_test(test_engine)
    app.dependency_overrides[get_db] = override_get_db
    try:
        player, token = await _seed_user(TestingSessionLocal, email=email, full_name="Channel Tester")
        if approved_turf_id is not None or pending_turf_id is not None:
            owner, _ = await _seed_user(
                TestingSessionLocal,
                email=f"owner_{email}",
                role="owner",
                owner_status="approved",
                full_name="Channel Owner",
            )
            async with TestingSessionLocal() as session:
                if approved_turf_id is not None:
                    session.add(
                        Turf(
                            id=approved_turf_id,
                            name="Approved Pitch",
                            location="City",
                            price_per_hour=1000.0,
                            owner_id=owner.id,
                            status="approved",
                        )
                    )
                if pending_turf_id is not None:
                    session.add(
                        Turf(
                            id=pending_turf_id,
                            name="Pending Pitch",
                            location="City",
                            price_per_hour=900.0,
                            owner_id=owner.id,
                            status="pending",
                        )
                    )
                await session.commit()

        with TestClient(app) as client:
            # 1. Unauthenticated connection must fail
            with pytest.raises(Exception):
                with client.websocket_connect(ws_path):
                    pass

            if pending_turf_id is not None:
                with pytest.raises(Exception):
                    with client.websocket_connect(
                        f"/api/v1/ws/reviews/{pending_turf_id}",
                        headers={"Authorization": f"Bearer {token}"},
                    ):
                        pass

            # 2. Client-supplied domain events must be dropped; server broadcast is delivered
            with client.websocket_connect(
                ws_path,
                headers={"Authorization": f"Bearer {token}"},
            ) as ws:
                ws.send_json(spoof_payload)
                ws.send_json({"type": "ping"})
                assert ws.receive_json() == {"type": "pong"}

                await ws_manager.broadcast(channel_name, server_payload)
                delivered = ws.receive_json()
                for key, expected_val in server_payload.items():
                    assert delivered[key] == expected_val
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_websocket_parking_auth_spoof_drop_and_broadcast(test_engine):
    await _assert_public_channel_hardening(
        test_engine,
        ws_path="/api/v1/ws/parking",
        channel_name="parking",
        spoof_payload={"type": "parking_updated", "available_slots": 999},
        server_payload={"type": "parking_updated", "available_slots": 22, "total_slots": 50},
        email="rt_parking@example.com",
    )


@pytest.mark.asyncio
async def test_websocket_tournaments_auth_spoof_drop_and_broadcast(test_engine):
    await _assert_public_channel_hardening(
        test_engine,
        ws_path="/api/v1/ws/tournaments",
        channel_name="tournaments",
        spoof_payload={"type": "tournament_created", "tournament_id": 99, "title": "Fake Cup"},
        server_payload={"type": "tournament_created", "tournament_id": 99, "title": "Winter Cup"},
        email="rt_tournaments@example.com",
    )


@pytest.mark.asyncio
async def test_websocket_teams_auth_spoof_drop_and_broadcast(test_engine):
    await _assert_public_channel_hardening(
        test_engine,
        ws_path="/api/v1/ws/teams",
        channel_name="teams",
        spoof_payload={"type": "member_joined", "team_id": 1, "member": {"name": "Spoofer"}},
        server_payload={"type": "member_joined", "team_id": 1, "member": {"name": "Cristiano"}},
        email="rt_teams@example.com",
    )


@pytest.mark.asyncio
async def test_websocket_stocks_auth_spoof_drop_and_broadcast(test_engine):
    await _assert_public_channel_hardening(
        test_engine,
        ws_path="/api/v1/ws/stocks",
        channel_name="stocks",
        spoof_payload={"type": "stock_traded", "stock_id": 1, "action": "buy", "shares": 9999},
        server_payload={"type": "stock_traded", "stock_id": 1, "action": "buy", "shares": 10},
        email="rt_stocks@example.com",
    )


@pytest.mark.asyncio
async def test_websocket_community_auth_spoof_drop_and_broadcast(test_engine):
    await _assert_public_channel_hardening(
        test_engine,
        ws_path="/api/v1/ws/community",
        channel_name="community",
        spoof_payload={"type": "new_post", "id": 55, "content": "Spoofed Post"},
        server_payload={"type": "new_post", "id": 55, "content": "Match was lit!"},
        email="rt_community@example.com",
    )


@pytest.mark.asyncio
async def test_websocket_reviews_auth_spoof_drop_and_broadcast(test_engine):
    await _assert_public_channel_hardening(
        test_engine,
        ws_path="/api/v1/ws/reviews/88",
        channel_name="reviews_88",
        spoof_payload={"type": "new_review", "turf_id": 88, "rating": 5},
        server_payload={"type": "new_review", "turf_id": 88, "rating": 5, "comment": "Great pitch"},
        email="rt_reviews@example.com",
        approved_turf_id=88,
        pending_turf_id=89,
    )
