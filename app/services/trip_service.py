"""Business logic and serialization helpers for trips, routes, and expenses."""

from __future__ import annotations

from datetime import datetime, timezone
import secrets
import string
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.attributes import set_committed_value

from app.models import (
    ActivityLog,
    Expense,
    Member,
    RouteLeg,
    Stop,
    Trip,
)
from app.settlement import (
    compute_split_shares,
    compute_trip_financials,
    format_minor,
    from_minor,
    is_member_eligible,
    to_minor,
)
from app.suggestions import estimate_travel_minutes

AVATAR_PALETTE = [
    "#4f46e5",
    "#059669",
    "#d97706",
    "#e11d48",
    "#0284c7",
    "#7c3aed",
    "#0d9488",
    "#db2777",
]


def generate_join_code() -> str:
    """Generate a high-entropy 12-character uppercase invite code."""
    alphabet = string.ascii_uppercase + "23456789"
    return "".join(secrets.choice(alphabet) for _ in range(12))


def parse_dt(value: Optional[str], default_time: str = "00:00:00") -> Optional[datetime]:
    """Parse an ISO date or datetime string into a naive UTC datetime."""
    if not value:
        return None
    val = value.strip()
    if len(val) == 10:
        val = f"{val}T{default_time}"
    try:
        dt = datetime.fromisoformat(val)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Enter a valid date and time.") from exc
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def compute_duration_minutes(arrival_at: Optional[str], departure_at: Optional[str]) -> Optional[int]:
    """Compute stay duration in minutes when both arrival and departure are valid."""
    if not arrival_at or not departure_at:
        return None
    try:
        arr = parse_dt(arrival_at)
        dep = parse_dt(departure_at)
        if arr and dep and dep >= arr:
            return int((dep - arr).total_seconds() // 60)
    except HTTPException:
        return None
    return None


def get_trip_or_404(db: Session, trip_id: int) -> Trip:
    """Load a trip with its related entities or raise HTTP 404."""
    trip = (
        db.query(Trip)
        .options(
            selectinload(Trip.members),
            selectinload(Trip.stops),
            selectinload(Trip.legs),
            selectinload(Trip.expenses).selectinload(Expense.shares),
            selectinload(Trip.settlement_payments),
            selectinload(Trip.activities),
        )
        .filter(Trip.id == trip_id)
        .first()
    )
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found.")
    return trip


def reserve_trip_version(db: Session, trip: Trip, expected_version: Optional[int] = None) -> None:
    """Optimistic concurrency guard: atomically bump trip.version or raise HTTP 409."""
    current_version = trip.version
    detail = "Another member updated this trip. Review the latest changes and try again."
    if expected_version is not None and current_version != expected_version:
        raise HTTPException(status_code=409, detail=detail)

    result = db.execute(
        update(Trip)
        .where(Trip.id == trip.id, Trip.version == current_version)
        .values(version=current_version + 1)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        raise HTTPException(status_code=409, detail=detail)
    set_committed_value(trip, "version", current_version + 1)


def log_activity(db: Session, trip_id: int, actor_name: str, action: str, summary: str) -> None:
    """Record an auditable activity entry for the trip."""
    db.add(
        ActivityLog(
            trip_id=trip_id,
            actor_name=actor_name,
            action=action,
            summary=summary[:300],
        )
    )


def sync_stop_types_and_legs(
    db: Session,
    trip: Trip,
    preferred_modes: Optional[dict[tuple[int, int], str]] = None,
) -> None:
    """Re-index positions, normalize origin/stop/destination types, and reconcile route legs."""
    stops = sorted(trip.stops, key=lambda s: (s.position, s.id))
    count = len(stops)
    for idx, stop in enumerate(stops):
        stop.position = idx
        if count == 1 or idx == 0:
            stop.stop_type = "origin"
        elif idx == count - 1:
            stop.stop_type = "destination"
        else:
            stop.stop_type = "stop"

    if count > 0:
        trip.origin = stops[0].name
        trip.destination = stops[-1].name

    existing_legs = {(leg.from_stop_id, leg.to_stop_id): leg for leg in trip.legs}
    needed_pairs = set()
    for idx in range(count - 1):
        s1, s2 = stops[idx], stops[idx + 1]
        pair = (s1.id, s2.id)
        needed_pairs.add(pair)
        if pair not in existing_legs:
            mode = preferred_modes.get(pair, "car") if preferred_modes else "car"
            est = estimate_travel_minutes(s1.latitude, s1.longitude, s2.latitude, s2.longitude, mode)
            leg = RouteLeg(
                trip_id=trip.id,
                from_stop_id=s1.id,
                to_stop_id=s2.id,
                travel_mode=mode,
                estimated_minutes=est,
            )
            db.add(leg)
            trip.legs.append(leg)

    for pair, leg in list(existing_legs.items()):
        if pair not in needed_pairs:
            trip.legs.remove(leg)
            db.delete(leg)


def serialize_trip(trip: Trip) -> dict:
    """Serialize a Trip ORM aggregate into the API response dictionary."""
    stops_sorted = sorted(trip.stops, key=lambda s: (s.position, s.id))
    legs_map = {(leg.from_stop_id, leg.to_stop_id): leg for leg in trip.legs}
    ordered_legs = []
    for idx in range(len(stops_sorted) - 1):
        s1, s2 = stops_sorted[idx], stops_sorted[idx + 1]
        leg = legs_map.get((s1.id, s2.id))
        if leg:
            ordered_legs.append({
                "id": leg.id,
                "from_stop_id": leg.from_stop_id,
                "from_stop_name": s1.name,
                "to_stop_id": leg.to_stop_id,
                "to_stop_name": s2.name,
                "travel_mode": leg.travel_mode,
                "estimated_minutes": leg.estimated_minutes,
                "notes": leg.notes or "",
            })

    members_by_id = {m.id: m for m in trip.members}
    stops_by_id = {s.id: s for s in stops_sorted}

    expenses_out = []
    for exp in sorted(trip.expenses, key=lambda e: (e.expense_at, e.id), reverse=True):
        payer = members_by_id.get(exp.paid_by_id)
        stop = stops_by_id.get(exp.stop_id) if exp.stop_id else None
        shares_out = []
        for sh in sorted(exp.shares, key=lambda s: s.member_id):
            mem = members_by_id.get(sh.member_id)
            shares_out.append({
                "member_id": sh.member_id,
                "member_name": mem.name if mem else "Unknown",
                "amount_minor": sh.amount_minor,
                "amount": from_minor(sh.amount_minor, trip.base_currency),
                "share_value": sh.share_value,
                "is_admin_override": sh.is_admin_override,
            })
        expenses_out.append({
            "id": exp.id,
            "title": exp.title,
            "amount_minor": exp.amount_minor,
            "amount": from_minor(exp.amount_minor, trip.base_currency),
            "formatted_amount": format_minor(exp.amount_minor, trip.base_currency),
            "original_amount_minor": exp.original_amount_minor,
            "original_currency": exp.original_currency or trip.base_currency,
            "exchange_rate": exp.exchange_rate or 1.0,
            "category": exp.category,
            "expense_at": exp.expense_at.isoformat(),
            "expense_date": exp.expense_at.date().isoformat(),
            "has_explicit_time": exp.has_explicit_time,
            "paid_by_id": exp.paid_by_id,
            "paid_by_name": payer.name if payer else "Unknown",
            "split_type": exp.split_type,
            "is_fixed_cost": exp.is_fixed_cost,
            "stop_id": exp.stop_id,
            "stop_name": stop.name if stop else None,
            "notes": exp.notes or "",
            "version": exp.version,
            "shares": shares_out,
        })

    financials = compute_trip_financials(trip.members, trip.expenses, trip.base_currency)

    paid_lookup = {
        (sp.from_member_id, sp.to_member_id, sp.amount_minor): sp.is_paid
        for sp in trip.settlement_payments
    }
    for s_item in financials["settlements"]:
        key = (s_item["from_member_id"], s_item["to_member_id"], s_item["amount_minor"])
        s_item["is_paid"] = paid_lookup.get(key, False)

    return {
        "id": trip.id,
        "name": trip.name,
        "origin": trip.origin,
        "destination": trip.destination,
        "start_date": trip.start_date,
        "end_date": trip.end_date,
        "base_currency": trip.base_currency,
        "join_code": trip.join_code,
        "status": trip.status,
        "is_demo": trip.is_demo,
        "version": trip.version,
        "created_at": trip.created_at.isoformat(),
        "closed_at": trip.closed_at.isoformat() if trip.closed_at else None,
        "members": [
            {
                "id": m.id,
                "name": m.name,
                "role": m.role,
                "avatar_color": m.avatar_color,
                "joined_at": m.joined_at.isoformat(),
                "left_at": m.left_at.isoformat() if m.left_at else None,
                "is_active": m.is_active,
            }
            for m in sorted(trip.members, key=lambda x: x.id)
        ],
        "stops": [
            {
                "id": s.id,
                "name": s.name,
                "stop_type": s.stop_type,
                "position": s.position,
                "arrival_at": s.arrival_at,
                "departure_at": s.departure_at,
                "duration_minutes": s.duration_minutes,
                "notes": s.notes or "",
                "latitude": s.latitude,
                "longitude": s.longitude,
                "version": s.version,
            }
            for s in stops_sorted
        ],
        "legs": ordered_legs,
        "expenses": expenses_out,
        "financials": financials,
        "activities": [
            {
                "id": a.id,
                "actor_name": a.actor_name,
                "action": a.action,
                "summary": a.summary,
                "created_at": a.created_at.isoformat(),
            }
            for a in sorted(trip.activities, key=lambda x: x.id, reverse=True)[:40]
        ],
    }


def validate_and_build_shares(
    trip: Trip,
    actor: Optional[Member],
    amount_minor: int,
    split_type: str,
    participants: list,
    expense_at: datetime,
    has_explicit_time: bool,
    allow_admin_override: bool,
) -> list[tuple[int, int, Optional[float], bool]]:
    """Validate participant eligibility & admin overrides and compute exact minor-unit shares."""
    members_by_id = {m.id: m for m in trip.members}

    if amount_minor <= 0:
        raise HTTPException(status_code=400, detail="Amount is below one minor unit in the trip currency.")
    if not participants:
        if split_type != "equal":
            raise HTTPException(status_code=400, detail="Select participants and enter their split amounts or weights.")
        eligible_ids = [
            m.id
            for m in trip.members
            if is_member_eligible(m.joined_at, m.left_at, expense_at, has_explicit_time)[0]
        ]
        if not eligible_ids:
            raise HTTPException(
                status_code=400,
                detail="No members were active on that expense date. Select participants explicitly or adjust dates.",
            )
        shares_map = compute_split_shares(amount_minor, "equal", eligible_ids)
        return [(mid, amt, None, False) for mid, amt in shares_map.items()]

    participant_ids = []
    exact_map: dict[int, int] = {}
    share_val_map: dict[int, float] = {}
    override_flags: dict[int, bool] = {}

    for p in participants:
        mem = members_by_id.get(p.member_id)
        if not mem:
            raise HTTPException(status_code=400, detail=f"Member {p.member_id} does not belong to this trip.")
        eligible, reason = is_member_eligible(mem.joined_at, mem.left_at, expense_at, has_explicit_time)
        is_override = False
        if not eligible:
            if not allow_admin_override:
                raise HTTPException(
                    status_code=400,
                    detail=f"{mem.name} cannot be included automatically ({reason}). Admin override is required.",
                )
            if not actor or actor.role != "admin":
                raise HTTPException(
                    status_code=403,
                    detail=f"Only Trip Admin can override late-joiner/early-leaver rules to include {mem.name}.",
                )
            is_override = True

        participant_ids.append(p.member_id)
        override_flags[p.member_id] = is_override
        if p.amount is not None:
            exact_map[p.member_id] = to_minor(p.amount, trip.base_currency)
        if p.share_value is not None:
            share_val_map[p.member_id] = p.share_value

    try:
        shares_map = compute_split_shares(
            total_minor=amount_minor,
            split_type=split_type,
            participant_ids=participant_ids,
            exact_amounts_minor=exact_map if split_type == "exact" else None,
            share_values=share_val_map if split_type in ("percentage", "shares") else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return [
        (mid, amt, share_val_map.get(mid), override_flags.get(mid, False))
        for mid, amt in shares_map.items()
    ]
