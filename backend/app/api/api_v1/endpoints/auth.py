from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import case, desc, func, update
import asyncio
from contextlib import asynccontextmanager
import weakref
from datetime import datetime, timedelta
import hashlib
import hmac
import logging
import os
import re
import secrets
import urllib.parse
import urllib.request
import urllib.error
import json
import base64
from typing import Optional

from app.db.session import get_db
from app.db.models import User, OTPCode, Wallet, Turf
from app.schemas.schemas import (
    SendOTPRequest, VerifyOTPRequest, LoginRequest,
    ForgotPasswordRequest, ResetPasswordRequest, ChangePasswordRequest,
    AuthTokenResponse, User as UserSchema, RegisterOwnerRequest, RegisterUserRequest,
    OwnerApplicationUpdateRequest, OwnerApplicationResponse,
)
from app.core.config import settings
from app.core.security import (
    hash_password, verify_password, needs_rehash, create_access_token,
    get_current_user, require_db_user, resolve_user_from_claims,
    normalize_phone_e164, phone_lookup_candidates,
)
from app.core.websocket_manager import ws_manager

logger = logging.getLogger(__name__)

router = APIRouter()

_OTP_TTL_MINUTES = 5
_OTP_MAX_ATTEMPTS = 5
_OTP_LOCKOUT_MINUTES = 15
_OTP_SEND_COOLDOWN_SECONDS = 60
_PRODUCTION_ENVS = {"production", "prod", "staging"}
_SQLITE_OTP_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = (
    weakref.WeakKeyDictionary()
)


def _get_sqlite_otp_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _SQLITE_OTP_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _SQLITE_OTP_LOCKS[loop] = lock
    return lock


def _is_sqlite_session(db: AsyncSession) -> bool:
    try:
        bind = db.get_bind()
        return bind is not None and bind.dialect.name == "sqlite"
    except Exception:
        return False


@asynccontextmanager
async def _sqlite_critical_section(db: AsyncSession):
    if _is_sqlite_session(db):
        async with _get_sqlite_otp_lock():
            yield
    else:
        yield


def _is_production_runtime() -> bool:
    env = (os.getenv("ENVIRONMENT") or settings.ENVIRONMENT or "development").strip().lower()
    return env in _PRODUCTION_ENVS


def _is_dev_otp_allowed() -> bool:
    if _is_production_runtime():
        return False
    return os.getenv("ALLOW_DEV_OTP", "false").strip().lower() in ("true", "1", "yes")


def _has_sms_gateway_configured() -> bool:
    has_twilio = all(
        os.getenv(k) for k in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_PHONE_NUMBER")
    )
    has_fast2sms = bool(os.getenv("FAST2SMS_API_KEY"))
    return has_twilio or has_fast2sms


def _normalize_otp_identifier(raw_identifier: str) -> tuple[str, bool]:
    identifier = (raw_identifier or "").strip()
    if not identifier:
        raise HTTPException(status_code=400, detail="Phone number or email is required")

    if "@" in identifier:
        clean_email = identifier.lower()
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", clean_email):
            raise HTTPException(status_code=400, detail="Please enter a valid email address")
        return clean_email, True

    try:
        clean_phone = normalize_phone_e164(identifier)
    except ValueError:
        raise HTTPException(status_code=400, detail="Please enter a valid phone number (8 to 15 digits)")
    return clean_phone, False


def _generate_otp_code() -> str:
    return f"{secrets.randbelow(900000) + 100000}"


def _hash_otp_code(clean_identifier: str, purpose: str, code: str) -> str:
    key = (settings.SECRET_KEY or os.getenv("SECRET_KEY") or "").encode("utf-8")
    msg = f"{purpose}:{clean_identifier}:{code}".encode("utf-8")
    return "hmac-sha256$" + hmac.new(key, msg, hashlib.sha256).hexdigest()


def _verify_otp_digest(stored_digest: str, clean_identifier: str, purpose: str, submitted_code: str) -> bool:
    if not stored_digest or not stored_digest.startswith("hmac-sha256$"):
        return False
    expected = _hash_otp_code(clean_identifier, purpose, submitted_code)
    return hmac.compare_digest(stored_digest, expected)


async def _find_user_by_identifier(
    db: AsyncSession, clean_identifier: str, raw_identifier: str, is_email: bool
) -> Optional[User]:
    if is_email:
        res = await db.execute(select(User).filter(User.email == clean_identifier))
        return res.scalar_one_or_none()
    try:
        candidates = phone_lookup_candidates(clean_identifier)
    except ValueError:
        candidates = [c for c in {clean_identifier, raw_identifier.strip(), raw_identifier.strip().replace(" ", "")} if c]
    if raw_identifier.strip() and raw_identifier.strip() not in candidates:
        candidates.append(raw_identifier.strip())
    res = await db.execute(
        select(User).filter(
            User.phone.in_(candidates)
            | func.replace(User.phone, " ", "").in_(candidates)
        )
    )
    return res.scalar_one_or_none()


async def _ensure_not_locked(
    db: AsyncSession, clean_identifier: str, raw_identifier: str, purpose: str, now: datetime
) -> None:
    locked_q = await db.execute(
        select(OTPCode)
        .filter(
            (OTPCode.identifier == clean_identifier) | (OTPCode.identifier == raw_identifier),
            OTPCode.purpose == purpose,
            OTPCode.locked_until != None,
            OTPCode.locked_until > now,
        )
        .order_by(desc(OTPCode.locked_until))
        .limit(1)
    )
    if locked_q.scalar_one_or_none():
        raise HTTPException(
            status_code=429,
            detail="Too many failed verification attempts. Please wait before trying again.",
        )


async def _check_send_rate_limit(
    db: AsyncSession, clean_identifier: str, raw_identifier: str, purpose: str, now: datetime
) -> None:
    await _ensure_not_locked(db, clean_identifier, raw_identifier, purpose, now)
    cooldown_cutoff = now - timedelta(seconds=_OTP_SEND_COOLDOWN_SECONDS)
    recent_q = await db.execute(
        select(OTPCode)
        .filter(
            (OTPCode.identifier == clean_identifier) | (OTPCode.identifier == raw_identifier),
            OTPCode.purpose == purpose,
            OTPCode.created_at >= cooldown_cutoff,
        )
        .limit(1)
    )
    if recent_q.scalar_one_or_none():
        raise HTTPException(
            status_code=429,
            detail="Please wait 60 seconds before requesting another verification code.",
        )


async def _issue_otp_challenge_tx(
    db: AsyncSession, clean_identifier: str, raw_identifier: str, purpose: str, now: datetime
) -> tuple[OTPCode, str]:
    await db.execute(
        update(OTPCode)
        .where(
            (OTPCode.identifier == clean_identifier) | (OTPCode.identifier == raw_identifier),
            OTPCode.purpose == purpose,
            OTPCode.is_used == False,
        )
        .values(is_used=True)
    )

    code = _generate_otp_code()
    otp_record = OTPCode(
        identifier=clean_identifier,
        code=_hash_otp_code(clean_identifier, purpose, code),
        purpose=purpose,
        attempts=0,
        locked_until=None,
        created_at=now,
        expires_at=now + timedelta(minutes=_OTP_TTL_MINUTES),
        is_used=False,
    )
    db.add(otp_record)
    await db.commit()
    await db.refresh(otp_record)
    return otp_record, code


async def _issue_otp_challenge(
    db: AsyncSession, clean_identifier: str, raw_identifier: str, purpose: str, now: datetime
) -> tuple[OTPCode, str]:
    if _is_sqlite_session(db):
        async with _get_sqlite_otp_lock():
            return await _issue_otp_challenge_tx(db, clean_identifier, raw_identifier, purpose, now)
    return await _issue_otp_challenge_tx(db, clean_identifier, raw_identifier, purpose, now)


async def _verify_otp_challenge_tx(
    db: AsyncSession,
    clean_identifier: str,
    raw_identifier: str,
    purpose: str,
    submitted_code: str,
    now: datetime,
    is_sqlite: bool,
) -> OTPCode:
    await _ensure_not_locked(db, clean_identifier, raw_identifier, purpose, now)

    stmt = (
        select(OTPCode)
        .filter(
            (OTPCode.identifier == clean_identifier) | (OTPCode.identifier == raw_identifier),
            OTPCode.purpose == purpose,
            OTPCode.is_used == False,
        )
        .order_by(desc(OTPCode.created_at), desc(OTPCode.id))
        .limit(1)
    )
    if not is_sqlite:
        stmt = stmt.with_for_update()

    result = await db.execute(stmt)
    otp_record = result.scalar_one_or_none()

    if not otp_record or otp_record.expires_at < now:
        if otp_record and otp_record.expires_at < now:
            await db.execute(
                update(OTPCode)
                .where(OTPCode.id == otp_record.id, OTPCode.is_used == False)
                .values(is_used=True)
            )
            await db.commit()
        raise HTTPException(status_code=400, detail="Invalid or expired verification code")

    if (otp_record.locked_until and otp_record.locked_until > now) or (otp_record.attempts or 0) >= _OTP_MAX_ATTEMPTS:
        raise HTTPException(
            status_code=429,
            detail="Too many failed verification attempts. Please wait before trying again.",
        )

    if not _verify_otp_digest(otp_record.code, clean_identifier, purpose, submitted_code):
        next_attempts = func.coalesce(OTPCode.attempts, 0) + 1
        lock_ts = now + timedelta(minutes=_OTP_LOCKOUT_MINUTES)
        inc_stmt = (
            update(OTPCode)
            .where(
                OTPCode.id == otp_record.id,
                OTPCode.is_used == False,
                func.coalesce(OTPCode.attempts, 0) < _OTP_MAX_ATTEMPTS,
            )
            .values(
                attempts=next_attempts,
                locked_until=case(
                    (next_attempts >= _OTP_MAX_ATTEMPTS, lock_ts),
                    else_=OTPCode.locked_until,
                ),
                is_used=case(
                    (next_attempts >= _OTP_MAX_ATTEMPTS, True),
                    else_=OTPCode.is_used,
                ),
            )
            .returning(OTPCode.attempts, OTPCode.locked_until)
        )
        inc_row = (await db.execute(inc_stmt)).first()
        await db.commit()
        if inc_row is None:
            await _ensure_not_locked(db, clean_identifier, raw_identifier, purpose, now)
            raise HTTPException(status_code=400, detail="Invalid or expired verification code")
        if (inc_row[0] or 0) >= _OTP_MAX_ATTEMPTS:
            raise HTTPException(
                status_code=429,
                detail="Too many incorrect verification attempts. Please try again in 15 minutes.",
            )
        raise HTTPException(status_code=400, detail="Invalid or expired verification code")

    redeem_stmt = (
        update(OTPCode)
        .where(
            OTPCode.id == otp_record.id,
            OTPCode.is_used == False,
            OTPCode.expires_at >= now,
            func.coalesce(OTPCode.attempts, 0) < _OTP_MAX_ATTEMPTS,
            (OTPCode.locked_until == None) | (OTPCode.locked_until <= now),
        )
        .values(is_used=True)
    )
    redeem_res = await db.execute(redeem_stmt)
    await db.commit()
    if redeem_res.rowcount != 1:
        await _ensure_not_locked(db, clean_identifier, raw_identifier, purpose, now)
        raise HTTPException(status_code=400, detail="Invalid or expired verification code")
    await db.refresh(otp_record)
    return otp_record


async def _verify_otp_challenge(
    db: AsyncSession,
    clean_identifier: str,
    raw_identifier: str,
    purpose: str,
    submitted_code: str,
    now: datetime,
) -> OTPCode:
    is_sqlite = _is_sqlite_session(db)
    if is_sqlite:
        async with _get_sqlite_otp_lock():
            return await _verify_otp_challenge_tx(
                db, clean_identifier, raw_identifier, purpose, submitted_code, now, is_sqlite=True
            )
    return await _verify_otp_challenge_tx(
        db, clean_identifier, raw_identifier, purpose, submitted_code, now, is_sqlite=False
    )

async def dispatch_sms_to_phone(phone_number: str, otp_code: str) -> tuple[bool, str, Optional[str]]:
    """
    Deliver SMS to recipient phone number via configured SMS gateways:
    1. Twilio SMS (if TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_PHONE_NUMBER are set)
    2. Fast2SMS API (if FAST2SMS_API_KEY is set)
    Returns: (success: bool, gateway_name: str, error_detail: Optional[str])
    """
    msg = f"Your Turf verification code is: {otp_code}. Valid for {_OTP_TTL_MINUTES} minutes. Do not share this code."
    
    # 1. Twilio Gateway
    twilio_sid = os.getenv("TWILIO_ACCOUNT_SID")
    twilio_token = os.getenv("TWILIO_AUTH_TOKEN")
    twilio_from = os.getenv("TWILIO_PHONE_NUMBER")
    if twilio_sid and twilio_token and twilio_from:
        try:
            url = f"https://api.twilio.com/2010-04-01/Accounts/{twilio_sid}/Messages.json"
            data = urllib.parse.urlencode({
                "To": phone_number,
                "From": twilio_from,
                "Body": msg
            }).encode("utf-8")
            auth_header = "Basic " + base64.b64encode(f"{twilio_sid}:{twilio_token}".encode()).decode()
            req = urllib.request.Request(url, data=data, headers={"Authorization": auth_header})
            with urllib.request.urlopen(req, timeout=12) as resp:
                body = resp.read().decode('utf-8', errors='ignore')
                resp_json = json.loads(body) if body else {}
                sid = resp_json.get("sid", "sent")
                logger.info(f"[SMS TWILIO] Successfully queued SMS to {phone_number} (SID: {sid}): HTTP {resp.status}")
                return True, "twilio", None
        except urllib.error.HTTPError as http_err:
            raw_err = http_err.read().decode('utf-8', errors='ignore')
            err_msg = f"Twilio HTTP {http_err.code}"
            try:
                err_json = json.loads(raw_err)
                err_code = err_json.get("code")
                twilio_msg = err_json.get("message", "")
                if err_code == 21608:
                    err_msg = f"Twilio Trial Account: Phone number {phone_number} is unverified. Trial accounts can only send to verified caller IDs. Verify it in Twilio console or upgrade to a paid Twilio account."
                elif err_code == 21211:
                    err_msg = f"Twilio Error: Invalid phone number format ({phone_number})."
                elif err_code == 20003:
                    err_msg = "Twilio Error: Authentication failure. Please verify TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN."
                elif twilio_msg:
                    err_msg = f"Twilio Error [{err_code}]: {twilio_msg}"
            except Exception:
                err_msg = f"Twilio HTTP {http_err.code}: {raw_err[:200]}"
            logger.error(f"[SMS TWILIO ERROR] {err_msg}")
            return False, "twilio", err_msg
        except Exception as e:
            logger.error(f"[SMS TWILIO ERROR] Failed sending to {phone_number}: {e}")
            return False, "twilio", str(e)

    # 2. Fast2SMS Gateway
    fast2sms_key = os.getenv("FAST2SMS_API_KEY")
    if fast2sms_key:
        try:
            clean_digits = "".join(filter(str.isdigit, phone_number))
            if len(clean_digits) > 10:
                clean_digits = clean_digits[-10:]
            url = "https://www.fast2sms.com/dev/bulkV2"
            payload = json.dumps({
                "route": "otp",
                "variables_values": otp_code,
                "numbers": clean_digits
            }).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=payload,
                headers={
                    "authorization": fast2sms_key,
                    "Content-Type": "application/json"
                }
            )
            with urllib.request.urlopen(req, timeout=12) as resp:
                resp_body = resp.read().decode('utf-8', errors='ignore')
                resp_data = json.loads(resp_body) if resp_body else {}
                if resp_data.get("return") is True:
                    logger.info(f"[SMS FAST2SMS] Sent OTP to {phone_number}: HTTP {resp.status}")
                    return True, "fast2sms", None
                else:
                    msg_txt = ", ".join(resp_data.get("message", ["Fast2SMS delivery rejected"]))
                    return False, "fast2sms", f"Fast2SMS Error: {msg_txt}"
        except urllib.error.HTTPError as http_err:
            err_body = http_err.read().decode('utf-8', errors='ignore')
            return False, "fast2sms", f"Fast2SMS HTTP {http_err.code}: {err_body[:200]}"
        except Exception as e:
            logger.error(f"[SMS FAST2SMS ERROR] Failed sending to {phone_number}: {e}")
            return False, "fast2sms", str(e)

    # Check explicit non-production dev flag
    if _is_dev_otp_allowed():
        logger.info(f"[DEV MODE SMS LOG] Verification code generated for {phone_number} (No external SMS gateway configured)")
        return True, "dev_mode", None

    return False, "none", "SMS provider credentials not configured. Please set TWILIO_ACCOUNT_SID/TWILIO_AUTH_TOKEN/TWILIO_PHONE_NUMBER or FAST2SMS_API_KEY on the server."

@router.post("/send-otp")
async def send_otp(request: SendOTPRequest, db: AsyncSession = Depends(get_db)):
    """Generate, record, and dispatch a 6-digit real-time verification code."""
    raw_identifier = request.identifier.strip()
    clean_identifier, is_email = _normalize_otp_identifier(raw_identifier)

    if is_email:
        raise HTTPException(
            status_code=503,
            detail="Email OTP delivery is not available because no email provider is configured.",
        )

    if not _has_sms_gateway_configured() and not _is_dev_otp_allowed():
        raise HTTPException(
            status_code=503,
            detail="SMS delivery provider is not configured on the server.",
        )

    now = datetime.utcnow()
    await _check_send_rate_limit(db, clean_identifier, raw_identifier, "login", now)
    otp_record, code = await _issue_otp_challenge(db, clean_identifier, raw_identifier, "login", now)

    sms_sent, gateway, err_msg = await dispatch_sms_to_phone(clean_identifier, code)
    if not sms_sent:
        otp_record.is_used = True
        db.add(otp_record)
        await db.commit()
        status_code = 503 if gateway == "none" else 502
        raise HTTPException(status_code=status_code, detail=f"Failed to send SMS: {err_msg}")

    if gateway == "dev_mode" and _is_dev_otp_allowed():
        return {
            "success": True,
            "message": "Verification code generated (Dev Mode).",
            "dev_mode": True,
            "otp": code,
            "phone": clean_identifier,
            "expires_in": _OTP_TTL_MINUTES * 60,
        }

    return {
        "success": True,
        "message": f"Verification code sent via SMS to {clean_identifier}",
        "gateway": gateway,
        "phone": clean_identifier,
        "expires_in": _OTP_TTL_MINUTES * 60,
    }

@router.post("/verify-otp", response_model=AuthTokenResponse)
async def verify_otp(request: VerifyOTPRequest, db: AsyncSession = Depends(get_db)):
    """Verify submitted OTP code and authenticate or automatically register user."""
    raw_identifier = request.identifier.strip()
    clean_identifier, is_email = _normalize_otp_identifier(raw_identifier)
    code = request.code.strip()
    if not code:
        raise HTTPException(status_code=400, detail="Verification code is required")

    now = datetime.utcnow()
    is_sqlite = _is_sqlite_session(db)
    async with _sqlite_critical_section(db):
        await _verify_otp_challenge_tx(
            db, clean_identifier, raw_identifier, "login", code, now, is_sqlite=is_sqlite
        )

        user = await _find_user_by_identifier(db, clean_identifier, raw_identifier, is_email)

        if not user:
            clean_id = clean_identifier.replace("+", "").replace("@", "_").replace(".", "_")
            firebase_uid = f"usr_{clean_id}"
            email = clean_identifier if is_email else f"{clean_id}@turfapp.com"

            # OTP signup always creates a standard customer account (owner onboarding uses /auth/register-owner)
            user_role = "user"
            owner_status = "approved"
            full_name = f"User {clean_id[-4:]}" if len(clean_id) >= 4 else "Turf Player"

            user = User(
                firebase_uid=firebase_uid,
                email=email,
                phone=clean_identifier if not is_email else None,
                full_name=full_name,
                role=user_role,
                owner_status=owner_status,
                is_verified=True
            )
            db.add(user)
            await db.flush()

            # Initialize wallet with zero balance (no hardcoded credits)
            wallet = Wallet(user_id=user.id, balance=0, coins=0)
            db.add(wallet)
        else:
            user.is_verified = True
            db.add(user)

        await db.commit()
        await db.refresh(user)

    # Generate JWT
    token_payload = {
        "uid": user.firebase_uid,
        "user_id": user.id,
        "email": user.email,
        "name": user.full_name,
        "role": user.role,
        "owner_status": user.owner_status or "pending",
        "token_version": int(getattr(user, "token_version", 1) or 1),
    }
    access_token = create_access_token(token_payload)

    return AuthTokenResponse(
        access_token=access_token,
        token_type="bearer",
        user=user
    )

@router.post("/register", response_model=AuthTokenResponse)
async def register(request: RegisterUserRequest, db: AsyncSession = Depends(get_db)):
    """Customer registration with email, hashed password, and initial wallet setup."""
    clean_email = request.email.strip().lower()
    clean_phone: Optional[str] = None
    if request.phone and request.phone.strip():
        try:
            clean_phone = normalize_phone_e164(request.phone)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    clean_name = request.full_name.strip() if request.full_name else "User"
    password = request.password.strip()

    if not clean_email or not password:
        raise HTTPException(status_code=400, detail="Email and password are required")

    existing_res = await db.execute(select(User).filter(User.email == clean_email))
    if existing_res.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="This email is already registered. Please log in.")

    if clean_phone:
        phone_candidates = phone_lookup_candidates(clean_phone)
        existing_phone_res = await db.execute(
            select(User).filter(
                User.phone.in_(phone_candidates)
                | func.replace(User.phone, " ", "").in_(phone_candidates)
            )
        )
        if existing_phone_res.scalar_one_or_none():
            raise HTTPException(status_code=409, detail="This phone number is already registered. Please log in.")

    clean_id = clean_email.replace("@", "_").replace(".", "_")
    firebase_uid = f"usr_{clean_id}"
    existing_uid_res = await db.execute(select(User).filter(User.firebase_uid == firebase_uid))
    if existing_uid_res.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="This account is already registered. Please log in.")

    new_user = User(
        firebase_uid=firebase_uid,
        email=clean_email,
        full_name=clean_name,
        phone=clean_phone,
        hashed_password=hash_password(password),
        role="user",
        owner_status="approved",
        is_verified=True
    )
    db.add(new_user)
    await db.flush()

    wallet = Wallet(user_id=new_user.id, balance=0, coins=0)
    db.add(wallet)
    await db.commit()
    await db.refresh(new_user)

    token = create_access_token({
        "uid": new_user.firebase_uid,
        "user_id": new_user.id,
        "email": new_user.email,
        "name": new_user.full_name,
        "role": new_user.role,
        "owner_status": new_user.owner_status or "approved",
        "token_version": int(getattr(new_user, "token_version", 1) or 1),
    })
    return AuthTokenResponse(access_token=token, token_type="bearer", user=new_user)

@router.post("/register-owner", response_model=AuthTokenResponse)
async def register_owner(request: RegisterOwnerRequest, db: AsyncSession = Depends(get_db)):
    """Atomic registration for Turf Owner with user account, hashed password, and initial venue."""
    clean_email = request.email.strip().lower()
    raw_phone = request.phone.strip()
    clean_name = request.owner_name.strip()
    clean_biz = request.business_name.strip()
    password = request.password.strip()

    if not clean_email or not raw_phone or not password:
        raise HTTPException(status_code=400, detail="Business name, owner name, email, phone, and password are required")

    try:
        clean_phone = normalize_phone_e164(raw_phone)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    # Check if email already registered
    existing_email = await db.execute(select(User).filter(User.email == clean_email))
    if existing_email.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="This email address is already registered. Please sign in.")

    # Check if phone already registered
    phone_candidates = phone_lookup_candidates(clean_phone)
    existing_phone = await db.execute(
        select(User).filter(
            User.phone.in_(phone_candidates)
            | func.replace(User.phone, " ", "").in_(phone_candidates)
        )
    )
    if existing_phone.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="This mobile number is already registered. Please sign in.")

    # Create owner user
    uid = f"own_{datetime.utcnow().strftime('%Y%m%d%H%M%S')}_{clean_phone[-4:] if len(clean_phone) >= 4 else '0000'}"
    owner_user = User(
        firebase_uid=uid,
        email=clean_email,
        full_name=clean_name,
        business_name=clean_biz,
        city=request.city.strip() if request.city else "Bangalore",
        phone=clean_phone,
        hashed_password=hash_password(password),
        role="owner",
        owner_status="pending",
        is_verified=True
    )
    db.add(owner_user)
    await db.flush()

    # Initialize wallet with zero balance (no hardcoded credits)
    wallet = Wallet(user_id=owner_user.id, balance=0, coins=0)
    db.add(wallet)

    # Create initial Turf venue
    venue_name = request.turf_name.strip() if request.turf_name else f"{clean_biz} Arena"
    city = request.city.strip() if request.city else "Bangalore"
    turf = Turf(
        name=venue_name,
        location=f"{city}, India",
        price_per_hour=request.hourly_price if request.hourly_price and request.hourly_price > 0 else 1200.0,
        description=request.description if request.description else f"Official {clean_biz} sports arena with {request.surface_type} pitch, {request.amenities}.",
        sport_types=request.sports if request.sports else "Football, Cricket",
        amenities=request.amenities if request.amenities else "Floodlights, Parking, Changing Room, Drinking Water",
        turf_type=request.surface_type if request.surface_type else "FIFA Grade Artificial Turf",
        pitch_info=request.pitch_info if request.pitch_info else "Standard Match Pitch",
        image_url=request.image_url if request.image_url else "https://images.unsplash.com/photo-1529900245534-47fbf024b161?w=800",
        document_url=request.document_url,
        contact_phone=clean_phone,
        status="pending",
        owner_id=owner_user.id
    )
    db.add(turf)
    await db.commit()
    await db.refresh(owner_user)

    # Issue JWT token
    token_payload = {
        "uid": owner_user.firebase_uid,
        "user_id": owner_user.id,
        "email": owner_user.email,
        "name": owner_user.full_name,
        "role": owner_user.role,
        "owner_status": owner_user.owner_status,
        "token_version": int(getattr(owner_user, "token_version", 1) or 1),
    }
    access_token = create_access_token(token_payload)

    await ws_manager.broadcast_booking_update(
        {
            "type": "turf_registration_submitted",
            "turf_id": turf.id,
            "owner_id": owner_user.id,
            "name": turf.name,
            "status": "pending",
            "owner_name": owner_user.full_name,
        },
        owner_id=owner_user.id,
        turf_id=turf.id,
    )

    return AuthTokenResponse(
        access_token=access_token,
        token_type="bearer",
        user=owner_user
    )

@router.post("/login", response_model=AuthTokenResponse)
async def login(request: LoginRequest, db: AsyncSession = Depends(get_db)):
    """Authenticate via email and password."""
    email_clean = request.email.strip().lower()
    logger.info(f"[AUTH LOGIN] Login attempt for: '{email_clean}'")
    result = await db.execute(select(User).filter(User.email == email_clean))
    user = result.scalar_one_or_none()

    if not user:
        logger.warning(f"[AUTH LOGIN FAIL] User not found for email: '{email_clean}'")
        raise HTTPException(status_code=401, detail="Invalid email or password")

    # Verify stored password hash (no master or unpassworded fallbacks permitted)
    is_valid_pw = False
    if user.hashed_password:
        is_valid_pw = verify_password(request.password, user.hashed_password)
        if is_valid_pw and needs_rehash(user.hashed_password):
            user.hashed_password = hash_password(request.password)
            db.add(user)
            await db.commit()
            await db.refresh(user)

    if not is_valid_pw:
        logger.warning(f"[AUTH LOGIN FAIL] Password verification failed for: '{email_clean}'")
        raise HTTPException(status_code=401, detail="Invalid email or password")

    logger.info(f"[AUTH LOGIN SUCCESS] Authenticated '{email_clean}' as role '{user.role}'")

    token_payload = {
        "uid": user.firebase_uid,
        "user_id": user.id,
        "email": user.email,
        "name": user.full_name,
        "role": user.role,
        "owner_status": user.owner_status or "pending",
        "token_version": int(getattr(user, "token_version", 1) or 1),
    }
    access_token = create_access_token(token_payload)

    return AuthTokenResponse(
        access_token=access_token,
        token_type="bearer",
        user=user
    )


async def _get_owner_application_turf(
    db: AsyncSession, owner_id: int, turf_id: Optional[int] = None
) -> Optional[Turf]:
    """Select the owner's specific, rejected, pending, or most recent turf for application updates."""
    if turf_id is not None:
        res = await db.execute(
            select(Turf).filter(Turf.id == turf_id, Turf.owner_id == owner_id)
        )
        return res.scalar_one_or_none()

    res = await db.execute(
        select(Turf).filter(Turf.owner_id == owner_id).order_by(desc(Turf.id))
    )
    turfs = res.scalars().all()
    if not turfs:
        return None
    for preferred_status in ("rejected", "pending"):
        match = next(
            (t for t in turfs if (t.status or "").strip().lower() == preferred_status),
            None,
        )
        if match is not None:
            return match
    return turfs[0]


@router.get("/owner-application", response_model=OwnerApplicationResponse)
async def get_owner_application(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Fetch the authenticated owner's current application and venue details for review or resubmission."""
    owner_user = await require_db_user(db, current_user)
    if (owner_user.role or "").strip().lower() != "owner":
        raise HTTPException(status_code=403, detail="Only partner owner accounts have an owner application.")

    turf = await _get_owner_application_turf(db, owner_user.id)
    return OwnerApplicationResponse(
        user=owner_user,
        turf_id=turf.id if turf else None,
        turf_name=turf.name if turf else None,
        hourly_price=float(turf.price_per_hour) if turf and turf.price_per_hour else 1200.0,
        sports=turf.sport_types if turf and turf.sport_types else "Football, Cricket",
        amenities=turf.amenities if turf and turf.amenities else "Floodlights, Parking, Drinking Water",
        surface_type=turf.turf_type if turf and turf.turf_type else "FIFA Grade Artificial Turf",
        document_url=turf.document_url if turf else None,
        image_url=turf.image_url if turf else None,
        pitch_info=turf.pitch_info if turf and turf.pitch_info else "Standard Match Pitch",
        description=turf.description if turf else None,
        turf_status=turf.status if turf else None,
        turf_rejection_reason=turf.rejection_reason if turf else None,
    )


@router.put("/owner-application", response_model=AuthTokenResponse)
async def resubmit_owner_application(
    request: OwnerApplicationUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Update and resubmit a rejected or pending owner application without creating a duplicate account."""
    owner_user = await require_db_user(db, current_user)
    if (owner_user.role or "").strip().lower() != "owner":
        raise HTTPException(status_code=403, detail="Only partner owner accounts can update an owner application.")

    current_status = (owner_user.owner_status or "pending").strip().lower()
    if current_status == "suspended":
        raise HTTPException(
            status_code=403,
            detail="Suspended owner accounts cannot resubmit applications. Please contact platform support.",
        )
    if current_status == "approved":
        raise HTTPException(
            status_code=400,
            detail="Your partner account is already approved. Manage venues from your dashboard.",
        )

    clean_biz = request.business_name.strip()
    clean_name = request.owner_name.strip()
    raw_phone = request.phone.strip()
    if not clean_biz or not clean_name or not raw_phone:
        raise HTTPException(
            status_code=400,
            detail="Business name, owner name, and phone number are required.",
        )

    try:
        clean_phone = normalize_phone_e164(raw_phone)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    hourly_price = request.hourly_price if request.hourly_price is not None else 1200.0
    if hourly_price <= 0:
        raise HTTPException(status_code=400, detail="Hourly price must be greater than zero.")

    phone_candidates = phone_lookup_candidates(clean_phone)
    phone_conflict = await db.execute(
        select(User).filter(
            (User.phone.in_(phone_candidates) | func.replace(User.phone, " ", "").in_(phone_candidates)),
            User.id != owner_user.id,
        )
    )
    if phone_conflict.scalar_one_or_none():
        raise HTTPException(
            status_code=409,
            detail="This mobile number is already registered to another account.",
        )

    clean_city = request.city.strip() if request.city and request.city.strip() else (owner_user.city or "Bangalore")
    owner_user.business_name = clean_biz
    owner_user.full_name = clean_name
    owner_user.phone = clean_phone
    owner_user.city = clean_city
    owner_user.owner_status = "pending"
    owner_user.rejection_reason = None
    db.add(owner_user)

    turf = await _get_owner_application_turf(db, owner_user.id, turf_id=request.turf_id)
    venue_name = request.turf_name.strip() if request.turf_name and request.turf_name.strip() else f"{clean_biz} Arena"
    if turf is None:
        turf = Turf(
            name=venue_name,
            location=f"{clean_city}, India",
            price_per_hour=hourly_price,
            description=request.description.strip() if request.description and request.description.strip() else f"Official {clean_biz} sports arena.",
            sport_types=request.sports or "Football, Cricket",
            amenities=request.amenities or "Floodlights, Parking, Drinking Water",
            turf_type=request.surface_type or "FIFA Grade Artificial Turf",
            pitch_info=request.pitch_info or "Standard Match Pitch",
            image_url=request.image_url,
            document_url=request.document_url,
            contact_phone=clean_phone,
            status="pending",
            rejection_reason=None,
            owner_id=owner_user.id,
        )
    else:
        turf.name = venue_name
        turf.location = f"{clean_city}, India"
        turf.price_per_hour = hourly_price
        if request.description is not None and request.description.strip():
            turf.description = request.description.strip()
        if request.sports:
            turf.sport_types = request.sports
        if request.amenities:
            turf.amenities = request.amenities
        if request.surface_type:
            turf.turf_type = request.surface_type
        if request.pitch_info:
            turf.pitch_info = request.pitch_info
        if request.document_url is not None and request.document_url.strip():
            turf.document_url = request.document_url.strip()
        if request.image_url is not None and request.image_url.strip():
            turf.image_url = request.image_url.strip()
        turf.contact_phone = clean_phone
        turf.status = "pending"
        turf.rejection_reason = None
    db.add(turf)

    await db.commit()
    await db.refresh(owner_user)
    await db.refresh(turf)

    token_payload = {
        "uid": owner_user.firebase_uid,
        "user_id": owner_user.id,
        "email": owner_user.email,
        "name": owner_user.full_name,
        "role": owner_user.role,
        "owner_status": owner_user.owner_status,
        "token_version": int(getattr(owner_user, "token_version", 1) or 1),
    }
    access_token = create_access_token(token_payload)

    await ws_manager.broadcast_booking_update(
        {
            "type": "turf_registration_submitted",
            "turf_id": turf.id,
            "owner_id": owner_user.id,
            "name": turf.name,
            "status": "pending",
            "owner_name": owner_user.full_name,
            "resubmitted": True,
        },
        owner_id=owner_user.id,
        turf_id=turf.id,
    )

    return AuthTokenResponse(
        access_token=access_token,
        token_type="bearer",
        user=owner_user,
    )

@router.post("/forgot-password")
async def forgot_password(request: ForgotPasswordRequest, db: AsyncSession = Depends(get_db)):
    """Generate and dispatch a password recovery verification code via configured SMS provider."""
    raw_identifier = request.identifier.strip()
    clean_identifier, is_email = _normalize_otp_identifier(raw_identifier)

    if is_email:
        raise HTTPException(
            status_code=503,
            detail="Email password reset is not available because no email delivery provider is configured.",
        )

    if not _has_sms_gateway_configured() and not _is_dev_otp_allowed():
        raise HTTPException(
            status_code=503,
            detail="SMS delivery provider is not configured. Password reset via SMS is unavailable.",
        )

    now = datetime.utcnow()
    await _check_send_rate_limit(db, clean_identifier, raw_identifier, "password_reset", now)

    user = await _find_user_by_identifier(db, clean_identifier, raw_identifier, is_email=False)
    if not user:
        return {
            "success": True,
            "message": "If this account exists, a recovery code has been sent.",
        }

    otp_record, code = await _issue_otp_challenge(db, clean_identifier, raw_identifier, "password_reset", now)
    sms_sent, gateway, err_msg = await dispatch_sms_to_phone(clean_identifier, code)
    if not sms_sent:
        otp_record.is_used = True
        db.add(otp_record)
        await db.commit()
        status_code = 503 if gateway == "none" else 502
        raise HTTPException(status_code=status_code, detail=f"Failed to send password reset SMS: {err_msg}")

    return {
        "success": True,
        "message": "If this account exists, a recovery code has been sent.",
        "expires_in": _OTP_TTL_MINUTES * 60,
    }

@router.post("/reset-password")
async def reset_password(request: ResetPasswordRequest, db: AsyncSession = Depends(get_db)):
    """Reset user password using a verified, unexpired backend OTP challenge."""
    raw_identifier = request.identifier.strip()
    clean_identifier, is_email = _normalize_otp_identifier(raw_identifier)
    code = request.code.strip()
    new_password = request.new_password.strip()

    if not code or not new_password:
        raise HTTPException(status_code=400, detail="Verification code and new password are required")

    now = datetime.utcnow()
    is_sqlite = _is_sqlite_session(db)
    async with _sqlite_critical_section(db):
        await _verify_otp_challenge_tx(
            db, clean_identifier, raw_identifier, "password_reset", code, now, is_sqlite=is_sqlite
        )

        user = await _find_user_by_identifier(db, clean_identifier, raw_identifier, is_email)
        if not user:
            await db.commit()
            raise HTTPException(status_code=404, detail="Account not found")

        user.hashed_password = hash_password(new_password)
        user.token_version = int(getattr(user, "token_version", 1) or 1) + 1
        db.add(user)
        await db.commit()
        user_id = user.id
    await ws_manager.disconnect_user(user_id, code=1008, reason="Password reset")
    logger.info(f"Password reset successfully for user id={user_id}")

    return {
        "success": True,
        "message": "Password updated successfully. You can now login with your new password."
    }

@router.post("/change-password")
async def change_password(
    request: ChangePasswordRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user)
):
    """Change current authenticated user's password and invalidate prior JWTs."""
    user = await require_db_user(db, current_user)

    old_pw = (request.old_password or "").strip()
    new_pw = (request.new_password or "").strip()

    if not old_pw:
        raise HTTPException(status_code=400, detail="Current password is required")
    if not user.hashed_password:
        raise HTTPException(
            status_code=400,
            detail="No password is set on this account. Use Forgot Password to set one.",
        )
    if not verify_password(old_pw, user.hashed_password):
        raise HTTPException(status_code=400, detail="Incorrect current password")
    if len(new_pw) < 6:
        raise HTTPException(status_code=400, detail="New password must be at least 6 characters long")
    if new_pw == old_pw:
        raise HTTPException(status_code=400, detail="New password must differ from current password")

    user.hashed_password = hash_password(new_pw)
    user.token_version = int(getattr(user, "token_version", 1) or 1) + 1
    db.add(user)
    await db.commit()
    await db.refresh(user)
    await ws_manager.disconnect_user(user.id, code=1008, reason="Password changed")

    fresh_token = create_access_token({
        "uid": user.firebase_uid,
        "user_id": user.id,
        "email": user.email,
        "name": user.full_name,
        "role": user.role,
        "owner_status": user.owner_status or "pending",
        "token_version": int(user.token_version or 1),
    })

    return {
        "success": True,
        "message": "Password updated successfully",
        "access_token": fresh_token,
        "token_type": "bearer",
    }


@router.post("/logout")
async def logout(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Invalidate previously issued backend JWTs and terminate active WebSocket sessions."""
    user = await require_db_user(db, current_user)
    user.token_version = int(getattr(user, "token_version", 1) or 1) + 1
    db.add(user)
    await db.commit()
    await ws_manager.disconnect_user(user.id, code=1008, reason="Logged out")
    return {
        "success": True,
        "message": "Logged out successfully",
    }
