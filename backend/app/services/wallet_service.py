from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Wallet, WalletTransaction


class WalletError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _q(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


async def get_or_create_wallet(db: AsyncSession, user_id: int, currency: str = "INR") -> Wallet:
    res = await db.execute(select(Wallet).filter(Wallet.user_id == user_id))
    wallet = res.scalar_one_or_none()
    if not wallet:
        wallet = Wallet(user_id=user_id, balance=Decimal("0.00"), coins=0, currency=currency)
        db.add(wallet)
        await db.flush()
    return wallet


async def credit_wallet(
    db: AsyncSession,
    *,
    user_id: int,
    amount: Decimal,
    title: str,
    reference_type: str,
    reference_id: str,
    idempotency_key: str,
    currency: str = "INR",
) -> WalletTransaction:
    dec_amt = _q(amount)
    if dec_amt <= Decimal("0.00"):
        raise WalletError("Credit amount must be positive.")

    existing = await db.execute(
        select(WalletTransaction).filter(WalletTransaction.idempotency_key == idempotency_key)
    )
    prior_tx = existing.scalar_one_or_none()
    if prior_tx:
        return prior_tx

    wallet = await get_or_create_wallet(db, user_id, currency=currency)
    new_balance = _q(Decimal(str(wallet.balance or 0)) + dec_amt)
    wallet.balance = new_balance
    db.add(wallet)

    tx = WalletTransaction(
        user_id=user_id,
        title=title,
        amount=dec_amt,
        balance_after=new_balance,
        currency=currency,
        transaction_type="credit",
        status="completed",
        reference_type=reference_type,
        reference_id=reference_id,
        idempotency_key=idempotency_key,
    )
    db.add(tx)
    await db.flush()
    return tx


async def debit_wallet(
    db: AsyncSession,
    *,
    user_id: int,
    amount: Decimal,
    title: str,
    reference_type: str,
    reference_id: str,
    idempotency_key: str,
    currency: str = "INR",
) -> WalletTransaction:
    dec_amt = _q(amount)
    if dec_amt <= Decimal("0.00"):
        raise WalletError("Debit amount must be positive.")

    existing = await db.execute(
        select(WalletTransaction).filter(WalletTransaction.idempotency_key == idempotency_key)
    )
    prior_tx = existing.scalar_one_or_none()
    if prior_tx:
        return prior_tx

    wallet = await get_or_create_wallet(db, user_id, currency=currency)
    current_bal = _q(Decimal(str(wallet.balance or 0)))
    if current_bal < dec_amt:
        raise WalletError("Insufficient wallet balance.", status_code=400)

    new_balance = _q(current_bal - dec_amt)
    wallet.balance = new_balance
    db.add(wallet)

    tx = WalletTransaction(
        user_id=user_id,
        title=title,
        amount=dec_amt,
        balance_after=new_balance,
        currency=currency,
        transaction_type="debit",
        status="completed",
        reference_type=reference_type,
        reference_id=reference_id,
        idempotency_key=idempotency_key,
    )
    db.add(tx)
    await db.flush()
    return tx
