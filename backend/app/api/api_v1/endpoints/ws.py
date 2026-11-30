import asyncio
import json
import time
from datetime import datetime
from typing import Iterable, Optional, Set

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from sqlalchemy import func, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.api.api_v1.endpoints.community import (
    _canonical_sender_name,
    _extract_dm_uid_pair,
    _find_users_matching_handle,
    _is_user_authorized_for_room,
    _norm_chat_handle,
    _parse_dm_room,
    _user_chat_handles,
)
from app.core.security import authenticate_websocket
from app.core.websocket_manager import ws_manager
from app.db.models import DirectMessage, Team, TeamMember, Turf, User
from app.db.session import get_db

router = APIRouter()

_ALLOWED_CHAT_CLIENT_TYPES = {"", "chat", "chat_message", "message", "typing"}
_SESSION_RECHECK_INTERVAL_SECONDS = 15.0


async def _reject_ws(websocket: WebSocket, code: int = 1008):
    try:
        await websocket.close(code=code)
    except Exception:
        pass


async def _get_owned_turf_ids(
    db: AsyncSession,
    user: User,
    *,
    approved_only: bool = False,
) -> Set[int]:
    if user.role not in ("owner", "admin"):
        return set()
    stmt = select(Turf.id).filter(Turf.owner_id == user.id)
    if approved_only:
        stmt = stmt.filter(func.lower(Turf.status) == "approved")
    res = await db.execute(stmt)
    return {int(tid) for tid in res.scalars().all() if tid is not None}


async def _authorize_team_chat(db: AsyncSession, user: User, team_id: int) -> bool:
    if team_id <= 0:
        return False
    team_res = await db.execute(select(Team).filter(Team.id == team_id))
    team = team_res.scalar_one_or_none()
    if not team:
        return False
    if team.captain_id == user.id:
        return True
    member_res = await db.execute(
        select(TeamMember).filter(
            TeamMember.team_id == team_id,
            TeamMember.user_id == user.id,
            func.lower(func.coalesce(TeamMember.status, "active")).notin_(
                ["rejected", "removed", "cancelled", "declined"]
            ),
        )
    )
    return member_res.scalar_one_or_none() is not None


async def _revalidate_ws_connection(
    db: AsyncSession,
    websocket: WebSocket,
    user_id: int,
    claims: dict,
    *,
    target_user_id: Optional[int] = None,
    turf_id: Optional[int] = None,
    team_id: Optional[int] = None,
    dm_room_params: Optional[tuple[str, str, str, str, str]] = None,
    require_approved_owner_or_admin: bool = False,
    refresh_owned_turfs: bool = False,
) -> tuple[bool, Optional[str]]:
    exp = claims.get("exp")
    if exp is not None:
        try:
            if time.time() >= float(exp):
                return False, None
        except (TypeError, ValueError):
            return False, None

    try:
        db.expire_all()
        res = await db.execute(select(User).filter(User.id == user_id))
        db_user = res.scalar_one_or_none()

        if not db_user:
            return False, None

        if claims.get("_token_source") == "jwt":
            try:
                claim_tv = int(claims.get("token_version"))
            except (TypeError, ValueError):
                return False, None
            if int(getattr(db_user, "token_version", 1) or 1) != claim_tv:
                return False, None

        if target_user_id is not None and db_user.id != target_user_id and db_user.role != "admin":
            return False, None

        if require_approved_owner_or_admin:
            if db_user.role != "admin" and not (
                db_user.role == "owner" and (db_user.owner_status or "").strip().lower() == "approved"
            ):
                return False, None

        if turf_id is not None:
            if not await _authorize_turf_channel(db, db_user, turf_id):
                return False, None

        if team_id is not None:
            if not await _authorize_team_chat(db, db_user, team_id):
                return False, None

        if dm_room_params is not None:
            clean_room, canon_room, rev_room, p0, p1 = dm_room_params
            dm_res = await db.execute(
                select(DirectMessage)
                .filter(
                    (DirectMessage.room_id == canon_room)
                    | (DirectMessage.room_id == rev_room)
                    | (DirectMessage.room_id == clean_room)
                    | (DirectMessage.room_id == f"chat_{clean_room}")
                )
                .order_by(DirectMessage.id.desc())
                .limit(50)
            )
            rows = dm_res.scalars().all()
            if not _is_user_authorized_for_room(db_user, p0, p1, rows):
                return False, None
            if _extract_dm_uid_pair(p0, p1) is None:
                both_ids_rows = [
                    m for m in rows if m.sender_id is not None and m.recipient_id is not None
                ]
                if not both_ids_rows:
                    user_handles = _user_chat_handles(db_user)
                    other_handle = p1 if p0 in user_handles else p0
                    caller_handle = p0 if other_handle == p1 else p1
                    if len(await _find_users_matching_handle(db, caller_handle)) > 1:
                        return False, None
                    if (
                        len(
                            await _find_users_matching_handle(
                                db, other_handle, exclude_user_id=db_user.id
                            )
                        )
                        > 1
                    ):
                        return False, None

        if refresh_owned_turfs:
            owned = await _get_owned_turf_ids(
                db,
                db_user,
                approved_only=require_approved_owner_or_admin,
            )
            ws_manager.update_connection_auth(
                websocket,
                role=db_user.role,
                owner_status=db_user.owner_status,
                owned_turf_ids=owned,
            )
        else:
            ws_manager.update_connection_auth(
                websocket,
                role=db_user.role,
                owner_status=db_user.owner_status,
            )

        return True, _canonical_sender_name(db_user)
    except Exception:
        return False, None
    finally:
        try:
            await db.rollback()
        except Exception:
            pass


def _sanitize_client_chat_payload(
    data: dict,
    sender_id: int,
    sender_name: str,
    *,
    room_id: str,
) -> Optional[dict]:
    msg_type = str(data.get("type") or "").strip().lower()
    if msg_type not in _ALLOWED_CHAT_CLIENT_TYPES:
        return None

    canonical_name = sender_name
    if msg_type == "typing":
        return {
            "type": "typing",
            "room_id": room_id,
            "sender_id": sender_id,
            "sender": canonical_name,
            "sender_name": canonical_name,
            "is_typing": bool(data.get("is_typing", False)),
        }

    raw_text = data.get("text")
    if not isinstance(raw_text, str):
        return None
    clean_text = raw_text.strip()
    if not clean_text or len(clean_text) > 2000:
        return None

    now = datetime.utcnow()
    return {
        "type": "chat_message",
        "id": data.get("id") if isinstance(data.get("id"), int) else int(now.timestamp() * 1000),
        "room_id": room_id,
        "sender_id": sender_id,
        "sender": canonical_name,
        "sender_name": canonical_name,
        "text": clean_text,
        "time": now.strftime("%I:%M %p"),
        "timestamp": now.isoformat(),
    }


async def _authorize_chat_room(
    db: AsyncSession,
    user: User,
    raw_room: str,
) -> Optional[dict]:
    """
    Authorize either a DM room ('dm_...') or an actual Team chat room (numeric team_id or 'team_<id>').
    Returns context dict with channel, normalized_room_id, participant_ids, team_id, dm_room_params, or None.
    """
    clean = (raw_room or "").replace("chat_", "").strip()
    if not clean:
        return None

    if clean.lower().startswith("dm_"):
        try:
            clean_room, canon_room, rev_room, p0, p1 = _parse_dm_room(clean)
        except HTTPException:
            return None

        res = await db.execute(
            select(DirectMessage)
            .filter(
                (DirectMessage.room_id == canon_room)
                | (DirectMessage.room_id == rev_room)
                | (DirectMessage.room_id == clean_room)
                | (DirectMessage.room_id == f"chat_{clean_room}")
            )
            .order_by(DirectMessage.id.desc())
            .limit(50)
        )
        rows = res.scalars().all()
        if not _is_user_authorized_for_room(user, p0, p1, rows):
            return None

        uid_pair = _extract_dm_uid_pair(p0, p1)
        participant_ids: Set[int] = {user.id}
        if uid_pair is not None:
            participant_ids = {uid_pair[0], uid_pair[1]}
        else:
            both_ids_rows = [
                m for m in rows if m.sender_id is not None and m.recipient_id is not None
            ]
            if both_ids_rows:
                for row in both_ids_rows:
                    participant_ids.add(int(row.sender_id))
                    participant_ids.add(int(row.recipient_id))
            else:
                # For legacy handle rooms without verified both-party IDs, resolve strictly unambiguous unique handles only
                user_handles = _user_chat_handles(user)
                other_handle = p1 if p0 in user_handles else p0
                caller_handle = p0 if other_handle == p1 else p1
                caller_matches = await _find_users_matching_handle(db, caller_handle)
                if len(caller_matches) > 1:
                    return None
                other_matches = await _find_users_matching_handle(
                    db, other_handle, exclude_user_id=user.id
                )
                if len(other_matches) > 1:
                    return None
                if len(other_matches) == 1:
                    participant_ids.add(other_matches[0].id)

        return {
            "channel": f"chat_{canon_room}",
            "room_id": canon_room,
            "participant_ids": participant_ids,
            "team_id": None,
            "dm_room_params": (clean_room, canon_room, rev_room, p0, p1),
        }

    team_id: Optional[int] = None
    if clean.isdigit():
        team_id = int(clean)
    elif clean.lower().startswith("team_") and clean[5:].isdigit():
        team_id = int(clean[5:])

    if team_id is None or not await _authorize_team_chat(db, user, team_id):
        return None

    return {
        "channel": f"chat_{clean}",
        "room_id": clean,
        "participant_ids": None,
        "team_id": team_id,
        "dm_room_params": None,
    }


async def _authorize_turf_channel(db: AsyncSession, user: User, turf_id: int) -> bool:
    if turf_id <= 0:
        return False
    turf_res = await db.execute(select(Turf).filter(Turf.id == turf_id))
    turf = turf_res.scalar_one_or_none()
    if not turf:
        return False
    if (turf.status or "").strip().lower() == "approved":
        return True
    if user.role == "admin":
        return True
    if (
        user.role == "owner"
        and (user.owner_status or "").strip().lower() == "approved"
        and turf.owner_id == user.id
    ):
        return True
    return False


async def _handle_ws_loop(
    websocket: WebSocket,
    channel: str,
    user: User,
    claims: dict,
    db: AsyncSession,
    *,
    subprotocol: Optional[str] = None,
    owned_turf_ids: Optional[Iterable[int]] = None,
    handles: Optional[Iterable[str]] = None,
    allow_client_chat: bool = False,
    chat_room_id: Optional[str] = None,
    chat_participant_ids: Optional[Set[int]] = None,
    target_user_id: Optional[int] = None,
    turf_id: Optional[int] = None,
    team_id: Optional[int] = None,
    dm_room_params: Optional[tuple[str, str, str, str, str]] = None,
    require_approved_owner_or_admin: bool = False,
    refresh_owned_turfs: bool = False,
):
    await ws_manager.connect(
        websocket,
        channel,
        user_id=user.id,
        role=user.role,
        owner_status=user.owner_status,
        exp=claims.get("exp"),
        owned_turf_ids=owned_turf_ids,
        handles=handles,
        subprotocol=subprotocol,
    )
    user_id = int(user.id)
    sender_name = _canonical_sender_name(user)
    stop_event = asyncio.Event()
    db_lock = asyncio.Lock()
    last_recheck = time.monotonic()

    async def _revalidate() -> bool:
        nonlocal sender_name
        async with db_lock:
            valid, fresh_sender_name = await _revalidate_ws_connection(
                db,
                websocket,
                user_id,
                claims,
                target_user_id=target_user_id,
                turf_id=turf_id,
                team_id=team_id,
                dm_room_params=dm_room_params,
                require_approved_owner_or_admin=require_approved_owner_or_admin,
                refresh_owned_turfs=refresh_owned_turfs,
            )
            if fresh_sender_name:
                sender_name = fresh_sender_name
            return valid

    async def _session_watchdog():
        nonlocal last_recheck
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=_SESSION_RECHECK_INTERVAL_SECONDS,
                )
                break
            except asyncio.TimeoutError:
                pass
            if stop_event.is_set():
                break
            valid = await _revalidate()
            last_recheck = time.monotonic()
            if not valid:
                stop_event.set()
                await _reject_ws(websocket, code=1008)
                break

    try:
        await db.rollback()
    except Exception:
        pass

    watchdog_task = asyncio.create_task(_session_watchdog())
    try:
        while not stop_event.is_set():
            data_text = await websocket.receive_text()

            now_mono = time.monotonic()
            if (now_mono - last_recheck) >= _SESSION_RECHECK_INTERVAL_SECONDS:
                valid = await _revalidate()
                last_recheck = now_mono
                if not valid:
                    stop_event.set()
                    await _reject_ws(websocket, code=1008)
                    break

            try:
                data = json.loads(data_text)
            except Exception:
                continue
            if not isinstance(data, dict):
                continue

            if data.get("type") == "ping":
                await websocket.send_text(json.dumps({"type": "pong"}))
                continue

            # Reject/ignore all client-supplied domain-state events on non-chat channels;
            # on authorized chat rooms only permit sanitized ephemeral chat/typing messages.
            if not allow_client_chat or not chat_room_id:
                continue

            # Enforce authorization recheck before broadcasting client chat messages
            if not await _revalidate():
                stop_event.set()
                await _reject_ws(websocket, code=1008)
                break
            last_recheck = time.monotonic()

            sanitized = _sanitize_client_chat_payload(
                data,
                user_id,
                sender_name,
                room_id=chat_room_id,
            )
            if sanitized is None:
                continue

            await ws_manager.broadcast(channel, sanitized)
            if sanitized["type"] == "chat_message" and chat_participant_ids:
                await ws_manager.broadcast_to_users(
                    "chat_inbox",
                    chat_participant_ids,
                    sanitized,
                )
                for pid in chat_participant_ids:
                    await ws_manager.broadcast(f"inbox_user_{pid}", sanitized)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        stop_event.set()
        watchdog_task.cancel()
        try:
            await watchdog_task
        except BaseException:
            pass
        try:
            await db.rollback()
        except Exception:
            pass
        ws_manager.disconnect(websocket, channel)


@router.websocket("/chat_inbox")
async def websocket_chat_inbox(websocket: WebSocket, db: AsyncSession = Depends(get_db)):
    user, claims, subprotocol = await authenticate_websocket(websocket, db)
    if not user or claims is None:
        await _reject_ws(websocket, code=1008)
        return
    await _handle_ws_loop(
        websocket,
        "chat_inbox",
        user,
        claims,
        db,
        subprotocol=subprotocol,
        handles=_user_chat_handles(user),
    )


@router.websocket("/scoreboard")
async def websocket_scoreboard(websocket: WebSocket, db: AsyncSession = Depends(get_db)):
    user, claims, subprotocol = await authenticate_websocket(websocket, db)
    if not user or claims is None:
        await _reject_ws(websocket, code=1008)
        return
    await _handle_ws_loop(websocket, "scoreboard", user, claims, db, subprotocol=subprotocol)


@router.websocket("/slots/{turf_id}")
async def websocket_slots(websocket: WebSocket, turf_id: int, db: AsyncSession = Depends(get_db)):
    user, claims, subprotocol = await authenticate_websocket(websocket, db)
    if not user or claims is None or not await _authorize_turf_channel(db, user, turf_id):
        await _reject_ws(websocket, code=1008)
        return
    await _handle_ws_loop(
        websocket,
        f"slots_{turf_id}",
        user,
        claims,
        db,
        subprotocol=subprotocol,
        turf_id=turf_id,
    )


@router.websocket("/chat/{room_id}")
async def websocket_chat(websocket: WebSocket, room_id: str, db: AsyncSession = Depends(get_db)):
    user, claims, subprotocol = await authenticate_websocket(websocket, db)
    if not user or claims is None:
        await _reject_ws(websocket, code=1008)
        return

    auth_room = await _authorize_chat_room(db, user, room_id)
    if not auth_room:
        await _reject_ws(websocket, code=1008)
        return

    await _handle_ws_loop(
        websocket,
        auth_room["channel"],
        user,
        claims,
        db,
        subprotocol=subprotocol,
        handles=_user_chat_handles(user),
        allow_client_chat=True,
        chat_room_id=auth_room["room_id"],
        chat_participant_ids=auth_room["participant_ids"],
        team_id=auth_room["team_id"],
        dm_room_params=auth_room["dm_room_params"],
    )


@router.websocket("/user/{user_id}")
async def websocket_user(websocket: WebSocket, user_id: str, db: AsyncSession = Depends(get_db)):
    user, claims, subprotocol = await authenticate_websocket(websocket, db)
    if not user or claims is None:
        await _reject_ws(websocket, code=1008)
        return

    clean_id = (user_id or "").strip()
    if not clean_id.isdigit():
        await _reject_ws(websocket, code=1008)
        return
    target_user_id = int(clean_id)
    if target_user_id <= 0 or (target_user_id != user.id and user.role != "admin"):
        await _reject_ws(websocket, code=1008)
        return

    await _handle_ws_loop(
        websocket,
        f"user_{target_user_id}",
        user,
        claims,
        db,
        subprotocol=subprotocol,
        target_user_id=target_user_id,
    )


@router.websocket("/community")
async def websocket_community(websocket: WebSocket, db: AsyncSession = Depends(get_db)):
    user, claims, subprotocol = await authenticate_websocket(websocket, db)
    if not user or claims is None:
        await _reject_ws(websocket, code=1008)
        return
    await _handle_ws_loop(websocket, "community", user, claims, db, subprotocol=subprotocol)


@router.websocket("/booking_requests")
async def websocket_booking_requests(websocket: WebSocket, db: AsyncSession = Depends(get_db)):
    user, claims, subprotocol = await authenticate_websocket(websocket, db)
    if not user or claims is None:
        await _reject_ws(websocket, code=1008)
        return

    is_admin = user.role == "admin"
    is_approved_owner = user.role == "owner" and (user.owner_status or "").strip().lower() == "approved"
    if not (is_admin or is_approved_owner):
        await _reject_ws(websocket, code=1008)
        return

    owned_turfs = await _get_owned_turf_ids(db, user, approved_only=True)
    await _handle_ws_loop(
        websocket,
        "booking_requests",
        user,
        claims,
        db,
        subprotocol=subprotocol,
        owned_turf_ids=owned_turfs,
        require_approved_owner_or_admin=True,
        refresh_owned_turfs=True,
    )


@router.websocket("/booking_updates")
async def websocket_booking_updates(websocket: WebSocket, db: AsyncSession = Depends(get_db)):
    user, claims, subprotocol = await authenticate_websocket(websocket, db)
    if not user or claims is None:
        await _reject_ws(websocket, code=1008)
        return
    owned_turfs = await _get_owned_turf_ids(db, user)
    await _handle_ws_loop(
        websocket,
        "booking_updates",
        user,
        claims,
        db,
        subprotocol=subprotocol,
        owned_turf_ids=owned_turfs,
        refresh_owned_turfs=True,
    )


@router.websocket("/parking")
async def websocket_parking(websocket: WebSocket, db: AsyncSession = Depends(get_db)):
    user, claims, subprotocol = await authenticate_websocket(websocket, db)
    if not user or claims is None:
        await _reject_ws(websocket, code=1008)
        return
    await _handle_ws_loop(websocket, "parking", user, claims, db, subprotocol=subprotocol)


@router.websocket("/tournaments")
async def websocket_tournaments(websocket: WebSocket, db: AsyncSession = Depends(get_db)):
    user, claims, subprotocol = await authenticate_websocket(websocket, db)
    if not user or claims is None:
        await _reject_ws(websocket, code=1008)
        return
    await _handle_ws_loop(websocket, "tournaments", user, claims, db, subprotocol=subprotocol)


@router.websocket("/teams")
async def websocket_teams(websocket: WebSocket, db: AsyncSession = Depends(get_db)):
    user, claims, subprotocol = await authenticate_websocket(websocket, db)
    if not user or claims is None:
        await _reject_ws(websocket, code=1008)
        return
    await _handle_ws_loop(websocket, "teams", user, claims, db, subprotocol=subprotocol)


@router.websocket("/stocks")
async def websocket_stocks(websocket: WebSocket, db: AsyncSession = Depends(get_db)):
    user, claims, subprotocol = await authenticate_websocket(websocket, db)
    if not user or claims is None:
        await _reject_ws(websocket, code=1008)
        return
    await _handle_ws_loop(websocket, "stocks", user, claims, db, subprotocol=subprotocol)


@router.websocket("/reviews/{turf_id}")
async def websocket_reviews(websocket: WebSocket, turf_id: int, db: AsyncSession = Depends(get_db)):
    user, claims, subprotocol = await authenticate_websocket(websocket, db)
    if not user or claims is None or not await _authorize_turf_channel(db, user, turf_id):
        await _reject_ws(websocket, code=1008)
        return
    await _handle_ws_loop(
        websocket,
        f"reviews_{turf_id}",
        user,
        claims,
        db,
        subprotocol=subprotocol,
        turf_id=turf_id,
    )


@router.websocket("/channel/{channel_name}")
async def websocket_generic_channel(
    websocket: WebSocket,
    channel_name: str,
    db: AsyncSession = Depends(get_db),
):
    user, claims, subprotocol = await authenticate_websocket(websocket, db)
    if not user or claims is None:
        await _reject_ws(websocket, code=1008)
        return

    clean = (channel_name or "").strip()
    lower = clean.lower()

    # Only personal inbox channels matching caller's verified handle or authorized chat rooms are allowed;
    # arbitrary internal channels (user_*, booking_*, slots_*, etc.) are strictly denied.
    if lower.startswith("inbox_") and len(clean) > 6:
        raw_handle = _norm_chat_handle(clean[6:])
        user_handles = _user_chat_handles(user)
        if not raw_handle or len(raw_handle) < 2 or raw_handle not in user_handles:
            await _reject_ws(websocket, code=1008)
            return
        await _handle_ws_loop(
            websocket,
            f"inbox_user_{user.id}",
            user,
            claims,
            db,
            subprotocol=subprotocol,
            handles=user_handles,
        )
        return

    auth_room = await _authorize_chat_room(db, user, clean)
    if not auth_room:
        await _reject_ws(websocket, code=1008)
        return

    await _handle_ws_loop(
        websocket,
        auth_room["channel"],
        user,
        claims,
        db,
        subprotocol=subprotocol,
        handles=_user_chat_handles(user),
        allow_client_chat=True,
        chat_room_id=auth_room["room_id"],
        chat_participant_ids=auth_room["participant_ids"],
        team_id=auth_room["team_id"],
        dm_room_params=auth_room["dm_room_params"],
    )


