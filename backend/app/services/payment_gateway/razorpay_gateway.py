import hashlib
import hmac
from decimal import Decimal
from typing import Any, Dict, List, Optional

import httpx

from app.core.config import settings
from app.services.payment_gateway.base import (
    GatewayAccountResult,
    GatewayError,
    GatewayOrderResult,
    GatewayPaymentResult,
    GatewayRefundResult,
    GatewayTransferResult,
    PaymentGatewayProvider,
    to_minor_units,
)


class RazorpayGateway(PaymentGatewayProvider):
    """Async Razorpay Standard Checkout + Razorpay Route marketplace adapter."""

    provider_name = "razorpay"
    base_url = "https://api.razorpay.com"

    def __init__(
        self,
        key_id: Optional[str] = None,
        key_secret: Optional[str] = None,
        webhook_secret: Optional[str] = None,
    ):
        self.key_id = (key_id if key_id is not None else settings.RAZORPAY_KEY_ID) or ""
        self.key_secret = (key_secret if key_secret is not None else settings.RAZORPAY_KEY_SECRET) or ""
        self.webhook_secret = (webhook_secret if webhook_secret is not None else settings.RAZORPAY_WEBHOOK_SECRET) or ""

    def is_configured(self) -> bool:
        return bool(self.key_id.strip() and self.key_secret.strip())

    def _require_configured(self) -> None:
        if not self.is_configured():
            raise GatewayError(
                "Payment gateway credentials (RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET) are not configured.",
                status_code=503,
                provider_code="GATEWAY_NOT_CONFIGURED",
            )

    async def _request(
        self,
        method: str,
        path: str,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        self._require_configured()
        url = f"{self.base_url}{path}"
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.request(
                method,
                url,
                auth=(self.key_id, self.key_secret),
                json=json_body,
            )
        if resp.status_code >= 400:
            err_msg = "Payment gateway request failed"
            err_code = None
            try:
                err_data = resp.json().get("error", {})
                err_msg = err_data.get("description") or err_data.get("reason") or err_msg
                err_code = err_data.get("code")
            except Exception:
                pass
            raise GatewayError(err_msg, status_code=502, provider_code=err_code)
        return resp.json()

    async def create_order(
        self,
        *,
        amount: Decimal,
        currency: str,
        receipt: str,
        notes: Optional[Dict[str, str]] = None,
        transfers: Optional[List[Dict[str, Any]]] = None,
    ) -> GatewayOrderResult:
        payload: Dict[str, Any] = {
            "amount": to_minor_units(amount),
            "currency": currency.upper(),
            "receipt": receipt[:40],
        }
        if notes:
            payload["notes"] = notes
        if transfers:
            payload["transfers"] = transfers

        data = await self._request("POST", "/v1/orders", payload)
        return GatewayOrderResult(
            provider=self.provider_name,
            order_id=data["id"],
            amount_minor=int(data["amount"]),
            currency=data.get("currency", currency.upper()),
            status=data.get("status", "created"),
            checkout_key=self.key_id,
            raw=data,
        )

    def verify_payment_signature(
        self,
        *,
        order_id: str,
        payment_id: str,
        signature: str,
    ) -> bool:
        self._require_configured()
        if not order_id or not payment_id or not signature:
            return False
        msg = f"{order_id}|{payment_id}".encode("utf-8")
        expected = hmac.new(
            self.key_secret.encode("utf-8"),
            msg,
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, signature)

    def verify_webhook_signature(
        self,
        *,
        raw_body: bytes,
        signature: str,
    ) -> bool:
        secret = self.webhook_secret.strip()
        if not secret or not signature:
            return False
        expected = hmac.new(
            secret.encode("utf-8"),
            raw_body,
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, signature)

    async def fetch_payment(self, payment_id: str) -> GatewayPaymentResult:
        data = await self._request("GET", f"/v1/payments/{payment_id}")
        return GatewayPaymentResult(
            provider=self.provider_name,
            payment_id=data["id"],
            order_id=data.get("order_id"),
            amount_minor=int(data.get("amount", 0)),
            currency=data.get("currency", "INR"),
            status=data.get("status", "unknown"),
            fee_minor=int(data.get("fee") or 0),
            tax_minor=int(data.get("tax") or 0),
            method=data.get("method"),
            raw=data,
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
        payload: Dict[str, Any] = {
            "amount": to_minor_units(amount),
            "speed": "normal",
        }
        if notes:
            payload["notes"] = notes
        if reverse_all_transfers:
            payload["reverse_all"] = True

        data = await self._request("POST", f"/v1/payments/{payment_id}/refund", payload)
        return GatewayRefundResult(
            provider=self.provider_name,
            refund_id=data["id"],
            payment_id=data.get("payment_id", payment_id),
            amount_minor=int(data.get("amount", to_minor_units(amount))),
            currency=data.get("currency", currency.upper()),
            status=data.get("status", "pending"),
            raw=data,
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
        payload = {
            "email": email,
            "phone": phone,
            "type": "route",
            "reference_id": f"owner_{owner_id}",
            "legal_business_name": legal_business_name,
            "business_type": business_type or "individual",
            "contact_name": account_holder_name,
            "profile": {
                "category": "services",
                "subcategory": "sports_and_recreation",
            },
        }
        data = await self._request("POST", "/v2/accounts", payload)
        account_id = data["id"]

        # Configure Route product & bank settlement details per Razorpay Route v2 multi-step API
        prod = await self._request(
            "POST",
            f"/v2/accounts/{account_id}/products",
            {"product_name": "route", "tnc_accepted": True},
        )
        product_id = prod.get("id")
        if product_id:
            await self._request(
                "PATCH",
                f"/v2/accounts/{account_id}/products/{product_id}",
                {
                    "settlements": {
                        "account_number": account_number,
                        "ifsc_code": ifsc_code,
                        "beneficiary_name": account_holder_name,
                    },
                    "tnc_accepted": True,
                },
            )

        status_raw = (data.get("status") or "created").lower()
        mapped = "verified" if status_raw == "activated" else "verification_pending"
        return GatewayAccountResult(
            provider="razorpay_route",
            account_id=account_id,
            verification_status=mapped,
            payouts_enabled=(status_raw == "activated"),
            raw=data,
        )

    async def reverse_transfer(
        self,
        *,
        transfer_id: str,
        amount: Decimal,
        currency: str = "INR",
        notes: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "amount": to_minor_units(amount),
            "currency": currency.upper(),
        }
        if notes:
            payload["notes"] = notes
        return await self._request("POST", f"/v1/transfers/{transfer_id}/reversals", payload)

    async def fetch_linked_account_status(self, account_id: str) -> GatewayAccountResult:
        data = await self._request("GET", f"/v2/accounts/{account_id}")
        status_raw = (data.get("status") or "").lower()
        status_map = {
            "activated": ("verified", True),
            "needs_clarification": ("restricted", False),
            "under_review": ("verification_pending", False),
            "created": ("verification_pending", False),
            "suspended": ("restricted", False),
            "rejected": ("rejected", False),
        }
        verification_status, payouts_enabled = status_map.get(status_raw, ("verification_pending", False))
        return GatewayAccountResult(
            provider="razorpay_route",
            account_id=data["id"],
            verification_status=verification_status,
            payouts_enabled=payouts_enabled,
            raw=data,
        )

    async def create_transfer(
        self,
        *,
        account_id: str,
        amount: Decimal,
        currency: str,
        notes: Optional[Dict[str, str]] = None,
    ) -> GatewayTransferResult:
        payload: Dict[str, Any] = {
            "account": account_id,
            "amount": to_minor_units(amount),
            "currency": currency.upper(),
        }
        if notes:
            payload["notes"] = notes
        data = await self._request("POST", "/v1/transfers", payload)
        return GatewayTransferResult(
            provider="razorpay_route",
            transfer_id=data["id"],
            account_id=account_id,
            amount_minor=int(data.get("amount", to_minor_units(amount))),
            currency=data.get("currency", currency.upper()),
            status=data.get("status", "pending"),
            raw=data,
        )
