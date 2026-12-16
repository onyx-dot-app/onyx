"""Which runs ask for a backfill of parents that are new on the pair, and how
a backfill attempt of such parents starts. An update run asks for it; a run
that reads every parent from the indexing start does not, and a backfill does
not ask for another one."""

from datetime import datetime, timedelta, timezone

import pytest

from onyx.background.celery.tasks.pruning.tasks import (
    _new_parent_backfill as prune_new_parent_backfill,
)
from onyx.background.indexing.run_docfetching import (
    _build_start_checkpoint,
    _new_parent_backfill,
)
from onyx.configs.constants import DocumentSource
from onyx.connectors.factory import source_backfill_parent_node_type
from onyx.connectors.file.connector import LocalFileConnector
from onyx.connectors.slack.connector import SlackConnector
from onyx.db.backfill_models import BackfillSpec
from onyx.db.enums import HierarchyNodeType
from onyx.db.models import Connector, ConnectorCredentialPair, IndexAttempt
from onyx.db.new_parent_backfill import NewParentBackfill

_INDEXING_START = datetime(2024, 1, 1, tzinfo=timezone.utc)
_WINDOW_START = datetime(2026, 6, 1, tzinfo=timezone.utc)


def _attempt(is_backfill: bool = False) -> IndexAttempt:
    return IndexAttempt(is_backfill=is_backfill, from_beginning=False)


def _pair(
    source: DocumentSource, last_successful_index_time: datetime | None
) -> ConnectorCredentialPair:
    return ConnectorCredentialPair(
        connector=Connector(source=source),
        last_successful_index_time=last_successful_index_time,
    )


@pytest.mark.parametrize("source", [DocumentSource.FILE, DocumentSource.INGESTION_API])
def test_a_source_that_does_not_opt_in_asks_for_no_backfill(
    source: DocumentSource,
) -> None:
    assert source_backfill_parent_node_type(source) is None
    assert (
        _new_parent_backfill(
            source, _attempt(), _WINDOW_START, _INDEXING_START.timestamp()
        )
        is None
    )
    assert prune_new_parent_backfill(_pair(source, _WINDOW_START)) is None


def test_an_update_run_asks_for_a_backfill_before_its_window() -> None:
    assert _new_parent_backfill(
        DocumentSource.SLACK, _attempt(), _WINDOW_START, _INDEXING_START.timestamp()
    ) == NewParentBackfill(
        node_type=HierarchyNodeType.CHANNEL, covered_from=_WINDOW_START
    )


@pytest.mark.parametrize(
    "window_start",
    [_INDEXING_START, _INDEXING_START - timedelta(minutes=30)],
)
def test_a_run_from_the_indexing_start_asks_for_no_backfill(
    window_start: datetime,
) -> None:
    """A first index and a run from the beginning read each parent in full."""
    assert (
        _new_parent_backfill(
            DocumentSource.SLACK,
            _attempt(),
            window_start,
            _INDEXING_START.timestamp(),
        )
        is None
    )


def test_a_backfill_attempt_asks_for_no_backfill() -> None:
    assert (
        _new_parent_backfill(
            DocumentSource.SLACK,
            _attempt(is_backfill=True),
            _WINDOW_START,
            _INDEXING_START.timestamp(),
        )
        is None
    )


def test_a_prune_asks_for_a_backfill_of_every_new_parent_after_the_first_index() -> (
    None
):
    """A prune has no window, so it cannot tell that update runs read a new
    parent from its creation."""
    assert prune_new_parent_backfill(
        _pair(DocumentSource.SLACK, _WINDOW_START)
    ) == NewParentBackfill(node_type=HierarchyNodeType.CHANNEL, covered_from=None)
    assert prune_new_parent_backfill(_pair(DocumentSource.SLACK, None)) is None


def test_a_run_without_parents_starts_from_the_dummy_checkpoint() -> None:
    connector = SlackConnector(use_redis=False)

    checkpoint = _build_start_checkpoint(connector, None)

    assert checkpoint == connector.build_dummy_checkpoint()


def test_a_backfill_of_new_parents_starts_from_a_checkpoint_of_those_parents() -> None:
    checkpoint = _build_start_checkpoint(SlackConnector(use_redis=False), ["G1"])

    assert checkpoint.only_channel_ids == ["G1"]


def test_a_backfill_of_new_parents_fails_on_a_connector_that_cannot_run_it() -> None:
    with pytest.raises(RuntimeError, match="cannot run a backfill of new parents"):
        _build_start_checkpoint(LocalFileConnector(file_locations=[]), ["F1"])


def test_a_backfill_of_new_parents_takes_no_config_override() -> None:
    with pytest.raises(ValueError, match="no config override"):
        BackfillSpec(
            window_start=_INDEXING_START,
            window_end=_WINDOW_START,
            connector_config_override={"channels": ["new"]},
            parent_raw_node_ids=["G1"],
        )


def test_a_backfill_of_new_parents_needs_a_parent() -> None:
    with pytest.raises(ValueError, match="at least one parent"):
        BackfillSpec(
            window_start=_INDEXING_START,
            window_end=_WINDOW_START,
            parent_raw_node_ids=[],
        )
