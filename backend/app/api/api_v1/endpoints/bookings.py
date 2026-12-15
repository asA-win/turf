from datetime import datetime, timedelta
from decimal import Decimal
import math
import re
from typing import List, Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.core.notifications import send_to_user
from app.core.security import (
    get_current_user,
    is_sqlite_session,
    require_db_user,
    require_owner_or_admin,
    sqlite_tx_guard,
)
from app.core.websocket_manager import ws_manager
from app.services.booking_availability import (
    calculate_duration_base_amount,
    ensure_window_available,
    format_duration_label,
    get_overlapping_slots,
    resolve_booking_window,
    sync_slots_for_bookings,
    validate_duration_minutes,
)
from app.services.payment_orchestrator import process_booking_cancellation_and_refund
from app.db.models import Booking, Slot, Turf, User
from app.db.session import get_db
from app.schemas.schemas import (
    Booking as BookingSchema,
    BookingCreate,
    Slot as SlotSchema,
    Turf as TurfSchema,
)

router = APIRouter()

_VALID_BOOKING_TYPES = {"full", "join"}
_VALID_RESPOND_ACTIONS = {"accept", "decline"}


def _effective_booking_bounds(
    booking: Booking,
    slot: Optional[Slot],
) -> tuple[Optional[datetime], Optional[datetime]]:
    b_start = booking.start_time or (slot.start_time if slot else None)
    b_end = booking.end_time or (
        b_start + timedelta(minutes=int(booking.duration_minutes or 60)) if b_start else None
    )
    return b_start, b_end


def _serialize_booking(
    booking: Booking,
    turf: Optional[Turf] = None,
    slot: Optional[Slot] = None,
) -> dict:
    b_start, b_end = _effective_booking_bounds(booking, slot)
    return {
        "id": booking.id,
        "user_id": booking.user_id,
        "turf_id": booking.turf_id,
        "slot_id": booking.slot_id,
        "booking_type": booking.booking_type or "full",
        "booking_date": booking.booking_date,
        "start_time": b_start,
        "end_time": b_end,
        "total_price": float(booking.total_price or 0),
        "status": booking.status or "confirmed",
        "payment_status": booking.payment_status or "pending",
        "payment_method": booking.payment_method,
        "refund_status": booking.refund_status or "none",
        "commission_amount": float(booking.commission_amount or 0),
        "owner_share_amount": float(booking.owner_share_amount or 0),
        "duration_minutes": booking.duration_minutes or 60,
        "player_count": booking.player_count or 1,
        "extras": booking.extras,
        "pass_code": booking.pass_code,
        "checked_in_at": booking.checked_in_at,
        "turf_name": turf.name if turf else None,
        "turf_location": turf.location if turf else None,
        "turf_image_url": turf.image_url if turf else None,
        "slot_start_time": b_start,
        "slot_end_time": b_end,
        "turf": TurfSchema.model_validate(turf) if turf else None,
        "slot": SlotSchema.model_validate(slot) if slot else None,
    }


def _generate_pass_code(booking_id: int) -> str:
    return f"BYS-{booking_id:06d}-{uuid.uuid4().hex[:4].upper()}"


class ManualWalkInBookingRequest(BaseModel):
    turf_id: int
    customer_name: str
    customer_phone: str
    slot_time: str
    date: Optional[str] = None
    sport: str = "Football"
    amount: Optional[float] = None
    duration_minutes: int = 60
    start_time: Optional[datetime] = None
    payment_mode: str = "Cash Collected"


class CheckInRequest(BaseModel):
    pass_code: Optional[str] = None
    booking_id: Optional[int] = None


@router.get("/my-bookings", response_model=List[BookingSchema])
async def read_my_bookings(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = await require_db_user(db, current_user)
    result = await db.execute(
        select(Booking, Turf, Slot)
        .outerjoin(Turf, Booking.turf_id == Turf.id)
        .outerjoin(Slot, Booking.slot_id == Slot.id)
        .filter(Booking.user_id == user.id)
        .order_by(Booking.id.desc())
    )
    rows = result.all()
    return [_serialize_booking(b, t, s) for b, t, s in rows]


@router.post("/", response_model=BookingSchema)
async def create_booking(
    booking: BookingCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = await require_db_user(db, current_user)

    booking_type = (booking.booking_type or "").strip().lower()
    if booking_type not in _VALID_BOOKING_TYPES:
        raise HTTPException(
            status_code=400,
            detail="Invalid booking_type. Must be 'full' or 'join'.",
        )
    if booking.turf_id <= 0 or booking.slot_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid turf_id or slot_id.")

    is_sqlite = is_sqlite_session(db)

    async with sqlite_tx_guard(db, "bookings"):
        turf = (await db.execute(select(Turf).filter(Turf.id == booking.turf_id))).scalar_one_or_none()
        if not turf:
            raise HTTPException(status_code=404, detail="Turf not found.")
        if turf.status != "approved":
            raise HTTPException(status_code=400, detail="This turf is not approved for bookings.")
        if turf.owner_id is not None:
            owner_status = (
                await db.execute(select(User.owner_status).filter(User.id == turf.owner_id))
            ).scalar_one_or_none()
            if owner_status is None or str(owner_status).strip().lower() != "approved":
                raise HTTPException(status_code=400, detail="This turf is currently unavailable for bookings.")
        if not math.isfinite(turf.price_per_hour) or turf.price_per_hour <= 0:
            raise HTTPException(status_code=400, detail="Venue pricing is invalid.")
        raise HTTPException(
            status_code=402,
            detail="Direct booking confirmation without verified payment is disabled. Use POST /api/v1/payments/bookings/initiate.",
        )

        slot_stmt = select(Slot).filter(Slot.id == booking.slot_id)
        if not is_sqlite:
            slot_stmt = slot_stmt.with_for_update()
        slot = (await db.execute(slot_stmt)).scalar_one_or_none()

        if not slot or slot.turf_id != booking.turf_id:
            await db.rollback()
            raise HTTPException(status_code=400, detail="Invalid slot or turf")

        if slot.is_booked:
            await db.rollback()
            raise HTTPException(status_code=400, detail="Slot is already fully booked")

        now = datetime.utcnow()
        if slot.locked_until and slot.locked_until > now + timedelta(hours=1):
            await db.rollback()
            raise HTTPException(status_code=400, detail="Slot is blocked by venue management")

        if slot.locked_until and slot.locked_until > now and slot.locked_by != user.id:
            await db.rollback()
            raise HTTPException(status_code=400, detail="Slot is temporarily held by another user")

        slot_capacity = int(slot.capacity or 1)
        current_count = int(slot.current_bookings or 0)
        if slot_capacity <= 0:
            await db.rollback()
            raise HTTPException(status_code=400, detail="Slot capacity is invalid.")

        if booking_type == "full":
            if current_count > 0:
                await db.rollback()
                raise HTTPException(
                    status_code=400,
                    detail="Slot already has partial bookings and cannot be reserved as full.",
                )
            price = float(turf.price_per_hour)
        else:
            if slot_capacity <= 1:
                await db.rollback()
                raise HTTPException(status_code=400, detail="This slot does not support joining")
            if current_count >= slot_capacity:
                await db.rollback()
                raise HTTPException(status_code=400, detail="Slot is full")
            existing_join = (
                await db.execute(
                    select(Booking).filter(
                        Booking.user_id == user.id,
                        Booking.slot_id == booking.slot_id,
                        Booking.status.notin_(["cancelled", "declined"]),
                    )
                )
            ).scalar_one_or_none()
            if existing_join:
                await db.rollback()
                raise HTTPException(status_code=400, detail="You have already booked this slot.")
            price = float(turf.price_per_hour) / slot_capacity

        duration_minutes = int(booking.duration_minutes or 60)
        if duration_minutes < 30 or duration_minutes > 480:
            await db.rollback()
            raise HTTPException(status_code=400, detail="duration_minutes must be between 30 and 480.")
        player_count = int(booking.player_count or 1)
        if player_count < 1 or player_count > 100:
            await db.rollback()
            raise HTTPException(status_code=400, detail="player_count must be between 1 and 100.")
        clean_extras = (booking.extras or "").strip() or None

        new_booking = Booking(
            user_id=user.id,
            turf_id=booking.turf_id,
            slot_id=booking.slot_id,
            booking_date=slot.start_time or now,
            total_price=price,
            status="confirmed",
            booking_type=booking_type,
            duration_minutes=duration_minutes,
            player_count=player_count,
            extras=clean_extras,
        )

        if booking_type == "full":
            slot.is_booked = True
            slot.current_bookings = slot_capacity
            slot.locked_until = None
            slot.locked_by = None
        else:
            slot.current_bookings = current_count + 1
            if slot.current_bookings >= slot_capacity:
                slot.is_booked = True
                slot.locked_until = None
                slot.locked_by = None
            elif slot.locked_by == user.id:
                slot.locked_until = None
                slot.locked_by = None

        db.add(new_booking)
        await db.flush()
        new_booking.pass_code = _generate_pass_code(new_booking.id)
        await db.commit()
        await db.refresh(new_booking)
        await db.refresh(slot)

    await ws_manager.broadcast(f"slots_{booking.turf_id}", {
        "type": "slot_booked",
        "slot_id": booking.slot_id,
        "turf_id": booking.turf_id,
        "is_booked": slot.is_booked,
        "current_bookings": slot.current_bookings,
        "capacity": slot.capacity,
    })

    slot_time_str = (
        f"{slot.start_time.strftime('%I:%M %p')} - {slot.end_time.strftime('%I:%M %p')}"
        if slot and slot.start_time and slot.end_time
        else "Evening Slot"
    )
    await ws_manager.broadcast_booking_request_for_turf(
        booking.turf_id,
        turf.owner_id,
        {
            "type": "new_booking_request",
            "id": new_booking.id,
            "name": (user.full_name or "").strip() or f"Player {user.id}",
            "turf_id": booking.turf_id,
            "turf_name": turf.name if turf else "Turf Arena",
            "slot_id": booking.slot_id,
            "slot": slot_time_str,
            "sport": "Football (6v6)",
            "price": f"₹{int(price)}",
            "players": f"{slot.capacity if slot else 10} Players",
            "status": new_booking.status or "confirmed",
        },
    )

    await ws_manager.broadcast(f"user_{user.id}", {
        "type": "booking_created",
        "booking_id": new_booking.id,
        "turf_id": booking.turf_id,
        "slot_id": booking.slot_id,
    })
    await ws_manager.broadcast_booking_update(
        {
            "type": "booking_created",
            "booking_id": new_booking.id,
            "turf_id": booking.turf_id,
            "slot_id": booking.slot_id,
        },
        target_user_ids=[user.id],
        owner_id=turf.owner_id,
        turf_id=booking.turf_id,
    )

    try:
        await send_to_user(
            db,
            user.id,
            "Booking Confirmed!",
            f"Your booking for {turf.name} at {slot.start_time.strftime('%I:%M %p')} is confirmed.",
            {"booking_id": str(new_booking.id)},
        )

        if turf.owner_id:
            await send_to_user(
                db,
                turf.owner_id,
                "New Booking!",
                f"A new booking has been made for {turf.name} by {user.full_name or user.email}.",
                {"booking_id": str(new_booking.id)},
            )
    except Exception as e:
        print(f"Notification error: {e}")

    return _serialize_booking(new_booking, turf, slot)


@router.get("/requests")
async def get_booking_requests(
    turf_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = require_owner_or_admin(await require_db_user(db, current_user))

    if turf_id is not None:
        if turf_id <= 0:
            raise HTTPException(status_code=400, detail="Invalid turf_id.")
        turf = (await db.execute(select(Turf).filter(Turf.id == turf_id))).scalar_one_or_none()
        if not turf:
            raise HTTPException(status_code=404, detail="Turf not found.")
        if user.role != "admin" and turf.owner_id != user.id:
            raise HTTPException(status_code=403, detail="Not authorized to view booking requests for this turf.")

    query = (
        select(Booking, Slot, Turf, User)
        .outerjoin(Slot, Booking.slot_id == Slot.id)
        .outerjoin(Turf, Booking.turf_id == Turf.id)
        .outerjoin(User, Booking.user_id == User.id)
    )

    if user.role != "admin":
        query = query.filter(Turf.owner_id == user.id)

    if turf_id:
        query = query.filter(Booking.turf_id == turf_id)

    result = await db.execute(query.order_by(Booking.id.desc()).limit(100))
    rows = result.all()
    requests = []
    for booking, slot, turf, b_user in rows:
        b_start, b_end = _effective_booking_bounds(booking, slot)
        slot_str = "Evening Slot"
        if b_start and b_end:
            slot_str = f"{b_start.strftime('%I:%M %p')} - {b_end.strftime('%I:%M %p')}"
        booking_dt = b_start if b_start else booking.booking_date
        duration_mins = booking.duration_minutes or 60
        requests.append({
            "id": booking.id,
            "name": (b_user.full_name or b_user.email) if b_user else "Player",
            "phone": b_user.phone if b_user and b_user.phone else None,
            "turf_name": turf.name if turf else "Turf Arena",
            "turf_id": booking.turf_id,
            "slot_id": booking.slot_id,
            "slot": slot_str,
            "start_time": b_start.isoformat() if b_start else None,
            "end_time": b_end.isoformat() if b_end else None,
            "slot_start_time": b_start.isoformat() if b_start else None,
            "slot_end_time": b_end.isoformat() if b_end else None,
            "date": booking_dt.strftime("%Y-%m-%d") if booking_dt else None,
            "sport": "Football",
            "price": f"₹{int(booking.total_price)}",
            "amount": float(booking.total_price or 0),
            "players": f"{booking.player_count or (slot.capacity if slot else 10)} Players",
            "player_count": booking.player_count or 1,
            "duration_minutes": duration_mins,
            "duration_label": format_duration_label(duration_mins),
            "extras": booking.extras,
            "status": booking.status or "confirmed",
            "payment_status": booking.payment_status or "pending",
            "payment_method": booking.payment_method,
            "refund_status": booking.refund_status or "none",
            "commission_amount": float(booking.commission_amount or 0),
            "owner_share_amount": float(booking.owner_share_amount or 0),
            "booking_type": booking.booking_type or "full",
            "pass_code": booking.pass_code,
            "is_checked_in": booking.checked_in_at is not None,
            "checked_in_at": booking.checked_in_at.isoformat() if booking.checked_in_at else None,
        })
    return requests


async def _perform_check_in(
    db: AsyncSession,
    actor: User,
    booking_id: Optional[int] = None,
    pass_code: Optional[str] = None,
) -> dict:
    clean_code = (pass_code or "").strip()
    if booking_id is not None and booking_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid booking_id.")
    if booking_id is None and not clean_code:
        raise HTTPException(status_code=400, detail="Either booking_id or pass_code is required.")

    is_sqlite = is_sqlite_session(db)
    async with sqlite_tx_guard(db, "bookings"):
        if booking_id is not None:
            stmt = select(Booking).filter(Booking.id == booking_id)
        else:
            stmt = select(Booking).filter(Booking.pass_code == clean_code.upper())
            if not clean_code.upper().startswith("BYS-"):
                # Allow numeric booking ID or BYS000123 format fallback
                digits = re.sub(r"[^0-9]", "", clean_code)
                if digits and clean_code.upper().startswith("BYS"):
                    stmt = select(Booking).filter(Booking.id == int(digits))
                elif clean_code.isdigit():
                    stmt = select(Booking).filter(Booking.id == int(clean_code))

        if not is_sqlite:
            stmt = stmt.with_for_update()
        booking = (await db.execute(stmt)).scalar_one_or_none()
        if not booking:
            raise HTTPException(status_code=404, detail="Booking not found for this pass.")

        turf = (await db.execute(select(Turf).filter(Turf.id == booking.turf_id))).scalar_one_or_none()
        if actor.role != "admin" and (not turf or turf.owner_id != actor.id):
            raise HTTPException(status_code=403, detail="Not authorized to check in bookings for this turf.")

        status_lower = (booking.status or "").strip().lower()
        if status_lower != "confirmed":
            raise HTTPException(
                status_code=400,
                detail=f"Cannot check in a booking with status '{booking.status}'.",
            )

        if booking.checked_in_at is not None:
            raise HTTPException(
                status_code=409,
                detail="Booking is already checked in.",
            )

        now = datetime.utcnow()
        booking.checked_in_at = now
        booking.checked_in_by = actor.id
        await db.commit()
        await db.refresh(booking)

        slot = (await db.execute(select(Slot).filter(Slot.id == booking.slot_id))).scalar_one_or_none()
        b_user = (await db.execute(select(User).filter(User.id == booking.user_id))).scalar_one_or_none()

    b_start, b_end = _effective_booking_bounds(booking, slot)
    slot_str = (
        f"{b_start.strftime('%I:%M %p')} - {b_end.strftime('%I:%M %p')}"
        if b_start and b_end
        else "Confirmed Slot"
    )
    booking_dt = b_start if b_start else booking.booking_date

    await ws_manager.broadcast_booking_update(
        {
            "type": "booking_checked_in",
            "booking_id": booking.id,
            "turf_id": booking.turf_id,
            "checked_in_at": booking.checked_in_at.isoformat(),
        },
        target_user_ids=[booking.user_id],
        owner_id=turf.owner_id if turf else None,
        turf_id=booking.turf_id,
    )

    return {
        "success": True,
        "message": "Player checked in successfully.",
        "booking_id": booking.id,
        "pass_code": booking.pass_code,
        "checked_in_at": booking.checked_in_at.isoformat(),
        "customer_name": (b_user.full_name or b_user.email) if b_user else "Player",
        "turf_id": booking.turf_id,
        "turf_name": turf.name if turf else "Turf Arena",
        "slot": slot_str,
        "date": booking_dt.strftime("%Y-%m-%d") if booking_dt else None,
        "player_count": booking.player_count or 1,
        "duration_minutes": booking.duration_minutes or 60,
        "extras": booking.extras,
        "total_price": booking.total_price,
        "status": booking.status,
    }


@router.post("/check-in")
async def check_in_by_pass(
    req: CheckInRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Verify and check in a booking by pass_code or booking_id (owner/admin only)."""
    actor = require_owner_or_admin(await require_db_user(db, current_user))
    return await _perform_check_in(db, actor, booking_id=req.booking_id, pass_code=req.pass_code)


@router.post("/{booking_id}/check-in")
async def check_in_booking_by_id(
    booking_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Verify and check in a booking by ID (owner/admin only)."""
    actor = require_owner_or_admin(await require_db_user(db, current_user))
    return await _perform_check_in(db, actor, booking_id=booking_id)


class RespondBookingRequest(BaseModel):
    action: str  # "accept" or "decline"


@router.post("/{booking_id}/respond")
async def respond_booking_request(
    booking_id: int,
    req: RespondBookingRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = require_owner_or_admin(await require_db_user(db, current_user))
    action = (req.action or "").strip().lower()
    if action not in _VALID_RESPOND_ACTIONS:
        raise HTTPException(status_code=400, detail="Invalid action. Must be 'accept' or 'decline'.")
    if booking_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid booking_id.")

    is_sqlite = is_sqlite_session(db)
    slot_broadcasts: list[dict] = []

    async with sqlite_tx_guard(db, "bookings"):
        booking_stmt = select(Booking).filter(Booking.id == booking_id)
        if not is_sqlite:
            booking_stmt = booking_stmt.with_for_update()
        booking = (await db.execute(booking_stmt)).scalar_one_or_none()
        if not booking:
            raise HTTPException(status_code=404, detail="Booking not found")

        turf = (await db.execute(select(Turf).filter(Turf.id == booking.turf_id))).scalar_one_or_none()
        if user.role != "admin" and (not turf or turf.owner_id != user.id):
            raise HTTPException(status_code=403, detail="Not authorized to manage bookings for this turf")

        current_status = (booking.status or "").strip().lower()
        if current_status in ("cancelled", "declined", "completed"):
            raise HTTPException(
                status_code=400,
                detail=f"Cannot {action} a booking that is already {current_status}.",
            )

        new_status = "confirmed" if action == "accept" else "declined"
        booking.status = new_status
        await db.flush()

        if action == "decline":
            slot = (await db.execute(select(Slot).filter(Slot.id == booking.slot_id))).scalar_one_or_none()
            b_start, b_end = _effective_booking_bounds(booking, slot)
            target_slots = (
                await get_overlapping_slots(
                    db,
                    turf_id=booking.turf_id,
                    start_dt=b_start,
                    end_dt=b_end,
                    for_update=True,
                )
                if b_start and b_end
                else ([slot] if slot else [])
            )
            if target_slots:
                await sync_slots_for_bookings(db, turf_id=booking.turf_id, slots=target_slots)
                for s in target_slots:
                    slot_broadcasts.append({
                        "type": "slot_released",
                        "slot_id": s.id,
                        "turf_id": booking.turf_id,
                        "is_booked": s.is_booked,
                        "current_bookings": s.current_bookings,
                        "capacity": s.capacity,
                        "start_time": s.start_time.isoformat() if s.start_time else None,
                        "end_time": s.end_time.isoformat() if s.end_time else None,
                    })

        await db.commit()

    for sb in slot_broadcasts:
        await ws_manager.broadcast(f"slots_{booking.turf_id}", sb)

    await ws_manager.broadcast_booking_request_for_turf(
        booking.turf_id,
        turf.owner_id if turf else None,
        {
            "type": "request_status_updated",
            "booking_id": booking_id,
            "turf_id": booking.turf_id,
            "status": new_status,
        },
    )
    await ws_manager.broadcast_booking_update(
        {
            "type": "request_status_updated",
            "booking_id": booking_id,
            "turf_id": booking.turf_id,
            "status": new_status,
        },
        target_user_ids=[booking.user_id],
        owner_id=turf.owner_id if turf else None,
        turf_id=booking.turf_id,
    )
    await ws_manager.broadcast(f"user_{booking.user_id}", {
        "type": "booking_status_updated",
        "booking_id": booking_id,
        "status": new_status,
    })

    return {"message": f"Booking {new_status}", "booking_id": booking_id, "status": new_status}


@router.post("/manual")
async def create_manual_walkin_booking(
    req: ManualWalkInBookingRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Create a persistent walk-in booking for an approved owner's venue."""
    owner = require_owner_or_admin(await require_db_user(db, current_user))

    if req.turf_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid turf_id.")
    clean_name = (req.customer_name or "").strip()
    clean_slot_time = (req.slot_time or "").strip()
    clean_phone = re.sub(r"[^0-9+]", "", req.customer_phone or "")
    if not clean_name or len(re.sub(r"[^0-9]", "", clean_phone)) < 8 or not clean_slot_time:
        raise HTTPException(
            status_code=400,
            detail="Valid customer_name, customer_phone (>=8 digits), and slot_time are required.",
        )
    validate_duration_minutes(req.duration_minutes)
    if req.amount is not None and (not math.isfinite(req.amount) or req.amount <= 0 or req.amount > 500000):
        raise HTTPException(status_code=400, detail="Amount must be between 0 and 500000.")

    is_sqlite = is_sqlite_session(db)

    async with sqlite_tx_guard(db, "bookings"):
        turf = (await db.execute(select(Turf).filter(Turf.id == req.turf_id))).scalar_one_or_none()
        if not turf:
            raise HTTPException(status_code=404, detail="Turf not found")
        if owner.role != "admin" and turf.owner_id != owner.id:
            raise HTTPException(status_code=403, detail="Not authorized to create manual bookings for this turf")
        if turf.status != "approved":
            raise HTTPException(status_code=400, detail="Cannot create bookings for an unapproved turf.")

        cust_query = await db.execute(
            select(User).filter((User.phone == clean_phone) | (User.phone == req.customer_phone))
        )
        customer = cust_query.scalar_one_or_none()
        if not customer:
            suffix = uuid.uuid4().hex[:8]
            customer = User(
                firebase_uid=f"walkin_{datetime.utcnow().strftime('%Y%m%d%H%M%S')}_{suffix}",
                full_name=clean_name,
                phone=clean_phone,
                role="user",
                is_verified=True,
            )
            db.add(customer)
            await db.flush()

        now = datetime.utcnow()
        target_date = now.date()
        if req.date is not None and req.date.strip():
            try:
                target_date = datetime.strptime(req.date.strip(), "%Y-%m-%d").date()
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid date format. Expected YYYY-MM-DD.")

        day_slots_stmt = (
            select(Slot)
            .filter(
                Slot.turf_id == req.turf_id,
                func.date(Slot.start_time) == target_date,
            )
            .order_by(Slot.start_time)
        )
        if not is_sqlite:
            day_slots_stmt = day_slots_stmt.with_for_update()
        day_slots = list((await db.execute(day_slots_stmt)).scalars().all())

        # Match requested slot_time against real slots for that date
        normalized_req_time = re.sub(r"\s+", " ", clean_slot_time).upper()
        matched_slot = None
        for s in day_slots:
            if not s.start_time or not s.end_time:
                continue
            label_12h = f"{s.start_time.strftime('%I:%M %p')} - {s.end_time.strftime('%I:%M %p')}".upper()
            label_12h_no_pad = f"{s.start_time.strftime('%I:%M %p').lstrip('0')} - {s.end_time.strftime('%I:%M %p').lstrip('0')}".upper()
            start_12h = s.start_time.strftime("%I:%M %p").upper()
            start_24h = s.start_time.strftime("%H:%M")
            if normalized_req_time in (label_12h, label_12h_no_pad, start_12h, start_24h):
                matched_slot = s
                break

        if not matched_slot:
            raise HTTPException(
                status_code=404,
                detail=f"No slot matching '{clean_slot_time}' found for {target_date.isoformat()}.",
            )

        b_start, b_end = resolve_booking_window(matched_slot, req.duration_minutes, req.start_time)
        overlapping_slots = await ensure_window_available(
            db,
            turf_id=req.turf_id,
            start_dt=b_start,
            end_dt=b_end,
            user_id=None,
            booking_type="walk_in",
            base_slot=matched_slot,
            for_update=True,
            lock_conflict_status=400,
        )
        available_slot = matched_slot

        computed_amount = float(
            calculate_duration_base_amount(
                price_per_hour=Decimal(str(turf.price_per_hour or 0)),
                duration_minutes=req.duration_minutes,
            )
        )
        final_amount = float(req.amount) if req.amount is not None else computed_amount

        new_booking = Booking(
            user_id=customer.id,
            turf_id=req.turf_id,
            slot_id=available_slot.id,
            start_time=b_start,
            end_time=b_end,
            duration_minutes=req.duration_minutes,
            total_price=final_amount,
            base_amount=final_amount,
            commission_rate=0,
            commission_amount=0,
            owner_share_amount=final_amount,
            payment_status="walk_in_paid",
            payment_method=(req.payment_mode or "cash").strip(),
            status="confirmed",
            booking_type="walk_in",
            booking_date=b_start,
        )
        db.add(new_booking)
        await db.flush()
        new_booking.pass_code = _generate_pass_code(new_booking.id)
        await sync_slots_for_bookings(db, turf_id=req.turf_id, slots=overlapping_slots)
        await db.commit()
        await db.refresh(new_booking)

    slot_range_str = f"{b_start.strftime('%I:%M %p')} - {b_end.strftime('%I:%M %p')}"
    for s in overlapping_slots:
        await ws_manager.broadcast(f"slots_{req.turf_id}", {
            "type": "slot_booked",
            "slot_id": s.id,
            "turf_id": req.turf_id,
            "booking_id": new_booking.id,
            "is_booked": s.is_booked,
            "current_bookings": s.current_bookings,
            "capacity": s.capacity,
            "start_time": b_start.isoformat(),
            "end_time": b_end.isoformat(),
            "duration_minutes": req.duration_minutes,
        })
    await ws_manager.broadcast_booking_request_for_turf(
        req.turf_id,
        turf.owner_id,
        {
            "type": "new_booking_request",
            "id": new_booking.id,
            "name": f"{clean_name} (Walk-in)",
            "turf_id": req.turf_id,
            "turf_name": turf.name,
            "slot": slot_range_str,
            "start_time": b_start.isoformat(),
            "end_time": b_end.isoformat(),
            "duration_minutes": req.duration_minutes,
            "duration_label": format_duration_label(req.duration_minutes),
            "sport": req.sport,
            "price": f"₹{int(final_amount)}",
            "amount": final_amount,
            "payment_status": "walk_in_paid",
            "status": "confirmed",
        },
    )
    await ws_manager.broadcast_booking_update(
        {
            "type": "booking_created",
            "booking_id": new_booking.id,
            "turf_id": req.turf_id,
            "start_time": b_start.isoformat(),
            "end_time": b_end.isoformat(),
            "duration_minutes": req.duration_minutes,
        },
        target_user_ids=[customer.id],
        owner_id=turf.owner_id,
        turf_id=req.turf_id,
    )

    return {
        "success": True,
        "booking_id": new_booking.id,
        "message": f"Walk-in booking created for {clean_name}",
        "booking": {
            "id": new_booking.id,
            "turf_id": req.turf_id,
            "turf_name": turf.name,
            "customer_name": clean_name,
            "customer_phone": clean_phone,
            "slot_time": slot_range_str,
            "start_time": b_start.isoformat(),
            "end_time": b_end.isoformat(),
            "duration_minutes": req.duration_minutes,
            "duration_label": format_duration_label(req.duration_minutes),
            "sport": req.sport,
            "amount": final_amount,
            "payment_status": "walk_in_paid",
            "status": "confirmed",
        },
    }


@router.post("/{booking_id}/cancel")
async def cancel_booking(
    booking_id: int,
    reason: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = await require_db_user(db, current_user)
    if booking_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid booking_id.")

    booking = (await db.execute(select(Booking).filter(Booking.id == booking_id))).scalar_one_or_none()
    if not booking:
        raise HTTPException(status_code=404, detail="Booking not found")

    if booking.user_id != user.id and user.role != "admin":
        raise HTTPException(status_code=403, detail="Not authorized to cancel this booking")

    current_status = (booking.status or "").strip().lower()
    if current_status == "cancelled":
        return {"message": "Booking already cancelled", "booking_id": booking.id, "refund_status": booking.refund_status}
    if current_status in ("declined", "completed"):
        raise HTTPException(
            status_code=400,
            detail=f"Cannot cancel a booking that is already {current_status}.",
        )

    result = await process_booking_cancellation_and_refund(
        db,
        booking=booking,
        actor_user_id=user.id,
        reason=reason,
        force_full_refund=(user.role == "admin"),
    )
    return {
        "message": "Booking cancelled successfully",
        **result,
    }
