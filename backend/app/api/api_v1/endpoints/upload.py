import asyncio
import io
import logging
import os
import uuid
from typing import Optional

import cloudinary
import cloudinary.uploader
from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import get_current_user, resolve_user_from_claims
from app.db.session import get_db

logger = logging.getLogger(__name__)

router = APIRouter()

MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MB hard limit
_READ_CHUNK_BYTES = 64 * 1024
_ALLOWED_MIME_TYPES = {
    "image/jpeg",
    "image/jpg",
    "image/png",
    "image/webp",
    "application/octet-stream",
}


def _get_cloudinary_config() -> Optional[dict]:
    cloud_name = (settings.CLOUDINARY_CLOUD_NAME or os.getenv("CLOUDINARY_CLOUD_NAME") or "").strip()
    api_key = (settings.CLOUDINARY_API_KEY or os.getenv("CLOUDINARY_API_KEY") or "").strip()
    api_secret = (settings.CLOUDINARY_API_SECRET or os.getenv("CLOUDINARY_API_SECRET") or "").strip()
    if cloud_name and api_key and api_secret:
        return {
            "cloud_name": cloud_name,
            "api_key": api_key,
            "api_secret": api_secret,
            "secure": True,
        }
    return None


def _upload_to_cloudinary_sync(payload: bytes, filename_stem: str, cfg: dict) -> str:
    cloudinary.config(**cfg)
    result = cloudinary.uploader.upload(
        io.BytesIO(payload),
        public_id=filename_stem,
        folder="turf_app",
        resource_type="image",
        overwrite=False,
    )
    secure_url = (result or {}).get("secure_url") or (result or {}).get("url")
    if not secure_url:
        raise RuntimeError("Cloudinary upload did not return a media URL.")
    return str(secure_url)


def _detect_image_extension(data: bytes) -> Optional[str]:
    """Identify image format strictly via file magic bytes (never client filename/MIME)."""
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def _resolve_upload_dir() -> str:
    configured = (settings.UPLOAD_DIR or "uploads").strip() or "uploads"
    if os.path.isabs(configured):
        return os.path.realpath(configured)
    backend_root = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", "..", "..")
    )
    return os.path.realpath(os.path.join(backend_root, configured))


@router.post("")
@router.post("/")
async def upload_image(
    request: Request,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Upload a validated raster image (JPEG/PNG/WEBP, <=5 MB) for authenticated users."""
    user = await resolve_user_from_claims(db, current_user)
    if not user:
        await file.close()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user account is required to upload files.",
        )

    declared_type = (file.content_type or "").split(";", 1)[0].strip().lower()
    if declared_type and declared_type not in _ALLOWED_MIME_TYPES:
        await file.close()
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Unsupported media type. Only JPEG, PNG, and WEBP images are allowed.",
        )

    chunks: list[bytes] = []
    total_bytes = 0
    try:
        while True:
            chunk = await file.read(_READ_CHUNK_BYTES)
            if not chunk:
                break
            total_bytes += len(chunk)
            if total_bytes > MAX_UPLOAD_BYTES:
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail="Uploaded image exceeds the maximum allowed size of 5 MB.",
                )
            chunks.append(chunk)
    finally:
        await file.close()

    if total_bytes == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty.",
        )

    payload = b"".join(chunks)
    verified_ext = _detect_image_extension(payload)
    if not verified_ext:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Invalid image file signature. Only valid JPEG, PNG, and WEBP images are allowed.",
        )

    try:
        cloud_cfg = _get_cloudinary_config()
        if cloud_cfg is not None:
            file_url = await asyncio.to_thread(
                _upload_to_cloudinary_sync,
                payload,
                uuid.uuid4().hex,
                cloud_cfg,
            )
            return {"url": file_url}

        if settings.is_production():
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Persistent cloud media storage is not configured on the server.",
            )

        upload_dir = _resolve_upload_dir()
        os.makedirs(upload_dir, exist_ok=True)
        unique_filename = f"{uuid.uuid4().hex}{verified_ext}"
        file_path = os.path.realpath(os.path.join(upload_dir, unique_filename))
        if not file_path.startswith(upload_dir + os.sep):
            raise ValueError("Resolved upload path escaped upload directory.")

        with open(file_path, "wb") as buffer:
            buffer.write(payload)

        base_url = str(request.base_url).rstrip("/")
        file_url = f"{base_url}/uploads/{unique_filename}"
        return {"url": file_url}
    except HTTPException:
        raise
    except Exception:
        logger.exception("Image upload storage failed")
        raise HTTPException(status_code=500, detail="Image upload failed.")

