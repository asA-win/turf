from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable, List, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import is_sqlite_session
from app.db.models import Booking, Slot

ALLOWED_DURATION_MINUTES: Tuple[int, ...] = (60, 90, 120, 150, 180, 210, 240)
SLOT_STEP_MINUTES = 30
PENDING_PAYMENT_LOCK_MINUTES = 10


def normalize_naive_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def validate_duration_minutes(duration_minutes: int) -> int:
    if duration_minutes not in ALLOWED_DURATION_MINUTES:
        raise HTTPException(
            status_code=400,
            detail=(
                "duration_minutes must be in 30-minute increments between 60 and 240 "
                f"(allowed: {', '.join(str(d) for d in ALLOWED_DURATION_MINUTES)})."
            ),
        )
    return duration_minutes


def format_duration_label(duration_minutes: int) -> str:
    mins = int(duration_minutes or 60)
    hours = mins / 60.0
    if mins % 60 == 0:
        h = mins // 60
        return f"{h} Hour" if h == 1 else f"{h} Hours"
    return f"{hours:.1f} Hours"


def calculate_duration_base_amount(
    *,
    price_per_hour: Decimal,
    duration_minutes: int,
    booking_type: str = "full",
    slot_capacity: int = 1,
    player_count: int = 1,
) -> Decimal:
    hours = Decimal(str(duration_minutes)) / Decimal("60")
    if booking_type == "join":
        cap = Decimal(str(max(1, slot_capacity)))
        amount = (price_per_hour / cap) * Decimal(str(max(1, player_count))) * hours
    else:
        amount = price_per_hour * hours
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def resolve_booking_window(
    base_slot: Slot,
    duration_minutes: int,
    requested_start_time: Optional[datetime] = None,
) -> Tuple[datetime, datetime]:
    validate_duration_minutes(duration_minutes)
    if not base_slot.start_time or not base_slot.end_time:
        raise HTTPException(status_code=400, detail="Selected slot has invalid time bounds.")

    if requested_start_time is not None:
        start_dt = normalize_naive_utc(requested_start_time)
        assert start_dt is not None
        if start_dt.minute not in (0, 30) or start_dt.second != 0 or start_dt.microsecond != 0:
            raise HTTPException(
                status_code=400,
                detail="Start time must align to 30-minute increments (:00 or :30).",
            )
        if start_dt < base_slot.start_time or start_dt >= base_slot.end_time:
            raise HTTPException(
                status_code=400,
                detail="Requested start_time must fall within the selected base slot.",
            )
    else:
        start_dt = base_slot.start_time

    end_dt = start_dt + timedelta(minutes=duration_minutes)
    return start_dt, end_dt


def _booking_effective_bounds(booking: Booking, slot: Optional[Slot]) -> Tuple[Optional[datetime], Optional[datetime]]:
    b_start = booking.start_time or (slot.start_time if slot else None)
    if b_start is None:
        return None, None
    b_end = booking.end_time
    if b_end is None:
        b_end = b_start + timedelta(minutes=int(booking.duration_minutes or 60))
    return b_start, b_end


async def get_overlapping_slots(
    db: AsyncSession,
    *,
    turf_id: int,
    start_dt: datetime,
    end_dt: datetime,
    for_update: bool = False,
) -> List[Slot]:
    stmt = (
        select(Slot)
        .filter(
            Slot.turf_id == turf_id,
            Slot.start_time < end_dt,
            Slot.end_time > start_dt,
        )
        .order_by(Slot.start_time)
    )
    if for_update and not is_sqlite_session(db):
        stmt = stmt.with_for_update()
    return list((await db.execute(stmt)).scalars().all())


def _is_slot_owner_blocked(slot: Slot, now: datetime) -> bool:
    if getattr(slot, "is_blocked", False):
        return True
    if slot.locked_until and slot.locked_until > now + timedelta(hours=1):
        return True
    return False


async def ensure_window_available(
    db: AsyncSession,
    *,
    turf_id: int,
    start_dt: datetime,
    end_dt: datetime,
    user_id: Optional[int],
    booking_type: str = "full",
    base_slot: Optional[Slot] = None,
    exclude_booking_id: Optional[int] = None,
    for_update: bool = False,
    lock_conflict_status: int = 409,
) -> List[Slot]:
    """Validate that [start_dt, end_dt) is covered by open slots and has no overlapping bookings."""
    overlapping_slots = await get_overlapping_slots(
        db,
        turf_id=turf_id,
        start_dt=start_dt,
        end_dt=end_dt,
        for_update=for_update,
    )
    if not overlapping_slots:
        raise HTTPException(
            status_code=400,
            detail="No operational slots exist for the requested time range.",
        )

    # Verify contiguous 30-minute coverage across [start_dt, end_dt)
    cursor = start_dt
    while cursor < end_dt:
        step_end = cursor + timedelta(minutes=SLOT_STEP_MINUTES)
        covered = any(
            s.start_time is not None
            and s.end_time is not None
            and s.start_time <= cursor
            and s.end_time >= step_end
            for s in overlapping_slots
        )
        if not covered:
            raise HTTPException(
                status_code=400,
                detail="Requested duration extends outside available venue operating hours.",
            )
        cursor = step_end

    now = datetime.utcnow()
    for s in overlapping_slots:
        if _is_slot_owner_blocked(s, now):
            raise HTTPException(
                status_code=400,
                detail="Selected time range includes a slot blocked by venue management.",
            )
        if s.locked_until and s.locked_until > now and (user_id is None or s.locked_by != user_id):
            raise HTTPException(
                status_code=lock_conflict_status,
                detail="Selected time range is temporarily locked by another user.",
            )

    # Fetch active bookings for this turf (including legacy rows without start_time/end_time)
    b_stmt = (
        select(Booking, Slot)
        .outerjoin(Slot, Booking.slot_id == Slot.id)
        .filter(
            Booking.turf_id == turf_id,
            Booking.status.in_(["confirmed", "pending_payment"]),
        )
    )
    if exclude_booking_id is not None:
        b_stmt = b_stmt.filter(Booking.id != exclude_booking_id)

    booking_rows = (await db.execute(b_stmt)).all()
    active_lock_users = {
        s.locked_by
        for s in overlapping_slots
        if s.locked_until and s.locked_until > now and s.locked_by is not None
    }

    slots_with_any_confirmed_booking: set[int] = set()
    for b, b_slot in booking_rows:
        b_start, b_end = _booking_effective_bounds(b, b_slot)
        if b_start is None or b_end is None:
            continue

        if b.status == "confirmed":
            for s in overlapping_slots:
                if s.start_time and s.end_time and b_start < s.end_time and b_end > s.start_time:
                    slots_with_any_confirmed_booking.add(s.id)

        if b.status == "pending_payment":
            # Only treat pending_payment as active if its lock window has not expired
            still_held = (
                (b.created_at is not None and (now - b.created_at) < timedelta(minutes=PENDING_PAYMENT_LOCK_MINUTES))
                or (b.user_id in active_lock_users)
            )
            if not still_held:
                continue
            # Allow the same user to retry/re-initiate on their own lock unless it's a different range
            if user_id is not None and b.user_id == user_id:
                continue

        # Standard interval overlap check: existing_start < requested_end AND existing_end > requested_start
        if b_start < end_dt and b_end > start_dt:
            if (
                booking_type == "join"
                and b.booking_type == "join"
                and base_slot is not None
                and b.slot_id == base_slot.id
                and (end_dt - start_dt) == timedelta(minutes=60)
                and (base_slot.current_bookings or 0) < (base_slot.capacity or 1)
            ):
                continue
            raise HTTPException(
                status_code=400,
                detail="Selected time range is already booked or overlaps with an existing booking.",
            )

    # Guard against legacy/test fixtures where slot.is_booked=True directly without Booking rows
    for s in overlapping_slots:
        if booking_type == "join":
            if s.is_booked or (s.current_bookings or 0) >= (s.capacity or 1):
                raise HTTPException(status_code=400, detail="Slot is already full.")
        else:
            if (s.is_booked or (s.current_bookings or 0) > 0) and s.id not in slots_with_any_confirmed_booking:
                raise HTTPException(
                    status_code=400,
                    detail="Selected time range overlaps with a booked slot.",
                )

    return overlapping_slots


async def sync_slots_for_bookings(
    db: AsyncSession,
    *,
    turf_id: int,
    slots: Iterable[Slot],
) -> List[Slot]:
    slot_list = list(slots)
    if not slot_list:
        return []

    min_start = min(s.start_time for s in slot_list if s.start_time is not None)
    max_end = max(s.end_time for s in slot_list if s.end_time is not None)

    b_stmt = (
        select(Booking, Slot)
        .outerjoin(Slot, Booking.slot_id == Slot.id)
        .filter(
            Booking.turf_id == turf_id,
            Booking.status == "confirmed",
        )
    )
    rows = (await db.execute(b_stmt)).all()
    confirmed_ranges: List[Tuple[Booking, datetime, datetime]] = []
    for b, b_slot in rows:
        b_start, b_end = _booking_effective_bounds(b, b_slot)
        if b_start is not None and b_end is not None and b_start < max_end and b_end > min_start:
            confirmed_ranges.append((b, b_start, b_end))

    now = datetime.utcnow()
    for s in slot_list:
        if not s.start_time or not s.end_time:
            continue
        overlapping = [
            b for b, b_start, b_end in confirmed_ranges
            if b_start < s.end_time and b_end > s.start_time
        ]
        if any(b.booking_type in ("full", "walk_in") for b in overlapping):
            s.is_booked = True
            s.current_bookings = s.capacity or 1
        elif overlapping:
            total_players = sum(max(1, b.player_count or 1) for b in overlapping)
            s.current_bookings = total_players
            s.is_booked = total_players >= (s.capacity or 1)
        else:
            s.is_booked = False
            s.current_bookings = 0

        if not _is_slot_owner_blocked(s, now):
            s.locked_until = None
            s.locked_by = None
        db.add(s)

    return slot_list
