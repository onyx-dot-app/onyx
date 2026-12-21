"""Each range turns into bounds inside a period, in days of a given length."""

from datetime import datetime, timedelta, timezone

import pytest

from onyx.server.features.lifecycle_emails.models import (
    AfterEnd,
    BeforeEnd,
    EmailRange,
    FromStart,
    Period,
)

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
PERIOD = Period(start=START, end=START + timedelta(days=14))


@pytest.mark.parametrize("day", [timedelta(days=1), timedelta(hours=1)])
@pytest.mark.parametrize(
    ("email_range", "anchor", "first_days", "second_days"),
    [
        (FromStart(from_day=1, to_day=3), PERIOD.start, 1, 3),
        (BeforeEnd(from_days_before=3, to_days_before=1), PERIOD.end, -3, -1),
        (AfterEnd(from_day=0, to_day=7), PERIOD.end, 0, 7),
    ],
)
def test_bounds_count_days_from_the_start_or_the_end(
    email_range: EmailRange,
    anchor: datetime,
    first_days: int,
    second_days: int,
    day: timedelta,
) -> None:
    assert email_range.bounds(PERIOD, day) == (
        anchor + first_days * day,
        anchor + second_days * day,
    )
