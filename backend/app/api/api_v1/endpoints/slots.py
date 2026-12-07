from datetime import datetime, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.core.security import (
    get_current_user,
    get_optional_current_user,
    is_sqlite_session,
    require_db_user,
    require_owner_or_admin,
    resolve_user_from_claims,
    sqlite_tx_guard,
)
from app.core.websocket_manager import ws_manager
from app.db.models import Slot, Turf, User
from app.db.session import get_db
from app.schemas.schemas import Slot as SlotSchema, SlotCreate

router = APIRouter()

_PG_SLOT_GEN_LOCK_OFFSET = 706100


async def _acquire_pg_slot_gen_lock(db: AsyncSession, turf_id: int) -> None:
    if not is_sqlite_session(db):
        await db.execute(
            text("SELECT pg_advisory_xact_lock(:key)"),
            {"key": _PG_SLOT_GEN_LOCK_OFFSET + int(turf_id)},
        )


@router.get("/", response_model=List[SlotSchema])
async def read_slots(
    turf_id: int,
    date: Optional[str] = None,
    skip: int = 0,
    limit: int = 100,
    db: AsyncSession = Depends(get_db),
    current_user: Optional[dict] = Depends(get_optional_current_user),
):
    if turf_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid turf_id.")

    turf_check = await db.execute(select(Turf).filter(Turf.id == turf_id))
    turf = turf_check.scalar_one_or_none()
    if not turf:
        raise HTTPException(status_code=404, detail="Turf not found.")

    owner_active = True
    if turf.owner_id is not None:
        owner_status = (
            await db.execute(select(User.owner_status).filter(User.id == turf.owner_id))
        ).scalar_one_or_none()
        owner_active = owner_status is not None and str(owner_status).strip().lower() == "approved"

    if turf.status != "approved" or not owner_active:
        viewer = await resolve_user_from_claims(db, current_user) if current_user else None
        is_allowed = viewer is not None and (
            viewer.role == "admin"
            or (
                viewer.role == "owner"
                and (viewer.owner_status or "").strip().lower() == "approved"
                and turf.owner_id == viewer.id
            )
        )
        if not is_allowed:
            raise HTTPException(status_code=404, detail="Turf not found.")

    target_date = None
    if date is not None and date.strip():
        try:
            target_date = datetime.strptime(date.strip(), "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid date format. Expected YYYY-MM-DD.")

    def _slots_query():
        q = select(Slot).filter(Slot.turf_id == turf_id)
        if target_date is not None:
            q = q.filter(func.date(Slot.start_time) == target_date)
        return q.order_by(Slot.start_time).offset(skip).limit(limit)

    slots = list((await db.execute(_slots_query())).scalars().all())

    # Auto-generate operational slots (06:00 - 23:00) atomically if none exist yet for this day
    if not slots:
        day_to_generate = target_date if target_date else datetime.utcnow().date()
        day_start = datetime.combine(day_to_generate, datetime.min.time())
        day_end = day_start + timedelta(days=1)

        async with sqlite_tx_guard(db, f"slots_gen_{turf_id}"):
            await _acquire_pg_slot_gen_lock(db, turf_id)
            day_existing = (
                await db.execute(
                    select(Slot)
                    .filter(
                        Slot.turf_id == turf_id,
                        Slot.start_time >= day_start,
                        Slot.start_time < day_end,
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            if not day_existing:
                new_slots = []
                for hour in range(6, 23):
                    start_dt = day_start.replace(hour=hour)
                    end_dt = start_dt + timedelta(hours=1)
                    s = Slot(
                        turf_id=turf_id,
                        start_time=start_dt,
                        end_time=end_dt,
                        is_booked=False,
                        capacity=10,
                        current_bookings=0,
                    )
                    db.add(s)
                    new_slots.append(s)
                await db.commit()
            slots = list((await db.execute(_slots_query())).scalars().all())

    now = datetime.utcnow()
    cleared_expired = False
    for slot in slots:
        if slot.locked_until and slot.locked_until <= now:
            slot.locked_until = None
            slot.locked_by = None
            cleared_expired = True
    if cleared_expired:
        await db.commit()

    return slots


@router.post("/{slot_id}/lock", response_model=SlotSchema)
async def lock_slot(
    slot_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = await require_db_user(db, current_user)
    if slot_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid slot_id.")
    is_sqlite = is_sqlite_session(db)

    async with sqlite_tx_guard(db, "bookings"):
        slot_stmt = select(Slot).filter(Slot.id == slot_id)
        if not is_sqlite:
            slot_stmt = slot_stmt.with_for_update()
        slot = (await db.execute(slot_stmt)).scalar_one_or_none()
        if not slot:
            raise HTTPException(status_code=404, detail="Slot not found")

        turf = (await db.execute(select(Turf).filter(Turf.id == slot.turf_id))).scalar_one_or_none()
        if not turf or turf.status != "approved":
            raise HTTPException(status_code=400, detail="Venue is not approved for booking.")
        if turf.owner_id is not None:
            owner_status = (
                await db.execute(select(User.owner_status).filter(User.id == turf.owner_id))
            ).scalar_one_or_none()
            if owner_status is None or str(owner_status).strip().lower() != "approved":
                raise HTTPException(status_code=400, detail="Venue is currently unavailable for booking.")

        if slot.is_booked or (slot.current_bookings or 0) >= (slot.capacity or 1):
            raise HTTPException(status_code=400, detail="Slot already booked")

        now = datetime.utcnow()
        if slot.locked_until and slot.locked_until > now + timedelta(hours=1):
            raise HTTPException(status_code=400, detail="Slot is blocked by venue management")
        if slot.locked_until and slot.locked_until > now and slot.locked_by != user.id:
            raise HTTPException(status_code=400, detail="Slot is temporarily locked by another user")

        slot.locked_until = now + timedelta(minutes=10)
        slot.locked_by = user.id

        await db.commit()
        await db.refresh(slot)

    await ws_manager.broadcast(f"slots_{slot.turf_id}", {
        "type": "slot_locked",
        "slot_id": slot.id,
        "turf_id": slot.turf_id,
        "locked_until": slot.locked_until.isoformat() if slot.locked_until else None,
        "locked_by": slot.locked_by,
    })

    return slot


@router.post("/{slot_id}/unlock", response_model=SlotSchema)
async def unlock_slot(
    slot_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Release a temporary customer lock on a slot (expired, abandoned, or failed booking)."""
    user = await require_db_user(db, current_user)
    if slot_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid slot_id.")
    is_sqlite = is_sqlite_session(db)
    released = False

    async with sqlite_tx_guard(db, "bookings"):
        slot_stmt = select(Slot).filter(Slot.id == slot_id)
        if not is_sqlite:
            slot_stmt = slot_stmt.with_for_update()
        slot = (await db.execute(slot_stmt)).scalar_one_or_none()
        if not slot:
            raise HTTPException(status_code=404, detail="Slot not found")

        if slot.is_booked:
            raise HTTPException(status_code=400, detail="Cannot unlock an already booked slot")

        now = datetime.utcnow()
        if slot.locked_until is None or slot.locked_until <= now:
            if slot.locked_until is not None or slot.locked_by is not None:
                slot.locked_until = None
                slot.locked_by = None
                await db.commit()
                await db.refresh(slot)
                released = True
        else:
            if slot.locked_until > now + timedelta(hours=1):
                raise HTTPException(status_code=403, detail="Slot is blocked by venue management")
            if slot.locked_by != user.id and user.role != "admin":
                turf = (await db.execute(select(Turf).filter(Turf.id == slot.turf_id))).scalar_one_or_none()
                if not turf or turf.owner_id != user.id:
                    raise HTTPException(status_code=403, detail="Not authorized to unlock a slot held by another user")
            slot.locked_until = None
            slot.locked_by = None
            await db.commit()
            await db.refresh(slot)
            released = True

    if released:
        await ws_manager.broadcast(f"slots_{slot.turf_id}", {
            "type": "slot_released",
            "slot_id": slot.id,
            "turf_id": slot.turf_id,
            "is_booked": slot.is_booked,
            "current_bookings": slot.current_bookings,
            "capacity": slot.capacity,
        })

    return slot


@router.post("/", response_model=SlotSchema)
async def create_slot(
    slot: SlotCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = require_owner_or_admin(await require_db_user(db, current_user))

    if slot.turf_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid turf_id.")
    if slot.end_time <= slot.start_time:
        raise HTTPException(status_code=400, detail="Slot end_time must be after start_time.")
    if slot.capacity <= 0 or slot.capacity > 100:
        raise HTTPException(status_code=400, detail="Slot capacity must be between 1 and 100.")

    turf = (await db.execute(select(Turf).filter(Turf.id == slot.turf_id))).scalar_one_or_none()
    if not turf:
        raise HTTPException(status_code=404, detail="Turf not found")

    if user.role != "admin" and turf.owner_id != user.id:
        raise HTTPException(status_code=403, detail="Not authorized to manage slots for this turf")

    dup_slot = (
        await db.execute(
            select(Slot).filter(
                Slot.turf_id == slot.turf_id,
                Slot.start_time == slot.start_time,
            )
        )
    ).scalar_one_or_none()
    if dup_slot:
        raise HTTPException(status_code=409, detail="A slot at this start_time already exists for the turf.")

    db_slot = Slot(
        turf_id=slot.turf_id,
        start_time=slot.start_time,
        end_time=slot.end_time,
        capacity=slot.capacity,
        is_booked=False,
        current_bookings=0,
    )
    db.add(db_slot)
    await db.commit()
    await db.refresh(db_slot)

    await ws_manager.broadcast(f"slots_{db_slot.turf_id}", {
        "type": "slot_created",
        "slot_id": db_slot.id,
        "turf_id": db_slot.turf_id,
        "start_time": db_slot.start_time.isoformat() if db_slot.start_time else None,
        "end_time": db_slot.end_time.isoformat() if db_slot.end_time else None,
        "is_booked": db_slot.is_booked,
    })

    return db_slot


@router.post("/{slot_id}/toggle", response_model=SlotSchema)
async def toggle_slot(
    slot_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = require_owner_or_admin(await require_db_user(db, current_user))
    if slot_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid slot_id.")
    is_sqlite = is_sqlite_session(db)

    async with sqlite_tx_guard(db, "bookings"):
        slot_stmt = select(Slot).filter(Slot.id == slot_id)
        if not is_sqlite:
            slot_stmt = slot_stmt.with_for_update()
        slot = (await db.execute(slot_stmt)).scalar_one_or_none()
        if not slot:
            raise HTTPException(status_code=404, detail="Slot not found")

        turf = (await db.execute(select(Turf).filter(Turf.id == slot.turf_id))).scalar_one_or_none()
        if not turf:
            raise HTTPException(status_code=404, detail="Turf not found")

        if user.role != "admin" and turf.owner_id != user.id:
            raise HTTPException(status_code=403, detail="Not authorized to manage this slot")

        now = datetime.utcnow()
        if slot.locked_until and slot.locked_until > now:
            slot.locked_until = None
            slot.locked_by = None
            is_blocked = False
        else:
            if slot.is_booked or (slot.current_bookings or 0) > 0:
                raise HTTPException(status_code=400, detail="Cannot block a slot with active bookings.")
            slot.locked_until = now + timedelta(days=30)
            slot.locked_by = user.id
            is_blocked = True

        await db.commit()
        await db.refresh(slot)

    await ws_manager.broadcast(f"slots_{slot.turf_id}", {
        "type": "slot_toggled",
        "slot_id": slot.id,
        "turf_id": slot.turf_id,
        "is_blocked": is_blocked,
        "is_booked": slot.is_booked,
        "locked_until": slot.locked_until.isoformat() if slot.locked_until else None,
    })

    return slot
