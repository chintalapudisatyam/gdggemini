"""FastAPI application for TripSplit — Collaborative Group Trip Planner & Settlement."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import csv
from datetime import datetime, timezone
import io
from pathlib import Path
import secrets
import string
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import update
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.attributes import set_committed_value

from app.database import Base, engine, get_db, session_scope
from app.models import (
    ActivityLog,
    Expense,
    ExpenseShare,
    Member,
    RouteLeg,
    SettlementPayment,
    Stop,
    Trip,
    utcnow,
)
from app.realtime import realtime_hub
from app.schemas import (
    ExpenseCreate,
    ExpenseUpdate,
    JoinTripRequest,
    LegUpdate,
    MemberUpdateRequest,
    SettlementMarkPaid,
    StopCreate,
    StopReorderRequest,
    StopUpdate,
    TripCreate,
    TripUpdate,
)
from app.seed import DEMO_JOIN_CODE, seed_demo_trip
from app.settlement import (
    CURRENCY_META,
    VALID_CATEGORIES,
    VALID_SPLIT_TYPES,
    VALID_TRAVEL_MODES,
    compute_split_shares,
    compute_trip_financials,
    format_minor,
    from_minor,
    is_member_eligible,
    to_minor,
)
from app.suggestions import estimate_travel_minutes, get_stop_suggestions, lookup_city_coords

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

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


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(bind=engine)
    with session_scope() as db:
        seed_demo_trip(db, force_reset=False)
    yield


app = FastAPI(title="TripSplit API", version="1.0.0", lifespan=lifespan)

SESSION_COOKIE_PREFIX = "tripsplit_member_"


@app.middleware("http")
async def protect_private_responses(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/trips"):
        response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _generate_join_code() -> str:
    alphabet = string.ascii_uppercase + "23456789"
    return "".join(secrets.choice(alphabet) for _ in range(12))


def _parse_dt(value: Optional[str], default_time: str = "00:00:00") -> Optional[datetime]:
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


def _compute_duration_minutes(arrival_at: Optional[str], departure_at: Optional[str]) -> Optional[int]:
    if not arrival_at or not departure_at:
        return None
    try:
        a = _parse_dt(arrival_at)
        d = _parse_dt(departure_at)
        if a and d and d >= a:
            return int((d - a).total_seconds() // 60)
    except HTTPException:
        return None
    return None


def _get_trip_or_404(db: Session, trip_id: int) -> Trip:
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


def _session_cookie(trip_id: int) -> str:
    return f"{SESSION_COOKIE_PREFIX}{trip_id}"


def _set_session_cookie(response: Response, request: Request, trip_id: int, token: str) -> None:
    response.set_cookie(
        _session_cookie(trip_id),
        token,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="strict",
        path="/api/trips",
        max_age=60 * 60 * 24 * 90,
    )


def _resolve_actor(trip: Trip, request: Request) -> Optional[Member]:
    if trip.is_demo and (demo_member_id := request.headers.get("X-Member-Id")):
        return next((member for member in trip.members if str(member.id) == demo_member_id), None)
    token = request.headers.get("X-Session-Token") or request.cookies.get(_session_cookie(trip.id))
    if token and token.isascii():
        for member in trip.members:
            if member.session_token and secrets.compare_digest(member.session_token, token):
                return member
    return None


def _require_actor(trip: Trip, request: Request) -> Member:
    actor = _resolve_actor(trip, request)
    if actor is None:
        raise HTTPException(status_code=401, detail="Join the trip using its invite link or code first.")
    return actor


def _require_admin(trip: Trip, request: Request) -> Member:
    actor = _require_actor(trip, request)
    if actor.role != "admin":
        raise HTTPException(status_code=403, detail="Only a Trip Admin can perform this action.")
    return actor


def _reserve_trip_version(db: Session, trip: Trip, expected_version: Optional[int] = None) -> None:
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
    # The conditional write and all following changes commit or roll back together.
    set_committed_value(trip, "version", current_version + 1)


def _log_activity(db: Session, trip_id: int, actor_name: str, action: str, summary: str) -> None:
    db.add(
        ActivityLog(
            trip_id=trip_id,
            actor_name=actor_name,
            action=action,
            summary=summary[:300],
        )
    )


def _sync_stop_types_and_legs(
    db: Session,
    trip: Trip,
    preferred_modes: Optional[dict[tuple[int, int], str]] = None,
) -> None:
    """Re-index positions, normalize origin/stop/destination types, and reconcile route legs."""
    stops = sorted(trip.stops, key=lambda s: (s.position, s.id))
    count = len(stops)
    for idx, stop in enumerate(stops):
        stop.position = idx
        if count == 1:
            stop.stop_type = "origin"
        elif idx == 0:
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
            mode = "car"
            if preferred_modes and pair in preferred_modes:
                mode = preferred_modes[pair]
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


def _serialize_trip(trip: Trip) -> dict:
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


@app.get("/api/health")
def health_check():
    return {"status": "ok", "service": "TripSplit"}


@app.get("/api/meta")
def get_meta():
    return {
        "currencies": CURRENCY_META,
        "categories": VALID_CATEGORIES,
        "travel_modes": VALID_TRAVEL_MODES,
        "split_types": VALID_SPLIT_TYPES,
    }


@app.get("/api/trips")
def list_trips(request: Request, db: Session = Depends(get_db)):
    session_ids = [
        int(key.removeprefix(SESSION_COOKIE_PREFIX))
        for key in request.cookies
        if key.startswith(SESSION_COOKIE_PREFIX)
        and key.removeprefix(SESSION_COOKIE_PREFIX).isascii()
        and key.removeprefix(SESSION_COOKIE_PREFIX).isdigit()
        and len(key.removeprefix(SESSION_COOKIE_PREFIX)) <= 10
    ]
    trips = (
        db.query(Trip)
        .filter(Trip.is_demo.is_(True) | Trip.id.in_(session_ids))
        .options(selectinload(Trip.members), selectinload(Trip.stops), selectinload(Trip.expenses))
        .order_by(Trip.is_demo.desc(), Trip.id.desc())
        .all()
    )
    result = []
    for t in trips:
        if not t.is_demo and not _resolve_actor(t, request):
            continue
        total_minor = sum(e.amount_minor for e in t.expenses)
        result.append({
            "id": t.id,
            "name": t.name,
            "origin": t.origin,
            "destination": t.destination,
            "start_date": t.start_date,
            "end_date": t.end_date,
            "base_currency": t.base_currency,
            "join_code": t.join_code,
            "status": t.status,
            "is_demo": t.is_demo,
            "member_count": len(t.members),
            "stop_count": len(t.stops),
            "expense_count": len(t.expenses),
            "total_spend": from_minor(total_minor, t.base_currency),
            "formatted_total": format_minor(total_minor, t.base_currency),
        })
    return {"trips": result}


@app.post("/api/trips/demo/reset")
async def reset_demo_trip(db: Session = Depends(get_db)):
    trip = seed_demo_trip(db, force_reset=True)
    full = _get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "demo_reset")
    return {"trip": _serialize_trip(full)}


@app.post("/api/trips", status_code=201)
def create_trip(payload: TripCreate, request: Request, response: Response, db: Session = Depends(get_db)):
    currency = payload.base_currency.upper()
    if currency not in CURRENCY_META:
        raise HTTPException(status_code=400, detail=f"Unsupported currency: {currency}")
    if payload.end_date < payload.start_date:
        raise HTTPException(status_code=400, detail="End date cannot be before start date.")

    join_code = _generate_join_code()
    trip = Trip(
        name=payload.name.strip(),
        origin=payload.origin.strip(),
        destination=payload.destination.strip(),
        start_date=payload.start_date,
        end_date=payload.end_date,
        base_currency=currency,
        join_code=join_code,
        status="active",
        version=1,
    )
    db.add(trip)
    db.flush()

    token = secrets.token_urlsafe(24)
    creator = Member(
        trip_id=trip.id,
        name=payload.creator_name.strip(),
        role="admin",
        avatar_color=AVATAR_PALETTE[0],
        joined_at=_parse_dt(payload.start_date, "08:00:00") or utcnow(),
        is_active=True,
        session_token=token,
    )
    db.add(creator)
    db.flush()

    stop_names = [payload.origin.strip()] + [
        s.strip() for s in payload.initial_stops if s.strip()
    ] + [payload.destination.strip()]

    created_stops: list[Stop] = []
    for idx, s_name in enumerate(stop_names):
        lat, lon = lookup_city_coords(s_name)
        s_type = "origin" if idx == 0 else ("destination" if idx == len(stop_names) - 1 else "stop")
        st = Stop(
            trip_id=trip.id,
            name=s_name,
            stop_type=s_type,
            position=idx,
            latitude=lat,
            longitude=lon,
        )
        db.add(st)
        created_stops.append(st)
    db.flush()

    for idx in range(len(created_stops) - 1):
        s1, s2 = created_stops[idx], created_stops[idx + 1]
        est = estimate_travel_minutes(s1.latitude, s1.longitude, s2.latitude, s2.longitude, "car")
        db.add(
            RouteLeg(
                trip_id=trip.id,
                from_stop_id=s1.id,
                to_stop_id=s2.id,
                travel_mode="car",
                estimated_minutes=est,
            )
        )

    _log_activity(
        db,
        trip.id,
        creator.name,
        "trip_created",
        f"Created trip '{trip.name}' ({trip.origin} → {trip.destination}) with join code {trip.join_code}.",
    )
    db.commit()

    full = _get_trip_or_404(db, trip.id)
    _set_session_cookie(response, request, trip.id, token)
    return {
        "trip": _serialize_trip(full),
        "member": {
            "id": creator.id,
            "name": creator.name,
            "role": creator.role,
            "session_token": token,
        },
    }


@app.get("/api/trips/join/{join_code}")
def preview_join_trip(join_code: str, db: Session = Depends(get_db)):
    trip = (
        db.query(Trip)
        .options(selectinload(Trip.members), selectinload(Trip.stops))
        .filter(Trip.join_code == join_code.strip().upper())
        .first()
    )
    if not trip:
        raise HTTPException(status_code=404, detail="Invalid join code. Trip not found.")
    return {
        "trip_id": trip.id,
        "name": trip.name,
        "origin": trip.origin,
        "destination": trip.destination,
        "start_date": trip.start_date,
        "end_date": trip.end_date,
        "base_currency": trip.base_currency,
        "status": trip.status,
        "member_count": len(trip.members),
        "stops": [s.name for s in sorted(trip.stops, key=lambda x: x.position)],
    }


@app.post("/api/trips/join/{join_code}", status_code=201)
async def join_trip(
    join_code: str, payload: JoinTripRequest, request: Request, response: Response,
    db: Session = Depends(get_db),
):
    trip = (
        db.query(Trip)
        .options(selectinload(Trip.members))
        .filter(Trip.join_code == join_code.strip().upper())
        .first()
    )
    if not trip:
        raise HTTPException(status_code=404, detail="Invalid join code. Trip not found.")

    clean_name = payload.name.strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Enter a name with at least one visible character.")
    existing_same_name = next(
        (member for member in trip.members if member.name.casefold() == clean_name.casefold()), None
    )
    if existing_same_name:
        actor = _resolve_actor(trip, request)
        if actor is None or actor.id != existing_same_name.id or not actor.session_token:
            raise HTTPException(status_code=409, detail="That name is already used on this trip. Choose a distinct name.")
        _set_session_cookie(response, request, trip.id, actor.session_token)
        full = _get_trip_or_404(db, trip.id)
        return {
            "trip": _serialize_trip(full),
            "member": {
                "id": actor.id,
                "name": actor.name,
                "role": actor.role,
                "session_token": actor.session_token,
            },
            "rejoined": True,
        }

    if trip.status == "closed":
        raise HTTPException(status_code=400, detail="This trip is closed. Ask the trip admin to reopen it before joining.")
    _reserve_trip_version(db, trip)
    joined_dt = _parse_dt(payload.joined_at, "00:00:00") or utcnow()

    color = AVATAR_PALETTE[len(trip.members) % len(AVATAR_PALETTE)]
    token = secrets.token_urlsafe(24)
    member = Member(
        trip_id=trip.id,
        name=clean_name,
        role="member",
        avatar_color=color,
        joined_at=joined_dt,
        is_active=True,
        session_token=token,
    )
    db.add(member)
    _log_activity(
        db,
        trip.id,
        clean_name,
        "member_joined",
        f"{clean_name} joined the trip on {joined_dt.strftime('%Y-%m-%d %H:%M')}.",
    )
    db.commit()

    full = _get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "member_joined", {"member_name": clean_name})
    _set_session_cookie(response, request, trip.id, token)
    return {
        "trip": _serialize_trip(full),
        "member": {
            "id": member.id,
            "name": member.name,
            "role": member.role,
            "session_token": token,
        },
        "rejoined": False,
    }


@app.get("/api/trips/{trip_id}")
def get_trip(trip_id: int, request: Request, response: Response, db: Session = Depends(get_db)):
    trip = _get_trip_or_404(db, trip_id)
    actor = _resolve_actor(trip, request) if trip.is_demo else _require_actor(trip, request)
    if actor and request.headers.get("X-Session-Token") and actor.session_token:
        _set_session_cookie(response, request, trip.id, actor.session_token)
    return {"trip": _serialize_trip(trip), "viewer_id": actor.id if actor else None}


@app.patch("/api/trips/{trip_id}")
async def update_trip(
    trip_id: int,
    payload: TripUpdate,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = _get_trip_or_404(db, trip_id)
    actor = _require_admin(trip, request)
    _reserve_trip_version(db, trip, payload.expected_version)

    if payload.name is not None:
        trip.name = payload.name.strip()
    if payload.origin is not None:
        trip.origin = payload.origin.strip()
    if payload.destination is not None:
        trip.destination = payload.destination.strip()
    if payload.start_date is not None:
        trip.start_date = payload.start_date
    if payload.end_date is not None:
        trip.end_date = payload.end_date
    _parse_dt(trip.start_date)
    _parse_dt(trip.end_date)
    if trip.end_date < trip.start_date:
        raise HTTPException(status_code=400, detail="End date cannot be before start date.")
    if payload.base_currency is not None:
        curr = payload.base_currency.upper()
        if curr not in CURRENCY_META:
            raise HTTPException(status_code=400, detail=f"Unsupported currency: {curr}")
        if curr != trip.base_currency and trip.expenses:
            raise HTTPException(status_code=400, detail="Keep the current currency while the trip has expenses.")
        trip.base_currency = curr

    _log_activity(db, trip.id, actor.name, "trip_updated", f"{actor.name} updated trip settings.")
    db.commit()

    full = _get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "trip_updated", {"actor": actor.name})
    return {"trip": _serialize_trip(full)}


@app.post("/api/trips/{trip_id}/close")
async def close_trip(
    trip_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = _get_trip_or_404(db, trip_id)
    actor = _require_admin(trip, request)
    _reserve_trip_version(db, trip)
    trip.status = "closed"
    trip.closed_at = utcnow()
    _log_activity(
        db,
        trip.id,
        actor.name,
        "trip_closed",
        f"{actor.name} closed the trip and generated the final settlement plan.",
    )
    db.commit()

    full = _get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "trip_closed", {"actor": actor.name})
    return {"trip": _serialize_trip(full)}


@app.post("/api/trips/{trip_id}/reopen")
async def reopen_trip(
    trip_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = _get_trip_or_404(db, trip_id)
    actor = _require_admin(trip, request)
    _reserve_trip_version(db, trip)
    if any(payment.is_paid for payment in trip.settlement_payments):
        raise HTTPException(status_code=400, detail="The trip has recorded payments. Clear any incorrectly marked payments before reopening.")
    trip.status = "active"
    trip.closed_at = None
    _log_activity(db, trip.id, actor.name, "trip_reopened", f"{actor.name} reopened the trip.")
    db.commit()

    full = _get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "trip_reopened", {"actor": actor.name})
    return {"trip": _serialize_trip(full)}


@app.patch("/api/trips/{trip_id}/members/{member_id}")
async def update_member(
    trip_id: int,
    member_id: int,
    payload: MemberUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = _get_trip_or_404(db, trip_id)
    actor = _require_actor(trip, request)
    _reserve_trip_version(db, trip, payload.expected_version)

    target = next((m for m in trip.members if m.id == member_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Member not found.")

    # Non-admins can only mark themselves as left
    is_self_leave = (
        actor.id == target.id
        and payload.role is None
        and payload.joined_at is None
        and not payload.clear_left_at
        and payload.is_active is not True
        and (payload.is_active is False or payload.left_at is not None)
    )
    if actor.role != "admin" and not is_self_leave:
        raise HTTPException(status_code=403, detail="Only Trip Admin can manage other members or roles.")

    if payload.role is not None:
        if payload.role not in ("admin", "member"):
            raise HTTPException(status_code=400, detail="Role must be 'admin' or 'member'.")
        if target.role == "admin" and payload.role == "member":
            other_admins = [m for m in trip.members if m.role == "admin" and m.id != target.id]
            if not other_admins:
                raise HTTPException(status_code=400, detail="Trip must keep at least one Admin.")
        target.role = payload.role

    if payload.joined_at is not None:
        target.joined_at = _parse_dt(payload.joined_at, "00:00:00")

    if payload.clear_left_at or payload.is_active is True:
        target.is_active = True
        target.left_at = None
        summary = f"{target.name} was marked active again."
    elif payload.is_active is False or payload.left_at is not None:
        left_dt = _parse_dt(payload.left_at, "00:00:00") or utcnow()
        target.is_active = False
        target.left_at = left_dt
        summary = f"{target.name} marked as left/inactive from {left_dt.strftime('%Y-%m-%d %H:%M')}."
    else:
        summary = f"Updated {target.name}'s membership ({target.role})."

    if target.left_at and target.left_at < target.joined_at:
        raise HTTPException(status_code=400, detail="Departure cannot be before the member joined.")
    _log_activity(db, trip.id, actor.name, "member_updated", summary)
    db.commit()

    full = _get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "member_updated", {"member_id": target.id})
    return {"trip": _serialize_trip(full)}


@app.post("/api/trips/{trip_id}/stops", status_code=201)
async def add_stop(
    trip_id: int,
    payload: StopCreate,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = _get_trip_or_404(db, trip_id)
    actor = _require_actor(trip, request)
    _reserve_trip_version(db, trip, payload.expected_version)
    actor_name = actor.name

    if payload.travel_mode_from_prev not in VALID_TRAVEL_MODES:
        raise HTTPException(status_code=400, detail="Invalid travel mode.")
    if payload.travel_mode_to_next and payload.travel_mode_to_next not in VALID_TRAVEL_MODES:
        raise HTTPException(status_code=400, detail="Invalid travel mode.")

    stops = sorted(trip.stops, key=lambda s: (s.position, s.id))
    insert_idx = payload.insert_at
    if insert_idx is None:
        # By default insert before final destination if >= 2 stops exist, else append
        insert_idx = max(len(stops) - 1, 0) if len(stops) >= 2 else len(stops)
    insert_idx = max(0, min(insert_idx, len(stops)))

    lat = payload.latitude
    lon = payload.longitude
    if lat is None or lon is None:
        c_lat, c_lon = lookup_city_coords(payload.name)
        lat = lat if lat is not None else c_lat
        lon = lon if lon is not None else c_lon

    duration = payload.duration_minutes
    if duration is None:
        duration = _compute_duration_minutes(payload.arrival_at, payload.departure_at)

    new_stop = Stop(
        trip_id=trip.id,
        name=payload.name.strip(),
        stop_type="stop",
        position=insert_idx,
        arrival_at=payload.arrival_at,
        departure_at=payload.departure_at,
        duration_minutes=duration,
        notes=payload.notes.strip(),
        latitude=lat,
        longitude=lon,
    )
    db.add(new_stop)
    db.flush()

    stops.insert(insert_idx, new_stop)
    for idx, s in enumerate(stops):
        s.position = idx
    trip.stops = stops

    preferred_modes: dict[tuple[int, int], str] = {}
    if insert_idx > 0:
        prev_stop = stops[insert_idx - 1]
        preferred_modes[(prev_stop.id, new_stop.id)] = payload.travel_mode_from_prev
    if insert_idx < len(stops) - 1:
        next_stop = stops[insert_idx + 1]
        # Inherit previous leg's mode if inserting in middle and caller didn't override
        inherited_mode = payload.travel_mode_to_next
        if not inherited_mode and insert_idx > 0:
            prev_stop = stops[insert_idx - 1]
            old_leg = next(
                (l for l in trip.legs if l.from_stop_id == prev_stop.id and l.to_stop_id == next_stop.id),
                None,
            )
            inherited_mode = old_leg.travel_mode if old_leg else "car"
        preferred_modes[(new_stop.id, next_stop.id)] = inherited_mode or "car"

    _sync_stop_types_and_legs(db, trip, preferred_modes)
    _log_activity(
        db,
        trip.id,
        actor_name,
        "stop_added",
        f"{actor_name} added stop '{new_stop.name}' at position #{insert_idx + 1}.",
    )
    db.commit()

    full = _get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "route_updated", {"stop_name": new_stop.name})
    return {"trip": _serialize_trip(full)}


@app.patch("/api/trips/{trip_id}/stops/{stop_id}")
async def update_stop(
    trip_id: int,
    stop_id: int,
    payload: StopUpdate,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = _get_trip_or_404(db, trip_id)
    actor = _require_actor(trip, request)
    _reserve_trip_version(db, trip, payload.expected_version)
    actor_name = actor.name

    stop = next((s for s in trip.stops if s.id == stop_id), None)
    if not stop:
        raise HTTPException(status_code=404, detail="Stop not found.")

    if payload.name is not None:
        stop.name = payload.name.strip()
        if payload.latitude is None and payload.longitude is None:
            c_lat, c_lon = lookup_city_coords(stop.name)
            if c_lat is not None:
                stop.latitude, stop.longitude = c_lat, c_lon
    if payload.arrival_at is not None:
        stop.arrival_at = payload.arrival_at or None
    if payload.departure_at is not None:
        stop.departure_at = payload.departure_at or None
    if payload.duration_minutes is not None:
        stop.duration_minutes = payload.duration_minutes
    elif payload.arrival_at is not None or payload.departure_at is not None:
        calc = _compute_duration_minutes(stop.arrival_at, stop.departure_at)
        if calc is not None:
            stop.duration_minutes = calc
    if payload.notes is not None:
        stop.notes = payload.notes
    if payload.latitude is not None:
        stop.latitude = payload.latitude
    if payload.longitude is not None:
        stop.longitude = payload.longitude

    stop.version += 1
    _sync_stop_types_and_legs(db, trip)
    _log_activity(db, trip.id, actor_name, "stop_updated", f"{actor_name} updated stop '{stop.name}'.")
    db.commit()

    full = _get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "route_updated", {"stop_id": stop.id})
    return {"trip": _serialize_trip(full)}


@app.delete("/api/trips/{trip_id}/stops/{stop_id}")
async def delete_stop(
    trip_id: int,
    stop_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = _get_trip_or_404(db, trip_id)
    actor = _require_actor(trip, request)
    _reserve_trip_version(db, trip)
    actor_name = actor.name

    if len(trip.stops) <= 2:
        raise HTTPException(
            status_code=400,
            detail="A route must have at least an origin and destination (2 stops).",
        )

    stop = next((s for s in trip.stops if s.id == stop_id), None)
    if not stop:
        raise HTTPException(status_code=404, detail="Stop not found.")

    stop_name = stop.name
    trip.stops.remove(stop)
    db.delete(stop)
    db.flush()

    _sync_stop_types_and_legs(db, trip)
    _log_activity(db, trip.id, actor_name, "stop_removed", f"{actor_name} removed stop '{stop_name}'.")
    db.commit()

    full = _get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "route_updated", {"removed_stop": stop_name})
    return {"trip": _serialize_trip(full)}


@app.post("/api/trips/{trip_id}/stops/reorder")
async def reorder_stops(
    trip_id: int,
    payload: StopReorderRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = _get_trip_or_404(db, trip_id)
    actor = _require_actor(trip, request)
    _reserve_trip_version(db, trip, payload.expected_version)
    actor_name = actor.name

    existing_ids = {s.id for s in trip.stops}
    if set(payload.stop_ids) != existing_ids or len(payload.stop_ids) != len(existing_ids):
        raise HTTPException(status_code=400, detail="stop_ids must contain every stop in the trip exactly once.")

    by_id = {s.id: s for s in trip.stops}
    for idx, sid in enumerate(payload.stop_ids):
        by_id[sid].position = idx

    _sync_stop_types_and_legs(db, trip)
    _log_activity(db, trip.id, actor_name, "route_reordered", f"{actor_name} reordered the trip route.")
    db.commit()

    full = _get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "route_updated", {"reordered": True})
    return {"trip": _serialize_trip(full)}


@app.patch("/api/trips/{trip_id}/legs/{leg_id}")
async def update_leg(
    trip_id: int,
    leg_id: int,
    payload: LegUpdate,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = _get_trip_or_404(db, trip_id)
    actor = _require_actor(trip, request)
    _reserve_trip_version(db, trip, payload.expected_version)
    actor_name = actor.name

    if payload.travel_mode not in VALID_TRAVEL_MODES:
        raise HTTPException(status_code=400, detail=f"Invalid travel mode. Must be one of {VALID_TRAVEL_MODES}")

    leg = next((l for l in trip.legs if l.id == leg_id), None)
    if not leg:
        raise HTTPException(status_code=404, detail="Route leg not found.")

    leg.travel_mode = payload.travel_mode
    if payload.estimated_minutes is not None:
        leg.estimated_minutes = payload.estimated_minutes
    else:
        stops_map = {s.id: s for s in trip.stops}
        s1, s2 = stops_map.get(leg.from_stop_id), stops_map.get(leg.to_stop_id)
        if s1 and s2:
            leg.estimated_minutes = estimate_travel_minutes(
                s1.latitude, s1.longitude, s2.latitude, s2.longitude, payload.travel_mode
            )
    if payload.notes is not None:
        leg.notes = payload.notes

    stops_map = {s.id: s.name for s in trip.stops}
    _log_activity(
        db,
        trip.id,
        actor_name,
        "leg_updated",
        f"{actor_name} set {stops_map.get(leg.from_stop_id, '?')} → {stops_map.get(leg.to_stop_id, '?')} travel mode to {leg.travel_mode}.",
    )
    db.commit()

    full = _get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "route_updated", {"leg_id": leg.id})
    return {"trip": _serialize_trip(full)}


def _validate_and_build_shares(
    trip: Trip,
    actor: Optional[Member],
    amount_minor: int,
    split_type: str,
    participants: list,
    expense_at: datetime,
    has_explicit_time: bool,
    allow_admin_override: bool,
) -> list[tuple[int, int, Optional[float], bool]]:
    members_by_id = {m.id: m for m in trip.members}

    if amount_minor <= 0:
        raise HTTPException(status_code=400, detail="Amount is below one minor unit in the trip currency.")
    if not participants:
        if split_type != "equal":
            raise HTTPException(status_code=400, detail="Select participants and enter their split amounts or weights.")
        # Auto-select eligible members on expense_at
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
        raise HTTPException(status_code=400, detail=str(exc))

    return [
        (mid, amt, share_val_map.get(mid), override_flags.get(mid, False))
        for mid, amt in shares_map.items()
    ]


@app.post("/api/trips/{trip_id}/expenses", status_code=201)
async def add_expense(
    trip_id: int,
    payload: ExpenseCreate,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = _get_trip_or_404(db, trip_id)
    actor = _require_actor(trip, request)
    _reserve_trip_version(db, trip, payload.expected_version)

    if trip.status == "closed":
        raise HTTPException(status_code=400, detail="Trip is closed. Reopen the trip to add new expenses.")
    if payload.category not in VALID_CATEGORIES:
        raise HTTPException(status_code=400, detail=f"Invalid category. Must be one of {VALID_CATEGORIES}")
    if payload.split_type not in VALID_SPLIT_TYPES:
        raise HTTPException(status_code=400, detail=f"Invalid split_type. Must be one of {VALID_SPLIT_TYPES}")

    members_by_id = {m.id: m for m in trip.members}
    payer = members_by_id.get(payload.paid_by_id)
    if not payer:
        raise HTTPException(status_code=400, detail="Payer must be a member of this trip.")

    if payload.stop_id is not None and not any(s.id == payload.stop_id for s in trip.stops):
        raise HTTPException(status_code=400, detail="Selected stop does not belong to this trip.")

    exp_dt = _parse_dt(payload.expense_date, "12:00:00")
    has_explicit_time = payload.has_explicit_time or ("T" in payload.expense_date)

    orig_curr = (payload.currency or trip.base_currency).upper()
    rate = payload.exchange_rate or 1.0
    orig_minor = to_minor(payload.amount, orig_curr)
    if orig_curr == trip.base_currency:
        base_amount_minor = orig_minor
        rate = 1.0
    else:
        base_amount_minor = to_minor(payload.amount * rate, trip.base_currency)

    built_shares = _validate_and_build_shares(
        trip=trip,
        actor=actor,
        amount_minor=base_amount_minor,
        split_type=payload.split_type,
        participants=payload.participants,
        expense_at=exp_dt,
        has_explicit_time=has_explicit_time,
        allow_admin_override=payload.allow_admin_override,
    )

    exp = Expense(
        trip_id=trip.id,
        title=payload.title.strip(),
        amount_minor=base_amount_minor,
        original_amount_minor=orig_minor,
        original_currency=orig_curr,
        exchange_rate=rate,
        category=payload.category,
        expense_at=exp_dt,
        has_explicit_time=has_explicit_time,
        paid_by_id=payer.id,
        split_type=payload.split_type,
        is_fixed_cost=payload.is_fixed_cost,
        stop_id=payload.stop_id,
        notes=payload.notes.strip(),
        created_by_id=actor.id,
    )
    db.add(exp)
    db.flush()

    for mid, amt_minor, sh_val, is_override in built_shares:
        db.add(
            ExpenseShare(
                expense_id=exp.id,
                member_id=mid,
                amount_minor=amt_minor,
                share_value=sh_val,
                is_admin_override=is_override,
            )
        )

    actor_name = actor.name
    _log_activity(
        db,
        trip.id,
        actor_name,
        "expense_added",
        f"{payer.name} paid {format_minor(base_amount_minor, trip.base_currency)} for '{exp.title}' (split among {len(built_shares)}).",
    )
    db.commit()

    full = _get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "expense_added", {"expense_id": exp.id})
    return {"trip": _serialize_trip(full), "expense_id": exp.id}


@app.patch("/api/trips/{trip_id}/expenses/{expense_id}")
async def update_expense(
    trip_id: int,
    expense_id: int,
    payload: ExpenseUpdate,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = _get_trip_or_404(db, trip_id)
    actor = _require_actor(trip, request)
    _reserve_trip_version(db, trip, payload.expected_version)
    if trip.status == "closed":
        raise HTTPException(status_code=400, detail="Trip is closed. Reopen the trip to edit expenses.")

    exp = next((e for e in trip.expenses if e.id == expense_id), None)
    if not exp:
        raise HTTPException(status_code=404, detail="Expense not found.")

    if payload.title is not None:
        exp.title = payload.title.strip()
    if payload.category is not None:
        if payload.category not in VALID_CATEGORIES:
            raise HTTPException(status_code=400, detail="Invalid category.")
        exp.category = payload.category
    if payload.paid_by_id is not None:
        if not any(m.id == payload.paid_by_id for m in trip.members):
            raise HTTPException(status_code=400, detail="Payer must belong to this trip.")
        exp.paid_by_id = payload.paid_by_id
    if payload.expense_date is not None:
        exp.expense_at = _parse_dt(payload.expense_date, "12:00:00")
        exp.has_explicit_time = bool(payload.has_explicit_time) or ("T" in payload.expense_date)
    if payload.is_fixed_cost is not None:
        exp.is_fixed_cost = payload.is_fixed_cost
    if "stop_id" in payload.model_fields_set:
        stop_id = payload.stop_id if payload.stop_id and payload.stop_id > 0 else None
        if stop_id and not any(stop.id == stop_id for stop in trip.stops):
            raise HTTPException(status_code=400, detail="Selected stop does not belong to this trip.")
        exp.stop_id = stop_id
    if payload.notes is not None:
        exp.notes = payload.notes.strip()

    new_split_type = payload.split_type or exp.split_type
    if new_split_type not in VALID_SPLIT_TYPES:
        raise HTTPException(status_code=400, detail="Invalid split_type.")
    exp.split_type = new_split_type

    if payload.amount is not None:
        curr = (payload.currency or exp.original_currency or trip.base_currency).upper()
        rate = payload.exchange_rate or exp.exchange_rate or 1.0
        exp.original_currency = curr
        exp.original_amount_minor = to_minor(payload.amount, curr)
        exp.exchange_rate = 1.0 if curr == trip.base_currency else rate
        exp.amount_minor = (
            exp.original_amount_minor
            if curr == trip.base_currency
            else to_minor(payload.amount * rate, trip.base_currency)
        )

    if any(
        field in payload.model_fields_set
        for field in ("participants", "amount", "split_type", "expense_date")
    ):
        from app.schemas import ShareInput

        participants_arg = payload.participants
        if participants_arg is None:
            # Re-split among existing participants using updated amount/split_type
            participants_arg = [
                ShareInput(
                    member_id=sh.member_id,
                    amount=from_minor(sh.amount_minor, trip.base_currency),
                    share_value=sh.share_value,
                )
                for sh in exp.shares
            ]
        built_shares = _validate_and_build_shares(
            trip=trip,
            actor=actor,
            amount_minor=exp.amount_minor,
            split_type=exp.split_type,
            participants=participants_arg,
            expense_at=exp.expense_at,
            has_explicit_time=exp.has_explicit_time,
            allow_admin_override=payload.allow_admin_override,
        )
        for old_sh in list(exp.shares):
            exp.shares.remove(old_sh)
            db.delete(old_sh)
        db.flush()
        for mid, amt_minor, sh_val, is_override in built_shares:
            db.add(
                ExpenseShare(
                    expense_id=exp.id,
                    member_id=mid,
                    amount_minor=amt_minor,
                    share_value=sh_val,
                    is_admin_override=is_override,
                )
            )

    exp.version += 1
    actor_name = actor.name
    _log_activity(db, trip.id, actor_name, "expense_updated", f"{actor_name} updated expense '{exp.title}'.")
    db.commit()

    full = _get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "expense_updated", {"expense_id": exp.id})
    return {"trip": _serialize_trip(full)}


@app.delete("/api/trips/{trip_id}/expenses/{expense_id}")
async def delete_expense(
    trip_id: int,
    expense_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = _get_trip_or_404(db, trip_id)
    actor = _require_actor(trip, request)
    _reserve_trip_version(db, trip)
    if trip.status == "closed":
        raise HTTPException(status_code=400, detail="Trip is closed. Reopen to delete expenses.")

    exp = next((e for e in trip.expenses if e.id == expense_id), None)
    if not exp:
        raise HTTPException(status_code=404, detail="Expense not found.")

    title = exp.title
    trip.expenses.remove(exp)
    db.delete(exp)
    actor_name = actor.name
    _log_activity(db, trip.id, actor_name, "expense_deleted", f"{actor_name} deleted expense '{title}'.")
    db.commit()

    full = _get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "expense_deleted", {"title": title})
    return {"trip": _serialize_trip(full)}


@app.post("/api/trips/{trip_id}/settlements/mark")
async def mark_settlement_paid(
    trip_id: int,
    payload: SettlementMarkPaid,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = _get_trip_or_404(db, trip_id)
    actor = _require_actor(trip, request)
    _reserve_trip_version(db, trip)
    if trip.status != "closed":
        raise HTTPException(status_code=400, detail="Close the trip before recording settlement payments.")
    financials = compute_trip_financials(trip.members, trip.expenses, trip.base_currency)
    transfer = (payload.from_member_id, payload.to_member_id, payload.amount_minor)
    if not any(
        (item["from_member_id"], item["to_member_id"], item["amount_minor"]) == transfer
        for item in financials["settlements"]
    ):
        raise HTTPException(status_code=400, detail="That transfer is not in the current settlement plan.")
    if actor.role != "admin" and actor.id not in transfer[:2]:
        raise HTTPException(status_code=403, detail="Only the payer, recipient or trip admin can update this payment.")
    actor_name = actor.name

    existing = next(
        (
            sp
            for sp in trip.settlement_payments
            if sp.from_member_id == payload.from_member_id
            and sp.to_member_id == payload.to_member_id
            and sp.amount_minor == payload.amount_minor
        ),
        None,
    )
    if existing:
        existing.is_paid = payload.is_paid
        existing.paid_at = utcnow() if payload.is_paid else None
    else:
        db.add(
            SettlementPayment(
                trip_id=trip.id,
                from_member_id=payload.from_member_id,
                to_member_id=payload.to_member_id,
                amount_minor=payload.amount_minor,
                is_paid=payload.is_paid,
                paid_at=utcnow() if payload.is_paid else None,
            )
        )

    _log_activity(
        db,
        trip.id,
        actor_name,
        "settlement_marked",
        f"{actor_name} marked a settlement payment of {format_minor(payload.amount_minor, trip.base_currency)} as {'paid' if payload.is_paid else 'unpaid'}.",
    )
    db.commit()

    full = _get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "settlement_updated")
    return {"trip": _serialize_trip(full)}


@app.get("/api/trips/{trip_id}/export")
def export_trip(trip_id: int, request: Request, format: str = Query(default="csv"), db: Session = Depends(get_db)):
    trip = _get_trip_or_404(db, trip_id)
    if not trip.is_demo:
        _require_actor(trip, request)
    data = _serialize_trip(trip)
    if format == "json":
        return JSONResponse(content=data)

    def spreadsheet_text(value: str) -> str:
        # Keep user text literal when a spreadsheet opens the CSV.
        if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")):
            return "'" + value
        return value

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Trip", spreadsheet_text(data["name"]), "Currency", data["base_currency"], "Status", data["status"]])
    writer.writerow([])
    writer.writerow(["Date", "Title", "Category", "Paid By", "Amount", "Split Type", "Fixed Cost", "Shares"])
    for exp in data["expenses"]:
        share_str = "; ".join(f"{s['member_name']}: {s['amount']}" for s in exp["shares"])
        writer.writerow([
            exp["expense_date"],
            spreadsheet_text(exp["title"]),
            exp["category"],
            spreadsheet_text(exp["paid_by_name"]),
            exp["amount"],
            exp["split_type"],
            "Yes" if exp["is_fixed_cost"] else "No",
            spreadsheet_text(share_str),
        ])
    writer.writerow([])
    writer.writerow(["Settlement Plan (Minimised Transactions)"])
    writer.writerow(["From", "To", "Amount", "Paid"])
    for s in data["financials"]["settlements"]:
        writer.writerow([spreadsheet_text(s["from_name"]), spreadsheet_text(s["to_name"]), s["formatted"], "Yes" if s["is_paid"] else "No"])

    filename = f"tripsplit-{trip.join_code.lower()}.csv"
    return Response(
        content=output.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/suggestions")
async def stop_suggestions(
    stop_name: str = Query(..., min_length=1),
    prev_stop_name: Optional[str] = Query(default=None),
    travel_mode: str = Query(default="car"),
):
    return await get_stop_suggestions(stop_name, prev_stop_name, travel_mode)


@app.get("/api/trips/{trip_id}/events")
async def trip_events(trip_id: int, request: Request, db: Session = Depends(get_db)):
    trip = db.query(Trip).options(selectinload(Trip.members)).filter(Trip.id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found.")
    if not trip.is_demo:
        _require_actor(trip, request)
    db.close()
    queue = realtime_hub.subscribe(trip_id)

    async def event_stream():
        try:
            yield f"data: {{\"type\": \"connected\", \"trip_id\": {trip_id}}}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=20.0)
                    yield f"data: {msg}\n\n"
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"
        finally:
            realtime_hub.unsubscribe(trip_id, queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/")
def serve_root():
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        return {"message": "TripSplit API running. Frontend not built yet."}
    return FileResponse(index_path)


@app.get("/join/{join_code}")
def serve_join_route(join_code: str):
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        return {"join_code": join_code}
    return FileResponse(index_path)
