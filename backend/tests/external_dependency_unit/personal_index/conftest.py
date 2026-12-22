"""The personal index is an EE feature: its CE call sites reach it through
``fetch_ee_implementation_or_noop`` (disconnect, deactivation, access
filters). Each test turns EE on itself. Without this, the tests passed only
when an import side effect (``set_is_ee_if_available``) had turned EE on, and
failed after unit tests in the same process, whose conftest turns it off."""

import pytest


@pytest.fixture(autouse=True)
def _personal_index_is_ee(enable_ee: None) -> None:  # noqa: ARG001
    return None
