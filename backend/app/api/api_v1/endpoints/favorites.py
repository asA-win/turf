from fastapi import APIRouter, Depends, HTTPException, status, Response
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import joinedload
from typing import List, Optional

from app.db.session import get_db
from app.db.models import Favorite, Turf
from app.schemas.schemas import Favorite as FavoriteSchema, FavoriteCreate
from app.core.security import get_current_user, require_db_user, sqlite_tx_guard

router = APIRouter()


@router.get("/", response_model=List[FavoriteSchema])
async def read_my_favorites(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = await require_db_user(db, current_user)

    result = await db.execute(
        select(Favorite)
        .join(Turf, Favorite.turf_id == Turf.id)
        .options(joinedload(Favorite.turf))
        .filter(Favorite.user_id == user.id, Turf.status == "approved")
    )
    return result.scalars().all()


@router.post("/", response_model=Optional[FavoriteSchema])
async def toggle_favorite(
    favorite_in: FavoriteCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = await require_db_user(db, current_user)
    if favorite_in.turf_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid turf_id.")

    turf_res = await db.execute(select(Turf).filter(Turf.id == favorite_in.turf_id))
    turf = turf_res.scalar_one_or_none()
    if not turf:
        raise HTTPException(status_code=404, detail="Turf not found.")
    if turf.status != "approved":
        raise HTTPException(status_code=400, detail="Only approved venues can be favorited.")

    async with sqlite_tx_guard(db, f"favorites_{user.id}"):
        exist_result = await db.execute(
            select(Favorite).filter(
                Favorite.user_id == user.id,
                Favorite.turf_id == favorite_in.turf_id,
            )
        )
        existing = exist_result.scalar_one_or_none()

        if existing:
            await db.delete(existing)
            await db.commit()
            return Response(status_code=status.HTTP_204_NO_CONTENT)

        new_fav = Favorite(user_id=user.id, turf_id=favorite_in.turf_id)
        db.add(new_fav)
        await db.commit()

        final_result = await db.execute(
            select(Favorite)
            .options(joinedload(Favorite.turf))
            .filter(Favorite.id == new_fav.id)
        )
        return final_result.scalar_one()
