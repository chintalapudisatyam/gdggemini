"""Pydantic request and response schemas for TripSplit API."""

from __future__ import annotations

from typing import Optional
from pydantic import BaseModel, Field


class TripCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=140)
    origin: str = Field(..., min_length=1, max_length=140)
    destination: str = Field(..., min_length=1, max_length=140)
    start_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    base_currency: str = Field(default="INR", min_length=3, max_length=8)
    creator_name: str = Field(..., min_length=1, max_length=80)
    initial_stops: list[str] = Field(default_factory=list)


class TripUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=140)
    origin: Optional[str] = Field(default=None, min_length=1, max_length=140)
    destination: Optional[str] = Field(default=None, min_length=1, max_length=140)
    start_date: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_date: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    base_currency: Optional[str] = Field(default=None, min_length=3, max_length=8)
    expected_version: Optional[int] = None


class JoinTripRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    joined_at: Optional[str] = None  # ISO datetime or YYYY-MM-DD; defaults to server UTC/local now
    role: str = Field(default="member")  # Usually member; admin can invite/promote


class MemberUpdateRequest(BaseModel):
    role: Optional[str] = None  # admin | member
    is_active: Optional[bool] = None
    joined_at: Optional[str] = None
    left_at: Optional[str] = None
    clear_left_at: bool = False
    expected_version: Optional[int] = None


class StopCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=140)
    insert_at: Optional[int] = None  # Index to insert at; None appends before destination or at end
    arrival_at: Optional[str] = None
    departure_at: Optional[str] = None
    duration_minutes: Optional[int] = Field(default=None, ge=0)
    notes: str = ""
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    travel_mode_from_prev: str = "car"
    travel_mode_to_next: Optional[str] = None
    expected_version: Optional[int] = None


class StopUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=140)
    arrival_at: Optional[str] = None
    departure_at: Optional[str] = None
    duration_minutes: Optional[int] = Field(default=None, ge=0)
    notes: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    expected_version: Optional[int] = None


class StopReorderRequest(BaseModel):
    stop_ids: list[int] = Field(..., min_length=1)
    expected_version: Optional[int] = None


class LegUpdate(BaseModel):
    travel_mode: str
    estimated_minutes: Optional[int] = Field(default=None, ge=0)
    notes: Optional[str] = None
    expected_version: Optional[int] = None


class ShareInput(BaseModel):
    member_id: int
    amount: Optional[float] = None       # For exact split (major units)
    share_value: Optional[float] = None  # For percentage or shares split


class ExpenseCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=160)
    amount: float = Field(..., gt=0)
    currency: Optional[str] = None       # Optional foreign currency
    exchange_rate: Optional[float] = Field(default=1.0, gt=0)
    category: str = Field(default="other")
    expense_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2})?)?$")
    has_explicit_time: bool = False
    paid_by_id: int
    split_type: str = Field(default="equal")
    participants: list[ShareInput] = Field(default_factory=list)
    is_fixed_cost: bool = False
    stop_id: Optional[int] = None
    notes: str = ""
    allow_admin_override: bool = False
    expected_version: Optional[int] = None


class ExpenseUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=160)
    amount: Optional[float] = Field(default=None, gt=0)
    currency: Optional[str] = None
    exchange_rate: Optional[float] = Field(default=None, gt=0)
    category: Optional[str] = None
    expense_date: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2})?)?$")
    has_explicit_time: Optional[bool] = None
    paid_by_id: Optional[int] = None
    split_type: Optional[str] = None
    participants: Optional[list[ShareInput]] = None
    is_fixed_cost: Optional[bool] = None
    stop_id: Optional[int] = None
    notes: Optional[str] = None
    allow_admin_override: bool = False
    expected_version: Optional[int] = None


class SettlementMarkPaid(BaseModel):
    from_member_id: int
    to_member_id: int
    amount_minor: int
    is_paid: bool = True
