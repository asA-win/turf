import pytest
import secrets
from httpx import AsyncClient
from sqlalchemy.orm import sessionmaker
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.db.models import User, Turf, AdminAuditLog
from app.core.security import hash_password, create_access_token

@pytest.mark.asyncio
async def test_admin_seeding_and_auth(async_client: AsyncClient, test_engine, monkeypatch):
    """Test super-admin authentication and access control."""
    from main import ensure_super_admin
    test_admin_email = "admin.test@turfplatform.com"
    test_admin_password = f"Adm!n_{secrets.token_hex(8)}"
    monkeypatch.setenv("ADMIN_EMAIL", test_admin_email)
    monkeypatch.setenv("ADMIN_PASSWORD", test_admin_password)

    TestingSessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    async with TestingSessionLocal() as session:
        await ensure_super_admin(session)

    # Admin Login with bootstrapped credentials
    login_res = await async_client.post("/api/v1/auth/login", json={
        "email": test_admin_email,
        "password": test_admin_password
    })
    assert login_res.status_code == 200, login_res.text
    admin_auth = login_res.json()
    assert admin_auth["user"]["role"] == "admin"
    admin_token = admin_auth["access_token"]
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    # Admin Overview
    overview_res = await async_client.get("/api/v1/admin/overview", headers=admin_headers)
    assert overview_res.status_code == 200
    overview_data = overview_res.json()
    assert "total_turfs" in overview_data
    assert "total_owners" in overview_data

    # Non-admin access should be rejected with 403
    user_token = create_access_token({"uid": "user123", "email": "user@test.com", "role": "user"})
    non_admin_headers = {"Authorization": f"Bearer {user_token}"}
    forbidden_res = await async_client.get("/api/v1/admin/overview", headers=non_admin_headers)
    assert forbidden_res.status_code in (401, 403, 404)

@pytest.mark.asyncio
async def test_owner_registration_approval_and_isolation(async_client: AsyncClient, test_engine, monkeypatch):
    """Test full owner registration, pending block, admin approval, and multi-tenant isolation."""
    from main import ensure_super_admin
    test_admin_email = "admin.approval@turfplatform.com"
    test_admin_password = f"Appr!_{secrets.token_hex(8)}"
    monkeypatch.setenv("ADMIN_EMAIL", test_admin_email)
    monkeypatch.setenv("ADMIN_PASSWORD", test_admin_password)

    TestingSessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    async with TestingSessionLocal() as session:
        await ensure_super_admin(session)

    admin_login = await async_client.post("/api/v1/auth/login", json={
        "email": test_admin_email,
        "password": test_admin_password
    })
    admin_headers = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}

    # Step 1: Register Owner 1
    reg1_res = await async_client.post("/api/v1/auth/register-owner", json={
        "business_name": "Apex Sports Hub",
        "owner_name": "Rohan Sharma",
        "email": "rohan@apexarena.com",
        "phone": "+919876543210",
        "password": "OwnerPassword@123",
        "turf_name": "Apex Arena Bangalore",
        "city": "Bengaluru",
        "hourly_price": 1200.0,
        "sports": "Football, Cricket",
        "amenities": "Parking, Floodlights",
        "surface_type": "FIFA Grade Synthetic",
        "document_url": "https://example.com/docs/license1.pdf"
    })
    assert reg1_res.status_code == 200, reg1_res.text
    owner1_data = reg1_res.json()
    assert owner1_data["user"]["owner_status"] == "pending"
    owner1_token = owner1_data["access_token"]
    owner1_headers = {"Authorization": f"Bearer {owner1_token}"}

    # Step 2: Pending owner is blocked from operational dashboard APIs
    blocked_my_turfs = await async_client.get("/api/v1/turfs/my-turfs", headers=owner1_headers)
    assert blocked_my_turfs.status_code == 403, "Pending owner should be blocked from operational my-turfs"

    blocked_requests = await async_client.get("/api/v1/bookings/requests", headers=owner1_headers)
    assert blocked_requests.status_code == 403, "Pending owner should be blocked from operational booking requests"

    # Step 3: Admin reviews pending registrations
    regs_res = await async_client.get("/api/v1/admin/turf-registrations", headers=admin_headers)
    assert regs_res.status_code == 200
    pending_list = regs_res.json()
    rohan_turf = next((t for t in pending_list if t["name"] == "Apex Arena Bangalore"), None)
    assert rohan_turf is not None
    assert rohan_turf["status"] == "pending"
    assert rohan_turf["document_url"] == "https://example.com/docs/license1.pdf"

    # Step 4: Admin Approves Owner 1's Turf
    approve_res = await async_client.post(
        f"/api/v1/admin/turf-registrations/{rohan_turf['id']}/approve",
        headers=admin_headers
    )
    assert approve_res.status_code == 200
    assert approve_res.json()["status"] == "approved"

    # Step 5: Approved Owner 1 can now access operational dashboard APIs
    allowed_my_turfs = await async_client.get("/api/v1/turfs/my-turfs", headers=owner1_headers)
    assert allowed_my_turfs.status_code == 200
    my_turfs = allowed_my_turfs.json()
    assert len(my_turfs) >= 1
    assert my_turfs[0]["id"] == rohan_turf["id"]

    # Step 6: Register Owner 2 (Multi-Tenant Isolation Test)
    reg2_res = await async_client.post("/api/v1/auth/register-owner", json={
        "business_name": "Titan Sports Hub",
        "owner_name": "Vikram Seth",
        "email": "vikram@titanarena.com",
        "phone": "+919876543211",
        "password": "OwnerPassword@123",
        "turf_name": "Titan Arena Whitefield",
        "city": "Bengaluru",
        "hourly_price": 1400.0,
        "sports": "Cricket",
        "amenities": "Parking, Floodlights",
        "surface_type": "Box Cricket Astro",
        "document_url": "https://example.com/docs/license2.pdf"
    })
    assert reg2_res.status_code == 200
    owner2_token = reg2_res.json()["access_token"]
    owner2_headers = {"Authorization": f"Bearer {owner2_token}"}

    # Admin approves Owner 2
    regs_res2 = await async_client.get("/api/v1/admin/turf-registrations", headers=admin_headers)
    vikram_turf = next(t for t in regs_res2.json() if t["name"] == "Titan Arena Whitefield")
    await async_client.post(f"/api/v1/admin/turf-registrations/{vikram_turf['id']}/approve", headers=admin_headers)

    # Verify Owner 2 only sees Owner 2's turf
    owner2_my_turfs = await async_client.get("/api/v1/turfs/my-turfs", headers=owner2_headers)
    assert owner2_my_turfs.status_code == 200
    turf_ids_owner2 = [t["id"] for t in owner2_my_turfs.json()]
    assert vikram_turf["id"] in turf_ids_owner2
    assert rohan_turf["id"] not in turf_ids_owner2, "Owner 2 must NOT see Owner 1's turf"

    # Step 7: Admin Rejection Flow
    reg3_res = await async_client.post("/api/v1/auth/register-owner", json={
        "business_name": "Invalid Venue",
        "owner_name": "Fake Name",
        "email": "fake@invalidarena.com",
        "phone": "+919876543212",
        "password": "OwnerPassword@123",
        "turf_name": "Unverified Ground",
        "city": "Bengaluru",
        "hourly_price": 500.0,
        "sports": "Football",
        "amenities": "None",
        "surface_type": "Mud",
        "document_url": "https://example.com/docs/invalid.pdf"
    })
    assert reg3_res.status_code == 200
    owner3_token = reg3_res.json()["access_token"]
    owner3_headers = {"Authorization": f"Bearer {owner3_token}"}
    fake_turf = (await async_client.get("/api/v1/admin/turf-registrations", headers=admin_headers)).json()
    target_fake = next(t for t in fake_turf if t["name"] == "Unverified Ground")

    reject_res = await async_client.post(
        f"/api/v1/admin/turf-registrations/{target_fake['id']}/reject",
        headers=admin_headers,
        json={"reason": "Missing legitimate municipal trade license and substandard surface photos."}
    )
    assert reject_res.status_code == 200
    assert reject_res.json()["status"] == "rejected"
    assert "municipal trade license" in reject_res.json()["rejection_reason"]

    # Rejected owner must remain blocked
    rejected_block = await async_client.get("/api/v1/turfs/my-turfs", headers=owner3_headers)
    assert rejected_block.status_code == 403

    # Step 8: Admin Owner Suspension Flow
    # Suspend Owner 1
    suspend_res = await async_client.post(
        f"/api/v1/admin/owners/{rohan_turf['owner_id']}/status",
        headers=admin_headers,
        json={"status": "suspended", "reason": "Investigation into duplicate booking complaints."}
    )
    assert suspend_res.status_code == 200
    assert suspend_res.json()["owner_status"] == "suspended"

    # Suspended owner must now be blocked from operational APIs
    suspended_block = await async_client.get("/api/v1/turfs/my-turfs", headers=owner1_headers)
    assert suspended_block.status_code == 403

    # Restore Owner 1
    restore_res = await async_client.post(
        f"/api/v1/admin/owners/{rohan_turf['owner_id']}/status",
        headers=admin_headers,
        json={"status": "approved"}
    )
    assert restore_res.status_code == 200
    assert restore_res.json()["owner_status"] == "approved"

    # Owner 1 can access again
    restored_access = await async_client.get("/api/v1/turfs/my-turfs", headers=owner1_headers)
    assert restored_access.status_code == 200

    # Step 9: Audit Logs are recorded
    audit_res = await async_client.get("/api/v1/admin/audit-logs", headers=admin_headers)
    assert audit_res.status_code == 200
    logs = audit_res.json()
    actions = [log["action"] for log in logs]
    assert "APPROVE_TURF" in actions
    assert "REJECT_TURF" in actions
    assert "SUSPENDED_OWNER" in actions or "APPROVED_OWNER" in actions


@pytest.mark.asyncio
async def test_rejected_owner_resubmission_without_duplicate_account(async_client: AsyncClient, test_engine, monkeypatch):
    """Rejected owners can inspect and resubmit their existing application without creating duplicates."""
    from main import ensure_super_admin
    test_admin_email = "admin.resubmit@turfplatform.com"
    test_admin_password = f"Resub!_{secrets.token_hex(8)}"
    monkeypatch.setenv("ADMIN_EMAIL", test_admin_email)
    monkeypatch.setenv("ADMIN_PASSWORD", test_admin_password)

    TestingSessionLocal = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    async with TestingSessionLocal() as session:
        await ensure_super_admin(session)

    admin_login = await async_client.post("/api/v1/auth/login", json={
        "email": test_admin_email,
        "password": test_admin_password,
    })
    admin_headers = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}

    # Register owner
    reg_res = await async_client.post("/api/v1/auth/register-owner", json={
        "business_name": "Star Turf LLP",
        "owner_name": "Karan Mehta",
        "email": "karan@starturf.com",
        "phone": "+919800000111",
        "password": "OwnerPass@123",
        "turf_name": "Star Turf Pitch 1",
        "city": "Pune",
        "hourly_price": 1000.0,
        "document_url": "https://example.com/docs/blurry.pdf",
    })
    assert reg_res.status_code == 200, reg_res.text
    owner_id = reg_res.json()["user"]["id"]
    owner_headers = {"Authorization": f"Bearer {reg_res.json()['access_token']}"}

    # Admin rejects owner registration
    regs = (await async_client.get("/api/v1/admin/turf-registrations", headers=admin_headers)).json()
    star_turf = next(t for t in regs if t["owner_id"] == owner_id)
    reject_res = await async_client.post(
        f"/api/v1/admin/turf-registrations/{star_turf['id']}/reject",
        headers=admin_headers,
        json={"reason": "Blurry trade license PDF"},
    )
    assert reject_res.status_code == 200

    # Rejected owner can still log in and fetch application
    login_res = await async_client.post("/api/v1/auth/login", json={
        "email": "karan@starturf.com",
        "password": "OwnerPass@123",
    })
    assert login_res.status_code == 200
    assert login_res.json()["user"]["owner_status"] == "rejected"
    assert login_res.json()["user"]["rejection_reason"] == "Blurry trade license PDF"

    app_res = await async_client.get("/api/v1/auth/owner-application", headers=owner_headers)
    assert app_res.status_code == 200
    assert app_res.json()["turf_id"] == star_turf["id"]
    assert app_res.json()["turf_rejection_reason"] == "Blurry trade license PDF"

    # Resubmit updated application
    resubmit_res = await async_client.put(
        "/api/v1/auth/owner-application",
        headers=owner_headers,
        json={
            "business_name": "Star Turf LLP Updated",
            "owner_name": "Karan Mehta",
            "phone": "+919800000111",
            "city": "Pune",
            "turf_id": star_turf["id"],
            "turf_name": "Star Turf Arena Pro",
            "hourly_price": 1400.0,
            "document_url": "https://example.com/docs/clear_license.pdf",
        },
    )
    assert resubmit_res.status_code == 200, resubmit_res.text
    resubmitted_user = resubmit_res.json()["user"]
    assert resubmitted_user["id"] == owner_id
    assert resubmitted_user["owner_status"] == "pending"
    assert resubmitted_user["rejection_reason"] is None

    # Verify zero duplicate users or turfs created
    async with TestingSessionLocal() as session:
        users = (await session.execute(select(User).filter(User.email == "karan@starturf.com"))).scalars().all()
        turfs = (await session.execute(select(Turf).filter(Turf.owner_id == owner_id))).scalars().all()
        assert len(users) == 1
        assert len(turfs) == 1
        assert turfs[0].status == "pending"
        assert turfs[0].rejection_reason is None
        assert turfs[0].name == "Star Turf Arena Pro"
        assert turfs[0].document_url == "https://example.com/docs/clear_license.pdf"

    # Still pending -> protected operational endpoints remain blocked
    assert (await async_client.get("/api/v1/turfs/my-turfs", headers=owner_headers)).status_code == 403

    # Admin approves resubmitted application
    approve_res = await async_client.post(
        f"/api/v1/admin/turf-registrations/{star_turf['id']}/approve",
        headers=admin_headers,
    )
    assert approve_res.status_code == 200
    assert (await async_client.get("/api/v1/turfs/my-turfs", headers=owner_headers)).status_code == 200

    # Approved owner cannot resubmit via onboarding endpoint
    approved_resubmit = await async_client.put(
        "/api/v1/auth/owner-application",
        headers=owner_headers,
        json={
            "business_name": "Star Turf LLP",
            "owner_name": "Karan Mehta",
            "phone": "+919800000111",
        },
    )
    assert approved_resubmit.status_code == 400

    # Suspended owner cannot resubmit
    await async_client.post(
        f"/api/v1/admin/owners/{owner_id}/status",
        headers=admin_headers,
        json={"status": "suspended", "reason": "Policy review"},
    )
    suspended_resubmit = await async_client.put(
        "/api/v1/auth/owner-application",
        headers=owner_headers,
        json={
            "business_name": "Star Turf LLP",
            "owner_name": "Karan Mehta",
            "phone": "+919800000111",
        },
    )
    assert suspended_resubmit.status_code == 403


@pytest.mark.asyncio
async def test_multi_turf_rejection_preserves_approved_owner_and_suspension_hides_turfs(
    async_client: AsyncClient, test_engine, monkeypatch
):
    """Rejecting a second turf keeps multi-turf owner approved; suspending owner blocks ops and hides public booking."""
    from main import ensure_super_admin
    from app.db.models import Slot

    admin_email = "admin.multiturf@turfplatform.com"
    admin_pw = f"Multi!_{secrets.token_hex(8)}"
    monkeypatch.setenv("ADMIN_EMAIL", admin_email)
    monkeypatch.setenv("ADMIN_PASSWORD", admin_pw)

    TestingSessionLocal = sessionmaker(
        test_engine, class_=AsyncSession, expire_on_commit=False
    )
    async with TestingSessionLocal() as session:
        await ensure_super_admin(session)

    admin_login = await async_client.post(
        "/api/v1/auth/login", json={"email": admin_email, "password": admin_pw}
    )
    admin_headers = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}

    # Register player for public/booking checks
    player_reg = await async_client.post(
        "/api/v1/auth/register",
        json={
            "email": "player.multi@test.com",
            "password": "PlayerPass@123",
            "full_name": "Multi Player",
        },
    )
    player_headers = {"Authorization": f"Bearer {player_reg.json()['access_token']}"}

    # Owner registers Turf 1 -> Admin approves
    reg_res = await async_client.post(
        "/api/v1/auth/register-owner",
        json={
            "business_name": "Multi Arena Group",
            "owner_name": "Arjun Nair",
            "email": "arjun@multiarena.com",
            "phone": "+919811112222",
            "password": "OwnerPass@123",
            "turf_name": "Multi Pitch One",
            "city": "Mumbai",
            "hourly_price": 1500.0,
        },
    )
    assert reg_res.status_code == 200
    owner_id = reg_res.json()["user"]["id"]
    owner_headers = {"Authorization": f"Bearer {reg_res.json()['access_token']}"}

    regs = (await async_client.get("/api/v1/admin/turf-registrations", headers=admin_headers)).json()
    turf1_id = next(t["id"] for t in regs if t["owner_id"] == owner_id)
    assert (
        await async_client.post(
            f"/api/v1/admin/turf-registrations/{turf1_id}/approve", headers=admin_headers
        )
    ).status_code == 200

    # Owner submits Turf 2 -> Admin rejects Turf 2
    turf2_res = await async_client.post(
        "/api/v1/turfs/",
        headers=owner_headers,
        json={
            "name": "Multi Pitch Two",
            "location": "Mumbai, India",
            "price_per_hour": 1800.0,
        },
    )
    assert turf2_res.status_code == 200
    turf2_id = turf2_res.json()["id"]
    assert turf2_res.json()["status"] == "pending"

    reject_t2 = await async_client.post(
        f"/api/v1/admin/turf-registrations/{turf2_id}/reject",
        headers=admin_headers,
        json={"reason": "Missing parking permit for Pitch Two"},
    )
    assert reject_t2.status_code == 200

    # Owner remains approved and operational for Pitch One
    me_after_t2_reject = await async_client.get("/api/v1/users/me", headers=owner_headers)
    assert me_after_t2_reject.status_code == 200
    assert me_after_t2_reject.json()["owner_status"] == "approved"
    my_turfs = await async_client.get("/api/v1/turfs/my-turfs", headers=owner_headers)
    assert my_turfs.status_code == 200
    statuses_by_id = {t["id"]: t["status"] for t in my_turfs.json()}
    assert statuses_by_id[turf1_id] == "approved"
    assert statuses_by_id[turf2_id] == "rejected"

    # Fetch slots for Turf 1 so a slot exists for booking/lock checks
    slots_res = await async_client.get(f"/api/v1/slots/?turf_id={turf1_id}", headers=player_headers)
    assert slots_res.status_code == 200
    slot_id = slots_res.json()[0]["id"]

    # Admin suspends owner -> owner ops blocked AND Turf 1 hidden from public/bookings/slots
    suspend_res = await async_client.post(
        f"/api/v1/admin/owners/{owner_id}/status",
        headers=admin_headers,
        json={"status": "suspended", "reason": "Audit hold"},
    )
    assert suspend_res.status_code == 200
    assert (await async_client.get("/api/v1/turfs/my-turfs", headers=owner_headers)).status_code == 403

    public_list = (await async_client.get("/api/v1/turfs/", headers=player_headers)).json()
    assert all(t["id"] != turf1_id for t in public_list)
    assert (await async_client.get(f"/api/v1/turfs/{turf1_id}", headers=player_headers)).status_code == 404
    assert (await async_client.get(f"/api/v1/slots/?turf_id={turf1_id}", headers=player_headers)).status_code == 404
    assert (await async_client.post(f"/api/v1/slots/{slot_id}/lock", headers=player_headers)).status_code == 400
    assert (
        await async_client.post(
            "/api/v1/bookings/",
            headers=player_headers,
            json={"turf_id": turf1_id, "slot_id": slot_id},
        )
    ).status_code == 400

    # Admin cannot approve Turf 2 while owner is suspended
    assert (
        await async_client.post(
            f"/api/v1/admin/turf-registrations/{turf2_id}/approve", headers=admin_headers
        )
    ).status_code == 409

    # Restore owner -> Turf 1 becomes publicly bookable again, Turf 2 remains rejected, rejection_reason cleared
    restore_res = await async_client.post(
        f"/api/v1/admin/owners/{owner_id}/status",
        headers=admin_headers,
        json={"status": "approved"},
    )
    assert restore_res.status_code == 200
    restored_me = (await async_client.get("/api/v1/users/me", headers=owner_headers)).json()
    assert restored_me["owner_status"] == "approved"
    assert restored_me["rejection_reason"] is None

    public_list_after = (await async_client.get("/api/v1/turfs/", headers=player_headers)).json()
    assert any(t["id"] == turf1_id for t in public_list_after)
    assert all(t["id"] != turf2_id for t in public_list_after)
    assert (await async_client.get(f"/api/v1/turfs/{turf1_id}", headers=player_headers)).status_code == 200

    # Admin stats work across all turfs
    admin_stats = await async_client.get("/api/v1/turfs/stats", headers=admin_headers)
    assert admin_stats.status_code == 200
    assert admin_stats.json()["active_turfs"] >= 1

