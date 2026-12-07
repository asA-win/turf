from datetime import datetime
import json
import logging
import math
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import desc
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.core.security import (
    get_current_user,
    get_optional_current_user,
    is_sqlite_session,
    require_db_user,
    resolve_user_from_claims,
    sqlite_tx_guard,
)
from app.core.websocket_manager import ws_manager
from app.db.models import Tournament, TournamentMatch, TournamentRegistration, User
from app.db.session import get_db
from app.schemas.schemas import (
    Tournament as TournamentSchema,
    TournamentCreate,
    TournamentDetail as TournamentDetailSchema,
    TournamentFixturesGenerate,
    TournamentMatchOut,
    TournamentMatchScoreUpdate,
    TournamentRegistrationCreate,
    TournamentRegistrationOut,
    TournamentRegistrationStatusUpdate,
    TournamentStatsResponse,
    TournamentUpdate,
)

logger = logging.getLogger(__name__)

router = APIRouter()

_ALLOWED_TOURNAMENT_CREATE_STATUSES = {"Draft", "Open Entry", "Upcoming"}
_ALLOWED_TOURNAMENT_STATUSES = {
    "Draft",
    "Open Entry",
    "Upcoming",
    "Ongoing (Live)",
    "Completed",
    "Cancelled",
}
_ALLOWED_REG_STATUSES = {"Pending", "Approved", "Rejected", "Cancelled"}
_ALLOWED_FIXTURE_MATCH_STATUSES = {"scheduled", "live", "completed", "cancelled"}


def _can_view_registration_contact(
    reg: TournamentRegistration,
    tournament: Tournament,
    viewer: Optional[User],
) -> bool:
    if not viewer:
        return False
    return (
        viewer.role == "admin"
        or tournament.creator_id == viewer.id
        or reg.user_id == viewer.id
    )


def _serialize_registration_for_viewer(
    reg: TournamentRegistration,
    *,
    tournament: Tournament,
    viewer: Optional[User],
) -> TournamentRegistrationOut:
    schema_obj = TournamentRegistrationOut.model_validate(reg)
    if _can_view_registration_contact(reg, tournament, viewer):
        return schema_obj
    return schema_obj.model_copy(
        update={
            "contact_phone": None,
            "contact_email": None,
            "emergency_contact": None,
        }
    )


def _serialize_tournament_detail_for_viewer(
    tournament: Tournament,
    *,
    viewer: Optional[User],
) -> TournamentDetailSchema:
    for m in tournament.matches:
        _hydrate_match_extra(m)
    detail = TournamentDetailSchema.model_validate(tournament)
    masked_regs = [
        _serialize_registration_for_viewer(reg, tournament=tournament, viewer=viewer)
        for reg in tournament.registrations
    ]
    return detail.model_copy(update={"registrations": masked_regs})

async def get_current_user_obj(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
) -> User:
    """Resolve and verify authenticated User database record without auto-creating ghost users."""
    return await require_db_user(db, current_user)


# =====================================================================
# 1. TOURNAMENT LISTING & CREATION
# =====================================================================

@router.get("/", response_model=List[TournamentSchema])
async def get_tournaments(
    sport: Optional[str] = None,
    status_filter: Optional[str] = Query(None, alias="status"),
    search: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    """
    Get all published tournaments from actual database.
    Does NOT inject any hardcoded fake demo tournaments.
    """
    query = select(Tournament).order_by(desc(Tournament.created_at))

    if sport and sport.lower() != "all":
        query = query.filter(Tournament.sport.ilike(f"%{sport.strip()}%"))

    if status_filter and status_filter.lower() != "all":
        query = query.filter(Tournament.status.ilike(f"%{status_filter.strip()}%"))

    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.filter(
            (Tournament.title.ilike(term)) |
            (Tournament.venue.ilike(term)) |
            (Tournament.area.ilike(term)) |
            (Tournament.city.ilike(term))
        )

    result = await db.execute(query)
    tournaments = result.scalars().all()
    return tournaments


@router.get("/my", response_model=List[TournamentSchema])
async def get_my_tournaments(
    created_only: bool = Query(False),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user_obj),
):
    """
    Get all tournaments created by or registered/booked by the authenticated user.
    Includes both organizer tournaments and player team registrations.
    """
    if created_only:
        result = await db.execute(
            select(Tournament)
            .filter(Tournament.creator_id == user.id)
            .order_by(desc(Tournament.created_at))
        )
    else:
        reg_subquery = select(TournamentRegistration.tournament_id).filter(TournamentRegistration.user_id == user.id)
        result = await db.execute(
            select(Tournament)
            .filter(
                (Tournament.creator_id == user.id) |
                (Tournament.id.in_(reg_subquery))
            )
            .order_by(desc(Tournament.created_at))
        )
    my_tournaments = result.scalars().all()
    return my_tournaments


@router.post("/", response_model=TournamentDetailSchema)
async def create_tournament(
    req: TournamentCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user_obj),
):
    """
    Create a new tournament.
    Automatically assigns and permanently binds authenticated user's ID as creator_id.
    """
    clean_title = (req.title or "").strip()
    if not clean_title:
        raise HTTPException(status_code=400, detail="Tournament title is required.")
    if not math.isfinite(req.prize_pool) or req.prize_pool < 0:
        raise HTTPException(status_code=400, detail="prize_pool cannot be negative.")
    if not math.isfinite(req.entry_fee) or req.entry_fee < 0:
        raise HTTPException(status_code=400, detail="entry_fee cannot be negative.")
    if req.total_teams < 2 or req.total_teams > 256:
        raise HTTPException(status_code=400, detail="total_teams must be between 2 and 256.")
    clean_status = (req.status or "Open Entry").strip()
    if clean_status not in _ALLOWED_TOURNAMENT_CREATE_STATUSES:
        raise HTTPException(
            status_code=400,
            detail="Initial tournament status must be Draft, Open Entry, or Upcoming.",
        )

    data = req.model_dump()
    data["title"] = clean_title
    data["status"] = clean_status
    start_date = data.pop("start_date", None) or datetime.utcnow()
    end_date = data.get("end_date")
    if end_date is not None and end_date < start_date:
        raise HTTPException(status_code=400, detail="end_date cannot precede start_date.")
    organizer = (data.pop("organizer_name", None) or "").strip() or user.full_name or "Tournament Organizer"
    
    t = Tournament(
        **data,
        start_date=start_date,
        creator_id=user.id,
        organizer_name=organizer,
        registered_teams_count=0,
        fixtures_generated=False,
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
    )
    db.add(t)
    await db.commit()
    await db.refresh(t)

    # Fetch with relations
    res = await db.execute(
        select(Tournament)
        .options(selectinload(Tournament.registrations), selectinload(Tournament.matches))
        .filter(Tournament.id == t.id)
    )
    tournament_full = res.scalar_one()

    # Real-time WebSocket Broadcast
    await ws_manager.broadcast("tournaments", {
        "type": "tournament_created",
        "tournament": {
            "id": t.id,
            "title": t.title,
            "sport": t.sport,
            "format": t.format,
            "prize_pool": t.prize_pool,
            "entry_fee": t.entry_fee,
            "total_teams": t.total_teams,
            "registered_teams_count": 0,
            "status": t.status,
            "venue": t.venue,
            "area": t.area,
            "city": t.city,
            "creator_id": t.creator_id,
            "created_at": t.created_at.isoformat(),
        }
    })

    return tournament_full


# =====================================================================
# 2. TOURNAMENT DETAILS, EDITING & DELETION (STRICT OWNERSHIP)
# =====================================================================

@router.get("/{tournament_id}", response_model=TournamentDetailSchema)
async def get_tournament_by_id(
    tournament_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Optional[dict] = Depends(get_optional_current_user),
):
    """Fetch complete tournament details, registered teams, and fixture matches with private registration contact redaction."""
    result = await db.execute(
        select(Tournament)
        .options(
            selectinload(Tournament.registrations),
            selectinload(Tournament.matches)
        )
        .filter(Tournament.id == tournament_id)
    )
    t = result.scalar_one_or_none()
    if not t:
        raise HTTPException(status_code=404, detail="Tournament not found")
    viewer = await resolve_user_from_claims(db, current_user) if current_user else None
    return _serialize_tournament_detail_for_viewer(t, viewer=viewer)


@router.put("/{tournament_id}", response_model=TournamentDetailSchema)
async def update_tournament(
    tournament_id: int,
    req: TournamentUpdate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user_obj),
):
    """
    Edit tournament details.
    CRITICAL OWNERSHIP RULE: Only the creator who created the tournament can modify it.
    """
    result = await db.execute(
        select(Tournament)
        .options(selectinload(Tournament.registrations), selectinload(Tournament.matches))
        .filter(Tournament.id == tournament_id)
    )
    t = result.scalar_one_or_none()
    if not t:
        raise HTTPException(status_code=404, detail="Tournament not found")

    # Authorize ownership
    if t.creator_id != user.id and user.role != "admin":
        logger.warning(f"Unauthorized update attempt: User {user.id} tried to edit tournament {t.id} owned by {t.creator_id}")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Only the tournament creator can edit this tournament."
        )

    # Apply validated updates
    update_data = req.model_dump(exclude_unset=True)
    if "title" in update_data and update_data["title"] is not None:
        clean_title = update_data["title"].strip()
        if not clean_title:
            raise HTTPException(status_code=400, detail="Tournament title cannot be blank.")
        update_data["title"] = clean_title
    if "status" in update_data and update_data["status"] is not None:
        if update_data["status"] not in _ALLOWED_TOURNAMENT_STATUSES:
            raise HTTPException(status_code=400, detail="Invalid tournament status.")
    if "prize_pool" in update_data and update_data["prize_pool"] is not None:
        if not math.isfinite(update_data["prize_pool"]) or update_data["prize_pool"] < 0:
            raise HTTPException(status_code=400, detail="prize_pool cannot be negative.")
    if "entry_fee" in update_data and update_data["entry_fee"] is not None:
        if not math.isfinite(update_data["entry_fee"]) or update_data["entry_fee"] < 0:
            raise HTTPException(status_code=400, detail="entry_fee cannot be negative.")
    if "total_teams" in update_data and update_data["total_teams"] is not None:
        active_count = len([r for r in t.registrations if r.status != "Cancelled"])
        if update_data["total_teams"] < max(2, active_count) or update_data["total_teams"] > 256:
            raise HTTPException(
                status_code=400,
                detail="total_teams must be between max(2, active registrations) and 256.",
            )

    for field, val in update_data.items():
        if val is not None:
            setattr(t, field, val)

    t.updated_at = datetime.utcnow()
    await db.commit()
    await db.refresh(t)

    # Real-time WebSocket Broadcast
    await ws_manager.broadcast("tournaments", {
        "type": "tournament_updated",
        "tournament_id": t.id,
        "title": t.title,
        "status": t.status,
        "prize_pool": t.prize_pool,
        "venue": t.venue,
        "dates": f"{t.start_date.isoformat() if t.start_date else ''}",
    })

    return _serialize_tournament_detail_for_viewer(t, viewer=user)


@router.delete("/{tournament_id}")
async def delete_or_cancel_tournament(
    tournament_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user_obj),
):
    """
    Cancel or delete a tournament.
    CRITICAL OWNERSHIP RULE: Only the original creator can delete or cancel the tournament.
    """
    result = await db.execute(
        select(Tournament)
        .options(selectinload(Tournament.matches))
        .filter(Tournament.id == tournament_id)
    )
    t = result.scalar_one_or_none()
    if not t:
        raise HTTPException(status_code=404, detail="Tournament not found")

    # Authorize ownership
    if t.creator_id != user.id and user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Only the tournament creator can delete or cancel this tournament."
        )

    # Check status: if completed or active matches are running, mark cancelled instead of deleting records
    has_active_matches = any(m.status in ("live", "completed") for m in t.matches)
    if has_active_matches:
        t.status = "Cancelled"
        t.updated_at = datetime.utcnow()
        await db.commit()
        msg = "Tournament has recorded matches. Marked status as Cancelled."
    else:
        await db.delete(t)
        await db.commit()
        msg = "Tournament deleted successfully."

    # Real-time WebSocket Broadcast
    await ws_manager.broadcast("tournaments", {
        "type": "tournament_deleted",
        "tournament_id": tournament_id,
        "status": "Cancelled" if has_active_matches else "Deleted"
    })

    return {"success": True, "message": msg}


# =====================================================================
# 3. TEAM REGISTRATION & MANAGEMENT
# =====================================================================

class LegacyRegisterRequest(BaseModel):
    tournament_id: int
    team_name: str

@router.post("/register")
async def register_team_legacy(
    req: LegacyRegisterRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user_obj),
):
    """Backward-compatible registration endpoint delegating to secure registration flow."""
    return await register_team_for_tournament(
        tournament_id=req.tournament_id,
        req=TournamentRegistrationCreate(
            team_name=req.team_name,
            captain_name=user.full_name or "Captain",
            contact_phone=user.phone or "Not Provided",
            contact_email=user.email,
        ),
        db=db,
        user=user,
    )


@router.post("/{tournament_id}/register", response_model=TournamentRegistrationOut)
async def register_team_for_tournament(
    tournament_id: int,
    req: TournamentRegistrationCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user_obj),
):
    """
    Register a team for a tournament atomically.
    Enforces status, capacity limits, deadlines, and duplicate checks.
    """
    clean_team_name = (req.team_name or "").strip()
    clean_captain = (req.captain_name or "").strip()
    clean_phone = (req.contact_phone or "").strip()
    if not clean_team_name or not clean_captain or not clean_phone:
        raise HTTPException(
            status_code=400,
            detail="team_name, captain_name, and contact_phone are required.",
        )

    is_sqlite = is_sqlite_session(db)
    async with sqlite_tx_guard(db, "tournaments"):
        tourn_stmt = select(Tournament).filter(Tournament.id == tournament_id)
        if not is_sqlite:
            tourn_stmt = tourn_stmt.with_for_update()
        t = (await db.execute(tourn_stmt)).scalar_one_or_none()
        if not t:
            raise HTTPException(status_code=404, detail="Tournament not found")

        if t.status not in ("Open Entry", "Upcoming"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Registration is closed. Tournament is {t.status}.",
            )

        if t.registration_deadline and datetime.utcnow() > t.registration_deadline:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Registration deadline for this tournament has passed.",
            )

        regs = (
            await db.execute(
                select(TournamentRegistration).filter(
                    TournamentRegistration.tournament_id == tournament_id
                )
            )
        ).scalars().all()
        active_regs = [r for r in regs if r.status != "Cancelled"]
        if len(active_regs) >= t.total_teams:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This tournament has reached its maximum team capacity.",
            )

        user_duplicate = next((r for r in active_regs if r.user_id == user.id), None)
        if user_duplicate:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"You have already registered team '{user_duplicate.team_name}' for this tournament.",
            )

        team_name_duplicate = next(
            (r for r in active_regs if r.team_name.lower() == clean_team_name.lower()),
            None,
        )
        if team_name_duplicate:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"A team named '{clean_team_name}' is already registered in this tournament.",
            )

        if float(t.entry_fee or 0) > 0:
            raise HTTPException(
                status_code=status.HTTP_402_PAYMENT_REQUIRED,
                detail="This tournament requires a verified entry-fee payment. Use POST /api/v1/payments/tournaments/initiate.",
            )

        players_list = req.players or []
        players_count = max(len(players_list), 1)

        new_reg = TournamentRegistration(
            tournament_id=t.id,
            user_id=user.id,
            team_name=clean_team_name,
            team_tag=req.team_tag.strip().upper() if req.team_tag else None,
            captain_name=clean_captain,
            contact_phone=clean_phone,
            contact_email=req.contact_email.strip() if req.contact_email else user.email,
            emergency_contact=req.emergency_contact,
            jersey_color=req.jersey_color or "Neon Green",
            skill_level=req.skill_level or "Intermediate / Club",
            players_json=json.dumps(players_list),
            players_count=players_count,
            special_requests=req.special_requests,
            status="Approved",
            created_at=datetime.utcnow(),
        )
        db.add(new_reg)

        t.registered_teams_count = len(active_regs) + 1
        t.updated_at = datetime.utcnow()

        await db.commit()
        await db.refresh(new_reg)
        await db.refresh(t)

    await ws_manager.broadcast("tournaments", {
        "type": "tournament_registered",
        "tournament_id": t.id,
        "team_name": new_reg.team_name,
        "registered_teams_count": t.registered_teams_count,
        "total_teams": t.total_teams,
    })

    return new_reg


@router.get("/{tournament_id}/registrations", response_model=List[TournamentRegistrationOut])
async def get_tournament_registrations(
    tournament_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Optional[dict] = Depends(get_optional_current_user),
):
    """Get registered teams for a tournament, redacting captain/player contact info from unauthorized viewers."""
    tourn_res = await db.execute(select(Tournament).filter(Tournament.id == tournament_id))
    t = tourn_res.scalar_one_or_none()
    if not t:
        raise HTTPException(status_code=404, detail="Tournament not found")

    res = await db.execute(
        select(TournamentRegistration)
        .filter(TournamentRegistration.tournament_id == tournament_id)
        .order_by(TournamentRegistration.created_at)
    )
    regs = res.scalars().all()
    viewer = await resolve_user_from_claims(db, current_user) if current_user else None
    return [
        _serialize_registration_for_viewer(reg, tournament=t, viewer=viewer)
        for reg in regs
    ]


@router.put("/{tournament_id}/registrations/{registration_id}/status", response_model=TournamentRegistrationOut)
async def update_registration_status(
    tournament_id: int,
    registration_id: int,
    req: TournamentRegistrationStatusUpdate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user_obj),
):
    """
    Approve or reject a team registration.
    CRITICAL OWNERSHIP RULE: Only the tournament creator can approve or reject registrations.
    """
    clean_status = (req.status or "").strip()
    if clean_status not in _ALLOWED_REG_STATUSES:
        raise HTTPException(
            status_code=400,
            detail="Invalid registration status. Must be Pending, Approved, Rejected, or Cancelled.",
        )

    is_sqlite = is_sqlite_session(db)
    async with sqlite_tx_guard(db, "tournaments"):
        tourn_stmt = select(Tournament).filter(Tournament.id == tournament_id)
        if not is_sqlite:
            tourn_stmt = tourn_stmt.with_for_update()
        t = (await db.execute(tourn_stmt)).scalar_one_or_none()
        if not t:
            raise HTTPException(status_code=404, detail="Tournament not found")

        if t.creator_id != user.id and user.role != "admin":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Only the tournament creator can approve or reject registrations.",
            )

        reg = (
            await db.execute(
                select(TournamentRegistration).filter(
                    TournamentRegistration.id == registration_id,
                    TournamentRegistration.tournament_id == tournament_id,
                )
            )
        ).scalar_one_or_none()
        if not reg:
            raise HTTPException(status_code=404, detail="Registration not found")

        approved_regs = (
            await db.execute(
                select(TournamentRegistration).filter(
                    TournamentRegistration.tournament_id == tournament_id,
                    TournamentRegistration.status == "Approved",
                )
            )
        ).scalars().all()

        if clean_status == "Approved" and reg.status != "Approved":
            if len(approved_regs) >= t.total_teams:
                raise HTTPException(
                    status_code=400,
                    detail="Cannot approve registration: tournament has reached maximum team capacity.",
                )

        reg.status = clean_status

        all_approved = (
            await db.execute(
                select(TournamentRegistration).filter(
                    TournamentRegistration.tournament_id == tournament_id,
                    TournamentRegistration.status == "Approved",
                )
            )
        ).scalars().all()
        t.registered_teams_count = len(all_approved)
        t.updated_at = datetime.utcnow()

        await db.commit()
        await db.refresh(reg)

    await ws_manager.broadcast("tournaments", {
        "type": "tournament_registration_status_changed",
        "tournament_id": tournament_id,
        "registration_id": reg.id,
        "status": reg.status,
        "registered_teams_count": t.registered_teams_count,
    })

    return reg


@router.delete("/{tournament_id}/registrations/{registration_id}")
async def cancel_registration(
    tournament_id: int,
    registration_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user_obj),
):
    """
    Cancel a team's registration.
    Allowed by the team registrant OR the tournament creator.
    """
    is_sqlite = is_sqlite_session(db)
    async with sqlite_tx_guard(db, "tournaments"):
        tourn_stmt = select(Tournament).filter(Tournament.id == tournament_id)
        if not is_sqlite:
            tourn_stmt = tourn_stmt.with_for_update()
        t = (await db.execute(tourn_stmt)).scalar_one_or_none()
        if not t:
            raise HTTPException(status_code=404, detail="Tournament not found")

        reg = (
            await db.execute(
                select(TournamentRegistration).filter(
                    TournamentRegistration.id == registration_id,
                    TournamentRegistration.tournament_id == tournament_id,
                )
            )
        ).scalar_one_or_none()
        if not reg:
            raise HTTPException(status_code=404, detail="Registration not found")

        is_registrant = (reg.user_id == user.id)
        is_creator = (t.creator_id == user.id or user.role == "admin")
        if not (is_registrant or is_creator):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: You are not authorized to cancel this registration.",
            )

        if t.status in ("Ongoing (Live)", "Completed"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot cancel registration once the tournament is {t.status}.",
            )

        if reg.status == "Cancelled":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Registration is already cancelled.",
            )

        reg.status = "Cancelled"
        remaining_active = (
            await db.execute(
                select(TournamentRegistration).filter(
                    TournamentRegistration.tournament_id == tournament_id,
                    TournamentRegistration.status != "Cancelled",
                )
            )
        ).scalars().all()
        t.registered_teams_count = len(remaining_active)
        t.updated_at = datetime.utcnow()

        await db.commit()

    # Real-time WebSocket Broadcast
    await ws_manager.broadcast("tournaments", {
        "type": "tournament_registration_cancelled",
        "tournament_id": tournament_id,
        "registration_id": reg.id,
        "registered_teams_count": t.registered_teams_count,
    })

    return {"success": True, "message": f"Registration for '{reg.team_name}' has been cancelled."}


# =====================================================================
# 4. FIXTURE GENERATION & MATCH SCHEDULING (STRICT OWNERSHIP)
# =====================================================================

@router.post("/{tournament_id}/fixtures/generate", response_model=List[TournamentMatchOut])
async def generate_tournament_fixtures(
    tournament_id: int,
    req: TournamentFixturesGenerate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user_obj),
):
    """
    Generate actual tournament fixtures from approved registered teams.
    CRITICAL OWNERSHIP RULE: Only the tournament creator can generate or modify fixtures.
    """
    tourn_res = await db.execute(
        select(Tournament)
        .options(selectinload(Tournament.registrations), selectinload(Tournament.matches))
        .filter(Tournament.id == tournament_id)
    )
    t = tourn_res.scalar_one_or_none()
    if not t:
        raise HTTPException(status_code=404, detail="Tournament not found")

    # Authorize ownership
    if t.creator_id != user.id and user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Only the tournament creator can generate tournament fixtures."
        )

    # Check for active approved registered teams
    approved_teams = [r for r in t.registrations if r.status == "Approved"]
    if len(approved_teams) < 2:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"At least 2 approved teams are required to generate fixtures. Currently approved: {len(approved_teams)}."
        )

    # Check if any matches have already been completed; protect against accidental overwrite
    completed_matches = [m for m in t.matches if m.status == "completed"]
    if completed_matches:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot regenerate fixtures because matches have already been completed."
        )

    # Clear unplayed matches
    for old_m in list(t.matches):
        await db.delete(old_m)

    team_list = list(approved_teams)
    strategy = (req.strategy or "balanced").lower()

    if strategy == "random":
        import random
        random.shuffle(team_list)
    elif strategy == "seeded":
        team_list.sort(key=lambda x: x.created_at)

    pitches = ["Center Pitch A", "North Court Pitch B", "East Turf Pitch C"]
    time_slots = [
        "Day 1 • 05:00 PM",
        "Day 1 • 06:15 PM",
        "Day 1 • 07:30 PM",
        "Day 1 • 08:45 PM",
        "Day 2 • 05:30 PM",
        "Day 2 • 07:00 PM",
        "Day 3 • 06:30 PM",
    ]

    new_matches: List[TournamentMatch] = []
    match_number = 1

    # Round 1: Pair registered teams
    pairs_count = len(team_list) // 2

    if pairs_count == 1:
        # Exactly 2 teams: Single Grand Final match!
        t1 = team_list[0]
        t2 = team_list[1]
        m = TournamentMatch(
            tournament_id=t.id,
            match_number=1,
            round=1,
            stage="Grand Final Championship",
            stage_group="Final",
            team_a_registration_id=t1.id,
            team_b_registration_id=t2.id,
            team_a_name=t1.team_name,
            team_b_name=t2.team_name,
            team_a_score=0,
            team_b_score=0,
            status="scheduled",
            venue_pitch="Championship Center Pitch",
            scheduled_time=time_slots[0],
            notes="Grand Final Championship Match",
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        db.add(m)
        new_matches.append(m)

    elif pairs_count == 2:
        # 4 teams: Round 1 (Semi Finals), Round 2 (Grand Final)
        for i in range(2):
            t1 = team_list[i * 2]
            t2 = team_list[i * 2 + 1]
            m = TournamentMatch(
                tournament_id=t.id,
                match_number=match_number,
                round=1,
                stage=f"Semi Final {match_number}",
                stage_group="Semi Finals",
                team_a_registration_id=t1.id,
                team_b_registration_id=t2.id,
                team_a_name=t1.team_name,
                team_b_name=t2.team_name,
                team_a_score=0,
                team_b_score=0,
                status="scheduled",
                venue_pitch=pitches[i % len(pitches)],
                scheduled_time=time_slots[i % len(time_slots)],
                notes=f"Semi Final Match {match_number}",
                created_at=datetime.utcnow(),
                updated_at=datetime.utcnow(),
            )
            db.add(m)
            new_matches.append(m)
            match_number += 1

        # Grand Final
        final_m = TournamentMatch(
            tournament_id=t.id,
            match_number=match_number,
            round=2,
            stage="Grand Final Championship",
            stage_group="Final",
            team_a_registration_id=None,
            team_b_registration_id=None,
            team_a_name="Winner Match 1",
            team_b_name="Winner Match 2",
            team_a_score=0,
            team_b_score=0,
            status="scheduled",
            venue_pitch="Championship Center Pitch",
            scheduled_time="Day 2 • 07:30 PM",
            notes="Grand Final Championship Match",
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        db.add(final_m)
        new_matches.append(final_m)

    elif pairs_count <= 4:
        # Up to 8 teams: Quarter Finals (Round 1), Semi Finals (Round 2), Grand Final (Round 3)
        round1_matches = []
        for i in range(pairs_count):
            t1 = team_list[i * 2]
            t2 = team_list[i * 2 + 1]
            m = TournamentMatch(
                tournament_id=t.id,
                match_number=match_number,
                round=1,
                stage=f"Quarter Final {match_number}",
                stage_group="Quarter Finals",
                team_a_registration_id=t1.id,
                team_b_registration_id=t2.id,
                team_a_name=t1.team_name,
                team_b_name=t2.team_name,
                team_a_score=0,
                team_b_score=0,
                status="scheduled",
                venue_pitch=pitches[(match_number - 1) % len(pitches)],
                scheduled_time=time_slots[(match_number - 1) % len(time_slots)],
                notes="Quarter Final Match",
                created_at=datetime.utcnow(),
                updated_at=datetime.utcnow(),
            )
            db.add(m)
            new_matches.append(m)
            round1_matches.append(m)
            match_number += 1

        # Semi Finals
        sf1 = TournamentMatch(
            tournament_id=t.id,
            match_number=match_number,
            round=2,
            stage="Semi Final 1",
            stage_group="Semi Finals",
            team_a_registration_id=None,
            team_b_registration_id=None,
            team_a_name="Winner Match 1",
            team_b_name="Winner Match 2" if len(round1_matches) >= 2 else "TBD",
            team_a_score=0,
            team_b_score=0,
            status="scheduled",
            venue_pitch="Pitch A (Main Court)",
            scheduled_time="Day 2 • 06:00 PM",
            notes="Semi Final 1 Match",
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        db.add(sf1)
        new_matches.append(sf1)
        sf1_num = match_number
        match_number += 1

        sf2 = TournamentMatch(
            tournament_id=t.id,
            match_number=match_number,
            round=2,
            stage="Semi Final 2",
            stage_group="Semi Finals",
            team_a_registration_id=None,
            team_b_registration_id=None,
            team_a_name="Winner Match 3" if len(round1_matches) >= 3 else "TBD",
            team_b_name="Winner Match 4" if len(round1_matches) >= 4 else "TBD",
            team_a_score=0,
            team_b_score=0,
            status="scheduled",
            venue_pitch="Pitch B (North Arena)",
            scheduled_time="Day 2 • 07:15 PM",
            notes="Semi Final 2 Match",
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        db.add(sf2)
        new_matches.append(sf2)
        sf2_num = match_number
        match_number += 1

        # Grand Final
        final_m = TournamentMatch(
            tournament_id=t.id,
            match_number=match_number,
            round=3,
            stage="Grand Final Championship",
            stage_group="Final",
            team_a_registration_id=None,
            team_b_registration_id=None,
            team_a_name=f"Winner Match {sf1_num}",
            team_b_name=f"Winner Match {sf2_num}",
            team_a_score=0,
            team_b_score=0,
            status="scheduled",
            venue_pitch="Championship Center Pitch",
            scheduled_time="Day 3 • 07:30 PM",
            notes="Grand Final Championship Match",
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        db.add(final_m)
        new_matches.append(final_m)

    else:
        # Up to 16 teams (Round of 16 -> Quarters -> Semis -> Final)
        r1_count = min(pairs_count, 8)
        for i in range(r1_count):
            t1 = team_list[i * 2]
            t2 = team_list[i * 2 + 1]
            m = TournamentMatch(
                tournament_id=t.id,
                match_number=match_number,
                round=1,
                stage=f"Round of 16 • Match {match_number}",
                stage_group="Round of 16",
                team_a_registration_id=t1.id,
                team_b_registration_id=t2.id,
                team_a_name=t1.team_name,
                team_b_name=t2.team_name,
                team_a_score=0,
                team_b_score=0,
                status="scheduled",
                venue_pitch=pitches[(match_number - 1) % len(pitches)],
                scheduled_time=time_slots[(match_number - 1) % len(time_slots)],
                notes="Round of 16 Match",
                created_at=datetime.utcnow(),
                updated_at=datetime.utcnow(),
            )
            db.add(m)
            new_matches.append(m)
            match_number += 1

        # 4 Quarter Finals
        qf_start = match_number
        for q in range(4):
            qf = TournamentMatch(
                tournament_id=t.id,
                match_number=match_number,
                round=2,
                stage=f"Quarter Final {q + 1}",
                stage_group="Quarter Finals",
                team_a_name=f"Winner Match {q * 2 + 1}",
                team_b_name=f"Winner Match {q * 2 + 2}",
                status="scheduled",
                venue_pitch="Pitch A",
                scheduled_time=f"Day 2 • 0{5 + q}:00 PM",
                created_at=datetime.utcnow(),
                updated_at=datetime.utcnow(),
            )
            db.add(qf)
            new_matches.append(qf)
            match_number += 1

        # 2 Semi Finals
        sf_start = match_number
        sf1 = TournamentMatch(
            tournament_id=t.id,
            match_number=match_number,
            round=3,
            stage="Semi Final 1",
            stage_group="Semi Finals",
            team_a_name=f"Winner Match {qf_start}",
            team_b_name=f"Winner Match {qf_start + 1}",
            status="scheduled",
            venue_pitch="Pitch A",
            scheduled_time="Day 3 • 06:00 PM",
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        db.add(sf1)
        new_matches.append(sf1)
        match_number += 1

        sf2 = TournamentMatch(
            tournament_id=t.id,
            match_number=match_number,
            round=3,
            stage="Semi Final 2",
            stage_group="Semi Finals",
            team_a_name=f"Winner Match {qf_start + 2}",
            team_b_name=f"Winner Match {qf_start + 3}",
            status="scheduled",
            venue_pitch="Pitch B",
            scheduled_time="Day 3 • 07:15 PM",
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        db.add(sf2)
        new_matches.append(sf2)
        match_number += 1

        # Final
        final_m = TournamentMatch(
            tournament_id=t.id,
            match_number=match_number,
            round=4,
            stage="Grand Final Championship",
            stage_group="Final",
            team_a_name=f"Winner Match {sf_start}",
            team_b_name=f"Winner Match {sf_start + 1}",
            status="scheduled",
            venue_pitch="Championship Center Pitch",
            scheduled_time="Day 4 • 07:30 PM",
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        db.add(final_m)
        new_matches.append(final_m)

    t.fixtures_generated = True
    t.updated_at = datetime.utcnow()
    await db.commit()

    # Re-query newly created matches with IDs
    res = await db.execute(
        select(TournamentMatch)
        .filter(TournamentMatch.tournament_id == tournament_id)
        .order_by(TournamentMatch.round, TournamentMatch.match_number)
    )
    generated_matches = res.scalars().all()

    # Real-time WebSocket Broadcast
    await ws_manager.broadcast("tournaments", {
        "type": "tournament_fixtures_generated",
        "tournament_id": tournament_id,
        "total_matches": len(generated_matches),
    })

    return generated_matches


def _hydrate_match_extra(m: TournamentMatch):
    """Hydrate virtual fields mvp_player_name and events from m.notes if stored as JSON."""
    m.mvp_player_name = getattr(m, "mvp_player_name", None)
    m.events = getattr(m, "events", None)
    if m.notes:
        try:
            data = json.loads(m.notes)
            if isinstance(data, dict):
                if not m.mvp_player_name and "mvp" in data:
                    m.mvp_player_name = data["mvp"]
                if not m.events and "events" in data:
                    m.events = data["events"]
        except Exception:
            pass


def _calculate_tournament_stats_dict(t: Tournament) -> dict:
    sport = (t.sport or "Football").strip()
    sport_lower = sport.lower()

    if "cricket" in sport_lower:
        score_unit = "Runs"
    elif any(s in sport_lower for s in ["basketball", "volleyball"]):
        score_unit = "Points"
    elif any(s in sport_lower for s in ["badminton", "tennis"]):
        score_unit = "Points"
    else:
        score_unit = "Goals"

    approved_regs = [r for r in t.registrations if r.status in ("Approved", "approved")]
    total_teams = len(approved_regs) or t.registered_teams_count or 0

    # Extract all players
    total_players = 0
    team_rosters = {}  # team_name -> list of player dicts
    for r in approved_regs:
        players = []
        if r.players_json:
            try:
                parsed = json.loads(r.players_json)
                if isinstance(parsed, list):
                    players = parsed
            except Exception:
                players = []
        if not players:
            players = [{"name": r.captain_name or "Captain", "role": "Captain", "jersey": "1"}]
        team_rosters[r.team_name] = players
        total_players += len(players)

    matches = list(t.matches)
    for m in matches:
        _hydrate_match_extra(m)

    completed_matches = [m for m in matches if m.status == "completed" or m.winner_name is not None]
    total_scheduled = len(matches)
    matches_completed = len(completed_matches)
    matches_remaining = max(0, total_scheduled - matches_completed)

    total_score = sum(m.team_a_score + m.team_b_score for m in completed_matches)
    avg_score = round(total_score / matches_completed, 2) if matches_completed > 0 else 0.0

    # Win distribution
    decisive_wins = 0
    draws_or_ties = 0
    for m in completed_matches:
        if m.team_a_score == m.team_b_score and not m.winner_name:
            draws_or_ties += 1
        else:
            decisive_wins += 1

    decisive_pct = round((decisive_wins / matches_completed) * 100, 1) if matches_completed > 0 else 0.0

    general_stats = {
        "total_matches_scheduled": total_scheduled,
        "matches_played": matches_completed,
        "matches_completed": matches_completed,
        "matches_remaining": matches_remaining,
        "total_teams": total_teams,
        "total_players": total_players,
        "total_score": total_score,
        "average_score_per_match": avg_score,
        "score_unit": score_unit,
        "win_distribution": {
            "decisive_wins": decisive_wins,
            "draws_or_ties": draws_or_ties,
            "decisive_rate_percentage": decisive_pct,
        }
    }

    # Match highlights
    match_highlights = {}
    if completed_matches:
        # Highest scoring match
        highest_m = max(completed_matches, key=lambda m: m.team_a_score + m.team_b_score)
        tot_high = highest_m.team_a_score + highest_m.team_b_score
        match_highlights["highest_scoring_match"] = {
            "match_id": highest_m.id,
            "stage": highest_m.stage,
            "team_a": highest_m.team_a_name,
            "team_b": highest_m.team_b_name,
            "team_a_score": highest_m.team_a_score,
            "team_b_score": highest_m.team_b_score,
            "total_score": tot_high,
            "score_display": f"{highest_m.team_a_score} - {highest_m.team_b_score} ({tot_high} {score_unit})",
            "description": f"Highest scoring match in the tournament with {tot_high} total {score_unit.lower()}."
        }

        # Closest match
        closest_m = min(completed_matches, key=lambda m: abs(m.team_a_score - m.team_b_score))
        c_margin = abs(closest_m.team_a_score - closest_m.team_b_score)
        c_desc = f"Thrilling contest decided by {c_margin} {score_unit.lower()} margin" if c_margin > 0 else "Nail-biter match settled via penalties/tie-break"
        match_highlights["closest_match"] = {
            "match_id": closest_m.id,
            "stage": closest_m.stage,
            "team_a": closest_m.team_a_name,
            "team_b": closest_m.team_b_name,
            "team_a_score": closest_m.team_a_score,
            "team_b_score": closest_m.team_b_score,
            "margin": c_margin,
            "score_display": f"{closest_m.team_a_score} - {closest_m.team_b_score} (Margin: {c_margin})",
            "description": c_desc
        }

        # Most dominant victory
        dominant_m = max(completed_matches, key=lambda m: abs(m.team_a_score - m.team_b_score))
        d_margin = abs(dominant_m.team_a_score - dominant_m.team_b_score)
        if dominant_m.team_a_score > dominant_m.team_b_score:
            w_team, l_team = dominant_m.team_a_name, dominant_m.team_b_name
        else:
            w_team, l_team = dominant_m.team_b_name, dominant_m.team_a_name
        match_highlights["most_dominant_victory"] = {
            "match_id": dominant_m.id,
            "stage": dominant_m.stage,
            "team_a": dominant_m.team_a_name,
            "team_b": dominant_m.team_b_name,
            "winner": w_team,
            "loser": l_team,
            "team_a_score": dominant_m.team_a_score,
            "team_b_score": dominant_m.team_b_score,
            "margin": d_margin,
            "score_display": f"{dominant_m.team_a_score} - {dominant_m.team_b_score} (+{d_margin} {score_unit})",
            "description": f"{w_team} claimed the most commanding win with a +{d_margin} {score_unit.lower()} victory."
        }

    # Team Standings and Statistics
    team_stats_map = {}
    for r in approved_regs:
        team_stats_map[r.team_name] = {
            "team_name": r.team_name,
            "team_tag": r.team_tag or r.team_name[:3].upper(),
            "jersey_color": r.jersey_color or "Neon Green",
            "matches_played": 0,
            "wins": 0,
            "losses": 0,
            "draws": 0,
            "goals_for": 0,
            "goals_against": 0,
            "goal_difference": 0,
            "win_percentage": 0.0,
            "points": 0,
            "streak": 0,
            "clean_sheets": 0,
            "match_history": [],
        }

    for m in completed_matches:
        t1, t2 = m.team_a_name, m.team_b_name
        s1, s2 = m.team_a_score, m.team_b_score
        winner = m.winner_name

        for tname in (t1, t2):
            if tname not in team_stats_map:
                team_stats_map[tname] = {
                    "team_name": tname,
                    "team_tag": tname[:3].upper(),
                    "jersey_color": "Neon Green",
                    "matches_played": 0,
                    "wins": 0,
                    "losses": 0,
                    "draws": 0,
                    "goals_for": 0,
                    "goals_against": 0,
                    "goal_difference": 0,
                    "win_percentage": 0.0,
                    "points": 0,
                    "streak": 0,
                    "clean_sheets": 0,
                    "match_history": [],
                }

        # Update Team A
        team_stats_map[t1]["matches_played"] += 1
        team_stats_map[t1]["goals_for"] += s1
        team_stats_map[t1]["goals_against"] += s2
        if s2 == 0:
            team_stats_map[t1]["clean_sheets"] += 1

        # Update Team B
        team_stats_map[t2]["matches_played"] += 1
        team_stats_map[t2]["goals_for"] += s2
        team_stats_map[t2]["goals_against"] += s1
        if s1 == 0:
            team_stats_map[t2]["clean_sheets"] += 1

        # Outcome
        if winner == t1 or (s1 > s2 and not winner):
            team_stats_map[t1]["wins"] += 1
            team_stats_map[t1]["points"] += 3
            team_stats_map[t1]["match_history"].append("W")
            team_stats_map[t2]["losses"] += 1
            team_stats_map[t2]["match_history"].append("L")
        elif winner == t2 or (s2 > s1 and not winner):
            team_stats_map[t2]["wins"] += 1
            team_stats_map[t2]["points"] += 3
            team_stats_map[t2]["match_history"].append("W")
            team_stats_map[t1]["losses"] += 1
            team_stats_map[t1]["match_history"].append("L")
        else:
            team_stats_map[t1]["draws"] += 1
            team_stats_map[t1]["points"] += 1
            team_stats_map[t1]["match_history"].append("D")
            team_stats_map[t2]["draws"] += 1
            team_stats_map[t2]["points"] += 1
            team_stats_map[t2]["match_history"].append("D")

    for tname, stat in team_stats_map.items():
        stat["goal_difference"] = stat["goals_for"] - stat["goals_against"]
        if stat["matches_played"] > 0:
            stat["win_percentage"] = round((stat["wins"] / stat["matches_played"]) * 100, 1)
        current_streak = 0
        for result in reversed(stat["match_history"]):
            if result == "W":
                current_streak += 1
            else:
                break
        stat["streak"] = current_streak

    team_rankings = sorted(
        team_stats_map.values(),
        key=lambda x: (x["points"], x["wins"], x["goal_difference"], x["goals_for"]),
        reverse=True
    )

    team_superlatives = {}
    active_teams = [tm for tm in team_rankings if tm["matches_played"] > 0]
    if active_teams:
        best_attack = max(active_teams, key=lambda x: x["goals_for"])
        best_defense = min(active_teams, key=lambda x: x["goals_against"])
        most_wins = max(active_teams, key=lambda x: x["wins"])
        best_gd = max(active_teams, key=lambda x: x["goal_difference"])
        longest_streak = max(active_teams, key=lambda x: x["streak"])
        most_conceded = max(active_teams, key=lambda x: x["goals_against"])

        team_superlatives = {
            "best_attack": {
                "team_name": best_attack["team_name"],
                "stat_value": f"{best_attack['goals_for']} {score_unit}",
                "detail": f"{round(best_attack['goals_for'] / best_attack['matches_played'], 1)} {score_unit.lower()}/match"
            },
            "best_defense": {
                "team_name": best_defense["team_name"],
                "stat_value": f"{best_defense['goals_against']} Conceded",
                "detail": f"{best_defense['clean_sheets']} clean sheet(s)"
            },
            "most_wins": {
                "team_name": most_wins["team_name"],
                "stat_value": f"{most_wins['wins']} Wins",
                "detail": f"{most_wins['win_percentage']}% win rate"
            },
            "best_goal_difference": {
                "team_name": best_gd["team_name"],
                "stat_value": f"{'+' if best_gd['goal_difference'] > 0 else ''}{best_gd['goal_difference']} GD",
                "detail": f"{best_gd['goals_for']} scored, {best_gd['goals_against']} conceded"
            },
            "longest_winning_streak": {
                "team_name": longest_streak["team_name"],
                "stat_value": f"{longest_streak['streak']} Games",
                "detail": "Consecutive victories"
            },
            "most_conceded": {
                "team_name": most_conceded["team_name"],
                "stat_value": f"{most_conceded['goals_against']} Conceded",
                "detail": "Defensive vulnerabilities"
            }
        }

    # Player Leaderboards
    # 1. MVPs
    mvp_counts = {}
    for m in completed_matches:
        mvp_name = m.mvp_player_name
        if mvp_name:
            team_name = m.winner_name or m.team_a_name
            for t_n, squad in team_rosters.items():
                if any(p.get("name", "").strip().lower() == mvp_name.strip().lower() for p in squad):
                    team_name = t_n
                    break
            if mvp_name not in mvp_counts:
                mvp_counts[mvp_name] = {"player_name": mvp_name, "team_name": team_name, "count": 0}
            mvp_counts[mvp_name]["count"] += 1

    mvp_leaderboard = []
    for rank, d in enumerate(sorted(mvp_counts.values(), key=lambda x: x["count"], reverse=True), start=1):
        mvp_leaderboard.append({
            "player_name": d["player_name"],
            "team_name": d["team_name"],
            "stat_name": "Man of the Match",
            "stat_value": f"{d['count']} MOTM" if d["count"] > 1 else "1 MOTM",
            "stat_count": d["count"],
            "rank": rank,
        })

    # 2. Clean Sheets (Goalkeepers in football)
    clean_sheets_leaderboard = []
    if "football" in sport_lower or "soccer" in sport_lower:
        gk_clean_sheets = {}
        for m in completed_matches:
            if m.team_a_score == 0:
                squad = team_rosters.get(m.team_b_name, [])
                gk = next((p for p in squad if "goalkeeper" in p.get("role", "").lower() or "gk" in p.get("role", "").lower()), None)
                if not gk and squad:
                    gk = squad[0]
                if gk:
                    gk_name = gk.get("name") or f"{m.team_b_name} Goalkeeper"
                    if gk_name not in gk_clean_sheets:
                        gk_clean_sheets[gk_name] = {"player_name": gk_name, "team_name": m.team_b_name, "count": 0, "role": "Goalkeeper"}
                    gk_clean_sheets[gk_name]["count"] += 1
            if m.team_b_score == 0:
                squad = team_rosters.get(m.team_a_name, [])
                gk = next((p for p in squad if "goalkeeper" in p.get("role", "").lower() or "gk" in p.get("role", "").lower()), None)
                if not gk and squad:
                    gk = squad[0]
                if gk:
                    gk_name = gk.get("name") or f"{m.team_a_name} Goalkeeper"
                    if gk_name not in gk_clean_sheets:
                        gk_clean_sheets[gk_name] = {"player_name": gk_name, "team_name": m.team_a_name, "count": 0, "role": "Goalkeeper"}
                    gk_clean_sheets[gk_name]["count"] += 1

        for rank, d in enumerate(sorted(gk_clean_sheets.values(), key=lambda x: x["count"], reverse=True), start=1):
            clean_sheets_leaderboard.append({
                "player_name": d["player_name"],
                "team_name": d["team_name"],
                "stat_name": "Clean Sheets",
                "stat_value": f"{d['count']} Clean Sheet" + ("s" if d["count"] > 1 else ""),
                "stat_count": d["count"],
                "role": "Goalkeeper",
                "rank": rank,
            })

    # 3. Scorers and Assists
    scorers_map = {}
    assists_map = {}
    for m in completed_matches:
        events = m.events or []
        for e in events:
            p_name = e.get("player_name")
            e_type = (e.get("event_type") or "").lower()
            val = e.get("value", 1) or 1
            team = e.get("team_name") or m.team_a_name
            if not p_name:
                continue
            if e_type in ("goal", "point", "run", "basket"):
                if p_name not in scorers_map:
                    scorers_map[p_name] = {"player_name": p_name, "team_name": team, "count": 0}
                scorers_map[p_name]["count"] += val
            elif e_type == "assist":
                if p_name not in assists_map:
                    assists_map[p_name] = {"player_name": p_name, "team_name": team, "count": 0}
                assists_map[p_name]["count"] += val

    top_scorers = []
    for rank, d in enumerate(sorted(scorers_map.values(), key=lambda x: x["count"], reverse=True), start=1):
        top_scorers.append({
            "player_name": d["player_name"],
            "team_name": d["team_name"],
            "stat_name": f"Top {score_unit}",
            "stat_value": f"{d['count']} {score_unit}",
            "stat_count": d["count"],
            "rank": rank,
        })

    most_assists = []
    for rank, d in enumerate(sorted(assists_map.values(), key=lambda x: x["count"], reverse=True), start=1):
        most_assists.append({
            "player_name": d["player_name"],
            "team_name": d["team_name"],
            "stat_name": "Assists",
            "stat_value": f"{d['count']} Assists",
            "stat_count": d["count"],
            "rank": rank,
        })

    # 4. Most Appearances and Most Wins
    player_apps = {}
    player_wins = {}
    for tname, squad in team_rosters.items():
        t_stat = team_stats_map.get(tname)
        if not t_stat:
            continue
        apps = t_stat["matches_played"]
        wins = t_stat["wins"]
        for p in squad:
            p_name = p.get("name")
            if not p_name:
                continue
            role = p.get("role")
            jersey = p.get("jersey")
            if apps > 0:
                player_apps[p_name] = {
                    "player_name": p_name,
                    "team_name": tname,
                    "count": apps,
                    "role": role,
                    "jersey": jersey,
                }
            if wins > 0:
                player_wins[p_name] = {
                    "player_name": p_name,
                    "team_name": tname,
                    "count": wins,
                    "role": role,
                    "jersey": jersey,
                }

    most_appearances = []
    for rank, d in enumerate(sorted(player_apps.values(), key=lambda x: x["count"], reverse=True)[:10], start=1):
        most_appearances.append({
            "player_name": d["player_name"],
            "team_name": d["team_name"],
            "stat_name": "Appearances",
            "stat_value": f"{d['count']} Matches",
            "stat_count": d["count"],
            "role": d.get("role"),
            "jersey_number": d.get("jersey"),
            "rank": rank,
        })

    most_wins_players = []
    for rank, d in enumerate(sorted(player_wins.values(), key=lambda x: x["count"], reverse=True)[:10], start=1):
        most_wins_players.append({
            "player_name": d["player_name"],
            "team_name": d["team_name"],
            "stat_name": "Match Wins",
            "stat_value": f"{d['count']} Wins",
            "stat_count": d["count"],
            "role": d.get("role"),
            "jersey_number": d.get("jersey"),
            "rank": rank,
        })

    player_leaderboards = {}
    if top_scorers:
        player_leaderboards["top_scorers"] = top_scorers
    if most_assists:
        player_leaderboards["most_assists"] = most_assists
    if mvp_leaderboard:
        player_leaderboards["mvp_awards"] = mvp_leaderboard
    if clean_sheets_leaderboard:
        player_leaderboards["clean_sheets"] = clean_sheets_leaderboard
    if most_wins_players:
        player_leaderboards["most_wins"] = most_wins_players
    if most_appearances:
        player_leaderboards["most_appearances"] = most_appearances

    # Tournament Records
    records = []
    if completed_matches:
        if match_highlights.get("highest_scoring_match"):
            high = match_highlights["highest_scoring_match"]
            records.append({
                "title": "Highest Match Aggregate",
                "record": f"{high['total_score']} {score_unit}",
                "holder": f"{high['team_a']} vs {high['team_b']}",
                "stage": high['stage'],
                "icon": "local_fire_department_rounded"
            })
        if match_highlights.get("most_dominant_victory"):
            dom = match_highlights["most_dominant_victory"]
            records.append({
                "title": "Largest Winning Margin",
                "record": f"+{dom['margin']} {score_unit}",
                "holder": dom['winner'],
                "stage": dom['stage'],
                "icon": "emoji_events_rounded"
            })
        if team_superlatives.get("best_defense") and active_teams:
            b_def = team_superlatives["best_defense"]
            records.append({
                "title": "Iron Defense Record",
                "record": b_def["stat_value"],
                "holder": b_def["team_name"],
                "stage": b_def["detail"],
                "icon": "shield_rounded"
            })
        if team_superlatives.get("longest_winning_streak") and team_superlatives["longest_winning_streak"]["stat_value"] != "0 Games":
            strk = team_superlatives["longest_winning_streak"]
            records.append({
                "title": "Longest Winning Run",
                "record": strk["stat_value"],
                "holder": strk["team_name"],
                "stage": "Tournament Streak",
                "icon": "bolt_rounded"
            })

    return {
        "tournament_id": t.id,
        "title": t.title,
        "sport": sport,
        "format": t.format,
        "status": t.status,
        "score_unit": score_unit,
        "general": general_stats,
        "match_highlights": match_highlights,
        "team_rankings": team_rankings,
        "team_superlatives": team_superlatives,
        "player_leaderboards": player_leaderboards,
        "records": records,
    }


@router.get("/{tournament_id}/fixtures", response_model=List[TournamentMatchOut])
async def get_tournament_fixtures(tournament_id: int, db: AsyncSession = Depends(get_db)):
    """Get all fixtures and match schedules for a tournament."""
    res = await db.execute(
        select(TournamentMatch)
        .filter(TournamentMatch.tournament_id == tournament_id)
        .order_by(TournamentMatch.round, TournamentMatch.match_number)
    )
    matches = res.scalars().all()
    for m in matches:
        _hydrate_match_extra(m)
    return matches


# =====================================================================
# 5. SCORE MANAGEMENT & RESULT SYNCHRONIZATION (STRICT OWNERSHIP)
# =====================================================================

@router.put("/{tournament_id}/matches/{match_id}/score", response_model=TournamentMatchOut)
async def update_match_score(
    tournament_id: int,
    match_id: int,
    req: TournamentMatchScoreUpdate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user_obj),
):
    """
    Update score and status for a tournament fixture.
    CRITICAL OWNERSHIP RULE: Only the tournament creator can enter and update match scores.
    Automatically advances knockout winners to subsequent rounds.
    """
    tourn_res = await db.execute(
        select(Tournament)
        .options(selectinload(Tournament.matches))
        .filter(Tournament.id == tournament_id)
    )
    t = tourn_res.scalar_one_or_none()
    if not t:
        raise HTTPException(status_code=404, detail="Tournament not found")

    # Authorize ownership
    if t.creator_id != user.id and user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Only the tournament creator can enter and update scores."
        )

    match_res = await db.execute(
        select(TournamentMatch).filter(
            TournamentMatch.id == match_id,
            TournamentMatch.tournament_id == tournament_id,
        )
    )
    m = match_res.scalar_one_or_none()
    if not m:
        raise HTTPException(status_code=404, detail="Match fixture not found")

    if req.team_a_score < 0 or req.team_b_score < 0:
        raise HTTPException(status_code=400, detail="Match scores cannot be negative.")
    next_status = (req.status or "completed").strip().lower()
    if next_status not in _ALLOWED_FIXTURE_MATCH_STATUSES:
        raise HTTPException(status_code=400, detail="Invalid fixture match status.")

    m.team_a_score = req.team_a_score
    m.team_b_score = req.team_b_score
    m.status = next_status

    # Store MVP, events, and text notes in notes field as structured JSON
    parsed_notes = {}
    if m.notes:
        try:
            parsed_notes = json.loads(m.notes)
            if not isinstance(parsed_notes, dict):
                parsed_notes = {"text_notes": str(m.notes)}
        except Exception:
            parsed_notes = {"text_notes": str(m.notes)}

    if req.mvp_player_name is not None:
        parsed_notes["mvp"] = req.mvp_player_name
    if req.events is not None:
        parsed_notes["events"] = req.events
    if req.notes is not None:
        parsed_notes["text_notes"] = req.notes

    if parsed_notes:
        m.notes = json.dumps(parsed_notes)

    # Compute winner if match is completed
    if m.status == "completed":
        if m.team_a_score > m.team_b_score:
            m.winner_name = m.team_a_name
        elif m.team_b_score > m.team_a_score:
            m.winner_name = m.team_b_name
        else:
            m.winner_name = req.winner_name or f"{m.team_a_name} (Penalties)"

        # Propagate winner into subsequent bracket round match
        target_token = f"Winner Match {m.match_number}"
        for future_m in t.matches:
            if future_m.round > m.round:
                if future_m.team_a_name == target_token or target_token in future_m.team_a_name:
                    future_m.team_a_name = m.winner_name
                    future_m.updated_at = datetime.utcnow()
                elif future_m.team_b_name == target_token or target_token in future_m.team_b_name:
                    future_m.team_b_name = m.winner_name
                    future_m.updated_at = datetime.utcnow()

    # Update tournament status: if any match completed or live, set to Ongoing
    if m.status in ("live", "completed") and t.status in ("Draft", "Open Entry", "Upcoming"):
        t.status = "Ongoing (Live)"

    # If the Grand Final is completed, mark tournament as Completed
    final_matches = [match for match in t.matches if "final" in match.stage.lower() and "semi" not in match.stage.lower() and "quarter" not in match.stage.lower()]
    if final_matches and all(fm.status == "completed" for fm in final_matches):
        t.status = "Completed"

    m.updated_at = datetime.utcnow()
    t.updated_at = datetime.utcnow()

    await db.commit()
    await db.refresh(m)
    _hydrate_match_extra(m)

    # Real-time WebSocket Broadcast to both tournament and scoreboard channels
    score_payload = {
        "type": "tournament_score_updated",
        "tournament_id": tournament_id,
        "match_id": m.id,
        "team_a_name": m.team_a_name,
        "team_b_name": m.team_b_name,
        "team_a_score": m.team_a_score,
        "team_b_score": m.team_b_score,
        "status": m.status,
        "winner_name": m.winner_name,
        "mvp_player_name": m.mvp_player_name,
        "tournament_status": t.status,
    }
    await ws_manager.broadcast("tournaments", score_payload)
    await ws_manager.broadcast("scoreboard", score_payload)

    return m


# =====================================================================
# 6. DYNAMIC TOURNAMENT STATISTICS & ANALYTICS
# =====================================================================

@router.get("/{tournament_id}/stats", response_model=TournamentStatsResponse)
async def get_tournament_statistics(
    tournament_id: int,
    db: AsyncSession = Depends(get_db),
):
    """
    Dynamically calculate comprehensive tournament statistics, general stats,
    match highlights, team performance rankings, and player leaderboards.
    Calculates entirely from real tournament match and team data without mock values.
    """
    tourn_res = await db.execute(
        select(Tournament)
        .options(
            selectinload(Tournament.registrations),
            selectinload(Tournament.matches)
        )
        .filter(Tournament.id == tournament_id)
    )
    t = tourn_res.scalar_one_or_none()
    if not t:
        raise HTTPException(status_code=404, detail="Tournament not found")

    stats = _calculate_tournament_stats_dict(t)
    return stats
