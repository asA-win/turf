import os
import logging
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.api_v1.api import api_router
from app.db.session import engine, Base, get_db
import app.db.models # Ensure models are loaded

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Ensure uploads directory exists relative to backend root
UPLOAD_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

app = FastAPI(title="Turf App API", description="Scalable, Secure, Cloud-Native API")

# Mount static uploads directory for free local file serving
app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")

async def run_auto_migrations():
    """Safely apply missing columns across existing Postgres/SQLite tables."""
    is_sqlite = "sqlite" in engine.url.drivername

    async with engine.begin() as conn:
        if is_sqlite:
            # Query existing columns for users
            try:
                user_cols_res = await conn.execute(text("PRAGMA table_info(users)"))
                user_cols = {row[1] for row in user_cols_res.fetchall()}
                user_additions = [
                    ("phone", "VARCHAR"),
                    ("hashed_password", "VARCHAR"),
                    ("is_verified", "BOOLEAN DEFAULT 0"),
                    ("owner_status", "VARCHAR DEFAULT 'pending'"),
                    ("rejection_reason", "VARCHAR"),
                    ("business_name", "VARCHAR"),
                    ("city", "VARCHAR"),
                    ("token_version", "INTEGER NOT NULL DEFAULT 1"),
                    ("created_at", "TIMESTAMP"),
                ]
                for col_name, col_type in user_additions:
                    if col_name not in user_cols:
                        try:
                            await conn.execute(text(f"ALTER TABLE users ADD COLUMN {col_name} {col_type}"))
                            logger.info(f"SQLite auto-migration: Added users.{col_name}")
                        except Exception as e:
                            logger.debug(f"SQLite user col add note ({col_name}): {e}")
                try:
                    await conn.execute(text("UPDATE users SET token_version = 1 WHERE token_version IS NULL"))
                except Exception as e:
                    logger.debug(f"SQLite token_version backfill note: {e}")
            except Exception as e:
                logger.debug(f"SQLite users pragma note: {e}")

            # Query existing columns for turfs
            try:
                turf_cols_res = await conn.execute(text("PRAGMA table_info(turfs)"))
                turf_cols = {row[1] for row in turf_cols_res.fetchall()}
                turf_additions = [
                    ("owner_id", "INTEGER REFERENCES users(id)"),
                    ("pitch_info", "VARCHAR DEFAULT '1 Nets'"),
                    ("equipment_provided", "VARCHAR"),
                    ("turf_type", "VARCHAR DEFAULT 'Artificial'"),
                    ("status", "VARCHAR DEFAULT 'pending'"),
                    ("rejection_reason", "VARCHAR"),
                    ("document_url", "VARCHAR"),
                    ("contact_phone", "VARCHAR"),
                    ("created_at", "TIMESTAMP"),
                    ("currency", "VARCHAR(3) NOT NULL DEFAULT 'INR'"),
                ]
                for col_name, col_type in turf_additions:
                    if col_name not in turf_cols:
                        try:
                            await conn.execute(text(f"ALTER TABLE turfs ADD COLUMN {col_name} {col_type}"))
                            logger.info(f"SQLite auto-migration: Added turfs.{col_name}")
                        except Exception as e:
                            logger.debug(f"SQLite turf col add note ({col_name}): {e}")
            except Exception as e:
                logger.debug(f"SQLite turfs pragma note: {e}")

            # Slots & Matches
            try:
                slot_cols_res = await conn.execute(text("PRAGMA table_info(slots)"))
                slot_cols = {row[1] for row in slot_cols_res.fetchall()}
                if "locked_until" not in slot_cols:
                    try: await conn.execute(text("ALTER TABLE slots ADD COLUMN locked_until TIMESTAMP"))
                    except Exception: pass
                if "locked_by" not in slot_cols:
                    try: await conn.execute(text("ALTER TABLE slots ADD COLUMN locked_by INTEGER REFERENCES users(id)"))
                    except Exception: pass
                if "is_blocked" not in slot_cols:
                    try: await conn.execute(text("ALTER TABLE slots ADD COLUMN is_blocked BOOLEAN NOT NULL DEFAULT 0"))
                    except Exception: pass

                match_cols_res = await conn.execute(text("PRAGMA table_info(matches)"))
                match_cols = {row[1] for row in match_cols_res.fetchall()}
                match_additions = [
                    ("creator_id", "INTEGER REFERENCES users(id)"),
                    ("turf_id", "INTEGER REFERENCES turfs(id)"),
                    ("title", "VARCHAR"),
                    ("sport_type", "VARCHAR DEFAULT 'Football'"),
                    ("format", "VARCHAR DEFAULT '5v5'"),
                    ("venue_name", "VARCHAR DEFAULT 'Play Arena'"),
                    ("location", "VARCHAR DEFAULT 'Koramangala, Bengaluru'"),
                    ("match_date", "VARCHAR"),
                    ("match_time", "VARCHAR"),
                    ("duration_minutes", "INTEGER DEFAULT 60"),
                    ("team_a_name", "VARCHAR DEFAULT 'Team Alpha'"),
                    ("team_b_name", "VARCHAR DEFAULT 'Team Beta'"),
                    ("team_a_score", "INTEGER DEFAULT 0"),
                    ("team_b_score", "INTEGER DEFAULT 0"),
                    ("team_a_color", "VARCHAR DEFAULT 'Neon Green'"),
                    ("team_b_color", "VARCHAR DEFAULT 'Royal Blue'"),
                    ("status", "VARCHAR DEFAULT 'scheduled'"),
                    ("max_players", "INTEGER DEFAULT 10"),
                    ("current_players_count", "INTEGER DEFAULT 1"),
                    ("price_per_player", "FLOAT DEFAULT 0.0"),
                    ("skill_level", "VARCHAR DEFAULT 'Intermediate'"),
                    ("scoreboard_state_json", "TEXT"),
                    ("timeline_events_json", "TEXT"),
                    ("mvp_player_name", "VARCHAR"),
                    ("mvp_notes", "VARCHAR"),
                    ("start_time", "TIMESTAMP DEFAULT CURRENT_TIMESTAMP"),
                    ("created_at", "TIMESTAMP DEFAULT CURRENT_TIMESTAMP"),
                    ("updated_at", "TIMESTAMP DEFAULT CURRENT_TIMESTAMP"),
                ]
                for col_name, col_type in match_additions:
                    if col_name not in match_cols:
                        try:
                            await conn.execute(text(f"ALTER TABLE matches ADD COLUMN {col_name} {col_type}"))
                            logger.info(f"SQLite auto-migration: Added matches.{col_name}")
                        except Exception as e:
                            logger.debug(f"SQLite match col add note ({col_name}): {e}")

                try:
                    await conn.execute(text("""
                        CREATE TABLE IF NOT EXISTS match_participants (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            match_id INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
                            user_id INTEGER NOT NULL REFERENCES users(id),
                            team VARCHAR DEFAULT 'A',
                            player_name VARCHAR NOT NULL,
                            player_role VARCHAR,
                            jersey_number VARCHAR,
                            joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                        )
                    """))
                except Exception as e:
                    logger.debug(f"SQLite match_participants table note: {e}")
                # Tournament table auto-migration
                try:
                    tourn_cols_res = await conn.execute(text("PRAGMA table_info(tournaments)"))
                    tourn_cols = {row[1] for row in tourn_cols_res.fetchall()}
                    tourn_additions = [
                        ("description", "TEXT"),
                        ("sport", "VARCHAR DEFAULT 'Football'"),
                        ("level", "VARCHAR DEFAULT 'Open Category'"),
                        ("venue", "VARCHAR DEFAULT 'Play Arena'"),
                        ("area", "VARCHAR DEFAULT 'Koramangala'"),
                        ("city", "VARCHAR DEFAULT 'Bangalore'"),
                        ("banner_image", "VARCHAR"),
                        ("entry_fee", "FLOAT DEFAULT 0.0"),
                        ("currency", "VARCHAR(3) NOT NULL DEFAULT 'INR'"),
                        ("registered_teams_count", "INTEGER DEFAULT 0"),
                        ("end_date", "TIMESTAMP"),
                        ("registration_deadline", "TIMESTAMP"),
                        ("rules", "TEXT"),
                        ("creator_id", "INTEGER REFERENCES users(id)"),
                        ("contact_phone", "VARCHAR"),
                        ("organizer_name", "VARCHAR"),
                        ("fixtures_generated", "BOOLEAN DEFAULT 0"),
                        ("created_at", "TIMESTAMP DEFAULT CURRENT_TIMESTAMP"),
                        ("updated_at", "TIMESTAMP DEFAULT CURRENT_TIMESTAMP"),
                    ]
                    for col_name, col_type in tourn_additions:
                        if col_name not in tourn_cols:
                            try:
                                await conn.execute(text(f"ALTER TABLE tournaments ADD COLUMN {col_name} {col_type}"))
                                logger.info(f"SQLite auto-migration: Added tournaments.{col_name}")
                            except Exception as e:
                                logger.debug(f"SQLite tourn col add note ({col_name}): {e}")
                except Exception as e:
                    logger.debug(f"SQLite tournaments pragma note: {e}")

                try:
                    await conn.execute(text("""
                        CREATE TABLE IF NOT EXISTS direct_messages (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            room_id VARCHAR NOT NULL,
                            sender_id INTEGER REFERENCES users(id),
                            recipient_id INTEGER REFERENCES users(id),
                            sender_name VARCHAR,
                            message TEXT,
                            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                        )
                    """))
                except Exception as e:
                    logger.debug(f"SQLite direct_messages table note: {e}")

                try:
                    otp_cols_res = await conn.execute(text("PRAGMA table_info(otp_codes)"))
                    otp_cols = {row[1] for row in otp_cols_res.fetchall()}
                    otp_additions = [
                        ("purpose", "VARCHAR DEFAULT 'login'"),
                        ("attempts", "INTEGER DEFAULT 0"),
                        ("locked_until", "TIMESTAMP"),
                    ]
                    for col_name, col_type in otp_additions:
                        if col_name not in otp_cols:
                            try:
                                await conn.execute(text(f"ALTER TABLE otp_codes ADD COLUMN {col_name} {col_type}"))
                                logger.info(f"SQLite auto-migration: Added otp_codes.{col_name}")
                            except Exception as e:
                                logger.debug(f"SQLite otp_codes col add note ({col_name}): {e}")
                except Exception as e:
                    logger.debug(f"SQLite otp_codes pragma note: {e}")

                try:
                    booking_cols_res = await conn.execute(text("PRAGMA table_info(bookings)"))
                    booking_cols = {row[1] for row in booking_cols_res.fetchall()}
                    booking_additions = [
                        ("start_time", "TIMESTAMP"),
                        ("end_time", "TIMESTAMP"),
                        ("duration_minutes", "INTEGER DEFAULT 60"),
                        ("player_count", "INTEGER DEFAULT 1"),
                        ("extras", "TEXT"),
                        ("pass_code", "VARCHAR"),
                        ("checked_in_at", "TIMESTAMP"),
                        ("checked_in_by", "INTEGER"),
                        ("currency", "VARCHAR(3) NOT NULL DEFAULT 'INR'"),
                        ("base_amount", "NUMERIC(12,2)"),
                        ("discount_amount", "NUMERIC(12,2) NOT NULL DEFAULT 0"),
                        ("tax_amount", "NUMERIC(12,2) NOT NULL DEFAULT 0"),
                        ("gateway_fee_amount", "NUMERIC(12,2) NOT NULL DEFAULT 0"),
                        ("commission_rate", "NUMERIC(5,2)"),
                        ("commission_amount", "NUMERIC(12,2) NOT NULL DEFAULT 0"),
                        ("owner_share_amount", "NUMERIC(12,2) NOT NULL DEFAULT 0"),
                        ("offer_id", "INTEGER"),
                        ("coupon_code", "VARCHAR(64)"),
                        ("payment_status", "VARCHAR(32) NOT NULL DEFAULT 'pending'"),
                        ("payment_method", "VARCHAR(32)"),
                        ("refund_status", "VARCHAR(32) NOT NULL DEFAULT 'none'"),
                        ("cancellation_reason", "VARCHAR(255)"),
                        ("cancelled_at", "TIMESTAMP"),
                        ("created_at", "TIMESTAMP"),
                    ]
                    for col_name, col_type in booking_additions:
                        if col_name not in booking_cols:
                            try:
                                await conn.execute(text(f"ALTER TABLE bookings ADD COLUMN {col_name} {col_type}"))
                                logger.info(f"SQLite auto-migration: Added bookings.{col_name}")
                            except Exception as e:
                                logger.debug(f"SQLite bookings col add note ({col_name}): {e}")
                except Exception as e:
                    logger.debug(f"SQLite bookings pragma note: {e}")

                for tbl_name, additions in (
                    ("wallets", [("currency", "VARCHAR(3) NOT NULL DEFAULT 'INR'"), ("updated_at", "TIMESTAMP")]),
                        ("wallet_transactions",
                        [
                            ("balance_after", "NUMERIC(12,2)"),
                            ("currency", "VARCHAR(3) NOT NULL DEFAULT 'INR'"),
                            ("status", "VARCHAR(32) NOT NULL DEFAULT 'completed'"),
                            ("reference_type", "VARCHAR(32)"),
                            ("reference_id", "VARCHAR(128)"),
                            ("idempotency_key", "VARCHAR(128)"),
                        ],
                    ),
                    (
                        "tournament_registrations",
                        [
                            ("payment_status", "VARCHAR(32) NOT NULL DEFAULT 'not_required'"),
                            ("paid_amount", "NUMERIC(12,2) NOT NULL DEFAULT 0"),
                        ],
                    ),
                    (
                        "offers",
                        [
                            ("code", "VARCHAR(64)"),
                            ("max_discount_amount", "NUMERIC(12,2)"),
                            ("valid_from", "TIMESTAMP"),
                            ("valid_until", "TIMESTAMP"),
                            ("usage_limit", "INTEGER"),
                            ("used_count", "INTEGER NOT NULL DEFAULT 0"),
                            ("per_user_limit", "INTEGER NOT NULL DEFAULT 1"),
                            ("is_active", "BOOLEAN NOT NULL DEFAULT 1"),
                        ],
                    ),
                ):
                    try:
                        cols_res = await conn.execute(text(f"PRAGMA table_info({tbl_name})"))
                        existing_cols = {row[1] for row in cols_res.fetchall()}
                        for col_name, col_type in additions:
                            if col_name not in existing_cols:
                                try:
                                    await conn.execute(text(f"ALTER TABLE {tbl_name} ADD COLUMN {col_name} {col_type}"))
                                    logger.info(f"SQLite auto-migration: Added {tbl_name}.{col_name}")
                                except Exception as e:
                                    logger.debug(f"SQLite {tbl_name} col add note ({col_name}): {e}")
                    except Exception as e:
                        logger.debug(f"SQLite {tbl_name} pragma note: {e}")

                sqlite_new_table_statements = [
                    "CREATE INDEX IF NOT EXISTS ix_bookings_pass_code ON bookings (pass_code)",
                    "CREATE INDEX IF NOT EXISTS ix_bookings_start_time ON bookings (start_time)",
                    "CREATE INDEX IF NOT EXISTS ix_bookings_end_time ON bookings (end_time)",
                    """UPDATE bookings SET start_time = (SELECT s.start_time FROM slots s WHERE s.id = bookings.slot_id) WHERE start_time IS NULL AND slot_id IS NOT NULL""",
                    """UPDATE bookings SET end_time = datetime(start_time, '+' || COALESCE(duration_minutes, 60) || ' minutes') WHERE end_time IS NULL AND start_time IS NOT NULL""",
                    "CREATE UNIQUE INDEX IF NOT EXISTS ix_offers_code ON offers (code)",
                    """CREATE TABLE IF NOT EXISTS stock_holdings (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id INTEGER NOT NULL REFERENCES users(id),
                        stock_id INTEGER NOT NULL REFERENCES stock_shares(id) ON DELETE CASCADE,
                        shares_owned INTEGER NOT NULL DEFAULT 0 CHECK (shares_owned >= 0),
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        CONSTRAINT uq_stock_holding_user_stock UNIQUE (user_id, stock_id)
                    )""",
                    "CREATE INDEX IF NOT EXISTS ix_stock_holdings_user_id ON stock_holdings (user_id)",
                    "CREATE INDEX IF NOT EXISTS ix_stock_holdings_stock_id ON stock_holdings (stock_id)",
                    """CREATE TABLE IF NOT EXISTS team_members (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        team_id INTEGER NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
                        user_id INTEGER REFERENCES users(id),
                        member_name VARCHAR NOT NULL,
                        role VARCHAR NOT NULL DEFAULT 'Player',
                        status VARCHAR NOT NULL DEFAULT 'invited',
                        invited_by INTEGER REFERENCES users(id),
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        CONSTRAINT uq_team_member_team_user UNIQUE (team_id, user_id)
                    )""",
                    "CREATE INDEX IF NOT EXISTS ix_team_members_team_id ON team_members (team_id)",
                    "CREATE INDEX IF NOT EXISTS ix_team_members_user_id ON team_members (user_id)",
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_team_member_guest_name ON team_members (team_id, LOWER(member_name)) WHERE user_id IS NULL",
                ]
                for stmt in sqlite_new_table_statements:
                    try:
                        await conn.execute(text(stmt))
                    except Exception as e:
                        logger.debug(f"SQLite additive table/index note: {e}")
            except Exception as e:
                logger.debug(f"SQLite auxiliary pragma note: {e}")
        else:
            migration_statements = [
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS phone VARCHAR",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS hashed_password VARCHAR",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS is_verified BOOLEAN DEFAULT FALSE",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS owner_status VARCHAR DEFAULT 'pending'",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS rejection_reason VARCHAR",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS business_name VARCHAR",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS city VARCHAR",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS token_version INTEGER NOT NULL DEFAULT 1",
                "UPDATE users SET token_version = 1 WHERE token_version IS NULL",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP",
                "ALTER TABLE turfs ADD COLUMN IF NOT EXISTS owner_id INTEGER REFERENCES users(id)",
                "ALTER TABLE turfs ADD COLUMN IF NOT EXISTS pitch_info VARCHAR DEFAULT '1 Nets'",
                "ALTER TABLE turfs ADD COLUMN IF NOT EXISTS equipment_provided VARCHAR",
                "ALTER TABLE turfs ADD COLUMN IF NOT EXISTS turf_type VARCHAR DEFAULT 'Artificial'",
                "ALTER TABLE turfs ADD COLUMN IF NOT EXISTS status VARCHAR DEFAULT 'pending'",
                "ALTER TABLE turfs ADD COLUMN IF NOT EXISTS rejection_reason VARCHAR",
                "ALTER TABLE turfs ADD COLUMN IF NOT EXISTS document_url VARCHAR",
                "ALTER TABLE turfs ADD COLUMN IF NOT EXISTS contact_phone VARCHAR",
                "ALTER TABLE turfs ADD COLUMN IF NOT EXISTS created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP",
                "ALTER TABLE turfs ADD COLUMN IF NOT EXISTS currency VARCHAR(3) NOT NULL DEFAULT 'INR'",
                "ALTER TABLE slots ADD COLUMN IF NOT EXISTS locked_until TIMESTAMP",
                "ALTER TABLE slots ADD COLUMN IF NOT EXISTS locked_by INTEGER REFERENCES users(id)",
                "ALTER TABLE slots ADD COLUMN IF NOT EXISTS is_blocked BOOLEAN NOT NULL DEFAULT FALSE",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS creator_id INTEGER REFERENCES users(id)",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS turf_id INTEGER REFERENCES turfs(id)",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS title VARCHAR",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS sport_type VARCHAR DEFAULT 'Football'",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS format VARCHAR DEFAULT '5v5'",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS venue_name VARCHAR DEFAULT 'Play Arena'",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS location VARCHAR DEFAULT 'Koramangala, Bengaluru'",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS match_date VARCHAR",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS match_time VARCHAR",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS duration_minutes INTEGER DEFAULT 60",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS team_a_name VARCHAR DEFAULT 'Team Alpha'",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS team_b_name VARCHAR DEFAULT 'Team Beta'",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS team_a_score INTEGER DEFAULT 0",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS team_b_score INTEGER DEFAULT 0",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS team_a_color VARCHAR DEFAULT 'Neon Green'",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS team_b_color VARCHAR DEFAULT 'Royal Blue'",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS status VARCHAR DEFAULT 'scheduled'",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS max_players INTEGER DEFAULT 10",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS current_players_count INTEGER DEFAULT 1",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS price_per_player FLOAT DEFAULT 0.0",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS skill_level VARCHAR DEFAULT 'Intermediate'",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS scoreboard_state_json TEXT",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS timeline_events_json TEXT",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS mvp_player_name VARCHAR",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS mvp_notes VARCHAR",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS start_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP",
                "ALTER TABLE matches ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP",
                """CREATE TABLE IF NOT EXISTS match_participants (
                    id SERIAL PRIMARY KEY,
                    match_id INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    team VARCHAR DEFAULT 'A',
                    player_name VARCHAR NOT NULL,
                    player_role VARCHAR,
                    jersey_number VARCHAR,
                    joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )""",
                "ALTER TABLE tournaments ADD COLUMN IF NOT EXISTS description TEXT",
                "ALTER TABLE tournaments ADD COLUMN IF NOT EXISTS sport VARCHAR DEFAULT 'Football'",
                "ALTER TABLE tournaments ADD COLUMN IF NOT EXISTS level VARCHAR DEFAULT 'Open Category'",
                "ALTER TABLE tournaments ADD COLUMN IF NOT EXISTS venue VARCHAR DEFAULT 'Play Arena'",
                "ALTER TABLE tournaments ADD COLUMN IF NOT EXISTS area VARCHAR DEFAULT 'Koramangala'",
                "ALTER TABLE tournaments ADD COLUMN IF NOT EXISTS city VARCHAR DEFAULT 'Bangalore'",
                "ALTER TABLE tournaments ADD COLUMN IF NOT EXISTS banner_image VARCHAR",
                "ALTER TABLE tournaments ADD COLUMN IF NOT EXISTS entry_fee FLOAT DEFAULT 0.0",
                "ALTER TABLE tournaments ADD COLUMN IF NOT EXISTS currency VARCHAR(3) NOT NULL DEFAULT 'INR'",
                "ALTER TABLE tournaments ADD COLUMN IF NOT EXISTS registered_teams_count INTEGER DEFAULT 0",
                "ALTER TABLE tournaments ADD COLUMN IF NOT EXISTS end_date TIMESTAMP",
                "ALTER TABLE tournaments ADD COLUMN IF NOT EXISTS registration_deadline TIMESTAMP",
                "ALTER TABLE tournaments ADD COLUMN IF NOT EXISTS rules TEXT",
                "ALTER TABLE tournaments ADD COLUMN IF NOT EXISTS creator_id INTEGER REFERENCES users(id)",
                "ALTER TABLE tournaments ADD COLUMN IF NOT EXISTS contact_phone VARCHAR",
                "ALTER TABLE tournaments ADD COLUMN IF NOT EXISTS organizer_name VARCHAR",
                "ALTER TABLE tournaments ADD COLUMN IF NOT EXISTS fixtures_generated BOOLEAN DEFAULT FALSE",
                "ALTER TABLE tournaments ADD COLUMN IF NOT EXISTS created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP",
                "ALTER TABLE tournaments ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP",
                "ALTER TABLE tournament_registrations ADD COLUMN IF NOT EXISTS payment_status VARCHAR(32) NOT NULL DEFAULT 'not_required'",
                "ALTER TABLE tournament_registrations ADD COLUMN IF NOT EXISTS paid_amount NUMERIC(12,2) NOT NULL DEFAULT 0",
                "ALTER TABLE offers ADD COLUMN IF NOT EXISTS code VARCHAR(64)",
                "ALTER TABLE offers ADD COLUMN IF NOT EXISTS max_discount_amount NUMERIC(12,2)",
                "ALTER TABLE offers ADD COLUMN IF NOT EXISTS valid_from TIMESTAMP",
                "ALTER TABLE offers ADD COLUMN IF NOT EXISTS valid_until TIMESTAMP",
                "ALTER TABLE offers ADD COLUMN IF NOT EXISTS usage_limit INTEGER",
                "ALTER TABLE offers ADD COLUMN IF NOT EXISTS used_count INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE offers ADD COLUMN IF NOT EXISTS per_user_limit INTEGER NOT NULL DEFAULT 1",
                "ALTER TABLE offers ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE",
                "CREATE UNIQUE INDEX IF NOT EXISTS ix_offers_code ON offers (code)",
                """CREATE TABLE IF NOT EXISTS direct_messages (
                    id SERIAL PRIMARY KEY,
                    room_id VARCHAR NOT NULL,
                    sender_id INTEGER REFERENCES users(id),
                    recipient_id INTEGER REFERENCES users(id),
                    sender_name VARCHAR,
                    message TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )""",
                "ALTER TABLE otp_codes ADD COLUMN IF NOT EXISTS purpose VARCHAR DEFAULT 'login'",
                "ALTER TABLE otp_codes ADD COLUMN IF NOT EXISTS attempts INTEGER DEFAULT 0",
                "ALTER TABLE otp_codes ADD COLUMN IF NOT EXISTS locked_until TIMESTAMP",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS start_time TIMESTAMP",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS end_time TIMESTAMP",
                "CREATE INDEX IF NOT EXISTS ix_bookings_start_time ON bookings (start_time)",
                "CREATE INDEX IF NOT EXISTS ix_bookings_end_time ON bookings (end_time)",
                "UPDATE bookings b SET start_time = s.start_time FROM slots s WHERE b.slot_id = s.id AND b.start_time IS NULL",
                "UPDATE bookings SET end_time = start_time + (COALESCE(duration_minutes, 60) * INTERVAL '1 minute') WHERE end_time IS NULL AND start_time IS NOT NULL",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS duration_minutes INTEGER DEFAULT 60",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS player_count INTEGER DEFAULT 1",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS extras TEXT",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS pass_code VARCHAR",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS checked_in_at TIMESTAMP",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS checked_in_by INTEGER",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS currency VARCHAR(3) NOT NULL DEFAULT 'INR'",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS base_amount NUMERIC(12,2)",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS discount_amount NUMERIC(12,2) NOT NULL DEFAULT 0",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS tax_amount NUMERIC(12,2) NOT NULL DEFAULT 0",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS gateway_fee_amount NUMERIC(12,2) NOT NULL DEFAULT 0",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS commission_rate NUMERIC(5,2)",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS commission_amount NUMERIC(12,2) NOT NULL DEFAULT 0",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS owner_share_amount NUMERIC(12,2) NOT NULL DEFAULT 0",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS offer_id INTEGER",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS coupon_code VARCHAR(64)",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS payment_status VARCHAR(32) NOT NULL DEFAULT 'pending'",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS payment_method VARCHAR(32)",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS refund_status VARCHAR(32) NOT NULL DEFAULT 'none'",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS cancellation_reason VARCHAR(255)",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS cancelled_at TIMESTAMP",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP",
                "ALTER TABLE wallets ADD COLUMN IF NOT EXISTS currency VARCHAR(3) NOT NULL DEFAULT 'INR'",
                "ALTER TABLE wallets ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP",
                "ALTER TABLE wallet_transactions ADD COLUMN IF NOT EXISTS balance_after NUMERIC(12,2)",
                "ALTER TABLE wallet_transactions ADD COLUMN IF NOT EXISTS currency VARCHAR(3) NOT NULL DEFAULT 'INR'",
                "ALTER TABLE wallet_transactions ADD COLUMN IF NOT EXISTS status VARCHAR(32) NOT NULL DEFAULT 'completed'",
                "ALTER TABLE wallet_transactions ADD COLUMN IF NOT EXISTS reference_type VARCHAR(32)",
                "ALTER TABLE wallet_transactions ADD COLUMN IF NOT EXISTS reference_id VARCHAR(128)",
                "ALTER TABLE wallet_transactions ADD COLUMN IF NOT EXISTS idempotency_key VARCHAR(128)",
                "CREATE INDEX IF NOT EXISTS ix_bookings_pass_code ON bookings (pass_code)",
                """CREATE TABLE IF NOT EXISTS stock_holdings (
                    id SERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    stock_id INTEGER NOT NULL REFERENCES stock_shares(id) ON DELETE CASCADE,
                    shares_owned INTEGER NOT NULL DEFAULT 0 CHECK (shares_owned >= 0),
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    CONSTRAINT uq_stock_holding_user_stock UNIQUE (user_id, stock_id)
                )""",
                "CREATE INDEX IF NOT EXISTS ix_stock_holdings_user_id ON stock_holdings (user_id)",
                "CREATE INDEX IF NOT EXISTS ix_stock_holdings_stock_id ON stock_holdings (stock_id)",
                """CREATE TABLE IF NOT EXISTS team_members (
                    id SERIAL PRIMARY KEY,
                    team_id INTEGER NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
                    user_id INTEGER REFERENCES users(id),
                    member_name VARCHAR NOT NULL,
                    role VARCHAR NOT NULL DEFAULT 'Player',
                    status VARCHAR NOT NULL DEFAULT 'invited',
                    invited_by INTEGER REFERENCES users(id),
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    CONSTRAINT uq_team_member_team_user UNIQUE (team_id, user_id)
                )""",
                "CREATE INDEX IF NOT EXISTS ix_team_members_team_id ON team_members (team_id)",
                "CREATE INDEX IF NOT EXISTS ix_team_members_user_id ON team_members (user_id)",
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_team_member_guest_name ON team_members (team_id, LOWER(member_name)) WHERE user_id IS NULL",
            ]
            for stmt in migration_statements:
                try:
                    async with conn.begin_nested():
                        await conn.execute(text(stmt))
                except Exception as e:
                    logger.debug(f"Migration note ({stmt}): {e}")

async def ensure_super_admin(db_session=None):
    """Bootstrap initial super-admin account once from env vars without ever overwriting existing passwords."""
    from app.db.session import AsyncSessionLocal
    from app.db.models import User
    from app.core.config import settings
    from app.core.security import hash_password
    from sqlalchemy.future import select

    admin_email = (os.getenv("ADMIN_EMAIL") or settings.ADMIN_EMAIL or "").strip().lower()
    admin_password = (os.getenv("ADMIN_PASSWORD") or settings.ADMIN_PASSWORD or "").strip()

    if not admin_email or not admin_password:
        logger.info("ADMIN_EMAIL/ADMIN_PASSWORD not set; skipping super-admin bootstrap.")
        return

    async def _seed(session):
        res = await session.execute(select(User).filter(User.email == admin_email))
        admin = res.scalar_one_or_none()
        if not admin:
            admin = User(
                email=admin_email,
                full_name="Platform Super Admin",
                firebase_uid=f"admin_{admin_email.replace('@', '_').replace('.', '_')}",
                role="admin",
                hashed_password=hash_password(admin_password),
                owner_status="approved",
                is_verified=True
            )
            session.add(admin)
            await session.commit()
            logger.info(f"Super-admin bootstrapped: {admin_email}")
        else:
            # Preserve existing administrator password across restarts.
            changed = False
            if admin.role != "admin":
                admin.role = "admin"
                changed = True
            if not admin.is_verified:
                admin.is_verified = True
                changed = True
            if admin.owner_status != "approved":
                admin.owner_status = "approved"
                changed = True
            if not admin.hashed_password:
                admin.hashed_password = hash_password(admin_password)
                changed = True
            if changed:
                await session.commit()
            logger.info(f"Super-admin verified without modifying password: {admin_email}")

    if db_session is not None:
        try:
            await _seed(db_session)
        except Exception as e:
            logger.warning(f"Super-admin verification note: {e}")
    else:
        async with AsyncSessionLocal() as session:
            try:
                await _seed(session)
            except Exception as e:
                logger.warning(f"Super-admin verification note: {e}")

@app.on_event("startup")
async def on_startup():
    import sys
    import asyncio
    from app.core.config import settings

    settings.validate_required_secrets()

    if "pytest" in sys.modules:
        logger.info("Running under pytest: skipping startup DB auto-migration loop.")
        return

    db_host = engine.url.host or "local/sqlite"
    logger.info(f"Connecting to database host: {db_host} (driver: {engine.url.drivername})...")
    logger.info("Initializing database tables...")
    for attempt in range(1, 4):
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            await run_auto_migrations()
            await ensure_super_admin()
            logger.info("Database tables and column migrations completed successfully.")
            if not settings.is_production() and settings.ENABLE_DEMO_SEED:
                try:
                    from seed_db import seed_data
                    await seed_data()
                    logger.info("Development demo data seeded successfully.")
                except Exception as seed_err:
                    logger.warning(f"Seed data notice: {seed_err}")
            break
        except Exception as e:
            logger.warning(f"Database connection attempt {attempt}/3 failed: {e}. Retrying in 1s...")
            if attempt == 3:
                logger.error(f"Failed to connect to database at '{db_host}'.")
                if os.getenv("ENVIRONMENT") == "development" or db_host in ("localhost", "127.0.0.1"):
                    logger.warning("Local development: continuing in degraded mode.")
                    break
                raise
            await asyncio.sleep(1)

def build_cors_options(cfg=None) -> dict:
    """Build strict CORS middleware options without wildcard origins + credentials."""
    from app.core.config import settings as default_settings
    active_settings = cfg or default_settings
    origins = [o for o in active_settings.get_allowed_origins() if o != "*"]
    allow_origin_regex = None

    # Allow local Flutter Web / localhost ports in non-production when ALLOWED_ORIGINS is omitted
    if not active_settings.is_production() and not origins:
        allow_origin_regex = r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"

    return {
        "allow_origins": origins,
        "allow_origin_regex": allow_origin_regex,
        "allow_credentials": True,
        "allow_methods": ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        "allow_headers": ["Authorization", "Content-Type", "Accept"],
    }


# Add CORS middleware
app.add_middleware(CORSMiddleware, **build_cors_options())

@app.middleware("http")
async def log_requests(request: Request, call_next):
    if request.method == "OPTIONS":
        return await call_next(request)
        
    logger.info(f"Incoming Request: {request.method} {request.url}")
    try:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        if response.status_code >= 400:
            logger.error(f"Error Response: {response.status_code} for {request.url}")
        return response
    except Exception as e:
        logger.exception(f"Exception during request: {e}")
        raise

app.include_router(api_router, prefix="/api/v1")

@app.get("/")
def root():
    return {"message": "Welcome to Turf App API"}

@app.get("/health")
def health():
    return {"status": "ok", "app": "Turf App API"}


@app.get("/ready")
async def readiness(db: AsyncSession = Depends(get_db)):
    """Verify database connectivity before marking the instance ready for traffic."""
    try:
        await db.execute(text("SELECT 1"))
        return {"status": "ready", "database": "connected"}
    except Exception:
        logger.exception("Readiness check failed: database unreachable")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        )

