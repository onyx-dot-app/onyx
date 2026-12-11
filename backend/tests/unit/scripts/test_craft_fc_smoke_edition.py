"""The Firecracker smoke test script loads the Enterprise Edition before it
touches a secret, so the sandbox daemon key is sealed as in the api-server."""

from collections.abc import Generator
from unittest.mock import patch

import pytest
from scripts import craft_fc_smoke as smoke

from onyx.utils.variable_functionality import (
    fetch_versioned_implementation,
    global_version,
)


class _StopAfterSetupError(Exception):
    pass


@pytest.fixture
def _restore_edition() -> Generator[None, None, None]:
    yield
    global_version.unset_ee()
    fetch_versioned_implementation.cache_clear()


@pytest.mark.usefixtures("_restore_edition")
def test_main_loads_ee_before_the_first_secret() -> None:
    ee_encryption = pytest.importorskip("ee.onyx.utils.encryption")
    fetch_versioned_implementation.cache_clear()

    with (
        patch.object(smoke, "resolve_tenant", side_effect=_StopAfterSetupError),
        pytest.raises(_StopAfterSetupError),
    ):
        # --verbose: without it, main() disables INFO logs for the whole process.
        smoke.main(["--verbose"])

    assert global_version.is_ee_version()
    assert (
        fetch_versioned_implementation("onyx.utils.encryption", "_encrypt_string")
        is ee_encryption._encrypt_string
    )
