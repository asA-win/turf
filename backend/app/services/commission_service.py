from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import CommissionConfig


def _q(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass
class ActiveCommissionPolicy:
    config_id: Optional[int]
    scope: str
    commission_rate: Decimal
    tax_rate: Decimal
    gateway_fee_bearer: str


@dataclass
class BookingPriceBreakdown:
    currency: str
    base_amount: Decimal
    discount_amount: Decimal
    net_booking_amount: Decimal
    tax_amount: Decimal
    final_payable_amount: Decimal
    commission_rate: Decimal
    commission_amount: Decimal
    owner_gross_share: Decimal
    gateway_fee_amount: Decimal
    owner_fee_deduction: Decimal
    owner_net_earnings: Decimal
    gateway_fee_bearer: str


async def get_effective_commission_policy(
    db: AsyncSession,
    *,
    owner_id: Optional[int] = None,
    at_time: Optional[datetime] = None,
) -> ActiveCommissionPolicy:
    """Resolve effective commission policy: owner-specific override -> platform config -> default."""
    now = at_time or datetime.utcnow()

    if owner_id is not None:
        owner_res = await db.execute(
            select(CommissionConfig)
            .filter(
                CommissionConfig.scope == "owner",
                CommissionConfig.owner_id == owner_id,
                CommissionConfig.is_active == True,
                CommissionConfig.effective_from <= now,
                or_(CommissionConfig.effective_until.is_(None), CommissionConfig.effective_until > now),
            )
            .order_by(CommissionConfig.effective_from.desc(), CommissionConfig.id.desc())
            .limit(1)
        )
        owner_cfg = owner_res.scalar_one_or_none()
        if owner_cfg:
            return ActiveCommissionPolicy(
                config_id=owner_cfg.id,
                scope="owner",
                commission_rate=_q(Decimal(str(owner_cfg.commission_rate))),
                tax_rate=_q(Decimal(str(owner_cfg.tax_rate or 0))),
                gateway_fee_bearer=owner_cfg.gateway_fee_bearer or "platform",
            )

    platform_res = await db.execute(
        select(CommissionConfig)
        .filter(
            CommissionConfig.scope == "platform",
            CommissionConfig.is_active == True,
            CommissionConfig.effective_from <= now,
            or_(CommissionConfig.effective_until.is_(None), CommissionConfig.effective_until > now),
        )
        .order_by(CommissionConfig.effective_from.desc(), CommissionConfig.id.desc())
        .limit(1)
    )
    platform_cfg = platform_res.scalar_one_or_none()
    if platform_cfg:
        return ActiveCommissionPolicy(
            config_id=platform_cfg.id,
            scope="platform",
            commission_rate=_q(Decimal(str(platform_cfg.commission_rate))),
            tax_rate=_q(Decimal(str(platform_cfg.tax_rate or 0))),
            gateway_fee_bearer=platform_cfg.gateway_fee_bearer or "platform",
        )

    return ActiveCommissionPolicy(
        config_id=None,
        scope="default",
        commission_rate=_q(Decimal(str(settings.DEFAULT_PLATFORM_COMMISSION_RATE))),
        tax_rate=_q(Decimal(str(settings.DEFAULT_TAX_RATE))),
        gateway_fee_bearer="platform",
    )


def calculate_booking_financials(
    *,
    base_amount: Decimal,
    discount_amount: Decimal,
    policy: ActiveCommissionPolicy,
    currency: str = "INR",
    gateway_fee_amount: Decimal = Decimal("0.00"),
) -> BookingPriceBreakdown:
    """
    Calculate deterministic Decimal booking pricing and marketplace allocation.
    Platform commission is applied to net_booking_amount (after discount).
    Gateway fees are NEVER silently deducted from owner earnings; they are only
    allocated to owner if policy.gateway_fee_bearer explicitly specifies 'split'.
    """
    base = _q(base_amount)
    disc = _q(min(discount_amount, base))
    net_booking = _q(base - disc)
    tax = _q((net_booking * policy.tax_rate) / Decimal("100"))
    final_payable = _q(net_booking + tax)

    commission = _q((net_booking * policy.commission_rate) / Decimal("100"))
    owner_gross = _q(net_booking - commission)

    gw_fee = _q(gateway_fee_amount)
    if policy.gateway_fee_bearer == "split" and gw_fee > Decimal("0.00"):
        owner_fee_deduction = _q(gw_fee / Decimal("2"))
    else:
        owner_fee_deduction = Decimal("0.00")

    owner_net = _q(max(Decimal("0.00"), owner_gross - owner_fee_deduction))

    return BookingPriceBreakdown(
        currency=currency,
        base_amount=base,
        discount_amount=disc,
        net_booking_amount=net_booking,
        tax_amount=tax,
        final_payable_amount=final_payable,
        commission_rate=policy.commission_rate,
        commission_amount=commission,
        owner_gross_share=owner_gross,
        gateway_fee_amount=gw_fee,
        owner_fee_deduction=owner_fee_deduction,
        owner_net_earnings=owner_net,
        gateway_fee_bearer=policy.gateway_fee_bearer,
    )
