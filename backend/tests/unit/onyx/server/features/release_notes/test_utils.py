"""Unit tests for release notes fetch gating."""

import threading
from collections.abc import Generator
from unittest.mock import patch

import pytest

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


@pytest.fixture
def stale_cache() -> Generator[None, None, None]:
    with (
        patch.object(utils, "ONYX_AIRGAPPED", False),
        patch.object(utils, "is_cache_stale", return_value=True),
    ):
        yield
        for thread in threading.enumerate():
            if thread.name == "release-notes-refresh":
                thread.join(5)


def test_request_returns_while_the_refresh_runs(
    stale_cache: None,  # noqa: ARG001
) -> None:
    release = threading.Event()
    refreshes: list[bool] = []
    finished = threading.Event()

    def refresh() -> None:
        refreshes.append(release.wait(5))
        finished.set()

    with patch.object(utils, "_refresh_release_notes", refresh):
        # The second request finds a running refresh and starts none.
        utils.ensure_release_notes_fresh_and_notify()
        utils.ensure_release_notes_fresh_and_notify()
        assert not finished.is_set()
        release.set()
        assert finished.wait(5)
    assert refreshes == [True]


def test_failed_thread_start_does_not_stop_later_refreshes(
    stale_cache: None,  # noqa: ARG001
) -> None:
    refreshed = threading.Event()
    with patch.object(utils, "_refresh_release_notes", refreshed.set):
        with (
            patch.object(
                threading.Thread,
                "start",
                side_effect=RuntimeError("can't start new thread"),
            ),
            pytest.raises(RuntimeError),
        ):
            utils.ensure_release_notes_fresh_and_notify()
        utils.ensure_release_notes_fresh_and_notify()
        assert refreshed.wait(5)
