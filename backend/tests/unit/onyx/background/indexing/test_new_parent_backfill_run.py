"""Which runs ask for a backfill of parents that are new on the pair, and how
a backfill attempt of such parents starts. A run asks for it unless the run
and the update runs after it read the parent from the indexing start. A
backfill of new parents does not ask for another one."""

from datetime import datetime, timedelta, timezone

import pytest

from onyx.background.indexing.run_docfetching import (
    _build_start_checkpoint,
    _new_parent_backfill,
)
from onyx.configs.constants import DocumentSource
from onyx.connectors.factory import source_new_parent_backfill
from onyx.connectors.file.connector import LocalFileConnector
from onyx.connectors.slack.connector import SlackConnector
from onyx.db.backfill_models import BackfillSpec, NewParentBackfill
from onyx.db.enums import HierarchyNodeType
from onyx.db.models import IndexAttempt

_INDEXING_START = datetime(2024, 1, 1, tzinfo=timezone.utc)
# The window of an update run. The next update run starts where it starts,
# until a run succeeds.
_UPDATE_START = datetime(2026, 6, 1, tzinfo=timezone.utc)
_NOW = _UPDATE_START + timedelta(minutes=30)


def _ask(
    window_start: datetime,
    window_end: datetime,
    source: DocumentSource = DocumentSource.SLACK,
    parent_raw_node_ids: list[str] | None = None,
) -> NewParentBackfill | None:
    is_backfill = (window_start, window_end) != (_UPDATE_START, _NOW)
    return _new_parent_backfill(
        source,
        IndexAttempt(
            is_backfill=is_backfill,
            from_beginning=False,
            backfill_parent_raw_node_ids=parent_raw_node_ids,
        ),
        window_start,
        window_end,
        _UPDATE_START,
        _INDEXING_START.timestamp(),
    )


@pytest.mark.parametrize("source", [DocumentSource.FILE, DocumentSource.INGESTION_API])
def test_a_source_that_does_not_opt_in_asks_for_no_backfill(
    source: DocumentSource,
) -> None:
    assert source_new_parent_backfill(source, covered_from=None) is None
    assert _ask(_UPDATE_START, _NOW, source=source) is None


def test_a_source_that_opts_in_names_its_parent_node_type() -> None:
    assert source_new_parent_backfill(
        DocumentSource.SLACK, covered_from=None
    ) == NewParentBackfill(node_type=HierarchyNodeType.CHANNEL, covered_from=None)


def test_an_update_run_asks_for_a_backfill_before_its_window() -> None:
    assert _ask(_UPDATE_START, _NOW) == NewParentBackfill(
        node_type=HierarchyNodeType.CHANNEL, covered_from=_UPDATE_START
    )


@pytest.mark.parametrize(
    "window_start",
    [_INDEXING_START, _INDEXING_START - timedelta(minutes=30)],
)
def test_a_run_from_the_indexing_start_asks_for_no_backfill(
    window_start: datetime,
) -> None:
    """A first index and a run from the beginning read each parent in full.
    So does the backfill of an edit that adds items: it ends at the edit, and
    the update runs go on from before that."""
    assert _ask(window_start, _NOW) is None
    assert _ask(window_start, _UPDATE_START) is None


def test_a_backfill_over_a_part_of_the_history_asks_for_a_backfill() -> None:
    """An earlier indexing start gets a backfill that ends at the old start.
    A parent that it links is not read between the old start and the window
    of the update runs."""
    old_indexing_start = datetime(2025, 1, 1, tzinfo=timezone.utc)

    assert _ask(_INDEXING_START, old_indexing_start) == NewParentBackfill(
        node_type=HierarchyNodeType.CHANNEL, covered_from=_UPDATE_START
    )


def test_a_backfill_of_new_parents_asks_for_no_backfill() -> None:
    assert (
        _ask(
            _INDEXING_START,
            datetime(2025, 1, 1, tzinfo=timezone.utc),
            parent_raw_node_ids=["G1"],
        )
        is None
    )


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
            window_end=_UPDATE_START,
            connector_config_override={"channels": ["new"]},
            parent_raw_node_ids=["G1"],
        )


def test_a_backfill_of_new_parents_needs_a_parent() -> None:
    with pytest.raises(ValueError, match="at least one parent"):
        BackfillSpec(
            window_start=_INDEXING_START,
            window_end=_UPDATE_START,
            parent_raw_node_ids=[],
        )
