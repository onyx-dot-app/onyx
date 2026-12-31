"""The personal index is an EE feature: its CE call sites reach it through
``fetch_ee_implementation_or_noop`` (disconnect, deactivation, access
filters). Each test turns EE on itself. Without this, the tests passed only
when an import side effect (``set_is_ee_if_available``) had turned EE on, and
failed after unit tests in the same process, whose conftest turns it off.

The re-check gate is cached per tenant, so each test starts and ends with no
cached answer."""

from collections.abc import Generator

import pytest

from onyx.access.personal_index_gate import _GATE_KEY
from onyx.cache.factory import get_cache_backend
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE


@pytest.fixture(autouse=True)
def _personal_index_is_ee(enable_ee: None) -> None:  # noqa: ARG001
    return None


@pytest.fixture(autouse=True)
def _no_cached_recheck_gate() -> Generator[None, None, None]:
    cache = get_cache_backend(tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE)
    cache.delete(_GATE_KEY)
    yield
    cache.delete(_GATE_KEY)
