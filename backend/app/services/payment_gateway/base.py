from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Dict, List, Optional


class GatewayError(Exception):
    """Raised when a payment gateway operation fails or is misconfigured."""

    def __init__(self, message: str, status_code: int = 502, provider_code: Optional[str] = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.provider_code = provider_code


@dataclass
class GatewayOrderResult:
    provider: str
    order_id: str
    amount_minor: int
    currency: str
    status: str
    checkout_key: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class GatewayPaymentResult:
    provider: str
    payment_id: str
    order_id: Optional[str]
    amount_minor: int
    currency: str
    status: str  # created, authorized, captured, refunded, failed
    fee_minor: int = 0
    tax_minor: int = 0
    method: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class GatewayRefundResult:
    provider: str
    refund_id: str
    payment_id: str
    amount_minor: int
    currency: str
    status: str  # pending, processed, failed
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class GatewayAccountResult:
    provider: str
    account_id: str
    verification_status: str  # verification_pending, verified, restricted, rejected
    payouts_enabled: bool
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class GatewayTransferResult:
    provider: str
    transfer_id: str
    account_id: str
    amount_minor: int
    currency: str
    status: str  # pending, processed, failed, reversed
    raw: Dict[str, Any] = field(default_factory=dict)


def to_minor_units(amount: Decimal) -> int:
    """Convert major currency units (e.g., INR 100.50) to minor units (10050 paise)."""
    return int((amount * Decimal("100")).to_integral_value())


def from_minor_units(amount_minor: int) -> Decimal:
    """Convert minor units (paise) to major Decimal units."""
    return (Decimal(amount_minor) / Decimal("100")).quantize(Decimal("0.01"))


class PaymentGatewayProvider(ABC):
    provider_name: str

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True if gateway credentials are present."""

    @abstractmethod
    async def create_order(
        self,
        *,
        amount: Decimal,
        currency: str,
        receipt: str,
        notes: Optional[Dict[str, str]] = None,
        transfers: Optional[List[Dict[str, Any]]] = None,
    ) -> GatewayOrderResult:
        """Create a payment order on the gateway."""

    @abstractmethod
    def verify_payment_signature(
        self,
        *,
        order_id: str,
        payment_id: str,
        signature: str,
    ) -> bool:
        """Verify client-returned payment signature using HMAC."""

    @abstractmethod
    def verify_webhook_signature(
        self,
        *,
        raw_body: bytes,
        signature: str,
    ) -> bool:
        """Verify server-side webhook signature."""

    @abstractmethod
    async def fetch_payment(self, payment_id: str) -> GatewayPaymentResult:
        """Fetch authoritative payment details from the gateway."""

    @abstractmethod
    async def create_refund(
        self,
        *,
        payment_id: str,
        amount: Decimal,
        currency: str,
        notes: Optional[Dict[str, str]] = None,
        reverse_all_transfers: bool = False,
    ) -> GatewayRefundResult:
        """Initiate a full or partial refund on the gateway."""

    @abstractmethod
    async def create_linked_account(
        self,
        *,
        owner_id: int,
        email: str,
        phone: str,
        legal_business_name: str,
        business_type: str,
        account_holder_name: str,
        account_number: str,
        ifsc_code: str,
    ) -> GatewayAccountResult:
        """Onboard an owner sub-merchant / linked account for marketplace payouts."""

    @abstractmethod
    async def fetch_linked_account_status(self, account_id: str) -> GatewayAccountResult:
        """Fetch current verification & payout status of a linked account."""

    @abstractmethod
    async def create_transfer(
        self,
        *,
        account_id: str,
        amount: Decimal,
        currency: str,
        notes: Optional[Dict[str, str]] = None,
    ) -> GatewayTransferResult:
        """Initiate a marketplace payout/transfer to a verified linked account."""
