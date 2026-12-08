"""SQLAlchemy ORM models for TripSplit."""

from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from app.database import Base


def utcnow() -> datetime:
    """Return current UTC datetime (naive for cross-DB SQLite/Postgres compatibility)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Trip(Base):
    __tablename__ = "trips"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(140), nullable=False)
    origin = Column(String(140), nullable=False)
    destination = Column(String(140), nullable=False)
    start_date = Column(String(10), nullable=False)  # YYYY-MM-DD
    end_date = Column(String(10), nullable=False)    # YYYY-MM-DD
    base_currency = Column(String(8), nullable=False, default="INR")
    join_code = Column(String(16), unique=True, index=True, nullable=False)
    status = Column(String(16), nullable=False, default="active")  # active | closed
    is_demo = Column(Boolean, nullable=False, default=False)
    version = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    closed_at = Column(DateTime, nullable=True)

    members = relationship("Member", back_populates="trip", cascade="all, delete-orphan", order_by="Member.id")
    stops = relationship("Stop", back_populates="trip", cascade="all, delete-orphan", order_by="Stop.position")
    legs = relationship("RouteLeg", back_populates="trip", cascade="all, delete-orphan")
    expenses = relationship("Expense", back_populates="trip", cascade="all, delete-orphan", order_by="Expense.expense_at")
    settlement_payments = relationship("SettlementPayment", back_populates="trip", cascade="all, delete-orphan")
    activities = relationship("ActivityLog", back_populates="trip", cascade="all, delete-orphan", order_by="ActivityLog.created_at.desc()")


class Member(Base):
    __tablename__ = "members"

    id = Column(Integer, primary_key=True, index=True)
    trip_id = Column(Integer, ForeignKey("trips.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(80), nullable=False)
    role = Column(String(16), nullable=False, default="member")  # admin | member
    avatar_color = Column(String(16), nullable=False, default="#4f46e5")
    joined_at = Column(DateTime, nullable=False, default=utcnow)
    left_at = Column(DateTime, nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    session_token = Column(String(64), nullable=True, index=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    trip = relationship("Trip", back_populates="members")


class Stop(Base):
    __tablename__ = "stops"

    id = Column(Integer, primary_key=True, index=True)
    trip_id = Column(Integer, ForeignKey("trips.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(140), nullable=False)
    stop_type = Column(String(16), nullable=False, default="stop")  # origin | stop | destination
    position = Column(Integer, nullable=False, default=0)
    arrival_at = Column(String(32), nullable=True)    # ISO datetime or YYYY-MM-DDTHH:MM
    departure_at = Column(String(32), nullable=True)  # ISO datetime or YYYY-MM-DDTHH:MM
    duration_minutes = Column(Integer, nullable=True)
    notes = Column(Text, nullable=True, default="")
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    version = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    trip = relationship("Trip", back_populates="stops")


class RouteLeg(Base):
    __tablename__ = "route_legs"
    __table_args__ = (
        UniqueConstraint("trip_id", "from_stop_id", "to_stop_id", name="uq_trip_leg"),
    )

    id = Column(Integer, primary_key=True, index=True)
    trip_id = Column(Integer, ForeignKey("trips.id", ondelete="CASCADE"), nullable=False, index=True)
    from_stop_id = Column(Integer, ForeignKey("stops.id", ondelete="CASCADE"), nullable=False)
    to_stop_id = Column(Integer, ForeignKey("stops.id", ondelete="CASCADE"), nullable=False)
    travel_mode = Column(String(24), nullable=False, default="car")  # car | bus | train | flight | bike | walking
    estimated_minutes = Column(Integer, nullable=True)
    notes = Column(String(240), nullable=True, default="")

    trip = relationship("Trip", back_populates="legs")


class Expense(Base):
    __tablename__ = "expenses"
    __table_args__ = (Index("ix_expenses_trip_date", "trip_id", "expense_at"),)

    id = Column(Integer, primary_key=True, index=True)
    trip_id = Column(Integer, ForeignKey("trips.id", ondelete="CASCADE"), nullable=False, index=True)
    title = Column(String(160), nullable=False)
    amount_minor = Column(Integer, nullable=False)  # Always exact integer minor units in base_currency
    original_amount_minor = Column(Integer, nullable=True)
    original_currency = Column(String(8), nullable=True)
    exchange_rate = Column(Float, nullable=True, default=1.0)
    category = Column(String(32), nullable=False, default="other")  # stay|food|transport|activities|shopping|other
    expense_at = Column(DateTime, nullable=False, default=utcnow)
    has_explicit_time = Column(Boolean, nullable=False, default=False)
    paid_by_id = Column(Integer, ForeignKey("members.id", ondelete="CASCADE"), nullable=False)
    split_type = Column(String(16), nullable=False, default="equal")  # equal | exact | percentage | shares
    is_fixed_cost = Column(Boolean, nullable=False, default=False)
    stop_id = Column(Integer, ForeignKey("stops.id", ondelete="SET NULL"), nullable=True)
    notes = Column(Text, nullable=True, default="")
    created_by_id = Column(Integer, ForeignKey("members.id", ondelete="SET NULL"), nullable=True)
    version = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    trip = relationship("Trip", back_populates="expenses")
    shares = relationship("ExpenseShare", back_populates="expense", cascade="all, delete-orphan")


class ExpenseShare(Base):
    __tablename__ = "expense_shares"
    __table_args__ = (
        UniqueConstraint("expense_id", "member_id", name="uq_expense_member"),
    )

    id = Column(Integer, primary_key=True, index=True)
    expense_id = Column(Integer, ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False, index=True)
    member_id = Column(Integer, ForeignKey("members.id", ondelete="CASCADE"), nullable=False)
    amount_minor = Column(Integer, nullable=False)
    share_value = Column(Float, nullable=True)  # Optional % or weight used to derive amount_minor
    is_admin_override = Column(Boolean, nullable=False, default=False)

    expense = relationship("Expense", back_populates="shares")


class SettlementPayment(Base):
    __tablename__ = "settlement_payments"

    id = Column(Integer, primary_key=True, index=True)
    trip_id = Column(Integer, ForeignKey("trips.id", ondelete="CASCADE"), nullable=False, index=True)
    from_member_id = Column(Integer, ForeignKey("members.id", ondelete="CASCADE"), nullable=False)
    to_member_id = Column(Integer, ForeignKey("members.id", ondelete="CASCADE"), nullable=False)
    amount_minor = Column(Integer, nullable=False)
    is_paid = Column(Boolean, nullable=False, default=False)
    paid_at = Column(DateTime, nullable=True)

    trip = relationship("Trip", back_populates="settlement_payments")


class ActivityLog(Base):
    __tablename__ = "activity_logs"
    __table_args__ = (Index("ix_activity_trip_id", "trip_id", "id"),)

    id = Column(Integer, primary_key=True, index=True)
    trip_id = Column(Integer, ForeignKey("trips.id", ondelete="CASCADE"), nullable=False, index=True)
    actor_name = Column(String(80), nullable=False)
    action = Column(String(48), nullable=False)
    summary = Column(String(300), nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    trip = relationship("Trip", back_populates="activities")
