from datetime import datetime, timedelta
import math
import re
from typing import List, Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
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
from app.db.models import Booking, Slot, Turf, User
from app.db.session import get_db
from app.schemas.schemas import Booking as BookingSchema, BookingCreate

router = APIRouter()

_VALID_BOOKING_TYPES = {"full", "join"}
_VALID_RESPOND_ACTIONS = {"accept", "decline"}


class ManualWalkInBookingRequest(BaseModel):
    turf_id: int
    customer_name: str
    customer_phone: str
    slot_time: str
    date: Optional[str] = None
    sport: str = "Football"
    amount: float = 1200.0
    payment_mode: str = "Cash Collected"


@router.get("/my-bookings", response_model=List[BookingSchema])
async def read_my_bookings(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = await require_db_user(db, current_user)
    result = await db.execute(
        select(Booking)
        .filter(Booking.user_id == user.id)
        .order_by(Booking.id.desc())
    )
    return result.scalars().all()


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
        if not math.isfinite(turf.price_per_hour) or turf.price_per_hour <= 0:
            raise HTTPException(status_code=400, detail="Venue pricing is invalid.")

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

        new_booking = Booking(
            user_id=user.id,
            turf_id=booking.turf_id,
            slot_id=booking.slot_id,
            total_price=price,
            status="confirmed",
            booking_type=booking_type,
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

        db.add(new_booking)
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

    return new_booking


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
        slot_str = "Evening Slot"
        if slot and slot.start_time and slot.end_time:
            slot_str = f"{slot.start_time.strftime('%I:%M %p')} - {slot.end_time.strftime('%I:%M %p')}"
        requests.append({
            "id": booking.id,
            "name": (b_user.full_name or b_user.email) if b_user else "Player",
            "phone": b_user.phone if b_user and b_user.phone else None,
            "turf_name": turf.name if turf else "Turf Arena",
            "turf_id": booking.turf_id,
            "slot_id": booking.slot_id,
            "slot": slot_str,
            "sport": "Football",
            "price": f"₹{int(booking.total_price)}",
            "players": f"{slot.capacity if slot else 10} Players",
            "status": booking.status or "confirmed",
            "booking_type": booking.booking_type or "full",
        })
    return requests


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
    slot_broadcast = None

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

        if action == "decline":
            slot_stmt = select(Slot).filter(Slot.id == booking.slot_id)
            if not is_sqlite:
                slot_stmt = slot_stmt.with_for_update()
            slot = (await db.execute(slot_stmt)).scalar_one_or_none()
            if slot:
                if booking.booking_type in ("full", "walk_in"):
                    slot.is_booked = False
                    slot.current_bookings = 0
                else:
                    slot.current_bookings = max(0, int(slot.current_bookings or 0) - 1)
                    slot.is_booked = False
                slot_broadcast = {
                    "type": "slot_released",
                    "slot_id": booking.slot_id,
                    "turf_id": booking.turf_id,
                    "is_booked": slot.is_booked,
                    "current_bookings": slot.current_bookings,
                    "capacity": slot.capacity,
                }

        await db.commit()

    if slot_broadcast:
        await ws_manager.broadcast(f"slots_{booking.turf_id}", slot_broadcast)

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
    if not math.isfinite(req.amount) or req.amount <= 0 or req.amount > 500000:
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
        slot_stmt = select(Slot).filter(
            Slot.turf_id == req.turf_id,
            Slot.is_booked == False,
            (Slot.locked_until == None) | (Slot.locked_until <= now),
        )
        if not is_sqlite:
            slot_stmt = slot_stmt.with_for_update()
        available_slot = (await db.execute(slot_stmt)).scalars().first()
        if not available_slot:
            available_slot = Slot(
                turf_id=req.turf_id,
                start_time=now,
                end_time=now + timedelta(hours=1),
                is_booked=True,
                capacity=10,
                current_bookings=10,
            )
            db.add(available_slot)
            await db.flush()
        else:
            available_slot.is_booked = True
            available_slot.current_bookings = available_slot.capacity

        new_booking = Booking(
            user_id=customer.id,
            turf_id=req.turf_id,
            slot_id=available_slot.id,
            total_price=float(req.amount),
            status="confirmed",
            booking_type="walk_in",
            booking_date=now,
        )
        db.add(new_booking)
        await db.commit()
        await db.refresh(new_booking)

    await ws_manager.broadcast(f"slots_{req.turf_id}", {
        "type": "slot_booked",
        "slot_id": available_slot.id,
        "turf_id": req.turf_id,
        "is_booked": True,
        "current_bookings": available_slot.current_bookings,
        "capacity": available_slot.capacity,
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
            "slot": clean_slot_time,
            "sport": req.sport,
            "price": f"₹{int(req.amount)}",
            "status": "confirmed",
        },
    )
    await ws_manager.broadcast_booking_update(
        {
            "type": "booking_created",
            "booking_id": new_booking.id,
            "turf_id": req.turf_id,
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
            "slot_time": clean_slot_time,
            "sport": req.sport,
            "amount": req.amount,
            "status": "confirmed",
        },
    }


@router.post("/{booking_id}/cancel")
async def cancel_booking(
    booking_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = await require_db_user(db, current_user)
    if booking_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid booking_id.")

    is_sqlite = is_sqlite_session(db)
    slot = None
    turf_owner_id = None

    async with sqlite_tx_guard(db, "bookings"):
        booking_stmt = select(Booking).filter(Booking.id == booking_id)
        if not is_sqlite:
            booking_stmt = booking_stmt.with_for_update()
        booking = (await db.execute(booking_stmt)).scalar_one_or_none()
        if not booking:
            raise HTTPException(status_code=404, detail="Booking not found")

        if booking.user_id != user.id and user.role != "admin":
            raise HTTPException(status_code=403, detail="Not authorized to cancel this booking")

        turf = (await db.execute(select(Turf).filter(Turf.id == booking.turf_id))).scalar_one_or_none()
        turf_owner_id = turf.owner_id if turf else None

        current_status = (booking.status or "").strip().lower()
        if current_status == "cancelled":
            return {"message": "Booking already cancelled"}
        if current_status in ("declined", "completed"):
            raise HTTPException(
                status_code=400,
                detail=f"Cannot cancel a booking that is already {current_status}.",
            )

        booking.status = "cancelled"

        slot_stmt = select(Slot).filter(Slot.id == booking.slot_id)
        if not is_sqlite:
            slot_stmt = slot_stmt.with_for_update()
        slot = (await db.execute(slot_stmt)).scalar_one_or_none()
        if slot:
            if booking.booking_type in ("full", "walk_in"):
                slot.is_booked = False
                slot.current_bookings = 0
            else:
                slot.current_bookings = max(0, int(slot.current_bookings or 0) - 1)
                slot.is_booked = False

        await db.commit()

    await ws_manager.broadcast(f"slots_{booking.turf_id}", {
        "type": "slot_released",
        "slot_id": booking.slot_id,
        "turf_id": booking.turf_id,
        "is_booked": slot.is_booked if slot else False,
        "current_bookings": slot.current_bookings if slot else 0,
        "capacity": slot.capacity if slot else 1,
    })

    await ws_manager.broadcast_booking_update(
        {
            "type": "booking_cancelled",
            "booking_id": booking_id,
            "turf_id": booking.turf_id,
            "slot_id": booking.slot_id,
        },
        target_user_ids=[booking.user_id],
        owner_id=turf_owner_id,
        turf_id=booking.turf_id,
    )
    await ws_manager.broadcast_booking_request_for_turf(
        booking.turf_id,
        turf_owner_id,
        {
            "type": "booking_cancelled",
            "booking_id": booking_id,
            "turf_id": booking.turf_id,
        },
    )
    await ws_manager.broadcast(f"user_{booking.user_id}", {
        "type": "booking_cancelled",
        "booking_id": booking_id,
    })

    return {"message": "Booking cancelled successfully"}
