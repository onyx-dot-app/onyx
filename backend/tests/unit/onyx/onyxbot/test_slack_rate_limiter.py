import time
from unittest.mock import patch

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
