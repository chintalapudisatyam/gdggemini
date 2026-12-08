"""Multi-stop route, leg travel-mode, and smart stop suggestion endpoints."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Stop
from app.realtime import realtime_hub
from app.schemas import LegUpdate, StopCreate, StopReorderRequest, StopUpdate
from app.security import client_key, require_actor, write_rate_limiter
from app.services.trip_service import (
    compute_duration_minutes,
    get_trip_or_404,
    log_activity,
    reserve_trip_version,
    serialize_trip,
    sync_stop_types_and_legs,
)
from app.settlement import VALID_TRAVEL_MODES
from app.suggestions import estimate_travel_minutes, get_stop_suggestions, lookup_city_coords

router = APIRouter(tags=["route"])


@router.post("/api/trips/{trip_id}/stops", status_code=201)
async def add_stop(
    trip_id: int,
    payload: StopCreate,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = get_trip_or_404(db, trip_id)
    actor = require_actor(trip, request)
    reserve_trip_version(db, trip, payload.expected_version)
    actor_name = actor.name

    if payload.travel_mode_from_prev not in VALID_TRAVEL_MODES:
        raise HTTPException(status_code=400, detail="Invalid travel mode.")
    if payload.travel_mode_to_next and payload.travel_mode_to_next not in VALID_TRAVEL_MODES:
        raise HTTPException(status_code=400, detail="Invalid travel mode.")

    stops = sorted(trip.stops, key=lambda s: (s.position, s.id))
    insert_idx = payload.insert_at
    if insert_idx is None:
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
        duration = compute_duration_minutes(payload.arrival_at, payload.departure_at)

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
        inherited_mode = payload.travel_mode_to_next
        if not inherited_mode and insert_idx > 0:
            prev_stop = stops[insert_idx - 1]
            old_leg = next(
                (l for l in trip.legs if l.from_stop_id == prev_stop.id and l.to_stop_id == next_stop.id),
                None,
            )
            inherited_mode = old_leg.travel_mode if old_leg else "car"
        preferred_modes[(new_stop.id, next_stop.id)] = inherited_mode or "car"

    sync_stop_types_and_legs(db, trip, preferred_modes)
    log_activity(
        db,
        trip.id,
        actor_name,
        "stop_added",
        f"{actor_name} added stop '{new_stop.name}' at position #{insert_idx + 1}.",
    )
    db.commit()

    full = get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "route_updated", {"stop_name": new_stop.name})
    return {"trip": serialize_trip(full)}


@router.patch("/api/trips/{trip_id}/stops/{stop_id}")
async def update_stop(
    trip_id: int,
    stop_id: int,
    payload: StopUpdate,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = get_trip_or_404(db, trip_id)
    actor = require_actor(trip, request)
    reserve_trip_version(db, trip, payload.expected_version)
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
        calc = compute_duration_minutes(stop.arrival_at, stop.departure_at)
        if calc is not None:
            stop.duration_minutes = calc
    if payload.notes is not None:
        stop.notes = payload.notes
    if payload.latitude is not None:
        stop.latitude = payload.latitude
    if payload.longitude is not None:
        stop.longitude = payload.longitude

    stop.version += 1
    sync_stop_types_and_legs(db, trip)
    log_activity(db, trip.id, actor_name, "stop_updated", f"{actor_name} updated stop '{stop.name}'.")
    db.commit()

    full = get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "route_updated", {"stop_id": stop.id})
    return {"trip": serialize_trip(full)}


@router.delete("/api/trips/{trip_id}/stops/{stop_id}")
async def delete_stop(
    trip_id: int,
    stop_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = get_trip_or_404(db, trip_id)
    actor = require_actor(trip, request)
    reserve_trip_version(db, trip)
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
    db.expire(trip, ["legs"])

    sync_stop_types_and_legs(db, trip)
    log_activity(db, trip.id, actor_name, "stop_removed", f"{actor_name} removed stop '{stop_name}'.")
    db.commit()

    full = get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "route_updated", {"removed_stop": stop_name})
    return {"trip": serialize_trip(full)}


@router.post("/api/trips/{trip_id}/stops/reorder")
async def reorder_stops(
    trip_id: int,
    payload: StopReorderRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = get_trip_or_404(db, trip_id)
    actor = require_actor(trip, request)
    reserve_trip_version(db, trip, payload.expected_version)
    actor_name = actor.name

    existing_ids = {s.id for s in trip.stops}
    if set(payload.stop_ids) != existing_ids or len(payload.stop_ids) != len(existing_ids):
        raise HTTPException(status_code=400, detail="stop_ids must contain every stop in the trip exactly once.")

    by_id = {s.id: s for s in trip.stops}
    for idx, sid in enumerate(payload.stop_ids):
        by_id[sid].position = idx

    sync_stop_types_and_legs(db, trip)
    log_activity(db, trip.id, actor_name, "route_reordered", f"{actor_name} reordered the trip route.")
    db.commit()

    full = get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "route_updated", {"reordered": True})
    return {"trip": serialize_trip(full)}


@router.patch("/api/trips/{trip_id}/legs/{leg_id}")
async def update_leg(
    trip_id: int,
    leg_id: int,
    payload: LegUpdate,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = get_trip_or_404(db, trip_id)
    actor = require_actor(trip, request)
    reserve_trip_version(db, trip, payload.expected_version)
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
    log_activity(
        db,
        trip.id,
        actor_name,
        "leg_updated",
        f"{actor_name} set {stops_map.get(leg.from_stop_id, '?')} → {stops_map.get(leg.to_stop_id, '?')} travel mode to {leg.travel_mode}.",
    )
    db.commit()

    full = get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "route_updated", {"leg_id": leg.id})
    return {"trip": serialize_trip(full)}


@router.get("/api/suggestions")
async def stop_suggestions(
    request: Request,
    stop_name: str = Query(..., min_length=1, max_length=140),
    prev_stop_name: Optional[str] = Query(default=None, max_length=140),
    travel_mode: str = Query(default="car", max_length=24),
):
    write_rate_limiter.check(client_key(request, "suggestions"))
    return await get_stop_suggestions(stop_name, prev_stop_name, travel_mode)
