import math
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.core.security import get_current_user, require_db_user, require_owner_or_admin
from app.db.models import Offer, Turf
from app.db.session import get_db
from app.schemas.schemas import Offer as OfferSchema, OfferCreate

router = APIRouter()

_ALLOWED_DISCOUNT_TYPES = {"flat", "percentage"}


@router.get("/", response_model=List[OfferSchema])
async def read_offers(
    turf_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
):
    query = select(Offer)
    if turf_id:
        # Get offers specific to this turf OR global offers (turf_id is null)
        query = query.filter((Offer.turf_id == turf_id) | (Offer.turf_id == None))

    result = await db.execute(query)
    return result.scalars().all()


@router.post("/", response_model=OfferSchema)
async def create_offer(
    offer: OfferCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Create an offer (admins for global/any turf; approved owners only for their own turfs)."""
    db_user = require_owner_or_admin(await require_db_user(db, current_user))

    title = (offer.title or "").strip()
    description = (offer.description or "").strip()
    if not title or not description:
        raise HTTPException(status_code=400, detail="Offer title and description are required.")

    discount_type = (offer.discount_type or "").strip().lower()
    if discount_type == "percent":
        discount_type = "percentage"
    if discount_type not in _ALLOWED_DISCOUNT_TYPES:
        raise HTTPException(status_code=400, detail="Invalid discount_type. Must be 'flat' or 'percentage'.")

    if not math.isfinite(offer.discount_value) or offer.discount_value <= 0:
        raise HTTPException(status_code=400, detail="discount_value must be greater than 0.")
    if discount_type == "percentage" and offer.discount_value > 100:
        raise HTTPException(status_code=400, detail="Percentage discount cannot exceed 100.")
    if not math.isfinite(offer.min_booking_amount) or offer.min_booking_amount < 0:
        raise HTTPException(status_code=400, detail="min_booking_amount cannot be negative.")

    if offer.turf_id is None:
        if db_user.role != "admin":
            raise HTTPException(
                status_code=403,
                detail="Only administrators can create global platform offers.",
            )
    else:
        turf_res = await db.execute(select(Turf).filter(Turf.id == offer.turf_id))
        turf = turf_res.scalar_one_or_none()
        if not turf:
            raise HTTPException(status_code=404, detail="Turf not found.")
        if db_user.role != "admin" and turf.owner_id != db_user.id:
            raise HTTPException(
                status_code=403,
                detail="Forbidden: You can only create offers for your own venues.",
            )

    db_offer = Offer(
        turf_id=offer.turf_id,
        title=title,
        description=description,
        discount_value=offer.discount_value,
        discount_type=discount_type,
        min_booking_amount=offer.min_booking_amount,
    )
    db.add(db_offer)
    await db.commit()
    await db.refresh(db_offer)
    return db_offer
