import math
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.core.security import get_current_user, require_db_user, require_owner_or_admin
from app.db.models import Coach
from app.db.session import get_db

router = APIRouter()


class CoachCreate(BaseModel):
    full_name: str
    role: str
    rating: float = 4.8
    price_per_session: float
    image_url: Optional[str] = None


@router.get("/")
async def get_coaches(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Coach))
    coaches = result.scalars().all()
    if not coaches:
        default_coaches = [
            Coach(full_name="Rahul Sharma", role="Football Coach", rating=4.8, price_per_session=1500.0, image_url="https://images.unsplash.com/photo-1507003211169-0a1dd7228f2d?w=100"),
            Coach(full_name="David Martinez", role="AFC Certified Coach", rating=4.7, price_per_session=1350.0, image_url="https://images.unsplash.com/photo-1500648767791-00dcc994a43e?w=100"),
            Coach(full_name="Vikram Singh", role="Cricket Tactics", rating=4.9, price_per_session=1200.0, image_url="https://images.unsplash.com/photo-1492562080023-ab3db95bfbce?w=100"),
            Coach(full_name="Ananya Roy", role="Badminton & Racquet", rating=4.8, price_per_session=1100.0, image_url="https://images.unsplash.com/photo-1534528741775-53994a69daeb?w=100"),
            Coach(full_name="Marcus Vance", role="Fitness & Conditioning", rating=4.6, price_per_session=900.0, image_url="https://images.unsplash.com/photo-1570295999919-56ceb5ecca61?w=100"),
        ]
        for c in default_coaches:
            db.add(c)
        await db.commit()
        result = await db.execute(select(Coach))
        coaches = result.scalars().all()
    return coaches


@router.post("/")
async def create_coach(
    coach_in: CoachCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Create a coach listing (approved turf owners and administrators only)."""
    require_owner_or_admin(await require_db_user(db, current_user))

    full_name = (coach_in.full_name or "").strip()
    role = (coach_in.role or "").strip()
    if not full_name or not role:
        raise HTTPException(status_code=400, detail="Coach full_name and role are required.")
    if not math.isfinite(coach_in.rating) or coach_in.rating < 0.0 or coach_in.rating > 5.0:
        raise HTTPException(status_code=400, detail="rating must be between 0.0 and 5.0.")
    if not math.isfinite(coach_in.price_per_session) or coach_in.price_per_session <= 0:
        raise HTTPException(status_code=400, detail="price_per_session must be greater than 0.")

    coach = Coach(
        full_name=full_name,
        role=role,
        rating=coach_in.rating,
        price_per_session=coach_in.price_per_session,
        image_url=coach_in.image_url.strip() if coach_in.image_url else None,
    )
    db.add(coach)
    await db.commit()
    await db.refresh(coach)
    return coach

