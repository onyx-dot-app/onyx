import time
from unittest.mock import Mock, patch

import pytest

from onyx.onyxbot.slack.utils import SlackRateLimiter


def test_timed_out_waiter_leaves_the_queue() -> None:
    limiter = SlackRateLimiter()
    limiter.max_qpm = 1
    limiter.max_wait_time = 0
    limiter.acquire_slot()

    first, _ = limiter.init_waiter()
    with patch.object(time, "sleep"):
        with pytest.raises(TimeoutError):
            limiter.waiter(first)

    assert first not in limiter.waiting_questions

    limiter.active_question = 0
    second, _ = limiter.init_waiter()
    with patch.object(time, "sleep"):
        limiter.waiter(second)

    assert not limiter.waiting_questions


def test_notification_failure_leaves_the_queue() -> None:
    limiter = SlackRateLimiter()
    limiter.max_qpm = 1
    limiter.acquire_slot()
    first, _ = limiter.init_waiter()
    second, _ = limiter.init_waiter()
    notify = Mock(side_effect=RuntimeError("notification failed"))

    with pytest.raises(RuntimeError, match="notification failed"):
        limiter.waiter(first, notify=notify)

    assert limiter.waiting_questions == [second]
    limiter.active_question = 0
    limiter.waiter(second)
    assert not limiter.waiting_questions
