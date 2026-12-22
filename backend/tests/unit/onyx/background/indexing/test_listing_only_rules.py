"""Listing-only user pairs: the workspace check and the early second
listing."""

from typing import ClassVar
from unittest.mock import MagicMock, patch

import pytest

from onyx.background.celery.tasks.docprocessing import utils as docprocessing_utils
from onyx.background.indexing.listing_only import ensure_listing_workspace
from onyx.connectors.exceptions import CredentialInvalidError
from onyx.connectors.mock_connector.connector import MockConnector


class _WorkspaceConnector(MockConnector):
    workspace: ClassVar[str | None] = None
    calls: ClassVar[int] = 0

    def personal_index_workspace(self) -> str | None:
        type(self).calls += 1
        return self.workspace


def _template(content_workspace: str | None) -> MagicMock:
    template = MagicMock()
    template.content_workspace = content_workspace
    return template


@pytest.mark.parametrize(
    "user_workspace, refused",
    [("workspace-a", False), ("workspace-b", True), (None, False)],
)
def test_a_user_sign_in_on_another_workspace_is_refused(
    user_workspace: str | None, refused: bool
) -> None:
    _WorkspaceConnector.workspace = user_workspace
    connector = _WorkspaceConnector("localhost", 1)
    if refused:
        with pytest.raises(CredentialInvalidError):
            ensure_listing_workspace(connector, _template("workspace-a"))
    else:
        ensure_listing_workspace(connector, _template("workspace-a"))


def test_a_template_with_no_workspace_asks_the_source_nothing() -> None:
    _WorkspaceConnector.calls = 0
    ensure_listing_workspace(_WorkspaceConnector("localhost", 1), _template(None))
    assert _WorkspaceConnector.calls == 0


def _freq(
    *,
    second: int | None,
    successes: int,
    relist_freq: int = 24 * 3600,
    content_pair: MagicMock | None = None,
) -> int | None:
    cc_pair = MagicMock()
    cc_pair.connector.relist_freq = relist_freq
    cc_pair.connector.refresh_freq = 600
    with (
        patch.object(
            docprocessing_utils, "second_listing_after_s", return_value=second
        ),
        patch.object(
            docprocessing_utils,
            "count_successful_attempts_up_to",
            return_value=successes,
        ),
    ):
        return docprocessing_utils._refresh_freq_s(
            MagicMock(),
            cc_pair,
            MagicMock() if content_pair is None else content_pair,
            1,
        )


def test_the_second_listing_comes_early_after_the_first() -> None:
    assert _freq(second=3600, successes=1) == 3600


def test_later_listings_use_relist_freq() -> None:
    assert _freq(second=3600, successes=2) == 24 * 3600


def test_a_source_with_no_second_listing_uses_relist_freq() -> None:
    assert _freq(second=None, successes=1) == 24 * 3600


def test_a_short_relist_freq_wins() -> None:
    assert _freq(second=3600, successes=1, relist_freq=600) == 600


def test_an_ordinary_pair_uses_refresh_freq() -> None:
    cc_pair = MagicMock()
    cc_pair.connector.refresh_freq = 600
    assert docprocessing_utils._refresh_freq_s(MagicMock(), cc_pair, None, 1) == 600
