import math
import re
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from typing import List, Optional

from app.db.session import get_db
from app.db.models import User, FCMToken, Wallet, WalletTransaction, Referral
from app.schemas.schemas import (
    User as UserSchema, UserCreate, UserUpdate, FCMTokenCreate, FCMToken as FCMTokenSchema,
    UserUpdateRole, WalletResponse, WalletTransactionResponse, ReferralResponse
)
from app.core.security import (
    get_current_user,
    get_verified_firebase_user,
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
        query = await db.execute(select(User).filter(User.phone == phone_clean))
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
        
    # Check if token already exists for this user
    token_result = await db.execute(
        select(FCMToken).filter(FCMToken.user_id == db_user.id, FCMToken.token == fcm_data.token)
    )
    existing_token = token_result.scalar_one_or_none()
    
    if existing_token:
        return existing_token
        
    # Optional: If token exists for ANOTHER user, we might want to delete it or update it.
    # For now, just create a new record.
    new_token = FCMToken(user_id=db_user.id, token=fcm_data.token)
    db.add(new_token)
    await db.commit()
    await db.refresh(new_token)
    return new_token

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

    wallet = Wallet(user_id=new_user.id, balance=500.0, coins=100)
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
        existing = await db.execute(select(User).filter(User.email == new_email, User.id != user.id))
        if existing.scalar_one_or_none():
            raise HTTPException(status_code=409, detail="Email is already in use.")
        update_data["email"] = new_email
    if "phone" in update_data and update_data["phone"] is not None:
        new_phone = update_data["phone"].strip()
        if new_phone:
            existing_phone = await db.execute(select(User).filter(User.phone == new_phone, User.id != user.id))
            if existing_phone.scalar_one_or_none():
                raise HTTPException(status_code=409, detail="Phone number is already in use.")
        update_data["phone"] = new_phone or None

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
    """Delete current authenticated user account."""
    user = await resolve_user_from_claims(db, current_user)
    
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
        
    await db.delete(user)
    await db.commit()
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
        wallet = Wallet(user_id=user.id, balance=500.0, coins=120)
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
    if not math.isfinite(amount) or amount <= 0 or amount > 100000:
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
        wallet = Wallet(user_id=recipient_id, balance=500.0 + amount, coins=120)
        db.add(wallet)
    else:
        wallet.balance += amount
        db.add(wallet)

    tx_title = (reason or "").strip() or "Admin Wallet Credit"
    transaction = WalletTransaction(
        user_id=recipient_id,
        title=tx_title,
        amount=amount,
        transaction_type="credit",
    )
    db.add(transaction)
    await db.commit()
    await db.refresh(wallet)

    wallet_event = {
        "type": "wallet_updated",
        "balance": wallet.balance,
        "coins": wallet.coins,
        "transaction": {
            "title": transaction.title,
            "amount": transaction.amount,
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



