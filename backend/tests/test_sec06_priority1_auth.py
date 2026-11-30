import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.future import select

from app.core.security import create_access_token
from app.db.models import CommunityPost, Turf, User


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
            firebase_uid=f"sec06_{email.replace('@', '_').replace('.', '_')}",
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


@pytest.mark.asyncio
async def test_community_chat_requires_auth_and_prevents_idor_and_spoofing(
    async_client: AsyncClient, test_engine
):
    alice, alice_headers = await _create_user(
        test_engine, email="alice@example.com", full_name="Alice"
    )
    bob, bob_headers = await _create_user(
        test_engine, email="bob@example.com", full_name="Bob"
    )
    eve, eve_headers = await _create_user(
        test_engine, email="eve@example.com", full_name="Eve"
    )
    al, al_headers = await _create_user(
        test_engine, email="al99@example.com", full_name="Al"
    )
    generic_charlie, charlie_headers = await _create_user(
        test_engine, email="charlie88@example.com", full_name="User"
    )

    # 1. Unauthenticated access must fail closed with 401
    assert (await async_client.get("/api/v1/community/chat/conversations")).status_code == 401
    assert (await async_client.get("/api/v1/community/chat/my-chats")).status_code == 401
    assert (
        await async_client.get("/api/v1/community/chat/dm_alice_bob/messages")
    ).status_code == 401
    assert (
        await async_client.post(
            "/api/v1/community/chat/send",
            json={"room_id": "dm_alice_bob", "sender_name": "Alice", "text": "Anon"},
        )
    ).status_code == 401
    assert (
        await async_client.post("/api/v1/community/", json={"content": "Unauth post"})
    ).status_code == 401

    # 2. Invalid / non-DM room rejected cleanly
    bad_room = await async_client.get(
        "/api/v1/community/chat/not_a_dm_room/messages", headers=alice_headers
    )
    assert bad_room.status_code == 400

    # 3. Alice sends DM to Bob while attempting to spoof sender_id / sender_name
    send_res = await async_client.post(
        "/api/v1/community/chat/send",
        headers=alice_headers,
        json={
            "room_id": "dm_alice_bob",
            "sender_id": bob.id,
            "sender_name": "Bob",
            "recipient_id": bob.id,
            "text": "Hi Bob, real Alice here",
        },
    )
    assert send_res.status_code == 200, send_res.text
    msg_data = send_res.json()
    assert msg_data["sender_id"] == alice.id
    assert msg_data["sender_name"] == "Alice"
    assert msg_data["sender"] == "Alice"
    assert msg_data["recipient_id"] == bob.id

    # 4. Bob can read dm_alice_bob messages and see dm_alice_bob in conversations
    bob_msgs = await async_client.get(
        "/api/v1/community/chat/dm_alice_bob/messages", headers=bob_headers
    )
    assert bob_msgs.status_code == 200
    assert len(bob_msgs.json()) == 1
    assert bob_msgs.json()[0]["sender_id"] == alice.id

    bob_convos = await async_client.get(
        "/api/v1/community/chat/conversations", headers=bob_headers
    )
    assert bob_convos.status_code == 200
    assert any(c["room_id"] == "dm_alice_bob" for c in bob_convos.json())

    # 5. Eve cannot read dm_alice_bob messages, cannot send into dm_alice_bob, and cannot query Alice's conversations via params
    eve_read = await async_client.get(
        "/api/v1/community/chat/dm_alice_bob/messages", headers=eve_headers
    )
    assert eve_read.status_code == 403

    eve_send = await async_client.post(
        "/api/v1/community/chat/send",
        headers=eve_headers,
        json={
            "room_id": "dm_alice_bob",
            "sender_id": alice.id,
            "sender_name": "Alice",
            "text": "Spoofed Eve",
        },
    )
    assert eve_send.status_code == 403

    eve_convos = await async_client.get(
        f"/api/v1/community/chat/conversations?username=Alice&user_id={alice.id}",
        headers=eve_headers,
    )
    assert eve_convos.status_code == 200
    assert all(c["room_id"] != "dm_alice_bob" for c in eve_convos.json())

    # 6. Substring handle overlap ("al" vs "alice") must not leak dm_alice_bob
    al_convos = await async_client.get(
        "/api/v1/community/chat/conversations", headers=al_headers
    )
    assert al_convos.status_code == 200
    assert all(c["room_id"] != "dm_alice_bob" for c in al_convos.json())
    al_read = await async_client.get(
        "/api/v1/community/chat/dm_alice_bob/messages", headers=al_headers
    )
    assert al_read.status_code == 403

    # 7. Email-prefix DM fallback for generic full_name ("User" -> charlie88) works
    charlie_send = await async_client.post(
        "/api/v1/community/chat/send",
        headers=charlie_headers,
        json={"room_id": "dm_bob_charlie88", "text": "Hey Bob!"},
    )
    assert charlie_send.status_code == 200
    assert charlie_send.json()["sender_id"] == generic_charlie.id
    assert charlie_send.json()["sender_name"] == "charlie88"


@pytest.mark.asyncio
async def test_turf_create_update_authorization_and_anti_escalation(
    async_client: AsyncClient, test_engine
):
    customer, customer_headers = await _create_user(
        test_engine, email="cust@example.com", full_name="Customer", role="user"
    )
    pending_owner, pending_headers = await _create_user(
        test_engine,
        email="pending@example.com",
        full_name="Pending Owner",
        role="owner",
        owner_status="pending",
    )
    rejected_owner, rejected_headers = await _create_user(
        test_engine,
        email="rejected@example.com",
        full_name="Rejected Owner",
        role="owner",
        owner_status="rejected",
    )
    suspended_owner, suspended_headers = await _create_user(
        test_engine,
        email="suspended@example.com",
        full_name="Suspended Owner",
        role="owner",
        owner_status="suspended",
    )
    owner_a, owner_a_headers = await _create_user(
        test_engine,
        email="ownera@example.com",
        full_name="Owner A",
        role="owner",
        owner_status="approved",
    )
    owner_b, owner_b_headers = await _create_user(
        test_engine,
        email="ownerb@example.com",
        full_name="Owner B",
        role="owner",
        owner_status="approved",
    )
    admin, admin_headers = await _create_user(
        test_engine,
        email="admin@example.com",
        full_name="Platform Admin",
        role="admin",
        owner_status="approved",
    )

    ghost_token = create_access_token(
        {
            "uid": "ghost_unsynced_uid",
            "user_id": 999999,
            "email": "ghost@example.com",
            "role": "owner",
        }
    )
    ghost_headers = {"Authorization": f"Bearer {ghost_token}"}

    base_turf = {
        "name": "Secure Arena",
        "location": "Bengaluru",
        "price_per_hour": 1200.0,
    }

    # 1. Unauthenticated, customer, and ghost/unsynced token must be blocked
    assert (await async_client.post("/api/v1/turfs/", json=base_turf)).status_code == 401
    assert (
        await async_client.post("/api/v1/turfs/", json=base_turf, headers=customer_headers)
    ).status_code == 403
    assert (
        await async_client.post("/api/v1/turfs/", json=base_turf, headers=ghost_headers)
    ).status_code == 401
    assert (
        await async_client.get("/api/v1/turfs/my-turfs", headers=customer_headers)
    ).status_code == 403
    assert (
        await async_client.get("/api/v1/turfs/stats", headers=customer_headers)
    ).status_code == 403

    # 2. Pending, rejected, and suspended owners are blocked
    for hdrs in (pending_headers, rejected_headers, suspended_headers):
        res = await async_client.post("/api/v1/turfs/", json=base_turf, headers=hdrs)
        assert res.status_code == 403

    # 3. Approved Owner A cannot self-approve or assign ownership on POST
    self_approve_post = await async_client.post(
        "/api/v1/turfs/",
        headers=owner_a_headers,
        json={**base_turf, "status": "approved"},
    )
    assert self_approve_post.status_code == 403

    reassign_post = await async_client.post(
        "/api/v1/turfs/",
        headers=owner_a_headers,
        json={**base_turf, "owner_id": owner_b.id},
    )
    assert reassign_post.status_code == 403

    # 4. Approved Owner A legitimate creation -> owner_id=owner_a.id, status='pending'
    create_res = await async_client.post(
        "/api/v1/turfs/",
        headers=owner_a_headers,
        json=base_turf,
    )
    assert create_res.status_code == 200, create_res.text
    turf_data = create_res.json()
    turf_id = turf_data["id"]
    assert turf_data["owner_id"] == owner_a.id
    assert turf_data["status"] == "pending"

    # 5. Approved Owner A cannot self-approve, clear rejection, or reassign via PUT
    put_self_approve = await async_client.put(
        f"/api/v1/turfs/{turf_id}",
        headers=owner_a_headers,
        json={**base_turf, "status": "approved"},
    )
    assert put_self_approve.status_code == 403

    put_reassign = await async_client.put(
        f"/api/v1/turfs/{turf_id}",
        headers=owner_a_headers,
        json={**base_turf, "owner_id": owner_b.id},
    )
    assert put_reassign.status_code == 403

    put_clear_reject = await async_client.put(
        f"/api/v1/turfs/{turf_id}",
        headers=owner_a_headers,
        json={**base_turf, "rejection_reason": "Override"},
    )
    assert put_clear_reject.status_code == 403

    # Verify DB state stayed intact
    async_session = async_sessionmaker(test_engine, expire_on_commit=False)
    async with async_session() as session:
        turf_row = (await session.execute(select(Turf).filter(Turf.id == turf_id))).scalar_one()
        assert turf_row.status == "pending"
        assert turf_row.owner_id == owner_a.id

    # 6. Approved Owner A can legitimately update own venue pricing/name
    valid_put = await async_client.put(
        f"/api/v1/turfs/{turf_id}",
        headers=owner_a_headers,
        json={**base_turf, "name": "Secure Arena Pro", "price_per_hour": 1600.0},
    )
    assert valid_put.status_code == 200
    assert valid_put.json()["name"] == "Secure Arena Pro"
    assert valid_put.json()["price_per_hour"] == 1600.0
    assert valid_put.json()["status"] == "pending"
    assert valid_put.json()["owner_id"] == owner_a.id

    # 7. Customer, another Owner B, pending owner cannot update or delete Owner A's turf
    for hdrs in (customer_headers, owner_b_headers, pending_headers, ghost_headers):
        res_put = await async_client.put(
            f"/api/v1/turfs/{turf_id}",
            headers=hdrs,
            json={**base_turf, "name": "Hijacked"},
        )
        assert res_put.status_code in (401, 403)
        res_del = await async_client.delete(f"/api/v1/turfs/{turf_id}", headers=hdrs)
        assert res_del.status_code in (401, 403)

    # 8. Admin can approve via PUT or create directly as approved
    admin_put = await async_client.put(
        f"/api/v1/turfs/{turf_id}",
        headers=admin_headers,
        json={**base_turf, "name": "Secure Arena Pro", "status": "approved"},
    )
    assert admin_put.status_code == 200
    assert admin_put.json()["status"] == "approved"
    assert admin.role == "admin"
    assert customer.role == "user"


@pytest.mark.asyncio
async def test_community_likes_and_comments_require_auth_and_prevent_author_spoofing(
    async_client: AsyncClient, test_engine
):
    alice, alice_headers = await _create_user(
        test_engine,
        email="sec06_post_alice@example.com",
        full_name="Alice Striker",
    )
    ghost_token = create_access_token(
        {
            "uid": "sec06_ghost_commenter",
            "email": "sec06_ghost_commenter@example.com",
            "role": "user",
        }
    )
    ghost_headers = {"Authorization": f"Bearer {ghost_token}"}

    async_session = async_sessionmaker(test_engine, expire_on_commit=False)
    async with async_session() as session:
        post = CommunityPost(
            user_id=alice.id,
            content="Looking for 7v7 players tonight",
        )
        session.add(post)
        await session.commit()
        await session.refresh(post)
        post_id = post.id

    # 1. Unauthenticated and unmapped callers are rejected on like and comment
    for bad_headers in ({}, ghost_headers):
        res_like = await async_client.post(
            f"/api/v1/community/{post_id}/like",
            headers=bad_headers,
        )
        assert res_like.status_code == 401

        res_comment = await async_client.post(
            f"/api/v1/community/{post_id}/comments",
            headers=bad_headers,
            json={"comment": "Count me in", "author": "Spoofed"},
        )
        assert res_comment.status_code == 401

    # 2. Missing post ID returns 404 and blank comment returns 400
    assert (
        await async_client.post("/api/v1/community/999999/like", headers=alice_headers)
    ).status_code == 404
    assert (
        await async_client.post(
            "/api/v1/community/999999/comments",
            headers=alice_headers,
            json={"comment": "Count me in"},
        )
    ).status_code == 404
    assert (
        await async_client.post(
            f"/api/v1/community/{post_id}/comments",
            headers=alice_headers,
            json={"comment": "   "},
        )
    ).status_code == 400

    # 3. Authenticated like succeeds and comment author is derived server-side
    ok_like = await async_client.post(
        f"/api/v1/community/{post_id}/like",
        headers=alice_headers,
    )
    assert ok_like.status_code == 200
    assert ok_like.json()["likes_count"] == 1

    ok_comment = await async_client.post(
        f"/api/v1/community/{post_id}/comments",
        headers=alice_headers,
        json={"comment": "See you at 8 PM!", "author": "AdminBoss"},
    )
    assert ok_comment.status_code == 200
    payload = ok_comment.json()
    assert payload["post_id"] == post_id
    assert payload["user_id"] == alice.id
    assert payload["author"] == "Alice Striker"
    assert payload["comment"] == "See you at 8 PM!"
    assert payload["comments_count"] == 1


@pytest.mark.asyncio
async def test_turf_read_visibility_hides_non_approved_and_private_fields(
    async_client: AsyncClient, test_engine
):
    _, customer_headers = await _create_user(
        test_engine,
        email="sec06_vis_customer@example.com",
        full_name="Visibility Customer",
        role="user",
    )
    owner_a, owner_a_headers = await _create_user(
        test_engine,
        email="sec06_vis_owner_a@example.com",
        full_name="Visibility Owner A",
        role="owner",
        owner_status="approved",
    )
    owner_b, owner_b_headers = await _create_user(
        test_engine,
        email="sec06_vis_owner_b@example.com",
        full_name="Visibility Owner B",
        role="owner",
        owner_status="approved",
    )
    _, pending_owner_headers = await _create_user(
        test_engine,
        email="sec06_vis_pending@example.com",
        full_name="Visibility Pending Owner",
        role="owner",
        owner_status="pending",
    )
    _, admin_headers = await _create_user(
        test_engine,
        email="sec06_vis_admin@example.com",
        full_name="Visibility Admin",
        role="admin",
    )

    async_session = async_sessionmaker(test_engine, expire_on_commit=False)
    async with async_session() as session:
        approved_a = Turf(
            name="Visible Arena A",
            location="Koramangala",
            price_per_hour=1200.0,
            owner_id=owner_a.id,
            status="approved",
            document_url="https://docs.example/a-approved.pdf",
            contact_phone="9990001111",
        )
        pending_a = Turf(
            name="Pending Arena A",
            location="Koramangala",
            price_per_hour=1300.0,
            owner_id=owner_a.id,
            status="pending",
            document_url="https://docs.example/a-pending.pdf",
            contact_phone="9990002222",
        )
        rejected_b = Turf(
            name="Rejected Arena B",
            location="Indiranagar",
            price_per_hour=1400.0,
            owner_id=owner_b.id,
            status="rejected",
            rejection_reason="Blurry KYC document",
            document_url="https://docs.example/b-rejected.pdf",
            contact_phone="9990003333",
        )
        approved_b = Turf(
            name="Visible Arena B",
            location="Indiranagar",
            price_per_hour=1500.0,
            owner_id=owner_b.id,
            status="approved",
            document_url="https://docs.example/b-approved.pdf",
            contact_phone="9990004444",
        )
        session.add_all([approved_a, pending_a, rejected_b, approved_b])
        await session.commit()
        for t in (approved_a, pending_a, rejected_b, approved_b):
            await session.refresh(t)

    # 1. Public, customer, and pending owner only see approved turfs and never private fields
    for hdrs in ({}, customer_headers, pending_owner_headers):
        list_res = await async_client.get("/api/v1/turfs/", headers=hdrs)
        assert list_res.status_code == 200
        items = list_res.json()
        returned_ids = {item["id"] for item in items}
        assert {approved_a.id, approved_b.id}.issubset(returned_ids)
        assert pending_a.id not in returned_ids
        assert rejected_b.id not in returned_ids
        for item in items:
            assert item["status"] == "approved"
            assert item["owner_id"] is None
            assert item["rejection_reason"] is None
            assert item["document_url"] is None
            assert item["contact_phone"] is None

        for restricted_status in ("all", "pending", "rejected"):
            status_res = await async_client.get(
                f"/api/v1/turfs/?status={restricted_status}",
                headers=hdrs,
            )
            assert status_res.status_code == 403

        assert (
            await async_client.get(f"/api/v1/turfs/{pending_a.id}", headers=hdrs)
        ).status_code == 404
        assert (
            await async_client.get(f"/api/v1/turfs/{rejected_b.id}", headers=hdrs)
        ).status_code == 404

        detail_approved = await async_client.get(
            f"/api/v1/turfs/{approved_a.id}",
            headers=hdrs,
        )
        assert detail_approved.status_code == 200
        detail_json = detail_approved.json()
        assert detail_json["owner_id"] is None
        assert detail_json["document_url"] is None
        assert detail_json["contact_phone"] is None

    # 2. Approved Owner A sees own turfs across statuses + private fields, but not Owner B's private/non-approved records
    own_list = await async_client.get(
        f"/api/v1/turfs/?owner_id={owner_a.id}",
        headers=owner_a_headers,
    )
    assert own_list.status_code == 200
    own_by_id = {item["id"]: item for item in own_list.json()}
    assert {approved_a.id, pending_a.id} == set(own_by_id.keys())
    assert own_by_id[pending_a.id]["owner_id"] == owner_a.id
    assert own_by_id[pending_a.id]["document_url"] == "https://docs.example/a-pending.pdf"
    assert own_by_id[pending_a.id]["contact_phone"] == "9990002222"

    own_pending_detail = await async_client.get(
        f"/api/v1/turfs/{pending_a.id}",
        headers=owner_a_headers,
    )
    assert own_pending_detail.status_code == 200
    assert own_pending_detail.json()["contact_phone"] == "9990002222"

    other_owner_list = await async_client.get(
        f"/api/v1/turfs/?owner_id={owner_b.id}",
        headers=owner_a_headers,
    )
    assert other_owner_list.status_code == 200
    other_items = other_owner_list.json()
    assert [item["id"] for item in other_items] == [approved_b.id]
    assert other_items[0]["owner_id"] is None
    assert other_items[0]["document_url"] is None
    assert other_items[0]["contact_phone"] is None

    assert (
        await async_client.get(f"/api/v1/turfs/{rejected_b.id}", headers=owner_a_headers)
    ).status_code == 404
    assert (
        await async_client.get("/api/v1/turfs/?status=rejected", headers=owner_b_headers)
    ).status_code == 403

    # 3. Admin retains full visibility across statuses and private fields
    admin_all = await async_client.get("/api/v1/turfs/?status=all", headers=admin_headers)
    assert admin_all.status_code == 200
    admin_by_id = {item["id"]: item for item in admin_all.json()}
    assert {approved_a.id, pending_a.id, rejected_b.id, approved_b.id}.issubset(
        set(admin_by_id.keys())
    )
    assert admin_by_id[rejected_b.id]["status"] == "rejected"
    assert admin_by_id[rejected_b.id]["rejection_reason"] == "Blurry KYC document"
    assert admin_by_id[rejected_b.id]["document_url"] == "https://docs.example/b-rejected.pdf"
    assert admin_by_id[rejected_b.id]["contact_phone"] == "9990003333"
    assert admin_by_id[rejected_b.id]["owner_id"] == owner_b.id

    admin_rejected_detail = await async_client.get(
        f"/api/v1/turfs/{rejected_b.id}",
        headers=admin_headers,
    )
    assert admin_rejected_detail.status_code == 200
    assert admin_rejected_detail.json()["rejection_reason"] == "Blurry KYC document"
