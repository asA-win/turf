import asyncio
from decimal import Decimal, ROUND_HALF_UP
import re
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import delete, func, update
from typing import List, Optional

import firebase_admin
from firebase_admin import auth as firebase_auth

from app.db.session import get_db
from app.db.models import (
    AdminAuditLog,
    Booking,
    CommunityPost,
    DirectMessage,
    FCMToken,
    Favorite,
    Match,
    MatchParticipant,
    OTPCode,
    ParkingReservation,
    Referral,
    Review,
    Slot,
    StockHolding,
    Team,
    TeamMember,
    Tournament,
    TournamentRegistration,
    Turf,
    User,
    Wallet,
    WalletTransaction,
)
from app.schemas.schemas import (
    User as UserSchema, UserCreate, UserUpdate, FCMTokenCreate, FCMToken as FCMTokenSchema,
    UserUpdateRole, WalletResponse, WalletTransactionResponse, ReferralResponse
)
from app.core.security import (
    get_current_user,
    get_verified_firebase_user,
    normalize_phone_e164,
    phone_lookup_candidates,
    resolve_user_from_claims,
)
from app.core.websocket_manager import ws_manager
import logging

logger = logging.getLogger(__name__)

router = APIRouter()

async def get_db_user(db: AsyncSession, firebase_uid: Optional[str]) -> Optional[User]:
    if not firebase_uid:
        return None
    result = await db.execute(select(User).filter(User.firebase_uid == firebase_uid))
    return result.scalar_one_or_none()

@router.get("/check-availability")
async def check_availability(
    email: Optional[str] = None,
    phone: Optional[str] = None,
    db: AsyncSession = Depends(get_db)
):
    """Real-time validation endpoint for signup form checking email/phone existence."""
    if email:
        email_clean = email.strip().lower()
        query = await db.execute(select(User).filter(User.email == email_clean))
        if query.scalar_one_or_none():
            return {"available": False, "field": "email", "message": "Email is already registered"}
    if phone:
        phone_clean = phone.strip()
        try:
            phone_candidates = phone_lookup_candidates(phone_clean)
        except ValueError:
            phone_candidates = [phone_clean, phone_clean.replace(" ", "")]
        query = await db.execute(
            select(User).filter(
                User.phone.in_(phone_candidates)
                | func.replace(User.phone, " ", "").in_(phone_candidates)
            )
        )
        if query.scalar_one_or_none():
            return {"available": False, "field": "phone", "message": "Phone number is already registered"}
    return {"available": True, "message": "Available"}

@router.get("/search")
async def search_users(
    q: Optional[str] = "",
    query: Optional[str] = Query(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Search platform players by display name for authenticated community messaging.
    Never exposes raw email, phone, role, or account identifiers.
    """
    caller = await resolve_user_from_claims(db, current_user)
    if not caller:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )

    effective_q = (q if q else query) or ""
    clean_q = effective_q.strip().lstrip("@").strip()

    if clean_q:
        term = f"%{clean_q}%"
        result = await db.execute(
            select(User)
            .filter(User.full_name.ilike(term))
            .limit(25)
        )
    else:
        result = await db.execute(select(User).limit(25))

    users = result.scalars().all()
    out = []

    for u in users:
        raw_name = (u.full_name or "").strip()
        if raw_name and raw_name.lower() not in {"user", "player", "null", "none"}:
            display_name = raw_name
            normalized_handle = re.sub(r"[^a-z0-9._-]+", "", raw_name.lower())
            username = normalized_handle or f"player_{u.id}"
        else:
            display_name = f"Player {u.id}"
            username = f"player_{u.id}"

        out.append({
            "id": u.id,
            "name": display_name,
            "full_name": display_name,
            "username": username,
            "avatar": "https://images.unsplash.com/photo-1535713875002-d1d0cf377fde?w=100",
            "is_online": True,
            "status": "Active player",
        })

    return out

@router.get("/", response_model=List[UserSchema])
async def read_users(
    skip: int = 0,
    limit: int = 100,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user)
):
    # Check if current user is admin
    db_user = await resolve_user_from_claims(db, current_user)
    if not db_user or db_user.role != "admin":
        raise HTTPException(status_code=403, detail="Not enough permissions")
        
    result = await db.execute(select(User).offset(skip).limit(limit))
    return result.scalars().all()

@router.patch("/{user_id}/role", response_model=UserSchema)
async def update_user_role(
    user_id: int,
    role_update: UserUpdateRole,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user)
):
    # Check if current user is admin
    admin_user = await resolve_user_from_claims(db, current_user)
    if not admin_user or admin_user.role != "admin":
        raise HTTPException(status_code=403, detail="Not enough permissions")

    target_role = (role_update.role or "").strip().lower()
    if target_role not in ("user", "owner", "admin"):
        raise HTTPException(status_code=400, detail="Invalid role. Must be user, owner, or admin.")
        
    result = await db.execute(select(User).filter(User.id == user_id))
    db_user = result.scalar_one_or_none()
    
    if not db_user:
        raise HTTPException(status_code=404, detail="User not found")
        
    db_user.role = target_role
    db.add(db_user)
    await db.commit()
    await db.refresh(db_user)

    role_event = {
        "type": "user_role_updated",
        "user_id": db_user.id,
        "role": target_role,
    }
    await ws_manager.send_to_user(db_user.id, role_event)
    await ws_manager.broadcast_booking_update(role_event, target_user_ids=[db_user.id])
    return db_user

@router.post("/fcm-token", response_model=FCMTokenSchema)
async def register_fcm_token(
    fcm_data: FCMTokenCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user)
):
    db_user = await resolve_user_from_claims(db, current_user)
    if not db_user:
        raise HTTPException(status_code=404, detail="User not found")

    clean_token = (fcm_data.token or "").strip()
    if len(clean_token) < 10 or any(ch.isspace() for ch in clean_token):
        raise HTTPException(status_code=400, detail="Invalid FCM registration token")

    # Look up globally by unique token so shared devices rebind safely without IntegrityError
    token_result = await db.execute(
        select(FCMToken).filter(FCMToken.token == clean_token)
    )
    existing_token = token_result.scalar_one_or_none()

    if existing_token:
        if existing_token.user_id != db_user.id:
            existing_token.user_id = db_user.id
            db.add(existing_token)
            await db.commit()
            await db.refresh(existing_token)
        return existing_token

    new_token = FCMToken(user_id=db_user.id, token=clean_token)
    db.add(new_token)
    try:
        await db.commit()
        await db.refresh(new_token)
        return new_token
    except IntegrityError:
        await db.rollback()
        retry_res = await db.execute(
            select(FCMToken).filter(FCMToken.token == clean_token)
        )
        raced_token = retry_res.scalar_one_or_none()
        if raced_token is None:
            raise HTTPException(status_code=500, detail="Failed to register FCM token")
        if raced_token.user_id != db_user.id:
            raced_token.user_id = db_user.id
            db.add(raced_token)
            await db.commit()
            await db.refresh(raced_token)
        return raced_token


@router.delete("/fcm-token")
async def unregister_fcm_token(
    token: Optional[str] = Query(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Remove an FCM token (or all tokens for the current user) on logout."""
    db_user = await resolve_user_from_claims(db, current_user)
    if not db_user:
        raise HTTPException(status_code=404, detail="User not found")

    stmt = delete(FCMToken).where(FCMToken.user_id == db_user.id)
    if token is not None and token.strip():
        stmt = stmt.where(FCMToken.token == token.strip())
    await db.execute(stmt)
    await db.commit()
    return {"success": True}

@router.get("/me", response_model=UserSchema)
async def read_user_me(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user)
):
    user = await resolve_user_from_claims(db, current_user)
    if user is None:
        logger.warning(
            f"read_user_me: User not found in DB for user_id={current_user.get('user_id')}, "
            f"uid={current_user.get('uid')}, email={current_user.get('email')}"
        )
        raise HTTPException(status_code=404, detail="User not found")
    return user

@router.post("/", response_model=UserSchema)
async def create_user(
    user: UserCreate,
    db: AsyncSession = Depends(get_db),
    firebase_claims: dict = Depends(get_verified_firebase_user),
):
    """Register a new customer account bound strictly to an authenticated Firebase identity."""
    token_uid = str(firebase_claims.get("uid") or firebase_claims.get("sub") or "").strip()
    if not token_uid:
        raise HTTPException(status_code=401, detail="Invalid Firebase identity.")

    if user.firebase_uid and user.firebase_uid.strip() != token_uid:
        raise HTTPException(status_code=403, detail="firebase_uid does not match authenticated Firebase identity.")

    token_email = firebase_claims.get("email")
    token_phone = firebase_claims.get("phone_number")

    if token_email:
        if firebase_claims.get("email_verified") is not True:
            raise HTTPException(status_code=403, detail="Verified Firebase email is required for registration.")
        clean_token_email = str(token_email).strip().lower()
        if user.email and user.email.strip() and user.email.strip().lower() != clean_token_email:
            raise HTTPException(status_code=403, detail="Email does not match authenticated Firebase identity.")
        effective_email = clean_token_email
    else:
        if not token_phone or not str(token_phone).strip():
            raise HTTPException(status_code=403, detail="Verified Firebase email or phone identity is required.")
        placeholder_email = f"{token_uid}@placeholder.com".lower()
        if user.email and user.email.strip() and user.email.strip().lower() != placeholder_email:
            raise HTTPException(status_code=403, detail="Email does not match authenticated Firebase identity.")
        effective_email = placeholder_email

    if token_phone:
        clean_token_phone = str(token_phone).strip()
        if user.phone and user.phone.strip() and user.phone.strip() != clean_token_phone:
            raise HTTPException(status_code=403, detail="Phone number does not match authenticated Firebase identity.")
        clean_phone = clean_token_phone
    else:
        clean_phone = user.phone.strip() if user.phone and user.phone.strip() else None

    existing_uid = await db.execute(select(User).filter(User.firebase_uid == token_uid))
    if existing_uid.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="An account with this Firebase identity is already registered.")

    existing_email = await db.execute(select(User).filter(User.email == effective_email))
    if existing_email.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="This email is already registered.")

    if clean_phone:
        existing_phone = await db.execute(select(User).filter(User.phone == clean_phone))
        if existing_phone.scalar_one_or_none():
            raise HTTPException(status_code=409, detail="This phone number is already registered.")

    full_name = (user.full_name or firebase_claims.get("name") or "User").strip() or "User"
    new_user = User(
        firebase_uid=token_uid,
        email=effective_email,
        full_name=full_name,
        phone=clean_phone,
        hashed_password=None,
        role="user",
        owner_status="approved",
        is_verified=True,
        business_name=user.business_name,
        city=user.city,
    )
    db.add(new_user)
    await db.flush()

    wallet = Wallet(user_id=new_user.id, balance=0, coins=0)
    db.add(wallet)

    await db.commit()
    await db.refresh(new_user)

    public_name = (new_user.full_name or "").strip() or f"Player {new_user.id}"
    await ws_manager.broadcast("community", {
        "type": "new_user_joined",
        "user": {
            "id": new_user.id,
            "name": public_name,
        }
    })

    return new_user

@router.put("/me", response_model=UserSchema)
async def update_user_me(
    user_in: UserUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user)
):
    user = await resolve_user_from_claims(db, current_user)
    
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    
    update_data = user_in.model_dump(exclude_unset=True)
    if "email" in update_data and update_data["email"] is not None:
        new_email = update_data["email"].strip().lower()
        if not new_email or not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", new_email):
            raise HTTPException(status_code=400, detail="Please enter a valid email address.")
        existing = await db.execute(select(User).filter(User.email == new_email, User.id != user.id))
        if existing.scalar_one_or_none():
            raise HTTPException(status_code=409, detail="Email is already in use.")
        update_data["email"] = new_email
    if "phone" in update_data and update_data["phone"] is not None:
        raw_phone = update_data["phone"].strip()
        if raw_phone:
            try:
                new_phone = normalize_phone_e164(raw_phone)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            phone_candidates = phone_lookup_candidates(new_phone)
            existing_phone = await db.execute(
                select(User).filter(
                    (User.phone.in_(phone_candidates) | func.replace(User.phone, " ", "").in_(phone_candidates)),
                    User.id != user.id,
                )
            )
            if existing_phone.scalar_one_or_none():
                raise HTTPException(status_code=409, detail="Phone number is already in use.")
            update_data["phone"] = new_phone
        else:
            update_data["phone"] = None

    for key, value in update_data.items():
        setattr(user, key, value)
    
    db.add(user)
    await db.commit()
    await db.refresh(user)

    # Real-time WebSocket broadcast for live profile update
    await ws_manager.broadcast(f"user_{user.id}", {
        "type": "profile_updated",
        "user": {
            "id": user.id,
            "name": user.full_name,
            "email": user.email,
            "phone": user.phone,
        }
    })

    return user

@router.delete("/me")
async def delete_user_me(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user)
):
    """Delete current authenticated user account while safely cleaning dependencies and retaining operational records."""
    user = await resolve_user_from_claims(db, current_user)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    now = datetime.utcnow()

    # 1. Operational retention guard: block deletion while user has active upcoming confirmed bookings
    upcoming_booking_res = await db.execute(
        select(Booking.id)
        .join(Slot, Booking.slot_id == Slot.id)
        .filter(
            Booking.user_id == user.id,
            Booking.status == "confirmed",
            Slot.start_time > now,
        )
        .limit(1)
    )
    if upcoming_booking_res.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=409,
            detail="Cannot delete account with active upcoming bookings. Please cancel them first.",
        )

    # Guard for turf owners with active upcoming bookings at their owned venues
    owned_upcoming_res = await db.execute(
        select(Booking.id)
        .join(Turf, Booking.turf_id == Turf.id)
        .join(Slot, Booking.slot_id == Slot.id)
        .filter(
            Turf.owner_id == user.id,
            Booking.status == "confirmed",
            Slot.start_time > now,
        )
        .limit(1)
    )
    if owned_upcoming_res.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=409,
            detail="Cannot delete owner account while your venues have active upcoming bookings.",
        )

    user_id = user.id
    firebase_uid = user.firebase_uid
    user_email = user.email
    user_phone = user.phone

    # 2. Delete user-specific ephemeral/personal records & non-nullable join rows
    await db.execute(delete(FCMToken).where(FCMToken.user_id == user_id))
    await db.execute(delete(Favorite).where(Favorite.user_id == user_id))
    await db.execute(delete(Review).where(Review.user_id == user_id))
    await db.execute(delete(StockHolding).where(StockHolding.user_id == user_id))
    await db.execute(delete(TeamMember).where(TeamMember.user_id == user_id))
    await db.execute(
        update(TeamMember).where(TeamMember.invited_by == user_id).values(invited_by=None)
    )

    identifiers = [val for val in (user_email, user_phone) if val]
    if identifiers:
        await db.execute(delete(OTPCode).where(OTPCode.identifier.in_(identifiers)))

    # Decrement participant counts for non-completed matches before removing MatchParticipant rows
    mp_res = await db.execute(
        select(MatchParticipant.match_id).filter(MatchParticipant.user_id == user_id)
    )
    joined_match_ids = [row[0] for row in mp_res.all()]
    if joined_match_ids:
        matches_res = await db.execute(
            select(Match).filter(Match.id.in_(joined_match_ids))
        )
        for match_obj in matches_res.scalars().all():
            if (match_obj.status or "").lower() != "completed":
                match_obj.current_players_count = max(
                    0, int(match_obj.current_players_count or 0) - 1
                )
                db.add(match_obj)
    await db.execute(delete(MatchParticipant).where(MatchParticipant.user_id == user_id))

    # Release any temporary slot locks held by this user
    await db.execute(
        update(Slot)
        .where(Slot.locked_by == user_id)
        .values(locked_by=None, locked_until=None)
    )

    # 3. Retain operational, audit, and financial history safely without dangling/broken FKs
    await db.execute(
        update(Turf)
        .where(Turf.owner_id == user_id, Turf.status == "approved")
        .values(owner_id=None, status="suspended", rejection_reason="Owner account deleted")
    )
    await db.execute(
        update(Turf)
        .where(Turf.owner_id == user_id)
        .values(owner_id=None)
    )
    await db.execute(update(Booking).where(Booking.user_id == user_id).values(user_id=None))
    await db.execute(update(Wallet).where(Wallet.user_id == user_id).values(user_id=None))
    await db.execute(update(WalletTransaction).where(WalletTransaction.user_id == user_id).values(user_id=None))
    await db.execute(update(AdminAuditLog).where(AdminAuditLog.admin_id == user_id).values(admin_id=None))
    await db.execute(update(Tournament).where(Tournament.creator_id == user_id).values(creator_id=None))
    await db.execute(
        update(TournamentRegistration)
        .where(TournamentRegistration.user_id == user_id)
        .values(
            user_id=None,
            contact_phone="Deleted",
            contact_email=None,
            emergency_contact=None,
        )
    )
    await db.execute(update(Team).where(Team.captain_id == user_id).values(captain_id=None))
    await db.execute(update(Match).where(Match.creator_id == user_id).values(creator_id=None))
    await db.execute(update(CommunityPost).where(CommunityPost.user_id == user_id).values(user_id=None))
    await db.execute(
        update(ParkingReservation)
        .where(ParkingReservation.user_id == user_id, ParkingReservation.status == "reserved")
        .values(status="cancelled", user_id=None)
    )
    await db.execute(
        update(ParkingReservation)
        .where(ParkingReservation.user_id == user_id)
        .values(user_id=None)
    )
    await db.execute(update(Referral).where(Referral.referrer_id == user_id).values(referrer_id=None))
    await db.execute(
        update(DirectMessage)
        .where(DirectMessage.sender_id == user_id)
        .values(sender_id=None, sender_name="Deleted User")
    )
    await db.execute(
        update(DirectMessage)
        .where(DirectMessage.recipient_id == user_id)
        .values(recipient_id=None)
    )

    await db.delete(user)
    await db.commit()

    await ws_manager.disconnect_user(user_id, code=1008, reason="Account deleted")

    if (
        firebase_uid
        and not firebase_uid.startswith(("usr_", "own_", "admin_", "demo-"))
        and firebase_admin._apps
    ):
        try:
            await asyncio.to_thread(firebase_auth.delete_user, firebase_uid)
        except firebase_auth.UserNotFoundError:
            pass
        except Exception as exc:
            logger.warning(f"Failed to delete Firebase Auth record for user_id={user_id}: {type(exc).__name__}")

    return {"success": True, "message": "Account deleted successfully"}

@router.get("/wallet", response_model=WalletResponse)
async def get_user_wallet(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user)
):
    """Get persistent wallet balance and coins for authenticated user."""
    user = await resolve_user_from_claims(db, current_user)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    result = await db.execute(select(Wallet).filter(Wallet.user_id == user.id))
    wallet = result.scalar_one_or_none()
    if not wallet:
        wallet = Wallet(user_id=user.id, balance=0, coins=0)
        db.add(wallet)
        await db.commit()
        await db.refresh(wallet)
    return wallet

@router.post("/wallet/add-money", response_model=WalletResponse)
async def add_wallet_money(
    amount: float,
    target_user_id: Optional[int] = None,
    reason: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Credit user wallet only with platform administrator authorization until gateway verification is active."""
    actor = await resolve_user_from_claims(db, current_user)
    if not actor:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )
    if actor.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Direct wallet top-up is disabled until verified payment gateway checkout is active; administrator authorization is required.",
        )
    try:
        dec_amount = Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid amount.")
    if not dec_amount.is_finite() or dec_amount <= Decimal("0") or dec_amount > Decimal("100000"):
        raise HTTPException(
            status_code=400,
            detail="Amount must be between 0 and 100000.",
        )

    recipient_id = target_user_id if target_user_id is not None else actor.id
    if recipient_id != actor.id:
        target_res = await db.execute(select(User).filter(User.id == recipient_id))
        if not target_res.scalar_one_or_none():
            raise HTTPException(status_code=404, detail="Target user not found")

    result = await db.execute(select(Wallet).filter(Wallet.user_id == recipient_id))
    wallet = result.scalar_one_or_none()
    if not wallet:
        wallet = Wallet(user_id=recipient_id, balance=dec_amount, coins=0)
        db.add(wallet)
        new_balance = dec_amount
    else:
        current_bal = Decimal(str(wallet.balance or 0))
        new_balance = (current_bal + dec_amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        wallet.balance = new_balance
        db.add(wallet)

    tx_title = (reason or "").strip() or "Admin Wallet Credit"
    transaction = WalletTransaction(
        user_id=recipient_id,
        title=tx_title,
        amount=dec_amount,
        balance_after=new_balance,
        currency=wallet.currency or "INR",
        transaction_type="credit",
        status="completed",
        reference_type="admin_adjustment",
        reference_id=str(actor.id),
    )
    db.add(transaction)
    await db.commit()
    await db.refresh(wallet)

    wallet_event = {
        "type": "wallet_updated",
        "balance": float(wallet.balance),
        "coins": wallet.coins,
        "transaction": {
            "title": transaction.title,
            "amount": float(transaction.amount),
            "type": transaction.transaction_type,
        },
    }
    await ws_manager.send_to_user(recipient_id, wallet_event)
    await ws_manager.broadcast_booking_update(wallet_event, target_user_ids=[recipient_id])

    return wallet

@router.get("/wallet/transactions", response_model=List[WalletTransactionResponse])
async def get_wallet_transactions(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user)
):
    """Get wallet transaction history."""
    user = await resolve_user_from_claims(db, current_user)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    result = await db.execute(
        select(WalletTransaction)
        .filter(WalletTransaction.user_id == user.id)
        .order_by(WalletTransaction.created_at.desc())
    )
    return result.scalars().all()

@router.get("/referral", response_model=ReferralResponse)
async def get_user_referral(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user)
):
    """Get user referral link and rewards stats."""
    user = await resolve_user_from_claims(db, current_user)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    referral_code = f"TURF{user.id:04d}"
    result = await db.execute(select(Referral).filter(Referral.referrer_id == user.id))
    referrals = result.scalars().all()

    total_rewards = sum(r.reward_amount for r in referrals if r.status == "completed")
    return ReferralResponse(
        referral_code=referral_code,
        total_referred=len(referrals),
        total_rewards=total_rewards
    )



