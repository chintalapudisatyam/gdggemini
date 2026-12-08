# TripSplit — Collaborative Group Trip Planner & Smart Expense Settlement

TripSplit is a multi-user collaborative web application built for planning multi-stop group trips, tracking shared expenses with automatic late-joiner/early-leaver rules, and generating minimised end-of-trip debt settlements.

**Chosen vertical:** TripSplit, the collaborative group travel planner and expense settlement challenge from GDG IIT Patna × Hack2Skill.

**Live site:** https://tripsplit-9spf.onrender.com

### Try the evaluator flow

1. On the home page, open **Explore Rajasthan Trip Demo**. The seeded itinerary includes the Ajmer stop inserted between Jaipur and Pushkar.
2. In **Expenses**, open the split details for the ₹9,000 hotel and ₹2,400 dinner. Neha joined on December 4, so neither includes her. The ₹1,200 scooter rental includes all four travelers.
3. Act as **Aman**, select **Close Trip & Settle**, and open **Settlement & Analytics**. The demo totals ₹19,500 across five expenses. The plan asks Karan to pay Aman ₹4,900, Neha ₹1,200, and Riya ₹100.
4. To try collaboration, create a fresh trip and use its invite in a separate browser profile or private window. Add a stop in one window and watch the route update in the other.

The Rajasthan demo is a shared public playground with synthetic data and a role switcher. **Reset Rajasthan Demo** restores its starting state for everyone.

---

## Screenshots

![Rajasthan demo with a five-stop route and travel modes](docs/rajasthan-route.jpg)

![Closed Rajasthan trip with cost charts and three settlement transfers](docs/rajasthan-settlement.jpg)

## Core Features

### 1. Trip & Group Management
- Create trips with **name, origin, destination, start/end dates, and base currency** (`INR`, `USD`, `EUR`, `GBP`, `JPY`, etc.).
- Invite members via a **12-character join code** or **shareable link** (`/join/<CODE>`).
- **Mid-trip joining**: New members joining an ongoing trip automatically get their `joined_at` timestamp recorded.
- **Early departure**: Members can leave or be marked inactive from a specific date/time (`left_at`), preventing them from being charged for later expenses.
- **Roles and private workspaces**: Trip creators are admins. Invitees join as members and can be promoted by an admin. Each private trip requires an authenticated membership session for its details, live stream, exports and changes. The app uses an HttpOnly, same-site cookie for browser sessions.
- **Real-time Collaboration**: Live updates across connected browsers via **Server-Sent Events (SSE)** plus an atomic version check inside the database transaction. Stale writes return HTTP 409, and the app reloads the latest trip and keeps the open form available for reference. Reopen the editor to apply changes to the latest version.

### 2. Multi-Stop Route Planning
- Supports an origin, destination, and **any number of intermediate stops**.
- **Insert stops anywhere** (including directly between two existing stops), edit arrival/departure date-times, stay duration (auto-computed or manual), and notes, or reorder/delete stops at any time.
- **Per-leg travel modes**: Select `Car / Cab`, `Bus`, `Train`, `Flight`, `Bike / Two-wheeler`, or `Walking` independently for every consecutive pair of stops.

### 3. Deterministic Expense Tracking
- Log expenses with title, amount, category (`stay`, `food`, `transport`, `activities`, `shopping`, `other`), date, payer, optional stop link, and **Fixed / Advance Cost** flag.
- **Split types**: Equal, Exact amounts, Percentage (`%`), and Weighted Shares.
- **Exact Minor-Unit Arithmetic**: All amounts are converted to integer minor units (e.g., paise/cents) via `Decimal` (`ROUND_HALF_UP`). Remainders are distributed deterministically so participant shares always sum **exactly** to the expense total.

### 4. Live Balances & End-of-Trip Analytics
- Live per-member balance cards (**Paid**, **Consumed**, **Net**) and instant simplified debt preview.
- Closing the trip locks expenses and generates:
  - Total trip cost, average per-person spend, and fixed-cost total.
  - **Category-wise Breakdown** (interactive donut chart + percentages).
  - **Day-wise Spending Trend** (bar chart across trip days).
  - **Paid vs. Consumed** comparison bars per member.
  - **Minimised Settlement Plan** with one-click *Mark Paid*, *Copy Summary*, *CSV Export*, and *Print Report*.

---

## How Late-Joiner, Early-Leaver & Settlement Logic Works

### Assumptions

- A date-only expense treats a same-day join as eligible. A time-specific expense is compared with the effective join and departure times. A date-only departure starts at midnight. Timed fields without an offset use a shared trip clock, and server-recorded timestamps use UTC.
- Each browser profile keeps one identity per private trip. Invitations are bearer links intended for the group. Members sharing a display name can use distinct names. Users can test several roles using the synthetic public demo.
- Trip expenses use one base currency. An expense in a different currency uses a manually supplied exchange rate. The base currency is fixed after expenses have been entered.
- A closed trip accepts updates to payment status from the payer, recipient, or trip admin. Reopening is blocked while transfers are marked paid so a revised plan cannot silently replace a recorded payment.
- Settlement is guaranteed minimal for at most 14 non-zero balances. Larger groups use a bounded greedy simplification, and their transfer count may exceed the optimum.

### Late-Joiner & Early-Leaver Rule (`app/settlement.py`)
1. Every member has `joined_at` and optional `left_at` timestamps.
2. When an expense is dated at `expense_at`:
   - If `expense_at` is before `member.joined_at`, the member is **ineligible** (automatically unchecked & excluded).
   - If `member.left_at` is set and `expense_at` is after `member.left_at` (or on/after a midnight effective-leave date), the member is **ineligible**.
3. **Admin Override**: Only a Trip Admin can explicitly enable `allow_admin_override` to include an out-of-window member (e.g., sharing a pre-booked ferry ticket). Overridden shares are tagged `is_admin_override = true` for auditability. Non-admin overrides are rejected with `HTTP 403`.

### Minimised Debt Settlement (`simplify_debts` in `app/settlement.py`)
1. For each member, `net_minor = total_paid_minor - total_consumed_minor`. Because every expense's shares sum exactly to its total, $\sum \text{net\_minor} = 0$.
2. Circular debts (e.g., $A \to B \to C \to A$) cancel automatically when computing net balances.
3. For groups with up to 14 non-zero balances, TripSplit partitions balances into the **maximum number of minimal zero-sum subsets** via bitmask memoized search, achieving the mathematical minimum number of transfers ($N - \text{max\_subsets}$). Larger groups use greedy largest-debtor-to-largest-creditor matching.

---

## Extra Features Implemented
1. **Interactive Route Map & Offline SVG Route Topology**: Leaflet + OpenStreetMap view with city coordinate mapping plus an always-available SVG route diagram.
2. **Smart Stop Travel Guide (`/api/suggestions`)**: Curated places to visit, local food, travel tips, and Haversine-based travel time estimates per travel mode (with optional `GEMINI_API_KEY` enrichment and deterministic offline fallback; never touches money calculations).
3. **Real-Time SSE Sync & Live Activity Feed**: Instant updates across open tabs with an auditable activity log.
4. **Pre-filled "Rajasthan Trip" Demo (`RAJ2026`)**: One-click demo matching the 5-stop, 4-member, Day-4 late-joiner scenario (`Delhi → Jaipur → Ajmer → Pushkar → Udaipur`), plus a **Reset Demo** button.
5. **Additional Split Modes & Multi-Currency Support**: Percentage & Weighted Share splits alongside Equal and Exact, plus optional foreign-currency conversion to the trip's base currency.
6. **Trip Assistant** recommends an action using trip status, group size, expenses, membership role, and unsettled balances. It can open the invite, first expense, live balances, or settlement view.
7. **Settlement Tracking & Exports**: Mark individual settlement transfers as paid, copy WhatsApp-ready summaries, export CSV/JSON, or print the trip report.

---

## Tech Stack
- **Backend**: Python, FastAPI, Uvicorn, SQLAlchemy 2.x, Pydantic v2
- **Database**: SQLite (WAL mode) by default; PostgreSQL-compatible via `DATABASE_URL`
- **Frontend**: Responsive Mobile-First HTML5, CSS3, Vanilla ES6+ JavaScript, SVG Charts, Leaflet.js
- **Testing**: Pytest + FastAPI `TestClient`

---

## Local Setup & Running

```bash
# 1. Clone / enter project directory
git clone https://github.com/chintalapudisatyam/promptwarsXgdg.git
cd promptwarsXgdg

# 2. Create virtual environment & install dependencies
uv sync
# With pip, create and activate a virtual environment, then run pip install -r requirements.txt.

# 3. Optional: copy environment variables
cp .env.example .env

# 4. Run the application
uv run --env-file .env python main.py
# Or use uv run python main.py to use the defaults.
# App runs at http://127.0.0.1:8000
```

### Run Automated Tests
```bash
uv run --locked python -m pytest -v
```

---

## Environment Variables
See `.env.example`:
- `DATABASE_URL` — Database URL (defaults to `sqlite:///tripsplit.db`; supports `postgresql://...` for Render/Railway/Supabase).
- `GEMINI_API_KEY` — Optional Google Gemini API key for stop travel suggestions (leave blank to use built-in curated guide).
- `PORT` — Server port (defaults to `8000`).
- `APP_ENV` — `development` or `production`.

---

## Verification

The test suite covers the seeded scenario, late joiners, early departures, subset and exact splits, circular settlements, route insertion and mode updates, isolated browser sessions, stale writes, invalid expense rollback, and payment recording on closed trips.

The repository uses one branch, `main`. The app uses FastAPI, SQLAlchemy, Leaflet, and OpenStreetMap tiles. See the dependency manifests for versions. The base app runs without an API key.

## Deployment

Use **Render**, **Railway**, or a Docker host:
- **Render**: Includes `render.yaml` and `Procfile` (`uvicorn app.main:app --host 0.0.0.0 --port $PORT`).
- **Docker**: Includes `Dockerfile` exposing port `8000`.

For a durable production deployment, point `DATABASE_URL` to PostgreSQL or mount persistent storage and place the SQLite file on that mount. Render's default service filesystem is ephemeral, so an unmounted SQLite database can reset on redeploy. Use a single app worker for instant SSE notifications. Refresh remains available to retrieve the current database state.
