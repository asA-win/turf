import json
import secrets
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional, Tuple

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import is_sqlite_session, sqlite_tx_guard
from app.core.websocket_manager import ws_manager
from app.db.models import (
    Booking,
    BookingAllocation,
    CouponRedemption,
    Offer,
    Payment,
    PaymentAttempt,
    Refund,
    Slot,
    Tournament,
    TournamentPayment,
    TournamentRegistration,
    Turf,
)
from app.services.booking_availability import (
    calculate_duration_base_amount,
    ensure_window_available,
    format_duration_label,
    get_overlapping_slots,
    resolve_booking_window,
    sync_slots_for_bookings,
)
from app.services.commission_service import (
    calculate_booking_financials,
    get_effective_commission_policy,
)
from app.services.coupon_service import CouponError, validate_and_calculate_coupon
from app.services.payment_gateway import (
    GatewayError,
    GatewayPaymentResult,
    PaymentGatewayProvider,
    from_minor_units,
    get_payment_gateway,
    to_minor_units,
)
from app.services.wallet_service import WalletError, credit_wallet, debit_wallet


def _q(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


async def initiate_booking_payment(
    db: AsyncSession,
    *,
    user_id: int,
    turf_id: int,
    slot_id: int,
    booking_type: str = "full",
    duration_minutes: int = 60,
    start_time: Optional[datetime] = None,
    player_count: int = 1,
    extras: Optional[str] = None,
    coupon_code: Optional[str] = None,
    use_wallet: bool = False,
    idempotency_key: str,
    gateway: Optional[PaymentGatewayProvider] = None,
) -> dict:
    # 1. Idempotency check
    existing_pay_res = await db.execute(
        select(Payment).filter(Payment.idempotency_key == idempotency_key)
    )
    existing_pay = existing_pay_res.scalar_one_or_none()
    if existing_pay:
        booking_res = await db.execute(select(Booking).filter(Booking.id == existing_pay.booking_id))
        existing_booking = booking_res.scalar_one_or_none()
        return {
            "payment_id": existing_pay.id,
            "booking_id": existing_pay.booking_id,
            "order_id": existing_pay.provider_order_id,
            "provider": existing_pay.provider,
            "amount": float(existing_pay.amount),
            "wallet_amount_used": float(existing_pay.wallet_amount_used),
            "gateway_amount": float(existing_pay.gateway_amount),
            "currency": existing_pay.currency,
            "status": existing_pay.status,
            "booking_status": existing_booking.status if existing_booking else "pending_payment",
            "checkout_key": getattr(gateway or get_payment_gateway(), "key_id", None),
        }

    # 2. Validate turf & slot atomically (row lock on Postgres, tx guard on SQLite)
    is_sqlite = is_sqlite_session(db)
    async with sqlite_tx_guard(db, "bookings"):
        turf_res = await db.execute(select(Turf).filter(Turf.id == turf_id))
        turf = turf_res.scalar_one_or_none()
        if not turf:
            raise HTTPException(status_code=404, detail="Turf not found")
        if turf.status != "approved":
            raise HTTPException(status_code=400, detail="Turf is not approved for booking")

        slot_stmt = select(Slot).filter(Slot.id == slot_id, Slot.turf_id == turf_id)
        if not is_sqlite:
            slot_stmt = slot_stmt.with_for_update()
        slot_res = await db.execute(slot_stmt)
        slot = slot_res.scalar_one_or_none()
        if not slot:
            raise HTTPException(status_code=404, detail="Slot not found for this turf")

        now = datetime.utcnow()
        start_dt, end_dt = resolve_booking_window(slot, duration_minutes, start_time)
        overlapping_slots = await ensure_window_available(
            db,
            turf_id=turf_id,
            start_dt=start_dt,
            end_dt=end_dt,
            user_id=user_id,
            booking_type=booking_type,
            base_slot=slot,
            for_update=True,
        )

        # 3. Lock all overlapping slots for 10 minutes
        lock_expiry = now + timedelta(minutes=10)
        for s in overlapping_slots:
            s.locked_until = lock_expiry
            s.locked_by = user_id
            db.add(s)

        # 4. Calculate server-side base amount
        hourly = Decimal(str(turf.price_per_hour or 0))
        base_amount = calculate_duration_base_amount(
            price_per_hour=hourly,
            duration_minutes=duration_minutes,
            booking_type=booking_type,
            slot_capacity=slot.capacity or 1,
            player_count=player_count,
        )

        # 5. Validate coupon if provided
        discount_amount = Decimal("0.00")
        offer_id: Optional[int] = None
        applied_code: Optional[str] = None
        if coupon_code and coupon_code.strip():
            try:
                coupon_res = await validate_and_calculate_coupon(
                    db,
                    code=coupon_code,
                    user_id=user_id,
                    turf_id=turf_id,
                    base_amount=base_amount,
                )
                discount_amount = coupon_res.discount_amount
                offer_id = coupon_res.offer_id
                applied_code = coupon_res.code
            except CouponError as exc:
                raise HTTPException(status_code=exc.status_code, detail=exc.message)

        # 6. Resolve commission policy & compute breakdown
        policy = await get_effective_commission_policy(db, owner_id=turf.owner_id, at_time=now)
        breakdown = calculate_booking_financials(
            base_amount=base_amount,
            discount_amount=discount_amount,
            policy=policy,
            currency=turf.currency or "INR",
        )

        # 7. Create pending Booking
        booking = Booking(
            user_id=user_id,
            turf_id=turf_id,
            slot_id=slot_id,
            booking_date=start_dt,
            start_time=start_dt,
            end_time=end_dt,
            total_price=breakdown.final_payable_amount,
            currency=breakdown.currency,
            base_amount=breakdown.base_amount,
            discount_amount=breakdown.discount_amount,
            tax_amount=breakdown.tax_amount,
            gateway_fee_amount=Decimal("0.00"),
            commission_rate=breakdown.commission_rate,
            commission_amount=breakdown.commission_amount,
            owner_share_amount=breakdown.owner_net_earnings,
            offer_id=offer_id,
            coupon_code=applied_code,
            status="pending_payment",
            payment_status="pending",
            payment_method="wallet" if use_wallet else "razorpay",
            booking_type=booking_type,
            duration_minutes=duration_minutes,
            player_count=player_count,
            extras=extras,
        )
        db.add(booking)
        await db.flush()

        # 8. Create BookingAllocation snapshot
        allocation = BookingAllocation(
            booking_id=booking.id,
            owner_id=turf.owner_id or 0,
            turf_id=turf.id,
            currency=breakdown.currency,
            gross_amount=breakdown.net_booking_amount,
            discount_amount=breakdown.discount_amount,
            tax_amount=breakdown.tax_amount,
            gateway_fee_amount=Decimal("0.00"),
            commission_rate=breakdown.commission_rate,
            commission_amount=breakdown.commission_amount,
            owner_gross_share=breakdown.owner_gross_share,
            owner_fee_deduction=breakdown.owner_fee_deduction,
            owner_net_earnings=breakdown.owner_net_earnings,
            settlement_status="pending",
        )
        db.add(allocation)

        # 9. Determine wallet vs gateway split
        wallet_used = Decimal("0.00")
        gateway_amount = breakdown.final_payable_amount
        if use_wallet and breakdown.final_payable_amount > Decimal("0.00"):
            from app.services.wallet_service import get_or_create_wallet

            wallet = await get_or_create_wallet(db, user_id, currency=breakdown.currency)
            avail = _q(Decimal(str(wallet.balance or 0)))
            if avail > Decimal("0.00"):
                wallet_used = _q(min(avail, breakdown.final_payable_amount))
                gateway_amount = _q(breakdown.final_payable_amount - wallet_used)

        # 10. If fully covered by wallet (or zero payable after 100% coupon)
        if gateway_amount == Decimal("0.00"):
            if wallet_used > Decimal("0.00"):
                try:
                    await debit_wallet(
                        db,
                        user_id=user_id,
                        amount=wallet_used,
                        title=f"Turf Booking #{booking.id}",
                        reference_type="booking",
                        reference_id=str(booking.id),
                        idempotency_key=f"wallet_booking_{booking.id}_{idempotency_key}",
                        currency=breakdown.currency,
                    )
                except WalletError as exc:
                    raise HTTPException(status_code=exc.status_code, detail=exc.message)

            payment = Payment(
                user_id=user_id,
                booking_id=booking.id,
                purpose="booking",
                provider="wallet",
                idempotency_key=idempotency_key,
                currency=breakdown.currency,
                amount=breakdown.final_payable_amount,
                wallet_amount_used=wallet_used,
                gateway_amount=Decimal("0.00"),
                status="captured",
                paid_at=now,
            )
            db.add(payment)
            await db.flush()
            allocation.payment_id = payment.id

            await _finalize_booking_confirmation(
                db,
                booking=booking,
                slot=slot,
                allocation=allocation,
                turf=turf,
                payment_method="wallet",
                overlapping_slots=overlapping_slots,
            )
            await db.commit()
            wallet_captured = True
        else:
            wallet_captured = False

    if wallet_captured:
        await _emit_booking_confirmed_events(
            booking=booking,
            slot=slot,
            turf=turf,
            overlapping_slots=overlapping_slots,
        )
        return {
            "payment_id": payment.id,
            "booking_id": booking.id,
            "order_id": None,
            "provider": "wallet",
            "amount": float(payment.amount),
            "wallet_amount_used": float(wallet_used),
            "gateway_amount": 0.0,
            "currency": payment.currency,
            "status": "captured",
            "booking_status": booking.status,
            "pass_code": booking.pass_code,
            "start_time": start_dt.isoformat(),
            "end_time": end_dt.isoformat(),
            "duration_minutes": duration_minutes,
            "checkout_key": None,
        }

    # 11. Gateway order creation
    gw = gateway or get_payment_gateway()
    try:
        order_res = await gw.create_order(
            amount=gateway_amount,
            currency=breakdown.currency,
            receipt=f"booking_{booking.id}",
            notes={
                "booking_id": str(booking.id),
                "user_id": str(user_id),
                "turf_id": str(turf_id),
                "purpose": "booking",
            },
        )
    except GatewayError as exc:
        await db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=exc.message)

    payment = Payment(
        user_id=user_id,
        booking_id=booking.id,
        purpose="booking",
        provider=order_res.provider,
        provider_order_id=order_res.order_id,
        idempotency_key=idempotency_key,
        currency=breakdown.currency,
        amount=breakdown.final_payable_amount,
        wallet_amount_used=wallet_used,
        gateway_amount=gateway_amount,
        status="created",
        metadata_json=json.dumps({
            "use_wallet": use_wallet,
            "wallet_amount_used": str(wallet_used),
            "coupon_code": applied_code,
        }),
    )
    db.add(payment)
    await db.flush()
    allocation.payment_id = payment.id
    db.add(PaymentAttempt(
        payment_id=payment.id,
        provider_order_id=order_res.order_id,
        attempt_number=1,
        status="created",
    ))
    await db.commit()

    for s in overlapping_slots:
        await ws_manager.broadcast(
            f"slots_{turf_id}",
            {
                "type": "slot_locked",
                "slot_id": s.id,
                "turf_id": turf_id,
                "locked_by": user_id,
                "locked_until": s.locked_until.isoformat() if s.locked_until else None,
                "start_time": start_dt.isoformat(),
                "end_time": end_dt.isoformat(),
                "duration_minutes": duration_minutes,
            },
        )

    return {
        "payment_id": payment.id,
        "booking_id": booking.id,
        "order_id": order_res.order_id,
        "provider": order_res.provider,
        "amount": float(payment.amount),
        "wallet_amount_used": float(wallet_used),
        "gateway_amount": float(gateway_amount),
        "currency": payment.currency,
        "status": payment.status,
        "booking_status": booking.status,
        "start_time": start_dt.isoformat(),
        "end_time": end_dt.isoformat(),
        "duration_minutes": duration_minutes,
        "checkout_key": order_res.checkout_key,
    }


async def _finalize_booking_confirmation(
    db: AsyncSession,
    *,
    booking: Booking,
    slot: Slot,
    allocation: Optional[BookingAllocation],
    turf: Optional[Turf],
    payment_method: str,
    overlapping_slots: Optional[list[Slot]] = None,
) -> list[Slot]:
    if booking.offer_id:
        offer_res = await db.execute(select(Offer).filter(Offer.id == booking.offer_id))
        offer = offer_res.scalar_one_or_none()
        if offer:
            offer.used_count = (offer.used_count or 0) + 1
            db.add(offer)
        db.add(CouponRedemption(
            offer_id=booking.offer_id,
            user_id=booking.user_id,
            booking_id=booking.id,
            discount_amount=booking.discount_amount or Decimal("0.00"),
        ))

    if not booking.pass_code:
        booking.pass_code = f"BYS-{secrets.token_hex(3).upper()}"
    booking.status = "confirmed"
    booking.payment_status = "paid"
    booking.payment_method = payment_method
    db.add(booking)
    await db.flush()

    b_start = booking.start_time or (slot.start_time if slot else None)
    b_end = booking.end_time or (
        b_start + timedelta(minutes=int(booking.duration_minutes or 60)) if b_start else None
    )
    target_slots = overlapping_slots
    if target_slots is None and b_start and b_end:
        target_slots = await get_overlapping_slots(
            db,
            turf_id=booking.turf_id,
            start_dt=b_start,
            end_dt=b_end,
            for_update=True,
        )
    if not target_slots and slot:
        target_slots = [slot]

    if target_slots:
        await sync_slots_for_bookings(db, turf_id=booking.turf_id, slots=target_slots)

    if allocation:
        allocation.settlement_status = "available"
        db.add(allocation)

    return target_slots or []


async def _emit_booking_confirmed_events(
    *,
    booking: Booking,
    slot: Optional[Slot],
    turf: Optional[Turf],
    overlapping_slots: Optional[list[Slot]] = None,
) -> None:
    b_start = booking.start_time or (slot.start_time if slot else None)
    b_end = booking.end_time or (
        b_start + timedelta(minutes=int(booking.duration_minutes or 60)) if b_start else None
    )
    slot_range_str = (
        f"{b_start.strftime('%I:%M %p')} - {b_end.strftime('%I:%M %p')}"
        if b_start and b_end
        else "Confirmed Slot"
    )
    slots_to_broadcast = overlapping_slots or ([slot] if slot else [])
    for s in slots_to_broadcast:
        await ws_manager.broadcast(
            f"slots_{booking.turf_id}",
            {
                "type": "slot_booked",
                "slot_id": s.id,
                "turf_id": booking.turf_id,
                "booking_id": booking.id,
                "is_booked": s.is_booked,
                "current_bookings": s.current_bookings,
                "capacity": s.capacity,
                "start_time": b_start.isoformat() if b_start else None,
                "end_time": b_end.isoformat() if b_end else None,
                "duration_minutes": booking.duration_minutes or 60,
            },
        )
    await ws_manager.broadcast_booking_request_for_turf(
        booking.turf_id,
        turf.owner_id if turf else None,
        {
            "type": "new_booking_request",
            "booking_id": booking.id,
            "id": booking.id,
            "turf_id": booking.turf_id,
            "turf_name": turf.name if turf else "Turf",
            "slot": slot_range_str,
            "start_time": b_start.isoformat() if b_start else None,
            "end_time": b_end.isoformat() if b_end else None,
            "duration_minutes": booking.duration_minutes or 60,
            "duration_label": format_duration_label(booking.duration_minutes or 60),
            "status": booking.status,
            "payment_status": booking.payment_status,
            "amount": float(booking.total_price or 0),
        },
    )
    await ws_manager.broadcast_booking_update(
        {
            "type": "booking_confirmed",
            "booking_id": booking.id,
            "turf_id": booking.turf_id,
            "start_time": b_start.isoformat() if b_start else None,
            "end_time": b_end.isoformat() if b_end else None,
            "duration_minutes": booking.duration_minutes or 60,
            "status": booking.status,
            "payment_status": booking.payment_status,
        },
        target_user_ids=[booking.user_id],
        turf_id=booking.turf_id,
        owner_id=turf.owner_id if turf else None,
    )
    await ws_manager.send_to_user(
        booking.user_id,
        {
            "type": "payment_succeeded",
            "booking_id": booking.id,
            "status": "confirmed",
            "pass_code": booking.pass_code,
            "start_time": b_start.isoformat() if b_start else None,
            "end_time": b_end.isoformat() if b_end else None,
            "duration_minutes": booking.duration_minutes or 60,
        },
    )


async def confirm_payment_from_gateway(
    db: AsyncSession,
    *,
    payment: Payment,
    gw_payment: GatewayPaymentResult,
) -> Payment:
    """Idempotent server-side confirmation using authoritative gateway payment record."""
    if payment.status == "captured":
        return payment

    if gw_payment.currency.upper() != (payment.currency or "INR").upper():
        payment.status = "failed"
        payment.failure_reason = f"Currency mismatch: expected {payment.currency}, got {gw_payment.currency}"
        db.add(payment)
        await db.commit()
        raise HTTPException(status_code=400, detail=payment.failure_reason)

    expected_minor = to_minor_units(Decimal(str(payment.gateway_amount)))
    if gw_payment.amount_minor != expected_minor:
        payment.status = "failed"
        payment.failure_reason = f"Amount mismatch: expected {expected_minor}, got {gw_payment.amount_minor}"
        db.add(payment)
        await db.commit()
        raise HTTPException(status_code=400, detail=payment.failure_reason)

    if gw_payment.order_id and payment.provider_order_id and gw_payment.order_id != payment.provider_order_id:
        payment.status = "failed"
        payment.failure_reason = "Order ID mismatch"
        db.add(payment)
        await db.commit()
        raise HTTPException(status_code=400, detail=payment.failure_reason)

    if gw_payment.status not in ("captured", "authorized"):
        raise HTTPException(status_code=400, detail=f"Payment not captured (status={gw_payment.status})")

    now = datetime.utcnow()
    gw_fee = from_minor_units(gw_payment.fee_minor)
    gw_tax = from_minor_units(gw_payment.tax_minor)

    # Debit partial wallet portion if applicable
    wallet_used = Decimal(str(payment.wallet_amount_used or 0))
    if wallet_used > Decimal("0.00"):
        try:
            await debit_wallet(
                db,
                user_id=payment.user_id,
                amount=wallet_used,
                title=f"Partial Wallet Payment #{payment.id}",
                reference_type=payment.purpose,
                reference_id=str(payment.booking_id or payment.tournament_registration_id or payment.id),
                idempotency_key=f"wallet_partial_{payment.id}",
                currency=payment.currency,
            )
        except WalletError as exc:
            payment.status = "failed"
            payment.failure_reason = exc.message
            db.add(payment)
            await db.commit()
            raise HTTPException(status_code=400, detail=exc.message)

    payment.provider_payment_id = gw_payment.payment_id
    payment.gateway_fee = gw_fee
    payment.gateway_tax = gw_tax
    payment.status = "captured"
    payment.paid_at = now
    db.add(payment)

    if payment.purpose == "booking" and payment.booking_id:
        b_res = await db.execute(select(Booking).filter(Booking.id == payment.booking_id))
        booking = b_res.scalar_one_or_none()
        if booking:
            slot_res = await db.execute(select(Slot).filter(Slot.id == booking.slot_id))
            slot = slot_res.scalar_one_or_none()
            turf_res = await db.execute(select(Turf).filter(Turf.id == booking.turf_id))
            turf = turf_res.scalar_one_or_none()
            alloc_res = await db.execute(
                select(BookingAllocation).filter(BookingAllocation.booking_id == booking.id)
            )
            allocation = alloc_res.scalar_one_or_none()
            booking.gateway_fee_amount = gw_fee
            if allocation:
                allocation.gateway_fee_amount = gw_fee
                # Recalculate owner fee deduction only if policy was split
                policy = await get_effective_commission_policy(db, owner_id=allocation.owner_id, at_time=booking.created_at)
                if policy.gateway_fee_bearer == "split" and gw_fee > Decimal("0.00"):
                    allocation.owner_fee_deduction = _q(gw_fee / Decimal("2"))
                    allocation.owner_net_earnings = _q(
                        max(Decimal("0.00"), Decimal(str(allocation.owner_gross_share)) - allocation.owner_fee_deduction)
                    )
                    booking.owner_share_amount = allocation.owner_net_earnings
            confirmed_slots = await _finalize_booking_confirmation(
                db,
                booking=booking,
                slot=slot,
                allocation=allocation,
                turf=turf,
                payment_method=gw_payment.method or payment.provider,
            )
            await db.commit()
            await _emit_booking_confirmed_events(
                booking=booking,
                slot=slot,
                turf=turf,
                overlapping_slots=confirmed_slots,
            )
            return payment

    elif payment.purpose == "tournament" and payment.tournament_registration_id:
        reg_res = await db.execute(
            select(TournamentRegistration).filter(TournamentRegistration.id == payment.tournament_registration_id)
        )
        reg = reg_res.scalar_one_or_none()
        if reg:
            reg.status = "Approved"
            reg.payment_status = "paid"
            reg.paid_amount = payment.amount
            db.add(reg)
            tp_res = await db.execute(
                select(TournamentPayment).filter(TournamentPayment.registration_id == reg.id)
            )
            tp = tp_res.scalar_one_or_none()
            if tp:
                tp.status = "paid"
                db.add(tp)
            t_res = await db.execute(select(Tournament).filter(Tournament.id == reg.tournament_id))
            tourn = t_res.scalar_one_or_none()
            if tourn:
                tourn.registered_teams_count = (tourn.registered_teams_count or 0) + 1
                db.add(tourn)
            await db.commit()
            await ws_manager.broadcast(
                "tournaments",
                {
                    "type": "tournament_registered",
                    "tournament_id": reg.tournament_id,
                    "registration_id": reg.id,
                    "team_name": reg.team_name,
                },
            )
            await ws_manager.send_to_user(
                payment.user_id,
                {"type": "payment_succeeded", "tournament_id": reg.tournament_id, "registration_id": reg.id},
            )
            return payment

    elif payment.purpose == "wallet_topup":
        await credit_wallet(
            db,
            user_id=payment.user_id,
            amount=payment.amount,
            title=f"Wallet Top-Up ({payment.provider})",
            reference_type="topup",
            reference_id=str(payment.id),
            idempotency_key=f"topup_{payment.id}",
            currency=payment.currency,
        )
        await db.commit()
        await ws_manager.send_to_user(
            payment.user_id,
            {"type": "payment_succeeded", "purpose": "wallet_topup", "amount": float(payment.amount)},
        )
        return payment

    await db.commit()
    return payment


async def fail_payment_and_release(
    db: AsyncSession,
    *,
    payment: Payment,
    reason: str,
) -> Payment:
    if payment.status == "captured":
        return payment
    payment.status = "failed"
    payment.failure_reason = reason[:255]
    db.add(payment)

    if payment.booking_id:
        b_res = await db.execute(select(Booking).filter(Booking.id == payment.booking_id))
        booking = b_res.scalar_one_or_none()
        if booking and booking.status == "pending_payment":
            booking.status = "payment_failed"
            booking.payment_status = "failed"
            db.add(booking)
            slot_res = await db.execute(select(Slot).filter(Slot.id == booking.slot_id))
            slot = slot_res.scalar_one_or_none()
            b_start = booking.start_time or (slot.start_time if slot else None)
            b_end = booking.end_time or (
                b_start + timedelta(minutes=int(booking.duration_minutes or 60)) if b_start else None
            )
            target_slots = (
                await get_overlapping_slots(
                    db,
                    turf_id=booking.turf_id,
                    start_dt=b_start,
                    end_dt=b_end,
                    for_update=True,
                )
                if b_start and b_end
                else ([slot] if slot else [])
            )
            released_slots = []
            for s in target_slots:
                if s and s.locked_by == booking.user_id and not s.is_booked:
                    s.locked_until = None
                    s.locked_by = None
                    db.add(s)
                    released_slots.append(s)
            await db.commit()
            for s in released_slots:
                await ws_manager.broadcast(
                    f"slots_{booking.turf_id}",
                    {
                        "type": "slot_released",
                        "slot_id": s.id,
                        "turf_id": booking.turf_id,
                        "is_booked": s.is_booked,
                        "current_bookings": s.current_bookings,
                        "capacity": s.capacity,
                        "start_time": s.start_time.isoformat() if s.start_time else None,
                        "end_time": s.end_time.isoformat() if s.end_time else None,
                    },
                )
        else:
            await db.commit()
    elif payment.tournament_registration_id:
        reg_res = await db.execute(
            select(TournamentRegistration).filter(TournamentRegistration.id == payment.tournament_registration_id)
        )
        reg = reg_res.scalar_one_or_none()
        if reg and reg.payment_status == "pending":
            reg.payment_status = "failed"
            reg.status = "Cancelled"
            db.add(reg)
            tp_res = await db.execute(
                select(TournamentPayment).filter(TournamentPayment.registration_id == reg.id)
            )
            tp = tp_res.scalar_one_or_none()
            if tp:
                tp.status = "failed"
                db.add(tp)
        await db.commit()
    else:
        await db.commit()

    await ws_manager.send_to_user(
        payment.user_id,
        {"type": "payment_failed", "payment_id": payment.id, "reason": reason},
    )
    return payment


async def process_booking_cancellation_and_refund(
    db: AsyncSession,
    *,
    booking: Booking,
    actor_user_id: int,
    reason: Optional[str] = None,
    force_full_refund: bool = False,
    gateway: Optional[PaymentGatewayProvider] = None,
) -> dict:
    if booking.status == "cancelled":
        raise HTTPException(status_code=400, detail="Booking is already cancelled")

    slot_res = await db.execute(select(Slot).filter(Slot.id == booking.slot_id))
    slot = slot_res.scalar_one_or_none()
    turf_res = await db.execute(select(Turf).filter(Turf.id == booking.turf_id))
    turf = turf_res.scalar_one_or_none()

    now = datetime.utcnow()
    b_start = booking.start_time or (slot.start_time if slot else None)
    b_end = booking.end_time or (
        b_start + timedelta(minutes=int(booking.duration_minutes or 60)) if b_start else None
    )

    # Cancellation policy: >= 12h -> 100%, 2h..12h -> 50%, < 2h -> 0% (unless owner/admin forces full refund)
    refund_pct = Decimal("0.00")
    if force_full_refund:
        refund_pct = Decimal("100.00")
    elif b_start:
        hours_until = (b_start - now).total_seconds() / 3600.0
        if hours_until >= 12.0:
            refund_pct = Decimal("100.00")
        elif hours_until >= 2.0:
            refund_pct = Decimal("50.00")
        else:
            refund_pct = Decimal("0.00")

    booking.status = "cancelled"
    booking.cancellation_reason = (reason or "").strip()[:255] or None
    booking.cancelled_at = now
    db.add(booking)
    await db.flush()

    # Release all overlapping slots no longer covered by another confirmed booking
    released_slots = []
    if b_start and b_end:
        released_slots = await get_overlapping_slots(
            db,
            turf_id=booking.turf_id,
            start_dt=b_start,
            end_dt=b_end,
            for_update=True,
        )
    elif slot:
        released_slots = [slot]

    if released_slots:
        await sync_slots_for_bookings(db, turf_id=booking.turf_id, slots=released_slots)

    refund_record: Optional[Refund] = None
    pay_res = await db.execute(
        select(Payment).filter(Payment.booking_id == booking.id, Payment.status == "captured").limit(1)
    )
    payment = pay_res.scalar_one_or_none()

    if payment and refund_pct > Decimal("0.00"):
        orig_amt = _q(Decimal(str(payment.amount)))
        refund_amt = _q((orig_amt * refund_pct) / Decimal("100"))
        penalty_amt = _q(orig_amt - refund_amt)
        refund_type = "full" if refund_pct == Decimal("100.00") else "partial"
        idem_key = f"refund_booking_{booking.id}_{payment.id}"

        existing_ref_res = await db.execute(select(Refund).filter(Refund.idempotency_key == idem_key))
        refund_record = existing_ref_res.scalar_one_or_none()

        if not refund_record and refund_amt > Decimal("0.00"):
            if payment.provider == "wallet":
                await credit_wallet(
                    db,
                    user_id=booking.user_id,
                    amount=refund_amt,
                    title=f"Refund for Booking #{booking.id}",
                    reference_type="refund",
                    reference_id=str(booking.id),
                    idempotency_key=f"wallet_{idem_key}",
                    currency=payment.currency,
                )
                refund_record = Refund(
                    payment_id=payment.id,
                    booking_id=booking.id,
                    requested_by=actor_user_id,
                    approved_by=actor_user_id,
                    provider="wallet",
                    idempotency_key=idem_key,
                    currency=payment.currency,
                    original_amount=orig_amt,
                    refund_amount=refund_amt,
                    penalty_amount=penalty_amt,
                    refund_type=refund_type,
                    refund_destination="wallet",
                    status="completed",
                    reason=booking.cancellation_reason,
                    processed_at=now,
                )
                booking.refund_status = "completed"
                booking.payment_status = "refunded" if refund_type == "full" else "partially_refunded"
            else:
                gw = gateway or get_payment_gateway()
                refund_record = Refund(
                    payment_id=payment.id,
                    booking_id=booking.id,
                    requested_by=actor_user_id,
                    provider=payment.provider,
                    idempotency_key=idem_key,
                    currency=payment.currency,
                    original_amount=orig_amt,
                    refund_amount=refund_amt,
                    penalty_amount=penalty_amt,
                    refund_type=refund_type,
                    refund_destination="gateway",
                    status="pending",
                    reason=booking.cancellation_reason,
                )
                try:
                    gw_ref = await gw.create_refund(
                        payment_id=payment.provider_payment_id,
                        amount=refund_amt,
                        currency=payment.currency,
                        notes={"booking_id": str(booking.id), "reason": booking.cancellation_reason or "cancelled"},
                    )
                    refund_record.provider_refund_id = gw_ref.refund_id
                    if gw_ref.status == "processed":
                        refund_record.status = "completed"
                        refund_record.processed_at = now
                        booking.refund_status = "completed"
                        booking.payment_status = "refunded" if refund_type == "full" else "partially_refunded"
                    else:
                        refund_record.status = "processing"
                        booking.refund_status = "pending"
                except GatewayError as exc:
                    refund_record.status = "failed"
                    refund_record.failure_reason = exc.message[:255]
                    booking.refund_status = "failed"

            db.add(refund_record)

            alloc_res = await db.execute(select(BookingAllocation).filter(BookingAllocation.booking_id == booking.id))
            allocation = alloc_res.scalar_one_or_none()
            if allocation and refund_record.status in ("completed", "processing"):
                owner_deduction = _q((Decimal(str(allocation.owner_gross_share)) * refund_pct) / Decimal("100"))
                allocation.owner_refund_deduction = owner_deduction
                allocation.owner_net_earnings = _q(max(Decimal("0.00"), Decimal(str(allocation.owner_gross_share)) - Decimal(str(allocation.owner_fee_deduction or 0)) - owner_deduction))
                if refund_type == "full":
                    allocation.settlement_status = "reversed"
                db.add(allocation)

    db.add(booking)
    await db.commit()

    for s in released_slots:
        await ws_manager.broadcast(
            f"slots_{booking.turf_id}",
            {
                "type": "slot_released",
                "slot_id": s.id,
                "turf_id": booking.turf_id,
                "is_booked": s.is_booked,
                "current_bookings": s.current_bookings,
                "capacity": s.capacity,
                "start_time": s.start_time.isoformat() if s.start_time else None,
                "end_time": s.end_time.isoformat() if s.end_time else None,
            },
        )
    await ws_manager.broadcast_booking_update(
        {
            "type": "booking_cancelled",
            "booking_id": booking.id,
            "turf_id": booking.turf_id,
            "start_time": b_start.isoformat() if b_start else None,
            "end_time": b_end.isoformat() if b_end else None,
            "duration_minutes": booking.duration_minutes or 60,
            "refund_status": booking.refund_status,
        },
        target_user_ids=[booking.user_id],
        turf_id=booking.turf_id,
        owner_id=turf.owner_id if turf else None,
    )
    await ws_manager.broadcast_booking_request_for_turf(
        booking.turf_id,
        turf.owner_id if turf else None,
        {
            "type": "booking_cancelled",
            "booking_id": booking.id,
            "turf_id": booking.turf_id,
            "start_time": b_start.isoformat() if b_start else None,
            "end_time": b_end.isoformat() if b_end else None,
            "duration_minutes": booking.duration_minutes or 60,
            "refund_status": booking.refund_status,
        },
    )
    if refund_record:
        await ws_manager.send_to_user(
            booking.user_id,
            {
                "type": "refund_updated",
                "booking_id": booking.id,
                "refund_id": refund_record.id,
                "status": refund_record.status,
                "refund_amount": float(refund_record.refund_amount),
            },
        )

    return {
        "booking_id": booking.id,
        "status": booking.status,
        "refund_status": booking.refund_status,
        "refund_percentage": float(refund_pct),
        "refund_amount": float(refund_record.refund_amount) if refund_record else 0.0,
        "penalty_amount": float(refund_record.penalty_amount) if refund_record else 0.0,
        "refund_id": refund_record.id if refund_record else None,
    }
