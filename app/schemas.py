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
    initial_stops: list[str] = Field(default_factory=list, max_length=30)


class TripUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=140)
    origin: Optional[str] = Field(default=None, min_length=1, max_length=140)
    destination: Optional[str] = Field(default=None, min_length=1, max_length=140)
    start_date: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_date: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    base_currency: Optional[str] = Field(default=None, min_length=3, max_length=8)
    expected_version: Optional[int] = Field(default=None, ge=1)


class JoinTripRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    joined_at: Optional[str] = Field(default=None, max_length=32)


class MemberUpdateRequest(BaseModel):
    role: Optional[str] = Field(default=None, max_length=16)  # admin | member
    is_active: Optional[bool] = None
    joined_at: Optional[str] = Field(default=None, max_length=32)
    left_at: Optional[str] = Field(default=None, max_length=32)
    clear_left_at: bool = False
    expected_version: Optional[int] = Field(default=None, ge=1)


class StopCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=140)
    insert_at: Optional[int] = Field(default=None, ge=0, le=100)
    arrival_at: Optional[str] = Field(default=None, max_length=32)
    departure_at: Optional[str] = Field(default=None, max_length=32)
    duration_minutes: Optional[int] = Field(default=None, ge=0, le=525600)
    notes: str = Field(default="", max_length=1000)
    latitude: Optional[float] = Field(default=None, ge=-90.0, le=90.0)
    longitude: Optional[float] = Field(default=None, ge=-180.0, le=180.0)
    travel_mode_from_prev: str = Field(default="car", max_length=24)
    travel_mode_to_next: Optional[str] = Field(default=None, max_length=24)
    expected_version: Optional[int] = Field(default=None, ge=1)


class StopUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=140)
    arrival_at: Optional[str] = Field(default=None, max_length=32)
    departure_at: Optional[str] = Field(default=None, max_length=32)
    duration_minutes: Optional[int] = Field(default=None, ge=0, le=525600)
    notes: Optional[str] = Field(default=None, max_length=1000)
    latitude: Optional[float] = Field(default=None, ge=-90.0, le=90.0)
    longitude: Optional[float] = Field(default=None, ge=-180.0, le=180.0)
    expected_version: Optional[int] = Field(default=None, ge=1)


class StopReorderRequest(BaseModel):
    stop_ids: list[int] = Field(..., min_length=1, max_length=50)
    expected_version: Optional[int] = Field(default=None, ge=1)


class LegUpdate(BaseModel):
    travel_mode: str = Field(..., max_length=24)
    estimated_minutes: Optional[int] = Field(default=None, ge=0, le=525600)
    notes: Optional[str] = Field(default=None, max_length=240)
    expected_version: Optional[int] = Field(default=None, ge=1)


class ShareInput(BaseModel):
    member_id: int = Field(..., gt=0)
    amount: Optional[float] = Field(default=None, ge=0, le=10_000_000)
    share_value: Optional[float] = Field(default=None, ge=0, le=100_000)


class ExpenseCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=160)
    amount: float = Field(..., gt=0, le=10_000_000)
    currency: Optional[str] = Field(default=None, min_length=3, max_length=8)
    exchange_rate: Optional[float] = Field(default=1.0, gt=0, le=100_000)
    category: str = Field(default="other", max_length=32)
    expense_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2})?)?$")
    has_explicit_time: bool = False
    paid_by_id: int = Field(..., gt=0)
    split_type: str = Field(default="equal", max_length=16)
    participants: list[ShareInput] = Field(default_factory=list, max_length=100)
    is_fixed_cost: bool = False
    stop_id: Optional[int] = Field(default=None, gt=0)
    notes: str = Field(default="", max_length=1000)
    allow_admin_override: bool = False
    expected_version: Optional[int] = Field(default=None, ge=1)


class ExpenseUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=160)
    amount: Optional[float] = Field(default=None, gt=0, le=10_000_000)
    currency: Optional[str] = Field(default=None, min_length=3, max_length=8)
    exchange_rate: Optional[float] = Field(default=None, gt=0, le=100_000)
    category: Optional[str] = Field(default=None, max_length=32)
    expense_date: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2})?)?$")
    has_explicit_time: Optional[bool] = None
    paid_by_id: Optional[int] = Field(default=None, gt=0)
    split_type: Optional[str] = Field(default=None, max_length=16)
    participants: Optional[list[ShareInput]] = Field(default=None, max_length=100)
    is_fixed_cost: Optional[bool] = None
    stop_id: Optional[int] = None
    notes: Optional[str] = Field(default=None, max_length=1000)
    allow_admin_override: bool = False
    expected_version: Optional[int] = Field(default=None, ge=1)


class SettlementMarkPaid(BaseModel):
    from_member_id: int = Field(..., gt=0)
    to_member_id: int = Field(..., gt=0)
    amount_minor: int = Field(..., gt=0)
    is_paid: bool = True
