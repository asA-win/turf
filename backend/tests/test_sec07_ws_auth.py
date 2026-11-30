from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.future import select
from sqlalchemy.orm import sessionmaker

from app.core.security import create_access_token, hash_password
from app.core.websocket_manager import ws_manager
from app.db.models import DirectMessage, Team, TeamMember, Turf, User
from app.db.session import Base, get_db
from main import app


def _override_db(test_engine):
    TestingSessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)

    async def override_get_db():
        async with TestingSessionLocal() as session:
            yield session

    return TestingSessionLocal, override_get_db


async def _make_user(
    session_maker,
    *,
    email: str,
    full_name: str,
    role: str = "user",
    owner_status: str = "approved",
    password: str = "Sec07Pass!123",
):
    async with session_maker() as session:
        user = User(
            firebase_uid=f"sec07_{email}",
            email=email,
            full_name=full_name,
            role=role,
            owner_status=owner_status,
            hashed_password=hash_password(password),
            is_verified=True,
            token_version=1,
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
                "token_version": user.token_version,
            }
        )
        return user, token


@pytest.mark.asyncio
async def test_token_version_revocation_on_logout_and_password_changes(
    async_client: AsyncClient, test_engine, monkeypatch
):
    """SEC-07: /auth/logout, change-password, reset-password, and admin/change-password invalidate prior JWTs."""
    TestingSessionLocal, _ = _override_db(test_engine)

    # 1. Register user and verify JWT works
    reg = await async_client.post(
        "/api/v1/auth/register",
        json={
            "email": "sec07_logout@example.com",
            "password": "LogoutPass!123",
            "full_name": "Logout User",
        },
    )
    assert reg.status_code == 200
    tok1 = reg.json()["access_token"]
    assert (await async_client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {tok1}"})).status_code == 200

    # 2. POST /api/v1/auth/logout bumps token_version -> tok1 immediately rejected (401)
    logout_res = await async_client.post(
        "/api/v1/auth/logout",
        headers={"Authorization": f"Bearer {tok1}"},
    )
    assert logout_res.status_code == 200
    assert (await async_client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {tok1}"})).status_code == 401

    # 3. Re-login issues fresh JWT with token_version=2
    login_res = await async_client.post(
        "/api/v1/auth/login",
        json={"email": "sec07_logout@example.com", "password": "LogoutPass!123"},
    )
    assert login_res.status_code == 200
    tok2 = login_res.json()["access_token"]
    assert (await async_client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {tok2}"})).status_code == 200

    # 4. change-password immediately revokes tok2
    cp_res = await async_client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {tok2}"},
        json={"old_password": "LogoutPass!123", "new_password": "NewLogoutPass!456"},
    )
    assert cp_res.status_code == 200
    assert (await async_client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {tok2}"})).status_code == 401

    # 5. Tampered / non-matching token_version JWT rejected
    stale_tv_token = create_access_token(
        {"uid": f"usr_sec07_logout_example_com", "email": "sec07_logout@example.com", "token_version": 1}
    )
    assert (
        await async_client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {stale_tv_token}"})
    ).status_code == 401

    # 6. Admin change-password invalidates prior admin JWT
    admin, admin_tok1 = await _make_user(
        TestingSessionLocal,
        email="sec07_admin_pw@example.com",
        full_name="Admin User",
        role="admin",
        password="AdminOldPass!123",
    )
    acp_res = await async_client.post(
        "/api/v1/admin/change-password",
        headers={"Authorization": f"Bearer {admin_tok1}"},
        json={"current_password": "AdminOldPass!123", "new_password": "AdminNewPass!456"},
    )
    assert acp_res.status_code == 200
    assert (
        await async_client.get("/api/v1/admin/overview", headers={"Authorization": f"Bearer {admin_tok1}"})
    ).status_code == 401


@pytest.mark.asyncio
async def test_ws_authentication_header_subprotocol_expiry_and_revocation(test_engine, monkeypatch):
    """SEC-07: WS accepts valid header/subprotocol JWTs and rejects missing, expired, logged-out, and revoked Firebase tokens."""
    TestingSessionLocal, override_get_db = _override_db(test_engine)
    app.dependency_overrides[get_db] = override_get_db
    try:
        user, token = await _make_user(
            TestingSessionLocal,
            email="sec07_ws_auth@example.com",
            full_name="WS Auth User",
        )
        client = TestClient(app)

        # Reject missing / invalid / expired tokens across WS routes
        expired_tok = create_access_token(
            {"uid": user.firebase_uid, "user_id": user.id, "token_version": 1},
            expires_delta=timedelta(minutes=-1),
        )
        for path in (
            "/api/v1/ws/scoreboard",
            "/api/v1/ws/community",
            "/api/v1/ws/booking_updates",
            "/api/v1/ws/booking_requests",
            f"/api/v1/ws/user/{user.id}",
            "/api/v1/ws/chat_inbox",
            "/api/v1/ws/channel/user_1",
        ):
            for headers in ({}, {"Authorization": "Bearer invalid.jwt.value"}, {"Authorization": f"Bearer {expired_tok}"}):
                with pytest.raises(Exception):
                    with client.websocket_connect(path, headers=headers):
                        pass

        # Header Authorization Bearer works
        with client.websocket_connect(
            "/api/v1/ws/scoreboard",
            headers={"Authorization": f"Bearer {token}"},
        ) as ws:
            ws.send_json({"type": "ping"})
            assert ws.receive_json() == {"type": "pong"}

        # Subprotocol fallback bearer.<token> works cleanly
        with client.websocket_connect(
            "/api/v1/ws/scoreboard",
            subprotocols=[f"bearer.{token}"],
        ) as ws_sub:
            ws_sub.send_json({"type": "ping"})
            assert ws_sub.receive_json() == {"type": "pong"}

        # Revoked Firebase token fails check_revoked=True check
        seen_check_revoked = {"called": False}

        def fake_verify_firebase(tok: str, check_revoked: bool = False):
            seen_check_revoked["called"] = check_revoked
            if tok == "revoked-fb-tok":
                raise ValueError("Token has been revoked")
            if tok == "valid-fb-tok":
                return {"uid": user.firebase_uid, "email": user.email, "email_verified": True}
            raise ValueError("Invalid token")

        monkeypatch.setattr("app.core.security.auth.verify_id_token", fake_verify_firebase)
        with pytest.raises(Exception):
            with client.websocket_connect(
                "/api/v1/ws/scoreboard",
                headers={"Authorization": "Bearer revoked-fb-tok"},
            ):
                pass
        assert seen_check_revoked["called"] is True

        with client.websocket_connect(
            "/api/v1/ws/scoreboard",
            headers={"Authorization": "Bearer valid-fb-tok"},
        ) as ws_fb:
            ws_fb.send_json({"type": "ping"})
            assert ws_fb.receive_json() == {"type": "pong"}

        # After /auth/logout, previously accepted backend JWT fails WS handshake
        logout_res = client.post(
            "/api/v1/auth/logout",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert logout_res.status_code == 200
        with pytest.raises(Exception):
            with client.websocket_connect(
                "/api/v1/ws/scoreboard",
                headers={"Authorization": f"Bearer {token}"},
            ):
                pass
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_ws_channel_authorization_and_cross_tenant_isolation(test_engine):
    """SEC-07: Enforce user_{id}, owner booking_requests/booking_updates, turf visibility, and wildcard denials."""
    TestingSessionLocal, override_get_db = _override_db(test_engine)
    app.dependency_overrides[get_db] = override_get_db
    try:
        cust_a, tok_a = await _make_user(TestingSessionLocal, email="custa@example.com", full_name="Alice Striker")
        cust_b, tok_b = await _make_user(TestingSessionLocal, email="custb@example.com", full_name="Bob Keeper")
        owner_a, tok_owner_a = await _make_user(
            TestingSessionLocal, email="ownera@example.com", full_name="Owner A", role="owner", owner_status="approved"
        )
        owner_b, tok_owner_b = await _make_user(
            TestingSessionLocal, email="ownerb@example.com", full_name="Owner B", role="owner", owner_status="approved"
        )
        pending_owner, tok_pending = await _make_user(
            TestingSessionLocal, email="pend@example.com", full_name="Pending Owner", role="owner", owner_status="pending"
        )
        admin, tok_admin = await _make_user(
            TestingSessionLocal, email="admin@example.com", full_name="Admin", role="admin"
        )

        async with TestingSessionLocal() as session:
            turf_a = Turf(id=201, name="Turf A", location="Loc A", price_per_hour=1000.0, owner_id=owner_a.id, status="approved")
            turf_b = Turf(id=202, name="Turf B", location="Loc B", price_per_hour=1200.0, owner_id=owner_b.id, status="approved")
            pending_turf = Turf(id=203, name="Pending Turf", location="Loc P", price_per_hour=800.0, owner_id=owner_a.id, status="pending")
            session.add_all([turf_a, turf_b, pending_turf])
            await session.commit()

        with TestClient(app) as client:
            # 1. Cross-user /ws/user/{id} blocked, invalid ID blocked, own allowed, admin allowed
            with pytest.raises(Exception):
                with client.websocket_connect(f"/api/v1/ws/user/{cust_b.id}", headers={"Authorization": f"Bearer {tok_a}"}):
                    pass
            with pytest.raises(Exception):
                with client.websocket_connect("/api/v1/ws/user/not_a_number", headers={"Authorization": f"Bearer {tok_a}"}):
                    pass
            with client.websocket_connect(f"/api/v1/ws/user/{cust_a.id}", headers={"Authorization": f"Bearer {tok_a}"}) as ws_u:
                ws_u.send_json({"type": "ping"})
                assert ws_u.receive_json() == {"type": "pong"}
            with client.websocket_connect(f"/api/v1/ws/user/{cust_a.id}", headers={"Authorization": f"Bearer {tok_admin}"}) as ws_adm_u:
                ws_adm_u.send_json({"type": "ping"})
                assert ws_adm_u.receive_json() == {"type": "pong"}

            # 2. Wildcard /channel/* arbitrary internal channels blocked
            for blocked in (
                f"/api/v1/ws/channel/user_{cust_a.id}",
                "/api/v1/ws/channel/booking_requests",
                "/api/v1/ws/channel/slots_201",
                "/api/v1/ws/channel/inbox_alice_striker",  # Bob cannot subscribe to Alice's inbox
            ):
                with pytest.raises(Exception):
                    with client.websocket_connect(blocked, headers={"Authorization": f"Bearer {tok_b}"}):
                        pass

            # 3. Customers & unapproved owners cannot connect to /ws/booking_requests
            for denied_tok in (tok_a, tok_pending):
                with pytest.raises(Exception):
                    with client.websocket_connect("/api/v1/ws/booking_requests", headers={"Authorization": f"Bearer {denied_tok}"}):
                        pass

            # 4. Cross-owner isolation on /ws/booking_requests & /ws/booking_updates
            with client.websocket_connect("/api/v1/ws/booking_requests", headers={"Authorization": f"Bearer {tok_owner_a}"}) as ws_req_a:
                with client.websocket_connect("/api/v1/ws/booking_requests", headers={"Authorization": f"Bearer {tok_owner_b}"}) as ws_req_b:
                    # Broadcast request for Turf A -> ONLY Owner A receives it, Owner B receives Turf B
                    await ws_manager.broadcast_booking_request_for_turf(
                        turf_a.id, owner_a.id, {"type": "new_booking_request", "id": 1, "turf_id": turf_a.id, "name": "Alice"}
                    )
                    await ws_manager.broadcast_booking_request_for_turf(
                        turf_b.id, owner_b.id, {"type": "new_booking_request", "id": 2, "turf_id": turf_b.id, "name": "Bob"}
                    )
                    evt_a = ws_req_a.receive_json()
                    evt_b = ws_req_b.receive_json()
                    assert evt_a["turf_id"] == turf_a.id
                    assert evt_b["turf_id"] == turf_b.id

            # 5. Customer A does not receive Customer B updates or Owner B rejection reason on /ws/booking_updates
            with client.websocket_connect("/api/v1/ws/booking_updates", headers={"Authorization": f"Bearer {tok_a}"}) as ws_upd_a:
                with client.websocket_connect("/api/v1/ws/booking_updates", headers={"Authorization": f"Bearer {tok_b}"}) as ws_upd_b:
                    await ws_manager.broadcast_booking_update(
                        {"type": "turf_rejected", "turf_id": turf_b.id, "owner_id": owner_b.id, "reason": "Private license issue"},
                        owner_id=owner_b.id,
                        turf_id=turf_b.id,
                    )
                    await ws_manager.broadcast_booking_update(
                        {"type": "booking_created", "booking_id": 500, "turf_id": turf_b.id},
                        target_user_ids=[cust_b.id],
                        owner_id=owner_b.id,
                        turf_id=turf_b.id,
                    )
                    await ws_manager.broadcast_booking_update(
                        {"type": "turf_created", "turf_id": turf_a.id, "name": "Public Turf A"},
                        public=True,
                    )
                    # First message Customer A gets MUST be Public Turf A (the earlier private events were skipped!)
                    a_msg = ws_upd_a.receive_json()
                    assert a_msg["type"] == "turf_created"
                    assert a_msg["turf_id"] == turf_a.id
                    b_msg = ws_upd_b.receive_json()
                    assert b_msg["type"] == "booking_created"
                    assert b_msg["booking_id"] == 500

            # 6. Pending turf slots/reviews hidden from customers/other owners, open to owning owner & admin
            for route in (f"/api/v1/ws/slots/{pending_turf.id}", f"/api/v1/ws/reviews/{pending_turf.id}"):
                for denied_tok in (tok_a, tok_owner_b):
                    with pytest.raises(Exception):
                        with client.websocket_connect(route, headers={"Authorization": f"Bearer {denied_tok}"}):
                            pass
                with client.websocket_connect(route, headers={"Authorization": f"Bearer {tok_owner_a}"}) as ws_own:
                    ws_own.send_json({"type": "ping"})
                    assert ws_own.receive_json() == {"type": "pong"}
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_ws_dm_team_chat_and_spoofing_protection(test_engine):
    """SEC-07: Strict DM room auth, no plaintext DM leak to chat_inbox, TeamMember check (incl. team 1), and spoof blocking."""
    TestingSessionLocal, override_get_db = _override_db(test_engine)
    app.dependency_overrides[get_db] = override_get_db
    try:
        alice, tok_alice = await _make_user(TestingSessionLocal, email="alice@example.com", full_name="Alice Alpha")
        bob, tok_bob = await _make_user(TestingSessionLocal, email="bob@example.com", full_name="Bob Beta")
        charlie, tok_charlie = await _make_user(TestingSessionLocal, email="charlie@example.com", full_name="Charlie Intruder")

        async with TestingSessionLocal() as session:
            session.add(
                DirectMessage(
                    room_id="dm_alicealpha_bobbeta",
                    sender_id=alice.id,
                    recipient_id=bob.id,
                    sender_name=alice.full_name,
                    message="Initial DM",
                )
            )
            team1 = Team(id=1, name="Turf Titans", captain_id=alice.id)
            session.add(team1)
            await session.flush()
            session.add_all([
                TeamMember(team_id=1, user_id=alice.id, member_name=alice.full_name, role="Captain", status="active", invited_by=alice.id),
                TeamMember(team_id=1, user_id=bob.id, member_name=bob.full_name, role="Forward", status="invited", invited_by=alice.id),
            ])
            await session.commit()

        client = TestClient(app)

        # 1. Charlie (non-participant) cannot join Alice<->Bob DM room or Team 1 chat (no demo bypass!)
        for forbidden_room in ("/api/v1/ws/chat/dm_alicealpha_bobbeta", "/api/v1/ws/chat/1", "/api/v1/ws/chat/team_1"):
            with pytest.raises(Exception):
                with client.websocket_connect(forbidden_room, headers={"Authorization": f"Bearer {tok_charlie}"}):
                    pass

        # 2. Alice<->Bob DM: plaintext message sent via WS stamps Alice's identity, reaches Bob's room/inbox, NEVER leaks to Charlie's chat_inbox!
        with client.websocket_connect("/api/v1/ws/chat/dm_alicealpha_bobbeta", headers={"Authorization": f"Bearer {tok_alice}"}) as ws_dm_a:
            with client.websocket_connect("/api/v1/ws/chat/dm_alicealpha_bobbeta", headers={"Authorization": f"Bearer {tok_bob}"}) as ws_dm_b:
                with client.websocket_connect("/api/v1/ws/chat_inbox", headers={"Authorization": f"Bearer {tok_charlie}"}) as ws_inbox_c:
                    with client.websocket_connect("/api/v1/ws/chat_inbox", headers={"Authorization": f"Bearer {tok_bob}"}) as ws_inbox_b:
                        # Spoofed domain event on chat room must be dropped
                        ws_dm_a.send_json({"type": "wallet_updated", "balance": 999999})
                        # Valid chat message with spoofed sender must have sender overwritten by server
                        ws_dm_a.send_json({"sender_id": charlie.id, "sender": "Impersonated", "text": "Secret strategy"})

                        msg_a = ws_dm_a.receive_json()
                        msg_b = ws_dm_b.receive_json()
                        inbox_b = ws_inbox_b.receive_json()
                        assert msg_a["text"] == "Secret strategy"
                        assert msg_a["sender_id"] == alice.id
                        assert msg_a["sender"] == "Alice Alpha"
                        assert msg_b["text"] == "Secret strategy"
                        assert inbox_b["text"] == "Secret strategy"
                        assert inbox_b["sender_id"] == alice.id

                        # Verify Charlie received NOTHING on chat_inbox using a ping barrier
                        ws_inbox_c.send_json({"type": "ping"})
                        assert ws_inbox_c.receive_json() == {"type": "pong"}

        # 3. Attacker cannot spoof wallet_updated on booking_updates or scoreboard events
        with client.websocket_connect("/api/v1/ws/booking_updates", headers={"Authorization": f"Bearer {tok_alice}"}) as ws_upd_a:
            with client.websocket_connect("/api/v1/ws/booking_updates", headers={"Authorization": f"Bearer {tok_charlie}"}) as ws_upd_c:
                ws_upd_c.send_json({"type": "wallet_updated", "balance": 999999})
                ws_upd_c.send_json({"type": "turf_approved", "turf_id": 1, "status": "approved"})
                ws_upd_a.send_json({"type": "ping"})
                assert ws_upd_a.receive_json() == {"type": "pong"}

        # 4. Public new_user_joined community broadcast must never include email
        monkeypatch_res = None
        captured = []
        orig_broadcast = ws_manager.broadcast

        async def _spy_broadcast(channel: str, message: dict):
            captured.append((channel, message))
            return await orig_broadcast(channel, message)

        # Verify via direct POST /api/v1/users/ with mocked Firebase
        from app.core import security as sec_mod
        orig_fb = sec_mod.auth.verify_id_token
        sec_mod.auth.verify_id_token = lambda t, check_revoked=False: (
            {"uid": "fb_new_joiner", "email": "hidden.email@example.com", "email_verified": True, "name": "New Joiner"}
            if t == "new-fb-tok"
            else (_ for _ in ()).throw(ValueError("bad"))
        )
        ws_manager.broadcast = _spy_broadcast
        try:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http_client:
                create_res = await http_client.post(
                    "/api/v1/users/",
                    headers={"Authorization": "Bearer new-fb-tok"},
                    json={"firebase_uid": "fb_new_joiner", "email": "hidden.email@example.com", "full_name": "New Joiner"},
                )
                assert create_res.status_code == 200
        finally:
            ws_manager.broadcast = orig_broadcast
            sec_mod.auth.verify_id_token = orig_fb

        comm_events = [m for ch, m in captured if ch == "community" and m.get("type") == "new_user_joined"]
        assert len(comm_events) == 1
        assert "email" not in comm_events[0]["user"]
        assert comm_events[0]["user"]["name"] == "New Joiner"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_token_version_auto_migration_preserves_existing_users(tmp_path, monkeypatch):
    """SEC-07: Additive users.token_version auto-migration preserves existing users and is idempotent."""
    db_file = tmp_path / "legacy_pre_sec07.db"
    sync_engine = create_engine(f"sqlite:///{db_file}")
    with sync_engine.begin() as conn:
        conn.execute(text("""
            CREATE TABLE users (
                id INTEGER PRIMARY KEY,
                firebase_uid VARCHAR UNIQUE,
                email VARCHAR UNIQUE,
                full_name VARCHAR,
                role VARCHAR DEFAULT 'user',
                phone VARCHAR,
                hashed_password VARCHAR,
                is_verified BOOLEAN DEFAULT 0,
                owner_status VARCHAR DEFAULT 'pending',
                rejection_reason VARCHAR,
                business_name VARCHAR,
                city VARCHAR,
                created_at TIMESTAMP
            )
        """))
        conn.execute(text("""
            INSERT INTO users (id, firebase_uid, email, full_name, role, is_verified, owner_status)
            VALUES (1, 'legacy_uid_1', 'legacy_user@example.com', 'Legacy Player', 'user', 1, 'approved')
        """))
    sync_engine.dispose()

    async_mig_engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    try:
        import main as main_mod
        monkeypatch.setattr(main_mod, "engine", async_mig_engine)
        await main_mod.run_auto_migrations()
        await main_mod.run_auto_migrations()  # Idempotent rerun

        SessionLocal = sessionmaker(async_mig_engine, class_=AsyncSession, expire_on_commit=False)
        async with SessionLocal() as session:
            user = (await session.execute(select(User).filter(User.id == 1))).scalar_one()
            assert user.email == "legacy_user@example.com"
            assert int(user.token_version) == 1
    finally:
        await async_mig_engine.dispose()


@pytest.mark.asyncio
async def test_reset_password_revokes_tokens_and_missing_token_version_rejected(test_engine):
    """SEC-07 follow-up: POST /auth/reset-password increments token_version and JWTs missing token_version fail."""
    import datetime as dt
    import jwt
    from app.api.api_v1.endpoints.auth import _hash_otp_code
    from app.core.config import settings
    from app.db.models import OTPCode

    TestingSessionLocal, override_get_db = _override_db(test_engine)
    app.dependency_overrides[get_db] = override_get_db
    try:
        async with TestingSessionLocal() as session:
            user = User(
                firebase_uid="sec07_reset_uid",
                email="reset_user@example.com",
                phone="+919876543210",
                full_name="Reset User",
                role="user",
                owner_status="approved",
                hashed_password=hash_password("OldPass!123"),
                is_verified=True,
                token_version=1,
            )
            session.add(user)
            await session.flush()
            now = dt.datetime.utcnow()
            session.add(
                OTPCode(
                    identifier="+919876543210",
                    code=_hash_otp_code("+919876543210", "password_reset", "654321"),
                    purpose="password_reset",
                    attempts=0,
                    created_at=now,
                    expires_at=now + dt.timedelta(minutes=5),
                    is_used=False,
                )
            )
            await session.commit()
            await session.refresh(user)

        valid_token = create_access_token(
            {
                "uid": user.firebase_uid,
                "user_id": user.id,
                "email": user.email,
                "name": user.full_name,
                "role": user.role,
                "owner_status": user.owner_status,
                "token_version": 1,
            }
        )
        missing_tv_token = jwt.encode(
            {
                "uid": user.firebase_uid,
                "user_id": user.id,
                "email": user.email,
                "role": user.role,
                "exp": dt.datetime.utcnow() + dt.timedelta(minutes=15),
            },
            settings.SECRET_KEY,
            algorithm=settings.ALGORITHM,
        )

        with TestClient(app) as client:
            # Token missing token_version claim is rejected on both REST and WS
            me_missing = client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {missing_tv_token}"})
            assert me_missing.status_code == 401
            with pytest.raises(Exception):
                with client.websocket_connect("/api/v1/ws/scoreboard", headers={"Authorization": f"Bearer {missing_tv_token}"}):
                    pass

            # Valid token works prior to password reset
            assert client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {valid_token}"}).status_code == 200

            reset_res = client.post(
                "/api/v1/auth/reset-password",
                json={"identifier": "+919876543210", "code": "654321", "new_password": "NewStrongPass!456"},
            )
            assert reset_res.status_code == 200

            # Pre-reset JWT is immediately rejected on REST and WS
            assert client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {valid_token}"}).status_code == 401
            with pytest.raises(Exception):
                with client.websocket_connect("/api/v1/ws/scoreboard", headers={"Authorization": f"Bearer {valid_token}"}):
                    pass
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_ws_query_param_token_fallback_completely_rejected(test_engine):
    """SEC-07 follow-up: ?token= query parameter fallback must never be accepted for WebSockets."""
    TestingSessionLocal, override_get_db = _override_db(test_engine)
    app.dependency_overrides[get_db] = override_get_db
    try:
        user, token = await _make_user(
            TestingSessionLocal,
            email="query_tok_user@example.com",
            full_name="Query Tok User",
        )
        with TestClient(app) as client:
            with pytest.raises(Exception):
                with client.websocket_connect(f"/api/v1/ws/scoreboard?token={token}"):
                    pass
            with pytest.raises(Exception):
                with client.websocket_connect(f"/api/v1/ws/user/{user.id}?token={token}"):
                    pass
            with client.websocket_connect("/api/v1/ws/scoreboard", headers={"Authorization": f"Bearer {token}"}) as ws:
                ws.send_json({"type": "ping"})
                assert ws.receive_json() == {"type": "pong"}
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_live_ws_kicked_on_logout_and_owner_suspension(test_engine):
    """SEC-07 follow-up: Active sockets are immediately closed (1008) on /auth/logout and owner suspension."""
    TestingSessionLocal, override_get_db = _override_db(test_engine)
    app.dependency_overrides[get_db] = override_get_db
    try:
        cust, tok_cust = await _make_user(TestingSessionLocal, email="kick_cust@example.com", full_name="Kick Cust")
        owner, tok_owner = await _make_user(
            TestingSessionLocal, email="kick_owner@example.com", full_name="Kick Owner", role="owner", owner_status="approved"
        )
        _, tok_admin = await _make_user(
            TestingSessionLocal, email="kick_admin@example.com", full_name="Kick Admin", role="admin"
        )

        with TestClient(app) as client:
            # 1. Active customer socket kicked on POST /auth/logout
            with client.websocket_connect("/api/v1/ws/scoreboard", headers={"Authorization": f"Bearer {tok_cust}"}) as ws_cust:
                ws_cust.send_json({"type": "ping"})
                assert ws_cust.receive_json() == {"type": "pong"}
                res_logout = client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {tok_cust}"})
                assert res_logout.status_code == 200
                with pytest.raises(Exception) as exc_cust:
                    ws_cust.receive_json()
                assert getattr(exc_cust.value, "code", 1008) == 1008

            # 2. Active approved-owner socket kicked on admin owner suspension
            with client.websocket_connect("/api/v1/ws/booking_requests", headers={"Authorization": f"Bearer {tok_owner}"}) as ws_own:
                ws_own.send_json({"type": "ping"})
                assert ws_own.receive_json() == {"type": "pong"}
                suspend_res = client.post(
                    f"/api/v1/admin/owners/{owner.id}/status",
                    headers={"Authorization": f"Bearer {tok_admin}"},
                    json={"status": "suspended", "reason": "Audit suspension"},
                )
                assert suspend_res.status_code == 200
                with pytest.raises(Exception) as exc_own:
                    ws_own.receive_json()
                assert getattr(exc_own.value, "code", 1008) == 1008
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_watchdog_periodic_revalidation_and_owned_turf_refresh(test_engine, monkeypatch):
    """SEC-07 follow-up: Periodic watchdog disconnects stale/revoked/deauthorized sessions and refreshes owned turfs."""
    import asyncio
    from app.api.api_v1.endpoints import ws as ws_ep

    TestingSessionLocal, override_get_db = _override_db(test_engine)
    app.dependency_overrides[get_db] = override_get_db
    monkeypatch.setattr(ws_ep, "_SESSION_RECHECK_INTERVAL_SECONDS", 0.15)

    try:
        user, tok_user = await _make_user(TestingSessionLocal, email="wd_user@example.com", full_name="Watchdog User")
        owner, tok_owner = await _make_user(
            TestingSessionLocal, email="wd_owner@example.com", full_name="Watchdog Owner", role="owner", owner_status="approved"
        )
        short_tok = create_access_token(
            {
                "uid": user.firebase_uid,
                "user_id": user.id,
                "email": user.email,
                "role": user.role,
                "owner_status": user.owner_status,
                "token_version": 1,
            },
            expires_delta=timedelta(seconds=1),
        )

        async with TestingSessionLocal() as session:
            turf1 = Turf(id=701, name="Watchdog Turf 1", location="City", price_per_hour=1000.0, owner_id=owner.id, status="approved")
            team = Team(id=71, name="Watchdog FC", captain_id=owner.id)
            session.add_all([turf1, team])
            await session.flush()
            member = TeamMember(team_id=71, user_id=user.id, member_name=user.full_name, role="Mid", status="active", invited_by=owner.id)
            session.add(member)
            await session.commit()

        with TestClient(app) as client:
            # A. JWT expiry closes active session via watchdog
            with client.websocket_connect("/api/v1/ws/scoreboard", headers={"Authorization": f"Bearer {short_tok}"}) as ws_exp:
                ws_exp.send_json({"type": "ping"})
                assert ws_exp.receive_json() == {"type": "pong"}
                await asyncio.sleep(1.15)
                with pytest.raises(Exception):
                    ws_exp.receive_json()

            # B. Turf rejection closes active /slots/{turf_id} subscriber via watchdog
            with client.websocket_connect("/api/v1/ws/slots/701", headers={"Authorization": f"Bearer {tok_user}"}) as ws_slot:
                ws_slot.send_json({"type": "ping"})
                assert ws_slot.receive_json() == {"type": "pong"}
                async with TestingSessionLocal() as session:
                    t = (await session.execute(select(Turf).filter(Turf.id == 701))).scalar_one()
                    t.status = "rejected"
                    await session.commit()
                await asyncio.sleep(0.25)
                with pytest.raises(Exception):
                    ws_slot.receive_json()

            # C. Team membership removal closes active /chat/{team_id} subscriber via watchdog
            with client.websocket_connect("/api/v1/ws/chat/71", headers={"Authorization": f"Bearer {tok_user}"}) as ws_team:
                ws_team.send_json({"type": "ping"})
                assert ws_team.receive_json() == {"type": "pong"}
                async with TestingSessionLocal() as session:
                    m = (await session.execute(select(TeamMember).filter(TeamMember.team_id == 71, TeamMember.user_id == user.id))).scalar_one()
                    await session.delete(m)
                    await session.commit()
                await asyncio.sleep(0.25)
                with pytest.raises(Exception):
                    ws_team.receive_json()

            # D. Turf rejection closes active /reviews/{turf_id} subscriber via watchdog
            async with TestingSessionLocal() as session:
                turf3 = Turf(id=703, name="Watchdog Review Turf", location="City", price_per_hour=900.0, owner_id=owner.id, status="approved")
                session.add(turf3)
                await session.commit()
            with client.websocket_connect("/api/v1/ws/reviews/703", headers={"Authorization": f"Bearer {tok_user}"}) as ws_rev:
                ws_rev.send_json({"type": "ping"})
                assert ws_rev.receive_json() == {"type": "pong"}
                async with TestingSessionLocal() as session:
                    t3 = (await session.execute(select(Turf).filter(Turf.id == 703))).scalar_one()
                    t3.status = "rejected"
                    await session.commit()
                await asyncio.sleep(0.25)
                with pytest.raises(Exception):
                    ws_rev.receive_json()

            # E. DB token_version bump (without disconnect_user) closes active socket via watchdog
            with client.websocket_connect("/api/v1/ws/scoreboard", headers={"Authorization": f"Bearer {tok_user}"}) as ws_tv:
                ws_tv.send_json({"type": "ping"})
                assert ws_tv.receive_json() == {"type": "pong"}
                async with TestingSessionLocal() as session:
                    u = (await session.execute(select(User).filter(User.id == user.id))).scalar_one()
                    u.token_version = int(u.token_version) + 1
                    await session.commit()
                await asyncio.sleep(0.25)
                with pytest.raises(Exception):
                    ws_tv.receive_json()

            # F. Periodic revalidation refreshes owned_turf_ids for live booking_requests connection
            with client.websocket_connect("/api/v1/ws/booking_requests", headers={"Authorization": f"Bearer {tok_owner}"}) as ws_own:
                async with TestingSessionLocal() as session:
                    turf2 = Turf(id=702, name="Watchdog Turf 2", location="City", price_per_hour=1200.0, owner_id=owner.id, status="approved")
                    session.add(turf2)
                    await session.commit()
                await asyncio.sleep(0.25)
                await ws_manager.broadcast_booking_request_for_turf(
                    702, None, {"type": "new_booking_request", "id": 902, "turf_id": 702}
                )
                req = ws_own.receive_json()
                assert req["turf_id"] == 702

                # Reassign turf2 to another owner -> periodic revalidation removes 702 from owner's owned_turf_ids
                async with TestingSessionLocal() as session:
                    t2 = (await session.execute(select(Turf).filter(Turf.id == 702))).scalar_one()
                    t2.owner_id = user.id
                    await session.commit()
                await asyncio.sleep(0.25)
                await ws_manager.broadcast_booking_request_for_turf(
                    702, None, {"type": "new_booking_request", "id": 903, "turf_id": 702}
                )
                ws_own.send_json({"type": "ping"})
                assert ws_own.receive_json() == {"type": "pong"}

                # Direct DB owner suspension disconnects active booking_requests via watchdog
                async with TestingSessionLocal() as session:
                    o = (await session.execute(select(User).filter(User.id == owner.id))).scalar_one()
                    o.owner_status = "suspended"
                    await session.commit()
                await asyncio.sleep(0.25)
                with pytest.raises(Exception):
                    ws_own.receive_json()
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_dm_handle_collision_rejection_and_canonical_uid_rooms(test_engine):
    """SEC-07 follow-up: Colliding display handles cannot hijack/broadcast DMs; dm_u<id1>_u<id2> isolates participants."""
    TestingSessionLocal, override_get_db = _override_db(test_engine)
    app.dependency_overrides[get_db] = override_get_db
    try:
        alex1, tok_alex1 = await _make_user(TestingSessionLocal, email="alex1@example.com", full_name="Alex Mercer")
        alex2, tok_alex2 = await _make_user(TestingSessionLocal, email="alex2@example.com", full_name="Alex Mercer")
        bob, tok_bob = await _make_user(TestingSessionLocal, email="bob_dm@example.com", full_name="Bob DM")

        canon_uid_room = f"dm_u{min(alex1.id, bob.id)}_u{max(alex1.id, bob.id)}"

        with TestClient(app) as client:
            # 1. Ambiguous legacy handle room without recipient_id is rejected on REST (409) & WS
            send_ambig = client.post(
                "/api/v1/community/chat/send",
                headers={"Authorization": f"Bearer {tok_bob}"},
                json={"room_id": "dm_alexmercer_bobdm", "text": "Hi Alex"},
            )
            assert send_ambig.status_code == 409

            with pytest.raises(Exception):
                with client.websocket_connect("/api/v1/ws/chat/dm_alexmercer_bobdm", headers={"Authorization": f"Bearer {tok_bob}"}):
                    pass

            # 2. Second user with identical display name "Alex Mercer" cannot access alex1<->bob dm_u* room
            assert client.get(
                f"/api/v1/community/chat/{canon_uid_room}/messages",
                headers={"Authorization": f"Bearer {tok_alex2}"},
            ).status_code == 403
            with pytest.raises(Exception):
                with client.websocket_connect(f"/api/v1/ws/chat/{canon_uid_room}", headers={"Authorization": f"Bearer {tok_alex2}"}):
                    pass

            # 3. First ephemeral WS message on brand-new dm_u<id1>_u<id2> delivers cleanly to Bob's room & inbox, NEVER Alex2
            with client.websocket_connect(f"/api/v1/ws/chat/{canon_uid_room}", headers={"Authorization": f"Bearer {tok_alex1}"}) as ws_a1:
                with client.websocket_connect(f"/api/v1/ws/chat/{canon_uid_room}", headers={"Authorization": f"Bearer {tok_bob}"}) as ws_b:
                    with client.websocket_connect("/api/v1/ws/chat_inbox", headers={"Authorization": f"Bearer {tok_bob}"}) as ws_in_b:
                        with client.websocket_connect("/api/v1/ws/chat_inbox", headers={"Authorization": f"Bearer {tok_alex2}"}) as ws_in_a2:
                            ws_a1.send_json({"text": "Unique UID DM first frame"})
                            a1_msg = ws_a1.receive_json()
                            b_msg = ws_b.receive_json()
                            in_b_msg = ws_in_b.receive_json()
                            assert a1_msg["text"] == "Unique UID DM first frame"
                            assert a1_msg["sender_id"] == alex1.id
                            assert b_msg["text"] == "Unique UID DM first frame"
                            assert in_b_msg["text"] == "Unique UID DM first frame"
                            ws_in_a2.send_json({"type": "ping"})
                            assert ws_in_a2.receive_json() == {"type": "pong"}

            # 4. Partial-ID legacy DM row (recipient_id=None) must still block colliding display-name users
            async with TestingSessionLocal() as session:
                session.add(
                    DirectMessage(
                        room_id="dm_alexmercer_bobdm",
                        sender_id=alex1.id,
                        recipient_id=None,
                        sender_name=alex1.full_name,
                        message="Legacy partial row",
                    )
                )
                await session.commit()

            assert client.get(
                "/api/v1/community/chat/dm_alexmercer_bobdm/messages",
                headers={"Authorization": f"Bearer {tok_alex2}"},
            ).status_code == 403
            with pytest.raises(Exception):
                with client.websocket_connect("/api/v1/ws/chat/dm_alexmercer_bobdm", headers={"Authorization": f"Bearer {tok_alex2}"}):
                    pass

            # 5. Conversations list resolves partner display name on dm_u<id1>_u<id2> and hides others' rooms
            send_uid = client.post(
                "/api/v1/community/chat/send",
                headers={"Authorization": f"Bearer {tok_alex1}"},
                json={"room_id": canon_uid_room, "text": "Persisted UID DM"},
            )
            assert send_uid.status_code == 200
            conv_a1 = client.get("/api/v1/community/chat/conversations", headers={"Authorization": f"Bearer {tok_alex1}"})
            assert conv_a1.status_code == 200
            assert any(c["room_id"] == canon_uid_room and c["name"] == "Bob DM" for c in conv_a1.json())
            conv_a2 = client.get("/api/v1/community/chat/conversations", headers={"Authorization": f"Bearer {tok_alex2}"})
            assert conv_a2.status_code == 200
            assert conv_a2.json() == []
    finally:
        app.dependency_overrides.clear()
