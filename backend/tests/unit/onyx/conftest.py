"""Shared fixtures for onyx unit tests."""

import logging
from collections.abc import Generator
from contextlib import nullcontext

import pytest


@pytest.fixture(autouse=True)
def _capture_audit_logger(
    caplog: pytest.LogCaptureFixture,
) -> Generator[None, None, None]:
    """Attach caplog's handler to ``onyx.audit`` so audit tests can assert on
    caplog: the subsystem sets ``propagate=False``, so records don't reach
    pytest's root handler. No-op for tests that emit no audit events.
    """
    audit_logger = logging.getLogger("onyx.audit")
    audit_logger.addHandler(caplog.handler)
    try:
        yield
    finally:
        audit_logger.removeHandler(caplog.handler)


@pytest.fixture
def no_session_slots(monkeypatch: pytest.MonkeyPatch) -> None:
    """For tests that replace the DB sessions of a turn and build no engine:
    the slots belong to the engine."""
    from onyx.chat import delegation, process_message
    from onyx.tools import tool_constructor

    for module in (delegation, process_message, tool_constructor):
        monkeypatch.setattr(module, "nested_session_slot", lambda *_: nullcontext())
