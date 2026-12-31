"""Aggregates behind the usage report review pack."""

from collections import defaultdict
from datetime import datetime

from pydantic import BaseModel
from sqlalchemy.orm import Session

from ee.onyx.db.license import user_counts_toward_seats
from onyx.db.api_key_email import is_api_key_email_address
from onyx.db.enums import SystemUsageAttribution
from onyx.db.system_usage import (
    UNATTRIBUTED_SYSTEM_USAGE_CATEGORY,
    SystemUsageExportRow,
)
from onyx.db.user_usage import DELETED_USER_EXPORT_EMAIL, UsageExportRow
from onyx.db.users import get_all_users

TOP_USER_LIMIT = 10
TOP_ENTRY_LIMIT = 8
DORMANT_USER_LIMIT = 25
UNLABELED_FLOW = "other"


class NamedSpend(BaseModel):
    name: str
    cost_cents: float
    input_tokens: int
    output_tokens: int

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class DailySpend(BaseModel):
    day: str  # YYYY-MM-DD
    cost_cents: float
    active_users: int


class UsageReportData(BaseModel):
    period_start: datetime
    period_end: datetime

    total_cost_cents: float
    total_input_tokens: int
    total_output_tokens: int
    total_cache_read_tokens: int
    total_cache_creation_tokens: int

    licensed_users: int
    # Everyone who used it, including people since deactivated, so this can
    # exceed licensed_users. `seated_active_users` is the subset holding a seat.
    active_users: int
    seated_active_users: int
    dormant_users: list[str]

    top_users: list[NamedSpend]
    by_model: list[NamedSpend]
    by_flow: list[NamedSpend]
    system_by_flow: list[NamedSpend]
    daily: list[DailySpend]

    @property
    def dormant_user_count(self) -> int:
        return len(self.dormant_users)

    @property
    def cost_per_active_user_cents(self) -> float:
        if not self.active_users:
            return 0.0
        return self.total_cost_cents / self.active_users

    @property
    def has_usage(self) -> bool:
        return bool(self.daily)


def _top_n(spend_by_name: dict[str, NamedSpend], limit: int) -> list[NamedSpend]:
    ordered = sorted(spend_by_name.values(), key=lambda s: s.cost_cents, reverse=True)
    if len(ordered) <= limit:
        return ordered

    head, tail = ordered[:limit], ordered[limit:]
    if len(tail) == 1:
        return ordered

    remainder = NamedSpend(
        name=f"Other ({len(tail)})",
        cost_cents=sum(s.cost_cents for s in tail),
        input_tokens=sum(s.input_tokens for s in tail),
        output_tokens=sum(s.output_tokens for s in tail),
    )
    return head + [remainder]


def _add_spend(
    spend_by_name: dict[str, NamedSpend],
    name: str,
    row: UsageExportRow | SystemUsageExportRow,
) -> None:
    entry = spend_by_name.get(name)
    if entry is None:
        entry = NamedSpend(name=name, cost_cents=0.0, input_tokens=0, output_tokens=0)
        spend_by_name[name] = entry
    entry.cost_cents += row.cost_cents
    entry.input_tokens += row.input_tokens
    entry.output_tokens += row.output_tokens


class UsageReportTotals:
    """Sums the usage rows one at a time, so a report never holds all of them."""

    def __init__(self) -> None:
        self.by_user: dict[str, NamedSpend] = {}
        self.by_model: dict[str, NamedSpend] = {}
        self.by_flow: dict[str, NamedSpend] = {}
        self.system_by_flow: dict[str, NamedSpend] = {}
        self.daily_cost: dict[str, float] = defaultdict(float)
        self.daily_users: dict[str, set[str]] = defaultdict(set)
        self.active_emails: set[str] = set()
        self.cost_cents = 0.0
        self.input_tokens = 0
        self.output_tokens = 0
        self.cache_read_tokens = 0
        self.cache_creation_tokens = 0

    def add_user_row(self, row: UsageExportRow) -> None:
        self._add_row(row, row.flow or UNLABELED_FLOW)
        _add_spend(self.by_user, row.email, row)
        # Their spend still counts toward totals so the pack reconciles with the
        # CSV, but neither is a person.
        if row.email != DELETED_USER_EXPORT_EMAIL and not is_api_key_email_address(
            row.email
        ):
            self.active_emails.add(row.email)
            self.daily_users[row.day].add(row.email)

    def add_system_row(self, row: SystemUsageExportRow) -> None:
        flow = (
            UNATTRIBUTED_SYSTEM_USAGE_CATEGORY
            if row.attribution == SystemUsageAttribution.UNATTRIBUTED
            else row.flow or UNLABELED_FLOW
        )
        self._add_row(row, flow)
        _add_spend(self.system_by_flow, flow, row)

    def _add_row(self, row: UsageExportRow | SystemUsageExportRow, flow: str) -> None:
        _add_spend(self.by_model, row.model, row)
        _add_spend(self.by_flow, flow, row)
        self.daily_cost[row.day] += row.cost_cents
        self.cost_cents += row.cost_cents
        self.input_tokens += row.input_tokens
        self.output_tokens += row.output_tokens
        self.cache_read_tokens += row.cache_read_tokens
        self.cache_creation_tokens += row.cache_creation_tokens


def build_usage_report_data(
    db_session: Session,
    totals: UsageReportTotals,
    period_start: datetime,
    period_end: datetime,
) -> UsageReportData:
    # Must match license enforcement, or this disagrees with what is billed.
    users = get_all_users(db_session, include_api_key_users=False)
    seat_emails = {user.email for user in users if user_counts_toward_seats(user)}
    dormant = sorted(seat_emails - totals.active_emails)

    daily = [
        DailySpend(
            day=day,
            cost_cents=totals.daily_cost[day],
            active_users=len(totals.daily_users[day]),
        )
        for day in sorted(totals.daily_cost)
    ]

    return UsageReportData(
        period_start=period_start,
        period_end=period_end,
        total_cost_cents=totals.cost_cents,
        total_input_tokens=totals.input_tokens,
        total_output_tokens=totals.output_tokens,
        total_cache_read_tokens=totals.cache_read_tokens,
        total_cache_creation_tokens=totals.cache_creation_tokens,
        licensed_users=len(seat_emails),
        active_users=len(totals.active_emails),
        seated_active_users=len(totals.active_emails & seat_emails),
        dormant_users=dormant,
        top_users=_top_n(totals.by_user, TOP_USER_LIMIT),
        by_model=_top_n(totals.by_model, TOP_ENTRY_LIMIT),
        by_flow=_top_n(totals.by_flow, TOP_ENTRY_LIMIT),
        system_by_flow=_top_n(totals.system_by_flow, TOP_ENTRY_LIMIT),
        daily=daily,
    )
