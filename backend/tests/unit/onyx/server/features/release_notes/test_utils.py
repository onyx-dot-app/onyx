"""Unit tests for release notes fetch gating."""

import threading
from unittest.mock import patch

from onyx.server.features.release_notes import utils


def test_airgapped_skips_github_fetch() -> None:
    """ONYX_AIRGAPPED short-circuits before any fetch machinery runs."""
    with (
        patch.object(utils, "ONYX_AIRGAPPED", True),
        patch.object(utils, "is_cache_stale") as stale,
        patch.object(
            utils,
            "fetch_within_deadline",
            side_effect=AssertionError("must not fetch when air-gapped"),
        ),
    ):
        utils.ensure_release_notes_fresh_and_notify()
        stale.assert_not_called()


def test_request_does_not_wait_for_github() -> None:
    caller = threading.get_ident()
    refreshed_on: list[int] = []
    done = threading.Event()

    def refresh() -> None:
        refreshed_on.append(threading.get_ident())
        done.set()

    with (
        patch.object(utils, "ONYX_AIRGAPPED", False),
        patch.object(utils, "is_cache_stale", return_value=True),
        patch.object(utils, "_refresh_release_notes", refresh),
    ):
        utils.ensure_release_notes_fresh_and_notify()
        assert done.wait(5)
    assert refreshed_on != [caller]
