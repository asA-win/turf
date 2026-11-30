from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.core.security import (
    get_current_user,
    get_optional_current_user,
    require_db_user,
    resolve_user_from_claims,
)
from app.core.websocket_manager import ws_manager
from app.db.models import Review, Turf
from app.db.session import get_db
from app.schemas.schemas import Review as ReviewSchema, ReviewCreate

router = APIRouter()


def _sanitize_review_for_viewer(review: Review) -> ReviewSchema:
    schema = ReviewSchema.model_validate(review)
    public_user = schema.user.model_copy(
        update={
            "email": None,
            "phone": None,
            "firebase_uid": None,
        }
    )
    return schema.model_copy(update={"user": public_user})


@router.get("/{turf_id}", response_model=List[ReviewSchema])
async def read_turf_reviews(
    turf_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Optional[dict] = Depends(get_optional_current_user),
):
    if turf_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid turf_id.")

    turf_res = await db.execute(select(Turf).filter(Turf.id == turf_id))
    turf = turf_res.scalar_one_or_none()
    if not turf:
        raise HTTPException(status_code=404, detail="Turf not found.")

    if turf.status != "approved":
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

    result = await db.execute(
        select(Review)
        .filter(Review.turf_id == turf_id)
        .options(selectinload(Review.user))
        .order_by(Review.created_at.desc())
    )
    return [_sanitize_review_for_viewer(r) for r in result.scalars().all()]


@router.post("/", response_model=ReviewSchema)
async def create_review(
    review_in: ReviewCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = await require_db_user(db, current_user)

    if review_in.turf_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid turf_id.")
    if review_in.rating < 1 or review_in.rating > 5:
        raise HTTPException(status_code=400, detail="Rating must be between 1 and 5.")

    clean_comment = review_in.comment.strip() if review_in.comment is not None else None
    if clean_comment is not None and len(clean_comment) > 1000:
        raise HTTPException(status_code=400, detail="Review comment cannot exceed 1000 characters.")

    turf_res = await db.execute(select(Turf).filter(Turf.id == review_in.turf_id))
    turf = turf_res.scalar_one_or_none()
    if not turf:
        raise HTTPException(status_code=404, detail="Turf not found.")
    if turf.status != "approved":
        raise HTTPException(status_code=400, detail="Only approved venues can be reviewed.")

    new_review = Review(
        user_id=user.id,
        turf_id=review_in.turf_id,
        rating=review_in.rating,
        comment=clean_comment,
    )
    db.add(new_review)
    await db.commit()
    await db.refresh(new_review)

    result = await db.execute(
        select(Review)
        .filter(Review.id == new_review.id)
        .options(selectinload(Review.user))
    )
    loaded_review = result.scalar_one()

    display_name = (user.full_name or "").strip() or f"Player {user.id}"
    await ws_manager.broadcast(f"reviews_{review_in.turf_id}", {
        "type": "new_review",
        "id": loaded_review.id,
        "turf_id": loaded_review.turf_id,
        "rating": loaded_review.rating,
        "comment": loaded_review.comment,
        "user_name": display_name,
    })

    return _sanitize_review_for_viewer(loaded_review)
