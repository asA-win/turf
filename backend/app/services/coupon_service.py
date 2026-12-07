from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CouponRedemption, Offer


@dataclass
class CouponValidationResult:
    offer_id: int
    code: str
    title: str
    discount_type: str
    discount_value: Decimal
    discount_amount: Decimal


class CouponError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _q(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


async def validate_and_calculate_coupon(
    db: AsyncSession,
    *,
    code: str,
    user_id: int,
    turf_id: int,
    base_amount: Decimal,
) -> CouponValidationResult:
    clean_code = (code or "").strip().upper()
    if not clean_code:
        raise CouponError("Coupon code is required.")

    res = await db.execute(
        select(Offer).filter(func.upper(Offer.code) == clean_code)
    )
    offer = res.scalar_one_or_none()
    if not offer or not offer.is_active:
        raise CouponError("Invalid or inactive coupon code.", status_code=404)

    if offer.turf_id is not None and offer.turf_id != turf_id:
        raise CouponError("This coupon is not valid for the selected turf.")

    now = datetime.utcnow()
    if offer.valid_from and now < offer.valid_from:
        raise CouponError("This coupon is not active yet.")
    if offer.valid_until and now > offer.valid_until:
        raise CouponError("This coupon has expired.")

    min_amt = Decimal(str(offer.min_booking_amount or 0))
    if base_amount < min_amt:
        raise CouponError(f"Minimum booking amount of ₹{min_amt:.2f} required for this coupon.")

    if offer.usage_limit is not None and (offer.used_count or 0) >= offer.usage_limit:
        raise CouponError("Coupon usage limit has been reached.")

    if offer.per_user_limit is not None:
        user_redemptions_res = await db.execute(
            select(func.count(CouponRedemption.id)).filter(
                CouponRedemption.offer_id == offer.id,
                CouponRedemption.user_id == user_id,
            )
        )
        user_used = user_redemptions_res.scalar() or 0
        if user_used >= offer.per_user_limit:
            raise CouponError("You have already reached the usage limit for this coupon.")

    disc_val = Decimal(str(offer.discount_value or 0))
    if (offer.discount_type or "flat").lower() == "percentage":
        discount = _q((base_amount * disc_val) / Decimal("100"))
        if offer.max_discount_amount is not None:
            max_cap = Decimal(str(offer.max_discount_amount))
            if discount > max_cap:
                discount = _q(max_cap)
    else:
        discount = _q(disc_val)

    if discount > base_amount:
        discount = _q(base_amount)
    if discount < Decimal("0.00"):
        discount = Decimal("0.00")

    return CouponValidationResult(
        offer_id=offer.id,
        code=offer.code or clean_code,
        title=offer.title,
        discount_type=offer.discount_type or "flat",
        discount_value=_q(disc_val),
        discount_amount=discount,
    )
