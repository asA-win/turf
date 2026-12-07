from pydantic_settings import BaseSettings
from pydantic import field_validator, model_validator
from typing import Optional
import hashlib
import os

_PRODUCTION_ENVIRONMENTS = {"production", "prod", "staging"}
_KNOWN_INSECURE_SECRET_DIGESTS = {
    "aeb863e14aa929c5a5f2bd0764e87a6a70ad43422cf3fc0547f8122953e5dbde",
    "a66b0429f49b3edd6c5de29c440e029d99d0d200f2848c4f80412e46649390d3",
    "057ba03d6c44104863dc7361fe4578965d1887360f90a0895882e58a6248fc86",
    "2bb80d537b1da3e38bd30361aa855686bde0eacd7162fef6a25fe97bf527a25b",
    "2a97516c354b68848cdbd8f54a226a0a55b21ed138e207ad6c5cbb9c00aa5aea",
}
_KNOWN_INSECURE_ADMIN_PW_DIGESTS = {
    "da0b3411a5f92ed282f9cdfbdb65a4f4943edf971fd8b8c3a0058b69d808f498",
    "f0ce0e86206541c60bc47be815f83eba98004f63c883e6d71ff5cc929cb5f9ca",
    "240be518fabd2724ddb6f04eeb1da5967448d7e831c08c8fa822809f74c720a9",
    "ef92b778bafe771e89245b89ecbc08a44a4e166c06659911881f383d4473e94f",
}


class Settings(BaseSettings):
    PROJECT_NAME: str = "Turf App"
    ENVIRONMENT: str = "development"
    DATABASE_URL: str = "sqlite+aiosqlite:///./turf.db"
    REDIS_URL: str = "redis://localhost:6379"
    SECRET_KEY: str = ""
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 7  # 7 days

    # Firebase / Admin / Upload Config (must come from environment / secret manager)
    FIREBASE_CONFIG: Optional[str] = None
    ADMIN_EMAIL: Optional[str] = None
    ADMIN_PASSWORD: Optional[str] = None
    ENABLE_DEMO_SEED: bool = False
    ALLOW_DEV_OTP: bool = False
    LEGACY_PASSWORD_SALT: Optional[str] = None
    ALLOWED_ORIGINS: str = ""

    # Cloudinary / Local Upload Config
    CLOUDINARY_CLOUD_NAME: Optional[str] = None
    CLOUDINARY_API_KEY: Optional[str] = None
    CLOUDINARY_API_SECRET: Optional[str] = None
    UPLOAD_DIR: str = "uploads"

    # Payment Gateway & Marketplace Commission Config
    PAYMENT_GATEWAY_PROVIDER: str = "razorpay"
    ALLOW_TEST_PAYMENT_SIMULATION: bool = False
    RAZORPAY_KEY_ID: Optional[str] = None
    RAZORPAY_KEY_SECRET: Optional[str] = None
    RAZORPAY_WEBHOOK_SECRET: Optional[str] = None
    DEFAULT_CURRENCY: str = "INR"
    DEFAULT_PLATFORM_COMMISSION_RATE: float = 10.0
    DEFAULT_TAX_RATE: float = 0.0

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def ensure_async_prefix(cls, v: str) -> str:
        if v:
            v = v.strip().strip("'\"")
            if v.startswith("postgres://"):
                v = v.replace("postgres://", "postgresql+asyncpg://", 1)
            elif v.startswith("postgresql://"):
                v = v.replace("postgresql://", "postgresql+asyncpg://", 1)
            elif v.startswith("sqlite://"):
                v = v.replace("sqlite://", "sqlite+aiosqlite://", 1)

            # asyncpg accepts ssl=... instead of sslmode=...
            if "sslmode=" in v:
                v = v.replace("sslmode=", "ssl=")

            if v.startswith("sqlite+aiosqlite:///") and ("./turf.db" in v or v.endswith("/turf.db")):
                # Resolve canonical database file location
                cand1 = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "turf.db"))
                cand2 = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "turf.db"))
                if os.path.exists(cand1) and os.path.getsize(cand1) > 0:
                    cand_normalized = cand1.replace("\\", "/")
                    v = f"sqlite+aiosqlite:///{cand_normalized}"
                elif os.path.exists(cand2) and os.path.getsize(cand2) > 0:
                    cand_normalized = cand2.replace("\\", "/")
                    v = f"sqlite+aiosqlite:///{cand_normalized}"
        return v

    @model_validator(mode="after")
    def validate_security_settings(self):
        self.validate_required_secrets()
        return self

    def is_production(self) -> bool:
        return (self.ENVIRONMENT or "development").strip().lower() in _PRODUCTION_ENVIRONMENTS

    def get_allowed_origins(self) -> list[str]:
        raw = (self.ALLOWED_ORIGINS or "").strip()
        if not raw:
            return []
        return [origin.strip().rstrip("/") for origin in raw.split(",") if origin.strip()]

    def validate_required_secrets(self) -> None:
        secret = (self.SECRET_KEY or "").strip()
        if not secret:
            raise ValueError(
                "SECRET_KEY environment variable is required and has no hardcoded fallback."
            )
        secret_digest = hashlib.sha256(secret.encode("utf-8")).hexdigest()
        if secret_digest in _KNOWN_INSECURE_SECRET_DIGESTS or len(secret) < 32:
            raise ValueError(
                "SECRET_KEY must be at least 32 characters long and must not use an insecure default."
            )

        if self.is_production():
            db_url = (self.DATABASE_URL or "").strip()
            if not db_url or db_url.startswith("sqlite"):
                raise ValueError(
                    "Production startup requires a non-SQLite DATABASE_URL configured via environment."
                )
            if "*" in self.get_allowed_origins():
                raise ValueError(
                    "Wildcard '*' is forbidden in ALLOWED_ORIGINS for production/staging environments."
                )
            env_allow_dev_otp = os.getenv("ALLOW_DEV_OTP", "").strip().lower() in ("true", "1", "yes")
            if self.ALLOW_DEV_OTP or env_allow_dev_otp:
                raise ValueError(
                    "ALLOW_DEV_OTP cannot be enabled in production/staging environments."
                )
            if (self.PAYMENT_GATEWAY_PROVIDER or "").strip().lower() in ("mock", "mock_test", "demo"):
                raise ValueError(
                    "Mock payment gateway cannot be used in production/staging environments."
                )
            if self.ALLOW_TEST_PAYMENT_SIMULATION:
                raise ValueError(
                    "ALLOW_TEST_PAYMENT_SIMULATION cannot be enabled in production/staging environments."
                )
            admin_pw = (self.ADMIN_PASSWORD or "").strip()
            if admin_pw:
                pw_digest = hashlib.sha256(admin_pw.encode("utf-8")).hexdigest()
                if pw_digest in _KNOWN_INSECURE_ADMIN_PW_DIGESTS or len(admin_pw) < 12:
                    raise ValueError(
                        "Production ADMIN_PASSWORD must be at least 12 characters and must not use legacy defaults."
                    )

    class Config:
        env_file = ".env"
        case_sensitive = True
        extra = "ignore"


settings = Settings()

