"""Root conftest — shared fixtures available to all test directories."""

import gc
import os

# Automatic GC passes over the thousands of modules imported during
# collection cost seconds; pytest_runtestloop freezes them out and re-enables.
gc.disable()

# LiteLLM downloads its model cost map at import time unless this is set, so
# capability and pricing assertions would otherwise depend on upstream data
# that changes without notice. Pin the bundled copy to keep tests hermetic.
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

from collections.abc import Generator  # noqa: E402
from contextlib import contextmanager  # noqa: E402

import pytest  # noqa: E402


@pytest.hookimpl(tryfirst=True)
def pytest_runtestloop(session: pytest.Session) -> None:  # noqa: ARG001
    gc.freeze()
    gc.enable()


@contextmanager
def _ee_enabled() -> Generator[None, None, None]:
    """Enables EE mode, then restores the previous EE state and clears the
    versioned-implementation cache so state doesn't leak between tests."""
    # Integration tests configure the server before app_configs loads.
    from onyx.utils.variable_functionality import (
        fetch_versioned_implementation,
        global_version,
    )

    was_ee = global_version.is_ee_version()
    global_version.set_ee()
    fetch_versioned_implementation.cache_clear()
    try:
        yield
    finally:
        if not was_ee:
            global_version.unset_ee()
        fetch_versioned_implementation.cache_clear()


@pytest.fixture()
def enable_ee() -> Generator[None, None, None]:
    """Temporarily enable EE mode for a single test."""
    with _ee_enabled():
        yield


@pytest.fixture()
def community_edition() -> Generator[None, None, None]:
    """Run a single test as the Community build, which has no EE code."""
    from onyx.utils.variable_functionality import (
        fetch_versioned_implementation,
        global_version,
    )

    was_ee = global_version.is_ee_version()
    global_version.unset_ee()
    fetch_versioned_implementation.cache_clear()
    try:
        yield
    finally:
        if was_ee:
            global_version.set_ee()
        fetch_versioned_implementation.cache_clear()


@pytest.fixture()
def enterprise_audit(
    enable_ee: None,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[None, None, None]:
    """Enable EE and resolve every tenant to the Enterprise tier, so the audit
    stream writes events. Clears the audit tier cache before and after, and
    keeps status-page counts out of the cache."""
    from ee.onyx.utils import audit as ee_audit
    from ee.onyx.utils import credential_audit as ee_credential_audit
    from ee.onyx.utils import tier
    from onyx.server.settings.models import Tier

    monkeypatch.setattr(tier, "get_tier", lambda: Tier.ENTERPRISE)
    monkeypatch.setattr(ee_audit, "record_event", lambda *_args: None)
    monkeypatch.setattr(ee_credential_audit, "record_event", lambda *_args: None)
    ee_audit._tier_cache.clear()
    try:
        yield
    finally:
        ee_audit._tier_cache.clear()


@pytest.fixture(scope="module")
def enable_ee_module() -> Generator[None, None, None]:
    """Enable EE mode for a module, e.g. for a module-scoped fixture, which
    runs before the function-scoped ``enable_ee``."""
    with _ee_enabled():
        yield
