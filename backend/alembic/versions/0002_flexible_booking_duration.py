"""Add start_time and end_time to bookings for flexible booking durations.

Revision ID: 0002_flexible_booking_duration
Revises: 0001_payment_system
Create Date: 2026-12-15
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


revision: str = "0002_flexible_booking_duration"
down_revision: Union[str, None] = "0001_payment_system"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(inspector, table_name: str, column_name: str) -> bool:
    return any(col["name"] == column_name for col in inspector.get_columns(table_name))


def _has_index(inspector, table_name: str, index_name: str) -> bool:
    return any(idx.get("name") == index_name for idx in inspector.get_indexes(table_name))


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)

    if "bookings" in inspector.get_table_names():
        if not _has_column(inspector, "bookings", "start_time"):
            op.add_column("bookings", sa.Column("start_time", sa.DateTime(), nullable=True))
        if not _has_column(inspector, "bookings", "end_time"):
            op.add_column("bookings", sa.Column("end_time", sa.DateTime(), nullable=True))

        inspector = inspect(bind)
        if not _has_index(inspector, "bookings", "ix_bookings_start_time"):
            op.create_index("ix_bookings_start_time", "bookings", ["start_time"])
        if not _has_index(inspector, "bookings", "ix_bookings_end_time"):
            op.create_index("ix_bookings_end_time", "bookings", ["end_time"])

        # Backfill existing bookings non-destructively from linked slot + duration_minutes
        if bind.dialect.name == "sqlite":
            op.execute(
                sa.text(
                    "UPDATE bookings "
                    "SET start_time = (SELECT s.start_time FROM slots s WHERE s.id = bookings.slot_id) "
                    "WHERE start_time IS NULL AND slot_id IS NOT NULL"
                )
            )
            op.execute(
                sa.text(
                    "UPDATE bookings "
                    "SET end_time = datetime(start_time, '+' || COALESCE(duration_minutes, 60) || ' minutes') "
                    "WHERE end_time IS NULL AND start_time IS NOT NULL"
                )
            )
        else:
            op.execute(
                sa.text(
                    "UPDATE bookings b "
                    "SET start_time = s.start_time "
                    "FROM slots s "
                    "WHERE b.slot_id = s.id AND b.start_time IS NULL"
                )
            )
            op.execute(
                sa.text(
                    "UPDATE bookings "
                    "SET end_time = start_time + (COALESCE(duration_minutes, 60) * INTERVAL '1 minute') "
                    "WHERE end_time IS NULL AND start_time IS NOT NULL"
                )
            )


def downgrade() -> None:
    # Non-destructive downgrade: preserve existing booking data
    pass
