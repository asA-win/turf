import re
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import or_
from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime
from app.db.session import get_db
from app.db.models import CommunityPost, User, DirectMessage
from app.core.security import get_current_user, resolve_user_from_claims
from app.core.websocket_manager import ws_manager

router = APIRouter()

class PostCreate(BaseModel):
    content: str
    image_url: Optional[str] = None

@router.get("/")
async def get_community_posts(db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(CommunityPost, User)
        .outerjoin(User, CommunityPost.user_id == User.id)
        .order_by(CommunityPost.id.desc())
    )
    rows = result.all()
    if not rows:
        default_post = CommunityPost(
            content="Great match last night! ⚽🔥 What a comeback victory!",
            image_url="https://images.unsplash.com/photo-1529900748604-07564a03e7a6?w=800",
            likes_count=100,
            comments_count=24
        )
        db.add(default_post)
        await db.commit()
        result = await db.execute(
            select(CommunityPost, User)
            .outerjoin(User, CommunityPost.user_id == User.id)
            .order_by(CommunityPost.id.desc())
        )
        rows = result.all()

    res = []
    for post, user in rows:
        author = "Player"
        if user:
            author = user.full_name or user.username or "Player"
        res.append({
            "id": post.id,
            "user_id": post.user_id,
            "author": author,
            "content": post.content,
            "image_url": post.image_url,
            "likes_count": post.likes_count,
            "comments_count": post.comments_count,
            "created_at": post.created_at.strftime("%Y-%m-%d %H:%M") if post.created_at else "Just now"
        })
    return res

@router.post("/")
async def create_post(
    post_in: PostCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user)
):
    user = await resolve_user_from_claims(db, current_user)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user account not found.",
        )

    post = CommunityPost(
        user_id=user.id,
        content=post_in.content,
        image_url=post_in.image_url,
        likes_count=0,
        comments_count=0
    )
    db.add(post)
    await db.commit()
    await db.refresh(post)

    author = user.full_name or user.email or f"Player {user.id}"
    post_payload = {
        "type": "new_post",
        "id": post.id,
        "author": author,
        "role": "Active Player",
        "avatar": "https://images.unsplash.com/photo-1535713875002-d1d0cf377fde?w=100",
        "time": "Just now",
        "content": post.content,
        "image": post.image_url or "https://images.unsplash.com/photo-1529900748604-07564a03e7a6?w=800",
        "likes": 0,
        "isLiked": False,
        "comments": 0
    }
    await ws_manager.broadcast("community", post_payload)

    return post

@router.post("/{post_id}/like")
async def like_post(
    post_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = await resolve_user_from_claims(db, current_user)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user account not found.",
        )

    result = await db.execute(select(CommunityPost).filter(CommunityPost.id == post_id))
    post = result.scalar_one_or_none()
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")
    post.likes_count = (post.likes_count or 0) + 1
    await db.commit()

    await ws_manager.broadcast("community", {
        "type": "post_liked",
        "post_id": post_id,
        "user_id": user.id,
        "likes": post.likes_count
    })

    return {"message": "Liked!", "likes_count": post.likes_count}


class CommentCreate(BaseModel):
    author: Optional[str] = None
    comment: str


@router.post("/{post_id}/comments")
async def add_post_comment(
    post_id: int,
    comment_in: CommentCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = await resolve_user_from_claims(db, current_user)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user account not found.",
        )

    clean_comment = (comment_in.comment or "").strip()
    if not clean_comment:
        raise HTTPException(status_code=400, detail="Comment text cannot be empty.")

    result = await db.execute(select(CommunityPost).filter(CommunityPost.id == post_id))
    post = result.scalar_one_or_none()
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")
    post.comments_count = (post.comments_count or 0) + 1
    await db.commit()

    author = _canonical_sender_name(user)
    payload = {
        "type": "post_comment",
        "post_id": post_id,
        "user_id": user.id,
        "author": author,
        "comment": clean_comment,
        "comments_count": post.comments_count,
        "time": "Just now",
    }
    await ws_manager.broadcast("community", payload)
    return payload


# --- Direct 1-on-1 Friend Chat Endpoints ---

_GENERIC_USER_HANDLES = {"user", "player", "null", "none", "me"}


_UID_PART_RE = re.compile(r"^u([0-9]+)$")


def _norm_chat_handle(value: Optional[str]) -> str:
    return "".join(c for c in (value or "").lower() if c.isalnum())


def _parse_uid_part(part: str) -> Optional[int]:
    m = _UID_PART_RE.fullmatch((part or "").strip().lower())
    if not m:
        return None
    val = int(m.group(1))
    return val if val > 0 else None


def _user_chat_handles(user: User) -> set[str]:
    handles: set[str] = {str(user.id), f"u{user.id}", f"player{user.id}"}
    raw_name = (user.full_name or "").strip()
    if raw_name and raw_name.lower() not in _GENERIC_USER_HANDLES:
        norm_name = _norm_chat_handle(raw_name)
        if norm_name:
            handles.add(norm_name)
    if user.email and "@" in user.email:
        email_prefix = _norm_chat_handle(user.email.split("@")[0])
        if email_prefix:
            handles.add(email_prefix)
    return handles


def _canonical_sender_name(user: User) -> str:
    raw_name = (user.full_name or "").strip()
    if raw_name and raw_name.lower() not in _GENERIC_USER_HANDLES:
        return raw_name
    if user.email and "@" in user.email:
        prefix = user.email.split("@")[0].strip()
        if prefix:
            return prefix
    return f"Player {user.id}"


def canonicalize_room_id(raw_room: str) -> tuple[str, str]:
    """
    Returns (canonical_room, reverse_room).
    Supports unique user-ID rooms ('dm_u25_u10' -> 'dm_u10_u25') and legacy handle rooms.
    """
    clean = raw_room.replace("chat_", "").strip()
    parts = clean.split("_")
    if len(parts) >= 3 and parts[0].lower() == "dm":
        p1 = _norm_chat_handle(parts[1])
        p2 = _norm_chat_handle(parts[2])
        uid1 = _parse_uid_part(p1)
        uid2 = _parse_uid_part(p2)
        if uid1 is not None and uid2 is not None:
            low, high = (uid1, uid2) if uid1 <= uid2 else (uid2, uid1)
            return f"dm_u{low}_u{high}", f"dm_u{high}_u{low}"
        sorted_p = sorted([p1, p2])
        canon = f"dm_{sorted_p[0]}_{sorted_p[1]}"
        rev = f"dm_{sorted_p[1]}_{sorted_p[0]}"
        return canon, rev
    return clean, clean


def _parse_dm_room(raw_room: str) -> tuple[str, str, str, str, str]:
    clean = (raw_room or "").replace("chat_", "").strip()
    parts = clean.split("_")
    if len(parts) != 3 or parts[0].lower() != "dm":
        raise HTTPException(status_code=400, detail="Invalid direct chat room identifier.")
    h1 = _norm_chat_handle(parts[1])
    h2 = _norm_chat_handle(parts[2])
    if not h1 or not h2:
        raise HTTPException(status_code=400, detail="Invalid direct chat room participants.")
    uid1 = _parse_uid_part(h1)
    uid2 = _parse_uid_part(h2)
    if uid1 is not None and uid2 is not None:
        if uid1 == uid2:
            raise HTTPException(status_code=400, detail="Direct chat requires two distinct users.")
        low, high = (uid1, uid2) if uid1 <= uid2 else (uid2, uid1)
        canon = f"dm_u{low}_u{high}"
        rev = f"dm_u{high}_u{low}"
        return clean, canon, rev, f"u{low}", f"u{high}"
    canon, rev = canonicalize_room_id(clean)
    sorted_p = sorted([h1, h2])
    return clean, canon, rev, sorted_p[0], sorted_p[1]


def _extract_dm_uid_pair(p0: str, p1: str) -> Optional[tuple[int, int]]:
    u0 = _parse_uid_part(p0)
    u1 = _parse_uid_part(p1)
    if u0 is not None and u1 is not None:
        return (u0, u1)
    return None


def _is_user_authorized_for_room(
    user: User, p0: str, p1: str, existing_rows: Optional[List[DirectMessage]] = None
) -> bool:
    uid_pair = _extract_dm_uid_pair(p0, p1)
    if uid_pair is not None:
        return user.id in uid_pair

    handles = _user_chat_handles(user)
    if existing_rows:
        both_ids_rows = [
            m for m in existing_rows if m.sender_id is not None and m.recipient_id is not None
        ]
        if both_ids_rows:
            known_ids = {m.sender_id for m in both_ids_rows} | {
                m.recipient_id for m in both_ids_rows
            }
            return user.id in known_ids
        partial_ids = {
            int(m.sender_id) for m in existing_rows if m.sender_id is not None
        } | {
            int(m.recipient_id) for m in existing_rows if m.recipient_id is not None
        }
        if user.id in partial_ids:
            return True
        if len(partial_ids) >= 2:
            return False
    return p0 in handles or p1 in handles


async def _find_users_matching_handle(
    db: AsyncSession,
    handle: str,
    *,
    exclude_user_id: Optional[int] = None,
) -> List[User]:
    norm = _norm_chat_handle(handle)
    if not norm:
        return []
    uid = _parse_uid_part(norm)
    if uid is not None:
        res = await db.execute(select(User).filter(User.id == uid))
        u = res.scalar_one_or_none()
        if u and (exclude_user_id is None or u.id != exclude_user_id):
            return [u]
        return []

    users_res = await db.execute(select(User))
    matches: List[User] = []
    for cand in users_res.scalars().all():
        if exclude_user_id is not None and cand.id == exclude_user_id:
            continue
        if norm in _user_chat_handles(cand):
            matches.append(cand)
    return matches


class DirectMessageIn(BaseModel):
    room_id: str
    sender_name: Optional[str] = None
    text: str
    sender_id: Optional[int] = None
    recipient_id: Optional[int] = None


@router.get("/chat/conversations")
@router.get("/chat/my-chats")
async def get_conversations(
    username: Optional[str] = None,
    user_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Retrieve active 1-on-1 conversations strictly for the authenticated user.
    """
    user = await resolve_user_from_claims(db, current_user)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user account not found.",
        )

    handles = _user_chat_handles(user)
    filters = [
        DirectMessage.sender_id == user.id,
        DirectMessage.recipient_id == user.id,
    ]
    for h in handles:
        if len(h) >= 2:
            filters.append(DirectMessage.room_id.ilike(f"dm_{h}_%"))
            filters.append(DirectMessage.room_id.ilike(f"%_{h}"))
            filters.append(DirectMessage.room_id.ilike(f"chat_dm_{h}_%"))

    stmt = (
        select(DirectMessage)
        .filter(or_(*filters))
        .order_by(DirectMessage.id.desc())
        .limit(200)
    )
    result = await db.execute(stmt)
    rows = result.scalars().all()

    conversations = {}
    partner_ids_to_lookup: set[int] = set()
    for m in rows:
        try:
            _, canon_room, _, p0, p1 = _parse_dm_room(m.room_id)
        except HTTPException:
            continue

        if not _is_user_authorized_for_room(user, p0, p1, [m]):
            continue

        uid_pair = _extract_dm_uid_pair(p0, p1)
        if uid_pair is None and (m.sender_id is None or m.recipient_id is None):
            user_side = p0 if p0 in handles else p1
            if len(await _find_users_matching_handle(db, user_side)) > 1:
                continue

        if canon_room not in conversations:
            partner_id = None
            if uid_pair is not None:
                partner_id = uid_pair[1] if uid_pair[0] == user.id else uid_pair[0]
            elif m.sender_id is not None and m.recipient_id is not None:
                partner_id = m.recipient_id if m.sender_id == user.id else m.sender_id
            if partner_id is not None:
                partner_ids_to_lookup.add(int(partner_id))

            partner_username = p1 if p0 in handles else p0
            partner_name = (
                partner_username.capitalize()
                if partner_username.isalnum()
                else partner_username
            )

            conversations[canon_room] = {
                "id": m.id,
                "partner_id": partner_id,
                "room_id": canon_room,
                "name": partner_name,
                "username": partner_username,
                "role": "Community Player",
                "avatar": "https://images.unsplash.com/photo-1535713875002-d1d0cf377fde?w=100",
                "lastMsg": m.message,
                "time": m.created_at.strftime("%I:%M %p") if m.created_at else "Just now",
                "unread": 0,
                "isOnline": True,
                "status": "Online",
            }

    if partner_ids_to_lookup:
        partners_res = await db.execute(
            select(User).filter(User.id.in_(partner_ids_to_lookup))
        )
        partners_by_id = {u.id: u for u in partners_res.scalars().all()}
        for conv in conversations.values():
            pid = conv.get("partner_id")
            partner_user = partners_by_id.get(pid) if pid is not None else None
            if partner_user is not None:
                conv["name"] = _canonical_sender_name(partner_user)
                conv["username"] = _norm_chat_handle(conv["name"]) or f"u{partner_user.id}"

    return list(conversations.values())


@router.get("/chat/{room_id}/messages")
async def get_direct_messages(
    room_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Retrieve chat history for a 1-on-1 friend conversation room (participants only)."""
    user = await resolve_user_from_claims(db, current_user)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user account not found.",
        )

    clean_room, canon_room, rev_room, p0, p1 = _parse_dm_room(room_id)

    result = await db.execute(
        select(DirectMessage)
        .filter(
            (DirectMessage.room_id == canon_room)
            | (DirectMessage.room_id == rev_room)
            | (DirectMessage.room_id == clean_room)
            | (DirectMessage.room_id == f"chat_{clean_room}")
        )
        .order_by(DirectMessage.id.asc())
        .limit(150)
    )
    rows = result.scalars().all()

    if not _is_user_authorized_for_room(user, p0, p1, rows):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: You are not a participant in this conversation.",
        )

    if _extract_dm_uid_pair(p0, p1) is None and rows:
        both_ids_rows = [
            m for m in rows if m.sender_id is not None and m.recipient_id is not None
        ]
        if not both_ids_rows:
            partial_ids = {
                int(m.sender_id) for m in rows if m.sender_id is not None
            } | {
                int(m.recipient_id) for m in rows if m.recipient_id is not None
            }
            if user.id not in partial_ids:
                user_handles = _user_chat_handles(user)
                caller_handle = p0 if p0 in user_handles else p1
                if len(await _find_users_matching_handle(db, caller_handle)) > 1:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Forbidden: Ambiguous handle cannot access this conversation.",
                    )

    return [
        {
            "id": m.id,
            "room_id": m.room_id,
            "sender_id": m.sender_id,
            "recipient_id": m.recipient_id,
            "sender": m.sender_name,
            "sender_name": m.sender_name,
            "text": m.message,
            "time": m.created_at.strftime("%I:%M %p") if m.created_at else "Just now",
            "timestamp": m.created_at.isoformat() if m.created_at else None,
        }
        for m in rows
    ]


@router.post("/chat/send")
async def send_direct_message(
    msg_in: DirectMessageIn,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Save direct chat message with server-enforced sender identity and room authorization."""
    user = await resolve_user_from_claims(db, current_user)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user account not found.",
        )

    clean_text = (msg_in.text or "").strip()
    if not clean_text:
        raise HTTPException(status_code=400, detail="Message text cannot be empty.")

    clean_room, canon_room, rev_room, p0, p1 = _parse_dm_room(msg_in.room_id)

    existing_res = await db.execute(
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
    existing_rows = existing_res.scalars().all()

    if not _is_user_authorized_for_room(user, p0, p1, existing_rows):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: You are not authorized to send messages to this room.",
        )

    uid_pair = _extract_dm_uid_pair(p0, p1)
    verified_recipient_id = msg_in.recipient_id
    if uid_pair is not None:
        other_uid = uid_pair[1] if uid_pair[0] == user.id else uid_pair[0]
        if verified_recipient_id is not None and int(verified_recipient_id) != other_uid:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Recipient does not match direct chat room participants.",
            )
        verified_recipient_id = other_uid

    if verified_recipient_id is not None:
        rec_res = await db.execute(select(User).filter(User.id == verified_recipient_id))
        recipient = rec_res.scalar_one_or_none()
        if not recipient:
            raise HTTPException(status_code=404, detail="Recipient user not found.")
        if uid_pair is None:
            rec_handles = _user_chat_handles(recipient)
            if not (rec_handles & {p0, p1}):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Recipient does not match direct chat room participants.",
                )
    else:
        both_ids_rows = [
            m for m in existing_rows if m.sender_id is not None and m.recipient_id is not None
        ]
        if both_ids_rows:
            known_ids = ({m.sender_id for m in both_ids_rows} | {m.recipient_id for m in both_ids_rows}) - {user.id}
            if len(known_ids) == 1:
                verified_recipient_id = int(next(iter(known_ids)))
        else:
            # Resolve unambiguous legacy handle recipient; never deliver to colliding names/emails
            user_handles = _user_chat_handles(user)
            other_handle = p1 if p0 in user_handles else p0
            caller_matches = await _find_users_matching_handle(db, p0 if other_handle == p1 else p1)
            if len(caller_matches) > 1:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Ambiguous conversation handle. Use unique user IDs or provide recipient_id.",
                )
            other_matches = await _find_users_matching_handle(
                db, other_handle, exclude_user_id=user.id
            )
            if len(other_matches) > 1:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Multiple users match this recipient handle; provide recipient_id or use a user-ID room.",
                )
            if len(other_matches) == 1:
                verified_recipient_id = other_matches[0].id

    sender = _canonical_sender_name(user)

    dm = DirectMessage(
        room_id=canon_room,
        sender_id=user.id,
        recipient_id=verified_recipient_id,
        sender_name=sender,
        message=clean_text,
        created_at=datetime.utcnow()
    )
    db.add(dm)
    await db.commit()
    await db.refresh(dm)

    payload = {
        "id": dm.id,
        "room_id": canon_room,
        "sender_id": dm.sender_id,
        "recipient_id": dm.recipient_id,
        "sender": dm.sender_name,
        "sender_name": dm.sender_name,
        "text": dm.message,
        "time": dm.created_at.strftime("%I:%M %p"),
        "timestamp": dm.created_at.isoformat(),
    }

    # Broadcast strictly to authorized room and verified participant IDs only
    await ws_manager.broadcast(canon_room, payload)
    await ws_manager.broadcast(f"chat_{canon_room}", payload)
    if rev_room != canon_room:
        await ws_manager.broadcast(rev_room, payload)
        await ws_manager.broadcast(f"chat_{rev_room}", payload)

    participant_ids = {user.id}
    if verified_recipient_id is not None:
        participant_ids.add(int(verified_recipient_id))

    await ws_manager.broadcast_to_users("chat_inbox", participant_ids, payload)
    for pid in participant_ids:
        await ws_manager.broadcast(f"inbox_user_{pid}", payload)

    return payload


