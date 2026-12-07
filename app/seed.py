"""Seed pre-filled demo trip ('Rajasthan Trip') matching Section 9 scenario."""

from __future__ import annotations

from datetime import datetime
import secrets
from sqlalchemy.orm import Session

from app.models import ActivityLog, Expense, ExpenseShare, Member, RouteLeg, Stop, Trip
from app.settlement import compute_split_shares, to_minor
from app.suggestions import estimate_travel_minutes, lookup_city_coords


DEMO_JOIN_CODE = "RAJ2026"


def seed_demo_trip(db: Session, force_reset: bool = False) -> Trip:
    """Create or return the pre-filled Rajasthan Trip demo."""
    existing = db.query(Trip).filter(Trip.join_code == DEMO_JOIN_CODE).first()
    if existing and not force_reset:
        return existing
    if existing and force_reset:
        db.delete(existing)
        db.flush()

    trip = Trip(
        name="Rajasthan Trip (Demo)",
        origin="Delhi",
        destination="Udaipur",
        start_date="2026-12-01",
        end_date="2026-12-06",
        base_currency="INR",
        join_code=DEMO_JOIN_CODE,
        status="active",
        is_demo=True,
        version=1,
    )
    db.add(trip)
    db.flush()

    # Members (Day 1 founders + Day 4 late joiner Neha)
    aman = Member(
        trip_id=trip.id,
        name="Aman",
        role="admin",
        avatar_color="#4f46e5",
        joined_at=datetime(2026, 12, 1, 8, 0, 0),
        is_active=True,
        session_token=f"demo-aman-{secrets.token_hex(4)}",
    )
    riya = Member(
        trip_id=trip.id,
        name="Riya",
        role="member",
        avatar_color="#059669",
        joined_at=datetime(2026, 12, 1, 8, 30, 0),
        is_active=True,
        session_token=f"demo-riya-{secrets.token_hex(4)}",
    )
    karan = Member(
        trip_id=trip.id,
        name="Karan",
        role="member",
        avatar_color="#d97706",
        joined_at=datetime(2026, 12, 1, 8, 45, 0),
        is_active=True,
        session_token=f"demo-karan-{secrets.token_hex(4)}",
    )
    neha = Member(
        trip_id=trip.id,
        name="Neha",
        role="member",
        avatar_color="#e11d48",
        joined_at=datetime(2026, 12, 4, 9, 30, 0),
        is_active=True,
        session_token=f"demo-neha-{secrets.token_hex(4)}",
    )
    db.add_all([aman, riya, karan, neha])
    db.flush()

    # Route: Delhi -> Jaipur -> Ajmer -> Pushkar -> Udaipur
    stop_specs = [
        {
            "name": "Delhi",
            "stop_type": "origin",
            "position": 0,
            "arrival_at": "2026-12-01T06:30",
            "departure_at": "2026-12-01T07:00",
            "duration_minutes": 30,
            "notes": "Meet at New Delhi Railway Station Platform 1 for Ajmer Shatabdi.",
        },
        {
            "name": "Jaipur",
            "stop_type": "stop",
            "position": 1,
            "arrival_at": "2026-12-01T11:30",
            "departure_at": "2026-12-03T09:00",
            "duration_minutes": 2730,
            "notes": "2 nights at Pink City Heritage Haveli (pre-booked fixed cost). Amber Fort & Hawa Mahal.",
        },
        {
            "name": "Ajmer",
            "stop_type": "stop",
            "position": 2,
            "arrival_at": "2026-12-03T11:15",
            "departure_at": "2026-12-03T15:00",
            "duration_minutes": 225,
            "notes": "Added mid-trip on Day 3! Quick stop at Ajmer Sharif Dargah & Ana Sagar Lake.",
        },
        {
            "name": "Pushkar",
            "stop_type": "stop",
            "position": 3,
            "arrival_at": "2026-12-03T15:45",
            "departure_at": "2026-12-05T08:30",
            "duration_minutes": 2445,
            "notes": "Neha joins on Day 4 morning! Sunset at Pushkar Lake & Savitri Temple ropeway.",
        },
        {
            "name": "Udaipur",
            "stop_type": "destination",
            "position": 4,
            "arrival_at": "2026-12-05T15:00",
            "departure_at": "2026-12-06T18:00",
            "duration_minutes": 1620,
            "notes": "City Palace, Lake Pichola boat ride, and final group settlement dinner.",
        },
    ]

    stops: list[Stop] = []
    for spec in stop_specs:
        lat, lon = lookup_city_coords(spec["name"])
        stop = Stop(
            trip_id=trip.id,
            name=spec["name"],
            stop_type=spec["stop_type"],
            position=spec["position"],
            arrival_at=spec["arrival_at"],
            departure_at=spec["departure_at"],
            duration_minutes=spec["duration_minutes"],
            notes=spec["notes"],
            latitude=lat,
            longitude=lon,
        )
        db.add(stop)
        stops.append(stop)
    db.flush()

    leg_modes = ["train", "car", "car", "bus"]
    for idx in range(len(stops) - 1):
        s1, s2 = stops[idx], stops[idx + 1]
        mode = leg_modes[idx]
        est = estimate_travel_minutes(s1.latitude, s1.longitude, s2.latitude, s2.longitude, mode)
        db.add(
            RouteLeg(
                trip_id=trip.id,
                from_stop_id=s1.id,
                to_stop_id=s2.id,
                travel_mode=mode,
                estimated_minutes=est,
            )
        )

    # Expenses matching Section 9 scenario
    expense_defs = [
        {
            "title": "Jaipur Hotel Booking (Advance Fixed Cost)",
            "amount_minor": to_minor(9000, "INR"),
            "category": "stay",
            "expense_at": datetime(2026, 12, 1, 12, 0, 0),
            "paid_by": aman,
            "participants": [aman, riya, karan],
            "is_fixed_cost": True,
            "stop": stops[1],
            "notes": "2 nights advance booking for the founding group of 3.",
        },
        {
            "title": "Jaipur Heritage Dinner",
            "amount_minor": to_minor(2400, "INR"),
            "category": "food",
            "expense_at": datetime(2026, 12, 2, 20, 30, 0),
            "paid_by": riya,
            "participants": [aman, riya, karan],
            "is_fixed_cost": False,
            "stop": stops[1],
            "notes": "Dal Baati Churma dinner near MI Road (Day 2, before Neha joined).",
        },
        {
            "title": "Jaipur → Ajmer → Pushkar Cab",
            "amount_minor": to_minor(3300, "INR"),
            "category": "transport",
            "expense_at": datetime(2026, 12, 3, 15, 30, 0),
            "paid_by": aman,
            "participants": [aman, riya, karan],
            "is_fixed_cost": False,
            "stop": stops[2],
            "notes": "Full-day cab with Ajmer stopover added on Day 3.",
        },
        {
            "title": "Pushkar Scooter Rental (Day 4)",
            "amount_minor": to_minor(1200, "INR"),
            "category": "transport",
            "expense_at": datetime(2026, 12, 4, 11, 0, 0),
            "paid_by": karan,
            "participants": [aman, riya, karan, neha],
            "is_fixed_cost": False,
            "stop": stops[3],
            "notes": "Split among all 4 members after Neha joined on Day 4.",
        },
        {
            "title": "Udaipur Lake Pichola Boat & Dinner",
            "amount_minor": to_minor(3600, "INR"),
            "category": "activities",
            "expense_at": datetime(2026, 12, 5, 18, 30, 0),
            "paid_by": riya,
            "participants": [aman, riya, karan, neha],
            "is_fixed_cost": False,
            "stop": stops[4],
            "notes": "Group boat ride and lakeside farewell meal.",
        },
    ]

    for edef in expense_defs:
        exp = Expense(
            trip_id=trip.id,
            title=edef["title"],
            amount_minor=edef["amount_minor"],
            original_amount_minor=edef["amount_minor"],
            original_currency="INR",
            exchange_rate=1.0,
            category=edef["category"],
            expense_at=edef["expense_at"],
            has_explicit_time=True,
            paid_by_id=edef["paid_by"].id,
            split_type="equal",
            is_fixed_cost=edef["is_fixed_cost"],
            stop_id=edef["stop"].id,
            notes=edef["notes"],
            created_by_id=edef["paid_by"].id,
        )
        db.add(exp)
        db.flush()

        participant_ids = [m.id for m in edef["participants"]]
        shares_map = compute_split_shares(edef["amount_minor"], "equal", participant_ids)
        for mid, amt_minor in shares_map.items():
            db.add(
                ExpenseShare(
                    expense_id=exp.id,
                    member_id=mid,
                    amount_minor=amt_minor,
                    is_admin_override=False,
                )
            )

    # Activity feed logs
    logs = [
        ("Aman", "trip_created", "Created Rajasthan Trip (Delhi → Udaipur) and set join code RAJ2026."),
        ("Aman", "expense_added", "Logged advance fixed cost: Jaipur Hotel Booking (₹9,000) split among 3."),
        ("Riya", "expense_added", "Logged Jaipur Heritage Dinner (₹2,400) on Day 2."),
        ("Aman", "stop_added", "Inserted intermediate stop Ajmer between Jaipur and Pushkar on Day 3."),
        ("Neha", "member_joined", "Neha joined the trip on 2026-12-04 09:30 (auto-excluded from Day 1–3 expenses)."),
        ("Karan", "expense_added", "Logged Pushkar Scooter Rental (₹1,200) split among all 4 members."),
        ("Riya", "expense_added", "Logged Udaipur Lake Pichola Boat & Dinner (₹3,600) split among all 4."),
    ]
    for idx, (actor, action, summary) in enumerate(logs):
        db.add(
            ActivityLog(
                trip_id=trip.id,
                actor_name=actor,
                action=action,
                summary=summary,
                created_at=datetime(2026, 12, 1 + min(idx, 5), 10 + idx, 0, 0),
            )
        )

    db.commit()
    db.refresh(trip)
    return trip
