import math
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.core.security import get_current_user, require_db_user, require_owner_or_admin
from app.db.models import RentalItem
from app.db.session import get_db

router = APIRouter()


class RentalItemCreate(BaseModel):
    name: str
    price_per_day: float
    category: str = "Football"
    image_url: Optional[str] = None


@router.get("/")
async def get_rental_items(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(RentalItem))
    items = result.scalars().all()
    if not items:
        default_items = [
            RentalItem(name="Match Football", price_per_day=100.0, category="Football"),
            RentalItem(name="Goalkeeper Gloves", price_per_day=150.0, category="Football"),
            RentalItem(name="Football Boots (Size 8-10)", price_per_day=200.0, category="Football"),
            RentalItem(name="Training Bibs (Set of 10)", price_per_day=80.0, category="Football"),
            RentalItem(name="English Willow Cricket Bat", price_per_day=250.0, category="Cricket"),
            RentalItem(name="Cricket Batting Gloves & Pads", price_per_day=180.0, category="Cricket"),
            RentalItem(name="Badminton Pro Racket & Shuttles", price_per_day=120.0, category="Badminton"),
        ]
        for item in default_items:
            db.add(item)
        await db.commit()
        result = await db.execute(select(RentalItem))
        items = result.scalars().all()
    return items


@router.post("/")
async def create_rental_item(
    item_in: RentalItemCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Create a rental catalog item (approved turf owners and administrators only)."""
    require_owner_or_admin(await require_db_user(db, current_user))

    name = (item_in.name or "").strip()
    category = (item_in.category or "").strip()
    if not name or not category:
        raise HTTPException(status_code=400, detail="Rental item name and category are required.")
    if not math.isfinite(item_in.price_per_day) or item_in.price_per_day <= 0:
        raise HTTPException(status_code=400, detail="price_per_day must be greater than 0.")

    item = RentalItem(
        name=name,
        price_per_day=item_in.price_per_day,
        category=category,
        image_url=item_in.image_url.strip() if item_in.image_url else None,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return item

