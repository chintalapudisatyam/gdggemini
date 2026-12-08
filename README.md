# TripSplit — Collaborative Group Trip Planner & Smart Expense Settlement

TripSplit is a multi-user collaborative web application built for planning multi-stop group trips, tracking shared expenses with automatic late-joiner/early-leaver rules, and generating minimised end-of-trip debt settlements.

**Live site:** https://app-a687600705b05c6d.up.railway.app

---

## Core Features

### 1. Trip & Group Management
- Create trips with **name, origin, destination, start/end dates, and base currency** (`INR`, `USD`, `EUR`, `GBP`, `JPY`, etc.).
- Invite members via a **6-character join code** or **shareable link** (`/join/<CODE>`).
- **Mid-trip joining**: New members joining an ongoing trip automatically get their `joined_at` timestamp recorded.
- **Early departure**: Members can leave or be marked inactive from a specific date/time (`left_at`), preventing them from being charged for later expenses.
- **Roles**: **Trip Admin** (manages roles, member join/leave windows, trip settings, close/reopen trip, and admin overrides on out-of-window splits) and **Member**.
- **Real-time Collaboration**: Live updates across connected browsers via **Server-Sent Events (SSE)** plus optimistic version concurrency (`409 Conflict` detection) to prevent concurrent edit corruption.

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
6. **Settlement Tracking & Exports**: Mark individual settlement transfers as paid, copy WhatsApp-ready summaries, export CSV/JSON, or print the trip report.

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
cd tripsplit

# 2. Create virtual environment & install dependencies
uv sync
# (or with pip: python -m venv .venv && pip install -r requirements.txt)

# 3. Optional: copy environment variables
cp .env.example .env

# 4. Run the application
uv run python main.py
# App runs at http://127.0.0.1:8000
```

### Run Automated Tests
```bash
uv run python -m pytest -v
```

---

## Environment Variables
See `.env.example`:
- `DATABASE_URL` — Database URL (defaults to `sqlite:///tripsplit.db`; supports `postgresql://...` for Render/Railway/Supabase).
- `GEMINI_API_KEY` — Optional Google Gemini API key for stop travel suggestions (leave blank to use built-in curated guide).
- `PORT` — Server port (defaults to `8000`).
- `APP_ENV` — `development` or `production`.

---

## Deployment
Ready to deploy to **Render**, **Railway**, or any Docker host:
- **Render**: Includes `render.yaml` and `Procfile` (`uvicorn app.main:app --host 0.0.0.0 --port $PORT`).
- **Docker**: Includes `Dockerfile` exposing port `8000`.
