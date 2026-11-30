import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
import math
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.core.security import (
    get_current_user,
    get_optional_current_user,
    require_db_user,
    resolve_user_from_claims,
)
from app.core.websocket_manager import ws_manager
from app.db.models import StockHolding, StockShare, Turf
from app.db.session import get_db

router = APIRouter()

_MAX_SHARES_PER_ORDER = 10000
# Process-local fallback for SQLite only (single-worker dev/tests); PostgreSQL uses row locks (SELECT FOR UPDATE).
_SQLITE_STOCK_LOCKS: dict[int, asyncio.Lock] = {}


def _is_sqlite_session(db: AsyncSession) -> bool:
    bind = db.get_bind()
    return bind is not None and bind.dialect.name == "sqlite"


def _get_sqlite_stock_lock() -> asyncio.Lock:
    loop_key = id(asyncio.get_running_loop())
    lock = _SQLITE_STOCK_LOCKS.get(loop_key)
    if lock is None:
        lock = asyncio.Lock()
        _SQLITE_STOCK_LOCKS[loop_key] = lock
    return lock


@asynccontextmanager
async def _stock_tx_guard(db: AsyncSession):
    if _is_sqlite_session(db):
        async with _get_sqlite_stock_lock():
            yield
    else:
        yield


class StockTradeRequest(BaseModel):
    stock_id: int
    shares: int


def _validate_trade_request(trade: StockTradeRequest) -> None:
    if trade.stock_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid stock_id.")
    if trade.shares <= 0 or trade.shares > _MAX_SHARES_PER_ORDER:
        raise HTTPException(
            status_code=400,
            detail=f"shares must be between 1 and {_MAX_SHARES_PER_ORDER}.",
        )


@router.get("/")
async def get_turf_stocks(
    db: AsyncSession = Depends(get_db),
    current_user: Optional[dict] = Depends(get_optional_current_user),
):
    result = await db.execute(select(StockShare))
    stocks = result.scalars().all()
    if not stocks:
        turf_res = await db.execute(select(Turf))
        turf = turf_res.scalars().first()
        turf_id = turf.id if turf else None
        default_stock = StockShare(
            turf_id=turf_id,
            share_price=128.75,
            price_change_percentage=6.99,
            available_shares=1000,
        )
        db.add(default_stock)
        await db.commit()
        result = await db.execute(select(StockShare))
        stocks = result.scalars().all()

    viewer = await resolve_user_from_claims(db, current_user) if current_user else None
    holdings_by_stock: dict[int, int] = {}
    if viewer:
        hold_res = await db.execute(
            select(StockHolding).filter(StockHolding.user_id == viewer.id)
        )
        holdings_by_stock = {
            h.stock_id: int(h.shares_owned or 0) for h in hold_res.scalars().all()
        }

    items = []
    for s in stocks:
        owned = holdings_by_stock.get(s.id, 0)
        total_pool = max(int(s.available_shares or 0) + owned, 1)
        rev_share = round((owned / total_pool) * 25.0, 2) if owned > 0 else 0.0
        items.append({
            "id": s.id,
            "turf_name": "Kalyani Sports Turf",
            "location": "Kalyani, West Bengal",
            "share_price": s.share_price,
            "price_change_percentage": s.price_change_percentage,
            "available_shares": s.available_shares,
            "user_owned_shares": owned,
            "user_revenue_share_percentage": rev_share,
        })
    return items


@router.post("/buy")
async def buy_shares(
    trade: StockTradeRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    db_user = await require_db_user(db, current_user)
    _validate_trade_request(trade)
    is_sqlite = _is_sqlite_session(db)

    async with _stock_tx_guard(db):
        stock_stmt = select(StockShare).filter(StockShare.id == trade.stock_id)
        if not is_sqlite:
            stock_stmt = stock_stmt.with_for_update()
        stock = (await db.execute(stock_stmt)).scalar_one_or_none()
        if not stock:
            raise HTTPException(status_code=404, detail="Stock share not found")
        if not math.isfinite(stock.share_price) or stock.share_price <= 0:
            raise HTTPException(status_code=400, detail="Invalid stock share price.")

        dec_res = await db.execute(
            update(StockShare)
            .where(
                StockShare.id == trade.stock_id,
                StockShare.available_shares >= trade.shares,
            )
            .values(available_shares=StockShare.available_shares - trade.shares)
        )
        if (dec_res.rowcount or 0) != 1:
            await db.rollback()
            raise HTTPException(status_code=400, detail="Not enough shares available")

        holding_stmt = select(StockHolding).filter(
            StockHolding.user_id == db_user.id,
            StockHolding.stock_id == trade.stock_id,
        )
        if not is_sqlite:
            holding_stmt = holding_stmt.with_for_update()
        holding = (await db.execute(holding_stmt)).scalar_one_or_none()

        now = datetime.utcnow()
        if holding:
            await db.execute(
                update(StockHolding)
                .where(StockHolding.id == holding.id)
                .values(
                    shares_owned=StockHolding.shares_owned + trade.shares,
                    updated_at=now,
                )
            )
        else:
            try:
                async with db.begin_nested():
                    db.add(
                        StockHolding(
                            user_id=db_user.id,
                            stock_id=trade.stock_id,
                            shares_owned=trade.shares,
                            updated_at=now,
                        )
                    )
                    await db.flush()
            except IntegrityError:
                await db.execute(
                    update(StockHolding)
                    .where(
                        StockHolding.user_id == db_user.id,
                        StockHolding.stock_id == trade.stock_id,
                    )
                    .values(
                        shares_owned=StockHolding.shares_owned + trade.shares,
                        updated_at=now,
                    )
                )

        await db.commit()

        refreshed_stock = (
            await db.execute(select(StockShare).filter(StockShare.id == trade.stock_id))
        ).scalar_one()
        refreshed_holding = (
            await db.execute(
                select(StockHolding).filter(
                    StockHolding.user_id == db_user.id,
                    StockHolding.stock_id == trade.stock_id,
                )
            )
        ).scalar_one()
        remaining_shares = refreshed_stock.available_shares
        share_price = refreshed_stock.share_price
        owned_shares = refreshed_holding.shares_owned

    await ws_manager.broadcast("stocks", {
        "type": "stock_traded",
        "stock_id": trade.stock_id,
        "action": "buy",
        "shares": trade.shares,
        "remaining_shares": remaining_shares,
        "share_price": share_price,
    })

    return {
        "message": f"Successfully purchased {trade.shares} shares!",
        "remaining_shares": remaining_shares,
        "user_owned_shares": owned_shares,
    }


@router.post("/sell")
async def sell_shares(
    trade: StockTradeRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    db_user = await require_db_user(db, current_user)
    _validate_trade_request(trade)
    is_sqlite = _is_sqlite_session(db)

    async with _stock_tx_guard(db):
        stock_stmt = select(StockShare).filter(StockShare.id == trade.stock_id)
        if not is_sqlite:
            stock_stmt = stock_stmt.with_for_update()
        stock = (await db.execute(stock_stmt)).scalar_one_or_none()
        if not stock:
            raise HTTPException(status_code=404, detail="Stock share not found")
        if not math.isfinite(stock.share_price) or stock.share_price <= 0:
            raise HTTPException(status_code=400, detail="Invalid stock share price.")

        holding_stmt = select(StockHolding).filter(
            StockHolding.user_id == db_user.id,
            StockHolding.stock_id == trade.stock_id,
        )
        if not is_sqlite:
            holding_stmt = holding_stmt.with_for_update()
        holding = (await db.execute(holding_stmt)).scalar_one_or_none()

        dec_holding = await db.execute(
            update(StockHolding)
            .where(
                StockHolding.user_id == db_user.id,
                StockHolding.stock_id == trade.stock_id,
                StockHolding.shares_owned >= trade.shares,
            )
            .values(
                shares_owned=StockHolding.shares_owned - trade.shares,
                updated_at=datetime.utcnow(),
            )
        )
        if not holding or (dec_holding.rowcount or 0) != 1:
            await db.rollback()
            raise HTTPException(
                status_code=400,
                detail="Insufficient owned shares to complete sale.",
            )

        await db.execute(
            update(StockShare)
            .where(StockShare.id == trade.stock_id)
            .values(available_shares=StockShare.available_shares + trade.shares)
        )
        await db.commit()

        refreshed_stock = (
            await db.execute(select(StockShare).filter(StockShare.id == trade.stock_id))
        ).scalar_one()
        refreshed_holding = (
            await db.execute(
                select(StockHolding).filter(
                    StockHolding.user_id == db_user.id,
                    StockHolding.stock_id == trade.stock_id,
                )
            )
        ).scalar_one()
        remaining_shares = refreshed_stock.available_shares
        share_price = refreshed_stock.share_price
        owned_shares = refreshed_holding.shares_owned

    await ws_manager.broadcast("stocks", {
        "type": "stock_traded",
        "stock_id": trade.stock_id,
        "action": "sell",
        "shares": trade.shares,
        "remaining_shares": remaining_shares,
        "share_price": share_price,
    })

    return {
        "message": f"Successfully sold {trade.shares} shares!",
        "remaining_shares": remaining_shares,
        "user_owned_shares": owned_shares,
    }

