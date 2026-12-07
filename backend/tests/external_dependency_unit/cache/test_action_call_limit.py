"""The playground's action call limit counts on the real cache backends."""

from unittest.mock import patch
from uuid import uuid4

import pytest

from onyx.cache.interface import CacheBackend
from onyx.tools import action_call_limit
from onyx.tools.models import ToolCallException


def test_the_call_past_the_limit_is_refused(cache: CacheBackend) -> None:
    # A minute no other test uses, so the counter starts empty.
    minute = 10_000_000 + uuid4().int % 1_000_000
    key = f"action_calls:{minute}"
    try:
        with (
            patch.object(action_call_limit, "ACTION_CALLS_PER_MINUTE", 3),
            patch.object(action_call_limit, "get_cache_backend", return_value=cache),
            patch.object(action_call_limit.time, "time", return_value=minute * 60.0),
        ):
            for _ in range(3):
                action_call_limit.count_action_call()
            with pytest.raises(ToolCallException):
                action_call_limit.count_action_call()
    finally:
        cache.delete(key)
