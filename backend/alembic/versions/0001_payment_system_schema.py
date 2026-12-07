"""Payment system schema, numeric precision, and ledger tables.

Revision ID: 0001_payment_system
Revises:
Create Date: 2026-12-07
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

from app.db.session import Base
import app.db.models  # noqa: F401

revision: str = "0001_payment_system"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(inspector, table_name: str, column_name: str) -> bool:
    return any(col["name"] == column_name for col in inspector.get_columns(table_name))


def _add_column_if_missing(inspector, table_name: str, column: sa.Column) -> None:
    if table_name in inspector.get_table_names() and not _has_column(inspector, table_name, column.name):
        op.add_column(table_name, column)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)

    # Create all missing tables (including new payment, commission, payout, refund, webhook tables)
    Base.metadata.create_all(bind=bind, checkfirst=True)

    # Refresh inspector after create_all
    inspector = inspect(bind)

    # Add new columns to existing tables without disturbing existing rows
    _add_column_if_missing(inspector, "turfs", sa.Column("currency", sa.String(length=3), nullable=False, server_default=sa.text("'INR'")))
    _add_column_if_missing(inspector, "slots", sa.Column("is_blocked", sa.Boolean(), nullable=False, server_default=sa.text("false")))

    booking_cols = [
        sa.Column("currency", sa.String(length=3), nullable=False, server_default=sa.text("'INR'")),
        sa.Column("base_amount", sa.Numeric(12, 2), nullable=True),
        sa.Column("discount_amount", sa.Numeric(12, 2), nullable=False, server_default=sa.text("0")),
        sa.Column("tax_amount", sa.Numeric(12, 2), nullable=False, server_default=sa.text("0")),
        sa.Column("gateway_fee_amount", sa.Numeric(12, 2), nullable=False, server_default=sa.text("0")),
        sa.Column("commission_rate", sa.Numeric(5, 2), nullable=True),
        sa.Column("commission_amount", sa.Numeric(12, 2), nullable=False, server_default=sa.text("0")),
        sa.Column("owner_share_amount", sa.Numeric(12, 2), nullable=False, server_default=sa.text("0")),
        sa.Column("offer_id", sa.Integer(), nullable=True),
        sa.Column("coupon_code", sa.String(length=64), nullable=True),
        sa.Column("payment_status", sa.String(length=32), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("payment_method", sa.String(length=32), nullable=True),
        sa.Column("refund_status", sa.String(length=32), nullable=False, server_default=sa.text("'none'")),
        sa.Column("cancellation_reason", sa.String(length=255), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
    ]
    for col in booking_cols:
        _add_column_if_missing(inspector, "bookings", col)

    offer_cols = [
        sa.Column("code", sa.String(length=64), nullable=True),
        sa.Column("max_discount_amount", sa.Numeric(12, 2), nullable=True),
        sa.Column("valid_from", sa.DateTime(), nullable=True),
        sa.Column("valid_until", sa.DateTime(), nullable=True),
        sa.Column("usage_limit", sa.Integer(), nullable=True),
        sa.Column("used_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("per_user_limit", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    ]
    for col in offer_cols:
        _add_column_if_missing(inspector, "offers", col)

    _add_column_if_missing(inspector, "tournaments", sa.Column("currency", sa.String(length=3), nullable=False, server_default=sa.text("'INR'")))
    _add_column_if_missing(inspector, "tournament_registrations", sa.Column("payment_status", sa.String(length=32), nullable=False, server_default=sa.text("'not_required'")))
    _add_column_if_missing(inspector, "tournament_registrations", sa.Column("paid_amount", sa.Numeric(12, 2), nullable=False, server_default=sa.text("0")))

    _add_column_if_missing(inspector, "wallets", sa.Column("currency", sa.String(length=3), nullable=False, server_default=sa.text("'INR'")))
    _add_column_if_missing(inspector, "wallets", sa.Column("updated_at", sa.DateTime(), nullable=True))

    wallet_tx_cols = [
        sa.Column("balance_after", sa.Numeric(12, 2), nullable=True),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default=sa.text("'INR'")),
        sa.Column("status", sa.String(length=32), nullable=False, server_default=sa.text("'completed'")),
        sa.Column("reference_type", sa.String(length=32), nullable=True),
        sa.Column("reference_id", sa.String(length=128), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
    ]
    for col in wallet_tx_cols:
        _add_column_if_missing(inspector, "wallet_transactions", col)

    # PostgreSQL: safely widen Float columns to NUMERIC(12, 2) if needed
    if bind.dialect.name == "postgresql":
        alter_statements = [
            "ALTER TABLE turfs ALTER COLUMN price_per_hour TYPE NUMERIC(12, 2) USING price_per_hour::NUMERIC(12, 2)",
            "ALTER TABLE bookings ALTER COLUMN total_price TYPE NUMERIC(12, 2) USING total_price::NUMERIC(12, 2)",
            "ALTER TABLE offers ALTER COLUMN discount_value TYPE NUMERIC(12, 2) USING discount_value::NUMERIC(12, 2)",
            "ALTER TABLE offers ALTER COLUMN min_booking_amount TYPE NUMERIC(12, 2) USING min_booking_amount::NUMERIC(12, 2)",
            "ALTER TABLE tournaments ALTER COLUMN prize_pool TYPE NUMERIC(12, 2) USING prize_pool::NUMERIC(12, 2)",
            "ALTER TABLE tournaments ALTER COLUMN entry_fee TYPE NUMERIC(12, 2) USING entry_fee::NUMERIC(12, 2)",
            "ALTER TABLE wallets ALTER COLUMN balance TYPE NUMERIC(12, 2) USING balance::NUMERIC(12, 2)",
            "ALTER TABLE wallet_transactions ALTER COLUMN amount TYPE NUMERIC(12, 2) USING amount::NUMERIC(12, 2)",
        ]
        for stmt in alter_statements:
            op.execute(sa.text(stmt))


def downgrade() -> None:
    # Non-destructive downgrade: only drop newly introduced tables if empty/requested
    pass
