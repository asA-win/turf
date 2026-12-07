from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import get_current_user, resolve_user_from_claims
from app.db.models import (
    Booking,
    BookingAllocation,
    CommissionAgreement,
    OwnerPayoutAccount,
    Payout,
    Turf,
)
from app.db.session import get_db
from app.services.commission_service import get_effective_commission_policy
from app.services.payment_gateway import GatewayError, get_payment_gateway

router = APIRouter()


def _q(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


async def _require_owner(db: AsyncSession, current_user: dict):
    user = await resolve_user_from_claims(db, current_user)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    if user.role not in ("owner", "admin"):
        raise HTTPException(status_code=403, detail="Owner access required")
    return user


class PayoutAccountSetupRequest(BaseModel):
    account_holder_name: str = Field(min_length=2, max_length=128)
    account_number: str = Field(min_length=6, max_length=32)
    ifsc_code: str = Field(min_length=11, max_length=16)
    bank_name: Optional[str] = None
    upi_id: Optional[str] = None
    business_type: str = "individual"


@router.get("/payout-account")
async def get_owner_payout_account(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    owner = await _require_owner(db, current_user)
    res = await db.execute(
        select(OwnerPayoutAccount).filter(OwnerPayoutAccount.owner_id == owner.id)
    )
    acc = res.scalar_one_or_none()
    if not acc:
        return {
            "configured": False,
            "verification_status": "not_configured",
            "payouts_enabled": False,
            "account_holder_name": None,
            "bank_name": None,
            "account_last4": None,
            "ifsc_code": None,
            "upi_id": None,
            "provider": "razorpay_route",
            "provider_account_id": None,
            "rejection_reason": None,
        }
    return {
        "configured": True,
        "id": acc.id,
        "verification_status": acc.verification_status,
        "payouts_enabled": acc.payouts_enabled,
        "account_holder_name": acc.account_holder_name,
        "bank_name": acc.bank_name,
        "account_last4": acc.account_last4,
        "ifsc_code": acc.ifsc_code,
        "upi_id": acc.upi_id,
        "provider": acc.provider,
        "provider_account_id": acc.provider_account_id,
        "rejection_reason": acc.rejection_reason,
        "verified_at": acc.verified_at.isoformat() if acc.verified_at else None,
    }


@router.post("/payout-account")
async def setup_owner_payout_account(
    req: PayoutAccountSetupRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    owner = await _require_owner(db, current_user)
    if owner.role == "owner" and owner.owner_status != "approved":
        raise HTTPException(
            status_code=403,
            detail="Your owner account must be approved by an admin before configuring payouts.",
        )

    clean_acc = req.account_number.strip().replace(" ", "")
    if not clean_acc.isdigit() or len(clean_acc) < 6:
        raise HTTPException(status_code=400, detail="Invalid bank account number")
    last4 = clean_acc[-4:]
    clean_ifsc = req.ifsc_code.strip().upper()

    gw = get_payment_gateway()
    provider_account_id: Optional[str] = None
    verification_status = "verification_pending"
    payouts_enabled = False

    if gw.is_configured():
        try:
            gw_acc = await gw.create_linked_account(
                owner_id=owner.id,
                email=owner.email or f"owner{owner.id}@turf.local",
                phone=owner.phone or "+919999999999",
                legal_business_name=owner.business_name or req.account_holder_name,
                business_type=req.business_type,
                account_holder_name=req.account_holder_name.strip(),
                account_number=clean_acc,
                ifsc_code=clean_ifsc,
            )
            provider_account_id = gw_acc.account_id
            verification_status = gw_acc.verification_status
            payouts_enabled = gw_acc.payouts_enabled
        except GatewayError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message)

    res = await db.execute(
        select(OwnerPayoutAccount).filter(OwnerPayoutAccount.owner_id == owner.id)
    )
    acc = res.scalar_one_or_none()
    if not acc:
        acc = OwnerPayoutAccount(
            owner_id=owner.id,
            provider="razorpay_route",
            provider_account_id=provider_account_id,
            account_holder_name=req.account_holder_name.strip(),
            bank_name=(req.bank_name or "").strip() or None,
            account_last4=last4,
            ifsc_code=clean_ifsc,
            upi_id=(req.upi_id or "").strip() or None,
            business_type=req.business_type,
            verification_status=verification_status,
            payouts_enabled=payouts_enabled,
        )
    else:
        acc.provider_account_id = provider_account_id or acc.provider_account_id
        acc.account_holder_name = req.account_holder_name.strip()
        acc.bank_name = (req.bank_name or "").strip() or acc.bank_name
        acc.account_last4 = last4
        acc.ifsc_code = clean_ifsc
        acc.upi_id = (req.upi_id or "").strip() or None
        acc.business_type = req.business_type
        acc.verification_status = verification_status
        acc.payouts_enabled = payouts_enabled
        acc.rejection_reason = None

    db.add(acc)
    await db.commit()
    await db.refresh(acc)

    return {
        "configured": True,
        "id": acc.id,
        "verification_status": acc.verification_status,
        "payouts_enabled": acc.payouts_enabled,
        "account_holder_name": acc.account_holder_name,
        "bank_name": acc.bank_name,
        "account_last4": acc.account_last4,
        "ifsc_code": acc.ifsc_code,
        "upi_id": acc.upi_id,
        "provider_account_id": acc.provider_account_id,
    }


@router.get("/earnings")
async def get_owner_earnings(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    owner = await _require_owner(db, current_user)
    policy = await get_effective_commission_policy(db, owner_id=owner.id)

    alloc_res = await db.execute(
        select(BookingAllocation)
        .filter(BookingAllocation.owner_id == owner.id)
        .order_by(BookingAllocation.created_at.desc())
    )
    allocations = alloc_res.scalars().all()

    total_gross = Decimal("0.00")
    total_commission = Decimal("0.00")
    total_fee_deductions = Decimal("0.00")
    total_refund_adjustments = Decimal("0.00")
    total_net_earnings = Decimal("0.00")
    pending_settlements = Decimal("0.00")
    available_payout_balance = Decimal("0.00")
    completed_payouts_from_alloc = Decimal("0.00")

    booking_ids = [a.booking_id for a in allocations]
    bookings_map = {}
    if booking_ids:
        b_res = await db.execute(select(Booking).filter(Booking.id.in_(booking_ids)))
        bookings_map = {b.id: b for b in b_res.scalars().all()}

    turf_ids = list({a.turf_id for a in allocations})
    turfs_map = {}
    if turf_ids:
        t_res = await db.execute(select(Turf).filter(Turf.id.in_(turf_ids)))
        turfs_map = {t.id: t for t in t_res.scalars().all()}

    transactions = []
    for a in allocations:
        gross = Decimal(str(a.gross_amount or 0))
        comm = Decimal(str(a.commission_amount or 0))
        fee_ded = Decimal(str(a.owner_fee_deduction or 0))
        ref_ded = Decimal(str(a.owner_refund_deduction or 0))
        net = Decimal(str(a.owner_net_earnings or 0))

        if a.settlement_status != "pending":
            total_gross += gross
            total_commission += comm
            total_fee_deductions += fee_ded
            total_refund_adjustments += ref_ded
            total_net_earnings += net

        if a.settlement_status == "pending":
            pending_settlements += net
        elif a.settlement_status == "available":
            available_payout_balance += net
        elif a.settlement_status == "settled":
            completed_payouts_from_alloc += net

        b = bookings_map.get(a.booking_id)
        t = turfs_map.get(a.turf_id)
        transactions.append({
            "allocation_id": a.id,
            "booking_id": a.booking_id,
            "turf_id": a.turf_id,
            "turf_name": t.name if t else "Turf",
            "pass_code": b.pass_code if b else None,
            "booking_status": b.status if b else None,
            "payment_status": b.payment_status if b else None,
            "currency": a.currency,
            "gross_amount": float(gross),
            "discount_amount": float(a.discount_amount or 0),
            "commission_rate": float(a.commission_rate or 0),
            "commission_amount": float(comm),
            "owner_gross_share": float(a.owner_gross_share or 0),
            "gateway_fee_deduction": float(fee_ded),
            "refund_adjustment": float(ref_ded),
            "net_owner_earnings": float(net),
            "settlement_status": a.settlement_status,
            "created_at": a.created_at.isoformat() if a.created_at else None,
        })

    payouts_res = await db.execute(
        select(Payout).filter(Payout.owner_id == owner.id).order_by(Payout.created_at.desc())
    )
    payouts_list = [
        {
            "id": p.id,
            "amount": float(p.amount),
            "currency": p.currency,
            "status": p.status,
            "provider_transfer_id": p.provider_transfer_id,
            "settled_at": p.settled_at.isoformat() if p.settled_at else None,
            "created_at": p.created_at.isoformat() if p.created_at else None,
        }
        for p in payouts_res.scalars().all()
    ]

    return {
        "currency": "INR",
        "current_commission_rate": float(policy.commission_rate),
        "total_booking_revenue": float(_q(total_gross)),
        "platform_commission_deducted": float(_q(total_commission)),
        "gateway_fees_allocated": float(_q(total_fee_deductions)),
        "refund_adjustments": float(_q(total_refund_adjustments)),
        "net_owner_earnings": float(_q(total_net_earnings)),
        "pending_settlements": float(_q(pending_settlements)),
        "available_payout_balance": float(_q(available_payout_balance)),
        "completed_payouts": float(_q(completed_payouts_from_alloc)),
        "transactions": transactions,
        "payouts": payouts_list,
    }


@router.get("/commission-agreement")
async def get_commission_agreement(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    owner = await _require_owner(db, current_user)
    policy = await get_effective_commission_policy(db, owner_id=owner.id)
    res = await db.execute(
        select(CommissionAgreement)
        .filter(CommissionAgreement.owner_id == owner.id)
        .order_by(CommissionAgreement.created_at.desc())
        .limit(1)
    )
    agreement = res.scalar_one_or_none()
    return {
        "current_commission_rate": float(policy.commission_rate),
        "gateway_fee_bearer": policy.gateway_fee_bearer,
        "accepted": bool(agreement and agreement.accepted and Decimal(str(agreement.commission_rate)) == policy.commission_rate),
        "accepted_at": agreement.accepted_at.isoformat() if agreement and agreement.accepted_at else None,
        "version": agreement.version if agreement else "v1.0",
        "terms_text": (
            f"Platform Marketplace Commission Agreement: A {float(policy.commission_rate)}% platform commission "
            f"applies to confirmed online bookings. Gateway fees are borne by {policy.gateway_fee_bearer}. "
            "Payouts are settled only to verified payout accounts."
        ),
    }


@router.post("/commission-agreement/accept")
async def accept_commission_agreement(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    owner = await _require_owner(db, current_user)
    policy = await get_effective_commission_policy(db, owner_id=owner.id)
    terms_text = (
        f"Platform Marketplace Commission Agreement: {float(policy.commission_rate)}% commission; "
        f"gateway fee bearer: {policy.gateway_fee_bearer}."
    )
    client_ip = request.client.host if request.client else None
    agreement = CommissionAgreement(
        owner_id=owner.id,
        commission_config_id=policy.config_id,
        commission_rate=policy.commission_rate,
        version="v1.0",
        terms_text=terms_text,
        accepted=True,
        accepted_at=datetime.utcnow(),
        ip_address=client_ip,
    )
    db.add(agreement)
    await db.commit()
    await db.refresh(agreement)
    return {
        "accepted": True,
        "commission_rate": float(agreement.commission_rate),
        "accepted_at": agreement.accepted_at.isoformat(),
    }
