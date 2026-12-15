from sqlalchemy import CheckConstraint, Column, DateTime, Float, ForeignKey, Index, Integer, Numeric, String, Boolean, Text, UniqueConstraint, text
from sqlalchemy.orm import relationship
from datetime import datetime
from app.db.session import Base

class User(Base):
    __tablename__ = "users"
    
    id = Column(Integer, primary_key=True, index=True)
    firebase_uid = Column(String, unique=True, index=True)
    email = Column(String, unique=True, index=True)
    full_name = Column(String)
    role = Column(String, default="user") # 'user', 'owner', 'admin'
    phone = Column(String, nullable=True)
    hashed_password = Column(String, nullable=True)
    is_verified = Column(Boolean, default=False)
    owner_status = Column(String, default="pending") # 'pending', 'approved', 'rejected', 'suspended'
    rejection_reason = Column(String, nullable=True)
    business_name = Column(String, nullable=True)
    city = Column(String, nullable=True)
    token_version = Column(Integer, default=1, nullable=False, server_default=text("1"))
    created_at = Column(DateTime, default=datetime.utcnow)

class Turf(Base):
    __tablename__ = "turfs"
    
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, index=True)
    location = Column(String)
    price_per_hour = Column(Numeric(12, 2))
    currency = Column(String(3), default="INR", nullable=False, server_default=text("'INR'"))
    image_url = Column(String, nullable=True)
    description = Column(String, nullable=True)
    sport_types = Column(String, default="Football,Cricket") # Comma-separated list
    amenities = Column(String, default="Parking,UPI,Water") # Comma-separated list
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    pitch_info = Column(String, default="1 Nets")
    equipment_provided = Column(String, nullable=True)
    turf_type = Column(String, default="Artificial")
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    status = Column(String, default="pending") # 'pending', 'approved', 'rejected'
    rejection_reason = Column(String, nullable=True)
    document_url = Column(String, nullable=True)
    contact_phone = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    
    owner = relationship("User")
    slots = relationship("Slot", back_populates="turf")

class Slot(Base):
    __tablename__ = "slots"
    
    id = Column(Integer, primary_key=True, index=True)
    turf_id = Column(Integer, ForeignKey("turfs.id"))
    start_time = Column(DateTime)
    end_time = Column(DateTime)
    is_booked = Column(Boolean, default=False)
    is_blocked = Column(Boolean, default=False, nullable=False, server_default=text("false"))
    capacity = Column(Integer, default=1) # 1 for private, >1 for joinable slots
    current_bookings = Column(Integer, default=0)
    locked_until = Column(DateTime, nullable=True)
    locked_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    
    turf = relationship("Turf", back_populates="slots")
    bookings = relationship("Booking", back_populates="slot")

class Booking(Base):
    __tablename__ = "bookings"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    turf_id = Column(Integer, ForeignKey("turfs.id"))
    slot_id = Column(Integer, ForeignKey("slots.id"))
    booking_date = Column(DateTime, default=datetime.utcnow)
    start_time = Column(DateTime, nullable=True, index=True)
    end_time = Column(DateTime, nullable=True, index=True)
    total_price = Column(Numeric(12, 2))
    currency = Column(String(3), default="INR", nullable=False, server_default=text("'INR'"))
    base_amount = Column(Numeric(12, 2), nullable=True)
    discount_amount = Column(Numeric(12, 2), default=0, nullable=False, server_default=text("0"))
    tax_amount = Column(Numeric(12, 2), default=0, nullable=False, server_default=text("0"))
    gateway_fee_amount = Column(Numeric(12, 2), default=0, nullable=False, server_default=text("0"))
    commission_rate = Column(Numeric(5, 2), nullable=True)
    commission_amount = Column(Numeric(12, 2), default=0, nullable=False, server_default=text("0"))
    owner_share_amount = Column(Numeric(12, 2), default=0, nullable=False, server_default=text("0"))
    offer_id = Column(Integer, ForeignKey("offers.id"), nullable=True)
    coupon_code = Column(String(64), nullable=True)
    payment_status = Column(String(32), default="pending", nullable=False, server_default=text("'pending'"))
    payment_method = Column(String(32), nullable=True)
    refund_status = Column(String(32), default="none", nullable=False, server_default=text("'none'"))
    cancellation_reason = Column(String(255), nullable=True)
    cancelled_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    status = Column(String, default="confirmed")
    booking_type = Column(String, default="full") # 'full' (private) or 'join'
    duration_minutes = Column(Integer, default=60)
    player_count = Column(Integer, default=1)
    extras = Column(Text, nullable=True)
    pass_code = Column(String, nullable=True, index=True)
    checked_in_at = Column(DateTime, nullable=True)
    checked_in_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    
    user = relationship("User", foreign_keys=[user_id])
    turf = relationship("Turf")
    slot = relationship("Slot", back_populates="bookings")

class Favorite(Base):
    __tablename__ = "favorites"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    turf_id = Column(Integer, ForeignKey("turfs.id"))
    
    user = relationship("User")
    turf = relationship("Turf")

class Review(Base):
    __tablename__ = "reviews"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    turf_id = Column(Integer, ForeignKey("turfs.id"))
    rating = Column(Integer) # 1-5
    comment = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    
    user = relationship("User")
    turf = relationship("Turf")

class Offer(Base):
    __tablename__ = "offers"
    
    id = Column(Integer, primary_key=True, index=True)
    turf_id = Column(Integer, ForeignKey("turfs.id"), nullable=True) # Null if global offer
    code = Column(String(64), unique=True, index=True, nullable=True)
    title = Column(String)
    description = Column(String)
    discount_value = Column(Numeric(12, 2))
    discount_type = Column(String, default="flat") # 'flat' or 'percentage'
    min_booking_amount = Column(Numeric(12, 2), default=0.0)
    max_discount_amount = Column(Numeric(12, 2), nullable=True)
    valid_from = Column(DateTime, nullable=True)
    valid_until = Column(DateTime, nullable=True)
    usage_limit = Column(Integer, nullable=True)
    used_count = Column(Integer, default=0, nullable=False, server_default=text("0"))
    per_user_limit = Column(Integer, default=1, nullable=False, server_default=text("1"))
    is_active = Column(Boolean, default=True, nullable=False, server_default=text("true"))
    
    turf = relationship("Turf")

class FCMToken(Base):
    __tablename__ = "fcm_tokens"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    token = Column(String, unique=True, index=True)
    
    user = relationship("User")

class Match(Base):
    __tablename__ = "matches"
    
    id = Column(Integer, primary_key=True, index=True)
    creator_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    turf_id = Column(Integer, ForeignKey("turfs.id"), nullable=True)
    title = Column(String, nullable=True)
    sport_type = Column(String, default="Football") # 'Football', 'Cricket', 'Badminton', 'Basketball', 'Tennis'
    format = Column(String, default="5v5")
    venue_name = Column(String, default="Play Arena")
    location = Column(String, default="Koramangala, Bengaluru")
    match_date = Column(String, nullable=True)
    match_time = Column(String, nullable=True)
    duration_minutes = Column(Integer, default=60)
    team_a_name = Column(String, default="Team Alpha")
    team_b_name = Column(String, default="Team Beta")
    team_a_score = Column(Integer, default=0)
    team_b_score = Column(Integer, default=0)
    team_a_color = Column(String, default="Neon Green")
    team_b_color = Column(String, default="Royal Blue")
    status = Column(String, default="scheduled") # 'scheduled', 'live', 'completed', 'cancelled'
    max_players = Column(Integer, default=10)
    current_players_count = Column(Integer, default=1)
    price_per_player = Column(Float, default=0.0)
    skill_level = Column(String, default="Intermediate")
    scoreboard_state_json = Column(Text, nullable=True)
    timeline_events_json = Column(Text, nullable=True)
    mvp_player_name = Column(String, nullable=True)
    mvp_notes = Column(String, nullable=True)
    start_time = Column(DateTime, default=datetime.utcnow)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    turf = relationship("Turf")
    creator = relationship("User", foreign_keys=[creator_id])
    participants = relationship("MatchParticipant", back_populates="match", cascade="all, delete-orphan", lazy="selectin")

class MatchParticipant(Base):
    __tablename__ = "match_participants"
    
    id = Column(Integer, primary_key=True, index=True)
    match_id = Column(Integer, ForeignKey("matches.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    team = Column(String, default="A") # 'A' or 'B'
    player_name = Column(String, nullable=False)
    player_role = Column(String, nullable=True)
    jersey_number = Column(String, nullable=True)
    joined_at = Column(DateTime, default=datetime.utcnow)
    
    match = relationship("Match", back_populates="participants")
    user = relationship("User")

class Tournament(Base):
    __tablename__ = "tournaments"
    
    id = Column(Integer, primary_key=True, index=True)
    title = Column(String, index=True)
    description = Column(String, nullable=True)
    sport = Column(String, default="Football") # 'Football', 'Cricket', 'Badminton', 'Basketball', 'Tennis', 'Volleyball'
    format = Column(String, default="5v5 Knockout")
    level = Column(String, default="Open Category")
    venue = Column(String, default="Play Arena")
    area = Column(String, default="Koramangala")
    city = Column(String, default="Bangalore")
    banner_image = Column(String, nullable=True)
    prize_pool = Column(Numeric(12, 2), default=100000.0)
    entry_fee = Column(Numeric(12, 2), default=0.0)
    currency = Column(String(3), default="INR", nullable=False, server_default=text("'INR'"))
    total_teams = Column(Integer, default=16)
    registered_teams_count = Column(Integer, default=0)
    start_date = Column(DateTime, default=datetime.utcnow)
    end_date = Column(DateTime, nullable=True)
    registration_deadline = Column(DateTime, nullable=True)
    rules = Column(String, nullable=True)
    status = Column(String, default="Open Entry") # 'Draft', 'Open Entry', 'Upcoming', 'Ongoing (Live)', 'Completed', 'Cancelled'
    creator_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=True)
    contact_phone = Column(String, nullable=True)
    organizer_name = Column(String, nullable=True)
    fixtures_generated = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    creator = relationship("User", foreign_keys=[creator_id])
    registrations = relationship("TournamentRegistration", back_populates="tournament", cascade="all, delete-orphan")
    matches = relationship("TournamentMatch", back_populates="tournament", cascade="all, delete-orphan")

class TournamentRegistration(Base):
    __tablename__ = "tournament_registrations"

    id = Column(Integer, primary_key=True, index=True)
    tournament_id = Column(Integer, ForeignKey("tournaments.id"), index=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True)
    team_name = Column(String, index=True)
    team_tag = Column(String, nullable=True)
    captain_name = Column(String)
    contact_phone = Column(String)
    contact_email = Column(String, nullable=True)
    emergency_contact = Column(String, nullable=True)
    jersey_color = Column(String, default="Neon Green")
    skill_level = Column(String, default="Intermediate / Club")
    players_json = Column(String, nullable=True) # JSON array of player dicts
    players_count = Column(Integer, default=1)
    special_requests = Column(String, nullable=True)
    status = Column(String, default="Approved") # 'Pending', 'Approved', 'Rejected', 'Cancelled'
    payment_status = Column(String(32), default="not_required", nullable=False, server_default=text("'not_required'"))
    paid_amount = Column(Numeric(12, 2), default=0, nullable=False, server_default=text("0"))
    created_at = Column(DateTime, default=datetime.utcnow)

    tournament = relationship("Tournament", back_populates="registrations")
    user = relationship("User", foreign_keys=[user_id])

class TournamentMatch(Base):
    __tablename__ = "tournament_matches"

    id = Column(Integer, primary_key=True, index=True)
    tournament_id = Column(Integer, ForeignKey("tournaments.id"), index=True)
    match_number = Column(Integer)
    round = Column(Integer, default=1)
    stage = Column(String) # e.g. "Quarter Final 1", "Semi Final 1", "Grand Final"
    stage_group = Column(String) # "Quarter Finals", "Semi Finals", "Final"
    team_a_registration_id = Column(Integer, ForeignKey("tournament_registrations.id"), nullable=True)
    team_b_registration_id = Column(Integer, ForeignKey("tournament_registrations.id"), nullable=True)
    team_a_name = Column(String)
    team_b_name = Column(String)
    team_a_score = Column(Integer, default=0)
    team_b_score = Column(Integer, default=0)
    winner_name = Column(String, nullable=True)
    status = Column(String, default="scheduled") # 'scheduled', 'live', 'completed', 'cancelled'
    venue_pitch = Column(String, nullable=True)
    scheduled_time = Column(String, nullable=True)
    notes = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    tournament = relationship("Tournament", back_populates="matches")
    team_a_registration = relationship("TournamentRegistration", foreign_keys=[team_a_registration_id])
    team_b_registration = relationship("TournamentRegistration", foreign_keys=[team_b_registration_id])

class Team(Base):
    __tablename__ = "teams"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, index=True)
    captain_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    matches_played = Column(Integer, default=12)
    wins = Column(Integer, default=9)
    goals_scored = Column(Integer, default=32)
    rank = Column(Integer, default=2)

    members = relationship(
        "TeamMember",
        back_populates="team",
        cascade="all, delete-orphan",
        order_by="TeamMember.id",
    )


class TeamMember(Base):
    __tablename__ = "team_members"
    __table_args__ = (
        UniqueConstraint("team_id", "user_id", name="uq_team_member_team_user"),
        Index(
            "uq_team_member_guest_name",
            "team_id",
            text("LOWER(member_name)"),
            unique=True,
            sqlite_where=text("user_id IS NULL"),
            postgresql_where=text("user_id IS NULL"),
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    team_id = Column(Integer, ForeignKey("teams.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    member_name = Column(String, nullable=False)
    role = Column(String, nullable=False, default="Player")
    status = Column(String, nullable=False, default="invited")
    invited_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    team = relationship("Team", back_populates="members")
    user = relationship("User", foreign_keys=[user_id])

class CommunityPost(Base):
    __tablename__ = "community_posts"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    content = Column(String)
    image_url = Column(String, nullable=True)
    likes_count = Column(Integer, default=0)
    comments_count = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)
    
    user = relationship("User")

class RentalItem(Base):
    __tablename__ = "rental_items"
    
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, index=True)
    price_per_day = Column(Float)
    category = Column(String, default="Football")
    image_url = Column(String, nullable=True)

class Coach(Base):
    __tablename__ = "coaches"
    
    id = Column(Integer, primary_key=True, index=True)
    full_name = Column(String, index=True)
    role = Column(String)
    rating = Column(Float, default=4.8)
    price_per_session = Column(Float)
    image_url = Column(String, nullable=True)

class ParkingReservation(Base):
    __tablename__ = "parking_reservations"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    turf_id = Column(Integer, ForeignKey("turfs.id"))
    vehicle_type = Column(String, default="Car") # 'Car', 'Bike', 'EV'
    price = Column(Float, default=50.0)
    status = Column(String, default="reserved")

class StockShare(Base):
    __tablename__ = "stock_shares"

    id = Column(Integer, primary_key=True, index=True)
    turf_id = Column(Integer, ForeignKey("turfs.id"))
    share_price = Column(Float, default=128.75)
    price_change_percentage = Column(Float, default=6.99)
    available_shares = Column(Integer, default=1000)

    turf = relationship("Turf")


class StockHolding(Base):
    __tablename__ = "stock_holdings"
    __table_args__ = (
        UniqueConstraint("user_id", "stock_id", name="uq_stock_holding_user_stock"),
        CheckConstraint("shares_owned >= 0", name="ck_stock_holding_non_negative"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    stock_id = Column(Integer, ForeignKey("stock_shares.id", ondelete="CASCADE"), nullable=False, index=True)
    shares_owned = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    user = relationship("User")
    stock = relationship("StockShare")

class OTPCode(Base):
    __tablename__ = "otp_codes"
    
    id = Column(Integer, primary_key=True, index=True)
    identifier = Column(String, index=True) # phone or email
    code = Column(String, index=True) # keyed HMAC-SHA256 digest
    purpose = Column(String, default="login", nullable=True) # 'login' or 'password_reset'
    attempts = Column(Integer, default=0)
    locked_until = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime)
    is_used = Column(Boolean, default=False)

class Wallet(Base):
    __tablename__ = "wallets"
    __table_args__ = (
        CheckConstraint("balance >= 0", name="ck_wallet_non_negative_balance"),
    )
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), unique=True)
    balance = Column(Numeric(12, 2), default=0.0, nullable=False, server_default=text("0"))
    coins = Column(Integer, default=0, nullable=False, server_default=text("0"))
    currency = Column(String(3), default="INR", nullable=False, server_default=text("'INR'"))
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    user = relationship("User")

class WalletTransaction(Base):
    __tablename__ = "wallet_transactions"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_wallet_tx_positive_amount"),
    )
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True)
    title = Column(String)
    amount = Column(Numeric(12, 2), nullable=False)
    balance_after = Column(Numeric(12, 2), nullable=True)
    currency = Column(String(3), default="INR", nullable=False, server_default=text("'INR'"))
    transaction_type = Column(String, default="credit") # 'credit' or 'debit'
    status = Column(String(32), default="completed", nullable=False, server_default=text("'completed'"))
    reference_type = Column(String(32), nullable=True)
    reference_id = Column(String(128), nullable=True)
    idempotency_key = Column(String(128), unique=True, nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    
    user = relationship("User")

class Referral(Base):
    __tablename__ = "referrals"
    
    id = Column(Integer, primary_key=True, index=True)
    referrer_id = Column(Integer, ForeignKey("users.id"))
    referred_email = Column(String, nullable=True)
    reward_amount = Column(Float, default=100.0)
    status = Column(String, default="completed") # 'pending', 'completed'
    created_at = Column(DateTime, default=datetime.utcnow)
    
    referrer = relationship("User")

class AdminAuditLog(Base):
    __tablename__ = "admin_audit_logs"
    
    id = Column(Integer, primary_key=True, index=True)
    admin_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    action = Column(String, index=True) # 'APPROVE_TURF', 'REJECT_TURF', 'SUSPEND_OWNER', 'ACTIVATE_OWNER', etc.
    target_type = Column(String) # 'turf', 'owner', 'admin'
    target_id = Column(Integer, nullable=True)
    details = Column(String)
    created_at = Column(DateTime, default=datetime.utcnow)
    
    admin = relationship("User")

class DirectMessage(Base):
    __tablename__ = "direct_messages"

    id = Column(Integer, primary_key=True, index=True)
    room_id = Column(String, index=True)
    sender_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    recipient_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    sender_name = Column(String)
    message = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)

    sender = relationship("User", foreign_keys=[sender_id])
    recipient = relationship("User", foreign_keys=[recipient_id])


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint("amount >= 0", name="ck_payment_non_negative_amount"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    booking_id = Column(Integer, ForeignKey("bookings.id"), index=True, nullable=True)
    tournament_registration_id = Column(Integer, ForeignKey("tournament_registrations.id"), index=True, nullable=True)
    purpose = Column(String(32), nullable=False) # 'booking', 'tournament', 'wallet_topup'
    provider = Column(String(32), nullable=False) # 'razorpay', 'wallet', 'mock_test'
    provider_order_id = Column(String(128), unique=True, index=True, nullable=True)
    provider_payment_id = Column(String(128), unique=True, index=True, nullable=True)
    provider_signature = Column(String(256), nullable=True)
    idempotency_key = Column(String(128), unique=True, index=True, nullable=False)
    currency = Column(String(3), default="INR", nullable=False, server_default=text("'INR'"))
    amount = Column(Numeric(12, 2), nullable=False)
    wallet_amount_used = Column(Numeric(12, 2), default=0, nullable=False, server_default=text("0"))
    gateway_amount = Column(Numeric(12, 2), default=0, nullable=False, server_default=text("0"))
    gateway_fee = Column(Numeric(12, 2), default=0, nullable=False, server_default=text("0"))
    gateway_tax = Column(Numeric(12, 2), default=0, nullable=False, server_default=text("0"))
    status = Column(String(32), default="created", nullable=False, index=True) # 'created', 'pending', 'authorized', 'captured', 'failed', 'refunded', 'partially_refunded'
    failure_reason = Column(String(255), nullable=True)
    metadata_json = Column(Text, nullable=True)
    paid_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    user = relationship("User")
    booking = relationship("Booking", foreign_keys=[booking_id])
    attempts = relationship("PaymentAttempt", back_populates="payment", cascade="all, delete-orphan")


class PaymentAttempt(Base):
    __tablename__ = "payment_attempts"

    id = Column(Integer, primary_key=True, index=True)
    payment_id = Column(Integer, ForeignKey("payments.id"), index=True, nullable=False)
    provider_order_id = Column(String(128), nullable=True)
    provider_payment_id = Column(String(128), nullable=True)
    attempt_number = Column(Integer, default=1, nullable=False)
    status = Column(String(32), nullable=False)
    error_code = Column(String(64), nullable=True)
    error_description = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    payment = relationship("Payment", back_populates="attempts")


class CommissionConfig(Base):
    __tablename__ = "commission_configs"
    __table_args__ = (
        CheckConstraint("commission_rate >= 0 AND commission_rate <= 100", name="ck_commission_rate_range"),
    )

    id = Column(Integer, primary_key=True, index=True)
    scope = Column(String(16), default="platform", nullable=False, index=True) # 'platform' or 'owner'
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    commission_rate = Column(Numeric(5, 2), nullable=False)
    gateway_fee_bearer = Column(String(16), default="platform", nullable=False, server_default=text("'platform'")) # 'platform', 'customer', 'split'
    tax_rate = Column(Numeric(5, 2), default=0, nullable=False, server_default=text("0"))
    effective_from = Column(DateTime, nullable=False, default=datetime.utcnow)
    effective_until = Column(DateTime, nullable=True)
    is_active = Column(Boolean, default=True, nullable=False, server_default=text("true"))
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    notes = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    owner = relationship("User", foreign_keys=[owner_id])
    creator = relationship("User", foreign_keys=[created_by])


class CommissionAgreement(Base):
    __tablename__ = "commission_agreements"

    id = Column(Integer, primary_key=True, index=True)
    owner_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    commission_config_id = Column(Integer, ForeignKey("commission_configs.id"), nullable=True)
    commission_rate = Column(Numeric(5, 2), nullable=False)
    version = Column(String(32), default="v1.0", nullable=False)
    terms_text = Column(Text, nullable=False)
    accepted = Column(Boolean, default=False, nullable=False, server_default=text("false"))
    accepted_at = Column(DateTime, nullable=True)
    ip_address = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    owner = relationship("User", foreign_keys=[owner_id])
    config = relationship("CommissionConfig")


class OwnerPayoutAccount(Base):
    __tablename__ = "owner_payout_accounts"

    id = Column(Integer, primary_key=True, index=True)
    owner_id = Column(Integer, ForeignKey("users.id"), unique=True, index=True, nullable=False)
    provider = Column(String(32), default="razorpay_route", nullable=False)
    provider_account_id = Column(String(128), unique=True, nullable=True, index=True)
    account_holder_name = Column(String(128), nullable=False)
    bank_name = Column(String(128), nullable=True)
    account_last4 = Column(String(4), nullable=True)
    ifsc_code = Column(String(16), nullable=True)
    upi_id = Column(String(128), nullable=True)
    business_type = Column(String(64), default="individual", nullable=True)
    verification_status = Column(String(32), default="not_configured", nullable=False, index=True) # 'not_configured', 'verification_pending', 'verified', 'restricted', 'rejected'
    payouts_enabled = Column(Boolean, default=False, nullable=False, server_default=text("false"))
    rejection_reason = Column(String(255), nullable=True)
    provider_status_payload = Column(Text, nullable=True)
    verified_at = Column(DateTime, nullable=True)
    verified_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    owner = relationship("User", foreign_keys=[owner_id])
    verifier = relationship("User", foreign_keys=[verified_by])


class Payout(Base):
    __tablename__ = "payouts"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_payout_positive_amount"),
    )

    id = Column(Integer, primary_key=True, index=True)
    owner_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    payout_account_id = Column(Integer, ForeignKey("owner_payout_accounts.id"), nullable=False)
    provider = Column(String(32), default="razorpay_route", nullable=False)
    provider_transfer_id = Column(String(128), unique=True, nullable=True, index=True)
    idempotency_key = Column(String(128), unique=True, nullable=False, index=True)
    currency = Column(String(3), default="INR", nullable=False, server_default=text("'INR'"))
    amount = Column(Numeric(12, 2), nullable=False)
    status = Column(String(32), default="pending", nullable=False, index=True) # 'pending', 'processing', 'completed', 'failed', 'reversed'
    failure_reason = Column(String(255), nullable=True)
    initiated_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    settled_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    owner = relationship("User", foreign_keys=[owner_id])
    payout_account = relationship("OwnerPayoutAccount")


class BookingAllocation(Base):
    __tablename__ = "booking_allocations"

    id = Column(Integer, primary_key=True, index=True)
    booking_id = Column(Integer, ForeignKey("bookings.id"), unique=True, index=True, nullable=False)
    payment_id = Column(Integer, ForeignKey("payments.id"), index=True, nullable=True)
    owner_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    turf_id = Column(Integer, ForeignKey("turfs.id"), index=True, nullable=False)
    currency = Column(String(3), default="INR", nullable=False, server_default=text("'INR'"))
    gross_amount = Column(Numeric(12, 2), nullable=False)
    discount_amount = Column(Numeric(12, 2), default=0, nullable=False, server_default=text("0"))
    tax_amount = Column(Numeric(12, 2), default=0, nullable=False, server_default=text("0"))
    gateway_fee_amount = Column(Numeric(12, 2), default=0, nullable=False, server_default=text("0"))
    commission_rate = Column(Numeric(5, 2), nullable=False)
    commission_amount = Column(Numeric(12, 2), nullable=False)
    owner_gross_share = Column(Numeric(12, 2), nullable=False)
    owner_fee_deduction = Column(Numeric(12, 2), default=0, nullable=False, server_default=text("0"))
    owner_refund_deduction = Column(Numeric(12, 2), default=0, nullable=False, server_default=text("0"))
    owner_net_earnings = Column(Numeric(12, 2), nullable=False)
    settlement_status = Column(String(32), default="pending", nullable=False, index=True) # 'pending', 'available', 'processing', 'settled', 'reversed', 'on_hold'
    payout_id = Column(Integer, ForeignKey("payouts.id"), nullable=True, index=True)
    settled_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    booking = relationship("Booking")
    payment = relationship("Payment")
    owner = relationship("User")
    turf = relationship("Turf")
    payout = relationship("Payout")


class Refund(Base):
    __tablename__ = "refunds"
    __table_args__ = (
        CheckConstraint("refund_amount >= 0", name="ck_refund_non_negative_amount"),
    )

    id = Column(Integer, primary_key=True, index=True)
    payment_id = Column(Integer, ForeignKey("payments.id"), index=True, nullable=False)
    booking_id = Column(Integer, ForeignKey("bookings.id"), index=True, nullable=True)
    tournament_registration_id = Column(Integer, ForeignKey("tournament_registrations.id"), index=True, nullable=True)
    requested_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    approved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    provider = Column(String(32), nullable=False) # 'razorpay', 'wallet', 'mock_test'
    provider_refund_id = Column(String(128), unique=True, nullable=True, index=True)
    idempotency_key = Column(String(128), unique=True, nullable=False, index=True)
    currency = Column(String(3), default="INR", nullable=False, server_default=text("'INR'"))
    original_amount = Column(Numeric(12, 2), nullable=False)
    refund_amount = Column(Numeric(12, 2), nullable=False)
    penalty_amount = Column(Numeric(12, 2), default=0, nullable=False, server_default=text("0"))
    refund_type = Column(String(16), nullable=False) # 'full', 'partial'
    refund_destination = Column(String(16), default="gateway", nullable=False) # 'gateway', 'wallet'
    status = Column(String(32), default="pending", nullable=False, index=True) # 'pending', 'processing', 'completed', 'failed'
    reason = Column(String(255), nullable=True)
    failure_reason = Column(String(255), nullable=True)
    processed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    payment = relationship("Payment")
    booking = relationship("Booking")


class TournamentPayment(Base):
    __tablename__ = "tournament_payments"

    id = Column(Integer, primary_key=True, index=True)
    tournament_id = Column(Integer, ForeignKey("tournaments.id"), index=True, nullable=False)
    registration_id = Column(Integer, ForeignKey("tournament_registrations.id"), unique=True, nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    payment_id = Column(Integer, ForeignKey("payments.id"), unique=True, nullable=False)
    currency = Column(String(3), default="INR", nullable=False, server_default=text("'INR'"))
    entry_fee_amount = Column(Numeric(12, 2), nullable=False)
    commission_rate = Column(Numeric(5, 2), default=0, nullable=False, server_default=text("0"))
    commission_amount = Column(Numeric(12, 2), default=0, nullable=False, server_default=text("0"))
    organizer_share_amount = Column(Numeric(12, 2), default=0, nullable=False, server_default=text("0"))
    status = Column(String(32), default="pending", nullable=False, index=True) # 'pending', 'paid', 'refunded', 'failed'
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    tournament = relationship("Tournament")
    registration = relationship("TournamentRegistration")
    payment = relationship("Payment")


class WebhookEvent(Base):
    __tablename__ = "webhook_events"
    __table_args__ = (
        UniqueConstraint("provider", "event_id", name="uq_webhook_provider_event"),
    )

    id = Column(Integer, primary_key=True, index=True)
    provider = Column(String(32), nullable=False, index=True)
    event_id = Column(String(128), nullable=False, index=True)
    event_type = Column(String(128), nullable=False, index=True)
    signature_valid = Column(Boolean, default=False, nullable=False, server_default=text("false"))
    payload_hash = Column(String(64), nullable=False)
    payload_json = Column(Text, nullable=False)
    processing_status = Column(String(32), default="received", nullable=False, index=True) # 'received', 'processed', 'ignored', 'failed'
    error_message = Column(Text, nullable=True)
    processed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class CouponRedemption(Base):
    __tablename__ = "coupon_redemptions"

    id = Column(Integer, primary_key=True, index=True)
    offer_id = Column(Integer, ForeignKey("offers.id"), index=True, nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    booking_id = Column(Integer, ForeignKey("bookings.id"), index=True, nullable=True)
    discount_amount = Column(Numeric(12, 2), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    offer = relationship("Offer")
    user = relationship("User")
    booking = relationship("Booking")



