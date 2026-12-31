"""An interrupted full re-index continues at its checkpoint, and a new request for
one starts from zero. Real check, real docfetching and real checkpoints. Only the
source is a fake: it has numbered pages, one for each checkpoint."""

from collections.abc import Callable, Generator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.docprocessing.tasks import _kickoff_indexing_tasks
from onyx.background.indexing import run_docfetching
from onyx.background.indexing.run_docfetching import connector_document_extraction
from onyx.connectors.interfaces import (
    CheckpointedConnector,
    CheckpointOutput,
    SecondsSinceUnixEpoch,
)
from onyx.connectors.models import ConnectorCheckpoint
from onyx.db.connector import mark_ccpair_with_indexing_trigger
from onyx.db.connector_edit_requests import (
    request_attempt_restart__no_commit,
    request_full_reindex__no_commit,
    request_prune_after_reindex__no_commit,
)
from onyx.db.enums import IndexingMode, IndexingStatus
from onyx.db.index_attempt import (
    mark_attempt_interrupted,
    mark_attempt_succeeded,
    mark_attempt_worker_lost,
    transition_attempt_to_in_progress,
)
from onyx.db.models import ConnectorCredentialPair, IndexAttempt
from onyx.db.search_settings import get_current_search_settings
from onyx.file_store.document_batch_storage import get_document_batch_storage
from onyx.redis.redis_pool import get_redis_client
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair_and_attempts,
    make_cc_pair,
    make_doc,
)

_PAGES = 6


class _PageCheckpoint(ConnectorCheckpoint):
    next_page: int = 0


class _Source(CheckpointedConnector[_PageCheckpoint]):
    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:  # noqa: ARG002
        return None

    def load_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,  # noqa: ARG002
        end: SecondsSinceUnixEpoch,  # noqa: ARG002
        checkpoint: _PageCheckpoint,  # noqa: ARG002
    ) -> CheckpointOutput[_PageCheckpoint]:
        raise AssertionError("the runner of the test reads the pages")

    def build_dummy_checkpoint(self) -> _PageCheckpoint:
        return _PageCheckpoint(has_more=True)

    def validate_checkpoint_json(self, checkpoint_json: str) -> _PageCheckpoint:
        return _PageCheckpoint.model_validate_json(checkpoint_json)


class _Pair:
    def __init__(self, db_session: Session, cc_pair: ConnectorCredentialPair) -> None:
        self.db_session = db_session
        self.cc_pair = cc_pair
        self.id = cc_pair.id
        self.settings = get_current_search_settings(db_session)
        self.attempt_ids: list[int] = []

    def request(self) -> None:
        """What the Full Re-index button does."""
        mark_ccpair_with_indexing_trigger(
            self.id, IndexingMode.REINDEX, self.db_session
        )

    def start(self) -> int | None:
        """The real check creates the next run, if one is due."""
        self.db_session.expire_all()
        _kickoff_indexing_tasks(
            celery_app=MagicMock(),
            db_session=self.db_session,
            search_settings=self.settings,
            cc_pair_ids=[self.id],
            secondary_index_building=False,
            redis_client=get_redis_client(),
            lock_beat=MagicMock(),
            tenant_id=get_current_tenant_id(),
        )
        attempt_id = self.db_session.scalar(
            self.db_session.query(IndexAttempt.id)
            .filter(
                IndexAttempt.connector_credential_pair_id == self.id,
                IndexAttempt.status == IndexingStatus.NOT_STARTED,
            )
            .statement
        )
        if attempt_id is not None:
            self.attempt_ids.append(attempt_id)
        return attempt_id

    def run(
        self,
        stop_before: int | None = None,
        before_stop: Callable[[], None] = lambda: None,
    ) -> list[int]:
        """The next run. Returns the pages that it reads. A worker stops it before
        it reads page `stop_before`. Else it succeeds. `before_stop` happens while
        the run is still in work."""
        attempt_id = self.start()
        assert attempt_id is not None
        transition_attempt_to_in_progress(attempt_id, self.db_session)
        read: list[int] = []

        def read_page(checkpoint: _PageCheckpoint) -> Generator[Any, None, None]:
            page = checkpoint.next_page
            if page == stop_before:
                raise SystemExit
            read.append(page)
            yield [make_doc(f"page-{self.id}-{page}")], None, None, None
            has_more = page + 1 < _PAGES
            yield (
                None,
                None,
                None,
                _PageCheckpoint(has_more=has_more, next_page=page + 1),
            )

        runner = MagicMock()
        runner.connector = _Source()
        runner.include_permissions = False
        runner.run.side_effect = read_page

        def extract() -> None:
            connector_document_extraction(
                app=MagicMock(),
                index_attempt_id=attempt_id,
                cc_pair_id=self.id,
                search_settings_id=self.settings.id,
                tenant_id=get_current_tenant_id(),
                callback=None,
            )

        with (
            patch.object(run_docfetching, "_get_connector_runner", return_value=runner),
            patch.object(run_docfetching, "MemoryTracer"),
        ):
            if stop_before is None:
                extract()
                mark_attempt_succeeded(attempt_id, self.db_session)
            else:
                with pytest.raises(SystemExit):
                    extract()
                before_stop()
                mark_attempt_interrupted(attempt_id, self.db_session, "stopped")
        return read


@pytest.fixture
def pair(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    initialize_file_store: None,  # noqa: ARG001
) -> Generator[_Pair, None, None]:
    cc_pair = make_cc_pair(db_session)
    result = _Pair(db_session, cc_pair)
    try:
        yield result
    finally:
        db_session.rollback()
        for attempt_id in result.attempt_ids:
            get_document_batch_storage(
                result.id, attempt_id, is_backfill=False
            ).cleanup_all_batches()
        cleanup_cc_pair_and_attempts(db_session, cc_pair)


@pytest.mark.parametrize("had_success", [False, True])
def test_a_full_run_continues_after_each_interruption(
    pair: _Pair, had_success: bool
) -> None:
    if had_success:
        assert pair.run() == [0, 1, 2, 3, 4, 5]
        assert pair.start() is None
    pair.request()

    assert pair.run(stop_before=2) == [0, 1]
    assert pair.run(stop_before=4) == [2, 3]
    assert pair.run() == [4, 5]

    assert pair.start() is None


def _edit(
    request: Callable[[Session, int], object],
) -> Callable[[_Pair], None]:
    def apply(pair: _Pair) -> None:
        request(pair.db_session, pair.id)
        pair.db_session.commit()

    return apply


@pytest.mark.parametrize(
    "request_full_run",
    [
        _Pair.request,
        _edit(request_full_reindex__no_commit),
        _edit(request_prune_after_reindex__no_commit),
        _edit(
            lambda db_session, pair_id: request_attempt_restart__no_commit(
                db_session, pair_id, IndexingMode.REINDEX
            )
        ),
    ],
    ids=["button", "edit", "prune after", "restart"],
)
def test_a_new_request_starts_from_zero(
    pair: _Pair, request_full_run: Callable[[_Pair], None]
) -> None:
    pair.request()
    assert pair.run(stop_before=2) == [0, 1]

    request_full_run(pair)

    # Stopped before it saved a checkpoint: the older one must not come back.
    assert pair.run(stop_before=0) == []
    assert pair.run(stop_before=3) == [0, 1, 2]
    assert pair.run() == [3, 4, 5]


@pytest.mark.parametrize(
    "request_full_run",
    [request_full_reindex__no_commit, request_prune_after_reindex__no_commit],
    ids=["edit", "prune after"],
)
def test_a_request_during_a_full_run_starts_from_zero(
    pair: _Pair, request_full_run: Callable[[Session, int], None]
) -> None:
    """The edit does not restart the run, for example when it changes the access. The
    pages that were read before it do not serve it."""

    def edit() -> None:
        request_full_run(pair.db_session, pair.id)
        pair.db_session.commit()

    pair.request()
    assert pair.run(stop_before=3, before_stop=edit) == [0, 1, 2]

    # The run that serves the request starts from zero, and then resumes its own.
    assert pair.run(stop_before=2) == [0, 1]
    assert pair.run() == [2, 3, 4, 5]


def test_a_new_request_looks_past_a_run_without_a_window(pair: _Pair) -> None:
    """Docfetching ignores a run that lost its worker before it had a window, and
    takes the one before it."""
    pair.request()
    assert pair.run(stop_before=2) == [0, 1]
    attempt_id = pair.start()
    assert attempt_id is not None
    transition_attempt_to_in_progress(attempt_id, pair.db_session)
    mark_attempt_worker_lost(attempt_id, pair.db_session, "killed")

    pair.request()

    assert pair.run() == [0, 1, 2, 3, 4, 5]


def test_a_changed_config_starts_from_zero(pair: _Pair) -> None:
    pair.request()
    assert pair.run(stop_before=2) == [0, 1]

    pair.cc_pair.connector.connector_specific_config = {"scope": "changed"}
    pair.db_session.commit()

    assert pair.run() == [0, 1, 2, 3, 4, 5]


def test_an_update_request_does_not_replace_an_owed_full_run(pair: _Pair) -> None:
    """New files on a file connector ask for an update."""
    assert pair.run() == [0, 1, 2, 3, 4, 5]
    pair.request()
    assert pair.run(stop_before=2) == [0, 1]

    mark_ccpair_with_indexing_trigger(pair.id, IndexingMode.UPDATE, pair.db_session)

    attempt_id = pair.start()
    attempt = pair.db_session.get(IndexAttempt, attempt_id)
    assert attempt is not None
    assert attempt.from_beginning
