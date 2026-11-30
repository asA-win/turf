import asyncio
from contextlib import asynccontextmanager
import math
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.core.security import get_current_user, require_db_user
from app.core.websocket_manager import ws_manager
from app.db.models import ParkingReservation, Turf
from app.db.session import get_db

router = APIRouter()

_TOTAL_PARKING_SLOTS = 50
_DEFAULT_PARKING_PRICE = 50.0
_VALID_VEHICLE_TYPES = {"car": "Car", "bike": "Bike", "ev": "EV"}
_PG_PARKING_LOCK_KEY = 706001
# Process-local fallback for SQLite only (single-worker dev/tests); PostgreSQL uses pg_advisory_xact_lock.
_SQLITE_PARKING_LOCKS: dict[int, asyncio.Lock] = {}


def _is_sqlite_session(db: AsyncSession) -> bool:
    bind = db.get_bind()
    return bind is not None and bind.dialect.name == "sqlite"


def _get_sqlite_parking_lock() -> asyncio.Lock:
    loop_key = id(asyncio.get_running_loop())
    lock = _SQLITE_PARKING_LOCKS.get(loop_key)
    if lock is None:
        lock = asyncio.Lock()
        _SQLITE_PARKING_LOCKS[loop_key] = lock
    return lock


@asynccontextmanager
async def _parking_tx_guard(db: AsyncSession):
    if _is_sqlite_session(db):
        async with _get_sqlite_parking_lock():
            yield
    else:
        yield


async def _acquire_db_parking_lock(db: AsyncSession) -> None:
    if not _is_sqlite_session(db):
        await db.execute(
            text("SELECT pg_advisory_xact_lock(:lock_key)"),
            {"lock_key": _PG_PARKING_LOCK_KEY},
        )


async def _count_reserved_slots(db: AsyncSession) -> int:
    count_res = await db.execute(select(func.count(ParkingReservation.id)))
    return int(count_res.scalar_one() or 0)


class ParkingReserveRequest(BaseModel):
    user_id: Optional[int] = None
    turf_id: Optional[int] = None
    vehicle_type: str = "Car"
    price: Optional[float] = None


@router.get("/status")
async def get_parking_status(db: AsyncSession = Depends(get_db)):
    used_slots = await _count_reserved_slots(db)
    available_slots = max(0, _TOTAL_PARKING_SLOTS - used_slots)

    return {
        "venue": "Elite Arena",
        "available_slots": available_slots,
        "total_slots": _TOTAL_PARKING_SLOTS,
        "price": _DEFAULT_PARKING_PRICE,
        "vehicle_types": ["Car", "Bike", "EV"],
    }


@router.post("/reserve")
async def reserve_parking(
    req: ParkingReserveRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Reserve a parking slot atomically against the 50-slot limit for the authenticated DB user."""
    db_user = await require_db_user(db, current_user)

    if "user_id" in req.model_fields_set and req.user_id not in (None, db_user.id):
        raise HTTPException(
            status_code=403,
            detail="Forbidden: Cannot create parking reservations for another user.",
        )

    vehicle_key = (req.vehicle_type or "").strip().lower()
    canonical_vehicle = _VALID_VEHICLE_TYPES.get(vehicle_key)
    if not canonical_vehicle:
        raise HTTPException(
            status_code=400,
            detail="Invalid vehicle_type. Must be Car, Bike, or EV.",
        )

    if req.price is not None and (not math.isfinite(req.price) or req.price <= 0):
        raise HTTPException(status_code=400, detail="Parking price must be greater than 0.")

    if req.turf_id is not None:
        turf_res = await db.execute(select(Turf).filter(Turf.id == req.turf_id))
        if not turf_res.scalar_one_or_none():
            raise HTTPException(status_code=404, detail="Turf not found.")

    async with _parking_tx_guard(db):
        await _acquire_db_parking_lock(db)
        used_slots = await _count_reserved_slots(db)
        if used_slots >= _TOTAL_PARKING_SLOTS:
            raise HTTPException(status_code=400, detail="No parking slots currently available.")

        res = ParkingReservation(
            user_id=db_user.id,
            turf_id=req.turf_id,
            vehicle_type=canonical_vehicle,
            price=_DEFAULT_PARKING_PRICE,
            status="reserved",
        )
        db.add(res)
        await db.commit()
        await db.refresh(res)
        available_slots = max(0, _TOTAL_PARKING_SLOTS - (await _count_reserved_slots(db)))

    await ws_manager.broadcast("parking", {
        "type": "parking_updated",
        "available_slots": available_slots,
        "total_slots": _TOTAL_PARKING_SLOTS,
        "vehicle_type": canonical_vehicle,
        "price": _DEFAULT_PARKING_PRICE,
        "message": f"New {canonical_vehicle} parking reserved",
    })

    return {
        "message": "Parking slot reserved successfully!",
        "reservation": res,
        "available_slots": available_slots,
        "total_slots": _TOTAL_PARKING_SLOTS,
    }


@router.post("/release")
async def release_parking(
    reservation_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Release an active parking reservation belonging to the authenticated user (or any reservation for admin)."""
    db_user = await require_db_user(db, current_user)

    async with _parking_tx_guard(db):
        await _acquire_db_parking_lock(db)
        if reservation_id is not None:
            target_res = await db.execute(
                select(ParkingReservation).filter(ParkingReservation.id == reservation_id)
            )
            target = target_res.scalar_one_or_none()
            if not target:
                raise HTTPException(status_code=404, detail="Parking reservation not found.")
            if target.user_id != db_user.id and db_user.role != "admin":
                raise HTTPException(
                    status_code=403,
                    detail="Forbidden: You can only release your own parking reservations.",
                )
        else:
            own_res = await db.execute(
                select(ParkingReservation)
                .filter(ParkingReservation.user_id == db_user.id)
                .order_by(ParkingReservation.id.desc())
                .limit(1)
            )
            target = own_res.scalar_one_or_none()
            if not target and db_user.role == "admin":
                any_res = await db.execute(
                    select(ParkingReservation).order_by(ParkingReservation.id.desc()).limit(1)
                )
                target = any_res.scalar_one_or_none()
            if not target:
                raise HTTPException(
                    status_code=404,
                    detail="No active parking reservation found for your account.",
                )

        await db.delete(target)
        await db.commit()
        available_slots = max(0, _TOTAL_PARKING_SLOTS - (await _count_reserved_slots(db)))

    await ws_manager.broadcast("parking", {
        "type": "parking_updated",
        "available_slots": available_slots,
        "total_slots": _TOTAL_PARKING_SLOTS,
        "message": "Parking slot released",
    })

    return {
        "message": "Parking slot released",
        "available_slots": available_slots,
        "total_slots": _TOTAL_PARKING_SLOTS,
    }


