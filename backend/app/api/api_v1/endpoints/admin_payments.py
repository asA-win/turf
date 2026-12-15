import csv
import io
import secrets
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import get_current_user, resolve_user_from_claims
from app.core.websocket_manager import ws_manager
from app.db.models import (
    AdminAuditLog,
    Booking,
    BookingAllocation,
    CommissionAgreement,
    CommissionConfig,
    OwnerPayoutAccount,
    Payment,
    Payout,
    Refund,
    Slot,
    Turf,
    User,
)
from app.db.session import get_db
from app.services.booking_availability import format_duration_label
from app.services.payment_gateway import GatewayError, get_payment_gateway

router = APIRouter()


def _q(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


async def _require_admin(db: AsyncSession, current_user: dict) -> User:
    user = await resolve_user_from_claims(db, current_user)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Admin privileges required")
    return user


class CommissionConfigCreateRequest(BaseModel):
    scope: str = Field(default="platform")  # 'platform' or 'owner'
    owner_id: Optional[int] = None
    commission_rate: float = Field(ge=0.0, le=100.0)
    tax_rate: float = Field(default=0.0, ge=0.0, le=50.0)
    gateway_fee_bearer: str = Field(default="platform")  # 'platform', 'customer', 'split'
    effective_from: Optional[datetime] = None
    notes: Optional[str] = None


class PayoutAccountReviewRequest(BaseModel):
    verification_status: str  # 'verified', 'restricted', 'rejected'
    rejection_reason: Optional[str] = None


class InitiatePayoutRequest(BaseModel):
    owner_id: int
    idempotency_key: Optional[str] = None


@router.get("/overview")
async def admin_payments_overview(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await _require_admin(db, current_user)

    payments = (await db.execute(select(Payment))).scalars().all()
    allocations = (await db.execute(select(BookingAllocation))).scalars().all()
    payouts = (await db.execute(select(Payout))).scalars().all()
    refunds = (await db.execute(select(Refund))).scalars().all()

    total_customer_payments = sum((Decimal(str(p.amount or 0)) for p in payments if p.status == "captured"), Decimal("0.00"))
    failed_transactions_count = sum(1 for p in payments if p.status == "failed")
    total_gateway_fees = sum((Decimal(str(p.gateway_fee or 0)) for p in payments if p.status == "captured"), Decimal("0.00"))

    total_platform_commission = sum(
        (Decimal(str(a.commission_amount or 0)) for a in allocations if a.settlement_status != "pending"),
        Decimal("0.00"),
    )
    total_owner_earnings = sum(
        (Decimal(str(a.owner_net_earnings or 0)) for a in allocations if a.settlement_status != "pending"),
        Decimal("0.00"),
    )
    pending_settlements = sum(
        (Decimal(str(a.owner_net_earnings or 0)) for a in allocations if a.settlement_status in ("pending", "available")),
        Decimal("0.00"),
    )
    completed_payouts = sum(
        (Decimal(str(p.amount or 0)) for p in payouts if p.status == "completed"),
        Decimal("0.00"),
    )
    total_refunds = sum(
        (Decimal(str(r.refund_amount or 0)) for r in refunds if r.status == "completed"),
        Decimal("0.00"),
    )

    return {
        "currency": "INR",
        "total_customer_payments": float(_q(total_customer_payments)),
        "total_owner_earnings": float(_q(total_owner_earnings)),
        "total_platform_commission": float(_q(total_platform_commission)),
        "pending_settlements": float(_q(pending_settlements)),
        "completed_payouts": float(_q(completed_payouts)),
        "failed_transactions_count": failed_transactions_count,
        "total_refunds": float(_q(total_refunds)),
        "total_gateway_fees": float(_q(total_gateway_fees)),
    }


@router.get("/transactions")
async def admin_list_transactions(
    status: Optional[str] = None,
    purpose: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await _require_admin(db, current_user)
    query = (
        select(Payment, Booking, Slot, Turf, User)
        .outerjoin(Booking, Payment.booking_id == Booking.id)
        .outerjoin(Slot, Booking.slot_id == Slot.id)
        .outerjoin(Turf, Booking.turf_id == Turf.id)
        .outerjoin(User, Payment.user_id == User.id)
        .order_by(Payment.created_at.desc())
    )
    if status:
        query = query.filter(Payment.status == status)
    if purpose:
        query = query.filter(Payment.purpose == purpose)
    rows = (await db.execute(query.limit(200))).all()
    results = []
    for p, b, s, t, u in rows:
        b_start = (b.start_time or (s.start_time if s else None)) if b else None
        b_end = (
            (b.end_time or (b_start + timedelta(minutes=int(b.duration_minutes or 60)) if b_start else None))
            if b
            else None
        )
        dur_mins = (b.duration_minutes or 60) if b else None
        results.append({
            "id": p.id,
            "user_id": p.user_id,
            "customer_name": (u.full_name or u.email) if u else None,
            "booking_id": p.booking_id,
            "tournament_registration_id": p.tournament_registration_id,
            "purpose": p.purpose,
            "provider": p.provider,
            "order_id": p.provider_order_id,
            "payment_id": p.provider_payment_id,
            "currency": p.currency,
            "amount": float(p.amount),
            "wallet_amount_used": float(p.wallet_amount_used or 0),
            "gateway_amount": float(p.gateway_amount or 0),
            "gateway_fee": float(p.gateway_fee or 0),
            "status": p.status,
            "failure_reason": p.failure_reason,
            "paid_at": p.paid_at.isoformat() if p.paid_at else None,
            "created_at": p.created_at.isoformat() if p.created_at else None,
            "turf_name": t.name if t else None,
            "booking_start_time": b_start.isoformat() if b_start else None,
            "booking_end_time": b_end.isoformat() if b_end else None,
            "duration_minutes": dur_mins,
            "duration_label": format_duration_label(dur_mins) if dur_mins else None,
            "booking_status": b.status if b else None,
            "refund_status": b.refund_status if b else None,
            "commission_amount": float(b.commission_amount or 0) if b else None,
            "owner_share_amount": float(b.owner_share_amount or 0) if b else None,
        })
    return results


@router.get("/commission-configs")
async def admin_list_commission_configs(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await _require_admin(db, current_user)
    res = await db.execute(select(CommissionConfig).order_by(CommissionConfig.effective_from.desc(), CommissionConfig.id.desc()))
    return [
        {
            "id": c.id,
            "scope": c.scope,
            "owner_id": c.owner_id,
            "commission_rate": float(c.commission_rate),
            "tax_rate": float(c.tax_rate or 0),
            "gateway_fee_bearer": c.gateway_fee_bearer,
            "effective_from": c.effective_from.isoformat() if c.effective_from else None,
            "effective_until": c.effective_until.isoformat() if c.effective_until else None,
            "is_active": c.is_active,
            "notes": c.notes,
            "created_at": c.created_at.isoformat() if c.created_at else None,
        }
        for c in res.scalars().all()
    ]


@router.post("/commission-configs")
async def admin_create_commission_config(
    req: CommissionConfigCreateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    admin = await _require_admin(db, current_user)
    if req.scope not in ("platform", "owner"):
        raise HTTPException(status_code=400, detail="scope must be 'platform' or 'owner'")
    if req.scope == "owner" and not req.owner_id:
        raise HTTPException(status_code=400, detail="owner_id is required when scope is 'owner'")
    if req.gateway_fee_bearer not in ("platform", "customer", "split"):
        raise HTTPException(status_code=400, detail="Invalid gateway_fee_bearer")

    effective_from = req.effective_from or datetime.utcnow()
    cfg = CommissionConfig(
        scope=req.scope,
        owner_id=req.owner_id if req.scope == "owner" else None,
        commission_rate=_q(Decimal(str(req.commission_rate))),
        tax_rate=_q(Decimal(str(req.tax_rate))),
        gateway_fee_bearer=req.gateway_fee_bearer,
        effective_from=effective_from,
        is_active=True,
        created_by=admin.id,
        notes=req.notes,
    )
    db.add(cfg)
    db.add(AdminAuditLog(
        admin_id=admin.id,
        action="UPDATE_COMMISSION_CONFIG",
        target_type=req.scope,
        target_id=req.owner_id,
        details=f"Set {req.scope} commission to {req.commission_rate}% effective {effective_from.isoformat()}",
    ))
    await db.commit()
    await db.refresh(cfg)
    return {
        "id": cfg.id,
        "scope": cfg.scope,
        "owner_id": cfg.owner_id,
        "commission_rate": float(cfg.commission_rate),
        "tax_rate": float(cfg.tax_rate),
        "gateway_fee_bearer": cfg.gateway_fee_bearer,
        "effective_from": cfg.effective_from.isoformat(),
        "is_active": cfg.is_active,
    }


@router.get("/payout-accounts")
async def admin_list_payout_accounts(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await _require_admin(db, current_user)
    res = await db.execute(select(OwnerPayoutAccount).order_by(OwnerPayoutAccount.updated_at.desc()))
    accounts = res.scalars().all()
    owner_ids = [a.owner_id for a in accounts]
    owners_map = {}
    if owner_ids:
        u_res = await db.execute(select(User).filter(User.id.in_(owner_ids)))
        owners_map = {u.id: u for u in u_res.scalars().all()}
    return [
        {
            "id": a.id,
            "owner_id": a.owner_id,
            "owner_name": owners_map[a.owner_id].full_name if a.owner_id in owners_map else None,
            "owner_email": owners_map[a.owner_id].email if a.owner_id in owners_map else None,
            "provider": a.provider,
            "provider_account_id": a.provider_account_id,
            "account_holder_name": a.account_holder_name,
            "bank_name": a.bank_name,
            "account_last4": a.account_last4,
            "ifsc_code": a.ifsc_code,
            "upi_id": a.upi_id,
            "verification_status": a.verification_status,
            "payouts_enabled": a.payouts_enabled,
            "rejection_reason": a.rejection_reason,
            "verified_at": a.verified_at.isoformat() if a.verified_at else None,
        }
        for a in accounts
    ]


@router.post("/payout-accounts/{account_id}/review")
async def admin_review_payout_account(
    account_id: int,
    req: PayoutAccountReviewRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    admin = await _require_admin(db, current_user)
    if req.verification_status not in ("verified", "restricted", "rejected"):
        raise HTTPException(status_code=400, detail="Invalid verification_status")

    res = await db.execute(select(OwnerPayoutAccount).filter(OwnerPayoutAccount.id == account_id))
    acc = res.scalar_one_or_none()
    if not acc:
        raise HTTPException(status_code=404, detail="Payout account not found")

    acc.verification_status = req.verification_status
    acc.payouts_enabled = req.verification_status == "verified"
    acc.rejection_reason = req.rejection_reason if req.verification_status in ("restricted", "rejected") else None
    if req.verification_status == "verified":
        acc.verified_at = datetime.utcnow()
        acc.verified_by = admin.id
    db.add(acc)
    db.add(AdminAuditLog(
        admin_id=admin.id,
        action="REVIEW_PAYOUT_ACCOUNT",
        target_type="owner_payout_account",
        target_id=acc.id,
        details=f"Marked payout account {acc.id} for owner {acc.owner_id} as {req.verification_status}",
    ))
    await db.commit()
    await ws_manager.send_to_user(
        acc.owner_id,
        {
            "type": "payout_account_updated",
            "verification_status": acc.verification_status,
            "payouts_enabled": acc.payouts_enabled,
        },
    )
    return {
        "id": acc.id,
        "verification_status": acc.verification_status,
        "payouts_enabled": acc.payouts_enabled,
    }


@router.get("/payouts")
async def admin_list_payouts(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await _require_admin(db, current_user)
    res = await db.execute(select(Payout).order_by(Payout.created_at.desc()).limit(200))
    return [
        {
            "id": p.id,
            "owner_id": p.owner_id,
            "amount": float(p.amount),
            "currency": p.currency,
            "provider": p.provider,
            "provider_transfer_id": p.provider_transfer_id,
            "status": p.status,
            "failure_reason": p.failure_reason,
            "settled_at": p.settled_at.isoformat() if p.settled_at else None,
            "created_at": p.created_at.isoformat() if p.created_at else None,
        }
        for p in res.scalars().all()
    ]


@router.post("/payouts/initiate")
async def admin_initiate_owner_payout(
    req: InitiatePayoutRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    admin = await _require_admin(db, current_user)
    acc_res = await db.execute(
        select(OwnerPayoutAccount).filter(OwnerPayoutAccount.owner_id == req.owner_id)
    )
    acc = acc_res.scalar_one_or_none()
    if not acc or acc.verification_status != "verified" or not acc.payouts_enabled:
        raise HTTPException(
            status_code=400,
            detail="Owner payout account is not verified and enabled for payouts.",
        )

    idem = (req.idempotency_key or "").strip() or f"payout_{req.owner_id}_{secrets.token_hex(8)}"
    existing_payout = (await db.execute(select(Payout).filter(Payout.idempotency_key == idem))).scalar_one_or_none()
    if existing_payout:
        return {"payout_id": existing_payout.id, "status": existing_payout.status, "amount": float(existing_payout.amount)}

    alloc_res = await db.execute(
        select(BookingAllocation).filter(
            BookingAllocation.owner_id == req.owner_id,
            BookingAllocation.settlement_status == "available",
        )
    )
    available_allocs = alloc_res.scalars().all()
    total_amount = _q(sum((Decimal(str(a.owner_net_earnings or 0)) for a in available_allocs), Decimal("0.00")))
    if total_amount <= Decimal("0.00"):
        raise HTTPException(status_code=400, detail="No available payout balance for this owner.")

    payout = Payout(
        owner_id=req.owner_id,
        payout_account_id=acc.id,
        provider=acc.provider,
        idempotency_key=idem,
        currency="INR",
        amount=total_amount,
        status="pending",
        initiated_by=admin.id,
    )
    db.add(payout)
    await db.flush()

    gw = get_payment_gateway()
    if acc.provider_account_id and gw.is_configured():
        try:
            tr = await gw.create_transfer(
                account_id=acc.provider_account_id,
                amount=total_amount,
                currency="INR",
                notes={"payout_id": str(payout.id), "owner_id": str(req.owner_id)},
            )
            payout.provider_transfer_id = tr.transfer_id
            payout.status = "completed" if tr.status == "processed" else "processing"
            if payout.status == "completed":
                payout.settled_at = datetime.utcnow()
        except GatewayError as exc:
            payout.status = "failed"
            payout.failure_reason = exc.message[:255]
            db.add(payout)
            await db.commit()
            raise HTTPException(status_code=exc.status_code, detail=exc.message)
    else:
        raise HTTPException(
            status_code=503,
            detail="Payment gateway linked account transfer requires configured Razorpay Route credentials and provider_account_id.",
        )

    for a in available_allocs:
        a.payout_id = payout.id
        a.settlement_status = "settled" if payout.status == "completed" else "processing"
        if payout.status == "completed":
            a.settled_at = datetime.utcnow()
        db.add(a)

    db.add(AdminAuditLog(
        admin_id=admin.id,
        action="INITIATE_PAYOUT",
        target_type="payout",
        target_id=payout.id,
        details=f"Initiated payout of INR {total_amount} to owner {req.owner_id}",
    ))
    await db.commit()
    await ws_manager.send_to_user(
        req.owner_id,
        {"type": "payout_updated", "payout_id": payout.id, "status": payout.status, "amount": float(total_amount)},
    )
    return {
        "payout_id": payout.id,
        "status": payout.status,
        "amount": float(total_amount),
        "provider_transfer_id": payout.provider_transfer_id,
    }


@router.get("/refunds")
async def admin_list_refunds(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await _require_admin(db, current_user)
    res = await db.execute(select(Refund).order_by(Refund.created_at.desc()).limit(200))
    return [
        {
            "id": r.id,
            "payment_id": r.payment_id,
            "booking_id": r.booking_id,
            "provider": r.provider,
            "provider_refund_id": r.provider_refund_id,
            "original_amount": float(r.original_amount),
            "refund_amount": float(r.refund_amount),
            "penalty_amount": float(r.penalty_amount or 0),
            "refund_type": r.refund_type,
            "refund_destination": r.refund_destination,
            "status": r.status,
            "reason": r.reason,
            "failure_reason": r.failure_reason,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in res.scalars().all()
    ]


@router.get("/export")
async def admin_export_transactions_csv(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await _require_admin(db, current_user)
    res = await db.execute(select(Payment).order_by(Payment.created_at.desc()))
    payments = res.scalars().all()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["ID", "User ID", "Booking ID", "Purpose", "Provider", "Order ID", "Payment ID", "Currency", "Amount", "Gateway Fee", "Status", "Paid At"])
    for p in payments:
        writer.writerow([
            p.id,
            p.user_id,
            p.booking_id or "",
            p.purpose,
            p.provider,
            p.provider_order_id or "",
            p.provider_payment_id or "",
            p.currency,
            f"{Decimal(str(p.amount)):.2f}",
            f"{Decimal(str(p.gateway_fee or 0)):.2f}",
            p.status,
            p.paid_at.isoformat() if p.paid_at else "",
        ])

    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=turf_transactions_report.csv"},
    )
