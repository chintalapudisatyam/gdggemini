"""Comprehensive automated tests covering Section 4 requirements and all Section 5 edge cases."""

from __future__ import annotations

from datetime import datetime
import os
import tempfile
from fastapi.testclient import TestClient
import pytest

# Use an isolated temporary SQLite database for tests
_tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp_db.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp_db.name}"

from app.database import Base, engine, session_scope  # noqa: E402
from app.main import app  # noqa: E402
from app.seed import seed_demo_trip  # noqa: E402
from app.settlement import compute_split_shares, simplify_debts, to_minor  # noqa: E402


@pytest.fixture(autouse=True)
def reset_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    with session_scope() as db:
        seed_demo_trip(db, force_reset=True)
    yield


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def test_demo_rajasthan_scenario_seeded_correctly(client: TestClient):
    res = client.get("/api/trips")
    assert res.status_code == 200
    trips = res.json()["trips"]
    demo = next(t for t in trips if t["join_code"] == "RAJ2026")
    full = client.get(f"/api/trips/{demo['id']}").json()["trip"]

    assert [s["name"] for s in full["stops"]] == ["Delhi", "Jaipur", "Ajmer", "Pushkar", "Udaipur"]
    assert [l["travel_mode"] for l in full["legs"]] == ["train", "car", "car", "bus"]
    assert full["financials"]["total_spend"] == 19500.0
    balances = {b["name"]: b["net"] for b in full["financials"]["member_balances"]}
    assert balances == {"Aman": 6200.0, "Riya": -100.0, "Karan": -4900.0, "Neha": -1200.0}
    assert len(full["financials"]["settlements"]) == 3


def test_edge_case_late_joiner_and_admin_override(client: TestClient):
    # Create trip starting Day 1
    created = client.post(
        "/api/trips",
        json={
            "name": "Goa Trip",
            "origin": "Mumbai",
            "destination": "Goa",
            "start_date": "2026-12-01",
            "end_date": "2026-12-05",
            "base_currency": "INR",
            "creator_name": "Aman",
        },
    ).json()
    trip_id = created["trip"]["id"]
    code = created["trip"]["join_code"]
    aman_id = created["member"]["id"]
    aman_token = created["member"]["session_token"]

    # Riya joins Day 1
    riya = client.post(
        f"/api/trips/join/{code}",
        json={"name": "Riya", "joined_at": "2026-12-01T09:00:00"},
    ).json()["member"]

    # Neha joins mid-trip on Day 3
    neha = client.post(
        f"/api/trips/join/{code}",
        json={"name": "Neha", "joined_at": "2026-12-03T10:00:00"},
    ).json()["member"]

    # Day 2 expense without participants -> Neha automatically excluded!
    exp1 = client.post(
        f"/api/trips/{trip_id}/expenses",
        headers={"X-Member-Id": str(aman_id), "X-Session-Token": aman_token},
        json={
            "title": "Day 2 Dinner",
            "amount": 1000,
            "category": "food",
            "expense_date": "2026-12-02",
            "paid_by_id": aman_id,
            "split_type": "equal",
        },
    )
    assert exp1.status_code == 201
    shares1 = {s["member_name"]: s["amount"] for s in exp1.json()["trip"]["expenses"][0]["shares"]}
    assert shares1 == {"Aman": 500.0, "Riya": 500.0}

    # Member (non-admin) trying to force-include Neha on Day 2 -> 403 Forbidden
    bad_override = client.post(
        f"/api/trips/{trip_id}/expenses",
        headers={"X-Member-Id": str(riya["id"]), "X-Session-Token": riya["session_token"]},
        json={
            "title": "Day 2 Snack",
            "amount": 300,
            "category": "food",
            "expense_date": "2026-12-02",
            "paid_by_id": riya["id"],
            "split_type": "equal",
            "participants": [{"member_id": aman_id}, {"member_id": riya["id"]}, {"member_id": neha["id"]}],
            "allow_admin_override": True,
        },
    )
    assert bad_override.status_code == 403

    # Admin explicitly overrides to include Neha on Day 2 -> Allowed and flagged
    good_override = client.post(
        f"/api/trips/{trip_id}/expenses",
        headers={"X-Member-Id": str(aman_id), "X-Session-Token": aman_token},
        json={
            "title": "Pre-booked Ferry Ticket",
            "amount": 900,
            "category": "transport",
            "expense_date": "2026-12-02",
            "paid_by_id": aman_id,
            "split_type": "equal",
            "participants": [{"member_id": aman_id}, {"member_id": riya["id"]}, {"member_id": neha["id"]}],
            "allow_admin_override": True,
        },
    )
    assert good_override.status_code == 201
    top_exp = good_override.json()["trip"]["expenses"][0]
    neha_share = next(s for s in top_exp["shares"] if s["member_id"] == neha["id"])
    assert neha_share["amount"] == 300.0
    assert neha_share["is_admin_override"] is True


def test_edge_case_early_leaver_and_partial_split(client: TestClient):
    created = client.post(
        "/api/trips",
        json={
            "name": "Manali Trip",
            "origin": "Delhi",
            "destination": "Manali",
            "start_date": "2026-12-01",
            "end_date": "2026-12-04",
            "base_currency": "INR",
            "creator_name": "Aman",
        },
    ).json()
    trip_id = created["trip"]["id"]
    code = created["trip"]["join_code"]
    aman_id = created["member"]["id"]
    aman_token = created["member"]["session_token"]

    riya = client.post(f"/api/trips/join/{code}", json={"name": "Riya", "joined_at": "2026-12-01"}).json()["member"]
    karan = client.post(f"/api/trips/join/{code}", json={"name": "Karan", "joined_at": "2026-12-01"}).json()["member"]

    # Karan leaves early on Day 3
    res_leave = client.patch(
        f"/api/trips/{trip_id}/members/{karan['id']}",
        headers={"X-Member-Id": str(aman_id), "X-Session-Token": aman_token},
        json={"is_active": False, "left_at": "2026-12-03T00:00:00"},
    )
    assert res_leave.status_code == 200

    # Day 4 expense (auto-split) should NOT charge Karan
    res_exp = client.post(
        f"/api/trips/{trip_id}/expenses",
        headers={"X-Member-Id": str(aman_id), "X-Session-Token": aman_token},
        json={
            "title": "Day 4 Cafe",
            "amount": 1000,
            "category": "food",
            "expense_date": "2026-12-04",
            "paid_by_id": aman_id,
            "split_type": "equal",
        },
    )
    assert res_exp.status_code == 201
    shares = {s["member_name"]: s["amount"] for s in res_exp.json()["trip"]["expenses"][0]["shares"]}
    assert shares == {"Aman": 500.0, "Riya": 500.0}

    # Partial split among only Aman and Karan (with override for Day 2 or partial on Day 2)
    res_partial = client.post(
        f"/api/trips/{trip_id}/expenses",
        headers={"X-Member-Id": str(aman_id), "X-Session-Token": aman_token},
        json={
            "title": "Paragliding (Aman & Riya only)",
            "amount": 2000,
            "category": "activities",
            "expense_date": "2026-12-02",
            "paid_by_id": riya["id"],
            "split_type": "exact",
            "participants": [
                {"member_id": aman_id, "amount": 1200},
                {"member_id": riya["id"], "amount": 800},
            ],
        },
    )
    assert res_partial.status_code == 201
    fin = res_partial.json()["trip"]["financials"]
    karan_bal = next(b for b in fin["member_balances"] if b["name"] == "Karan")
    assert karan_bal["consumed"] == 0.0
    assert karan_bal["net"] == 0.0


def test_edge_case_self_share_and_exact_rounding():
    # ₹100.00 split among 3 -> 3334, 3333, 3333 paise = exactly 10000 paise
    total_minor = to_minor(100, "INR")
    shares = compute_split_shares(total_minor, "equal", [1, 2, 3])
    assert sum(shares.values()) == total_minor
    assert sorted(shares.values()) == [3333, 3333, 3334]

    # Percentage rounding (1/3 each)
    pct_shares = compute_split_shares(
        total_minor,
        "percentage",
        [1, 2, 3],
        share_values={1: 33.33, 2: 33.33, 3: 33.34},
    )
    assert sum(pct_shares.values()) == total_minor


def test_edge_case_circular_debt_simplification(client: TestClient):
    # Direct unit test: A->B 100, B->C 100, C->A 100 => net all 0 => 0 transactions
    assert simplify_debts({1: 0, 2: 0, 3: 0}) == []

    # Partial circular: A paid 100 for B, B paid 100 for C, C paid 40 for A
    # Nets: A = 100 - 40 = +60, B = 100 - 100 = 0, C = 40 - 100 = -60 -> 1 transaction (C -> A 60)
    assert simplify_debts({1: 6000, 2: 0, 3: -6000}) == [(3, 1, 6000)]

    # End-to-end circular expenses in API
    created = client.post(
        "/api/trips",
        json={
            "name": "Circle Trip",
            "origin": "A",
            "destination": "B",
            "start_date": "2026-12-01",
            "end_date": "2026-12-02",
            "base_currency": "INR",
            "creator_name": "Alice",
        },
    ).json()
    tid = created["trip"]["id"]
    code = created["trip"]["join_code"]
    alice = created["member"]["id"]
    tok = created["member"]["session_token"]
    bob = client.post(f"/api/trips/join/{code}", json={"name": "Bob", "joined_at": "2026-12-01"}).json()["member"]["id"]
    carol = client.post(f"/api/trips/join/{code}", json={"name": "Carol", "joined_at": "2026-12-01"}).json()["member"]["id"]

    # Alice pays 300 for Bob, Bob pays 300 for Carol, Carol pays 300 for Alice
    for payer, debtor in [(alice, bob), (bob, carol), (carol, alice)]:
        res = client.post(
            f"/api/trips/{tid}/expenses",
            headers={"X-Member-Id": str(alice), "X-Session-Token": tok},
            json={
                "title": "Coffee",
                "amount": 300,
                "category": "food",
                "expense_date": "2026-12-01",
                "paid_by_id": payer,
                "split_type": "equal",
                "participants": [{"member_id": debtor}],
            },
        )
        assert res.status_code == 201

    trip = client.get(f"/api/trips/{tid}").json()["trip"]
    assert trip["financials"]["settlements"] == []


def test_edge_case_insert_stop_travel_mode_and_concurrency(client: TestClient):
    created = client.post(
        "/api/trips",
        json={
            "name": "Route Test",
            "origin": "Delhi",
            "destination": "Pushkar",
            "start_date": "2026-12-01",
            "end_date": "2026-12-04",
            "base_currency": "INR",
            "creator_name": "Aman",
            "initial_stops": ["Jaipur"],
        },
    ).json()
    tid = created["trip"]["id"]
    v1 = created["trip"]["version"]

    # Insert Ajmer between Jaipur (idx 1) and Pushkar (idx 2)
    res_add = client.post(
        f"/api/trips/{tid}/stops",
        json={
            "name": "Ajmer",
            "insert_at": 2,
            "travel_mode_from_prev": "train",
            "travel_mode_to_next": "bus",
            "expected_version": v1,
        },
    )
    assert res_add.status_code == 201
    trip = res_add.json()["trip"]
    assert [s["name"] for s in trip["stops"]] == ["Delhi", "Jaipur", "Ajmer", "Pushkar"]
    assert [l["travel_mode"] for l in trip["legs"]] == ["car", "train", "bus"]

    # Stale expected_version triggers 409 Conflict without corrupting data
    stale_res = client.patch(
        f"/api/trips/{tid}/legs/{trip['legs'][0]['id']}",
        json={"travel_mode": "flight", "expected_version": v1},
    )
    assert stale_res.status_code == 409

    # Valid version updates travel mode
    ok_res = client.patch(
        f"/api/trips/{tid}/legs/{trip['legs'][0]['id']}",
        json={"travel_mode": "flight", "expected_version": trip["version"]},
    )
    assert ok_res.status_code == 200
    assert ok_res.json()["trip"]["legs"][0]["travel_mode"] == "flight"

    # Close trip and verify final settlement locks expenses
    aman_id = created["member"]["id"]
    aman_tok = created["member"]["session_token"]
    closed = client.post(
        f"/api/trips/{tid}/close",
        headers={"X-Member-Id": str(aman_id), "X-Session-Token": aman_tok},
    )
    assert closed.status_code == 200
    assert closed.json()["trip"]["status"] == "closed"


@pytest.fixture()
def private_trip(client: TestClient):
    response = client.post(
        "/api/trips",
        json={
            "name": "Weekend in Jaipur",
            "origin": "Delhi",
            "destination": "Jaipur",
            "start_date": "2026-12-08",
            "end_date": "2026-12-10",
            "creator_name": "Trip Owner",
        },
    )
    assert response.status_code == 201
    return response.json()


def test_private_trip_sessions_and_roles(client: TestClient, private_trip):
    trip = private_trip["trip"]
    owner = private_trip["member"]
    url = f"/api/trips/{trip['id']}"
    invite = f"/api/trips/join/{trip['join_code']}"

    with TestClient(app) as guest:
        assert all(item["id"] != trip["id"] for item in guest.get("/api/trips").json()["trips"])
        assert guest.get(url).status_code == 401
        assert guest.get(f"{url}/export").status_code == 401
        assert guest.get(f"{url}/events").status_code == 401
        assert guest.post(f"{url}/close", headers={"X-Member-Id": str(owner["id"])}).status_code == 401
        assert guest.get(invite).status_code == 200

        duplicate = guest.post(invite, json={"name": owner["name"]})
        assert duplicate.status_code == 409
        assert "session_token" not in duplicate.text
        joined = guest.post(invite, json={"name": "Second Traveler"})
        assert joined.status_code == 201
        assert joined.json()["member"]["role"] == "member"
        assert "HttpOnly" in joined.headers["set-cookie"]
        assert guest.get(url).json()["viewer_id"] == joined.json()["member"]["id"]
        assert guest.post(f"{url}/close").status_code == 403

    assert client.get(url).json()["viewer_id"] == owner["id"]
    assert client.post(f"{url}/close").status_code == 200
    assert client.post(f"{url}/reopen").status_code == 200


def test_stale_transaction_cannot_reserve_the_same_trip_version(private_trip):
    from fastapi import HTTPException
    from sqlalchemy.orm import Session
    from app.main import _reserve_trip_version
    from app.models import Trip

    trip_id = private_trip["trip"]["id"]
    with Session(engine) as first, Session(engine) as second:
        first_copy = first.get(Trip, trip_id)
        second_copy = second.get(Trip, trip_id)
        assert first_copy.version == second_copy.version == 1

        _reserve_trip_version(first, first_copy, 1)
        first_copy.name = "Accepted edit"
        first.commit()

        with pytest.raises(HTTPException) as conflict:
            _reserve_trip_version(second, second_copy, 1)
        assert conflict.value.status_code == 409
        second.rollback()

    with Session(engine) as fresh:
        saved = fresh.get(Trip, trip_id)
        assert saved.name == "Accepted edit"
        assert saved.version == 2


def test_closed_trip_only_records_transfers_from_the_plan(client: TestClient, private_trip):
    trip = private_trip["trip"]
    owner = private_trip["member"]
    url = f"/api/trips/{trip['id']}"
    with TestClient(app) as traveler:
        invited = traveler.post(
            f"/api/trips/join/{trip['join_code']}",
            json={"name": "Guest", "joined_at": "2026-12-08T09:00"},
        ).json()["member"]

        expense = client.post(f"{url}/expenses", json={
            "title": "Lunch",
            "amount": 1.01,
            "expense_date": "2026-12-09",
            "paid_by_id": owner["id"],
        })
        assert expense.status_code == 201
        plan = expense.json()["trip"]["financials"]["settlements"]
        assert len(plan) == 1
        payment = {key: plan[0][key] for key in ("from_member_id", "to_member_id", "amount_minor")}
        assert payment["from_member_id"] == invited["id"]
        assert payment["amount_minor"] == 50

        assert traveler.post(f"{url}/settlements/mark", json=payment).status_code == 400
        assert client.post(f"{url}/close").status_code == 200
        assert traveler.post(f"{url}/settlements/mark", json={**payment, "amount_minor": 51}).status_code == 400
        saved = traveler.post(f"{url}/settlements/mark", json=payment)
        assert saved.status_code == 200
        assert saved.json()["trip"]["financials"]["settlements"][0]["is_paid"]
        assert client.post(f"{url}/reopen").status_code == 400


def test_rejects_invalid_expense_changes_without_mutating_trip(client: TestClient, private_trip):
    trip = private_trip["trip"]
    url = f"/api/trips/{trip['id']}"
    common = {
        "title": "Meals",
        "amount": 30,
        "expense_date": "2026-12-09",
        "paid_by_id": private_trip["member"]["id"],
    }
    for invalid in (
        {"amount": 0.001},
        {"expense_date": "2026-02-31"},
        {"split_type": "exact"},
    ):
        result = client.post(f"{url}/expenses", json={**common, **invalid})
        assert result.status_code == 400
    after = client.get(url).json()["trip"]
    assert after["version"] == trip["version"]
    assert after["expenses"] == []
