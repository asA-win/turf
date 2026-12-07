from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Optional
import asyncio
import hashlib
import hmac
import inspect
import json
import os
import re

import firebase_admin
import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Depends, HTTPException, WebSocket, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from firebase_admin import auth, credentials
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.session import get_db

# Initialize Firebase strictly from environment / secret manager (never from repo credential files)
try:
    if not firebase_admin._apps:
        firebase_creds_json = settings.FIREBASE_CONFIG or os.getenv("FIREBASE_CONFIG")
        google_creds_path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")

        if firebase_creds_json:
            try:
                creds_dict = json.loads(firebase_creds_json)
                cred = credentials.Certificate(creds_dict)
                firebase_admin.initialize_app(cred)
                print("Initialized Firebase using FIREBASE_CONFIG env var.")
            except Exception as e:
                print(f"Error parsing FIREBASE_CONFIG env var: {e}")
        elif google_creds_path and os.path.exists(google_creds_path):
            cred = credentials.Certificate(google_creds_path)
            firebase_admin.initialize_app(cred)
            print("Initialized Firebase using GOOGLE_APPLICATION_CREDENTIALS path.")
        else:
            print("Warning: Firebase credentials not configured via FIREBASE_CONFIG or GOOGLE_APPLICATION_CREDENTIALS.")
except Exception as e:
    print(f"Firebase init error: {e}")

security = HTTPBearer(auto_error=False)

_password_hasher = PasswordHasher()
_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def hash_password(password: str) -> str:
    """Hash password using Argon2id with a unique per-user random salt."""
    if not isinstance(password, str) or not password:
        raise ValueError("Password must be a non-empty string.")
    return _password_hasher.hash(password)


def _is_sha256_hex(value: str) -> bool:
    return bool(_SHA256_HEX_RE.fullmatch(value))


def _get_legacy_password_salt() -> Optional[str]:
    raw = settings.LEGACY_PASSWORD_SALT or os.getenv("LEGACY_PASSWORD_SALT")
    if raw is None or not raw:
        return None
    return raw[:16]


def verify_password(plain_password: Optional[str], hashed_password: Optional[str]) -> bool:
    """Verify raw password against Argon2id hash (or temporary legacy SHA-256 hash when configured)."""
    if (
        not isinstance(plain_password, str)
        or not plain_password
        or not isinstance(hashed_password, str)
        or not hashed_password
    ):
        return False

    if hashed_password.startswith("$argon2"):
        try:
            return bool(_password_hasher.verify(hashed_password, plain_password))
        except (VerifyMismatchError, InvalidHashError, VerificationError):
            return False

    if _is_sha256_hex(hashed_password):
        legacy_salt = _get_legacy_password_salt()
        if not legacy_salt:
            return False
        candidate_digest = hashlib.sha256((plain_password + legacy_salt).encode("utf-8")).hexdigest()
        return hmac.compare_digest(candidate_digest, hashed_password.lower())

    return False


def needs_rehash(hashed_password: Optional[str]) -> bool:
    """Return True if stored hash uses a legacy format or outdated Argon2 parameters."""
    if not isinstance(hashed_password, str) or not hashed_password:
        return False
    if hashed_password.startswith("$argon2"):
        try:
            return _password_hasher.check_needs_rehash(hashed_password)
        except Exception:
            return False
    return _is_sha256_hex(hashed_password)

def _verify_firebase_id_token(token: str) -> dict:
    """Verify Firebase ID token with revocation checking when supported by SDK."""
    verifier = auth.verify_id_token
    supports_check_revoked = False
    try:
        supports_check_revoked = "check_revoked" in inspect.signature(verifier).parameters
    except (TypeError, ValueError):
        supports_check_revoked = False

    if supports_check_revoked:
        return verifier(token, check_revoked=True)
    return verifier(token)


def _decode_raw_token(token: str) -> Optional[dict]:
    """Decode a backend JWT or Firebase ID token without raising."""
    if not token or not isinstance(token, str):
        return None
    token = token.strip()
    if not token:
        return None

    # 1. Try decoding backend JWT token
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        if isinstance(payload, dict):
            return {**payload, "_token_source": "jwt"}
    except Exception:
        pass

    # 2. Try decoding Firebase ID token (with revocation check)
    try:
        decoded_token = _verify_firebase_id_token(token)
        if isinstance(decoded_token, dict):
            return {**decoded_token, "_token_source": "firebase"}
    except Exception:
        pass

    return None


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    """Generate signed JWT token with expiration and token_version."""
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    raw_tv = to_encode.get("token_version", 1)
    to_encode.update({"exp": expire, "token_version": int(raw_tv or 1)})
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


async def _validate_jwt_token_version(db: AsyncSession, payload: dict):
    """Validate backend JWT token_version claim against DB User.token_version."""
    raw_tv = payload.get("token_version")
    if raw_tv is None or isinstance(raw_tv, bool):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or revoked authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        claim_tv = int(raw_tv)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or revoked authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if claim_tv < 1:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or revoked authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    db_user = await resolve_user_from_claims(db, payload)
    if not db_user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user account not found.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    db_tv = int(getattr(db_user, "token_version", 1) or 1)
    if db_tv != claim_tv:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication token has been revoked. Please sign in again.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return db_user


async def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    db: AsyncSession = Depends(get_db),
):
    if not credentials or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication credentials required. Please provide a valid Bearer token.",
            headers={"WWW-Authenticate": "Bearer"}
        )

    payload = _decode_raw_token(credentials.credentials)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token.",
            headers={"WWW-Authenticate": "Bearer"}
        )

    if payload.get("_token_source") == "jwt":
        await _validate_jwt_token_version(db, payload)

    return payload


async def get_optional_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    db: AsyncSession = Depends(get_db),
) -> Optional[dict]:
    """Return decoded claims when Bearer credentials are present, or None for anonymous callers."""
    if not credentials or not credentials.credentials:
        return None
    return await get_current_user(credentials, db)


def get_verified_firebase_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
):
    """Strictly require a valid Firebase ID token (used for Firebase identity registration)."""
    if not credentials or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Firebase authentication credentials required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = credentials.credentials
    try:
        decoded_token = _verify_firebase_id_token(token)
        if not isinstance(decoded_token, dict) or not (
            decoded_token.get("uid") or decoded_token.get("sub")
        ):
            raise ValueError("Missing uid in Firebase token")
        return {**decoded_token, "_token_source": "firebase"}
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired Firebase ID token.",
            headers={"WWW-Authenticate": "Bearer"},
        )


def extract_websocket_token(websocket: WebSocket) -> tuple[Optional[str], Optional[str]]:
    """
    Extract WebSocket bearer token strictly from Authorization headers or Sec-WebSocket-Protocol
    ('bearer.<token>' / 'jwt.<token>'). Never accepts URL query-parameter tokens.
    Returns (token, accepted_subprotocol_to_echo).
    """
    auth_header = (websocket.headers.get("authorization") or "").strip()
    if auth_header:
        parts = auth_header.split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            return parts[1].strip(), None

    raw_protocols = websocket.headers.get("sec-websocket-protocol") or ""
    if raw_protocols:
        for proto in [p.strip() for p in raw_protocols.split(",") if p.strip()]:
            lower = proto.lower()
            if lower.startswith("bearer.") and len(proto) > 7:
                return proto[7:].strip(), proto
            if lower.startswith("jwt.") and len(proto) > 4:
                return proto[4:].strip(), proto

    return None, None


async def authenticate_websocket(websocket: WebSocket, db: AsyncSession):
    """
    Authenticate an incoming WebSocket handshake and resolve its DB User.
    Returns (User, claims_dict, accepted_subprotocol) or (None, None, None).
    """
    token, subprotocol = extract_websocket_token(websocket)
    if not token:
        return None, None, None

    claims = _decode_raw_token(token)
    if claims is None:
        return None, None, None

    try:
        if claims.get("_token_source") == "jwt":
            user = await _validate_jwt_token_version(db, claims)
        else:
            user = await resolve_user_from_claims(db, claims)
    except HTTPException:
        return None, None, None

    if not user:
        return None, None, None

    return user, claims, subprotocol


async def resolve_user_from_claims(db, claims: dict):
    """Resolve DB User safely from JWT or Firebase claims without unverified email takeover."""
    from sqlalchemy.future import select
    from app.db.models import User

    token_source = claims.get("_token_source")
    user_id = claims.get("user_id")
    uid = claims.get("uid") or claims.get("sub")
    email = claims.get("email") or (claims.get("sub") if token_source == "jwt" else None)

    if token_source != "firebase" and user_id:
        res = await db.execute(select(User).filter(User.id == int(user_id)))
        user = res.scalar_one_or_none()
        if user:
            return user

    if uid:
        res = await db.execute(select(User).filter(User.firebase_uid == str(uid)))
        user = res.scalar_one_or_none()
        if user:
            return user

    # Only match an existing user by email if issued via server JWT or Firebase verified email
    can_match_by_email = (token_source != "firebase") or (claims.get("email_verified") is True)
    if email and can_match_by_email:
        res = await db.execute(select(User).filter(User.email == str(email).strip().lower()))
        user = res.scalar_one_or_none()
        if user:
            return user

    return None


async def require_db_user(db, claims: dict):
    """Resolve authenticated claims to a real database User or raise 401."""
    user = await resolve_user_from_claims(db, claims)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user account not found.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def require_owner_or_admin(user):
    """Enforce platform admin or approved owner permissions."""
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user account not found.",
        )
    if user.role not in ("admin", "owner"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: Owner or administrator privileges required.",
        )
    if user.role == "owner" and (user.owner_status or "").strip().lower() != "approved":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Operational access restricted: Owner account is not approved.",
        )
    return user


# Process-local locks used strictly as a SQLite concurrency fallback (single-worker only);
# PostgreSQL enforces concurrency at the database level via SELECT ... FOR UPDATE / pg_advisory_xact_lock.
_SQLITE_TX_LOCKS: dict[tuple[int, str], asyncio.Lock] = {}


def is_sqlite_session(db) -> bool:
    bind = db.get_bind()
    return bind is not None and bind.dialect.name == "sqlite"


@asynccontextmanager
async def sqlite_tx_guard(db, namespace: str):
    if is_sqlite_session(db):
        key = (id(asyncio.get_running_loop()), namespace)
        lock = _SQLITE_TX_LOCKS.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _SQLITE_TX_LOCKS[key] = lock
        async with lock:
            yield
    else:
        yield


def normalize_phone_e164(raw_phone: str, *, default_country_code: str = "91") -> str:
    """Normalize a phone string into canonical E.164 (+digits, 8 to 15 digits)."""
    trimmed = (raw_phone or "").strip()
    if not trimmed:
        raise ValueError("Phone number is required")

    digits = re.sub(r"[^0-9]", "", trimmed)
    if trimmed.startswith("+"):
        final_digits = digits
    elif trimmed.startswith("00"):
        final_digits = digits[2:]
    elif len(digits) == 10:
        final_digits = f"{default_country_code}{digits}"
    else:
        final_digits = digits

    if len(final_digits) < 8 or len(final_digits) > 15:
        raise ValueError("Please enter a valid phone number (8 to 15 digits)")
    return f"+{final_digits}"


def phone_lookup_candidates(raw_phone: str, *, default_country_code: str = "91") -> list[str]:
    """Return candidate phone representations (E.164, digits-only, 10-digit local, stripped) for legacy DB lookups."""
    trimmed = (raw_phone or "").strip()
    if not trimmed:
        return []

    candidates: list[str] = []

    def _add(val: str) -> None:
        if val and val not in candidates:
            candidates.append(val)

    e164 = normalize_phone_e164(trimmed, default_country_code=default_country_code)
    _add(e164)
    digits = e164[1:]
    _add(digits)
    if digits.startswith(default_country_code) and len(digits) == len(default_country_code) + 10:
        _add(digits[len(default_country_code):])
    _add(trimmed)
    compact = trimmed.replace(" ", "")
    _add(compact)
    return candidates

