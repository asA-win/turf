import os
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.future import select

from app.core.config import settings
from app.core.security import create_access_token
from app.db.models import User, WalletTransaction


async def _create_user(
    test_engine,
    *,
    email: str,
    full_name: str | None,
    phone: str | None = None,
    role: str = "user",
    owner_status: str = "approved",
) -> tuple[User, dict[str, str]]:
    async_session = async_sessionmaker(test_engine, expire_on_commit=False)
    async with async_session() as session:
        user = User(
            firebase_uid=f"sec06_p2_{email.replace('@', '_').replace('.', '_')}",
            email=email,
            full_name=full_name,
            phone=phone,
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
async def test_upload_requires_auth_and_validates_size_and_magic_bytes(
    async_client: AsyncClient, test_engine, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))

    _, user_headers = await _create_user(
        test_engine,
        email="sec06_upload_user@example.com",
        full_name="Upload User",
    )
    ghost_headers = {
        "Authorization": f"Bearer {create_access_token({'uid': 'ghost_upload', 'user_id': 888888, 'email': 'ghost@example.com', 'role': 'user'})}"
    }

    png_bytes = b"\x89PNG\r\n\x1a\n" + (b"\x00" * 64)
    jpg_bytes = b"\xff\xd8\xff\xe0" + (b"\x00" * 64)
    webp_bytes = b"RIFF\x24\x00\x00\x00WEBP" + (b"\x00" * 32)

    # 1. Unauthenticated and unmapped callers are rejected
    for hdrs in ({}, ghost_headers):
        res = await async_client.post(
            "/api/v1/upload/",
            headers=hdrs,
            files={"file": ("avatar.png", png_bytes, "image/png")},
        )
        assert res.status_code == 401

    # 2. SVG / disguised scripts / executables / empty files are rejected
    svg_res = await async_client.post(
        "/api/v1/upload/",
        headers=user_headers,
        files={"file": ("xss.svg", b"<svg onload=alert(1)></svg>", "image/svg+xml")},
    )
    assert svg_res.status_code == 415

    spoofed_res = await async_client.post(
        "/api/v1/upload/",
        headers=user_headers,
        files={"file": ("photo.jpg", b"<html><script>alert(1)</script></html>", "image/jpeg")},
    )
    assert spoofed_res.status_code == 415

    empty_res = await async_client.post(
        "/api/v1/upload/",
        headers=user_headers,
        files={"file": ("empty.png", b"", "image/png")},
    )
    assert empty_res.status_code == 400

    # 3. Files exceeding 5 MB cap are rejected with 413
    oversized = b"\x89PNG\r\n\x1a\n" + (b"\x00" * (5 * 1024 * 1024))
    oversized_res = await async_client.post(
        "/api/v1/upload/",
        headers=user_headers,
        files={"file": ("huge.png", oversized, "image/png")},
    )
    assert oversized_res.status_code == 413
    assert list(tmp_path.iterdir()) == []

    # 4. Valid JPEG, PNG, and WEBP succeed with canonical extensions & sanitized filenames
    ok_png = await async_client.post(
        "/api/v1/upload/",
        headers=user_headers,
        files={"file": ("../../evil.php", png_bytes, "image/png")},
    )
    assert ok_png.status_code == 200
    assert ok_png.headers.get("X-Content-Type-Options") == "nosniff"
    png_url = ok_png.json()["url"]
    assert png_url.endswith(".png")
    assert "evil" not in png_url

    ok_jpg = await async_client.post(
        "/api/v1/upload/",
        headers=user_headers,
        files={"file": ("photo.jpg", jpg_bytes, "image/jpeg")},
    )
    assert ok_jpg.status_code == 200
    assert ok_jpg.json()["url"].endswith(".jpg")

    ok_webp = await async_client.post(
        "/api/v1/upload/",
        headers=user_headers,
        files={"file": ("banner.webp", webp_bytes, "image/webp")},
    )
    assert ok_webp.status_code == 200
    assert ok_webp.json()["url"].endswith(".webp")

    written_names = {p.name for p in tmp_path.iterdir()}
    assert len(written_names) == 3
    assert all(os.path.splitext(name)[1] in {".png", ".jpg", ".webp"} for name in written_names)


@pytest.mark.asyncio
async def test_user_search_requires_auth_and_redacts_pii(
    async_client: AsyncClient, test_engine
):
    alice, alice_headers = await _create_user(
        test_engine,
        email="alice.hidden@example.com",
        full_name="Alice Striker",
        phone="+919876500001",
    )
    bob, _ = await _create_user(
        test_engine,
        email="bob.secret@example.com",
        full_name="Bob Keeper",
        phone="+919876500002",
        role="admin",
    )
    anon_name_user, _ = await _create_user(
        test_engine,
        email="privateprefix@example.com",
        full_name=None,
        phone="+919876500003",
    )
    ghost_headers = {
        "Authorization": f"Bearer {create_access_token({'uid': 'ghost_search', 'user_id': 777777, 'email': 'ghost@example.com'})}"
    }

    # 1. Unauthenticated and unmapped requests rejected
    assert (await async_client.get("/api/v1/users/search?q=Alice")).status_code == 401
    assert (
        await async_client.get("/api/v1/users/search?q=Alice", headers=ghost_headers)
    ).status_code == 401

    # 2. Authenticated search returns public profile info with zero PII/role fields
    res = await async_client.get("/api/v1/users/search?q=Bob", headers=alice_headers)
    assert res.status_code == 200
    data = res.json()
    assert len(data) == 1
    entry = data[0]
    assert entry["id"] == bob.id
    assert entry["name"] == "Bob Keeper"
    for forbidden_key in ("email", "phone", "role", "firebase_uid", "hashed_password"):
        assert forbidden_key not in entry

    # 3. Search must NOT act as an email/phone enumeration oracle
    email_probe = await async_client.get(
        "/api/v1/users/search?q=bob.secret@example.com",
        headers=alice_headers,
    )
    assert email_probe.status_code == 200
    assert email_probe.json() == []

    phone_probe = await async_client.get(
        "/api/v1/users/search?q=%2B919876500002",
        headers=alice_headers,
    )
    assert phone_probe.status_code == 200
    assert phone_probe.json() == []

    # 4. Users without a display name do not leak email local-part
    all_res = await async_client.get("/api/v1/users/search", headers=alice_headers)
    assert all_res.status_code == 200
    anon_entry = next(u for u in all_res.json() if u["id"] == anon_name_user.id)
    assert "privateprefix" not in anon_entry["name"]
    assert "privateprefix" not in anon_entry["username"]
    assert alice.id is not None


@pytest.mark.asyncio
async def test_tournament_registration_contact_privacy(
    async_client: AsyncClient, test_engine
):
    creator, creator_headers = await _create_user(
        test_engine,
        email="tourn_creator@example.com",
        full_name="Tournament Creator",
    )
    user_a, headers_a = await _create_user(
        test_engine,
        email="tourn_reg_a@example.com",
        full_name="Captain Alpha",
    )
    user_b, headers_b = await _create_user(
        test_engine,
        email="tourn_reg_b@example.com",
        full_name="Captain Beta",
    )
    _, bystander_headers = await _create_user(
        test_engine,
        email="tourn_bystander@example.com",
        full_name="Bystander",
    )
    _, admin_headers = await _create_user(
        test_engine,
        email="tourn_admin@example.com",
        full_name="Platform Admin",
        role="admin",
    )

    create_res = await async_client.post(
        "/api/v1/tournaments/",
        headers=creator_headers,
        json={
            "title": "Privacy Cup 2026",
            "sport": "Football",
            "format": "5v5",
            "venue": "Arena One",
            "area": "HSR",
            "city": "Bengaluru",
            "total_teams": 8,
            "contact_phone": "+91 8000000000",
        },
    )
    assert create_res.status_code == 200
    t_id = create_res.json()["id"]
    assert create_res.json()["creator_id"] == creator.id

    reg_a = await async_client.post(
        f"/api/v1/tournaments/{t_id}/register",
        headers=headers_a,
        json={
            "team_name": "Alpha FC",
            "captain_name": "Captain Alpha",
            "contact_phone": "+91 9111111111",
            "contact_email": "alpha.private@example.com",
            "emergency_contact": "+91 9111199999",
        },
    )
    assert reg_a.status_code == 200
    assert reg_a.json()["contact_phone"] == "+91 9111111111"

    reg_b = await async_client.post(
        f"/api/v1/tournaments/{t_id}/register",
        headers=headers_b,
        json={
            "team_name": "Beta FC",
            "captain_name": "Captain Beta",
            "contact_phone": "+91 9222222222",
            "contact_email": "beta.private@example.com",
            "emergency_contact": "+91 9222299999",
        },
    )
    assert reg_b.status_code == 200

    # 1. Anonymous & unrelated bystander see team metadata but NEVER contact info
    for hdrs in ({}, bystander_headers):
        detail = await async_client.get(f"/api/v1/tournaments/{t_id}", headers=hdrs)
        assert detail.status_code == 200
        regs = detail.json()["registrations"]
        assert len(regs) == 2
        for r in regs:
            assert r["contact_phone"] is None
            assert r["contact_email"] is None
            assert r["emergency_contact"] is None

        reg_list = await async_client.get(
            f"/api/v1/tournaments/{t_id}/registrations",
            headers=hdrs,
        )
        assert reg_list.status_code == 200
        for r in reg_list.json():
            assert r["contact_phone"] is None
            assert r["contact_email"] is None
            assert r["emergency_contact"] is None

    # 2. Registrant A sees own contact info, NOT Registrant B's
    a_detail = await async_client.get(f"/api/v1/tournaments/{t_id}", headers=headers_a)
    assert a_detail.status_code == 200
    a_by_user = {r["user_id"]: r for r in a_detail.json()["registrations"]}
    assert a_by_user[user_a.id]["contact_phone"] == "+91 9111111111"
    assert a_by_user[user_a.id]["contact_email"] == "alpha.private@example.com"
    assert a_by_user[user_b.id]["contact_phone"] is None
    assert a_by_user[user_b.id]["contact_email"] is None
    assert a_by_user[user_b.id]["emergency_contact"] is None

    # 3. Tournament creator and platform admin see full contact info for all registrations
    for privileged_hdrs in (creator_headers, admin_headers):
        priv_detail = await async_client.get(
            f"/api/v1/tournaments/{t_id}",
            headers=privileged_hdrs,
        )
        assert priv_detail.status_code == 200
        priv_by_user = {r["user_id"]: r for r in priv_detail.json()["registrations"]}
        assert priv_by_user[user_a.id]["contact_phone"] == "+91 9111111111"
        assert priv_by_user[user_b.id]["contact_phone"] == "+91 9222222222"
        assert priv_by_user[user_b.id]["contact_email"] == "beta.private@example.com"
        assert priv_by_user[user_b.id]["emergency_contact"] == "+91 9222299999"

        priv_list = await async_client.get(
            f"/api/v1/tournaments/{t_id}/registrations",
            headers=privileged_hdrs,
        )
        assert priv_list.status_code == 200
        list_by_user = {r["user_id"]: r for r in priv_list.json()}
        assert list_by_user[user_b.id]["contact_phone"] == "+91 9222222222"

    # 4. Missing tournament returns 404
    assert (
        await async_client.get("/api/v1/tournaments/999999/registrations")
    ).status_code == 404


@pytest.mark.asyncio
async def test_wallet_topup_authorization_and_admin_credit(
    async_client: AsyncClient, test_engine
):
    customer, customer_headers = await _create_user(
        test_engine,
        email="wallet_cust@example.com",
        full_name="Wallet Customer",
        role="user",
    )
    _, owner_headers = await _create_user(
        test_engine,
        email="wallet_owner@example.com",
        full_name="Wallet Owner",
        role="owner",
        owner_status="approved",
    )
    _, admin_headers = await _create_user(
        test_engine,
        email="wallet_admin@example.com",
        full_name="Wallet Admin",
        role="admin",
    )
    ghost_headers = {
        "Authorization": f"Bearer {create_access_token({'uid': 'ghost_wallet', 'user_id': 666666, 'email': 'ghost@example.com', 'role': 'admin'})}"
    }

    initial_wallet = await async_client.get("/api/v1/users/wallet", headers=customer_headers)
    assert initial_wallet.status_code == 200
    initial_balance = initial_wallet.json()["balance"]

    # 1. Unauthenticated and unmapped callers return 401
    assert (
        await async_client.post("/api/v1/users/wallet/add-money?amount=500")
    ).status_code == 401
    assert (
        await async_client.post(
            "/api/v1/users/wallet/add-money?amount=500",
            headers=ghost_headers,
        )
    ).status_code == 401

    # 2. Customers and turf owners cannot self-credit unverified wallet top-ups
    for hdrs in (customer_headers, owner_headers):
        res = await async_client.post(
            "/api/v1/users/wallet/add-money?amount=1000",
            headers=hdrs,
        )
        assert res.status_code == 403

    after_blocked = await async_client.get("/api/v1/users/wallet", headers=customer_headers)
    assert after_blocked.json()["balance"] == initial_balance

    # 3. Admin validation bounds & target lookup
    assert (
        await async_client.post(
            "/api/v1/users/wallet/add-money?amount=0",
            headers=admin_headers,
        )
    ).status_code == 400
    assert (
        await async_client.post(
            "/api/v1/users/wallet/add-money?amount=100001",
            headers=admin_headers,
        )
    ).status_code == 400
    assert (
        await async_client.post(
            "/api/v1/users/wallet/add-money?amount=100&target_user_id=999999",
            headers=admin_headers,
        )
    ).status_code == 404

    # 4. Authorized admin can credit a user's wallet with an audited transaction
    admin_credit = await async_client.post(
        f"/api/v1/users/wallet/add-money?amount=250&target_user_id={customer.id}&reason=Support%20Refund",
        headers=admin_headers,
    )
    assert admin_credit.status_code == 200
    assert admin_credit.json()["balance"] == initial_balance + 250

    async_session = async_sessionmaker(test_engine, expire_on_commit=False)
    async with async_session() as session:
        tx_rows = (
            await session.execute(
                select(WalletTransaction).filter(WalletTransaction.user_id == customer.id)
            )
        ).scalars().all()
        assert len(tx_rows) == 1
        assert tx_rows[0].title == "Support Refund"
        assert tx_rows[0].amount == 250.0
