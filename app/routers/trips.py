"""Trip, membership, export, and SSE event endpoints."""

from __future__ import annotations

import asyncio
import csv
import io
import secrets

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.orm import Session, selectinload

from app.database import get_db
from app.models import Member, RouteLeg, Stop, Trip, utcnow
from app.realtime import SubscriberLimitError, realtime_hub
from app.schemas import JoinTripRequest, MemberUpdateRequest, TripCreate, TripUpdate
from app.security import (
    SESSION_COOKIE_PREFIX,
    client_key,
    join_rate_limiter,
    require_actor,
    require_admin,
    resolve_actor,
    set_session_cookie,
    write_rate_limiter,
)
from app.seed import seed_demo_trip
from app.services.trip_service import (
    AVATAR_PALETTE,
    generate_join_code,
    get_trip_or_404,
    log_activity,
    parse_dt,
    reserve_trip_version,
    serialize_trip,
)
from app.settlement import CURRENCY_META, format_minor, from_minor
from app.suggestions import estimate_travel_minutes, lookup_city_coords

router = APIRouter(prefix="/api/trips", tags=["trips"])


@router.get("")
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
        if not t.is_demo and not resolve_actor(t, request):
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


@router.post("/demo/reset")
async def reset_demo_trip(request: Request, db: Session = Depends(get_db)):
    write_rate_limiter.check(client_key(request, "demo_reset"))
    trip = seed_demo_trip(db, force_reset=True)
    full = get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "demo_reset")
    return {"trip": serialize_trip(full)}


@router.post("", status_code=201)
def create_trip(payload: TripCreate, request: Request, response: Response, db: Session = Depends(get_db)):
    write_rate_limiter.check(client_key(request, "create_trip"))
    currency = payload.base_currency.upper()
    if currency not in CURRENCY_META:
        raise HTTPException(status_code=400, detail=f"Unsupported currency: {currency}")
    if payload.end_date < payload.start_date:
        raise HTTPException(status_code=400, detail="End date cannot be before start date.")

    join_code = generate_join_code()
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
        joined_at=parse_dt(payload.start_date, "08:00:00") or utcnow(),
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

    log_activity(
        db,
        trip.id,
        creator.name,
        "trip_created",
        f"Created trip '{trip.name}' ({trip.origin} → {trip.destination}) with join code {trip.join_code}.",
    )
    db.commit()

    full = get_trip_or_404(db, trip.id)
    set_session_cookie(response, request, trip.id, token)
    return {
        "trip": serialize_trip(full),
        "member": {
            "id": creator.id,
            "name": creator.name,
            "role": creator.role,
            "session_token": token,
        },
    }


@router.get("/join/{join_code}")
def preview_join_trip(join_code: str, request: Request, db: Session = Depends(get_db)):
    join_rate_limiter.check(client_key(request, "join_preview"))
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


@router.post("/join/{join_code}", status_code=201)
async def join_trip(
    join_code: str,
    payload: JoinTripRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    join_rate_limiter.check(client_key(request, "join_trip"))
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
        actor = resolve_actor(trip, request)
        if actor is None or actor.id != existing_same_name.id or not actor.session_token:
            raise HTTPException(status_code=409, detail="That name is already used on this trip. Choose a distinct name.")
        set_session_cookie(response, request, trip.id, actor.session_token)
        full = get_trip_or_404(db, trip.id)
        return {
            "trip": serialize_trip(full),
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
    reserve_trip_version(db, trip)
    joined_dt = parse_dt(payload.joined_at, "00:00:00") or utcnow()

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
    log_activity(
        db,
        trip.id,
        clean_name,
        "member_joined",
        f"{clean_name} joined the trip on {joined_dt.strftime('%Y-%m-%d %H:%M')}.",
    )
    db.commit()

    full = get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "member_joined", {"member_name": clean_name})
    set_session_cookie(response, request, trip.id, token)
    return {
        "trip": serialize_trip(full),
        "member": {
            "id": member.id,
            "name": member.name,
            "role": member.role,
            "session_token": token,
        },
        "rejoined": False,
    }


@router.get("/{trip_id}")
def get_trip(trip_id: int, request: Request, response: Response, db: Session = Depends(get_db)):
    trip = get_trip_or_404(db, trip_id)
    actor = resolve_actor(trip, request) if trip.is_demo else require_actor(trip, request)
    if actor and request.headers.get("X-Session-Token") and actor.session_token:
        set_session_cookie(response, request, trip.id, actor.session_token)
    return {"trip": serialize_trip(trip), "viewer_id": actor.id if actor else None}


@router.patch("/{trip_id}")
async def update_trip(
    trip_id: int,
    payload: TripUpdate,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = get_trip_or_404(db, trip_id)
    actor = require_admin(trip, request)
    reserve_trip_version(db, trip, payload.expected_version)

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
    parse_dt(trip.start_date)
    parse_dt(trip.end_date)
    if trip.end_date < trip.start_date:
        raise HTTPException(status_code=400, detail="End date cannot be before start date.")
    if payload.base_currency is not None:
        curr = payload.base_currency.upper()
        if curr not in CURRENCY_META:
            raise HTTPException(status_code=400, detail=f"Unsupported currency: {curr}")
        if curr != trip.base_currency and trip.expenses:
            raise HTTPException(status_code=400, detail="Keep the current currency while the trip has expenses.")
        trip.base_currency = curr

    log_activity(db, trip.id, actor.name, "trip_updated", f"{actor.name} updated trip settings.")
    db.commit()

    full = get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "trip_updated", {"actor": actor.name})
    return {"trip": serialize_trip(full)}


@router.post("/{trip_id}/close")
async def close_trip(trip_id: int, request: Request, db: Session = Depends(get_db)):
    trip = get_trip_or_404(db, trip_id)
    actor = require_admin(trip, request)
    reserve_trip_version(db, trip)
    trip.status = "closed"
    trip.closed_at = utcnow()
    log_activity(
        db,
        trip.id,
        actor.name,
        "trip_closed",
        f"{actor.name} closed the trip and generated the final settlement plan.",
    )
    db.commit()

    full = get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "trip_closed", {"actor": actor.name})
    return {"trip": serialize_trip(full)}


@router.post("/{trip_id}/reopen")
async def reopen_trip(trip_id: int, request: Request, db: Session = Depends(get_db)):
    trip = get_trip_or_404(db, trip_id)
    actor = require_admin(trip, request)
    reserve_trip_version(db, trip)
    if any(payment.is_paid for payment in trip.settlement_payments):
        raise HTTPException(
            status_code=400,
            detail="The trip has recorded payments. Clear any incorrectly marked payments before reopening.",
        )
    trip.status = "active"
    trip.closed_at = None
    log_activity(db, trip.id, actor.name, "trip_reopened", f"{actor.name} reopened the trip.")
    db.commit()

    full = get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "trip_reopened", {"actor": actor.name})
    return {"trip": serialize_trip(full)}


@router.patch("/{trip_id}/members/{member_id}")
async def update_member(
    trip_id: int,
    member_id: int,
    payload: MemberUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = get_trip_or_404(db, trip_id)
    actor = require_actor(trip, request)
    reserve_trip_version(db, trip, payload.expected_version)

    target = next((m for m in trip.members if m.id == member_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Member not found.")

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
        target.joined_at = parse_dt(payload.joined_at, "00:00:00")

    if payload.clear_left_at or payload.is_active is True:
        target.is_active = True
        target.left_at = None
        summary = f"{target.name} was marked active again."
    elif payload.is_active is False or payload.left_at is not None:
        left_dt = parse_dt(payload.left_at, "00:00:00") or utcnow()
        target.is_active = False
        target.left_at = left_dt
        summary = f"{target.name} marked as left/inactive from {left_dt.strftime('%Y-%m-%d %H:%M')}."
    else:
        summary = f"Updated {target.name}'s membership ({target.role})."

    if target.left_at and target.left_at < target.joined_at:
        raise HTTPException(status_code=400, detail="Departure cannot be before the member joined.")
    log_activity(db, trip.id, actor.name, "member_updated", summary)
    db.commit()

    full = get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "member_updated", {"member_id": target.id})
    return {"trip": serialize_trip(full)}


@router.get("/{trip_id}/export")
def export_trip(trip_id: int, request: Request, format: str = Query(default="csv"), db: Session = Depends(get_db)):
    trip = get_trip_or_404(db, trip_id)
    if not trip.is_demo:
        require_actor(trip, request)
    data = serialize_trip(trip)
    if format == "json":
        return JSONResponse(content=data)

    def spreadsheet_text(value: str) -> str:
        # Neutralize CSV formula injection when opened in spreadsheet software.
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
        writer.writerow([
            spreadsheet_text(s["from_name"]),
            spreadsheet_text(s["to_name"]),
            s["formatted"],
            "Yes" if s["is_paid"] else "No",
        ])

    filename = f"tripsplit-{trip.join_code.lower()}.csv"
    return Response(
        content=output.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/{trip_id}/events")
async def trip_events(trip_id: int, request: Request, db: Session = Depends(get_db)):
    trip = db.query(Trip).options(selectinload(Trip.members)).filter(Trip.id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found.")
    if not trip.is_demo:
        require_actor(trip, request)
    db.close()

    try:
        queue = realtime_hub.subscribe(trip_id)
    except SubscriberLimitError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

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
