from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.core.security import get_current_user, require_db_user
from app.core.websocket_manager import ws_manager
from app.db.models import Team, TeamMember, User
from app.db.session import get_db

router = APIRouter()


class TeamCreate(BaseModel):
    name: str


class TeamMemberInvite(BaseModel):
    user_id: Optional[int] = None
    name: Optional[str] = None
    role: str = "Player"


def _serialize_member(member: TeamMember) -> dict:
    return {
        "id": member.id,
        "team_id": member.team_id,
        "user_id": member.user_id,
        "name": member.member_name,
        "role": member.role,
        "status": member.status,
    }


def _serialize_team(team: Team) -> dict:
    return {
        "id": team.id,
        "name": team.name,
        "captain_id": team.captain_id,
        "matches_played": team.matches_played,
        "wins": team.wins,
        "goals_scored": team.goals_scored,
        "rank": team.rank,
        "members": [_serialize_member(m) for m in (team.members or [])],
    }


@router.get("/")
async def get_teams(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """List teams with real persisted TeamMember records (never fabricates members)."""
    await require_db_user(db, current_user)

    result = await db.execute(select(Team).options(selectinload(Team.members)))
    teams = result.scalars().all()
    if not teams:
        default_team = Team(
            name="Turf Titans",
            matches_played=12,
            wins=9,
            goals_scored=32,
            rank=2,
        )
        db.add(default_team)
        await db.commit()
        result = await db.execute(select(Team).options(selectinload(Team.members)))
        teams = result.scalars().all()

    return [_serialize_team(t) for t in teams]


@router.post("/")
async def create_team(
    team_in: TeamCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Create a team owned by the authenticated user and persist the captain as a TeamMember."""
    db_user = await require_db_user(db, current_user)

    clean_name = (team_in.name or "").strip()
    if len(clean_name) < 2 or len(clean_name) > 80:
        raise HTTPException(
            status_code=400,
            detail="Team name must be between 2 and 80 characters.",
        )

    team = Team(
        name=clean_name,
        captain_id=db_user.id,
        matches_played=0,
        wins=0,
        goals_scored=0,
        rank=1,
    )
    db.add(team)
    await db.flush()

    captain_name = (db_user.full_name or "").strip() or f"Player {db_user.id}"
    captain_member = TeamMember(
        team_id=team.id,
        user_id=db_user.id,
        member_name=captain_name,
        role="Captain",
        status="active",
        invited_by=db_user.id,
    )
    db.add(captain_member)
    await db.commit()

    team_res = await db.execute(
        select(Team).options(selectinload(Team.members)).filter(Team.id == team.id)
    )
    team = team_res.scalar_one()

    await ws_manager.broadcast("teams", {
        "type": "team_created",
        "team": _serialize_team(team),
    })

    return _serialize_team(team)


@router.post("/{team_id}/members")
async def invite_team_member(
    team_id: int,
    member_in: TeamMemberInvite,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Persist an invitation/member on a team (restricted to the team captain or platform admin)."""
    db_user = await require_db_user(db, current_user)

    result = await db.execute(select(Team).filter(Team.id == team_id))
    team = result.scalar_one_or_none()
    if not team:
        raise HTTPException(status_code=404, detail="Team not found")

    if team.captain_id != db_user.id and db_user.role != "admin":
        raise HTTPException(
            status_code=403,
            detail="Forbidden: Only the team captain or an administrator can invite team members.",
        )

    clean_role = (member_in.role or "").strip()
    if not clean_role or len(clean_role) > 50:
        raise HTTPException(
            status_code=400,
            detail="Member role must be between 1 and 50 characters.",
        )

    invited_user_id: Optional[int] = None
    if member_in.user_id is not None:
        if member_in.user_id <= 0:
            raise HTTPException(status_code=400, detail="Invalid invited user_id.")
        invited_res = await db.execute(select(User).filter(User.id == member_in.user_id))
        invited_user = invited_res.scalar_one_or_none()
        if not invited_user:
            raise HTTPException(status_code=404, detail="Invited user not found.")
        invited_user_id = invited_user.id
        invitee_name = (invited_user.full_name or "").strip() or f"Player {invited_user.id}"

        dup_user = await db.execute(
            select(TeamMember).filter(
                TeamMember.team_id == team_id,
                TeamMember.user_id == invited_user_id,
            )
        )
        if dup_user.scalar_one_or_none():
            raise HTTPException(
                status_code=409,
                detail="This user is already a member or has already been invited to the team.",
            )
    else:
        invitee_name = (member_in.name or "").strip()
        if not invitee_name or len(invitee_name) > 80:
            raise HTTPException(
                status_code=400,
                detail="Invited member name (1-80 chars) or user_id is required.",
            )

        dup_name = await db.execute(
            select(TeamMember).filter(
                TeamMember.team_id == team_id,
                TeamMember.user_id == None,
                func.lower(TeamMember.member_name) == invitee_name.lower(),
            )
        )
        if dup_name.scalar_one_or_none():
            raise HTTPException(
                status_code=409,
                detail="A member with this name is already invited to the team.",
            )

    member = TeamMember(
        team_id=team_id,
        user_id=invited_user_id,
        member_name=invitee_name,
        role=clean_role,
        status="invited",
        invited_by=db_user.id,
    )
    db.add(member)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Duplicate team invitation rejected.",
        )
    await db.refresh(member)

    serialized_member = _serialize_member(member)
    await ws_manager.broadcast("teams", {
        "type": "member_joined",
        "team_id": team_id,
        "member": serialized_member,
    })
    return {
        "message": f"Member {invitee_name} invited successfully!",
        "role": clean_role,
        "member": serialized_member,
    }


