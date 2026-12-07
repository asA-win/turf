import hashlib
import hmac
import secrets
from decimal import Decimal
from typing import Any, Dict, List, Optional

from app.services.payment_gateway.base import (
    GatewayAccountResult,
    GatewayOrderResult,
    GatewayPaymentResult,
    GatewayRefundResult,
    GatewayTransferResult,
    PaymentGatewayProvider,
    to_minor_units,
)


class SimulatedTestGateway(PaymentGatewayProvider):
    """
    Controlled non-production payment gateway for client testing when Razorpay
    credentials are not yet configured. Strictly blocked in production/staging.
    All IDs are prefixed with *_sim_* so they can never be mistaken for live Razorpay records.
    """

    provider_name = "test_simulation"
    _ephemeral_secret = secrets.token_hex(32)

    def __init__(self):
        self.key_id = "sim_test_key"

    def is_configured(self) -> bool:
        return True

    async def create_order(
        self,
        *,
        amount: Decimal,
        currency: str,
        receipt: str,
        notes: Optional[Dict[str, str]] = None,
        transfers: Optional[List[Dict[str, Any]]] = None,
    ) -> GatewayOrderResult:
        order_id = f"order_sim_{secrets.token_hex(8)}"
        return GatewayOrderResult(
            provider=self.provider_name,
            order_id=order_id,
            amount_minor=to_minor_units(amount),
            currency=currency.upper(),
            status="created",
            checkout_key=self.key_id,
            raw={"receipt": receipt, "simulated": True},
        )

    def sign_simulated_payment(self, order_id: str, payment_id: str) -> str:
        msg = f"{order_id}|{payment_id}".encode("utf-8")
        return hmac.new(self._ephemeral_secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()

    def verify_payment_signature(
        self,
        *,
        order_id: str,
        payment_id: str,
        signature: str,
    ) -> bool:
        expected = self.sign_simulated_payment(order_id, payment_id)
        return hmac.compare_digest(expected, signature)

    def verify_webhook_signature(
        self,
        *,
        raw_body: bytes,
        signature: str,
    ) -> bool:
        expected = hmac.new(self._ephemeral_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature)

    async def fetch_payment(self, payment_id: str) -> GatewayPaymentResult:
        return GatewayPaymentResult(
            provider=self.provider_name,
            payment_id=payment_id,
            order_id=None,
            amount_minor=0,
            currency="INR",
            status="captured",
            fee_minor=0,
            tax_minor=0,
            method="simulated_upi",
        )

    async def create_refund(
        self,
        *,
        payment_id: str,
        amount: Decimal,
        currency: str,
        notes: Optional[Dict[str, str]] = None,
        reverse_all_transfers: bool = False,
    ) -> GatewayRefundResult:
        return GatewayRefundResult(
            provider=self.provider_name,
            refund_id=f"rfnd_sim_{secrets.token_hex(8)}",
            payment_id=payment_id,
            amount_minor=to_minor_units(amount),
            currency=currency.upper(),
            status="processed",
            raw={"simulated": True},
        )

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
        return GatewayAccountResult(
            provider="test_simulation_route",
            account_id=f"acc_sim_{secrets.token_hex(8)}",
            verification_status="verification_pending",
            payouts_enabled=False,
            raw={"simulated": True},
        )

    async def fetch_linked_account_status(self, account_id: str) -> GatewayAccountResult:
        return GatewayAccountResult(
            provider="test_simulation_route",
            account_id=account_id,
            verification_status="verification_pending",
            payouts_enabled=False,
            raw={"simulated": True},
        )

    async def create_transfer(
        self,
        *,
        account_id: str,
        amount: Decimal,
        currency: str,
        notes: Optional[Dict[str, str]] = None,
    ) -> GatewayTransferResult:
        # Simulated payouts remain 'pending' until explicitly confirmed; never falsely mark settled
        return GatewayTransferResult(
            provider="test_simulation_route",
            transfer_id=f"trf_sim_{secrets.token_hex(8)}",
            account_id=account_id,
            amount_minor=to_minor_units(amount),
            currency=currency.upper(),
            status="pending",
            raw={"simulated": True},
        )
