from datetime import datetime, timedelta
from decimal import Decimal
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
from app.db.models import Booking, Slot, Turf, User
from app.db.session import get_db
from app.schemas.schemas import Slot as SlotSchema, SlotCreate
from app.services.booking_availability import (
    ALLOWED_DURATION_MINUTES,
    PENDING_PAYMENT_LOCK_MINUTES,
    SLOT_STEP_MINUTES,
    calculate_duration_base_amount,
    ensure_window_available,
    get_overlapping_slots,
    resolve_booking_window,
)

router = APIRouter()

_PG_SLOT_GEN_LOCK_OFFSET = 706100


async def _acquire_pg_slot_gen_lock(db: AsyncSession, turf_id: int) -> None:
    if not is_sqlite_session(db):
        await db.execute(
            text("SELECT pg_advisory_xact_lock(:key)"),
            {"key": _PG_SLOT_GEN_LOCK_OFFSET + int(turf_id)},
        )


async def _load_turf_and_slots(
    *,
    turf_id: int,
    date: Optional[str],
    skip: int,
    limit: int,
    db: AsyncSession,
    current_user: Optional[dict],
) -> tuple[Turf, Optional[datetime.date], List[Slot]]:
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
                for hour in range(6, 23):
                    start_dt = day_start.replace(hour=hour)
                    end_dt = start_dt + timedelta(hours=1)
                    db.add(
                        Slot(
                            turf_id=turf_id,
                            start_time=start_dt,
                            end_time=end_dt,
                            is_booked=False,
                            capacity=10,
                            current_bookings=0,
                        )
                    )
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

    return turf, target_date, slots


@router.get("/", response_model=List[SlotSchema])
async def read_slots(
    turf_id: int,
    date: Optional[str] = None,
    skip: int = 0,
    limit: int = 100,
    db: AsyncSession = Depends(get_db),
    current_user: Optional[dict] = Depends(get_optional_current_user),
):
    _, _, slots = await _load_turf_and_slots(
        turf_id=turf_id,
        date=date,
        skip=skip,
        limit=limit,
        db=db,
        current_user=current_user,
    )
    return slots


@router.get("/availability")
async def read_slot_availability(
    turf_id: int,
    date: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: Optional[dict] = Depends(get_optional_current_user),
):
    """Return slots, active booked ranges, and 30-minute start/duration availability options."""
    turf, target_date, slots = await _load_turf_and_slots(
        turf_id=turf_id,
        date=date,
        skip=0,
        limit=200,
        db=db,
        current_user=current_user,
    )
    viewer = await resolve_user_from_claims(db, current_user) if current_user else None
    viewer_id = viewer.id if viewer else None
    now = datetime.utcnow()

    day_start = slots[0].start_time if slots else datetime.combine(target_date or now.date(), datetime.min.time())
    day_end = slots[-1].end_time if slots else day_start + timedelta(days=1)

    b_rows = (
        await db.execute(
            select(Booking, Slot)
            .outerjoin(Slot, Booking.slot_id == Slot.id)
            .filter(
                Booking.turf_id == turf_id,
                Booking.status.in_(["confirmed", "pending_payment"]),
            )
        )
    ).all()

    booked_ranges = []
    slots_with_confirmed: set[int] = set()
    active_lock_users = {
        s.locked_by for s in slots if s.locked_until and s.locked_until > now and s.locked_by is not None
    }

    for b, b_slot in b_rows:
        b_start = b.start_time or (b_slot.start_time if b_slot else None)
        b_end = b.end_time or (b_start + timedelta(minutes=int(b.duration_minutes or 60)) if b_start else None)
        if b_start is None or b_end is None:
            continue
        if b_start >= day_end or b_end <= day_start:
            continue
        if b.status == "confirmed":
            for s in slots:
                if s.start_time and s.end_time and b_start < s.end_time and b_end > s.start_time:
                    slots_with_confirmed.add(s.id)
        elif b.status == "pending_payment":
            still_held = (
                (b.created_at is not None and (now - b.created_at) < timedelta(minutes=PENDING_PAYMENT_LOCK_MINUTES))
                or (b.user_id in active_lock_users)
            )
            if not still_held or (viewer_id is not None and b.user_id == viewer_id):
                continue
        booked_ranges.append({
            "booking_id": b.id,
            "start_time": b_start,
            "end_time": b_end,
            "duration_minutes": b.duration_minutes or 60,
            "status": b.status,
            "booking_type": b.booking_type or "full",
        })

    def _is_half_hour_free(step_start: datetime) -> Optional[Slot]:
        step_end = step_start + timedelta(minutes=SLOT_STEP_MINUTES)
        covering_slot = next(
            (s for s in slots if s.start_time and s.end_time and s.start_time <= step_start and s.end_time >= step_end),
            None,
        )
        if covering_slot is None:
            return None
        if getattr(covering_slot, "is_blocked", False):
            return None
        if covering_slot.locked_until and covering_slot.locked_until > now + timedelta(hours=1):
            return None
        if covering_slot.locked_until and covering_slot.locked_until > now and (viewer_id is None or covering_slot.locked_by != viewer_id):
            return None
        if (covering_slot.is_booked or (covering_slot.current_bookings or 0) > 0) and covering_slot.id not in slots_with_confirmed:
            return None
        for r in booked_ranges:
            if r["booking_type"] == "join":
                continue
            if r["start_time"] < step_end and r["end_time"] > step_start:
                return None
        return covering_slot

    hourly_rate = Decimal(str(turf.price_per_hour or 0))
    start_options = []
    seen_starts: set[datetime] = set()
    for s in slots:
        if not s.start_time or not s.end_time:
            continue
        cursor = s.start_time
        while cursor < s.end_time:
            if cursor not in seen_starts:
                seen_starts.add(cursor)
                base_slot = _is_half_hour_free(cursor)
                if base_slot is not None:
                    avail_durations = []
                    for dur in ALLOWED_DURATION_MINUTES:
                        end_dt = cursor + timedelta(minutes=dur)
                        check = cursor
                        ok = True
                        while check < end_dt:
                            if _is_half_hour_free(check) is None:
                                ok = False
                                break
                            check += timedelta(minutes=SLOT_STEP_MINUTES)
                        if ok:
                            avail_durations.append(dur)
                    if avail_durations:
                        start_options.append({
                            "slot_id": base_slot.id,
                            "start_time": cursor.isoformat(),
                            "available_durations": avail_durations,
                            "pricing": {
                                str(d): float(calculate_duration_base_amount(price_per_hour=hourly_rate, duration_minutes=d))
                                for d in avail_durations
                            },
                        })
            cursor += timedelta(minutes=SLOT_STEP_MINUTES)

    return {
        "turf_id": turf_id,
        "date": (target_date or day_start.date()).isoformat(),
        "price_per_hour": float(hourly_rate),
        "currency": turf.currency or "INR",
        "slots": [SlotSchema.model_validate(s).model_dump(mode="json") for s in slots],
        "booked_ranges": [
            {
                "booking_id": r["booking_id"],
                "start_time": r["start_time"].isoformat(),
                "end_time": r["end_time"].isoformat(),
                "duration_minutes": r["duration_minutes"],
                "status": r["status"],
                "booking_type": r["booking_type"],
            }
            for r in booked_ranges
        ],
        "start_options": start_options,
    }


@router.post("/{slot_id}/lock", response_model=SlotSchema)
async def lock_slot(
    slot_id: int,
    duration_minutes: int = 60,
    start_time: Optional[datetime] = None,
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

        start_dt, end_dt = resolve_booking_window(slot, duration_minutes, start_time)
        try:
            overlapping_slots = await ensure_window_available(
                db,
                turf_id=slot.turf_id,
                start_dt=start_dt,
                end_dt=end_dt,
                user_id=user.id,
                booking_type="full",
                base_slot=slot,
                for_update=True,
            )
        except HTTPException as exc:
            # Preserve 400 status on legacy single-slot lock conflicts if needed
            if exc.status_code == 409 and duration_minutes == 60 and start_time is None:
                raise HTTPException(status_code=400, detail=exc.detail)
            raise

        now = datetime.utcnow()
        lock_expiry = now + timedelta(minutes=10)
        for s in overlapping_slots:
            s.locked_until = lock_expiry
            s.locked_by = user.id
            db.add(s)

        await db.commit()
        for s in overlapping_slots:
            await db.refresh(s)

    for s in overlapping_slots:
        await ws_manager.broadcast(f"slots_{s.turf_id}", {
            "type": "slot_locked",
            "slot_id": s.id,
            "turf_id": s.turf_id,
            "locked_until": s.locked_until.isoformat() if s.locked_until else None,
            "locked_by": s.locked_by,
            "start_time": start_dt.isoformat(),
            "end_time": end_dt.isoformat(),
            "duration_minutes": duration_minutes,
        })

    return slot


@router.post("/{slot_id}/unlock", response_model=SlotSchema)
async def unlock_slot(
    slot_id: int,
    duration_minutes: int = 60,
    start_time: Optional[datetime] = None,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Release a temporary customer lock on a slot or multi-slot range."""
    user = await require_db_user(db, current_user)
    if slot_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid slot_id.")
    is_sqlite = is_sqlite_session(db)
    released_slots: List[Slot] = []

    async with sqlite_tx_guard(db, "bookings"):
        slot_stmt = select(Slot).filter(Slot.id == slot_id)
        if not is_sqlite:
            slot_stmt = slot_stmt.with_for_update()
        slot = (await db.execute(slot_stmt)).scalar_one_or_none()
        if not slot:
            raise HTTPException(status_code=404, detail="Slot not found")

        if slot.is_booked and duration_minutes == 60 and start_time is None:
            raise HTTPException(status_code=400, detail="Cannot unlock an already booked slot")

        start_dt, end_dt = resolve_booking_window(slot, duration_minutes, start_time)
        target_slots = await get_overlapping_slots(
            db,
            turf_id=slot.turf_id,
            start_dt=start_dt,
            end_dt=end_dt,
            for_update=True,
        )

        now = datetime.utcnow()
        turf = None
        for s in target_slots:
            if s.is_booked:
                continue
            if s.locked_until is None or s.locked_until <= now:
                if s.locked_until is not None or s.locked_by is not None:
                    s.locked_until = None
                    s.locked_by = None
                    db.add(s)
                    released_slots.append(s)
            else:
                if s.locked_until > now + timedelta(hours=1):
                    if len(target_slots) == 1:
                        raise HTTPException(status_code=403, detail="Slot is blocked by venue management")
                    continue
                if s.locked_by != user.id and user.role != "admin":
                    if turf is None:
                        turf = (await db.execute(select(Turf).filter(Turf.id == s.turf_id))).scalar_one_or_none()
                    if not turf or turf.owner_id != user.id:
                        if len(target_slots) == 1:
                            raise HTTPException(status_code=403, detail="Not authorized to unlock a slot held by another user")
                        continue
                s.locked_until = None
                s.locked_by = None
                db.add(s)
                released_slots.append(s)

        if released_slots:
            await db.commit()
            for s in released_slots:
                await db.refresh(s)

    for s in released_slots:
        await ws_manager.broadcast(f"slots_{s.turf_id}", {
            "type": "slot_released",
            "slot_id": s.id,
            "turf_id": s.turf_id,
            "is_booked": s.is_booked,
            "current_bookings": s.current_bookings,
            "capacity": s.capacity,
            "start_time": s.start_time.isoformat() if s.start_time else None,
            "end_time": s.end_time.isoformat() if s.end_time else None,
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
