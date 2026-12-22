from collections.abc import Generator
from contextlib import ExitStack
from unittest.mock import patch

import pytest

_FLAG_READERS = [
    "onyx.onyxbot.slack.listener",
    "onyx.onyxbot.slack.handlers.handle_message",
    "onyx.onyxbot.slack.handlers.handle_buttons",
]


def set_agent_threads(stack: ExitStack, enabled: bool) -> None:
    for module in _FLAG_READERS:
        stack.enter_context(patch(f"{module}.ONYX_BOT_AGENT_THREADS", enabled))


@pytest.fixture(autouse=True)
def agent_threads_on() -> Generator[None, None, None]:
    """Most tests here cover the new bot, which ONYX_BOT_AGENT_THREADS turns on."""
    with ExitStack() as stack:
        set_agent_threads(stack, True)
        yield
