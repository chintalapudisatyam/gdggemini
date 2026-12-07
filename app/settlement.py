"""Deterministic expense splitting, eligibility, analytics, and debt simplification."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable, Mapping, Sequence

CURRENCY_META: dict[str, dict[str, str | int]] = {
    "INR": {"symbol": "₹", "decimals": 2, "factor": 100},
    "USD": {"symbol": "$", "decimals": 2, "factor": 100},
    "EUR": {"symbol": "€", "decimals": 2, "factor": 100},
    "GBP": {"symbol": "£", "decimals": 2, "factor": 100},
    "JPY": {"symbol": "¥", "decimals": 0, "factor": 1},
    "AUD": {"symbol": "A$", "decimals": 2, "factor": 100},
    "CAD": {"symbol": "C$", "decimals": 2, "factor": 100},
    "SGD": {"symbol": "S$", "decimals": 2, "factor": 100},
    "AED": {"symbol": "AED ", "decimals": 2, "factor": 100},
    "THB": {"symbol": "฿", "decimals": 2, "factor": 100},
}

VALID_CATEGORIES = ("stay", "food", "transport", "activities", "shopping", "other")
VALID_TRAVEL_MODES = ("car", "bus", "train", "flight", "bike", "walking")
VALID_SPLIT_TYPES = ("equal", "exact", "percentage", "shares")


def get_currency_factor(currency: str) -> int:
    meta = CURRENCY_META.get(currency.upper(), {"factor": 100})
    return int(meta["factor"])


def get_currency_symbol(currency: str) -> str:
    meta = CURRENCY_META.get(currency.upper(), {"symbol": f"{currency} "})
    return str(meta["symbol"])


def to_minor(amount: float | int | str | Decimal, currency: str = "INR") -> int:
    """Convert a major-unit amount into exact integer minor units."""
    factor = get_currency_factor(currency)
    dec = Decimal(str(amount))
    scaled = (dec * Decimal(factor)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(scaled)


def from_minor(minor: int, currency: str = "INR") -> float:
    """Convert integer minor units into a major-unit float for JSON display."""
    factor = get_currency_factor(currency)
    if factor == 1:
        return float(minor)
    return float(Decimal(minor) / Decimal(factor))


def format_minor(minor: int, currency: str = "INR") -> str:
    """Format integer minor units nicely with currency symbol."""
    symbol = get_currency_symbol(currency)
    factor = get_currency_factor(currency)
    sign = "-" if minor < 0 else ""
    abs_minor = abs(minor)
    if factor == 1:
        return f"{sign}{symbol}{abs_minor:,}"
    major = Decimal(abs_minor) / Decimal(factor)
    return f"{sign}{symbol}{major:,.2f}"


def is_member_eligible(
    joined_at: datetime,
    left_at: datetime | None,
    expense_at: datetime,
    has_explicit_time: bool = False,
) -> tuple[bool, str | None]:
    """
    Determine whether a member is eligible for an expense at `expense_at`.

    Returns (eligible, reason_if_ineligible).
    """
    exp_date = expense_at.date()
    join_date = joined_at.date()

    if exp_date < join_date:
        return False, f"Joined on {join_date.isoformat()}, after expense date {exp_date.isoformat()}"
    if exp_date == join_date and has_explicit_time and expense_at < joined_at:
        return False, f"Joined at {joined_at.strftime('%Y-%m-%d %H:%M')}, after expense time"

    if left_at is not None:
        leave_date = left_at.date()
        if exp_date > leave_date:
            return False, f"Left on {leave_date.isoformat()}, before expense date {exp_date.isoformat()}"
        if exp_date == leave_date:
            # Midnight (00:00:00) indicates left effective from start of that calendar day
            left_at_start_of_day = (
                left_at.hour == 0 and left_at.minute == 0 and left_at.second == 0
            )
            if not has_explicit_time and left_at_start_of_day:
                return False, f"Left effective {leave_date.isoformat()}"
            if has_explicit_time and expense_at > left_at:
                return False, f"Left at {left_at.strftime('%Y-%m-%d %H:%M')}, before expense time"

    return True, None


def compute_split_shares(
    total_minor: int,
    split_type: str,
    participant_ids: Sequence[int],
    exact_amounts_minor: Mapping[int, int] | None = None,
    share_values: Mapping[int, float] | None = None,
) -> dict[int, int]:
    """
    Compute exact integer minor-unit shares per participant.
    Guarantees sum(shares.values()) == total_minor and all shares >= 0.
    """
    if total_minor <= 0:
        raise ValueError("Expense amount must be greater than zero.")
    if not participant_ids:
        raise ValueError("At least one participant must be selected for splitting.")

    # Deduplicate while keeping deterministic order
    unique_ids = sorted(set(participant_ids))

    if split_type == "equal":
        n = len(unique_ids)
        base = total_minor // n
        remainder = total_minor % n
        shares: dict[int, int] = {}
        for idx, member_id in enumerate(unique_ids):
            shares[member_id] = base + (1 if idx < remainder else 0)
        return shares

    if split_type == "exact":
        if not exact_amounts_minor:
            raise ValueError("Exact split requires amounts for each participant.")
        shares = {}
        for member_id in unique_ids:
            val = exact_amounts_minor.get(member_id, 0)
            if val < 0:
                raise ValueError("Exact split amounts cannot be negative.")
            shares[member_id] = int(val)
        # Drop 0-amount participants only if needed? Keep explicit participants if included,
        # but check total matches strictly.
        if sum(shares.values()) != total_minor:
            diff = total_minor - sum(shares.values())
            raise ValueError(
                f"Exact split amounts must sum to the expense total (difference: {diff} minor units)."
            )
        return shares

    if split_type in ("percentage", "shares"):
        if not share_values:
            raise ValueError(f"{split_type.title()} split requires values for each participant.")
        weights: dict[int, Decimal] = {}
        for member_id in unique_ids:
            raw = Decimal(str(share_values.get(member_id, 0)))
            if raw < 0:
                raise ValueError("Split percentages or shares cannot be negative.")
            weights[member_id] = raw

        weight_sum = sum(weights.values())
        if weight_sum <= 0:
            raise ValueError("Total split percentage or shares must be greater than zero.")

        if split_type == "percentage" and abs(weight_sum - Decimal("100")) > Decimal("0.05"):
            raise ValueError(f"Percentages must sum to 100% (currently {weight_sum}%).")

        # Largest-remainder (Hamilton) allocation in minor units
        exact_quotas: list[tuple[int, int, Decimal]] = []
        allocated = 0
        for member_id in unique_ids:
            raw_share = (Decimal(total_minor) * weights[member_id]) / weight_sum
            floor_val = int(raw_share)
            frac = raw_share - Decimal(floor_val)
            allocated += floor_val
            exact_quotas.append((member_id, floor_val, frac))

        remainder = total_minor - allocated
        # Distribute remaining minor units to largest fractional remainders (tie-break by member_id)
        by_remainder = sorted(exact_quotas, key=lambda item: (-item[2], item[0]))
        shares = {member_id: floor_val for member_id, floor_val, _ in exact_quotas}
        for i in range(remainder):
            member_id = by_remainder[i][0]
            shares[member_id] += 1
        return shares

    raise ValueError(f"Unsupported split type: {split_type}")


def _greedy_settle(balances: list[tuple[int, int]]) -> list[tuple[int, int, int]]:
    """Greedy two-pointer settlement for a zero-sum list of (member_id, net_minor)."""
    debtors = sorted(
        [[mid, -net] for mid, net in balances if net < 0],
        key=lambda x: (-x[1], x[0]),
    )
    creditors = sorted(
        [[mid, net] for mid, net in balances if net > 0],
        key=lambda x: (-x[1], x[0]),
    )

    transfers: list[tuple[int, int, int]] = []
    i = 0
    j = 0
    while i < len(debtors) and j < len(creditors):
        d_id, d_amt = debtors[i]
        c_id, c_amt = creditors[j]
        pay = min(d_amt, c_amt)
        if pay > 0:
            transfers.append((d_id, c_id, pay))
        debtors[i][1] -= pay
        creditors[j][1] -= pay
        if debtors[i][1] == 0:
            i += 1
        if creditors[j][1] == 0:
            j += 1
    return transfers


def simplify_debts(net_balances: Mapping[int, int]) -> list[tuple[int, int, int]]:
    """
    Compute a debt-simplification settlement plan minimizing the number of transactions.

    For up to 14 non-zero members, finds the exact maximum partition into zero-sum
    subsets (proven mathematical minimum transactions = N - max_subsets).
    Falls back to greedy largest-creditor/debtor matching for larger groups.

    Returns list of (from_member_id, to_member_id, amount_minor).
    """
    nonzero = sorted(
        [(mid, net) for mid, net in net_balances.items() if net != 0],
        key=lambda x: x[0],
    )
    if not nonzero:
        return []

    total_check = sum(net for _, net in nonzero)
    if total_check != 0:
        raise ValueError(f"Net balances must sum to 0, got {total_check}")

    n = len(nonzero)
    if n > 14:
        return _greedy_settle(nonzero)

    # Precompute sums for all masks 1..(1<<n)-1
    amounts = [net for _, net in nonzero]
    full_mask = (1 << n) - 1
    subset_sum = [0] * (1 << n)
    for mask in range(1, 1 << n):
        lsb = mask & -mask
        idx = lsb.bit_length() - 1
        subset_sum[mask] = subset_sum[mask ^ lsb] + amounts[idx]

    zero_masks = [m for m in range(1, 1 << n) if subset_sum[m] == 0]
    # Keep only minimal zero-sum subsets (no proper non-empty zero-sum subset)
    minimal_zero_masks: list[int] = []
    zero_set = set(zero_masks)
    for m in sorted(zero_masks, key=lambda x: x.bit_count()):
        sub = (m - 1) & m
        has_proper = False
        while sub:
            if sub in zero_set:
                has_proper = True
                break
            sub = (sub - 1) & m
        if not has_proper:
            minimal_zero_masks.append(m)

    # Memoized search for partition into max number of minimal zero-sum subsets
    memo: dict[int, tuple[int, list[int]]] = {0: (0, [])}

    def solve(mask: int) -> tuple[int, list[int]]:
        if mask in memo:
            return memo[mask]
        # Force the lowest set bit to be covered to avoid permutation redundancy
        first_bit = mask & -mask
        best_count = 1
        best_parts = [mask]
        for zm in minimal_zero_masks:
            if (zm & first_bit) and ((zm & mask) == zm):
                rem_count, rem_parts = solve(mask ^ zm)
                if 1 + rem_count > best_count:
                    best_count = 1 + rem_count
                    best_parts = [zm] + rem_parts
        memo[mask] = (best_count, best_parts)
        return memo[mask]

    _, parts = solve(full_mask)

    transfers: list[tuple[int, int, int]] = []
    for part_mask in parts:
        group = [nonzero[i] for i in range(n) if (part_mask >> i) & 1]
        transfers.extend(_greedy_settle(group))

    transfers.sort(key=lambda t: (-t[2], t[0], t[1]))
    return transfers


def compute_trip_financials(
    members: Iterable,
    expenses: Iterable,
    currency: str,
) -> dict:
    """
    Compute live balances, end-of-trip analytics, and minimised settlement plan.
    All monetary values are computed in exact integer minor units first.
    """
    member_list = list(members)
    member_map = {m.id: m for m in member_list}

    paid_minor: dict[int, int] = {m.id: 0 for m in member_list}
    consumed_minor: dict[int, int] = {m.id: 0 for m in member_list}
    category_minor: dict[str, int] = {cat: 0 for cat in VALID_CATEGORIES}
    daily_minor: dict[str, int] = defaultdict(int)
    daily_count: dict[str, int] = defaultdict(int)

    total_minor = 0
    expense_count = 0
    fixed_cost_minor = 0

    for exp in expenses:
        expense_count += 1
        total_minor += exp.amount_minor
        if exp.is_fixed_cost:
            fixed_cost_minor += exp.amount_minor
        if exp.paid_by_id in paid_minor:
            paid_minor[exp.paid_by_id] += exp.amount_minor

        cat = exp.category if exp.category in category_minor else "other"
        category_minor[cat] += exp.amount_minor

        day_key = exp.expense_at.date().isoformat()
        daily_minor[day_key] += exp.amount_minor
        daily_count[day_key] += 1

        for share in exp.shares:
            if share.member_id in consumed_minor:
                consumed_minor[share.member_id] += share.amount_minor

    net_balances_minor: dict[int, int] = {}
    member_summaries = []
    for m in member_list:
        p = paid_minor[m.id]
        c = consumed_minor[m.id]
        net = p - c
        net_balances_minor[m.id] = net
        status = "owed" if net > 0 else ("owes" if net < 0 else "settled")
        member_summaries.append({
            "member_id": m.id,
            "name": m.name,
            "role": m.role,
            "avatar_color": m.avatar_color,
            "is_active": m.is_active,
            "joined_at": m.joined_at.isoformat(),
            "left_at": m.left_at.isoformat() if m.left_at else None,
            "paid_minor": p,
            "paid": from_minor(p, currency),
            "consumed_minor": c,
            "consumed": from_minor(c, currency),
            "net_minor": net,
            "net": from_minor(net, currency),
            "status": status,
        })

    transfers_raw = simplify_debts(net_balances_minor)
    settlements = []
    for from_id, to_id, amt_minor in transfers_raw:
        from_m = member_map[from_id]
        to_m = member_map[to_id]
        settlements.append({
            "from_member_id": from_id,
            "from_name": from_m.name,
            "to_member_id": to_id,
            "to_name": to_m.name,
            "amount_minor": amt_minor,
            "amount": from_minor(amt_minor, currency),
            "formatted": format_minor(amt_minor, currency),
        })

    active_or_participating = [
        m for m in member_summaries
        if m["paid_minor"] > 0 or m["consumed_minor"] > 0 or m["is_active"]
    ]
    divisor = max(len(active_or_participating), 1)
    avg_per_person_minor = total_minor // divisor if total_minor > 0 else 0

    category_breakdown = []
    for cat in VALID_CATEGORIES:
        amt = category_minor[cat]
        pct = round((amt / total_minor) * 100, 1) if total_minor > 0 else 0.0
        category_breakdown.append({
            "category": cat,
            "amount_minor": amt,
            "amount": from_minor(amt, currency),
            "percentage": pct,
        })

    day_wise = []
    for day in sorted(daily_minor.keys()):
        amt = daily_minor[day]
        day_wise.append({
            "date": day,
            "amount_minor": amt,
            "amount": from_minor(amt, currency),
            "expense_count": daily_count[day],
        })

    return {
        "currency": currency,
        "currency_symbol": get_currency_symbol(currency),
        "total_spend_minor": total_minor,
        "total_spend": from_minor(total_minor, currency),
        "fixed_cost_minor": fixed_cost_minor,
        "fixed_cost": from_minor(fixed_cost_minor, currency),
        "avg_per_person_minor": avg_per_person_minor,
        "avg_per_person": from_minor(avg_per_person_minor, currency),
        "expense_count": expense_count,
        "member_balances": member_summaries,
        "category_breakdown": category_breakdown,
        "day_wise_trend": day_wise,
        "settlements": settlements,
    }
