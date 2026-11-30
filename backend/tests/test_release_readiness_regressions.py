from types import SimpleNamespace
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import sessionmaker

import main as main_module
from app.core import notifications
from app.core.config import settings
from app.core.security import create_access_token
from app.db.models import Turf, User
from app.schemas.schemas import SlotCreate, TournamentCreate
from main import app, get_db, run_auto_migrations


async def _create_verified_user(
    test_engine,
    *,
    email: str,
    role: str = "user",
    owner_status: str = "approved",
) -> tuple[User, dict[str, str]]:
    TestingSessionLocal = sessionmaker(
        test_engine, class_=AsyncSession, expire_on_commit=False
    )
    async with TestingSessionLocal() as session:
        user = User(
            firebase_uid=f"reg_{email.replace('@', '_').replace('.', '_')}",
            email=email,
            full_name="Regression User",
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
            "role": user.role,
            "owner_status": user.owner_status,
            "token_version": int(user.token_version or 1),
        }
    )
    return user, {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_fcm_notification_uses_send_each_for_multicast_and_handles_uninitialized_firebase(
    monkeypatch,
):
    """FCM helper must use send_each_for_multicast (firebase-admin 7.x) and skip safely when uninitialized."""
    monkeypatch.setattr(notifications.firebase_admin, "_apps", {})
    skipped = await notifications.send_fcm_notification(
        ["tok_1"], "Title", "Body", {"booking_id": 42}
    )
    assert skipped is None

    captured = {}

    def fake_send_each(message):
        captured["tokens"] = message.tokens
        captured["data"] = message.data
        return SimpleNamespace(success_count=1, failure_count=0)

    monkeypatch.setattr(notifications.firebase_admin, "_apps", {"[DEFAULT]": object()})
    monkeypatch.setattr(notifications.messaging, "send_each_for_multicast", fake_send_each)

    res = await notifications.send_fcm_notification(
        [" tok_abc ", ""], "Confirmed", "Slot ready", {"booking_id": 99}
    )
    assert res is not None
    assert res.success_count == 1
    assert captured["tokens"] == ["tok_abc"]
    assert captured["data"] == {"booking_id": "99"}


@pytest.mark.asyncio
async def test_upload_uses_cloudinary_when_configured_and_fails_closed_in_production_without_it(
    async_client: AsyncClient, test_engine, monkeypatch
):
    """Uploads use Cloudinary when configured and return 503 in production if cloud storage is absent."""
    _, headers = await _create_verified_user(
        test_engine, email="upload_cloud@example.com"
    )
    png_bytes = b"\x89PNG\r\n\x1a\n" + (b"\x00" * 64)

    monkeypatch.setattr(settings, "CLOUDINARY_CLOUD_NAME", "demo-cloud")
    monkeypatch.setattr(settings, "CLOUDINARY_API_KEY", "demo-key")
    monkeypatch.setattr(settings, "CLOUDINARY_API_SECRET", "demo-secret")
    monkeypatch.setattr(
        "app.api.api_v1.endpoints.upload._upload_to_cloudinary_sync",
        lambda payload, stem, cfg: f"https://res.cloudinary.com/{cfg['cloud_name']}/image/upload/{stem}.png",
    )

    cloud_res = await async_client.post(
        "/api/v1/upload/",
        headers=headers,
        files={"file": ("venue.png", png_bytes, "image/png")},
    )
    assert cloud_res.status_code == 200
    assert cloud_res.json()["url"].startswith("https://res.cloudinary.com/demo-cloud/")

    # Without Cloudinary configured in production, fail safely instead of writing ephemeral local files
    monkeypatch.setattr(settings, "CLOUDINARY_CLOUD_NAME", None)
    monkeypatch.setattr(settings, "CLOUDINARY_API_KEY", None)
    monkeypatch.setattr(settings, "CLOUDINARY_API_SECRET", None)
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")

    prod_res = await async_client.post(
        "/api/v1/upload/",
        headers=headers,
        files={"file": ("venue.png", png_bytes, "image/png")},
    )
    assert prod_res.status_code == 503


@pytest.mark.asyncio
async def test_timezone_aware_iso_datetimes_normalize_to_naive_utc_for_postgres(
    async_client: AsyncClient, test_engine
):
    """Aware ISO timestamps (Z / +05:30) normalize to naive UTC in SlotCreate and TournamentCreate."""
    slot_schema = SlotCreate(
        turf_id=1,
        start_time="2026-12-01T10:00:00Z",
        end_time="2026-12-01T11:00:00+00:00",
    )
    assert slot_schema.start_time.tzinfo is None
    assert slot_schema.end_time.tzinfo is None

    tourn_schema = TournamentCreate(
        title="UTC Cup",
        start_date="2026-12-01T10:00:00+05:30",
        end_date="2026-12-02T10:00:00Z",
        registration_deadline="2026-11-30T23:59:59Z",
    )
    assert tourn_schema.start_date.tzinfo is None
    assert tourn_schema.start_date.hour == 4
    assert tourn_schema.end_date.tzinfo is None
    assert tourn_schema.registration_deadline.tzinfo is None

    _, headers = await _create_verified_user(
        test_engine, email="tz_tourn@example.com"
    )
    create_res = await async_client.post(
        "/api/v1/tournaments/",
        headers=headers,
        json={
            "title": "Timezone Safe Championship",
            "start_date": "2026-12-05T10:00:00Z",
            "end_date": "2026-12-06T18:00:00+05:30",
            "registration_deadline": "2026-12-04T23:59:59Z",
        },
    )
    assert create_res.status_code == 200


@pytest.mark.asyncio
async def test_readiness_endpoint_and_idempotent_migrations(
    async_client: AsyncClient, test_engine, monkeypatch
):
    """GET /ready verifies database connectivity and auto-migrations remain repeatable."""
    ready_res = await async_client.get("/ready")
    assert ready_res.status_code == 200
    assert ready_res.json()["status"] == "ready"

    # Auto-migrations must execute cleanly and idempotently against isolated test_engine
    monkeypatch.setattr(main_module, "engine", test_engine)
    await run_auto_migrations()
    await run_auto_migrations()

    class _BrokenDb:
        async def execute(self, _stmt):
            raise RuntimeError("db down")

    async def _broken_get_db():
        yield _BrokenDb()

    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = _broken_get_db
    try:
        fail_res = await async_client.get("/ready")
        assert fail_res.status_code == 503
    finally:
        if previous_override is not None:
            app.dependency_overrides[get_db] = previous_override
        else:
            app.dependency_overrides.pop(get_db, None)
