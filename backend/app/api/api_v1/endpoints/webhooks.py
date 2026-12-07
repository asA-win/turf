import hashlib
import json
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.websocket_manager import ws_manager
from app.db.models import (
    Booking,
    OwnerPayoutAccount,
    Payment,
    Payout,
    Refund,
    WebhookEvent,
)
from app.db.session import get_db
from app.services.payment_gateway import GatewayPaymentResult, get_payment_gateway
from app.services.payment_orchestrator import (
    confirm_payment_from_gateway,
    fail_payment_and_release,
)

router = APIRouter()


@router.post("/razorpay")
async def razorpay_webhook(
    request: Request,
    x_razorpay_signature: Optional[str] = Header(default=None),
    x_razorpay_event_id: Optional[str] = Header(default=None),
    db: AsyncSession = Depends(get_db),
):
    raw_body = await request.body()
    payload_hash = hashlib.sha256(raw_body).hexdigest()

    gw = get_payment_gateway()
    signature_valid = gw.verify_webhook_signature(
        raw_body=raw_body,
        signature=x_razorpay_signature or "",
    )
    if not signature_valid:
        raise HTTPException(status_code=400, detail="Invalid webhook signature")

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except Exception:
        raise HTTPException(status_code=400, detail="Malformed webhook JSON")

    event_type = payload.get("event") or "unknown"
    event_id = (x_razorpay_event_id or "").strip() or payload.get("event_id") or payload_hash

    # Idempotency check for duplicate webhooks
    existing_evt = (
        await db.execute(
            select(WebhookEvent).filter(
                WebhookEvent.provider == "razorpay",
                WebhookEvent.event_id == event_id,
            )
        )
    ).scalar_one_or_none()
    if existing_evt and existing_evt.processing_status == "processed":
        return {"status": "duplicate_ignored", "event_id": event_id}

    evt = existing_evt or WebhookEvent(
        provider="razorpay",
        event_id=event_id,
        event_type=event_type,
        signature_valid=True,
        payload_hash=payload_hash,
        payload_json=raw_body.decode("utf-8", errors="replace"),
        processing_status="received",
    )
    db.add(evt)
    await db.flush()

    try:
        if event_type in ("payment.captured", "payment.authorized"):
            entity = payload.get("payload", {}).get("payment", {}).get("entity", {})
            order_id = entity.get("order_id")
            payment_id_str = entity.get("id")
            pay_res = await db.execute(
                select(Payment).filter(Payment.provider_order_id == order_id)
            )
            payment = pay_res.scalar_one_or_none()
            if payment:
                gw_pay = GatewayPaymentResult(
                    provider="razorpay",
                    payment_id=payment_id_str,
                    order_id=order_id,
                    amount_minor=int(entity.get("amount", 0)),
                    currency=entity.get("currency", "INR"),
                    status=entity.get("status", "captured"),
                    fee_minor=int(entity.get("fee") or 0),
                    tax_minor=int(entity.get("tax") or 0),
                    method=entity.get("method"),
                    raw=entity,
                )
                await confirm_payment_from_gateway(db, payment=payment, gw_payment=gw_pay)

        elif event_type == "payment.failed":
            entity = payload.get("payload", {}).get("payment", {}).get("entity", {})
            order_id = entity.get("order_id")
            pay_res = await db.execute(
                select(Payment).filter(Payment.provider_order_id == order_id)
            )
            payment = pay_res.scalar_one_or_none()
            if payment:
                reason = entity.get("error_description") or entity.get("error_reason") or "Payment failed"
                await fail_payment_and_release(db, payment=payment, reason=reason)

        elif event_type in ("refund.processed", "refund.failed"):
            entity = payload.get("payload", {}).get("refund", {}).get("entity", {})
            ref_id = entity.get("id")
            ref_res = await db.execute(select(Refund).filter(Refund.provider_refund_id == ref_id))
            refund = ref_res.scalar_one_or_none()
            if refund:
                now = datetime.utcnow()
                if event_type == "refund.processed":
                    refund.status = "completed"
                    refund.processed_at = now
                else:
                    refund.status = "failed"
                    refund.failure_reason = entity.get("error_reason") or "Gateway refund failed"
                db.add(refund)
                if refund.booking_id:
                    b_res = await db.execute(select(Booking).filter(Booking.id == refund.booking_id))
                    booking = b_res.scalar_one_or_none()
                    if booking:
                        booking.refund_status = "completed" if refund.status == "completed" else "failed"
                        if refund.status == "completed":
                            booking.payment_status = "refunded" if refund.refund_type == "full" else "partially_refunded"
                        db.add(booking)
                await db.commit()
                await ws_manager.send_to_user(
                    refund.requested_by,
                    {
                        "type": "refund_updated",
                        "refund_id": refund.id,
                        "booking_id": refund.booking_id,
                        "status": refund.status,
                    },
                )

        elif event_type in ("account.activated", "account.under_review", "account.needs_clarification", "account.suspended"):
            entity = payload.get("payload", {}).get("account", {}).get("entity", {})
            acc_id = entity.get("id")
            acc_res = await db.execute(
                select(OwnerPayoutAccount).filter(OwnerPayoutAccount.provider_account_id == acc_id)
            )
            acc = acc_res.scalar_one_or_none()
            if acc:
                if event_type == "account.activated":
                    acc.verification_status = "verified"
                    acc.payouts_enabled = True
                    acc.verified_at = datetime.utcnow()
                elif event_type == "account.under_review":
                    acc.verification_status = "verification_pending"
                    acc.payouts_enabled = False
                else:
                    acc.verification_status = "restricted"
                    acc.payouts_enabled = False
                db.add(acc)
                await db.commit()

        elif event_type in ("transfer.processed", "transfer.failed"):
            entity = payload.get("payload", {}).get("transfer", {}).get("entity", {})
            tr_id = entity.get("id")
            p_res = await db.execute(select(Payout).filter(Payout.provider_transfer_id == tr_id))
            payout = p_res.scalar_one_or_none()
            if payout:
                payout.status = "completed" if event_type == "transfer.processed" else "failed"
                if payout.status == "completed":
                    payout.settled_at = datetime.utcnow()
                db.add(payout)
                await db.commit()
                await ws_manager.send_to_user(
                    payout.owner_id,
                    {"type": "payout_updated", "payout_id": payout.id, "status": payout.status},
                )

        evt.processing_status = "processed"
        evt.processed_at = datetime.utcnow()
        db.add(evt)
        await db.commit()
        return {"status": "processed", "event_id": event_id}

    except HTTPException as exc:
        evt.processing_status = "failed"
        evt.error_message = str(exc.detail)
        db.add(evt)
        await db.commit()
        raise
    except Exception as exc:
        evt.processing_status = "failed"
        evt.error_message = str(exc)[:500]
        db.add(evt)
        await db.commit()
        raise HTTPException(status_code=500, detail="Webhook processing failed")
