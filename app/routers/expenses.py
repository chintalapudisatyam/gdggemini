"""Expense CRUD and settlement payment tracking endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Expense, ExpenseShare, SettlementPayment, utcnow
from app.realtime import realtime_hub
from app.schemas import ExpenseCreate, ExpenseUpdate, SettlementMarkPaid, ShareInput
from app.security import require_actor
from app.services.trip_service import (
    get_trip_or_404,
    log_activity,
    parse_dt,
    reserve_trip_version,
    serialize_trip,
    validate_and_build_shares,
)
from app.settlement import (
    VALID_CATEGORIES,
    VALID_SPLIT_TYPES,
    compute_trip_financials,
    format_minor,
    from_minor,
    to_minor,
)

router = APIRouter(prefix="/api/trips/{trip_id}", tags=["expenses"])


@router.post("/expenses", status_code=201)
async def add_expense(
    trip_id: int,
    payload: ExpenseCreate,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = get_trip_or_404(db, trip_id)
    actor = require_actor(trip, request)
    reserve_trip_version(db, trip, payload.expected_version)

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

    exp_dt = parse_dt(payload.expense_date, "12:00:00")
    has_explicit_time = payload.has_explicit_time or ("T" in payload.expense_date)

    orig_curr = (payload.currency or trip.base_currency).upper()
    rate = payload.exchange_rate or 1.0
    orig_minor = to_minor(payload.amount, orig_curr)
    if orig_curr == trip.base_currency:
        base_amount_minor = orig_minor
        rate = 1.0
    else:
        base_amount_minor = to_minor(payload.amount * rate, trip.base_currency)

    built_shares = validate_and_build_shares(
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
    log_activity(
        db,
        trip.id,
        actor_name,
        "expense_added",
        f"{payer.name} paid {format_minor(base_amount_minor, trip.base_currency)} for '{exp.title}' (split among {len(built_shares)}).",
    )
    db.commit()

    full = get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "expense_added", {"expense_id": exp.id})
    return {"trip": serialize_trip(full), "expense_id": exp.id}


@router.patch("/expenses/{expense_id}")
async def update_expense(
    trip_id: int,
    expense_id: int,
    payload: ExpenseUpdate,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = get_trip_or_404(db, trip_id)
    actor = require_actor(trip, request)
    reserve_trip_version(db, trip, payload.expected_version)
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
        exp.expense_at = parse_dt(payload.expense_date, "12:00:00")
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
        participants_arg = payload.participants
        if participants_arg is None:
            participants_arg = [
                ShareInput(
                    member_id=sh.member_id,
                    amount=from_minor(sh.amount_minor, trip.base_currency),
                    share_value=sh.share_value,
                )
                for sh in exp.shares
            ]
        built_shares = validate_and_build_shares(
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
    log_activity(db, trip.id, actor_name, "expense_updated", f"{actor_name} updated expense '{exp.title}'.")
    db.commit()

    full = get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "expense_updated", {"expense_id": exp.id})
    return {"trip": serialize_trip(full)}


@router.delete("/expenses/{expense_id}")
async def delete_expense(
    trip_id: int,
    expense_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = get_trip_or_404(db, trip_id)
    actor = require_actor(trip, request)
    reserve_trip_version(db, trip)
    if trip.status == "closed":
        raise HTTPException(status_code=400, detail="Trip is closed. Reopen to delete expenses.")

    exp = next((e for e in trip.expenses if e.id == expense_id), None)
    if not exp:
        raise HTTPException(status_code=404, detail="Expense not found.")

    title = exp.title
    trip.expenses.remove(exp)
    db.delete(exp)
    actor_name = actor.name
    log_activity(db, trip.id, actor_name, "expense_deleted", f"{actor_name} deleted expense '{title}'.")
    db.commit()

    full = get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "expense_deleted", {"title": title})
    return {"trip": serialize_trip(full)}


@router.post("/settlements/mark")
async def mark_settlement_paid(
    trip_id: int,
    payload: SettlementMarkPaid,
    request: Request,
    db: Session = Depends(get_db),
):
    trip = get_trip_or_404(db, trip_id)
    actor = require_actor(trip, request)
    reserve_trip_version(db, trip)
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

    log_activity(
        db,
        trip.id,
        actor_name,
        "settlement_marked",
        f"{actor_name} marked a settlement payment of {format_minor(payload.amount_minor, trip.base_currency)} as {'paid' if payload.is_paid else 'unpaid'}.",
    )
    db.commit()

    full = get_trip_or_404(db, trip.id)
    await realtime_hub.publish(trip.id, "settlement_updated")
    return {"trip": serialize_trip(full)}
