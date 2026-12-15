import json
import secrets
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import get_current_user, resolve_user_from_claims
from app.core.websocket_manager import ws_manager
from app.db.models import (
    Payment,
    PaymentAttempt,
    Tournament,
    TournamentPayment,
    TournamentRegistration,
    Turf,
)
from app.db.session import get_db
from app.services.booking_availability import (
    calculate_duration_base_amount,
    validate_duration_minutes,
)
from app.services.commission_service import (
    calculate_booking_financials,
    get_effective_commission_policy,
)
from app.services.coupon_service import CouponError, validate_and_calculate_coupon
from app.services.payment_gateway import GatewayError, GatewayPaymentResult, get_payment_gateway, to_minor_units
from app.services.payment_orchestrator import (
    confirm_payment_from_gateway,
    fail_payment_and_release,
    initiate_booking_payment,
)

router = APIRouter()


def _q(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class CouponValidateRequest(BaseModel):
    code: str
    turf_id: int
    base_amount: float = Field(gt=0)


class BookingQuoteRequest(BaseModel):
    turf_id: int
    booking_type: str = "full"
    duration_minutes: int = Field(default=60, ge=60, le=240)
    player_count: int = Field(default=1, ge=1, le=30)
    coupon_code: Optional[str] = None


class BookingPaymentInitiateRequest(BaseModel):
    turf_id: int
    slot_id: int
    booking_type: str = "full"
    duration_minutes: int = Field(default=60, ge=60, le=240)
    start_time: Optional[datetime] = None
    player_count: int = Field(default=1, ge=1, le=30)
    extras: Optional[str] = None
    coupon_code: Optional[str] = None
    use_wallet: bool = False
    idempotency_key: Optional[str] = None


class TournamentPaymentInitiateRequest(BaseModel):
    tournament_id: int
    team_name: str
    team_tag: Optional[str] = None
    captain_name: str
    contact_phone: str
    contact_email: Optional[str] = None
    emergency_contact: Optional[str] = None
    jersey_color: str = "Neon Green"
    skill_level: str = "Intermediate / Club"
    players_json: Optional[str] = None
    players_count: int = 1
    special_requests: Optional[str] = None
    idempotency_key: Optional[str] = None


class WalletTopupInitiateRequest(BaseModel):
    amount: float = Field(gt=0, le=100000)
    idempotency_key: Optional[str] = None


class PaymentVerifyRequest(BaseModel):
    payment_id: int
    razorpay_order_id: str
    razorpay_payment_id: str
    razorpay_signature: str


class PaymentFailRequest(BaseModel):
    reason: Optional[str] = "Payment cancelled or failed by user"


class PaymentSimulateRequest(BaseModel):
    payment_id: int
    outcome: str = Field(default="success")  # 'success' or 'failure'
    reason: Optional[str] = None


@router.post("/coupons/validate")
async def validate_coupon_endpoint(
    req: CouponValidateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = await resolve_user_from_claims(db, current_user)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    try:
        res = await validate_and_calculate_coupon(
            db,
            code=req.code,
            user_id=user.id,
            turf_id=req.turf_id,
            base_amount=Decimal(str(req.base_amount)),
        )
    except CouponError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)

    return {
        "valid": True,
        "offer_id": res.offer_id,
        "code": res.code,
        "title": res.title,
        "discount_type": res.discount_type,
        "discount_value": float(res.discount_value),
        "discount_amount": float(res.discount_amount),
    }


@router.post("/bookings/quote")
async def quote_booking_price(
    req: BookingQuoteRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = await resolve_user_from_claims(db, current_user)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")

    turf_res = await db.execute(select(Turf).filter(Turf.id == req.turf_id))
    turf = turf_res.scalar_one_or_none()
    if not turf:
        raise HTTPException(status_code=404, detail="Turf not found")

    validate_duration_minutes(req.duration_minutes)
    hourly = Decimal(str(turf.price_per_hour or 0))
    base_amount = calculate_duration_base_amount(
        price_per_hour=hourly,
        duration_minutes=req.duration_minutes,
        booking_type=req.booking_type,
        player_count=req.player_count,
    )

    discount_amount = Decimal("0.00")
    applied_code: Optional[str] = None
    if req.coupon_code and req.coupon_code.strip():
        try:
            c_res = await validate_and_calculate_coupon(
                db,
                code=req.coupon_code,
                user_id=user.id,
                turf_id=req.turf_id,
                base_amount=base_amount,
            )
            discount_amount = c_res.discount_amount
            applied_code = c_res.code
        except CouponError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message)

    policy = await get_effective_commission_policy(db, owner_id=turf.owner_id)
    breakdown = calculate_booking_financials(
        base_amount=base_amount,
        discount_amount=discount_amount,
        policy=policy,
        currency=turf.currency or "INR",
    )
    return {
        "currency": breakdown.currency,
        "base_amount": float(breakdown.base_amount),
        "discount_amount": float(breakdown.discount_amount),
        "coupon_code": applied_code,
        "tax_amount": float(breakdown.tax_amount),
        "final_payable_amount": float(breakdown.final_payable_amount),
    }


@router.post("/bookings/initiate")
async def initiate_booking_checkout(
    req: BookingPaymentInitiateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = await resolve_user_from_claims(db, current_user)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")

    validate_duration_minutes(req.duration_minutes)
    idem = (req.idempotency_key or "").strip() or f"bk_{user.id}_{req.slot_id}_{secrets.token_hex(8)}"
    return await initiate_booking_payment(
        db,
        user_id=user.id,
        turf_id=req.turf_id,
        slot_id=req.slot_id,
        booking_type=req.booking_type,
        duration_minutes=req.duration_minutes,
        start_time=req.start_time,
        player_count=req.player_count,
        extras=req.extras,
        coupon_code=req.coupon_code,
        use_wallet=req.use_wallet,
        idempotency_key=idem,
    )


@router.post("/tournaments/initiate")
async def initiate_tournament_payment(
    req: TournamentPaymentInitiateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = await resolve_user_from_claims(db, current_user)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")

    t_res = await db.execute(select(Tournament).filter(Tournament.id == req.tournament_id))
    tourn = t_res.scalar_one_or_none()
    if not tourn:
        raise HTTPException(status_code=404, detail="Tournament not found")

    if (tourn.registered_teams_count or 0) >= (tourn.total_teams or 16):
        raise HTTPException(status_code=400, detail="Tournament is already full")

    dup_res = await db.execute(
        select(TournamentRegistration).filter(
            TournamentRegistration.tournament_id == tourn.id,
            TournamentRegistration.user_id == user.id,
            TournamentRegistration.status.in_(["Approved", "Pending"]),
        )
    )
    if dup_res.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="You have already registered for this tournament")

    entry_fee = _q(Decimal(str(tourn.entry_fee or 0)))
    idem = (req.idempotency_key or "").strip() or f"tourn_{user.id}_{tourn.id}_{secrets.token_hex(8)}"

    existing_pay = (await db.execute(select(Payment).filter(Payment.idempotency_key == idem))).scalar_one_or_none()
    if existing_pay:
        return {
            "payment_id": existing_pay.id,
            "registration_id": existing_pay.tournament_registration_id,
            "order_id": existing_pay.provider_order_id,
            "amount": float(existing_pay.amount),
            "currency": existing_pay.currency,
            "status": existing_pay.status,
            "checkout_key": getattr(get_payment_gateway(), "key_id", None),
        }

    # Free tournament: approve directly without gateway
    if entry_fee <= Decimal("0.00"):
        reg = TournamentRegistration(
            tournament_id=tourn.id,
            user_id=user.id,
            team_name=req.team_name.strip(),
            team_tag=req.team_tag,
            captain_name=req.captain_name.strip(),
            contact_phone=req.contact_phone.strip(),
            contact_email=req.contact_email,
            emergency_contact=req.emergency_contact,
            jersey_color=req.jersey_color,
            skill_level=req.skill_level,
            players_json=req.players_json,
            players_count=req.players_count,
            special_requests=req.special_requests,
            status="Approved",
            payment_status="not_required",
            paid_amount=Decimal("0.00"),
        )
        db.add(reg)
        tourn.registered_teams_count = (tourn.registered_teams_count or 0) + 1
        db.add(tourn)
        await db.commit()
        await db.refresh(reg)
        return {
            "payment_id": None,
            "registration_id": reg.id,
            "order_id": None,
            "amount": 0.0,
            "currency": tourn.currency or "INR",
            "status": "not_required",
            "registration_status": reg.status,
        }

    # Paid tournament: create Pending registration + gateway order
    reg = TournamentRegistration(
        tournament_id=tourn.id,
        user_id=user.id,
        team_name=req.team_name.strip(),
        team_tag=req.team_tag,
        captain_name=req.captain_name.strip(),
        contact_phone=req.contact_phone.strip(),
        contact_email=req.contact_email,
        emergency_contact=req.emergency_contact,
        jersey_color=req.jersey_color,
        skill_level=req.skill_level,
        players_json=req.players_json,
        players_count=req.players_count,
        special_requests=req.special_requests,
        status="Pending",
        payment_status="pending",
        paid_amount=Decimal("0.00"),
    )
    db.add(reg)
    await db.flush()

    gw = get_payment_gateway()
    try:
        order_res = await gw.create_order(
            amount=entry_fee,
            currency=tourn.currency or "INR",
            receipt=f"tourn_{tourn.id}_{reg.id}",
            notes={"tournament_id": str(tourn.id), "registration_id": str(reg.id), "purpose": "tournament"},
        )
    except GatewayError as exc:
        await db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=exc.message)

    payment = Payment(
        user_id=user.id,
        tournament_registration_id=reg.id,
        purpose="tournament",
        provider=order_res.provider,
        provider_order_id=order_res.order_id,
        idempotency_key=idem,
        currency=tourn.currency or "INR",
        amount=entry_fee,
        wallet_amount_used=Decimal("0.00"),
        gateway_amount=entry_fee,
        status="created",
    )
    db.add(payment)
    await db.flush()

    policy = await get_effective_commission_policy(db, owner_id=tourn.creator_id)
    comm_amt = _q((entry_fee * policy.commission_rate) / Decimal("100"))
    org_share = _q(entry_fee - comm_amt)
    db.add(TournamentPayment(
        tournament_id=tourn.id,
        registration_id=reg.id,
        user_id=user.id,
        payment_id=payment.id,
        currency=tourn.currency or "INR",
        entry_fee_amount=entry_fee,
        commission_rate=policy.commission_rate,
        commission_amount=comm_amt,
        organizer_share_amount=org_share,
        status="pending",
    ))
    await db.commit()

    return {
        "payment_id": payment.id,
        "registration_id": reg.id,
        "order_id": order_res.order_id,
        "provider": order_res.provider,
        "amount": float(entry_fee),
        "currency": payment.currency,
        "status": payment.status,
        "registration_status": reg.status,
        "checkout_key": order_res.checkout_key,
    }


@router.post("/wallet/topup/initiate")
async def initiate_wallet_topup(
    req: WalletTopupInitiateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = await resolve_user_from_claims(db, current_user)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")

    amount = _q(Decimal(str(req.amount)))
    idem = (req.idempotency_key or "").strip() or f"topup_{user.id}_{secrets.token_hex(8)}"

    gw = get_payment_gateway()
    try:
        order_res = await gw.create_order(
            amount=amount,
            currency="INR",
            receipt=f"topup_{user.id}",
            notes={"user_id": str(user.id), "purpose": "wallet_topup"},
        )
    except GatewayError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)

    payment = Payment(
        user_id=user.id,
        purpose="wallet_topup",
        provider=order_res.provider,
        provider_order_id=order_res.order_id,
        idempotency_key=idem,
        currency="INR",
        amount=amount,
        wallet_amount_used=Decimal("0.00"),
        gateway_amount=amount,
        status="created",
    )
    db.add(payment)
    await db.commit()
    await db.refresh(payment)

    return {
        "payment_id": payment.id,
        "order_id": order_res.order_id,
        "provider": order_res.provider,
        "amount": float(amount),
        "currency": payment.currency,
        "status": payment.status,
        "checkout_key": order_res.checkout_key,
    }


@router.post("/verify")
async def verify_payment_endpoint(
    req: PaymentVerifyRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Verify client-returned payment signature AND fetch authoritative payment status
    from the gateway server-to-server before confirming booking/tournament/wallet.
    """
    user = await resolve_user_from_claims(db, current_user)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")

    pay_res = await db.execute(select(Payment).filter(Payment.id == req.payment_id))
    payment = pay_res.scalar_one_or_none()
    if not payment:
        raise HTTPException(status_code=404, detail="Payment record not found")
    if payment.user_id != user.id and user.role != "admin":
        raise HTTPException(status_code=403, detail="Not authorized to verify this payment")
    if payment.provider_order_id != req.razorpay_order_id:
        raise HTTPException(status_code=400, detail="Order ID does not match payment record")

    if payment.status == "captured":
        return {"status": "captured", "payment_id": payment.id, "booking_id": payment.booking_id}

    gw = get_payment_gateway()
    if not gw.verify_payment_signature(
        order_id=req.razorpay_order_id,
        payment_id=req.razorpay_payment_id,
        signature=req.razorpay_signature,
    ):
        raise HTTPException(status_code=400, detail="Invalid payment signature")

    try:
        gw_payment = await gw.fetch_payment(req.razorpay_payment_id)
    except GatewayError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)

    payment.provider_signature = req.razorpay_signature
    confirmed = await confirm_payment_from_gateway(db, payment=payment, gw_payment=gw_payment)
    return {
        "status": confirmed.status,
        "payment_id": confirmed.id,
        "booking_id": confirmed.booking_id,
        "tournament_registration_id": confirmed.tournament_registration_id,
    }


@router.post("/{payment_id}/fail")
async def fail_payment_endpoint(
    payment_id: int,
    req: PaymentFailRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = await resolve_user_from_claims(db, current_user)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")

    pay_res = await db.execute(select(Payment).filter(Payment.id == payment_id))
    payment = pay_res.scalar_one_or_none()
    if not payment:
        raise HTTPException(status_code=404, detail="Payment record not found")
    if payment.user_id != user.id and user.role != "admin":
        raise HTTPException(status_code=403, detail="Not authorized")

    updated = await fail_payment_and_release(db, payment=payment, reason=req.reason or "Payment failed")
    return {"status": updated.status, "payment_id": updated.id}


@router.post("/simulate")
async def simulate_test_payment(
    req: PaymentSimulateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Controlled test-only simulation endpoint for client QA before live Razorpay credentials
    are supplied. Strictly forbidden in production/staging and for non-simulated payments.
    """
    if settings.is_production() or not settings.ALLOW_TEST_PAYMENT_SIMULATION:
        raise HTTPException(
            status_code=403,
            detail="Payment simulation is disabled in this environment.",
        )

    user = await resolve_user_from_claims(db, current_user)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")

    pay_res = await db.execute(select(Payment).filter(Payment.id == req.payment_id))
    payment = pay_res.scalar_one_or_none()
    if not payment:
        raise HTTPException(status_code=404, detail="Payment record not found")
    if payment.user_id != user.id and user.role != "admin":
        raise HTTPException(status_code=403, detail="Not authorized")
    if payment.provider != "test_simulation":
        raise HTTPException(
            status_code=400,
            detail="Only test_simulation payments can be simulated.",
        )

    outcome = (req.outcome or "").strip().lower()
    if outcome == "failure":
        updated = await fail_payment_and_release(
            db,
            payment=payment,
            reason=req.reason or "Simulated payment failure",
        )
        return {
            "status": updated.status,
            "payment_id": updated.id,
            "booking_id": updated.booking_id,
            "simulated": True,
        }

    if outcome != "success":
        raise HTTPException(status_code=400, detail="outcome must be 'success' or 'failure'")

    sim_pay_id = f"pay_sim_{secrets.token_hex(8)}"
    gw_pay = GatewayPaymentResult(
        provider="test_simulation",
        payment_id=sim_pay_id,
        order_id=payment.provider_order_id,
        amount_minor=to_minor_units(Decimal(str(payment.gateway_amount))),
        currency=payment.currency or "INR",
        status="captured",
        fee_minor=0,
        tax_minor=0,
        method="simulated_upi",
    )
    confirmed = await confirm_payment_from_gateway(db, payment=payment, gw_payment=gw_pay)
    return {
        "status": confirmed.status,
        "payment_id": confirmed.id,
        "booking_id": confirmed.booking_id,
        "tournament_registration_id": confirmed.tournament_registration_id,
        "simulated": True,
    }


@router.get("/my")
async def get_my_payments(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    user = await resolve_user_from_claims(db, current_user)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    res = await db.execute(
        select(Payment).filter(Payment.user_id == user.id).order_by(Payment.created_at.desc())
    )
    payments = res.scalars().all()
    return [
        {
            "id": p.id,
            "purpose": p.purpose,
            "provider": p.provider,
            "order_id": p.provider_order_id,
            "payment_id": p.provider_payment_id,
            "amount": float(p.amount),
            "currency": p.currency,
            "status": p.status,
            "booking_id": p.booking_id,
            "tournament_registration_id": p.tournament_registration_id,
            "paid_at": p.paid_at.isoformat() if p.paid_at else None,
            "created_at": p.created_at.isoformat() if p.created_at else None,
        }
        for p in payments
    ]
