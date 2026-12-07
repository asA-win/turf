from fastapi import APIRouter, Depends, HTTPException, status as http_status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import func
from typing import List, Optional

from app.db.session import get_db
from app.db.models import Turf, User as UserModel, Booking, Slot, Review
from app.schemas.schemas import Turf as TurfSchema, TurfCreate

from app.core.security import (
    get_current_user,
    get_optional_current_user,
    resolve_user_from_claims,
)
from app.core.websocket_manager import ws_manager

router = APIRouter()

_ALLOWED_TURF_STATUSES = {"pending", "approved", "rejected", "suspended"}


async def get_db_user_from_token(current_user: dict, db: AsyncSession) -> Optional[UserModel]:
    return await resolve_user_from_claims(db, current_user)


def _require_owner_or_admin(user: Optional[UserModel]) -> UserModel:
    if not user:
        raise HTTPException(
            status_code=http_status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user account not found.",
        )
    if user.role not in ("admin", "owner"):
        raise HTTPException(
            status_code=http_status.HTTP_403_FORBIDDEN,
            detail="Access denied: Only Turf Owners and Admins can manage venues.",
        )
    if user.role == "owner" and (user.owner_status or "").lower() != "approved":
        raise HTTPException(
            status_code=http_status.HTTP_403_FORBIDDEN,
            detail="Operational access restricted: Account is pending admin approval or suspended.",
        )
    return user


def _serialize_turf_for_viewer(
    turf: Turf,
    rating_info: dict,
    *,
    include_private: bool,
) -> TurfSchema:
    schema = TurfSchema.model_validate(turf)
    updates: dict = {
        "average_rating": rating_info["average_rating"],
        "total_reviews": rating_info["total_reviews"],
    }
    if not include_private:
        updates.update(
            {
                "owner_id": None,
                "rejection_reason": None,
                "document_url": None,
                "contact_phone": None,
            }
        )
    return schema.model_copy(update=updates)

async def get_turf_rating_info(db: AsyncSession, turf_id: int):
    # Calculate average rating and total reviews
    result = await db.execute(
        select(
            func.avg(Review.rating).label("average"),
            func.count(Review.id).label("count")
        ).filter(Review.turf_id == turf_id)
    )
    rating_data = result.one()
    return {
        "average_rating": float(rating_data.average) if rating_data.average else 0.0,
        "total_reviews": int(rating_data.count) if rating_data.count else 0
    }

@router.get("/stats")
async def read_turf_stats(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user)
):
    user = _require_owner_or_admin(await get_db_user_from_token(current_user, db))

    # Get owned turfs (or all turfs for admin)
    turf_query = select(Turf) if user.role == "admin" else select(Turf).filter(Turf.owner_id == user.id)
    turfs_result = await db.execute(turf_query)
    turfs = turfs_result.scalars().all()
    turf_ids = [t.id for t in turfs]

    if not turf_ids:
        return {"total_revenue": 0, "total_bookings": 0, "active_turfs": 0}

    # Get non-cancelled, non-declined bookings
    bookings_result = await db.execute(
        select(Booking).filter(
            Booking.turf_id.in_(turf_ids),
            func.lower(Booking.status).notin_(("cancelled", "declined")),
        )
    )
    bookings = bookings_result.scalars().all()
    
    total_revenue = sum(b.total_price for b in bookings)
    total_bookings = len(bookings)
    active_turfs = sum(1 for t in turfs if (t.status or "").lower() == "approved")

    return {
        "total_revenue": total_revenue,
        "total_bookings": total_bookings,
        "active_turfs": active_turfs,
    }

@router.get("/", response_model=List[TurfSchema])
async def read_turfs(
    skip: int = 0,
    limit: int = 100,
    owner_id: Optional[int] = None,
    search: Optional[str] = None,
    sport_type: Optional[str] = None,
    status: Optional[str] = None,
    date: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: Optional[dict] = Depends(get_optional_current_user),
):
    viewer: Optional[UserModel] = None
    if current_user is not None:
        viewer = await resolve_user_from_claims(db, current_user)

    is_admin = viewer is not None and viewer.role == "admin"
    is_approved_owner = (
        viewer is not None
        and viewer.role == "owner"
        and (viewer.owner_status or "").lower() == "approved"
    )
    is_approved_owner_self = (
        is_approved_owner and owner_id is not None and owner_id == viewer.id
    )

    requested_status = status.strip().lower() if status is not None else None
    query = select(Turf)

    if is_admin:
        if requested_status and requested_status != "all":
            query = query.filter(func.lower(Turf.status) == requested_status)
        if owner_id is not None:
            query = query.filter(Turf.owner_id == owner_id)
    elif is_approved_owner_self:
        query = query.filter(Turf.owner_id == viewer.id)
        if requested_status and requested_status != "all":
            query = query.filter(func.lower(Turf.status) == requested_status)
    else:
        if requested_status is not None and requested_status != "approved":
            raise HTTPException(
                status_code=http_status.HTTP_403_FORBIDDEN,
                detail="Only administrators or the owning approved turf partner can query non-approved venues.",
            )
        query = query.outerjoin(UserModel, Turf.owner_id == UserModel.id).filter(
            func.lower(Turf.status) == "approved",
            (Turf.owner_id.is_(None)) | (func.lower(UserModel.owner_status) == "approved"),
        )
        if owner_id is not None:
            query = query.filter(Turf.owner_id == owner_id)

    if search:
        search_term = f"%{search.strip()}%"
        query = query.filter(
            (Turf.name.ilike(search_term))
            | (Turf.location.ilike(search_term))
            | (Turf.sport_types.ilike(search_term))
        )
    if sport_type and sport_type != "All Sports":
        query = query.filter(Turf.sport_types.ilike(f"%{sport_type}%"))

    result = await db.execute(query.offset(skip).limit(limit))
    turfs = result.scalars().all()

    serialized: List[TurfSchema] = []
    for turf in turfs:
        rating_info = await get_turf_rating_info(db, turf.id)
        include_private = is_admin or (
            is_approved_owner and viewer is not None and turf.owner_id == viewer.id
        )
        serialized.append(
            _serialize_turf_for_viewer(turf, rating_info, include_private=include_private)
        )

    return serialized

@router.post("/", response_model=TurfSchema)
async def create_turf(
    turf: TurfCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user)
):
    db_user = _require_owner_or_admin(await get_db_user_from_token(current_user, db))

    explicit_fields = turf.model_dump(exclude_unset=True)
    turf_data = turf.model_dump()

    if db_user.role != "admin":
        if "owner_id" in explicit_fields and explicit_fields["owner_id"] not in (None, db_user.id):
            raise HTTPException(
                status_code=http_status.HTTP_403_FORBIDDEN,
                detail="Only administrators can assign venue ownership to another user.",
            )
        if "status" in explicit_fields and str(explicit_fields["status"] or "").strip().lower() != "pending":
            raise HTTPException(
                status_code=http_status.HTTP_403_FORBIDDEN,
                detail="Only administrators can set venue approval status.",
            )
        turf_data["owner_id"] = db_user.id
        turf_data["status"] = "pending"
        turf_data["rejection_reason"] = None
    else:
        target_owner_id = turf_data.get("owner_id") or db_user.id
        owner_res = await db.execute(select(UserModel).filter(UserModel.id == target_owner_id))
        if not owner_res.scalar_one_or_none():
            raise HTTPException(status_code=404, detail="Specified owner user not found.")
        turf_data["owner_id"] = target_owner_id
        requested_status = str(turf_data.get("status") or "pending").strip().lower()
        if requested_status not in _ALLOWED_TURF_STATUSES:
            raise HTTPException(status_code=400, detail="Invalid turf status.")
        turf_data["status"] = requested_status

    db_turf = Turf(**turf_data)
    db.add(db_turf)
    await db.commit()
    await db.refresh(db_turf)
    
    # Initialize with 0 ratings
    db_turf.average_rating = 0.0
    db_turf.total_reviews = 0

    await ws_manager.broadcast_booking_update(
        {
            "type": "turf_created",
            "turf_id": db_turf.id,
            "name": db_turf.name,
        },
        owner_id=db_turf.owner_id,
        turf_id=db_turf.id,
        public=(db_turf.status == "approved"),
    )

    return db_turf

@router.get("/my-turfs", response_model=List[TurfSchema])
async def read_my_turfs(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user)
):
    user = _require_owner_or_admin(await get_db_user_from_token(current_user, db))

    query = select(Turf).filter(Turf.owner_id == user.id)
    result = await db.execute(query)
    turfs = result.scalars().all()
    
    for turf in turfs:
        rating_info = await get_turf_rating_info(db, turf.id)
        turf.average_rating = rating_info["average_rating"]
        turf.total_reviews = rating_info["total_reviews"]
        
    return turfs

@router.get("/{turf_id}", response_model=TurfSchema)
async def read_turf(
    turf_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Optional[dict] = Depends(get_optional_current_user),
):
    viewer: Optional[UserModel] = None
    if current_user is not None:
        viewer = await resolve_user_from_claims(db, current_user)

    result = await db.execute(select(Turf).filter(Turf.id == turf_id))
    turf = result.scalar_one_or_none()
    if turf is None:
        raise HTTPException(status_code=404, detail="Turf not found")

    is_admin = viewer is not None and viewer.role == "admin"
    is_approved_owning_owner = (
        viewer is not None
        and viewer.role == "owner"
        and (viewer.owner_status or "").lower() == "approved"
        and turf.owner_id == viewer.id
    )
    is_approved_turf = (turf.status or "").lower() == "approved"
    owner_active = True
    if turf.owner_id is not None:
        owner_row = (
            await db.execute(select(UserModel.owner_status).filter(UserModel.id == turf.owner_id))
        ).scalar_one_or_none()
        owner_active = owner_row is not None and str(owner_row).strip().lower() == "approved"

    if (not is_approved_turf or not owner_active) and not (is_admin or is_approved_owning_owner):
        raise HTTPException(status_code=404, detail="Turf not found")

    rating_info = await get_turf_rating_info(db, turf.id)
    return _serialize_turf_for_viewer(
        turf,
        rating_info,
        include_private=(is_admin or is_approved_owning_owner),
    )

@router.put("/{turf_id}", response_model=TurfSchema)
async def update_turf(
    turf_id: int, 
    turf_in: TurfCreate, 
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user)
):
    user = _require_owner_or_admin(await get_db_user_from_token(current_user, db))

    result = await db.execute(select(Turf).filter(Turf.id == turf_id))
    db_turf = result.scalar_one_or_none()
    
    if db_turf is None:
        raise HTTPException(status_code=404, detail="Turf not found")
    
    # Check if user is owner or admin
    if user.role != "admin" and db_turf.owner_id != user.id:
        raise HTTPException(status_code=403, detail="Not authorized to update this turf")
    
    update_data = turf_in.model_dump(exclude_unset=True)
    if user.role != "admin":
        if "owner_id" in update_data and update_data["owner_id"] != db_turf.owner_id:
            raise HTTPException(
                status_code=http_status.HTTP_403_FORBIDDEN,
                detail="Only administrators can reassign venue ownership.",
            )
        if "status" in update_data and str(update_data["status"] or "").strip().lower() != (db_turf.status or "pending").lower():
            raise HTTPException(
                status_code=http_status.HTTP_403_FORBIDDEN,
                detail="Only administrators can change venue approval status.",
            )
        if "rejection_reason" in update_data and update_data["rejection_reason"] != db_turf.rejection_reason:
            raise HTTPException(
                status_code=http_status.HTTP_403_FORBIDDEN,
                detail="Only administrators can modify venue rejection reasons.",
            )
        update_data.pop("owner_id", None)
        update_data.pop("status", None)
        update_data.pop("rejection_reason", None)
    else:
        if "owner_id" in update_data and update_data["owner_id"] is not None:
            owner_res = await db.execute(select(UserModel).filter(UserModel.id == update_data["owner_id"]))
            if not owner_res.scalar_one_or_none():
                raise HTTPException(status_code=404, detail="Specified owner user not found.")
        if "status" in update_data and update_data["status"] is not None:
            req_status = str(update_data["status"]).strip().lower()
            if req_status not in _ALLOWED_TURF_STATUSES:
                raise HTTPException(status_code=400, detail="Invalid turf status.")
            update_data["status"] = req_status

    for key, value in update_data.items():
        setattr(db_turf, key, value)
    
    db.add(db_turf)
    await db.commit()
    await db.refresh(db_turf)
    
    rating_info = await get_turf_rating_info(db, db_turf.id)
    db_turf.average_rating = rating_info["average_rating"]
    db_turf.total_reviews = rating_info["total_reviews"]

    await ws_manager.broadcast_booking_update(
        {
            "type": "turf_updated",
            "turf_id": db_turf.id,
            "name": db_turf.name,
            "price_per_hour": db_turf.price_per_hour,
        },
        owner_id=db_turf.owner_id,
        turf_id=db_turf.id,
        public=(db_turf.status == "approved"),
    )

    return db_turf

@router.delete("/{turf_id}")
async def delete_turf(
    turf_id: int, 
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user)
):
    user = _require_owner_or_admin(await get_db_user_from_token(current_user, db))

    result = await db.execute(select(Turf).filter(Turf.id == turf_id))
    db_turf = result.scalar_one_or_none()
    
    if db_turf is None:
        raise HTTPException(status_code=404, detail="Turf not found")
    
    # Check if user is owner or admin
    if user.role != "admin" and db_turf.owner_id != user.id:
        raise HTTPException(status_code=403, detail="Not authorized to delete this turf")

    deleted_owner_id = db_turf.owner_id
    was_approved = db_turf.status == "approved"
    await db.delete(db_turf)
    await db.commit()

    await ws_manager.broadcast_booking_update(
        {
            "type": "turf_deleted",
            "turf_id": turf_id,
        },
        owner_id=deleted_owner_id,
        turf_id=turf_id,
        public=was_approved,
    )
    return {"message": "Turf deleted successfully"}
